#!/usr/bin/env python3
"""Carve the bus-framing fixture out of a real capture.

Kept as a script rather than a one-off because the fixture is the evidence the
framing tests rest on, and a fresh capture has to be able to regenerate it.

    python3 tools/re_probe/carve_bulk_fixture.py captures/pika-laser-startup.pcapng \
        tests/fixtures/pika/laser-bus-framing.json 4000 150000

    python3 tools/re_probe/carve_bulk_fixture.py --records /tmp/pika_rec/manifest.json \
        tests/fixtures/pika/laser-meta-records.json

The window starts `skip` bulk-IN completions into the capture and then moves
forward to the next completion that opens with a payload header, so the fixture
begins on a chunk boundary instead of mid-chunk. Zero-length completions are kept:
they carry no bytes but they are stream events, and dropping them changes the
measured header stride.

The --records form carves the metadata records of a tools/pika_capture.py
recording instead. They carry the same payload header the bulk stream carries, so
they are kept verbatim and re-decoded by the tests rather than summarised.
"""

import json
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pcapng_usb_extract import (  # noqa: E402
    LINKTYPE_USB_LINUX_MMAPPED, URB_BULK, decode_usb_record, iter_packets,
)

import pika_bulk_stream as pbs  # noqa: E402


def carve_records(manifest_path: str, out_path: str) -> int:
    """Every metadata record of a recording, verbatim, out of its manifest."""
    records, malformed = pbs.meta_records_from_manifest(manifest_path)
    rows = [{'buffer': record['buffer'], 'offset': record['offset'],
             'kernel_ts_us': record['kernel_ts_us'], 'hex': record['raw'].hex()}
            for record in records]
    fixture = {
        'what': 'Every metadata record of one real De-camera run, verbatim, with '
                'the buffer each arrived with and that buffer\'s kernel timestamp. '
                'A record is the 12-byte payload header the bulk stream carries '
                'with a u64 host clock and a u16 counter in front of it, and the '
                'framing tests rest on that identity: reduced to its header half, '
                'the same segmenters cut these records into exposure groups and '
                'pair them into periods as they cut the bus stream. No pixel '
                'payload is here.',
        'source': 'manifest.json of tools/pika_capture.py --camera de --frames 24 '
                  '--lit laser1 --out /tmp/pika_rec (2026-11-21), read with '
                  'tools/re_probe/pika_bulk_stream.py --records. The run is 30 fps '
                  '1280x960 GREY, and its state words are 50338/50339 - a '
                  'different per-run value from the 50082/50083 of the bus '
                  'capture, which is why the exposure tag is read from the low bit '
                  'of that word and not from the word itself.',
        'records': len(records),
        'malformed_fragments': malformed,
        'buffers': len({record['buffer'] for record in records}),
        'records_verbatim': rows,
    }
    with open(out_path, 'w') as handle:
        json.dump(fixture, handle, indent=1)
    print('wrote %d records over %d buffers to %s'
          % (len(rows), fixture['buffers'], out_path))
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == '--records':
        if len(sys.argv) < 4:
            print('usage: carve_bulk_fixture.py --records MANIFEST OUT',
                  file=sys.stderr)
            return 2
        return carve_records(sys.argv[2], sys.argv[3])
    path, out_path = sys.argv[1], sys.argv[2]
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 4000
    skip = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    linktype = LINKTYPE_USB_LINUX_MMAPPED
    rows = []
    seen = 0
    aligned = False
    for packet in iter_packets(path):
        if packet.get('idb'):
            linktype = packet['linktype']
            continue
        record = decode_usb_record(packet['data'], linktype)
        if (record is None or record['xfer_type'] != URB_BULK
                or record['endpoint'] != 0x81 or record['device'] != 9):
            continue
        if record['event'] not in ('C', 'E'):
            continue
        if seen < skip:
            seen += 1
            continue
        payload = record['payload']
        head = ''
        if (len(payload) >= 12 and payload[0] == 0x0c
                and 0x0c <= payload[1] <= 0x0f):
            head = payload[:12].hex()
        if not aligned:
            # Start the window on a header, not in the middle of a chunk.
            if not head:
                continue
            aligned = True
        rows.append({'ts_us': record['ts_us'], 'urb_len': record['urb_len'],
                     'data_len': record['data_len'], 'captured_len': len(payload),
                     'head': head})
        if len(rows) >= limit:
            break
    sizes = {}
    for row in rows:
        key = '%d/%d/%d' % (row['urb_len'], row['data_len'], row['captured_len'])
        sizes[key] = sizes.get(key, 0) + 1
    fixture = {
        'what': 'A window of bulk-IN completions from one real vendor laser scan, '
                'reduced to what the bus-side framing turns on: the kernel '
                'timestamp, the submitted URB size, the declared and captured data '
                'lengths, and the 12 leading bytes of every completion that opens '
                'with a payload header. No pixel payload is here. The '
                'declared/captured pair is the capture limit itself - every '
                '4096-byte URB is recorded as 4096 bytes in total, so 4032 bytes of '
                'payload survive and 64 do not. Zero-length completions are kept: '
                'the driver submits 32768-byte URBs in this part of the stream and '
                'each one completes as two 4096-byte completions plus one that '
                'carries nothing, which is why the header stride is measured over '
                'byte-carrying completions and not over URBs.',
        'source': 'captures/pika-laser-startup.pcapng (device 9, 2bc5:0c0b, '
                  '64 s of bulk-IN, 2026-11-21), read with '
                  'tools/re_probe/pika_bulk_stream.py. The session is the vendor '
                  'app scanning a small plastic object on a turntable with markers '
                  'on its surface. The window starts %d completions into the '
                  'capture, in the 32768-byte URB regime; the first %d completions '
                  'of the capture are a different regime, 4096-byte URBs with no '
                  'zero-length completions between them.' % (skip, skip),
        'endpoint': '0x81',
        'transfers': len(rows),
        'first_ts_us': rows[0]['ts_us'],
        'urb_sizes_declared_captured': sizes,
        'transfers_verbatim': rows,
    }
    with open(out_path, 'w') as handle:
        json.dump(fixture, handle, indent=1)
    print('wrote %d transfers to %s' % (len(rows), out_path))
    return 0


if __name__ == '__main__':
    sys.exit(main())
