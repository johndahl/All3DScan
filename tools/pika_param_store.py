#!/usr/bin/env python3
"""Read and inventory the Pika's device-side parameter window (opcode 25).

Read-only by construction. Every request built here is an addressed read: the
opcode takes an address and a length and the device answers with bytes. The
SDK's write opcodes - SET_PROPERTY (2), SET_STRUCTURE_DATA (4/28) and the
32/33/34 write-list triple, which can rewrite factory calibration - are never
built by this file, and a test asserts that.

Why this window matters (all of it measured; docs/protocol/RE_NOTES.md):

  * The vendor app's laser session issues opcode 25 162 times. Its speckle
    session issues it zero times. Whatever lives here belongs to laser mode.
  * The request is `address:u32, sizeInHalfWords:u16` and the reply is exactly
    sizeInHalfWords*2 bytes. It carries no property id, so it is not a second
    route to 4026/4027: no opcode-25 page appears inside the structures the
    v1.1 list reads return.
  * Those 162 requests touch 151 distinct addresses in three contiguous ranges,
    768 bytes each except six of 512. 111 replies come back all zero, 50 of the
    51 content payloads are distinct, and a second pass over the 0x14000 range
    came back byte-identical: the region is static, not a live register file.
  * It is not opaque. ASCII names sit at fixed page offsets - `spot_mode`,
    `LAS_L_SCAN_CE`, `rclose_mode`, `Brown`, `COLOR`, `XIR_R`, a version
    `3.0.23`, a build tag `B2608221623` - and between them sit float32-shaped
    tables.

What this file does NOT claim: that any of those floats are the depth scale.
It inventories where structure is visible and preserves the bytes. The framing
block around each record is now located - magic at +0, a total length at +0x08,
an address at +0x0c, a second magic at +0x30, an inner length at +0x38, 16 bytes
at +0x3c, a name at +0x4c, 60 bytes in all, with total = 60 + blocks x inner for
every record found. The numbered fields are reported by offset, not by name,
because the device's names for them are not known; only +0x14 is read as a date,
and only because a build tag in the store agrees with it to a minute. The bytes
past the framing are plain little-endian float32, not encoded: the camera models
(IR_L, IR_R, COLOR - intrinsics plus Brown distortion) and the IR-IR stereo
baseline are read straight out of them. Nothing here turns a byte into a depth
equation.

Two ways in:

  --capture   replay the vendor app's own reads out of a pcapng. No scanner
              needed, and it is how the layout work gets done offline.
  --device    ask the unit itself, one page at a time, with the reply taken off
              a control wide enough for the whole page. The app reads these on
              the 1024-byte selector; on the 64-byte control a page comes back
              silently cut at 54 bytes, which is the trap this avoids.

Usage:
  python3 tools/pika_param_store.py --capture tests/fixtures/pika/laser-param-store.pcapng
  python3 tools/pika_param_store.py --capture ... --out /tmp/store --dump
  python3 tools/pika_param_store.py --device --repeat 2
  python3 tools/pika_param_store.py --device --ranges 0x14000:0x18000
"""
import argparse
import hashlib
import importlib.util
import json
import math
import os
import re
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_pika_protocol import (  # noqa: E402
    OPCODE_READ_PARAM_STORE, PIKA_PRODUCT_ID, PIKA_VENDOR_ID, XuTransport,
    build_read_param_store, describe_error, find_pika_nodes)

#: The three ranges the vendor app reads, measured on the laser capture. They
#: are the default plan for --device on purpose: reading addresses the app
#: never touched would be a blind memory sweep, and this is not that.
EVIDENCED_RANGES = ((0x400, 0xc400), (0x14000, 0x18000), (0x1e000, 0x2a000))

#: The page size the app asks for, measured (156 of 162 requests).
PAGE_BYTES = 768

#: Printable runs long enough to be words rather than byte noise.
NAME_RUN = re.compile(rb'[ -~]{6,}')

#: A float32 counts as plausible when it is finite and inside a range a
#: calibration table could hold. This is an inventory filter, not a decoder: it
#: says how much of a page reads as float32, not what the values mean.
PLAUSIBLE_MIN, PLAUSIBLE_MAX = 1e-6, 1e7


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def _load_capture_tool():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        're_probe', 'pcapng_usb_extract.py')
    spec = importlib.util.spec_from_file_location('pcapng_usb_extract', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Route 1: replay the vendor app's own reads out of a capture
# ---------------------------------------------------------------------------


def pages_from_capture(path):
    """Every opcode-25 request/reply pair in a pcapng, bytes included.

    Requests and replies are separate control transactions joined only by a u16
    request id, and the reply is read on a different selector than the request
    was written on (measured: out on selector 2, back on selector 3). Pairing
    them positionally, or filtering replies by selector, drops every answer.

    A request with no answer is reported as unanswered. It is not filled with
    zeros: a zero page and a missing page are different findings, and the
    capture has both.
    """
    extract = _load_capture_tool()
    transactions = extract.xu_transactions(path)
    if not transactions:
        return []
    t0 = min(tx['timestamp_us'] for tx in transactions)
    answers = {}
    for tx in transactions:
        for frame in tx['replies']:
            if frame['opcode'] == OPCODE_READ_PARAM_STORE:
                answers.setdefault(frame['request_id'], []).append(
                    (tx.get('selector'), frame))
    pages = []
    for tx in transactions:
        for frame in tx['frames']:
            if frame['opcode'] != OPCODE_READ_PARAM_STORE:
                continue
            page = {'address': None, 'size': None,
                    'request_id': frame['request_id'],
                    'elapsed_s': round((tx['timestamp_us'] - t0) / 1e6, 6),
                    'request_selector': tx.get('selector'),
                    'reply_selector': None, 'transfer_bytes': 0,
                    'data': b'', 'warnings': []}
            body = bytes.fromhex(frame['bytes'])[frame['header']:]
            if len(body) < 6:
                page['warnings'].append(
                    'request frame carries %d bytes, address+size need 6'
                    % len(body))
                pages.append(page)
                continue
            address, size_hw = struct.unpack('<IH', body[:6])
            page['address'], page['size'] = address, size_hw * 2
            queue = answers.get(frame['request_id'])
            reply = queue.pop(0) if queue else None
            if reply is None:
                page['warnings'].append(
                    'no reply carries request id %d: this page was not '
                    'answered in this capture, which is not the same as the '
                    'device answering zero bytes' % frame['request_id'])
                pages.append(page)
                continue
            selector, reply_frame = reply
            page['reply_selector'] = selector
            page['transfer_bytes'] = len(bytes.fromhex(reply_frame['bytes']))
            if reply_frame.get('error'):
                page['warnings'].append('refused: %s'
                                        % describe_error(reply_frame['error']))
            data = extract._reply_data(reply_frame)
            if len(data) != page['size']:
                page['warnings'].append(
                    'answered %d bytes for a %d-byte request'
                    % (len(data), page['size']))
            page['data'] = data
            pages.append(page)
    return pages


# ---------------------------------------------------------------------------
# Route 2: ask the unit itself
# ---------------------------------------------------------------------------


def parse_ranges(text):
    """`0x400:0xc400,0x14000:0x18000` -> [(0x400, 0xc400), (0x14000, 0x18000)]."""
    ranges = []
    for part in text.split(','):
        part = part.strip()
        if not part:
            continue
        start, sep, end = part.partition(':')
        if not sep:
            raise ValueError('range %r wants START:END' % part)
        lo, hi = int(start, 0), int(end, 0)
        if hi <= lo:
            raise ValueError('range %r ends before it starts' % part)
        ranges.append((lo, hi))
    if not ranges:
        raise ValueError('no ranges given')
    return ranges


def plan_pages(ranges, page_bytes=PAGE_BYTES):
    """The addresses to read, page by page, over the requested ranges.

    A range that is not a whole number of pages still gets its last partial
    page, asked for at its real length rather than padded up: reading past the
    end of a range the app read is exactly the blind sweep this tool avoids.
    """
    plan = []
    for lo, hi in ranges:
        address = lo
        while address < hi:
            size = min(page_bytes, hi - address)
            if size % 2:
                size -= 1              # the opcode counts half-words
            if size:
                plan.append((address, size))
            address += size
    return plan


def read_page_live(transport, address, size):
    """One addressed read, with the reply taken off a control that fits it.

    The truncation this guards against is silent: the XU transfer is whatever
    length the control negotiated, and a 768-byte page read off the 64-byte
    control comes back as 54 payload bytes with no error anywhere in the frame.
    So the control is chosen before the request, and a short answer is reported
    rather than padded.
    """
    page = {'address': address, 'size': size, 'data': b'',
            'request_selector': transport.selector, 'reply_selector': None,
            'reply_length': None, 'warnings': []}
    if size % 2:
        page['warnings'].append('size %d is not a whole number of half-words'
                                % size)
        return page
    wide = transport.use_wide_reply(size + 10)
    if wide is None:
        page['warnings'].append(
            'no XU control on this unit carries a %d-byte reply, and the '
            'widest available is %d: the page would come back cut and the cut '
            'would be silent, so it is not read at all'
            % (size + 10, transport.get_len() or 0))
        return page
    page['reply_selector'], page['reply_length'] = wide
    reply = transport.transceive(build_read_param_store(address, size // 2))
    if reply['error']:
        page['warnings'].append('refused: %s' % describe_error(reply['error']))
        return page
    data = reply.get('data', b'')
    if len(data) != size:
        page['warnings'].append(
            'answered %d bytes for a %d-byte request, so this page is not '
            'whole (declared %d bytes in the reply header)'
            % (len(data), size, reply.get('declared', 0)))
    page['data'] = data
    return page


def read_store_live(node, ranges=EVIDENCED_RANGES, page_bytes=PAGE_BYTES,
                    repeat=1, delay_s=0.0):
    """Read the planned pages off the unit, `repeat` passes, read-only.

    Nothing is written to the device: opcode 25 has no INIT/FINISH session to
    open and this tool sends no other opcode while it is here. The repeat pass
    exists because a truncated or unstable read looks exactly like a short
    page, and the only way to tell a static region from a flaky transfer is to
    ask twice and compare digests.
    """
    plan = plan_pages(ranges, page_bytes)
    transport = XuTransport(node)
    passes = []
    try:
        for attempt in range(max(1, repeat)):
            pages = []
            for address, size in plan:
                page = read_page_live(transport, address, size)
                page['pass'] = attempt
                pages.append(page)
                if delay_s:
                    time.sleep(delay_s)
            passes.append(pages)
    finally:
        transport.close()
    return {'node': node, 'plan': [{'address': a, 'size': s}
                                   for a, s in plan],
            'passes': passes}


# ---------------------------------------------------------------------------
# Inventory: what is visible in the bytes, without claiming what it means
# ---------------------------------------------------------------------------


def float_scan(data):
    """How much of a page reads as float32, and how much of that is plausible.

    A count, not a decode. A page of random bytes and a page of a calibration
    table differ here: the table is mostly finite values in a sane range, the
    noise is mostly denormals, infinities and absurd magnitudes. That is the
    first thing worth knowing about an unknown region, and it is the only thing
    claimed.
    """
    count = len(data) // 4
    plausible = zeros = bad = 0
    longest = run = 0
    for i in range(count):
        value = struct.unpack_from('<f', data, i * 4)[0]
        if not math.isfinite(value):
            bad += 1
            run = 0
            continue
        if value == 0.0:
            zeros += 1
            run = 0
            continue
        if PLAUSIBLE_MIN <= abs(value) <= PLAUSIBLE_MAX:
            plausible += 1
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    return {'float32_slots': count, 'plausible': plausible, 'exact_zero': zeros,
            'non_finite': bad, 'longest_plausible_run': longest,
            'plausible_fraction': round(plausible / count, 3) if count else 0.0}


def page_inventory(page):
    """The visible structure of one page: digests, names, float shape."""
    data = page.get('data') or b''
    out = {'address': page.get('address'), 'size': page.get('size'),
           'bytes': len(data), 'sha256': sha256(data),
           'is_zero': not any(data),
           'nonzero_bytes': sum(1 for b in data if b),
           'names': [{'offset': m.start(), 'text': m.group().decode('ascii')}
                     for m in NAME_RUN.finditer(data)],
           'float32': float_scan(data)}
    if page.get('warnings'):
        out['warnings'] = list(page['warnings'])
    return out


def runs(pages):
    """Contiguous address runs among the pages that were actually answered.

    Sorted by address, and a gap starts a new run. This is what shows whether
    the read covered a region or skipped through it - the vendor app's three
    runs are contiguous, which is what a record array looks like.
    """
    seen = sorted({p['address'] for p in pages
                   if p.get('address') is not None and not p.get('warnings')})
    out = []
    for address in seen:
        if out and address == out[-1]['end']:
            out[-1]['end'] = address + (page_size(pages, address) or 0)
            out[-1]['pages'] += 1
        else:
            size = page_size(pages, address) or 0
            out.append({'start': address, 'end': address + size, 'pages': 1})
    return out


def page_size(pages, address):
    for page in pages:
        if page.get('address') == address and not page.get('warnings'):
            return page.get('size')
    return None


def repeats(pages):
    """Pages read more than once, and whether the reads agreed.

    The capture re-reads the 0x14000 range and got byte-identical answers. A
    repeat that does NOT agree is the more interesting finding, so it is
    reported as a warning rather than folded into a count.
    """
    by_address = {}
    for page in pages:
        if page.get('address') is None or page.get('warnings'):
            continue
        by_address.setdefault(page['address'], []).append(page)
    out = []
    for address, group in sorted(by_address.items()):
        if len(group) < 2:
            continue
        digests = {sha256(p.get('data') or b'') for p in group}
        entry = {'address': address, 'reads': len(group),
                 'distinct': len(digests), 'agree': len(digests) == 1}
        if not entry['agree']:
            entry['warning'] = ('the %d reads of %#x did not agree: a static '
                                'region should, so this page is either live or '
                                'the transfer is unreliable'
                                % (len(group), address))
        out.append(entry)
    return out


def range_similarity(pages):
    """Do the separate runs look like two instances of one record layout?

    For each pair of runs, align them at their start offset and count the pages
    present in both and how many of those are byte-identical. Identical pages
    at the same relative offset is the evidence that the runs are copies of one
    structure rather than unrelated data - and the count, not a claim, is what
    gets reported.
    """
    groups = {}
    for run in runs(pages):
        groups[(run['start'], run['end'])] = {
            p['address']: sha256(p.get('data') or b'')
            for p in pages if p.get('address') is not None
            and run['start'] <= p['address'] < run['end']}
    keys = sorted(groups)
    out = []
    for i, left in enumerate(keys):
        for right in keys[i + 1:]:
            a, b = groups[left], groups[right]
            delta = right[0] - left[0]
            shared = [addr for addr in a if addr + delta in b]
            same = [addr for addr in shared if a[addr] == b[addr + delta]]
            out.append({'left': left[0], 'right': right[0], 'delta': delta,
                        'comparable_pages': len(shared), 'identical': len(same)})
    return out


# ---------------------------------------------------------------------------
# Record headers: what the store is actually made of
#
# Measured on the six headers in the laser capture, and nothing here is
# inferred. The offsets below are positions that hold these values in all six;
# what the device calls them is not known, and no field here is claimed to be a
# depth scale.
# ---------------------------------------------------------------------------

#: Framing block before a record's payload. Every header found is this long,
#: and the total-length field is `HEADER_BYTES + n * inner_length` exactly.
HEADER_BYTES = 60

#: Both magics read as little-endian u32 whose third and fourth bytes are
#: 'D' 'F'. The outer one sits at +0, the inner one at +0x30.
OUTER_MAGIC_MIN, OUTER_MAGIC_MAX = 0x46447000, 0x46447FFF
INNER_MAGIC_MIN, INNER_MAGIC_MAX = 0x46446000, 0x46446FFF

#: +0x18 through +0x2b is zero in all six headers. Requiring it is what keeps
#: float noise that happens to spell 'DF' from being read as a record.
HEADER_RESERVED = 0x18, 0x2c


def stitch(pages):
    """Answered pages stitched into one byte span, gaps zero-filled.

    Returns (base, blob, missing) where `missing` lists the address ranges
    inside the span that no page covers. A record header is only meaningful
    across page boundaries, which is why the pages have to be joined before
    anything is looked for. Zero-filling a gap is a rendering choice, not a
    measurement: `missing` says which bytes were never actually read.
    """
    answered = {}
    for page in pages:
        address = page.get('address')
        if address is None or page.get('warnings'):
            continue
        answered.setdefault(address, page.get('data') or b'')
    if not answered:
        return 0, b'', []
    base = min(answered)
    end = max(a + len(d) for a, d in answered.items())
    blob = bytearray(b'\0' * (end - base))
    for address, data in answered.items():
        blob[address - base:address - base + len(data)] = data
    missing = []
    cursor = base
    for address in sorted(answered):
        if address > cursor:
            missing.append((cursor, address))
        cursor = max(cursor, address + len(answered[address]))
    return base, bytes(blob), missing


def record_at(blob, base, address):
    """One record header at `address`, or None if it is not a header.

    The checks are the ones the six real headers pass: both magics in range,
    the reserved block zero, and the total length consistent with the inner
    length. A page of float32 tables throws up 'DF' byte pairs often enough
    that all of these are needed.
    """
    offset = address - base
    if offset < 0 or offset + HEADER_BYTES > len(blob):
        return None
    outer = struct.unpack_from('<I', blob, offset)[0]
    inner_magic = struct.unpack_from('<I', blob, offset + 0x30)[0]
    if not (OUTER_MAGIC_MIN <= outer <= OUTER_MAGIC_MAX):
        return None
    if not (INNER_MAGIC_MIN <= inner_magic <= INNER_MAGIC_MAX):
        return None
    if blob[offset + HEADER_RESERVED[0]:offset + HEADER_RESERVED[1]] != b'\0' * 0x14:
        return None
    total = struct.unpack_from('<I', blob, offset + 0x08)[0]
    inner = struct.unpack_from('<I', blob, offset + 0x38)[0]
    if not inner or total <= HEADER_BYTES or total > len(blob) - offset:
        return None
    if (total - HEADER_BYTES) % inner:
        return None
    self_addr = struct.unpack_from('<I', blob, offset + 0x0c)[0]
    if self_addr % 4 or not (base <= self_addr < base + len(blob)):
        return None
    payload = blob[offset + HEADER_BYTES:offset + total]
    return {'address': address, 'magic': outer, 'inner_magic': inner_magic,
            'total_length': total, 'inner_length': inner,
            'blocks': (total - HEADER_BYTES) // inner,
            'self_address': self_addr, 'is_own': self_addr == address,
            'field_0x10': struct.unpack_from('<I', blob, offset + 0x10)[0],
            'stamp': struct.unpack_from('<I', blob, offset + 0x14)[0],
            'field_0x34': struct.unpack_from('<I', blob, offset + 0x34)[0],
            'field_0x3c': blob[offset + 0x3c:offset + 0x4c].hex(),
            'name': blob[offset + 0x4c:offset + 0x6c].split(b'\0')[0]
                   .decode('ascii', 'replace'),
            'payload_sha256': sha256(payload), 'payload_bytes': len(payload)}


def records(pages):
    """Every record header visible in the stitched store, by address.

    Four of the six in the laser capture carry their own address at +0x0c. Two
    - `0x8400` and `0xa400` - carry the address of a record that lives
    somewhere else, and both of those names match a record in another range:
    `0x8400` names `0x14000` and `0xa400` names `0x16000`. Whether that makes
    them backups, older versions, or something else is not established here;
    their payloads are not identical to the ones they name, so "copy" would be
    an overstatement, and `is_own` is reported instead of a label.
    """
    base, blob, _ = stitch(pages)
    if not blob:
        return []
    found = []
    for offset in range(0, len(blob) - HEADER_BYTES, 4):
        record = record_at(blob, base, base + offset)
        if record is not None:
            found.append(record)
    return found

# ---------------------------------------------------------------------------
# Payload decoding: the payload is plain little-endian float32
#
# Correcting an earlier note in this file and in RE_NOTES: the bytes past the
# framing are not encoded, compressed or XOR-masked. They read directly as
# little-endian float32 once the scan is aligned to where a field actually
# starts. The first pass called them opaque because it scanned from the page
# start, where the framing and a per-camera id/hash sit, and read the
# high-entropy header as evidence the whole payload was encoded. It is not: the
# focal length read straight out of the bytes (1498.92 for IR_R) matches the IR
# focal length the v1.1 list read reports for 4027 (1497.51) to within the
# factory-vs-live difference, which is what pins the layout rather than guessing
# it.
#
# The spot_mode payload keys a fixed-size sub-record per camera - `IR_L`,
# `IR_R`, `COLOR` - and each sub-record carries a Brown-Conrady camera model:
# nine consecutive float32 (fx, fy, cx, cy, k1, k2, k3, then two slots that read
# zero in every camera found) at a fixed +0x36 from the name. There are two
# spot_mode records (0x400 and 0x1e000), so six camera models in all; they
# differ slightly, which is what two calibration variants for different working
# modes look like.
#
# The LAS_L_SCAN_CE record carries the extrinsics: an orthonormal 3x3 rotation
# (row-major) immediately followed by a 3-float translation, twice per record -
# IR_L->IR_R (baseline 67.7 mm) and IR->RGB (19.3 mm, the same vector 4027
# reports as trans_mm). The rotation is near-identity (about 8 degrees about Y)
# and the translation is dominated by the X baseline, which is the shape of a
# stereo pair rather than a coincidence. This is the IR-IR baseline the earlier
# notes recorded as unmeasured; it is present in the store, in the clear.
# ---------------------------------------------------------------------------

#: The camera names the spot_mode payload keys its sub-records by.
CAMERA_NAMES = (b'IR_L', b'IR_R', b'COLOR')

#: A camera model is nine float32 from the name: fx, fy, cx, cy, k1, k2, k3 and
#: two unused slots.
CAMERA_MODEL_FLOATS = 9

#: A nine-float run is read as a camera model only inside these bounds, and fx
#: and fy are required to agree - that agreement is what separates a real model
#: from float noise that happens to land in range.
FOCAL_MIN, FOCAL_MAX = 500.0, 5000.0
FOCAL_AGREE = 20.0
PRINCIPAL_MIN, PRINCIPAL_MAX = 100.0, 4000.0
DISTORTION_MAX = 10.0

#: How far off exactly-orthonormal a 3x3 may be and still be read as a rotation.
ORTHO_TOL = 0.05


def _f32(blob, offset):
    return struct.unpack_from('<f', blob, offset)[0]


def _plausible_camera(values):
    """True when a nine-float run has the shape of a Brown-Conrady model."""
    fx, fy, cx, cy = values[:4]
    if not all(math.isfinite(x) for x in values):
        return False
    if not (FOCAL_MIN <= fx <= FOCAL_MAX and FOCAL_MIN <= fy <= FOCAL_MAX):
        return False
    if abs(fx - fy) > FOCAL_AGREE:
        return False
    if not (PRINCIPAL_MIN <= cx <= PRINCIPAL_MAX):
        return False
    if not (PRINCIPAL_MIN <= cy <= PRINCIPAL_MAX):
        return False
    return all(abs(x) < DISTORTION_MAX for x in values[4:7])


def camera_models(pages):
    """The Brown-Conrady camera models in the store, by address.

    Anchored to the camera names rather than scanned for: a float scan over the
    whole store throws up plausible-looking tuples in the noise, but a model
    that follows a camera name is the calibration for that camera. For each name
    the model is the first nine-float run that passes the camera checks, looked
    for in the bytes just after the name.
    """
    base, blob, _ = stitch(pages)
    out = []
    for name in CAMERA_NAMES:
        start = 0
        while True:
            index = blob.find(name, start)
            if index < 0:
                break
            start = index + 1
            for offset in range(index, index + 0x80):
                values = [_f32(blob, offset + 4 * k)
                          for k in range(CAMERA_MODEL_FLOATS)]
                if _plausible_camera(values):
                    out.append({'address': base + offset,
                                'name': name.decode('ascii'),
                                'fx': values[0], 'fy': values[1],
                                'cx': values[2], 'cy': values[3],
                                'distortion': values[4:7]})
                    break
    return sorted(out, key=lambda c: c['address'])



def _orthonormal(matrix, tol=ORTHO_TOL):
    """Row-major 3x3 with unit rows and mutually perpendicular rows."""
    rows = [matrix[0:3], matrix[3:6], matrix[6:9]]
    for row in rows:
        if abs(math.sqrt(sum(x * x for x in row)) - 1.0) > tol:
            return False
    for i in range(3):
        for j in range(i + 1, 3):
            if abs(sum(rows[i][k] * rows[j][k] for k in range(3))) > tol:
                return False
    return True


def extrinsics(pages):
    """Rotation+translation pairs in the store, by address.

    A 3x3 row-major rotation that is orthonormal to within ORTHO_TOL, followed
    immediately by a 3-float translation. Orthonormality is what keeps float
    noise from being read as a pose: across the whole laser capture exactly four
    such pairs appear, two in each LAS_L_SCAN_CE record - the IR_L->IR_R stereo
    baseline and the IR->RGB vector. The baseline is reported as the magnitude
    of the translation; which pair is which is read off the record, not guessed.
    """
    base, blob, _ = stitch(pages)
    out = []
    for offset in range(0, len(blob) - 48, 4):
        matrix = struct.unpack_from('<9f', blob, offset)
        if not all(math.isfinite(x) for x in matrix):
            continue
        if not _orthonormal(matrix):
            continue
        translation = struct.unpack_from('<3f', blob, offset + 36)
        if not all(math.isfinite(x) for x in translation):
            continue
        out.append({'address': base + offset, 'rotation': list(matrix),
                    'translation': list(translation),
                    'baseline_mm': round(math.sqrt(sum(x * x
                                                       for x in translation)),
                                         3)})
    return out


# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Summary and output
# ---------------------------------------------------------------------------


def _tally(values):
    out = {}
    for value in values:
        key = str(value)
        out[key] = out.get(key, 0) + 1
    return out


def summarize(pages):
    """The counts the notes quote, recomputed from the bytes in hand."""
    answered = [p for p in pages if not p.get('warnings')]
    # A page answered with 768 zero bytes is a zero page, not a content page:
    # `if data` is true for a buffer of zeros, and the notes' 111/51 split is
    # about whether anything is non-zero in it.
    content = [p for p in answered if any(p.get('data') or b'')]
    zero = [p for p in answered if not any(p.get('data') or b'')]
    return {
        'requests': len(pages),
        'answered': len(answered),
        'unanswered_or_refused': len(pages) - len(answered),
        'distinct_addresses': len({p['address'] for p in answered}),
        'zero_pages': len(zero),
        'content_pages': len(content),
        'content_payloads_distinct': len({sha256(p['data']) for p in content}),
        'reply_sizes': _tally(p['size'] for p in answered),
        'runs': [{'start': hex(r['start']), 'end': hex(r['end']),
                  'pages': r['pages']} for r in runs(pages)],
        'warnings': [{'address': (hex(p['address'])
                                  if p.get('address') is not None else None),
                      'text': w}
                     for p in pages for w in p.get('warnings', [])],
    }


def name_index(pages):
    """Every printable name found, with the addresses and offsets it sits at.

    The same name at the same offset in different pages is the shape of a
    fixed-size record array, which is the first real clue to the layout.
    """
    index = {}
    for page in pages:
        if page.get('address') is None:
            continue
        for found in page_inventory(page)['names']:
            index.setdefault(found['text'], []).append(
                {'address': hex(page['address']), 'offset': found['offset']})
    return index


def report(pages, source):
    """A readable inventory: counts, runs, the float-dense pages, the names."""
    inv = [page_inventory(p) for p in pages if p.get('address') is not None]
    s = summarize(pages)
    lines = ['param store read from %s' % source, '',
             '%d requests, %d answered, %d distinct addresses'
             % (s['requests'], s['answered'], s['distinct_addresses']),
             '%d pages all zero, %d carrying content (%d distinct payloads)'
             % (s['zero_pages'], s['content_pages'],
                s['content_payloads_distinct']),
             'reply sizes: %s'
             % ', '.join('%s B x%d' % (k, v)
                         for k, v in sorted(s['reply_sizes'].items()))]
    for run in s['runs']:
        lines.append('run %s..%s  %d pages'
                     % (run['start'], run['end'], run['pages']))

    dense = sorted((i for i in inv if not i['is_zero']),
                   key=lambda i: -i['float32']['plausible'])[:8]
    if dense:
        lines.append('')
        lines.append('pages reading most as float32:')
        for i in dense:
            f = i['float32']
            lines.append('  %-8s %3d/%3d plausible (longest run %2d), '
                         '%3d non-zero bytes, %d names'
                         % (hex(i['address']), f['plausible'],
                            f['float32_slots'], f['longest_plausible_run'],
                            i['nonzero_bytes'], len(i['names'])))

    named = [i for i in inv if i['names']]
    if named:
        lines.append('')
        lines.append('pages carrying names:')
        for i in named[:12]:
            lines.append('  %-8s %s'
                         % (hex(i['address']),
                            ', '.join('%d:%s' % (n['offset'], n['text'])
                                      for n in i['names'][:6])))

    for entry in repeats(pages):
        lines.append('')
        lines.append('repeat of %s: %d reads, %d distinct%s'
                     % (hex(entry['address']), entry['reads'], entry['distinct'],
                        '' if entry['agree'] else ' - ' + entry['warning']))
    for pair in range_similarity(pages):
        lines.append('runs %s vs %s (delta %#x): %d comparable pages, '
                     '%d identical'
                     % (hex(pair['left']), hex(pair['right']), pair['delta'],
                        pair['comparable_pages'], pair['identical']))

    found = records(pages)
    if found:
        lines.append('')
        lines.append('%d record headers, by address:' % len(found))
        for r in found:
            lines.append('  %#07x magic %08x total %6d inner %6d x%d  '
                         'names %-8s +0x10 %d +0x34 %d  %s  %-14r'
                         % (r['address'], r['magic'], r['total_length'],
                            r['inner_length'], r['blocks'],
                            hex(r['self_address']) if not r['is_own'] else 'self',
                            r['field_0x10'], r['field_0x34'],
                            time.strftime('%Y-%m-%d', time.gmtime(r['stamp'])),
                            r['name']))
        lines.append('  (offsets measured across every record above: magic +0, '
                     'total length +0x08, the address it names +0x0c, +0x10, a '
                     'stamp +0x14, inner magic +0x30, +0x34, inner length +0x38, '
                     '16 bytes +0x3c, a name +0x4c. The header is 60 bytes and '
                     'total = 60 + blocks x inner for all of them. What the '
                     'device calls the numbered fields is not known; +0x14 is '
                     'shown as a date only because the name B2608221623 in the '
                     'store agrees with it to a minute.)')
    cams = camera_models(pages)
    if cams:
        lines.append('')
        lines.append('%d camera models, plain little-endian float32 (the '
                     'payload is not encoded):' % len(cams))
        for c in cams:
            lines.append('  %#07x %-6s fx %8.3f fy %8.3f cx %7.2f cy %7.2f  '
                         'k %s' % (c['address'], c['name'], c['fx'], c['fy'],
                                   c['cx'], c['cy'],
                                   ', '.join('%.4f' % k for k in
                                             c['distortion'])))
    ext = extrinsics(pages)
    if ext:
        lines.append('')
        lines.append('%d extrinsics (orthonormal rotation + translation):'
                     % len(ext))
        for e in ext:
            lines.append('  %#07x baseline %6.2f mm  t=(%s)'
                         % (e['address'], e['baseline_mm'],
                            ', '.join('%.3f' % x for x in e['translation'])))
        lines.append('  (the larger baseline is the IR_L->IR_R stereo pair, the '
                     'smaller matches the IR->RGB vector 4027 reports; the '
                     'baseline is the magnitude of the translation, which is '
                     'dominated by its X component)')

    if s['warnings']:
        lines.append('')
        lines.append('%d page-level warnings:' % len(s['warnings']))
        for warning in s['warnings'][:10]:
            lines.append('  %s %s' % (warning['address'], warning['text']))
    lines.append('')
    lines.append('The payload past the framing is plain little-endian float32, '
                 'not encoded: the camera models and the IR-IR baseline above '
                 'are read straight out of the bytes. Nothing here turns those '
                 'bytes into a depth equation.')
    return '\n'.join(lines)


def write_out(directory, pages, meta):
    """manifest.json plus one raw .bin per page, so the bytes outlive the JSON."""
    os.makedirs(directory, exist_ok=True)
    manifest = dict(meta)
    manifest['pages'] = []
    for page in pages:
        entry = page_inventory(page)
        entry['address_hex'] = (hex(page['address'])
                                if page.get('address') is not None else None)
        if page.get('address') is not None:
            name = 'page_%06x.bin' % page['address']
            with open(os.path.join(directory, name), 'wb') as sink:
                sink.write(page.get('data') or b'')
            entry['raw_file'] = name
        entry['request_id'] = page.get('request_id')
        entry['elapsed_s'] = page.get('elapsed_s')
        entry['request_selector'] = page.get('request_selector')
        entry['reply_selector'] = page.get('reply_selector')
        manifest['pages'].append(entry)
    path = os.path.join(directory, 'manifest.json')
    with open(path, 'w', encoding='utf-8') as sink:
        json.dump(manifest, sink, indent=1, sort_keys=True)
        sink.write('\n')
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--capture', help="replay the vendor app's opcode-25 reads "
                                      'out of this pcapng')
    ap.add_argument('--device', action='store_true',
                    help='read the unit over its XU control instead')
    ap.add_argument('--node', default=None, help='XU-capable node; discovered '
                                                 'from sysfs when omitted')
    ap.add_argument('--ranges', default=None,
                    help='START:END[,START:END...] - default is the three '
                         'ranges the vendor app reads (%s)'
                         % ','.join('%#x:%#x' % r for r in EVIDENCED_RANGES))
    ap.add_argument('--page', type=int, default=PAGE_BYTES,
                    help='page size in bytes (the app uses %d)' % PAGE_BYTES)
    ap.add_argument('--repeat', type=int, default=1,
                    help='passes over the plan, to show a page is static')
    ap.add_argument('--delay', type=float, default=0.0,
                    help='seconds between page reads on the live path')
    ap.add_argument('--out', default=None,
                    help='write manifest.json and one .bin per page here')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args()

    if not args.capture and not args.device:
        ap.error('choose --capture CAPTURE or --device')
    if args.capture and args.device:
        ap.error('--capture and --device are different routes; pick one')

    ranges = parse_ranges(args.ranges) if args.ranges else list(EVIDENCED_RANGES)
    if args.capture:
        pages, source = pages_from_capture(args.capture), args.capture
    else:
        node = args.node
        if node is None:
            nodes = find_pika_nodes()
            if not nodes:
                print('no Creality Pika (%04x:%04x) found on the bus'
                      % (PIKA_VENDOR_ID, PIKA_PRODUCT_ID), file=sys.stderr)
                return 1
            # The XU unit and the wide controls both hang off one interface's
            # capture node; sysfs says which, and the numbers move every time
            # the scanner re-enumerates. Same discovery pika_calibration.py uses.
            iface, pair = sorted(nodes.items())[0]
            node = pair['capture']
            print('using interface %d: %s' % (iface, node), file=sys.stderr)
        result = read_store_live(node, ranges=ranges, page_bytes=args.page,
                                 repeat=args.repeat, delay_s=args.delay)
        pages = [page for one_pass in result['passes'] for page in one_pass]
        source = 'device %s' % node

    if not pages:
        print('no opcode-25 traffic found in %s' % source, file=sys.stderr)
        return 1
    if not args.quiet:
        print(report(pages, source))
    if args.out:
        meta = {'source': source, 'generated_by': 'tools/pika_param_store.py',
                'ranges': [{'start': hex(lo), 'end': hex(hi)}
                           for lo, hi in ranges],
                'page_bytes': args.page, 'repeat': args.repeat,
                'summary': summarize(pages),
                'names': name_index(pages),
                'records': records(pages),
                'camera_models': camera_models(pages),
                'extrinsics': extrinsics(pages)}
        print('wrote %s' % write_out(args.out, pages, meta))
    return 0


if __name__ == '__main__':
    sys.exit(main())
