#!/usr/bin/env python3
"""Ask the Pika's XU unit which control selectors it actually answers, and how
big each one's transfer is.

Why this exists
---------------
`tools/probe_pika_protocol.py` hardcodes `XU_UNIT = 4, XU_SELECTOR = 2`, and
`XuTransport.get_len()` therefore reports the negotiated length of *selector 2*
(64 bytes). Every structure read in `tools/pika_calibration.py` is built on that
number, which is where `MAX_CHUNK = 54` and the "GET_CUR above 64 answers
ENOBUFS" note come from.

The captures say the Creality app does not use selector 2 for the reply. Its
large structure reads are `bmRequestType 0xa1, bRequest 0x81, wValue 0x0300,
wIndex 0x0400, wLength 1024` - the same unit and interface, a different
selector. The `VC_EXTENSION_UNIT` descriptor for unit 4 declares
`bNumControls = 3, bmControls = 0x07`, so selectors 1, 2 and 3 are all
implemented on that GUID.

This tool asks the device directly instead of reasoning about it. It is
read-only by construction: it issues `GET_LEN` (0x85) for every selector, and
the only `SET_CUR` it sends are the structure-list reads (opcodes 29/30/31),
which is the same traffic `pika_calibration.py` already sends. It never writes a
property and never touches a mode.

Usage
-----
  python3 tools/re_probe/pika_xu_selector_probe.py
  python3 tools/re_probe/pika_xu_selector_probe.py --node /dev/video2
  python3 tools/re_probe/pika_xu_selector_probe.py --prop 4027 --size 152
  python3 tools/re_probe/pika_xu_selector_probe.py --json
"""
import argparse
import ctypes
import json
import os
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from probe_pika_protocol import (  # noqa: E402
    UVC_GET_CUR, UVC_GET_LEN, UVCIOC_CTRL_QUERY, UVC_SET_CUR, XuStruct,
    build_finish_structure_list, build_init_structure_list,
    build_read_structure_list, find_pika_nodes, libc, parse_response)

XU_UNIT = 4
#: One past the highest selector worth asking for. The scan also stops after
#: three consecutive unknown selectors, so this is a ceiling, not a guess at
#: what the device has.
MAX_SELECTOR = 16


class RawXu:
    """The same ioctl `XuTransport` uses, but with the selector per call.

    `XuTransport` binds unit and selector at construction; this keeps them as
    arguments so one connection can address several controls.
    """

    def __init__(self, node):
        self.fd = os.open(node, os.O_RDWR | os.O_NONBLOCK)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def query(self, unit, selector, request, length, payload=b''):
        buf = ctypes.create_string_buffer(max(length, 1))
        if payload:
            ctypes.memmove(buf, payload, min(length, len(payload)))
        arg = XuStruct(unit, selector, request, length, ctypes.addressof(buf))
        ret = libc.ioctl(self.fd, ctypes.c_ulong(UVCIOC_CTRL_QUERY),
                         ctypes.byref(arg))
        if ret < 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return buf.raw[:length]

    def get_len(self, unit, selector):
        return int.from_bytes(
            self.query(unit, selector, UVC_GET_LEN, 2), 'little')


def scan_selectors(xu, unit, upto=MAX_SELECTOR):
    """GET_LEN for each selector, stopping after three the driver has no
    control for. A selector with no control fails outright rather than
    returning zero, so failures are recorded as None and the descriptor's
    bmControls stays the authority on what should be there."""
    found = {}
    misses = 0
    for selector in range(1, upto + 1):
        try:
            found[selector] = xu.get_len(unit, selector)
            misses = 0
        except OSError:
            found[selector] = None
            misses += 1
            if misses >= 3:
                break
    return found


def read_structure(xu, unit, write_sel, read_sel, read_len, prop, size):
    """INIT then READ one structure, taking the reply on `read_sel`.

    The request always goes out on `write_sel` (selector 2, 64 bytes) because
    that is what the captures show the app doing; only the reply path varies.
    A dict with a string 'error' means the transfer itself failed.
    """
    try:
        xu.query(unit, write_sel, UVC_SET_CUR, 64,
                 build_init_structure_list(prop))
        time.sleep(0.01)
        # Drain whatever the INIT left in the device's out queue on this
        # selector before asking for the READ's own answer.
        xu.query(unit, read_sel, UVC_GET_CUR, read_len)
        xu.query(unit, write_sel, UVC_SET_CUR, 64,
                 build_read_structure_list(prop, 0, size))
        time.sleep(0.01)
        parsed = parse_response(xu.query(unit, read_sel, UVC_GET_CUR, read_len))
        return {'opcode': parsed['opcode'], 'error': parsed['error'],
                'declared': parsed.get('declared', 0),
                'bytes': len(parsed['data']), 'data': parsed['data']}
    except OSError as exc:
        return {'error': str(exc)}
    finally:
        try:
            xu.query(unit, write_sel, UVC_SET_CUR, 64,
                     build_finish_structure_list(prop))
        except OSError:
            pass


def decode_camera_param(data):
    """Decode the OBCameraParam_Internal_V0 fields 4027 is known to carry.

    Returns None unless all 152 bytes are present: a partial structure must not
    be reported as if the transform had been read.
    """
    if len(data) < 152:
        return None
    depth = list(struct.unpack_from('<4f', data, 0))
    dwh = list(struct.unpack_from('<HH', data, 16))
    rgb = list(struct.unpack_from('<4f', data, 20))
    rwh = list(struct.unpack_from('<HH', data, 36))
    ddist = list(struct.unpack_from('<8f', data, 40))
    rdist = list(struct.unpack_from('<8f', data, 72))
    rot = list(struct.unpack_from('<9f', data, 104))
    trans = list(struct.unpack_from('<3f', data, 140))
    rows = [rot[0:3], rot[3:6], rot[6:9]]
    off_ident = max(abs(sum(rows[i][k] * rows[j][k] for k in range(3))
                        - (1.0 if i == j else 0.0))
                    for i in range(3) for j in range(3))
    return {'depth_intrinsic': depth + dwh, 'rgb_intrinsic': rgb + rwh,
            'depth_distortion': ddist, 'rgb_distortion': rdist,
            'transform_rot': rot, 'transform_trans_mm': trans,
            'max_off_identity': off_ident}



def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--node', help='V4L2 capture node for interface 0')
    ap.add_argument('--unit', type=int, default=XU_UNIT)
    ap.add_argument('--prop', type=int, default=4027)
    ap.add_argument('--size', type=int, default=152,
                    help='bytes to ask READ for (default: 4027 declares 152)')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)

    node = args.node
    if not node:
        # find_pika_nodes keys on the interface *number* (an int), and the XU
        # channel lives on interface 0. Fall back to any interface the scanner
        # exposes rather than failing, but say which one was picked.
        nodes = find_pika_nodes()
        node = (nodes.get(0) or nodes.get('0') or {}).get('capture')
        if not node and nodes:
            node = sorted(nodes.values(), key=lambda n: n['capture'])[0]['capture']
    if not node:
        print('no Pika node found on the bus', file=sys.stderr)
        return 2

    report = {'node': node, 'unit': args.unit, 'selectors': {}, 'reads': {}}
    xu = RawXu(node)
    try:
        for selector, length in sorted(scan_selectors(xu, args.unit).items()):
            report['selectors'][selector] = length
        for read_sel in sorted(s for s, n in report['selectors'].items() if n):
            report['reads']['read_sel_%d' % read_sel] = read_structure(
                xu, args.unit, 2, read_sel, report['selectors'][read_sel],
                args.prop, args.size)
    finally:
        xu.close()

    if args.json:
        for entry in report['reads'].values():
            entry.pop('data', None)
        print(json.dumps(report, indent=1))
        return 0

    print('node %s  unit %d' % (node, args.unit))
    print('\nGET_LEN per selector')
    for selector, length in sorted(report['selectors'].items()):
        print('  selector %-2d %s' % (
            selector, 'no such control' if length is None
            else '%d bytes' % length))
    print('\nREAD prop %d size %d, reply taken on each selector'
          % (args.prop, args.size))
    for key, entry in sorted(report['reads'].items()):
        if isinstance(entry.get('error'), str):
            print('  %s -> transfer failed: %s' % (key, entry['error']))
            continue
        print('  %s -> opcode %s error %s declared %s bytes %s' % (
            key, entry['opcode'], hex(entry['error']),
            entry['declared'], entry['bytes']))
        decoded = decode_camera_param(entry.get('data', b''))
        if decoded:
            print('      depth fx,fy,cx,cy %s  %dx%d' % (
                [round(v, 5) for v in decoded['depth_intrinsic'][:4]],
                decoded['depth_intrinsic'][4], decoded['depth_intrinsic'][5]))
            print('      rgb   fx,fy,cx,cy %s  %dx%d' % (
                [round(v, 5) for v in decoded['rgb_intrinsic'][:4]],
                decoded['rgb_intrinsic'][4], decoded['rgb_intrinsic'][5]))
            print('      rot max |R R^T - I| = %.3g'
                  % decoded['max_off_identity'])
            print('      trans mm %s'
                  % [round(v, 4) for v in decoded['transform_trans_mm']])
        elif entry.get('bytes'):
            print('      only %d of %d bytes reachable on this selector'
                  % (entry['bytes'], args.size))
    return 0


if __name__ == '__main__':
    sys.exit(main())

