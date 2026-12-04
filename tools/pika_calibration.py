#!/usr/bin/env python3
"""Dump the Creality Pika's factory calibration over its UVC XU channel.

Read-only by construction. Every request built here is a GET or a read-direction
INIT/READ/FINISH. The SDK's write opcodes - SET_PROPERTY (2),
SET_STRUCTURE_DATA (4/28) and the 32/33/34 write-list triple, which can rewrite
factory calibration - are never built by this file, and a test asserts that.

What the device answers (measured on this Pika):
  * The v1.1 structure-list protocol (opcodes 29/30/31) works, and the declared
    sizes match the SDK's structures exactly:
        4026 OB_RAW_DATA_DEPTH_CALIB_PARAM              28 = OBDepthCalibrationParam
        4027 OB_RAW_DATA_ALIGN_CALIB_PARAM            152 = OBCameraParam_Internal_V0
        4034 OB_RAW_DATA_DEPTH_ALG_MODE_LIST          156 = 3 x OBDepthWorkMode_Internal
        4024 OB_RAW_DATA_D2C_ALIGN_SUPPORT_PROFILE_LIST 22 (layout not evidenced)
    Matching declared sizes is evidence the layouts are right; it is not proof
    that every field means what the SDK's name says on this firmware.
  * The XU unit exposes three control selectors (descriptor bmControls 0x07).
    Selector 2 negotiates 64 bytes, selector 1 negotiates 512 and selector 3
    negotiates 1024. Requests go out on selector 2; a reply is truncated to
    whichever control it is read from, so a structure larger than 64 bytes is
    only fully readable when the reply is taken off a wider one. Measured on
    this unit 2026-11-21: reading 4027 with the reply on selector 2 yields 54
    payload bytes, on selector 1 or 3 it yields all 152.
  * Paging with the READ offset field is not the answer and never was: the
    device answers the same front of the structure whatever the offset says,
    because it was never meant to page this way. The tool now asks for the
    whole declared size in one READ on a wide enough control, and only falls
    back to paging when no control on the unit can carry it.
  * Paging is still verified rather than assumed, so a property that really is
    short is reported short instead of being padded out with repeated blocks.

Fields are decoded only where the declared size pins the layout, and every
decoded value is reported next to the raw bytes it came from. Nothing here turns
a decoded field into a depth equation.

Usage:
  python3 tools/pika_calibration.py                     # discover the node, dump
  python3 tools/pika_calibration.py --node /dev/video2 --out /tmp/cal
  python3 tools/pika_calibration.py --repeat 3          # reads must agree
  python3 tools/pika_calibration.py --extended          # more SDK-named ids
"""
import argparse
import hashlib
import json
import math
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_pika_protocol import (  # noqa: E402
    PIKA_PRODUCT_ID, PIKA_VENDOR_ID, XuTransport, build_finish_structure_list,
    build_get_structure_data, build_heartbeat, build_init_structure_list,
    build_read_structure_list, describe_error, find_pika_nodes)

#: The payload one reply carries when it is taken off the request control
#: (selector 2 negotiates 64, the reply header is 10). This is the paging
#: granularity for the fallback path only - read_structure_list widens the
#: reply control first, and on this unit that means no paging at all.
MAX_CHUNK = 54

# SDK-named calibration properties (InternalProperty.hpp / Property.h). The
# default set is what has been measured on this unit; --extended adds the rest
# of the SDK's calibration ids, which may or may not exist on this firmware.
CORE_PROPS = (
    (4026, 'OB_RAW_DATA_DEPTH_CALIB_PARAM', 'OBDepthCalibrationParam'),
    (4027, 'OB_RAW_DATA_ALIGN_CALIB_PARAM', 'OBCameraParam_Internal_V0'),
    (4034, 'OB_RAW_DATA_DEPTH_ALG_MODE_LIST', 'OBDepthWorkMode_Internal[]'),
    (4024, 'OB_RAW_DATA_D2C_ALIGN_SUPPORT_PROFILE_LIST', None),
)
EXTENDED_PROPS = (
    (4036, 'OB_RAW_DATA_IMU_CALIB_PARAM', None),
    (4037, 'OB_RAW_DATA_DE_IR_RECTIFY_PARAMS', None),
    (4041, 'OB_RAW_DATA_DEVICE_EXTENSION_INFORMATION', None),
    (4045, 'OB_RAW_DATA_DUAL_CAMERA_PARAMS_0', None),
    (4046, 'OB_RAW_DATA_DUAL_CAMERA_PARAMS_1', None),
    (4047, 'OB_RAW_DATA_DUAL_CAMERA_PARAMS_2', None),
    (4049, 'OB_OPENNI_DEPTH_PROCESSOR_PARAM', None),
)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def read_structure_list(transport, prop, chunk=MAX_CHUNK):
    """INIT(29) -> READ(30) paged -> FINISH(31), verifying the paging.

    Returns the bytes, the declared total, and whether the offset field
    actually moved the device. FINISH runs whether the reads worked or blew up:
    an un-finished read session is state left behind for whatever touches the
    scanner next.
    """
    out = {'property': prop, 'method': 'v1.1_structure_list',
           'cmd_ver': None, 'declared_total': None, 'data': b'',
           'complete': False, 'offset_honored': None, 'pages': [],
           'reply_selector': None, 'reply_length': None,
           'warnings': []}
    init = transport.transceive(build_init_structure_list(prop))
    if init['error']:
        out['warnings'].append('INIT refused: %s' % describe_error(init['error']))
        return out
    # INIT answered, so the device now holds a read session on this property.
    # Everything from here on leaves through FINISH - including a reply too
    # short to read the size out of. Bailing early would hand an open session
    # to whatever touches the scanner next.
    data = b''
    first = b''
    try:
        head = init.get('data', b'')
        if len(head) < 6:
            out['warnings'].append(
                'INIT declared %d bytes, cmdVer+dataSize need 6' % len(head))
            return out
        out['cmd_ver'], out['declared_total'] = struct.unpack('<HI', head[:6])

        # A structure bigger than one 64-byte control can carry is not paged by
        # the offset field - the device answers the same front of the structure
        # whatever the offset says. It is read whole off a wider control
        # instead: the XU unit implements more than one selector, and the
        # vendor app takes large replies off the 1024-byte one. Ask for the
        # whole declared size in one READ once such a control exists; page
        # only when none does.
        if out['declared_total'] > chunk:
            wide = None
            try:
                wide = transport.use_wide_reply(out['declared_total'] + 10)
            except Exception as e:            # noqa: BLE001 - probing, not core
                out['warnings'].append(
                    'probing for a wider reply control failed: %s' % e)
            if wide:
                chunk = wide[1] - 10
                out['reply_selector'] = wide[0]
                out['reply_length'] = wide[1]
            else:
                out['warnings'].append(
                    'no XU control on this unit carries %d bytes, so %d is read '
                    'paged at %d bytes per page'
                    % (out['declared_total'], prop, chunk))

        while len(data) < out['declared_total']:
            want = min(chunk, out['declared_total'] - len(data))
            try:
                r = transport.transceive(
                    build_read_structure_list(prop, len(data), want))
            except Exception as e:
                # A dead transfer is not a dead dump: the property is reported
                # short and the next one is still worth reading.
                out['warnings'].append(
                    'READ at %d failed: %s: the rest of this property is not '
                    'reachable this session' % (len(data), e))
                break
            if r['error']:
                out['warnings'].append(
                    'READ at %d refused: %s'
                    % (len(data), describe_error(r['error'])))
                break
            declared = r.get('declared', 0)
            body = r.get('data', b'')
            take = min(len(body), declared, want)
            if take <= 0:
                out['warnings'].append(
                    'READ at %d declared %d bytes and delivered none'
                    % (len(data), declared))
                break
            if data and first and body[:take] == first[:take]:
                # The same bytes the offset-0 read already gave: the offset
                # field did not move the device, so the rest of this structure
                # is not reachable through it. Concatenating them anyway would
                # produce a plausible-looking blob of repeated blocks, which is
                # exactly the mistake this check exists to stop.
                out['offset_honored'] = False
                out['warnings'].append(
                    'READ at %d returned the bytes already served at offset 0: '
                    'this property ignores the offset field, so only %d of the '
                    'declared %d bytes are reachable'
                    % (len(data), len(data), out['declared_total']))
                break
            if not data:
                first = body[:take]
            out['offset_honored'] = True
            data += body[:take]
            out['pages'].append({'offset': len(data) - take, 'bytes': take,
                                 'declared': declared})
        if out['offset_honored'] is None and len(data) == out['declared_total']:
            out['offset_honored'] = True   # one page was enough
    finally:
        try:
            done = transport.transceive(build_finish_structure_list(prop))
            if done['error']:
                out['warnings'].append('FINISH refused: %s'
                                       % describe_error(done['error']))
        except Exception as e:
            out['warnings'].append('FINISH failed: %s' % e)
    out['data'] = data
    out['complete'] = len(data) == out['declared_total']
    if not out['complete'] and not out['warnings']:
        out['warnings'].append('read %d of %d declared bytes'
                               % (len(data), out['declared_total']))
    return out


def read_structure_single(transport, prop):
    """Legacy GET_STRUCTURE_DATA (opcode 3): one reply, no offset field."""
    r = transport.transceive(build_get_structure_data(prop))
    out = {'property': prop, 'method': 'get_structure_data', 'cmd_ver': None,
           'declared_total': r.get('declared', 0), 'data': b'',
           'complete': False, 'offset_honored': None, 'pages': [],
           'warnings': []}
    if r['error']:
        out['warnings'].append('GET_STRUCTURE_DATA refused: %s'
                               % describe_error(r['error']))
        return out
    out['data'] = r.get('data', b'')
    out['complete'] = len(out['data']) >= out['declared_total']
    if not out['complete']:
        out['warnings'].append(
            'declares %d bytes but one %d-byte transfer carries %d, and this '
            'opcode has no offset field to page with'
            % (out['declared_total'], MAX_CHUNK + 10, len(out['data'])))
    return out


# ---------------------------------------------------------------------------
# Decoding - only where the declared size pins the layout
# ---------------------------------------------------------------------------


def _float(b, off):
    return struct.unpack('<f', b[off:off + 4])[0]


def _finite(*values):
    return all(math.isfinite(v) for v in values)


def decode_depth_calib(b):
    """OBDepthCalibrationParam (SDK InternalTypes.hpp) = 28 bytes:
    uint32 depthMode; float baseline, z0, focalPix, unit, dispOffset;
    int32 invalidDisp."""
    if len(b) < 28:
        return None, ['need 28 bytes for OBDepthCalibrationParam, have %d' % len(b)]
    d = {'depth_mode': struct.unpack('<I', b[0:4])[0],
         'baseline_mm': _float(b, 4), 'z0': _float(b, 8),
         'focal_pix': _float(b, 12), 'unit_mm': _float(b, 16),
         'disp_offset': _float(b, 20),
         'invalid_disp': struct.unpack('<i', b[24:28])[0]}
    warnings = []
    if not _finite(d['baseline_mm'], d['z0'], d['focal_pix'], d['unit_mm'],
                   d['disp_offset']):
        warnings.append('non-finite float in the depth calibration')
    if d['z0'] == 0.0:
        warnings.append(
            "z0 is 0: the SDK builds its disparity->depth equation from zpd = z0 "
            "(G2AlgParamManager), so this field carries no absolute scale. The "
            "baseline/focal pair is not a working depth equation on its own.")
    if d['baseline_mm'] < 0:
        warnings.append('baseline is negative; the sign convention on this '
                        'firmware is not established')
    return d, warnings


def _decode_intrinsic(b, off, label, warnings):
    fx, fy, cx, cy = struct.unpack('<4f', b[off:off + 16])
    w, h = struct.unpack('<2h', b[off + 16:off + 20])
    if not _finite(fx, fy, cx, cy):
        warnings.append('%s has non-finite intrinsics' % label)
    if not (16 <= w <= 8192 and 16 <= h <= 8192):
        warnings.append('%s reports implausible image size %dx%d' % (label, w, h))
    return {'fx': fx, 'fy': fy, 'cx': cx, 'cy': cy, 'width': w, 'height': h}


def decode_camera_param(b):
    """OBCameraParam_Internal_V0 (SDK InternalTypes.hpp) = 152 bytes:
    depthIntrinsic(20) rgbIntrinsic(20) depthDistortion(32)
    rgbDistortion(32) transform(48)."""
    warnings = []
    if len(b) < 40:
        return None, ['need at least the two intrinsics (40 bytes), have %d'
                      % len(b)]
    d = {'depth_intrinsic': _decode_intrinsic(b, 0, 'depth', warnings),
         'rgb_intrinsic': _decode_intrinsic(b, 20, 'rgb', warnings)}
    if len(b) >= 104:
        d['depth_distortion'] = [_float(b, 40 + 4 * i) for i in range(8)]
        d['rgb_distortion'] = [_float(b, 72 + 4 * i) for i in range(8)]
        for name in ('depth_distortion', 'rgb_distortion'):
            values = d[name]
            if not _finite(*values):
                warnings.append('%s contains non-finite values' % name)
            if any(abs(v) > 1e3 for v in values):
                warnings.append(
                    '%s holds values no distortion model uses (max %.3g): the '
                    'bytes at that offset are probably not distortion'
                    % (name, max(abs(v) for v in values)))
    if len(b) >= 152:
        rot = [_float(b, 104 + 4 * i) for i in range(9)]
        d['transform'] = {'rot': rot,
                          'trans_mm': [_float(b, 140 + 4 * i) for i in range(3)]}
        # An orthonormal rotation is the check that the offset is right. If the
        # columns are not unit length the bytes there are not a rotation, and
        # saying so is the whole point of decoding rather than guessing.
        cols = [math.sqrt(sum(rot[3 * c + r] ** 2 for r in range(3)))
                for c in range(3)]
        dot = sum(rot[r] * rot[3 + r] for r in range(3))
        if not all(abs(c - 1.0) < 0.05 for c in cols) or abs(dot) > 0.05:
            warnings.append(
                'the bytes at offset 104 do not form an orthonormal rotation '
                '(column norms %s, col0.col1 %.4f): the transform is not where '
                'the SDK structure puts it, so it must not be used'
                % (' '.join('%.3f' % c for c in cols), dot))
    else:
        warnings.append('only %d of the 152 bytes are reachable, so distortion '
                        'and transform are not available' % len(b))
    return d, warnings


def decode_work_mode_record(b, versioned=False):
    """Decode one OBDepthWorkMode_Internal/V2 record.

    V1 is 52 bytes: checksum[16], name[32], optionCode. V2 is 64 bytes and
    appends version, extSize and reserved. The current-mode property 1043 uses
    V1; 1103 uses V2 when the firmware supports it.
    """
    warnings = []
    minimum = 64 if versioned else 52
    if len(b) < minimum:
        return None, ['need %d bytes for %s work-mode record, have %d'
                      % (minimum, 'V2' if versioned else 'V1', len(b))]
    rec = b[:minimum]
    raw_name = rec[16:48].split(b'\x00')[0]
    if not all(32 <= c < 127 for c in raw_name):
        warnings.append('work-mode record has a non-printable name')
    out = {'checksum': rec[:16].hex(),
           'name': raw_name.decode('ascii', 'replace'),
           'option_code': struct.unpack('<I', rec[48:52])[0]}
    if versioned:
        out['version'] = struct.unpack('<I', rec[52:56])[0]
        out['ext_size'] = rec[56]
        out['reserved'] = rec[57:64].hex()
        if out['ext_size']:
            warnings.append('V2 work-mode record has extSize=%d, which the SDK '
                            'says is currently zero' % out['ext_size'])
    return out, warnings


def decode_work_modes(b):
    """OBDepthWorkMode_Internal (SDK InternalTypes.hpp) = 52 bytes:
    uint8 checksum[16]; char name[32]; uint32 optionCode."""
    warnings = []
    if len(b) % 52:
        warnings.append('%d bytes is not a whole number of 52-byte records'
                        % len(b))
    records = []
    for off in range(0, len(b) - 51, 52):
        rec = b[off:off + 52]
        raw_name = rec[16:48].split(b'\x00')[0]
        if not all(32 <= c < 127 for c in raw_name):
            warnings.append('record at %d has a non-printable name' % off)
        records.append({'checksum': rec[:16].hex(),
                        'name': raw_name.decode('ascii', 'replace'),
                        'option_code': struct.unpack('<I', rec[48:52])[0]})
    return records, warnings


DECODERS = {
    4026: decode_depth_calib,
    4027: decode_camera_param,
    4034: decode_work_modes,
}


def decode(prop, data):
    """Decode a property's bytes, or say why it is not decoded."""
    if not data:
        return None, ['no bytes to decode']
    if prop not in DECODERS:
        return None, ['no decoder: the declared size does not pin a known layout']
    return DECODERS[prop](data)


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def dump(transport, props, repeat=1):
    results = []
    for prop, sdk_name, struct_name in props:
        reads = []
        for _ in range(max(1, repeat)):
            r = read_structure_list(transport, prop)
            if not r['data'] and r['warnings'] and \
                    r['warnings'][0].startswith('INIT refused'):
                # The v1.1 list protocol is not the only way in; the legacy
                # single-shot opcode may still answer for this property.
                r = read_structure_single(transport, prop)
            reads.append(r)
        first = reads[0]
        hashes = [sha256(r['data']) for r in reads]
        if len(reads) > 1:
            # Every read is compared, including one that came back empty.
            # Dropping the empty ones makes a failed repeat look like agreement
            # and tells the operator the content is stable when nothing was
            # actually measured twice.
            empty = [i + 1 for i, r in enumerate(reads) if not r['data']]
            if empty:
                why = '; '.join(
                    (reads[i - 1]['warnings'][0] if reads[i - 1]['warnings']
                     else 'no reason given')
                    for i in empty)
                first['warnings'].append(
                    'read %s of %d came back with no bytes (%s): the repeats '
                    'cannot be compared, so stability is not shown'
                    % (','.join(str(i) for i in empty), len(reads), why))
            elif len(set(hashes)) > 1:
                first['warnings'].append(
                    'the %d reads did not return identical bytes (%s): this '
                    'content is not stable, do not treat it as factory-fixed'
                    % (len(hashes), ' '.join(h[:12] for h in hashes)))
        decoded, note = decode(prop, first['data'])
        entry = {'property': prop, 'sdk_name': sdk_name,
                 'sdk_struct': struct_name, 'method': first['method'],
                 'cmd_ver': first['cmd_ver'],
                 'declared_total': first['declared_total'],
                 'bytes_read': len(first['data']),
                 'complete': first['complete'],
                 'offset_honored': first['offset_honored'],
                 'reply_selector': first.get('reply_selector'),
                 'reply_length': first.get('reply_length'),
                 'pages': first['pages'],
                 'sha256': sha256(first['data']) if first['data'] else None,
                 'repeat_hashes': hashes,
                 'warnings': first['warnings'],
                 'raw_hex': first['data'].hex()}
        if decoded is not None:
            entry['decoded'] = decoded
            entry['decode_warnings'] = note
        else:
            entry['decode_note'] = note
        results.append(entry)
    return results


def report(results):
    for e in results:
        print('\nprop %d %s' % (e['property'], e['sdk_name'] or ''))
        if not e['bytes_read']:
            print('  no data: %s' % ('; '.join(e['warnings']) or 'refused'))
            continue
        print('  %s cmdVer=%s declared=%s read=%s complete=%s offset_honored=%s'
              % (e['method'], e['cmd_ver'], e['declared_total'], e['bytes_read'],
                 e['complete'], e['offset_honored']))
        if e.get('reply_selector') is not None:
            print('  reply taken on XU selector %d (%d-byte control)'
                  % (e['reply_selector'], e['reply_length']))
        for w in e['warnings']:
            print('  ! %s' % w)
        d = e.get('decoded')
        if isinstance(d, dict):
            for k, v in d.items():
                if isinstance(v, dict) and 'fx' in v:
                    print('    %-16s fx=%.4f fy=%.4f cx=%.4f cy=%.4f %dx%d'
                          % (k, v['fx'], v['fy'], v['cx'], v['cy'],
                             v['width'], v['height']))
                elif isinstance(v, list) and v and isinstance(v[0], dict):
                    for rec in v:
                        print('    %-16s %r option=%s'
                              % (k, rec.get('name', rec), rec.get('option_code')))
                else:
                    print('    %-16s %s' % (k, v))
        elif isinstance(d, list):
            for rec in d:
                print('    mode             %r option=%s checksum=%s'
                      % (rec['name'], rec['option_code'], rec['checksum']))
        for w in e.get('decode_warnings') or []:
            if isinstance(w, str):
                print('  ? %s' % w)


def main():
    ap = argparse.ArgumentParser(
        description='Read the Pika factory calibration (read-only).')
    ap.add_argument('--node', default=None,
                    help='depth/IR video node; discovered from sysfs if omitted')
    ap.add_argument('--out', default=None,
                    help='directory for the raw dumps and manifest.json')
    ap.add_argument('--repeat', type=int, default=1,
                    help='read each property N times and require agreement')
    ap.add_argument('--extended', action='store_true',
                    help='also probe the rest of the SDK calibration ids')
    ap.add_argument('--props', default=None,
                    help='comma-separated property ids, instead of the default set')
    args = ap.parse_args()

    if args.props:
        named = {p: (n, s) for p, n, s in CORE_PROPS + EXTENDED_PROPS}
        props = []
        for text in args.props.split(','):
            if not text.strip():
                continue
            pid = int(text)
            name, struct_name = named.get(pid, (None, None))
            props.append((pid, name, struct_name))
    else:
        props = list(CORE_PROPS) + (list(EXTENDED_PROPS) if args.extended else [])

    node = args.node
    if not node:
        nodes = find_pika_nodes()
        if not nodes:
            print('no Creality Pika (%04x:%04x) found on the bus'
                  % (PIKA_VENDOR_ID, PIKA_PRODUCT_ID))
            return 1
        iface, pair = sorted(nodes.items())[0]
        node = pair['capture']
        print('using interface %d: %s' % (iface, node))

    out_dir = args.out or os.path.join('calibration',
                                       time.strftime('%Y%m%d-%H%M%S'))
    os.makedirs(out_dir, exist_ok=True)

    transport = XuTransport(node)
    try:
        length = transport.get_len()
        print('xulength=%d chunk=%d' % (length, max(0, length - 10)))
        transport.transceive(build_heartbeat())
        results = dump(transport, props, repeat=args.repeat)
    finally:
        transport.close()

    report(results)

    manifest = {'node': node, 'xulength': transport.length,
                'taken_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                'properties': results}
    with open(os.path.join(out_dir, 'manifest.json'), 'w') as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
    written = 0
    for e in results:
        if not e['bytes_read']:
            continue
        with open(os.path.join(out_dir, 'prop_%d.bin' % e['property']), 'wb') as f:
            f.write(bytes.fromhex(e['raw_hex']))
        written += 1
    print('\nwrote %s (manifest.json + %d raw dumps)' % (out_dir, written))
    return 0


if __name__ == '__main__':
    sys.exit(main())
