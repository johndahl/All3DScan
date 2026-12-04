#!/usr/bin/env python3
"""Pull Pika UVC XU control traffic straight out of a Linux usbmon pcapng.

pcapng_import.py needs tshark JSON and tshark is not installed here, so this
reads the pcapng container and the usbmon record itself. Nothing is guessed:
the record layout is libpcap's pcap_usb_header_mmapped (DLT_USB_LINUX_MMAPPED,
linktype 220), which is what dumpcap writes for a usbmonN interface:

    0   u64  id            shared by the submit and the completion of one URB
    8   u8   event_type    'S' submit, 'C' complete, 'E' error
    9   u8   transfer_type 0 iso, 1 interrupt, 2 control, 3 bulk
    10  u8   endpoint
    11  u8   device_address
    12  u16  bus_id
    14  u8   setup_flag    0 => the setup header below is present
    15  u8   data_flag     0 => urb data follows the header
    16  i64  ts_sec
    24  i32  ts_usec
    28  i32  status        0 ok, -EINPROGRESS while still running
    32  u32  urb_len
    36  u32  data_len
    40  8s   setup header / iso_rec
    48  i32  interval
    52  i32  start_frame
    56  u32  xfer_flags
    60  u32  ndesc         isochronous descriptors, then the data

A control transfer is one submit plus one completion sharing `id`: the submit
carries the 8-byte setup header (and the OUT payload for a write), the
completion carries what the device returned. Pairing them is what turns 700k
events into a readable request/reply sequence.

Usage:
    python3 pcapng_usb_extract.py capture.pcapng --summary
    python3 pcapng_usb_extract.py capture.pcapng --device 9 --xu xu.json
    python3 pcapng_usb_extract.py capture.pcapng --vid 0x2BC5 --pid 0x0C0B \
        --descriptors
    python3 pcapng_usb_extract.py capture.pcapng --vid 0x2BC5 --pid 0x0C0B \
        --protocol
    python3 pcapng_usb_extract.py capture.pcapng --vid 0x2BC5 --pid 0x0C0B \
        --timeline --streams
    python3 pcapng_usb_extract.py laser.pcapng --vid 0x2BC5 --pid 0x0C0B \
        --compare speckle.pcapng
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
from typing import Any, Iterator

PCAPNG_SHB = 0x0A0D0D0A
PCAPNG_IDB = 0x00000001
PCAPNG_ISB = 0x00000004
PCAPNG_EPB = 0x00000006
PCAPNG_SPB = 0x00000003

LINKTYPE_USB_LINUX = 189
LINKTYPE_USB_LINUX_MMAPPED = 220

MMAPPED_HDR = 64
MMAPPED_FMT = '<QBBBBHBBqiiII8siiII'
LEGACY_HDR = 32
LEGACY_FMT = '<QBBBbHBBqiII8s'

URB_ISO, URB_INT, URB_CTRL, URB_BULK = 0, 1, 2, 3
XFER_NAMES = {URB_ISO: 'iso', URB_INT: 'int', URB_CTRL: 'ctrl', URB_BULK: 'bulk'}

HP_REQUEST_MAGIC = 0x4D47   # 'MG'
HP_RESPONSE_MAGIC = 0x4252  # 'BR'
HP_HEADER = struct.Struct('<HHHH')

# The vendor channel lives on the VC_EXTENSION_UNIT of interface 0 (unit id 4,
# GUID a55751a1-f3c5-4a5e-8d5a-6854b8fa2716). Everything else on the control
# pipe is ordinary UVC or standard USB, and the two have to be told apart
# before a session can be read.
XU_UNIT = 4


def iter_blocks(path: str) -> Iterator[tuple[int, bytes]]:
    """Yield (block_type, body) for every pcapng block, streaming."""
    with open(path, 'rb') as source:
        while True:
            head = source.read(8)
            if len(head) < 8:
                return
            btype, total = struct.unpack('<II', head)
            if total < 12 or total % 4:
                raise ValueError('bad pcapng block %#x length %d' % (btype, total))
            body = source.read(total - 8)
            if len(body) != total - 8:
                raise ValueError('truncated pcapng block %#x' % btype)
            yield btype, body


def iter_packets(path: str) -> Iterator[dict[str, Any]]:
    """Yield one dict per packet: interface id, microsecond timestamp, bytes.

    The interface description block is surfaced as its own record so callers
    learn the linktype before the first packet that needs it. Timestamps are
    scaled by if_tsresol, which is microseconds (0x06) for dumpcap on Linux.
    """
    scales: dict[int, float] = {}
    for btype, body in iter_blocks(path):
        if btype == PCAPNG_IDB:
            linktype, snaplen = struct.unpack('<HI', body[0:6])
            scale = _tsresol_scale(_idb_options(body))
            scales[len(scales)] = scale
            yield {'idb': True, 'linktype': linktype, 'snaplen': snaplen,
                   'ts_scale': scale}
        elif btype == PCAPNG_EPB:
            ifid, high, low, cap, orig = struct.unpack('<IIIII', body[0:20])
            ticks = (high << 32) | low
            yield {'idb': False, 'interface': ifid,
                   'ts_us': int(round(ticks * scales.get(ifid, 1e-6) * 1e6)),
                   'cap_len': cap, 'orig_len': orig,
                   'data': body[20:20 + cap]}
        elif btype == PCAPNG_SPB:
            raise ValueError('pcapng simple blocks are not supported yet')


def _idb_options(body: bytes) -> dict[int, bytes]:
    options = {}
    offset = 8
    end = len(body) - 4
    while offset + 4 <= end:
        code, size = struct.unpack('<HH', body[offset:offset + 4])
        if code == 0:
            break
        options[code & ~0x8000] = body[offset + 4:offset + 4 + size]
        offset += 4 + size + (-size % 4)
    return options


def _tsresol_scale(options: dict[int, bytes]) -> float:
    """Seconds per timestamp tick, from if_tsresol (option 9)."""
    raw = options.get(9)
    if not raw:
        return 1e-6
    code = raw[0]
    if code & 0x80:
        return 2.0 ** -(code & 0x7F)
    return 10.0 ** -code


def decode_usb_record(data: bytes, linktype: int = LINKTYPE_USB_LINUX_MMAPPED):
    """Decode one usbmon event record, or None when it is too short."""
    if linktype == LINKTYPE_USB_LINUX_MMAPPED:
        if len(data) < MMAPPED_HDR:
            return None
        (urb_id, event, xfer, endpoint, device, bus, setup_flag, data_flag,
         ts_sec, ts_usec, status, urb_len, data_len, setup, interval,
         start_frame, xfer_flags, ndesc) = struct.unpack(MMAPPED_FMT,
                                                         data[:MMAPPED_HDR])
        tail = MMAPPED_HDR + ndesc * 12 if ndesc else MMAPPED_HDR
        iso_descriptors = data[MMAPPED_HDR:tail]
    else:
        if len(data) < LEGACY_HDR:
            return None
        (urb_id, event, xfer, endpoint, device, bus, setup_flag, data_flag,
         ts_sec, ts_usec, status, urb_len, data_len, setup) = struct.unpack(
            LEGACY_FMT, data[:LEGACY_HDR])
        interval = start_frame = xfer_flags = ndesc = 0
        iso_descriptors = b''
        tail = LEGACY_HDR
    return {
        'urb_id': urb_id,
        'event': chr(event) if 32 <= event < 127 else '?',
        'xfer_type': xfer,
        'xfer': XFER_NAMES.get(xfer, 'x%d' % xfer),
        'endpoint': endpoint,
        'device': device,
        'bus': bus,
        'setup_present': setup_flag == 0,
        'data_present': data_flag == 0,
        'ts_us': ts_sec * 1_000_000 + ts_usec,
        'status': status,
        'urb_len': urb_len,
        'data_len': data_len,
        'setup': setup if setup_flag == 0 else b'',
        'interval': interval,
        'start_frame': start_frame,
        'xfer_flags': xfer_flags,
        'ndesc': ndesc,
        'iso_descriptors': iso_descriptors,
        'payload': data[tail:tail + data_len] if data_len else b'',
    }



def decode_setup(setup: bytes) -> dict[str, int] | None:
    """Split the 8-byte USB setup packet into its fields."""
    if len(setup) < 8:
        return None
    bm, breq, value, index, length = struct.unpack('<BBHHH', setup[:8])
    return {'bmRequestType': bm, 'bRequest': breq, 'wValue': value,
            'wIndex': index, 'wLength': length, 'in': int(bool(bm & 0x80)),
            'type': (bm >> 5) & 0x3, 'recipient': bm & 0x1F}


def decode_hp_frames(payload: bytes) -> tuple[list[dict[str, Any]], list[str]]:
    """Split a UVC XU payload into HP protocol frames.

    The XU buffer is a fixed 64 bytes whatever the device declares, so a
    payload is one frame plus zero padding. sizeInHalfWords counts the words
    after the fixed header, which is how the real length is recovered; a reply
    keeps its errorCode inside that count, so its payload is size*2 - 2.
    """
    frames = []
    warnings = []
    offset = 0
    while offset + 8 <= len(payload):
        magic, size_hw, opcode, req_id = HP_HEADER.unpack_from(payload, offset)
        if magic not in (HP_REQUEST_MAGIC, HP_RESPONSE_MAGIC):
            break
        if magic == HP_RESPONSE_MAGIC:
            header = 10
            declared = max(0, size_hw * 2 - 2)
        else:
            header = 8
            declared = size_hw * 2
        total = header + declared
        if offset + total > len(payload):
            warnings.append('frame at %d claims %d bytes, %d available'
                            % (offset, total, len(payload) - offset))
            total = len(payload) - offset
            declared = max(0, total - header)
        frame = {'offset': offset,
                 'magic': 'request' if magic == HP_REQUEST_MAGIC else 'reply',
                 'size_halfwords': size_hw, 'opcode': opcode,
                 'request_id': req_id, 'header': header, 'declared': declared,
                 'bytes': payload[offset:offset + total].hex()}
        if header == 10:
            frame['error'] = struct.unpack_from('<H', payload, offset + 8)[0]
        frames.append(frame)
        offset += total
    return frames, warnings


def summarize(path: str) -> dict[str, Any]:
    """Count events per device/endpoint/transfer type, plus HP opcodes seen."""
    linktype = LINKTYPE_USB_LINUX_MMAPPED
    stats: dict[tuple, dict[str, int]] = {}
    hp = {'requests': 0, 'replies': 0, 'opcodes': {}}
    events = packets = short = 0
    first_ts = last_ts = None
    for packet in iter_packets(path):
        if packet.get('idb'):
            linktype = packet['linktype']
            continue
        packets += 1
        record = decode_usb_record(packet['data'], linktype)
        if record is None:
            short += 1
            continue
        events += 1
        if first_ts is None:
            first_ts = record['ts_us']
        last_ts = record['ts_us']
        key = (record['bus'], record['device'], record['xfer'], record['endpoint'])
        entry = stats.setdefault(key, {'events': 0, 'bytes': 0, 'errors': 0})
        entry['events'] += 1
        entry['bytes'] += len(record['payload'])
        if record['status'] not in (0, -115):
            entry['errors'] += 1
        if record['xfer_type'] == URB_CTRL and record['payload']:
            for frame in decode_hp_frames(record['payload'])[0]:
                if frame['magic'] == 'request':
                    hp['requests'] += 1
                else:
                    hp['replies'] += 1
                hp['opcodes'][str(frame['opcode'])] = hp['opcodes'].get(
                    str(frame['opcode']), 0) + 1
    return {'packets': packets, 'events': events, 'short_records': short,
            'linktype': linktype, 'first_ts_us': first_ts, 'last_ts_us': last_ts,
            'duration_s': round((last_ts - first_ts) / 1e6, 3) if first_ts else 0.0,
            'devices': [{'bus': k[0], 'device': k[1], 'xfer': k[2],
                         'endpoint': '0x%02x' % k[3], **v}
                        for k, v in sorted(stats.items())],
            'hp_frames': hp}


def xu_transactions(path: str, device: int | None = None,
                    bus: int | None = None) -> list[dict[str, Any]]:
    """Pair control submits with their completions into XU transactions.

    The schema matches pcapng_import.py (request_type, request, selector,
    interface, length, data, status, timestamp_us) so whatever reads one can
    read the other; the usbmon-only extras are named for what they are.
    """
    linktype = LINKTYPE_USB_LINUX_MMAPPED
    pending: dict[int, dict[str, Any]] = {}
    done: list[dict[str, Any]] = []
    for packet in iter_packets(path):
        if packet.get('idb'):
            linktype = packet['linktype']
            continue
        record = decode_usb_record(packet['data'], linktype)
        if record is None or record['xfer_type'] != URB_CTRL:
            continue
        if device is not None and record['device'] != device:
            continue
        if bus is not None and record['bus'] != bus:
            continue
        if record['event'] in ('S', 'E'):
            tx = {'urb_id': record['urb_id'], 'bus': record['bus'],
                  'device': record['device'], 'endpoint': record['endpoint'],
                  'timestamp_us': record['ts_us'], 'submit_status': record['status'],
                  'setup': decode_setup(record['setup']),
                  'out_data': record['payload'].hex(), 'in_data': '',
                  'status': None}
            if tx['setup'] is None:
                done.append(tx)
            else:
                pending[record['urb_id']] = tx
            continue
        tx = pending.pop(record['urb_id'], None)
        if tx is None:
            # A completion whose submit fell outside the capture window.
            tx = {'urb_id': record['urb_id'], 'bus': record['bus'],
                  'device': record['device'], 'endpoint': record['endpoint'],
                  'timestamp_us': record['ts_us'], 'submit_status': None,
                  'setup': None, 'out_data': '', 'in_data': '', 'status': None}
        tx['status'] = record['status']
        tx['complete_ts_us'] = record['ts_us']
        if record['payload']:
            tx['in_data'] = record['payload'].hex()
        done.append(tx)
    done.extend(pending.values())
    done.sort(key=lambda item: item['timestamp_us'])
    for tx in done:
        setup = tx['setup'] or {}
        tx['request_type'] = setup.get('bmRequestType')
        tx['request'] = setup.get('bRequest')
        tx['wValue'] = setup.get('wValue')
        tx['wIndex'] = setup.get('wIndex')
        tx['length'] = setup.get('wLength')
        tx['selector'] = (tx['wValue'] >> 8) if tx['wValue'] is not None else None
        tx['interface'] = (tx['wIndex'] & 0xFF) if tx['wIndex'] is not None else None
        tx['unit'] = (tx['wIndex'] >> 8) if tx['wIndex'] is not None else None
        tx['direction'] = ('get' if tx['request_type'] == 0xA1 else
                           'set' if tx['request_type'] == 0x21 else None)
        tx['frames'] = decode_hp_frames(bytes.fromhex(tx['out_data']))[0] if tx['out_data'] else []
        tx['replies'] = decode_hp_frames(bytes.fromhex(tx['in_data']))[0] if tx['in_data'] else []
        tx['data'] = tx['out_data'] or tx['in_data']
    return done


# ---------------------------------------------------------------------------
# USB descriptors
# ---------------------------------------------------------------------------
#
# The device's shape - how many streaming interfaces, which FOURCCs, which
# frame rates, which bulk endpoints - is ordinary control traffic in the same
# capture (GET_DESCRIPTOR, bRequest 0x06), so no second capture is needed.
# Two things about the Pika's tree change how the rest of it is read:
#
#   * The HP channel is addressed to wIndex 0x0400 - unit id 4 on interface 0.
#     Unit id 4 is the 0x24/0x06 extension-unit descriptor, whose GUID in byte
#     order is a15157a5-c5f3-5e4a-8d5a-6854b8fa2716: the UVC Processing Unit
#     GUID prefix with a vendor tail. The 0x24/0x0d entries in the streaming
#     interfaces are 6-byte stubs with no GUID, so the unit the traffic names
#     is the one on the control interface.
#   * The frame descriptors are not the book layout; see _decode_frame.

USB_DEVICE_DESCRIPTOR = 1
USB_CONFIG_DESCRIPTOR = 2
USB_STRING_DESCRIPTOR = 3
USB_INTERFACE_DESCRIPTOR = 4
USB_ENDPOINT_DESCRIPTOR = 5
USB_ASSOCIATION_DESCRIPTOR = 0x0B
USB_CS_INTERFACE = 0x24
USB_CS_ENDPOINT = 0x25

ENDPOINT_TRANSFER = {0: 'control', 1: 'isochronous', 2: 'bulk', 3: 'interrupt'}

# UVC 1.0 numbering. The Pika's VC interface carries 0x01, 0x02, 0x03, 0x05,
# 0x06 and 0x0d, and only the header is the size the book says - the input
# terminal is 18 bytes where the book says 17, the processing unit 12 where it
# says 13 - so anything not recognised is reported by number plus raw bytes
# rather than guessed at.
VC_SUBTYPE_NAMES = {0x01: 'VC_HEADER', 0x02: 'VC_INPUT_TERMINAL',
                    0x03: 'VC_OUTPUT_TERMINAL', 0x04: 'VC_SELECTOR_UNIT',
                    0x05: 'VC_PROCESSING_UNIT', 0x06: 'VC_EXTENSION_UNIT',
                    0x0d: 'VC_EXTENSION_UNIT'}
VS_SUBTYPE_NAMES = {0x01: 'VS_INPUT_HEADER', 0x02: 'VS_OUTPUT_HEADER',
                    0x03: 'VS_STILL_IMAGE_FRAME', 0x04: 'VS_FORMAT_UNCOMPRESSED',
                    0x05: 'VS_FRAME_UNCOMPRESSED', 0x06: 'VS_FORMAT_MJPEG',
                    0x07: 'VS_FRAME_MJPEG', 0x0a: 'VS_COLORFORMATS',
                    0x0d: 'VS_EXTENSION_UNIT'}


def _u16(d: bytes, at: int) -> int:
    return d[at] | (d[at + 1] << 8)


def _u32(d: bytes, at: int) -> int:
    return int.from_bytes(d[at:at + 4], 'little')


def _decode_frame(d: bytes) -> dict[str, Any]:
    """VS_FRAME_UNCOMPRESSED / VS_FRAME_MJPEG.

    The book (UVC 1.0) fixed part is 23 bytes: index, capabilities, wWidth,
    wHeight, dwFrameInterval, dwVideoBitRate, dwBitsPerFrame,
    bDefaultFrameInterval (u8), bFrameIntervalType (u8), then the intervals.
    The Pika's are 26: the default interval is a u32 at 21 and the count is
    the byte at 25. Both readings are tried and the one whose count reproduces
    the declared bLength wins, so a book-shaped capture still decodes and a
    vendor-shaped one is not read as three intervals of bit-rate fields.
    """
    out = {'index': d[3], 'capabilities': d[4], 'width': _u16(d, 5),
           'height': _u16(d, 7), 'dw_frame_interval': _u32(d, 9),
           'dw_video_bit_rate': _u32(d, 13), 'dw_bits_per_frame': _u32(d, 17)}
    for fixed, count_at, default_at, width in ((26, 25, 21, 4), (23, 22, 21, 1)):
        count = d[count_at]
        if count and fixed + 4 * count == len(d):
            out['default_frame_interval'] = int.from_bytes(
                d[default_at:default_at + width], 'little')
            out['intervals'] = [_u32(d, fixed + 4 * i) for i in range(count)]
            out['layout'] = 'vendor-u32-default' if width == 4 else 'uvc-1.0'
            return out
    # No count byte explains bLength; report what is there rather than
    # inventing an interval list.
    out['intervals'] = []
    out['layout'] = 'unknown'
    return out


def decode_config_descriptor(blob: bytes) -> dict[str, Any]:
    """Split one config descriptor into interfaces, endpoints and UVC blocks.

    Descriptors are walked by bLength, so an unrecognised block is carried
    through as raw hex instead of desynchronising the walk.
    """
    if len(blob) < 9 or blob[1] != USB_CONFIG_DESCRIPTOR:
        raise ValueError('not a config descriptor (%s)' % blob[:9].hex())
    config = {'w_total_length': _u16(blob, 2), 'b_num_interfaces': blob[4],
              'bm_attributes': blob[5], 'b_max_power_ma': blob[6] * 2,
              'captured': len(blob)}
    interfaces: list[dict[str, Any]] = []
    associations: list[dict[str, int]] = []
    current: dict[str, Any] | None = None
    offset = 9
    while offset + 2 <= len(blob):
        size = blob[offset]
        dtype = blob[offset + 1]
        if size < 2 or offset + size > len(blob):
            config['truncated_at'] = offset
            break
        d = blob[offset:offset + size]
        if dtype == USB_INTERFACE_DESCRIPTOR:
            current = {'number': d[2], 'alternate': d[3], 'num_endpoints': d[4],
                       'class': d[5], 'subclass': d[6], 'protocol': d[7],
                       'i_interface': d[8] if len(d) > 8 else 0,
                       'endpoints': [], 'class_specific': []}
            interfaces.append(current)
        elif dtype == USB_ENDPOINT_DESCRIPTOR and current is not None:
            current['endpoints'].append(
                {'address': d[2], 'transfer': ENDPOINT_TRANSFER.get(d[3] & 0x03),
                 'attributes': d[3], 'max_packet': _u16(d, 4) & 0x07FF,
                 'interval': d[6] if len(d) > 6 else 0})
        elif dtype == USB_ASSOCIATION_DESCRIPTOR:
            associations.append(
                {'first_interface': d[2], 'interface_count': d[3],
                 'function_class': d[4], 'function_subclass': d[5],
                 'function_protocol': d[6], 'i_function': d[7]})
        elif dtype == USB_CS_INTERFACE and current is not None:
            names = (VS_SUBTYPE_NAMES if current['subclass'] == 2
                     else VC_SUBTYPE_NAMES)
            subtype = d[2]
            block: dict[str, Any] = {'subtype': subtype,
                                     'name': names.get(subtype, 'CS_INTERFACE'),
                                     'length': size}
            if subtype == 0x01 and current['subclass'] == 1 and size >= 5:
                block['bcd_uvc'] = '0x%04x' % _u16(d, 3)
            elif subtype == 0x01 and current['subclass'] == 2 and size >= 7:
                block['num_formats'] = d[3]
                block['terminal_link'] = d[4]
                # Reported raw: the Pika's bytes here are 0x0081 / 0x0182, not
                # the endpoint address, which the endpoint descriptors give.
                block['w_endpoint'] = '0x%04x' % _u16(d, 5)
            elif subtype == 0x04 and size >= 23:
                block['format_index'] = d[3]
                block['num_frame_descriptors'] = d[4]
                block['fourcc'] = d[5:9].decode('latin1').strip()
                block['bits_per_pixel'] = d[21]
                block['default_frame_index'] = d[22]
            elif subtype == 0x06 and current['subclass'] == 2 and size >= 7:
                block['format_index'] = d[3]
                block['num_frame_descriptors'] = d[4]
            elif subtype in (0x05, 0x07) and size >= 23:
                block.update(_decode_frame(d))
            elif subtype == 0x06 and current['subclass'] == 1 and size >= 20:
                # A unit with a GUID: bUnitID, then guidProcType/extension code.
                block['unit_id'] = d[3]
                block['guid'] = '%08x-%04x-%04x-%s' % (
                    _u32(d, 4), _u16(d, 8), _u16(d, 10), d[12:20].hex())
            block['raw'] = d.hex()
            current['class_specific'].append(block)
        elif dtype == USB_CS_ENDPOINT and current is not None:
            current['class_specific'].append(
                {'subtype': d[2], 'name': 'CS_ENDPOINT', 'length': size,
                 'raw': d.hex()})
        offset += size
    config['interfaces'] = interfaces
    config['associations'] = associations
    return config


def decode_string_descriptor(blob: bytes) -> str:
    """A USB string descriptor (type 3) is UTF-16LE without a terminator."""
    if len(blob) < 2 or blob[1] != USB_STRING_DESCRIPTOR:
        return ''
    return blob[2:_u16(blob, 0) or len(blob)].decode('utf-16-le', 'replace')


def usb_descriptors(path: str, device: int | None = None,
                    bus: int | None = None) -> dict[str, Any]:
    """Collect the descriptor tree out of the capture's control transfers.

    Fragmented reads are merged per (device, type, index): a config descriptor
    asked for in two URBs is stitched before it is parsed, because a half-tree
    parses cleanly and quietly loses the second interface.
    """
    fragments: dict[tuple[int, int, int], list[tuple[int, bytes]]] = {}
    for tx in xu_transactions(path, device=device, bus=bus):
        if tx['request'] != 6 or not tx['in_data']:
            continue
        payload = bytes.fromhex(tx['in_data'])
        if len(payload) < 2:
            continue
        key = (tx['device'], payload[1], (tx['wValue'] or 0) & 0xFF)
        fragments.setdefault(key, []).append((tx['timestamp_us'], payload))
    result: dict[str, Any] = {'devices': {}, 'strings': {}, 'configs': [],
                              'errors': []}
    for (address, dtype, index), parts in sorted(fragments.items()):
        parts.sort()
        if dtype == USB_DEVICE_DESCRIPTOR:
            blob = parts[0][1]
            if len(blob) >= 18:
                result['devices'][address] = {
                    'bcd_usb': '0x%04x' % _u16(blob, 2),
                    'class': '%d.%d.%d' % (blob[4], blob[5], blob[6]),
                    'vendor_id': _u16(blob, 8), 'product_id': _u16(blob, 10),
                    'bcd_device': '0x%04x' % _u16(blob, 12),
                    'i_manufacturer': blob[14], 'i_product': blob[15],
                    'i_serial_number': blob[16],
                    'num_configurations': blob[17]}
        elif dtype == USB_CONFIG_DESCRIPTOR:
            longest = max(parts, key=lambda p: len(p[1]))[1]
            declared = _u16(longest, 2) if len(longest) >= 4 else 0
            if declared and len(longest) >= declared:
                # Enumeration asks for 9 bytes first and the whole descriptor
                # second. Concatenating those two reads duplicates the header
                # and shifts every interface after it.
                blob, stitched = longest[:declared], False
            else:
                blob, stitched = b''.join(p[1] for p in parts), True
            try:
                config = decode_config_descriptor(blob)
            except ValueError as exc:
                result['errors'].append(str(exc))
                continue
            config['device'] = address
            config['fragments'] = len(parts)
            config['stitched'] = stitched
            result['configs'].append(config)
        elif dtype == USB_STRING_DESCRIPTOR:
            result['strings']['%d:%d' % (address, index)] = (
                decode_string_descriptor(b''.join(p[1] for p in parts)))
    return result


def find_device(descriptors: dict[str, Any], vid: int, pid: int) -> int | None:
    """The USB device address whose device descriptor carries this vid/pid."""
    for address, info in descriptors.get('devices', {}).items():
        if info['vendor_id'] == vid and info['product_id'] == pid:
            return address
    return None


def _format_uvc_block(block: dict[str, Any]) -> list[str]:
    if 'fourcc' in block:
        return ['      fmt %d %s  %d frames  %d bpp  default frame %d'
                % (block['format_index'], block['fourcc'],
                   block['num_frame_descriptors'], block['bits_per_pixel'],
                   block['default_frame_index'])]
    if 'intervals' in block:
        rates = ', '.join('%.2f' % (1e7 / value) for value in block['intervals']
                          if value)
        return ['      frame %d %dx%d  layout %s  %d intervals: %s'
                % (block['index'], block['width'], block['height'],
                   block['layout'], len(block['intervals']), rates)]
    if 'unit_id' in block:
        return ['      %s subtype 0x%02x unit %d guid %s'
                % (block['name'], block['subtype'], block['unit_id'],
                   block['guid'])]
    if 'bcd_uvc' in block:
        return ['      %s  bcdUVC %s' % (block['name'], block['bcd_uvc'])]
    if 'num_formats' in block:
        return ['      %s  formats %d  terminal link %d  wEndpoint %s'
                % (block['name'], block['num_formats'], block['terminal_link'],
                   block['w_endpoint'])]
    if 'format_index' in block:
        return ['      %s  fmt %d  %d frames'
                % (block['name'], block['format_index'],
                   block['num_frame_descriptors'])]
    return ['      %s subtype 0x%02x len %d %s'
            % (block['name'], block['subtype'], block['length'], block['raw'])]


def format_descriptors(descriptors: dict[str, Any]) -> str:
    lines: list[str] = []
    for address, info in sorted(descriptors.get('devices', {}).items()):
        lines.append('device %d  vid %04x pid %04x  bcd_device %s  bcd_usb %s'
                     '  class %s'
                     % (address, info['vendor_id'], info['product_id'],
                        info['bcd_device'], info['bcd_usb'], info['class']))
    strings = descriptors.get('strings', {})
    for config in descriptors.get('configs', []):
        lines.append('config on device %d: %d interfaces, %d of %d bytes,'
                     ' %d mW'
                     % (config['device'], config['b_num_interfaces'],
                        config['captured'], config['w_total_length'],
                        config['b_max_power_ma']))
        for association in config['associations']:
            lines.append('  IAD if %d +%d class %d.%d.%d'
                         % (association['first_interface'],
                            association['interface_count'],
                            association['function_class'],
                            association['function_subclass'],
                            association['function_protocol']))
        for interface in config['interfaces']:
            label = strings.get('%d:%d' % (config['device'],
                                           interface['i_interface']), '')
            lines.append('  IF %d alt %d  class %d.%d.%d  %s'
                         % (interface['number'], interface['alternate'],
                            interface['class'], interface['subclass'],
                            interface['protocol'], label))
            for block in interface['class_specific']:
                lines.extend(_format_uvc_block(block))
            for endpoint in interface['endpoints']:
                lines.append('      EP %02x %s maxpacket %d interval %d'
                             % (endpoint['address'], endpoint['transfer'],
                                endpoint['max_packet'], endpoint['interval']))
    for error in descriptors.get('errors', []):
        lines.append('  ! %s' % error)
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# HP protocol table
# ---------------------------------------------------------------------------
#
# Opcode names mirror tools/probe_pika_protocol.py, which is the source of
# truth for what each number means on the wire.


HP_OPCODE_NAMES = {
    1: 'GET_PROPERTY', 2: 'SET_PROPERTY', 3: 'GET_STRUCTURE_DATA',
    5: 'HEARTBEAT_AND_STATE', 17: 'INIT_READ_RAW_DATA', 18: 'READ_RAW_DATA',
    19: 'FINISH_READ_RAW_DATA', 26: 'GET_COMMAND_VERSION_V1_1',
    27: 'GET_STRUCTURE_DATA_V1_1', 28: 'SET_STRUCTURE_DATA_V1_1',
    29: 'INIT_READ_STRUCT_DATA_LIST_V1_1',
    30: 'READ_STRUCT_DATA_LIST_V1_1', 31: 'FINISH_READ_STRUCT_DATA_LIST_V1_1',
    0xFE: 'GET_PROTOCOL_VERSION',
    # Not an SDK name: the SDK's opcode table has no entry for 25. The name is
    # ours, from what the capture shows it doing - an addressed read of a
    # device-side parameter window. See _hp_frame_summary below.
    25: 'READ_PARAM_STORE',
}


def hp_property_table(transactions: list[dict[str, Any]],
                      selector: int = 2) -> dict[str, Any]:
    """Fold the HP traffic into a property table.

    Only the vendor channel is read (bmRequestType 0x21/0xa1 carrying the
    given XU selector); UVC probe/commit and the other units are left to
    usb_descriptors().

    Requests and replies are matched by the u16 request id, oldest reply
    first. They are not in one transaction and they do not share a selector:
    the host writes the frame with SET_CUR (0x21) on selector 2 and reads the
    answer back with GET_CUR (0x81) on whichever of selectors 1, 2 and 3 the
    reply is queued on. Pairing them positionally or filtering the reply by
    selector would drop every answer and report an empty table.
    """
    table: dict[str, Any] = {'properties': {}, 'structures': {}, 'other': {},
                             'errors': {}, 'unanswered': 0}
    waiting: dict[int, list[dict[str, Any]]] = {}
    for tx in transactions:
        for frame in tx['replies']:
            waiting.setdefault(frame['request_id'], []).append(frame)
    for tx in transactions:
        if tx.get('request_type') != 0x21 or tx.get('selector') != selector:
            continue
        for frame in tx['frames']:
            queue = waiting.get(frame['request_id'])
            reply = queue.pop(0) if queue else None
            if reply is None:
                table['unanswered'] += 1
            opcode = frame['opcode']
            body = bytes.fromhex(frame['bytes'])[8:]
            if opcode == 1 and len(body) >= 4:
                _record_get(table, _u32(body, 0), reply, tx['timestamp_us'])
            elif opcode == 2 and len(body) >= 8:
                _record_set(table, _u32(body, 0), _u32(body, 4), reply,
                            tx['timestamp_us'])
            elif opcode in (26, 27, 28, 29, 30, 31) and len(body) >= 4:
                _record_structure(table, opcode, body, reply)
            else:
                key = '%d %s' % (opcode, HP_OPCODE_NAMES.get(opcode, '?'))
                table['other'][key] = table['other'].get(key, 0) + 1
    return table


def _reply_data(frame: dict[str, Any] | None) -> bytes:
    """The declared content of a reply, padding excluded."""
    if frame is None:
        return b''
    raw = bytes.fromhex(frame['bytes'])
    return raw[10:10 + frame['declared']]


def _record_get(table: dict[str, Any], prop: int, reply: dict[str, Any] | None,
                ts: int) -> None:
    entry = table['properties'].setdefault(prop, {'gets': 0, 'sets': 0,
                                                  'ranges': [], 'set_values': []})
    entry['gets'] += 1
    if reply and reply.get('error'):
        table['errors']['get %d' % prop] = reply['error']
        return
    data = _reply_data(reply)
    if len(data) >= 20:
        entry['ranges'].append(list(struct.unpack('<5i', data[:20])))


def _record_set(table: dict[str, Any], prop: int, value: int,
                reply: dict[str, Any] | None, ts: int) -> None:
    entry = table['properties'].setdefault(prop, {'gets': 0, 'sets': 0,
                                                  'ranges': [], 'set_values': []})
    entry['sets'] += 1
    entry['set_values'].append([ts, value])
    if reply and reply.get('error'):
        table['errors']['set %d' % prop] = reply['error']


def _record_structure(table: dict[str, Any], opcode: int, body: bytes,
                      reply: dict[str, Any] | None) -> None:
    prop = _u32(body, 0)
    entry = table['structures'].setdefault(
        prop, {'command_version': None, 'declared_size': None, 'pages': []})
    data = _reply_data(reply)
    if opcode == 26 and len(data) >= 2:
        entry['command_version'] = _u16(data, 0)
    elif opcode == 28:
        # A structure write carries its bytes in the request, not the reply,
        # and they sit behind a 2-byte command version like the reads do.
        entry['command_version'] = _u16(body, 4) if len(body) >= 6 else None
        entry['pages'].append({'offset': 0, 'size': max(0, len(body) - 6),
                               'returned': max(0, len(body) - 6),
                               'data': body[6:].hex()})
    elif opcode == 29 and len(data) >= 6:
        entry['command_version'] = _u16(data, 0)
        entry['declared_size'] = _u32(data, 2)
    elif opcode == 30 and len(body) >= 12:
        entry['pages'].append({'offset': _u32(body, 4), 'size': _u32(body, 8),
                               'returned': len(data), 'data': data.hex()})
    elif opcode == 27:
        # The legacy single-shot read has no offset field; its reply carries a
        # 2-byte command version ahead of the bytes.
        entry['pages'].append({'offset': 0, 'size': max(0, len(data) - 2),
                               'returned': len(data), 'data': data.hex()})


def format_property_table(table: dict[str, Any]) -> str:
    lines: list[str] = ['scalar properties (GET_PROPERTY / SET_PROPERTY)',
                        '  %8s %5s %5s  current,max,min,default,step as raw'
                        ' int32 (some properties carry float32 bits)'
                        % ('prop', 'gets', 'sets')]
    for prop in sorted(table['properties']):
        entry = table['properties'][prop]
        ranges = sorted({tuple(r) for r in entry['ranges']})
        shown = ' | '.join(','.join(str(v) for v in r) for r in ranges)
        sets = ','.join(str(item[1]) for item in entry['set_values'])
        lines.append('  %8d %5d %5d  %s%s'
                     % (prop, entry['gets'], entry['sets'], shown,
                        ('   set-> ' + sets) if sets else ''))
    lines.append('structure properties (opcodes 26/27/29/30/31)')
    for prop in sorted(table['structures']):
        entry = table['structures'][prop]
        pages = ', '.join('%d+%d->%d' % (page['offset'], page['size'],
                                         page['returned'])
                          for page in entry['pages'])
        lines.append('  %8d  cmdVer %s  size %s  pages %s'
                     % (prop, entry['command_version'], entry['declared_size'],
                        pages or '-'))
    if table['other']:
        lines.append('other opcodes')
        for key in sorted(table['other'], key=lambda k: int(k.split()[0])):
            lines.append('  %-42s %d' % (key, table['other'][key]))
    if table['errors']:
        lines.append('device errors (operation -> error code)')
        for key in sorted(table['errors']):
            lines.append('  %-42s 0x%04x' % (key, table['errors'][key]))
    if table['unanswered']:
        lines.append('requests with no reply in this capture: %d'
                     % table['unanswered'])
    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Session timeline
# ---------------------------------------------------------------------------
#
# A property table says which properties a session touched; it does not say in
# what order, and the order is the whole difference between two startups that
# touch most of the same properties. This walks every control transaction of
# the device in capture order and names it - the request, the interface and
# unit it is addressed to, and when the payload is an HP frame the opcode and
# the property it carries - and pairs that with when each data endpoint
# actually started and stopped carrying bytes, because the stream is what all
# of the control traffic exists to set up.
#
# Two things only show up this way:
#   * the UVC stream negotiation (SET_CUR on the streaming interface's
#     VS_PROBE_AND_COMMIT selector, then the commit on VS_COMMIT_AND_WAIT),
#     including which streaming interface the session ended up taking frames
#     from - the Pika has two, interface 1 and interface 3;
#   * the writes that are not HP at all, in particular SET_CUR on the
#     processing unit, which the official app ramps during a scan.

STANDARD_REQUEST_NAMES = {
    0x00: 'GET_STATUS', 0x01: 'CLEAR_FEATURE', 0x02: 'SET_FEATURE',
    0x05: 'SET_ADDRESS', 0x06: 'GET_DESCRIPTOR', 0x07: 'SET_DESCRIPTOR',
    0x09: 'SET_CONFIGURATION', 0x0A: 'GET_CONFIGURATION',
    0x0B: 'SET_INTERFACE', 0x0C: 'GET_INTERFACE', 0x0D: 'SYNCH_FRAME',
}
UVC_CLASS_REQUEST_NAMES = {
    0x01: 'SET_CUR', 0x81: 'GET_CUR', 0x82: 'GET_MIN', 0x83: 'GET_MAX',
    0x84: 'GET_RES', 0x85: 'GET_LEN', 0x86: 'GET_INFO', 0x87: 'GET_DEF',
}
VS_COMMIT_SELECTORS = {1: 'VS_PROBE_AND_COMMIT', 2: 'VS_COMMIT_AND_WAIT',
                       3: 'VS_COMMIT'}


def uvc_selector_name(unit: int, selector: int) -> str:
    """The selector's name, which only means something per unit type.

    Selectors 1, 2 and 3 are the probe/commit trio on the video streaming
    terminal, which is unit 0. The same numbers on a terminal or processing
    unit are a different namespace - this device has both, and the official app
    writes them - so anything else keeps its number rather than borrowing a
    streaming name.
    """
    if unit == 0:
        return VS_COMMIT_SELECTORS.get(selector, 'sel%d' % selector)
    return 'sel%d' % selector

# UVC 1.1 video_probe_and_commit_control: bmHint, bFormatIndex, bFrameIndex,
# dwFrameInterval, wHeight, dwBytesPerFrame, wBitsPerSample, bInterface,
# bEndpoint, wMaxTransferSize - 20 bytes. The Pika answers with 26, so the 6
# bytes past the standard fields are the ones the spec reserves and the
# firmware puts to use: zero in a probe, non-zero in a committed stream, and
# different per streaming interface.
PROBE_COMMIT = struct.Struct('<HBBIHIHBBH')
# OBDepthWorkMode_Internal from the Orbbec SDK: the mode the app selects by
# writing property 1043 with opcode 28.
WORK_MODE_RECORD = struct.Struct('<16s32sI')


def decode_probe_commit(payload: bytes) -> dict[str, Any]:
    """The stream a SET_CUR on a VS commit selector asks for."""
    if len(payload) < PROBE_COMMIT.size:
        return {}
    (hint, fmt, frame, interval, height, bytes_per_frame, bits, interface,
     endpoint, max_transfer) = PROBE_COMMIT.unpack(payload[:PROBE_COMMIT.size])
    return {'bm_hint': hint, 'format_index': fmt, 'frame_index': frame,
            'interval_us': interval,
            'fps': round(1e6 / interval, 2) if interval else None,
            'height': height, 'bytes_per_frame': bytes_per_frame,
            'bits_per_sample': bits, 'stream_interface': interface,
            'stream_endpoint': endpoint, 'max_transfer_size': max_transfer,
            'vendor': payload[PROBE_COMMIT.size:].hex()}


def decode_work_mode(body: bytes) -> dict[str, Any]:
    """The work-mode record the app writes to property 1043.

    The 52-byte SDK struct arrives behind the same 2-byte command version the
    structure reads use, so the payload after the property id is 54 bytes:
    command version, 16-byte mode checksum, 32-byte name, option code. The
    checksum is not invented by the app - it is copied from the mode list the
    device published, which is what makes the write acceptable.
    """
    record = body[2:2 + WORK_MODE_RECORD.size]
    if len(record) < WORK_MODE_RECORD.size:
        return {}
    checksum, name, option = WORK_MODE_RECORD.unpack(record)
    return {'command_version': _u16(body, 0), 'checksum': checksum.hex(),
            'name': name.split(b'\0')[0].decode('ascii', 'replace'),
            'option_code': option}


def _hp_frame_summary(frame: dict[str, Any]) -> dict[str, Any]:
    """What one HP frame asks for, as fields that can be printed and diffed."""
    body = bytes.fromhex(frame['bytes'])[frame['header']:]
    opcode = frame['opcode']
    out = {'opcode': opcode,
           'name': HP_OPCODE_NAMES.get(opcode, 'OPCODE_%d' % opcode),
           'request_id': frame['request_id'], 'declared': frame['declared']}
    if frame.get('error'):
        out['error'] = frame['error']
    if len(body) >= 4 and opcode != 25:
        out['property_id'] = _u32(body, 0)
    if opcode == 2 and len(body) >= 8:
        out['value'] = _u32(body, 4)
    elif opcode == 30 and len(body) >= 12:
        out['offset'], out['size'] = _u32(body, 4), _u32(body, 8)
    elif opcode == 28:
        out['work_mode'] = decode_work_mode(body[4:])
    elif opcode == 25 and len(body) >= 6:
        # Not in the SDK's opcode table, and it carries no property id: the
        # first word is a byte address and the half-word count after it is
        # exactly the reply size, so this is a paged read of device memory.
        out['address'] = _u32(body, 0)
        out['size'] = _u16(body, 4) * 2
    return out


def control_timeline(path: str, device: int | None = None,
                     bus: int | None = None) -> list[dict[str, Any]]:
    """Every control transaction of one device, in the order it happened."""
    timeline: list[dict[str, Any]] = []
    for tx in xu_transactions(path, device=device, bus=bus):
        entry: dict[str, Any] = {'timestamp_us': tx['timestamp_us'],
                                 'interface': tx['interface'], 'unit': tx['unit'],
                                 'selector': tx['selector'], 'status': tx['status'],
                                 'out_bytes': len(bytes.fromhex(tx['out_data'])),
                                 'in_bytes': len(bytes.fromhex(tx['in_data']))}
        request = tx['request']
        if request is None:
            entry['kind'] = 'unparsed'
            timeline.append(entry)
            continue
        if ((tx['request_type'] or 0) & 0x60) == 0:
            entry['kind'] = 'standard'
            entry['request'] = STANDARD_REQUEST_NAMES.get(request,
                                                           '0x%02x' % request)
            entry['wValue'] = tx['wValue']
        else:
            entry['kind'] = 'hp' if tx['unit'] == XU_UNIT else 'uvc'
            entry['request'] = UVC_CLASS_REQUEST_NAMES.get(request,
                                                           '0x%02x' % request)
        if (entry['kind'] == 'uvc' and request == 0x01 and tx['unit'] == 0
                and tx['selector'] in VS_COMMIT_SELECTORS):
            entry['stream'] = decode_probe_commit(bytes.fromhex(tx['out_data']))
        if tx['frames']:
            entry['frames'] = [_hp_frame_summary(frame)
                               for frame in tx['frames']]
        if tx['replies']:
            entry['replies'] = [_hp_frame_summary(frame)
                                for frame in tx['replies']]
        timeline.append(entry)
    return timeline


def stream_activity(path: str, device: int | None = None, bus: int | None = None,
                    gap_s: float = 0.5) -> list[dict[str, Any]]:
    """When each data endpoint really carried bytes, and where it stopped.

    Only completions carry data on an IN endpoint, so the submits are skipped;
    a gap longer than gap_s is a stream that stopped, which is how a session
    that re-negotiates mid-capture shows up.
    """
    linktype = LINKTYPE_USB_LINUX_MMAPPED
    seen: dict[tuple, dict[str, Any]] = {}
    for packet in iter_packets(path):
        if packet.get('idb'):
            linktype = packet['linktype']
            continue
        record = decode_usb_record(packet['data'], linktype)
        if record is None or record['xfer_type'] == URB_CTRL:
            continue
        if device is not None and record['device'] != device:
            continue
        if bus is not None and record['bus'] != bus:
            continue
        if record['event'] not in ('C', 'E') or not record['payload']:
            continue
        key = (record['bus'], record['device'], record['xfer_type'],
               record['endpoint'])
        entry = seen.get(key)
        if entry is None:
            entry = {'bus': record['bus'], 'device': record['device'],
                     'transfer': XFER_NAMES[record['xfer_type']],
                     'endpoint': '0x%02x' % record['endpoint'], 'gaps': [],
                     'first_ts_us': record['ts_us'], 'transfers': 0,
                     'bytes': 0, 'last_ts_us': record['ts_us']}
            seen[key] = entry
        elif (record['ts_us'] - entry['last_ts_us']) / 1e6 >= gap_s:
            entry['gaps'].append({'from_ts_us': entry['last_ts_us'],
                                  'to_ts_us': record['ts_us'],
                                  'duration_s': round(
                                      (record['ts_us'] - entry['last_ts_us'])
                                      / 1e6, 3)})
        entry['last_ts_us'] = record['ts_us']
        entry['transfers'] += 1
        entry['bytes'] += len(record['payload'])
    return sorted(seen.values(), key=lambda item: item['first_ts_us'])


def timeline_keys(entry: dict[str, Any]) -> list[str]:
    """The identity of one transaction, for comparing two sessions."""
    if entry['kind'] == 'hp':
        keys = ['op %d %s prop %s' % (frame['opcode'], frame['name'],
                                      frame.get('property_id', '-'))
                for frame in entry.get('frames', [])]
        keys += ['reply op %d %s' % (frame['opcode'], frame['name'])
                 for frame in entry.get('replies', [])]
        if keys:
            return keys
        # A poll on the vendor channel that carried no frame at all: GET_INFO
        # asks whether an answer is queued, GET_LEN how long it is.
        return ['%s if%s unit%s sel%s' % (entry['request'], entry['interface'],
                                          entry['unit'], entry['selector'])]
    if entry['kind'] == 'uvc':
        selector = uvc_selector_name(entry['unit'], entry['selector'])
        return ['%s if%s unit%s %s' % (entry['request'], entry['interface'],
                                       entry['unit'], selector)]
    if entry['kind'] == 'standard':
        return ['%s val 0x%04x' % (entry['request'], entry.get('wValue') or 0)]
    return ['unparsed']


def timeline_signature(timeline: list[dict[str, Any]]) -> dict[str, dict]:
    """Count each kind of transaction and remember when it first appeared."""
    signature: dict[str, dict] = {}
    for entry in timeline:
        for key in timeline_keys(entry):
            item = signature.setdefault(
                key, {'count': 0, 'first_ts_us': entry['timestamp_us'],
                      'last_ts_us': entry['timestamp_us']})
            item['count'] += 1
            item['last_ts_us'] = entry['timestamp_us']
    return signature


def compare_signatures(first: dict[str, dict],
                       second: dict[str, dict]) -> dict[str, Any]:
    """What one session does that the other does not."""
    return {'only_in_first': {key: first[key] for key in sorted(first)
                              if key not in second},
            'only_in_second': {key: second[key] for key in sorted(second)
                               if key not in first},
            'shared': {key: {'first': first[key]['count'],
                             'second': second[key]['count']}
                       for key in sorted(set(first) & set(second))}}


def format_timeline(timeline: list[dict[str, Any]],
                    streams: list[dict[str, Any]] | None = None,
                    t0: int | None = None) -> str:
    """One line per control transaction, then when the data endpoints ran."""
    stamps = [entry['timestamp_us'] for entry in timeline]
    stamps += [item['first_ts_us'] for item in (streams or [])]
    base = t0 if t0 is not None else (min(stamps) if stamps else 0)
    lines: list[str] = []
    for entry in timeline:
        parts = ['t+%8.3f' % ((entry['timestamp_us'] - base) / 1e6),
                 {'standard': 'std', 'uvc': 'uvc', 'hp': 'xu'}.get(
                     entry['kind'], entry['kind'])]
        if entry['kind'] == 'standard':
            parts.append('%-17s val 0x%04x' % (entry['request'],
                                               entry.get('wValue') or 0))
        elif entry['kind'] in ('uvc', 'hp'):
            parts.append('%-8s if%s unit%s sel%s' % (entry['request'],
                                                     entry['interface'],
                                                     entry['unit'],
                                                     entry['selector']))
            stream = entry.get('stream')
            if stream:
                parts.append('%s fmt %s frame %s %s'
                             % (uvc_selector_name(entry['unit'],
                                                  entry['selector']),
                                stream['format_index'], stream['frame_index'],
                                ('%.2f fps' % stream['fps'])
                                if stream['fps'] else '-'))
        else:
            parts.append('no setup header in this capture window')
        if entry['out_bytes'] and not entry.get('frames'):
            parts.append('%d B out' % entry['out_bytes'])
        if entry['in_bytes'] and not entry.get('replies'):
            parts.append('%d B in' % entry['in_bytes'])
        for frame in entry.get('frames', []):
            text = '-> op %d %s' % (frame['opcode'], frame['name'])
            if 'property_id' in frame:
                text += ' prop %d' % frame['property_id']
            if 'value' in frame:
                text += ' = %d' % frame['value']
            if 'offset' in frame:
                text += ' +%d/%d' % (frame['offset'], frame['size'])
            if 'address' in frame:
                text += ' @0x%x/%d' % (frame['address'], frame['size'])
            if 'args' in frame:
                text += ' args %s' % frame['args']
            mode = frame.get('work_mode')
            if mode:
                text += ' "%s" ck %s opt %d' % (mode['name'],
                                                mode['checksum'],
                                                mode['option_code'])
            parts.append('%s id %d' % (text, frame['request_id']))
        for frame in entry.get('replies', []):
            parts.append('<- op %d %s%s %d B id %d'
                         % (frame['opcode'], frame['name'],
                            (' err 0x%04x' % frame['error'])
                            if frame.get('error') else '',
                            frame['declared'], frame['request_id']))
        lines.append('  '.join(parts).rstrip())
    if streams:
        lines.append('data endpoints')
        for item in streams:
            lines.append('  %-4s dev %d ep %s  first t+%8.3f  last t+%8.3f  '
                         '%d transfers, %d bytes'
                         % (item['transfer'], item['device'], item['endpoint'],
                            (item['first_ts_us'] - base) / 1e6,
                            (item['last_ts_us'] - base) / 1e6,
                            item['transfers'], item['bytes']))
            for gap in item['gaps']:
                lines.append('      gap t+%8.3f -> t+%8.3f  %.3f s'
                             % ((gap['from_ts_us'] - base) / 1e6,
                                (gap['to_ts_us'] - base) / 1e6,
                                gap['duration_s']))
    return '\n'.join(lines)


def format_comparison(comparison: dict[str, Any]) -> str:
    """The two sessions side by side: what only one of them does."""
    lines = ['only in the first capture']
    for key, item in comparison['only_in_first'].items():
        lines.append('  %-56s %d' % (key, item['count']))
    lines.append('only in the second capture')
    for key, item in comparison['only_in_second'].items():
        lines.append('  %-56s %d' % (key, item['count']))
    lines.append('in both (first / second counts)')
    for key, item in comparison['shared'].items():
        lines.append('  %-56s %d / %d' % (key, item['first'], item['second']))
    return '\n'.join(lines)


def resolve_device(path: str, device: int | None, vid: int | None,
                   pid: int | None, bus: int | None) -> int | None:
    """The device address to read, resolving a vid/pid pair when one is given."""
    if device is not None:
        return device
    if vid is None and pid is None:
        return None
    found = find_device(usb_descriptors(path, bus=bus), vid or 0, pid or 0)
    if found is None:
        raise LookupError('no device descriptor with vid %s pid %s in %s'
                          % ('%04x' % (vid or 0), '%04x' % (pid or 0), path))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('capture', help='pcapng written by dumpcap on usbmonN')
    parser.add_argument('--summary', action='store_true',
                        help='per-device traffic counts and an HP opcode histogram')
    parser.add_argument('--xu', metavar='OUT.json',
                        help='pair control transfers into XU transactions')
    parser.add_argument('--descriptors', action='store_true',
                        help='decode the GET_DESCRIPTOR traffic into the config tree')
    parser.add_argument('--protocol', action='store_true',
                        help='fold the HP traffic into a property table')
    parser.add_argument('--timeline', action='store_true',
                        help='every control transaction in order, with the '
                             'data endpoints underneath')
    parser.add_argument('--streams', action='store_true',
                        help='when each data endpoint carried bytes')
    parser.add_argument('--compare', metavar='OTHER.pcapng', default=None,
                        help='diff this session against another capture')
    parser.add_argument('--json', action='store_true',
                        help='emit --descriptors/--protocol as JSON, not text')
    parser.add_argument('--device', type=int, default=None,
                        help='USB device address to keep')
    parser.add_argument('--vid', type=lambda text: int(text, 0), default=None,
                        help='vendor id to resolve to a device address, 0x2BC5')
    parser.add_argument('--pid', type=lambda text: int(text, 0), default=None,
                        help='product id to resolve to a device address, 0x0C0B')
    parser.add_argument('--bus', type=int, default=None, help='USB bus id to keep')
    parser.add_argument('--t0', type=int, default=None,
                        help='add elapsed_s relative to this microsecond stamp')
    args = parser.parse_args()

    if not (args.summary or args.xu or args.descriptors or args.protocol
            or args.timeline or args.streams or args.compare):
        parser.print_help()
        return 2
    if not os.path.exists(args.capture):
        print('%s: no such capture file' % args.capture, file=sys.stderr)
        return 1
    if args.compare and not os.path.exists(args.compare):
        print('%s: no such capture file' % args.compare, file=sys.stderr)
        return 1
    try:
        device = resolve_device(args.capture, args.device, args.vid, args.pid,
                                args.bus)
    except LookupError as error:
        print(error, file=sys.stderr)
        return 1
    if args.summary:
        print(json.dumps(summarize(args.capture), indent=2))
    if args.descriptors:
        descriptors = usb_descriptors(args.capture, device=device, bus=args.bus)
        print(json.dumps(descriptors, indent=2, sort_keys=True) if args.json
              else format_descriptors(descriptors))
    if args.protocol:
        transactions = xu_transactions(args.capture, device=device, bus=args.bus)
        table = hp_property_table(transactions)
        print(json.dumps(table, indent=2, sort_keys=True) if args.json
              else format_property_table(table))
    if args.timeline or args.streams:
        timeline = (control_timeline(args.capture, device=device, bus=args.bus)
                    if args.timeline else [])
        streams = (stream_activity(args.capture, device=device, bus=args.bus)
                   if args.streams else None)
        if args.json:
            print(json.dumps({'timeline': timeline, 'streams': streams},
                             indent=1, sort_keys=True))
        else:
            print(format_timeline(timeline, streams, t0=args.t0))
    if args.compare:
        try:
            other = resolve_device(args.compare, args.device, args.vid,
                                   args.pid, args.bus)
        except LookupError as error:
            print(error, file=sys.stderr)
            return 1
        first = timeline_signature(control_timeline(args.capture, device=device,
                                                    bus=args.bus))
        second = timeline_signature(control_timeline(args.compare, device=other,
                                                     bus=args.bus))
        comparison = compare_signatures(first, second)
        print(json.dumps(comparison, indent=1, sort_keys=True) if args.json
              else format_comparison(comparison))
    if args.xu:
        transactions = xu_transactions(args.capture, device=device,
                                       bus=args.bus)
        if args.t0 is not None:
            for tx in transactions:
                tx['elapsed_s'] = round((tx['timestamp_us'] - args.t0) / 1e6, 6)
        with open(args.xu, 'w', encoding='utf-8') as sink:
            json.dump(transactions, sink, indent=1)
        print('%d XU transactions -> %s' % (len(transactions), args.xu))
    return 0


if __name__ == '__main__':
    sys.exit(main())


