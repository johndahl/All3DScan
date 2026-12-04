#!/usr/bin/env python3
"""Cut small, still-valid pcapng fixtures out of a bench capture.

The captures under captures/ are gigabytes and gitignored, so every claim in
docs/protocol/RE_NOTES.md rests on a file that is not in the repository. This
carves out the few control transfers a claim actually rests on and writes them
back out as a pcapng the existing reader accepts unchanged: the same section and
interface headers, whole URBs, original order, original timestamps. Nothing is
decoded into JSON and reassembled, because a fixture only the program that made
it can read proves nothing.

A fixture is chosen by transaction, not by usbmon urb_id. urb_id is a kernel
pointer and gets reused, so "every record with this id" is not one transaction:
on the laser capture that copied 2021 records for 28 transactions, most of them
from elsewhere in the 120 s. Each transaction carries the raw packet blocks it
was made of, and those are what get copied.

The facts in the manifest are read back out of the written fixture with the same
functions --timeline and --protocol use, not copied from the big capture, so a
fixture that lost its evidence fails instead of looking fine.

    python3 pika_fixture_extract.py captures/pika-laser-startup.pcapng --set --prefix laser
    python3 pika_fixture_extract.py captures/pika-laser-startup.pcapng --name one-write --window 54:57
    python3 pika_fixture_extract.py captures/pika-laser-startup.pcapng --set --list
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import struct
import sys
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))


def _load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


extract = _load('pcapng_usb_extract', os.path.join(HERE, 'pcapng_usb_extract.py'))
calibration = _load('pika_calibration',
                    os.path.join(os.path.dirname(HERE), 'pika_calibration.py'))

# The three claims the notes lean hardest on. mode-writes keeps the work-mode
# write plus two seconds either side, because what the app commits around the
# write is part of what the write means; param-store keeps the paged reads of
# device memory that the SDK's own opcode table has no entry for;
# structure-reads keeps the calibration reads the notes quote numbers from.
STANDARD_SET = (
    ('mode-writes', {'opcodes': (28,), 'around_s': 2.0}),
    ('param-store', {'opcodes': (25,)}),
    ('structure-reads', {'properties': (4026, 4027, 4034)}),
)

# A request and its answer are separate transactions joined only by a u16
# request id, and that id is reused across a session. The bound is what stops a
# reused id from pulling in a transaction from the other end of the capture.
REPLY_JOIN_WINDOW_S = 1.0

DEFAULT_MAX_MB = 6.0

# What the parameter store is made of: printable runs long enough to be words
# rather than byte noise.
NAME_RUN = re.compile(rb'[ -~]{6,}')
MAX_NAME_RECORDS = 240


def sha256_file(path: str, block: int = 1 << 21) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        while True:
            chunk = source.read(block)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def scan_capture(path: str, device: int | None = None,
                 bus: int | None = None) -> tuple[list, list]:
    """One pass: the header blocks, and every control transaction with its own.

    The pairing follows xu_transactions() - submit and completion share an
    urb_id, and a completion whose submit fell outside the capture stands on
    its own - so the selection sees what --timeline and --protocol see. The
    difference is that the packet blocks are kept, which is what makes copying
    them out exact.
    """
    linktype = extract.LINKTYPE_USB_LINUX_MMAPPED
    headers: list[tuple[int, bytes]] = []
    transactions: list[dict[str, Any]] = []
    pending: dict[int, dict[str, Any]] = {}
    for btype, body in extract.iter_blocks(path):
        if btype in (extract.PCAPNG_SHB, extract.PCAPNG_IDB):
            if btype == extract.PCAPNG_IDB:
                linktype = struct.unpack('<HI', body[0:6])[0]
            headers.append((btype, body))
            continue
        if btype != extract.PCAPNG_EPB:
            continue
        cap_len = struct.unpack('<IIIII', body[0:20])[3]
        record = extract.decode_usb_record(body[20:20 + cap_len], linktype)
        if record is None or record['xfer_type'] != extract.URB_CTRL:
            continue
        if device is not None and record['device'] != device:
            continue
        if bus is not None and record['bus'] != bus:
            continue
        if record['event'] in ('S', 'E'):
            tx = {'timestamp_us': record['ts_us'],
                  'setup': extract.decode_setup(record['setup']),
                  'out': record['payload'], 'in': b'',
                  'blocks': [(btype, body)]}
            pending[record['urb_id']] = tx
            transactions.append(tx)
            continue
        tx = pending.pop(record['urb_id'], None)
        if tx is None:
            tx = {'timestamp_us': record['ts_us'], 'setup': None, 'out': b'',
                  'in': b'', 'blocks': []}
            transactions.append(tx)
        tx['blocks'].append((btype, body))
        if record['payload']:
            tx['in'] = record['payload']

    for tx in transactions:
        setup = tx['setup'] or {}
        tx['selector'] = (setup.get('wValue') >> 8) if setup else None
        tx['frames'] = extract.decode_hp_frames(tx['out'])[0]
        tx['replies'] = extract.decode_hp_frames(tx['in'])[0]
        tx['opcodes'] = {frame['opcode'] for frame in tx['frames']}
        # Only a request carries a property id. A reply's first word is the
        # property's own bytes, so reading a property id out of a reply invents
        # properties out of data - the same trap as opcode 25's address.
        tx['properties'] = set()
        for frame in tx['frames']:
            summary = extract._hp_frame_summary(frame)
            if 'property_id' in summary:
                tx['properties'].add(summary['property_id'])
        tx['request_ids'] = ({frame['request_id'] for frame in tx['frames']}
                             | {frame['request_id'] for frame in tx['replies']})
    transactions.sort(key=lambda tx: tx['timestamp_us'])
    return headers, transactions


def select_transactions(transactions: list[dict[str, Any]], opcodes: tuple = (),
                        properties: tuple = (), window_s: tuple | None = None,
                        around_s: float = 0.0,
                        t0_us: int = 0) -> tuple[list, list]:
    """What a fixture should carry: the matches, their answers, their context.

    Returns (everything to write, the transactions that matched directly), so
    the manifest can say which traffic was asked for and which came along with
    it. An answer is a separate transaction joined only by the u16 request id,
    so a fixture that kept only the matches would show requests with no device
    behaviour in them.
    """
    wanted_opcodes = set(opcodes)
    wanted_properties = set(properties)
    matched = []
    for tx in transactions:
        if window_s is not None:
            elapsed = (tx['timestamp_us'] - t0_us) / 1e6
            if not window_s[0] <= elapsed <= window_s[1]:
                continue
        if wanted_opcodes and not (tx['opcodes'] & wanted_opcodes):
            continue
        if wanted_properties and not (tx['properties'] & wanted_properties):
            continue
        matched.append(tx)
    if not matched:
        return [], []

    chosen = {id(tx) for tx in matched}
    span = int(REPLY_JOIN_WINDOW_S * 1e6)
    for tx in matched:
        for other in transactions:
            if id(other) in chosen:
                continue
            if not (tx['request_ids'] & other['request_ids']):
                continue
            if abs(other['timestamp_us'] - tx['timestamp_us']) <= span:
                chosen.add(id(other))
    if around_s:
        window = int(around_s * 1e6)
        stamps = [tx['timestamp_us'] for tx in matched]
        for tx in transactions:
            if any(abs(tx['timestamp_us'] - stamp) <= window
                   for stamp in stamps):
                chosen.add(id(tx))
    return [tx for tx in transactions if id(tx) in chosen], matched


def _emit(sink, btype: int, body: bytes) -> None:
    # iter_blocks() hands back everything after the 8-byte header, which
    # includes the block's trailing length copy, so the header is all that is
    # added on the way out. Appending the length again desyncs the reader on
    # the second block.
    sink.write(struct.pack('<II', btype, 8 + len(body)) + body)


def write_fixture(headers: list, transactions: list,
                  out_path: str) -> dict[str, int]:
    """Copy the header blocks and the chosen transactions, verbatim."""
    packets = 0
    with open(out_path, 'wb') as sink:
        for btype, body in headers:
            _emit(sink, btype, body)
        for tx in transactions:
            for btype, body in tx['blocks']:
                _emit(sink, btype, body)
                packets += 1
    return {'packets': packets, 'bytes': os.path.getsize(out_path)}


def _counts(values) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        key = str(value)
        counts[key] = counts.get(key, 0) + 1
    return counts


def _answer_ms(transactions: list[dict[str, Any]], index: int,
               request_id: int) -> float | None:
    """When the device answered a request id, in ms after the request."""
    base = transactions[index]['timestamp_us']
    for later in transactions[index + 1:]:
        for frame in later['replies']:
            if frame['request_id'] == request_id:
                return round((later['timestamp_us'] - base) / 1000.0, 3)
    return None


def fixture_facts(path: str) -> dict[str, Any]:
    """What the fixture shows, read back out of it and not from its source."""
    transactions = extract.xu_transactions(path)
    facts: dict[str, Any] = {'control_transactions': len(transactions)}
    if not transactions:
        facts['empty'] = True
        return facts
    t0 = transactions[0]['timestamp_us']

    writes = []
    for index, tx in enumerate(transactions):
        for frame in tx['frames']:
            summary = extract._hp_frame_summary(frame)
            if summary['opcode'] != 28:
                continue
            mode = summary.get('work_mode') or {}
            writes.append({'elapsed_s': round(
                (tx['timestamp_us'] - t0) / 1e6, 6),
                'name': mode.get('name'), 'checksum': mode.get('checksum'),
                'option_code': mode.get('option_code'),
                'answered_ms': _answer_ms(transactions, index,
                                          frame['request_id'])})
    if writes:
        facts['work_mode_writes'] = writes

    # Opcode 25 carries no property id: the request is an address and a half-
    # word count, and its answer is a separate transaction under the same
    # request id, exactly like the property reads.
    answers: dict[int, list[dict[str, Any]]] = {}
    for tx in transactions:
        for frame in tx['replies']:
            if frame['opcode'] == 25:
                answers.setdefault(frame['request_id'], []).append(frame)
    pages = []
    names = []
    digests = set()
    for tx in transactions:
        for frame in tx['frames']:
            if frame['opcode'] != 25:
                continue
            summary = extract._hp_frame_summary(frame)
            queue = answers.get(frame['request_id'])
            reply = queue.pop(0) if queue else None
            data = extract._reply_data(reply)
            zero = bool(data) and not any(data)
            if data and not zero:
                digests.add(hashlib.sha256(data).hexdigest())
                for found in NAME_RUN.finditer(data):
                    if len(names) < MAX_NAME_RECORDS:
                        names.append('0x%x+%d:%s'
                                     % (summary['address'], found.start(),
                                        found.group().decode('ascii')))
            pages.append({'elapsed_s': round(
                (tx['timestamp_us'] - t0) / 1e6, 6),
                'address': summary['address'], 'size': summary['size'],
                'reply_bytes': len(data), 'error': (reply or {}).get('error'),
                'zero': zero})
    if pages:
        runs = []
        for page in pages:
            if runs and page['address'] == runs[-1]['end']:
                runs[-1]['end'] = page['address'] + page['size']
                runs[-1]['pages'] += 1
            else:
                runs.append({'start': page['address'],
                             'end': page['address'] + page['size'], 'pages': 1})
        # The same ranges with the repeat passes folded in: the sweep order
        # splits a range when it revisits it, which is how the second pass over
        # the 0x14000 block shows up. Distinct pages sorted by address is the
        # number the notes quote.
        by_address = {}
        for page in pages:
            by_address.setdefault(page['address'], page['size'])
        sorted_runs = []
        for address in sorted(by_address):
            size = by_address[address]
            if sorted_runs and address == sorted_runs[-1]['end']:
                sorted_runs[-1]['end'] = address + size
                sorted_runs[-1]['pages'] += 1
            else:
                sorted_runs.append({'start': address, 'end': address + size,
                                    'pages': 1})
        facts['param_store'] = {
            'requests': len(pages),
            'distinct_addresses': len(by_address),
            'reply_sizes': _counts(page['reply_bytes'] for page in pages),
            'zero_pages': sum(1 for page in pages if page['zero']),
            'content_pages': sum(1 for page in pages
                                 if page['reply_bytes'] and not page['zero']),
            'content_payloads_distinct': len(digests),
            'errors': _counts(page['error'] for page in pages if page['error']),
            'runs': [{'start': '0x%x' % run['start'],
                      'end': '0x%x' % run['end'], 'pages': run['pages']}
                     for run in runs],
            'sorted_runs': [{'start': '0x%x' % run['start'],
                             'end': '0x%x' % run['end'], 'pages': run['pages']}
                            for run in sorted_runs],
            'names': names}

    table = extract.hp_property_table(transactions)
    structures = {}
    for prop, entry in sorted(table['structures'].items()):
        record = {'command_version': entry['command_version'],
                  'declared_size': entry['declared_size'],
                  'pages': [{'offset': page['offset'], 'size': page['size'],
                             'returned': page['returned']}
                            for page in entry['pages']]}
        whole = b''.join(bytes.fromhex(page['data']) for page in entry['pages'])
        decoded, warnings = calibration.decode(prop, whole)
        if decoded is not None:
            record['decoded'] = decoded
        if warnings:
            record['warnings'] = warnings
        structures[str(prop)] = record
    if structures:
        facts['structures'] = structures
    return facts


def _parse_window(text: str) -> tuple[float, float]:
    start, _, end = text.partition(':')
    if not end:
        raise ValueError('--window wants START:END in seconds, got %r' % text)
    return float(start), float(end)


def load_manifest(path: str) -> dict[str, Any]:
    if os.path.exists(path):
        with open(path, encoding='utf-8') as source:
            return json.load(source)
    return {'generated_by': 'tools/re_probe/pika_fixture_extract.py',
            'fixtures': {}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('capture', help='pcapng written by dumpcap on usbmonN')
    parser.add_argument('--set', action='store_true',
                        help='write the standard fixtures: %s'
                             % ', '.join(name for name, _ in STANDARD_SET))
    parser.add_argument('--prefix', default=None,
                        help='prefix the --set fixture names with it, e.g. laser')
    parser.add_argument('--name', default=None,
                        help='fixture name for a single hand-made selection')
    parser.add_argument('--window', default=None,
                        help='keep control traffic between START and END seconds')
    parser.add_argument('--opcode', type=int, action='append', default=[],
                        help='keep transactions carrying this HP opcode')
    parser.add_argument('--property', type=int, action='append', default=[],
                        help='keep transactions requesting this property id')
    parser.add_argument('--around', type=float, default=0.0,
                        help='also keep control traffic this many seconds '
                             'around each match')
    parser.add_argument('--out', default=os.path.join(REPO, 'tests', 'fixtures',
                                                      'pika'),
                        help='where the fixtures and their manifest go')
    parser.add_argument('--manifest', default=None,
                        help='manifest path, default OUT/manifest.json')
    parser.add_argument('--max-mb', type=float, default=DEFAULT_MAX_MB,
                        help='report failure if a fixture is bigger than this')
    parser.add_argument('--list', action='store_true',
                        help='report what would be kept and write nothing')
    parser.add_argument('--device', type=int, default=None,
                        help='USB device address to keep')
    parser.add_argument('--vid', type=lambda text: int(text, 0), default=None,
                        help='vendor id to resolve to a device address, 0x2BC5')
    parser.add_argument('--pid', type=lambda text: int(text, 0), default=None,
                        help='product id to resolve to a device address, 0x0C0B')
    parser.add_argument('--bus', type=int, default=None,
                        help='USB bus id to keep')
    args = parser.parse_args()

    if not os.path.exists(args.capture):
        print('%s: no such capture file' % args.capture, file=sys.stderr)
        return 1
    if args.set and (args.opcode or args.property or args.window):
        print('--set cannot be combined with a hand-made selection',
              file=sys.stderr)
        return 2
    if not args.set and not args.name:
        print('--name is needed for a single selection', file=sys.stderr)
        return 2
    try:
        device = extract.resolve_device(args.capture, args.device, args.vid,
                                        args.pid, args.bus)
    except LookupError as error:
        print(error, file=sys.stderr)
        return 1

    print('reading control traffic in %s' % args.capture, file=sys.stderr)
    headers, transactions = scan_capture(args.capture, device=device,
                                         bus=args.bus)
    if not transactions:
        print('no control transactions found', file=sys.stderr)
        return 1
    t0 = transactions[0]['timestamp_us']
    print('%d control transactions over %.3f s'
          % (len(transactions), (transactions[-1]['timestamp_us'] - t0) / 1e6),
          file=sys.stderr)

    window = _parse_window(args.window) if args.window else None
    if args.set:
        prefix = ('%s-' % args.prefix) if args.prefix else ''
        selections = [('%s%s' % (prefix, name), rule)
                      for name, rule in STANDARD_SET]
    else:
        selections = [(args.name, {'opcodes': tuple(args.opcode),
                                   'properties': tuple(args.property),
                                   'window_s': window, 'around_s': args.around})]

    manifest_path = args.manifest or os.path.join(args.out, 'manifest.json')
    manifest = load_manifest(manifest_path)
    failed = False
    for name, rule in selections:
        chosen, matched = select_transactions(
            transactions, opcodes=rule.get('opcodes', ()),
            properties=rule.get('properties', ()),
            window_s=rule.get('window_s', window),
            around_s=rule.get('around_s', 0.0), t0_us=t0)
        if not chosen:
            # Under --set this is a finding, not a fault: the speckle session
            # really does issue opcode 25 zero times.
            print('%s: nothing matched' % name, file=sys.stderr)
            if not args.set:
                failed = True
            continue
        if args.list:
            print('%s: %d matched, %d kept with their answers and context'
                  % (name, len(matched), len(chosen)))
            continue
        os.makedirs(args.out, exist_ok=True)
        out_path = os.path.join(args.out, '%s.pcapng' % name)
        stats = write_fixture(headers, chosen, out_path)
        manifest['fixtures']['%s.pcapng' % name] = {
            'source': os.path.relpath(args.capture, REPO),
            'source_sha256': sha256_file(args.capture),
            'sha256': sha256_file(out_path), 'bytes': stats['bytes'],
            'packets': stats['packets'], 'transactions': len(chosen),
            'selection': {'opcodes': sorted(rule.get('opcodes', ())),
                          'properties': sorted(rule.get('properties', ())),
                          'window_s': rule.get('window_s'),
                          'around_s': rule.get('around_s', 0.0)},
            'matched_elapsed_s': [round((tx['timestamp_us'] - t0) / 1e6, 6)
                                  for tx in matched],
            'facts': fixture_facts(out_path)}
        print('%s: %d matched, %d transactions, %d packets, %.1f kB'
              % (name, len(matched), len(chosen), stats['packets'],
                 stats['bytes'] / 1024.0))
        if stats['bytes'] > args.max_mb * 1e6:
            print('%s: %.1f kB is over the %.1f MB fixture cap'
                  % (name, stats['bytes'] / 1024.0, args.max_mb),
                  file=sys.stderr)
            failed = True
    if not args.list:
        with open(manifest_path, 'w', encoding='utf-8') as sink:
            json.dump(manifest, sink, indent=1, sort_keys=True)
            sink.write('\n')
        print('manifest -> %s' % manifest_path)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
