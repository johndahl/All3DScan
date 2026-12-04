#!/usr/bin/env python3
"""Segment one data endpoint of a usbmon capture into frames, groups and periods.

`pcapng_usb_extract.py --streams` answers when an endpoint carried bytes. This
answers what those bytes were: where each frame begins, how big it is, and what
the framing around it looks like. It is the bus-side half of the buffer-to-
observation mapping - the live half is tools/pika_capture.py - and it is what
settles whether a mode hands over images or something already reconstructed.

Three framings are looked for, and all are reported rather than assumed:

- **the host's own URB boundaries**, which for a bulk UVC endpoint are the
  device's short-packet-free chunks (the Pika fills every 4096-byte URB and
  leaves the gap between frames on the wire, so a gap in kernel timestamps
  between consecutive completions is a frame boundary);
- **the payload headers inside the stream**, whose u32 clock is constant across
  one exposure's run of chunks and steps ~20100 us to the next one, which is what
  cuts the stream into groups;
- **the pairing of two groups into one period**, which comes from the state word
  in those headers and the clock distance between them - never from arrival order,
  which pairs the wrong two here (see pair_groups).

The capture's own limits are reported, not hidden: usbmon records are truncated,
so the bytes here are the first N of each URB and the tail is missing. Frame
sizes are therefore counted in URBs and in declared bytes, and a frame whose
payload does not divide into whole URBs is called out rather than padded.

The De metadata node carries the same 12-byte header, as a fixed 22-byte record
with a host clock and a counter in front of it (see decode_meta_record), so
--records reads a tools/pika_capture.py recording manifest and runs the same
segmenters over its records. That is how the two paths are checked against each
other's bytes rather than against each other's summaries.

    python3 pika_bulk_stream.py captures/pika-laser-startup.pcapng --ep 0x81
    python3 pika_bulk_stream.py captures/pika-laser-startup.pcapng --ep 0x81 --json
    python3 pika_bulk_stream.py tests/fixtures/pika/laser-bus-framing.json --fixture
    python3 pika_bulk_stream.py --records tests/fixtures/pika/laser-meta-records.json
"""

import argparse
import collections
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pcapng_usb_extract import (  # noqa: E402
    LINKTYPE_USB_LINUX_MMAPPED, URB_BULK, decode_usb_record, iter_packets,
    resolve_device,
)

HEADER_LENGTH = 12          # the Pika's bulk payload header, in bytes
HEADER_TAG = 0x0c           # its first byte, which is that length
HEADER_KIND_LAST = 0x02     # bit in the kind byte marking a group's last header
META_RECORD_BYTES = 22      # one record on the De metadata node, measured live
META_HEADER_OFFSET = 10     # where the payload header starts inside that record


def decode_payload_header(payload: bytes) -> dict | None:
    """The framing before a chunk of stream payload, or None if absent.

    Measured, not assumed. The first byte is 12 and the header runs straight into
    payload. Bytes 2-5 are a u32 microsecond clock, constant across one group of
    chunks and stepping ~20100 us between groups. Bytes 6-7 are the same per-run
    state word the De metadata carries in the fifth u16 of every record - on this
    capture 50082 and 50083, one apart, so the low bit is the exposure tag that
    labels which of the two exposures a group is. Bytes 8-11 are two more u16s
    that move within a group. The kind byte is not a second copy of that tag: it
    splits the two groups of a period from each other - one carries 0x0c/0x0e and
    its partner 0x0d/0x0f - but it does not say which of them is which. On the bus
    capture its low bit tracked stream order in all 3204 periods and disagreed
    with the state word's low bit in 2312 of the 6410 groups; on the metadata path
    it tracked neither arrival nor clock order. Nothing here names a field the
    capture has not shown.
    """
    if len(payload) < HEADER_LENGTH or payload[0] != HEADER_TAG:
        return None
    kind = payload[1]
    state = struct.unpack('<H', payload[6:8])[0]
    return {
        'kind': kind,
        'is_last': bool(kind & HEADER_KIND_LAST),
        'clock_us': struct.unpack('<I', payload[2:6])[0],
        'state': state,
        'exposure_slot': state & 1,
        'u16_a': struct.unpack('<H', payload[8:10])[0],
        'u16_b': struct.unpack('<H', payload[10:12])[0],
    }


def decode_meta_record(record: bytes) -> dict | None:
    """One 22-byte record off the De metadata node, or None if it is not one.

    The record is this same payload header with a clock and a counter bolted in
    front of it, measured on a live recording (399 records over 24 buffers,
    2026-11-21): byte 10 is 12, the header's own length, in every one of the 399,
    and the state word at bytes 16-17 is the field the live path reads its
    exposure tag from. Bytes 0-7 are a u64 nanosecond clock on the host's own time
    base - it reads 0 to 3518 us after the kernel timestamp of the buffer the
    record arrived with (median 1499), because the records come as a burst
    spanning ~3 ms inside each buffer's window rather than at its start. Bytes
    8-9 are a u16 counter that leads the header's last u16 by 0 or 1.

    The u32 clock at bytes 12-15 is the device's own microsecond clock, not the
    host's: across those 24 groups the device clock advanced 400840 us while the
    host clock advanced 395649 us, so one is not the other plus a fixed offset.
    """
    if len(record) < META_HEADER_OFFSET + HEADER_LENGTH:
        return None
    header = decode_payload_header(record[META_HEADER_OFFSET:])
    if header is None:
        return None
    return dict(header,
                clock_ns=struct.unpack('<Q', record[0:8])[0],
                counter=struct.unpack('<H', record[8:10])[0])


def bulk_completions(path: str, endpoint: int, device: int | None = None):
    """Every bulk-IN completion on `endpoint`, in arrival order."""
    linktype = LINKTYPE_USB_LINUX_MMAPPED
    for packet in iter_packets(path):
        if packet.get('idb'):
            linktype = packet['linktype']
            continue
        record = decode_usb_record(packet['data'], linktype)
        if (record is None or record['xfer_type'] != URB_BULK
                or record['endpoint'] != endpoint or record['event'] not in ('C', 'E')):
            continue
        if device is not None and record['device'] != device:
            continue
        yield record


def segment_frames(transfers: list[dict], gap_us: int) -> list[dict]:
    """Cut the stream wherever the wire went quiet for gap_us or longer.

    A bulk endpoint delivers whole URBs back to back and stops between frames,
    so the silence - not a header, and not a byte count - is the boundary. The
    first and last groups may be partial: a capture starts and ends mid-frame,
    and saying so is the point of returning them with 'complete' set.
    """
    frames: list[dict] = []
    current: list[dict] = []
    for index, record in enumerate(transfers):
        if current and record['ts_us'] - current[-1]['ts_us'] >= gap_us:
            frames.append(current)
            current = []
        current.append(record)
    if current:
        frames.append(current)
    out = []
    for position, group in enumerate(frames):
        headers = []
        for offset, record in enumerate(group):
            header = decode_payload_header(record['payload'])
            if header is not None:
                headers.append({'urb': offset, **header})
        declared = sum(record['data_len'] for record in group)
        captured = sum(len(record['payload']) for record in group)
        out.append({
            'frame': position,
            'complete': 0 < position < len(frames) - 1,
            'first_ts_us': group[0]['ts_us'],
            'last_ts_us': group[-1]['ts_us'],
            'transfers': len(group),
            'declared_bytes': declared,
            'captured_bytes': captured,
            'headers': headers,
        })
    return out


def segment_groups(transfers: list[dict]) -> list[dict]:
    """Group the stream by the clock inside its payload headers.

    The header clock is the device's own marker for one exposure: it is constant
    across the chunks of one buffer and steps ~20100 us for the next one, which
    makes it the bus-side equivalent of a V4L2 buffer boundary. A header opens
    every other completion - one 8192-byte chunk carried by two 4096-byte URBs -
    and that stride is measured and reported, never assumed. Transfers before the
    first header are reported as their own unowned group rather than folded into
    the group they precede, because folding them would change the byte count of a
    group that is otherwise exactly one exposure.
    """
    groups: list[dict] = []
    pending: list[tuple[int, dict]] = []
    current = None
    for position, record in enumerate(transfers):
        header = decode_payload_header(record['payload'])
        if header is None:
            (pending if current is None
             else current['transfers']).append((position, record))
            continue
        if current is None or header['clock_us'] != current['clock_us']:
            if current is not None:
                groups.append(current)
            if pending:
                groups.append({'clock_us': None, 'transfers': pending,
                               'headers': []})
                pending = []
            current = {'clock_us': header['clock_us'],
                       'transfers': [(position, record)],
                       'headers': [dict(header, position=position)]}
            continue
        current['transfers'].append((position, record))
        current['headers'].append(dict(header, position=position))
    if current is not None:
        groups.append(current)
    if pending:
        groups.append({'clock_us': None, 'transfers': pending, 'headers': []})

    out = []
    for position, group in enumerate(groups):
        rows = group['transfers']
        headers = group['headers']
        states = {header['state'] for header in headers}
        # A zero-length completion carries no bytes and no header but is still a
        # stream event, so it is counted on its own and kept out of the stride:
        # the stride that matters is how many byte-carrying completions sit
        # between two headers, not how many URBs the host happened to complete.
        carrying_rank = {}
        for pos, record in rows:
            if record['data_len']:
                carrying_rank[pos] = len(carrying_rank)
        places = [carrying_rank[header['position']] for header in headers]
        declared = sum(record['data_len'] for _, record in rows)
        out.append({
            'group': position,
            'clock_us': group['clock_us'],
            'first_ts_us': rows[0][1]['ts_us'],
            'last_ts_us': rows[-1][1]['ts_us'],
            'transfers': len(rows),
            'carrying_transfers': len(carrying_rank),
            'empty_transfers': len(rows) - len(carrying_rank),
            'first_transfer': rows[0][0],
            'last_transfer': rows[-1][0],
            'declared_bytes': declared,
            'header_bytes': HEADER_LENGTH * len(headers),
            'payload_bytes': declared - HEADER_LENGTH * len(headers),
            'header_stride': sorted({later - earlier
                                     for earlier, later in zip(places, places[1:])}),
            # One state word per group is what makes the exposure tag usable: a
            # group that straddled two of them would have no single label.
            'state': next(iter(states)) if len(states) == 1 else None,
            'states': sorted(states),
            'exposure_slot': (next(iter(states)) & 1
                              if len(states) == 1 else None),
            'kinds': dict(collections.Counter(
                header['kind'] for header in headers)),
            'kinds_in_order': [header['kind'] for header in headers],
            # The kind byte also has a low bit, and it is tempting to read it as
            # the exposure tag the state word already carries. It is not: the two
            # agree in most groups and disagree in others, so the state word is
            # the label and the kind byte is reported beside it.
            'kind_slot': (headers[0]['kind'] & 1
                          if headers and len({header['kind'] & 1
                                             for header in headers}) == 1 else None),
            'u16_a': [header['u16_a'] for header in headers],
            'u16_b': [header['u16_b'] for header in headers],
        })
    return out


def pair_groups(groups: list[dict], max_clock_gap_us: int = 1000) -> dict:
    """Pair consecutive exposure groups into the period a decoder consumes.

    One period is two groups whose exposure tags differ: the pattern-lit and the
    ambient exposure of the same instant. Which two groups belong together comes
    from the device's own clock, not from arrival spacing. Consecutive groups sit
    ~20 us apart in clock when they are the two exposures of one period and
    ~20100 us apart when they are the same exposure of the next one, while their
    arrival gaps run the other way - 3 ms inside a period, 17 ms between periods -
    because the lit exposure is delivered first and its partner follows 3 ms later.
    Pairing on arrival spacing therefore joins the ambient exposure of one period
    to the lit exposure of the next, which is the wrong pair.

    Nothing is repaired: a group with no header, a group whose partner's clock is
    elsewhere, and two groups with the same tag are all reported as rejects rather
    than folded into a period.
    """
    periods: list[dict] = []
    rejects: list[dict] = []
    pending = None
    for group in groups:
        if group['clock_us'] is None:
            rejects.append({'group': group['group'], 'reason': 'no-header'})
            pending = None
            continue
        if group['exposure_slot'] is None:
            rejects.append({'group': group['group'],
                            'reason': 'mixed-exposure-tags',
                            'states': group['states']})
            pending = None
            continue
        if pending is None:
            pending = group
            continue
        clock_gap_us = abs(group['clock_us'] - pending['clock_us'])
        if clock_gap_us > max_clock_gap_us:
            rejects.append({'group': pending['group'], 'reason': 'partner-clock',
                            'clock_gap_us': clock_gap_us})
            pending = group
            continue
        if group['exposure_slot'] == pending['exposure_slot']:
            rejects.append({'group': pending['group'],
                            'reason': 'same-exposure-slot',
                            'slot': pending['exposure_slot']})
            pending = group
            continue
        lit = pending if pending['exposure_slot'] else group
        ambient = group if pending['exposure_slot'] else pending
        periods.append({
            'period': len(periods),
            'lit': lit,
            'ambient': ambient,
            # Which of the two landed first, kept separate from which is which:
            # the pair's identity comes from the state word, its arrival order
            # comes from the bus and is not the same thing.
            'first': (pending if pending['first_ts_us'] <= group['first_ts_us']
                      else group),
            'second': (group if pending['first_ts_us'] <= group['first_ts_us']
                       else pending),
            'clock_gap_us': clock_gap_us,
            'arrival_gap_us': ambient['first_ts_us'] - lit['first_ts_us'],
            'period_start_gap_us': (
                lit['first_ts_us'] - periods[-1]['lit']['first_ts_us']
                if periods else None),
            'clock_us': lit['clock_us'],
            'first_ts_us': min(lit['first_ts_us'], ambient['first_ts_us']),
            'payload_bytes': lit['payload_bytes'] + ambient['payload_bytes'],
        })
        pending = None
    if pending is not None:
        rejects.append({'group': pending['group'], 'reason': 'incomplete-period'})
    return {'periods': periods, 'rejects': rejects}


def meta_records_from_manifest(path: str) -> tuple[list[dict], int]:
    """The metadata records of a tools/pika_capture.py recording, in buffer order.

    The manifest keeps each buffer's metadata packet as hex next to the records
    the capture tool split out of it. The hex is re-split here, so the record
    layout is re-derived from the bytes rather than trusted from the recording.
    Returns the records and the number of 22-byte fragments that did not decode.
    """
    with open(path) as handle:
        manifest = json.load(handle)
    records: list[dict] = []
    malformed = 0
    for entry in manifest.get('frames', []):
        packet = bytes.fromhex((entry.get('metadata') or {}).get('hex') or '')
        for off in range(0, len(packet) - META_RECORD_BYTES + 1,
                         META_RECORD_BYTES):
            raw = packet[off:off + META_RECORD_BYTES]
            record = decode_meta_record(raw)
            if record is None:
                malformed += 1
                continue
            record.update(raw=raw, buffer=entry['index'], offset=off,
                          kernel_ts_us=entry['kernel_ts_us'])
            records.append(record)
    return records, malformed


def meta_records_from_fixture(path: str) -> tuple[list[dict], int]:
    """The records of a fixture carved by carve_bulk_fixture.py --records.

    Same records, re-derived from the verbatim 22-byte hex the fixture keeps, so
    the tests read the bytes and not a pre-chewed summary of them.
    """
    with open(path) as handle:
        fixture = json.load(handle)
    records: list[dict] = []
    malformed = 0
    for entry in fixture.get('records_verbatim', []):
        raw = bytes.fromhex(entry['hex'])
        record = decode_meta_record(raw)
        if record is None:
            malformed += 1
            continue
        record.update(raw=raw, buffer=entry['buffer'], offset=entry['offset'],
                      kernel_ts_us=entry['kernel_ts_us'])
        records.append(record)
    return records, malformed


def records_as_transfers(records: list[dict]) -> list[dict]:
    """Metadata records as stream transfers, so one segmenter reads both paths.

    A record's header half is the same 12 bytes the bulk stream carries, so
    segment_groups and pair_groups apply to records unchanged once each record is
    reduced to that half. ts_us is the record's own clock in microseconds - the
    host's time base - so the order these arrive in is the order the records were
    queued, which is not the order of the device clock inside them.
    """
    return [{'ts_us': record['clock_ns'] // 1000,
             'urb_len': META_RECORD_BYTES,
             'data_len': HEADER_LENGTH,
             'payload': record['raw'][META_HEADER_OFFSET:]}
            for record in records]


def analyse_records(records: list[dict], malformed: int = 0) -> dict:
    """The framing of a metadata recording, by the segmenters the bus uses."""
    if not records:
        return {'source': 'metadata records', 'records': 0, 'groups': []}
    transfers = records_as_transfers(records)
    groups = segment_groups(transfers)
    paired = pair_groups(groups)
    owned = [group for group in groups if group['clock_us'] is not None]
    buffers = sorted({record['buffer'] for record in records})
    offsets = sorted(record['clock_ns'] // 1000 - record['kernel_ts_us']
                     for record in records)
    clocks = [group['clock_us'] for group in owned]
    host = [min(record['clock_ns'] for record in records
                if record['buffer'] == buffer) // 1000 for buffer in buffers]
    return {
        'source': 'metadata records',
        'records': len(records),
        'malformed_records': malformed,
        'buffers': len(buffers),
        'records_per_buffer': dict(sorted(collections.Counter(
            collections.Counter(
                record['buffer'] for record in records).values()).items())),
        'record_clock_minus_buffer_clock_us': {
            'min': offsets[0], 'median': offsets[len(offsets) // 2],
            'max': offsets[-1]},
        'counter_minus_header_u16_b': dict(sorted(collections.Counter(
            record['counter'] - record['u16_b'] for record in records).items())),
        'last_flagged_headers_per_buffer': dict(sorted(collections.Counter(
            sum(1 for record in records
                if record['buffer'] == buffer and record['is_last'])
            for buffer in buffers).items())),
        'device_clock_span_us': max(clocks) - min(clocks),
        'host_clock_span_across_buffers_us': max(host) - min(host),
        'state_words': dict(collections.Counter(
            record['state'] for record in records).most_common(6)),
        'kinds': dict(collections.Counter(
            record['kind'] for record in records).most_common(8)),
        'groups': groups,
        'periods': paired['periods'],
        'rejects': paired['rejects'],
        'group_summary': {
            'count': len(groups),
            'owned': len(owned),
            'headers_per_group': dict(collections.Counter(
                len(group['kinds_in_order']) for group in owned).most_common(8)),
            'states': dict(collections.Counter(
                state for group in owned for state in group['states']).most_common(6)),
            'slots': dict(collections.Counter(
                group['exposure_slot'] for group in owned).most_common(6)),
            'kind_low_bit_against_slot': dict(collections.Counter(
                (group['kind_slot'], group['exposure_slot'])
                for group in owned).most_common(6)),
            'clock_step_us_top': dict(collections.Counter(
                following['clock_us'] - group['clock_us']
                for group, following in zip(owned, owned[1:])
                if following['clock_us'] >= group['clock_us']).most_common(12)),
        },
        'period_summary': {
            'count': len(paired['periods']),
            'rejected_groups': len(paired['rejects']),
            'reject_reasons': dict(collections.Counter(
                reject['reason'] for reject in paired['rejects']).most_common(8)),
            'lit_first': sum(1 for period in paired['periods']
                             if period['lit']['group'] < period['ambient']['group']),
            'kind_bit_of_lit': dict(collections.Counter(
                period['lit']['kind_slot']
                for period in paired['periods']).most_common(4)),
            'kind_bit_of_first': dict(collections.Counter(
                period['first']['kind_slot']
                for period in paired['periods']).most_common(4)),
            'clock_gap_us_top': dict(collections.Counter(
                period['clock_gap_us'] for period in paired['periods']).most_common(8)),
        },
    }


def analyse_transfers(transfers: list[dict], endpoint: int,
                      gap_us: int = 2000) -> dict:
    """The framing of a list of bulk completions, however they were obtained."""
    if not transfers:
        return {'endpoint': '0x%02x' % endpoint, 'transfers': 0, 'frames': []}

    sizes = collections.Counter(
        (record['urb_len'], record['data_len'], len(record['payload']))
        for record in transfers)
    gaps = collections.Counter()
    for previous, following in zip(transfers, transfers[1:]):
        gap = following['ts_us'] - previous['ts_us']
        gaps[min(gap, 100_000)] += 1

    frames = segment_frames(transfers, gap_us)
    groups = segment_groups(transfers)
    paired = pair_groups(groups)
    spans = [following['first_ts_us'] - frame['first_ts_us']
             for frame, following in zip(frames, frames[1:])]
    header_offsets = collections.Counter(
        header['urb'] for frame in frames for header in frame['headers'])
    kinds = collections.Counter(
        header['kind'] for frame in frames for header in frame['headers'])
    clocks_per_frame = collections.Counter(
        len({header['clock_us'] for header in frame['headers']}) for frame in frames)

    truncated = sum(1 for record in transfers
                    if len(record['payload']) < record['data_len'])
    owned = [group for group in groups if group['clock_us'] is not None]
    group_spans = [following['first_ts_us'] - group['first_ts_us']
                   for group, following in zip(owned, owned[1:])]
    period_spans = [period['period_start_gap_us'] for period in paired['periods']
                    if period['period_start_gap_us'] is not None]
    return {
        'endpoint': '0x%02x' % endpoint,
        'transfers': len(transfers),
        'empty_transfers': sum(1 for record in transfers if not record['data_len']),
        'first_ts_us': transfers[0]['ts_us'],
        'last_ts_us': transfers[-1]['ts_us'],
        'duration_s': round((transfers[-1]['ts_us'] - transfers[0]['ts_us']) / 1e6, 3),
        'declared_bytes': sum(record['data_len'] for record in transfers),
        'captured_bytes': sum(len(record['payload']) for record in transfers),
        'truncated_transfers': truncated,
        'urb_sizes': [{'urb_len': a, 'data_len': b, 'captured': c, 'count': n}
                      for (a, b, c), n in sizes.most_common(8)],
        'gap_us_top': [{'gap_us': g, 'count': n} for g, n in gaps.most_common(12)],
        'frames': frames,
        'groups': groups,
        'periods': paired['periods'],
        'rejects': paired['rejects'],
        'group_summary': {
            'count': len(groups),
            'owned': len(owned),
            'payload_bytes_per_group': dict(collections.Counter(
                group['payload_bytes'] for group in owned).most_common(8)),
            'transfers_per_group': dict(collections.Counter(
                group['transfers'] for group in owned).most_common(8)),
            'carrying_transfers_per_group': dict(collections.Counter(
                group['carrying_transfers'] for group in owned).most_common(8)),
            'empty_transfers_per_group': dict(collections.Counter(
                group['empty_transfers'] for group in owned).most_common(8)),
            'headers_per_group': dict(collections.Counter(
                len(group['kinds_in_order']) for group in owned).most_common(8)),
            'header_stride': dict(collections.Counter(
                tuple(group['header_stride']) for group in owned).most_common(6)),
            'states': dict(collections.Counter(
                state for group in owned for state in group['states']).most_common(6)),
            'slots': dict(collections.Counter(
                group['exposure_slot'] for group in owned).most_common(6)),
            'kind_low_bit_against_slot': dict(collections.Counter(
                (group['kind_slot'], group['exposure_slot'])
                for group in owned).most_common(6)),
            'kind_sequences': dict(collections.Counter(
                ' '.join('%02x' % kind for kind in group['kinds_in_order'])
                for group in owned).most_common(4)),
            'group_start_gap_ms_top': dict(collections.Counter(
                round(span / 1000) for span in group_spans).most_common(12)),
            'clock_step_us_top': dict(collections.Counter(
                b['clock_us'] - a['clock_us']
                for a, b in zip(owned, owned[1:])
                if b['clock_us'] >= a['clock_us']).most_common(12)),
        },
        'period_summary': {
            'count': len(paired['periods']),
            'rejected_groups': len(paired['rejects']),
            'reject_reasons': dict(collections.Counter(
                reject['reason'] for reject in paired['rejects']).most_common(8)),
            'lit_first': sum(1 for period in paired['periods']
                             if period['lit']['group'] < period['ambient']['group']),
            # Is the kind byte's low bit the exposure tag, or the order the two
            # groups of a period land in? If it were the tag, kind_bit_of_lit
            # would hold one value; if it were the order, kind_bit_of_first
            # would hold one value.
            'kind_bit_of_lit': dict(collections.Counter(
                period['lit']['kind_slot']
                for period in paired['periods']).most_common(4)),
            'kind_bit_of_first': dict(collections.Counter(
                period['first']['kind_slot']
                for period in paired['periods']).most_common(4)),
            'arrival_gap_ms_top': dict(collections.Counter(
                round(period['arrival_gap_us'] / 1000)
                for period in paired['periods']).most_common(8)),
            'clock_gap_us_top': dict(collections.Counter(
                period['clock_gap_us'] for period in
                paired['periods']).most_common(8)),
            'period_start_gap_ms_top': dict(collections.Counter(
                round(span / 1000) for span in period_spans).most_common(8)),
            'payload_bytes_per_period': dict(collections.Counter(
                period['payload_bytes']
                for period in paired['periods']).most_common(6)),
        },
        'frame_summary': {
            'count': len(frames),
            'transfers_per_frame': dict(collections.Counter(
                frame['transfers'] for frame in frames).most_common(8)),
            'declared_bytes_per_frame': dict(collections.Counter(
                frame['declared_bytes'] for frame in frames).most_common(8)),
            'headers_per_frame': dict(collections.Counter(
                len(frame['headers']) for frame in frames).most_common(8)),
            'header_offsets': dict(sorted(header_offsets.items())[:24]),
            'header_kinds': dict(kinds.most_common(8)),
            'distinct_clocks_per_frame': dict(clocks_per_frame.most_common(6)),
            'frame_span_ms_top': dict(collections.Counter(
                round(span / 1000) for span in spans).most_common(12)),
        },
    }


def analyse(path: str, endpoint: int, device: int | None = None,
            gap_us: int = 2000, limit: int = 0) -> dict:
    transfers = []
    for record in bulk_completions(path, endpoint, device):
        transfers.append(record)
        if limit and len(transfers) >= limit:
            break
    return analyse_transfers(transfers, endpoint, gap_us)


def transfers_from_rows(rows: list[dict]) -> list[dict]:
    """Rebuild transfer records from the rows of a carved fixture.

    A row keeps the kernel timestamp, the submitted URB size, the declared and
    captured data lengths, and the 12 leading bytes of any completion that opens
    with a header. That is all the framing turns on: the segmenters read the
    header, and the byte counts read the declared length. The payload past the
    header is zero-filled to the captured length so the truncation accounting
    stays honest; those bytes are placeholders, not device data, and nothing here
    reads them. A zero-length completion stays zero-length - it is a stream event,
    not a gap to paper over.
    """
    transfers = []
    for row in rows:
        head = bytes.fromhex(row['head']) if row['head'] else b''
        filler = max(0, row['captured_len'] - len(head))
        transfers.append({'ts_us': row['ts_us'],
                          'urb_len': row.get('urb_len', row['data_len']),
                          'data_len': row['data_len'],
                          'payload': head + bytes(filler)})
    return transfers


def format_analysis(result: dict) -> str:
    lines = ['endpoint %s' % result['endpoint']]
    if not result['transfers']:
        lines.append('  no bulk completions on this endpoint')
        return '\n'.join(lines)
    lines.append('  %d transfers, t+%.3f..%.3f s (%.3f s)'
                 % (result['transfers'], result['first_ts_us'] / 1e6,
                    result['last_ts_us'] / 1e6, result['duration_s']))
    lines.append('  declared %d B, captured %d B, %d transfers truncated'
                 % (result['declared_bytes'], result['captured_bytes'],
                    result['truncated_transfers']))
    for size in result['urb_sizes']:
        lines.append('    urb_len %d -> data_len %d, captured %d: %d times'
                     % (size['urb_len'], size['data_len'], size['captured'],
                        size['count']))
    lines.append('  inter-transfer gaps (us): ' + ', '.join(
        '%s x%d' % (g['gap_us'], g['count']) for g in result['gap_us_top']))
    summary = result['frame_summary']
    lines.append('  frames cut at >= 2 ms of silence: %d' % summary['count'])
    for label, key in (('transfers/frame', 'transfers_per_frame'),
                       ('declared bytes/frame', 'declared_bytes_per_frame'),
                       ('headers/frame', 'headers_per_frame'),
                       ('clocks/frame', 'distinct_clocks_per_frame'),
                       ('frame span ms', 'frame_span_ms_top')):
        lines.append('    %-22s %s' % (label, summary[key]))
    lines.append('    header kind bytes     %s' % summary['header_kinds'])
    lines.append('    header URB offsets    %s' % summary['header_offsets'])
    groups = result['group_summary']
    lines.append('  groups cut by the header clock: %d (%d owned)'
                 % (groups['count'], groups['owned']))
    for label, key in (('payload bytes/group', 'payload_bytes_per_group'),
                       ('transfers/group', 'transfers_per_group'),
                       ('carrying/group', 'carrying_transfers_per_group'),
                       ('empty/group', 'empty_transfers_per_group'),
                       ('headers/group', 'headers_per_group'),
                       ('header stride (transfers)', 'header_stride'),
                       ('state words', 'states'),
                       ('exposure slots', 'slots'),
                       ('kind bit vs slot', 'kind_low_bit_against_slot'),
                       ('group start gap ms', 'group_start_gap_ms_top'),
                       ('clock step us', 'clock_step_us_top')):
        lines.append('    %-22s %s' % (label, groups[key]))
    for sequence, count in groups['kind_sequences'].items():
        lines.append('    kind sequence x%d: %s' % (count, sequence))
    periods = result['period_summary']
    lines.append('  periods paired from the tags: %d, %d groups rejected %s'
                 % (periods['count'], periods['rejected_groups'],
                    periods['reject_reasons']))
    for label, key in (('arrival gap ms', 'arrival_gap_ms_top'),
                       ('clock gap us', 'clock_gap_us_top'),
                       ('period start gap ms', 'period_start_gap_ms_top'),
                       ('payload bytes/period', 'payload_bytes_per_period')):
        lines.append('    %-22s %s' % (label, periods[key]))
    lines.append('    lit buffer first in the pair: %d of %d'
                 % (periods['lit_first'], periods['count']))
    lines.append('    kind bit of the lit buffer  %s' % periods['kind_bit_of_lit'])
    lines.append('    kind bit of the first one   %s' % periods['kind_bit_of_first'])
    for group in result['groups'][:4]:
        lines.append('  group %d: clock %s state %s slot %s, %d transfers, '
                     '%d B payload, kinds %s'
                     % (group['group'], group['clock_us'], group['state'],
                        group['exposure_slot'], group['transfers'],
                        group['payload_bytes'],
                        ' '.join('%02x' % kind for kind in
                                 group['kinds_in_order'])))
        lines.append('      u16_a %s' % group['u16_a'][:12])
        lines.append('      u16_b %s' % group['u16_b'][:12])
    for frame in result['frames'][:3]:
        lines.append('  frame %d: %d transfers, %d B, %d headers, complete=%s'
                     % (frame['frame'], frame['transfers'],
                        frame['declared_bytes'], len(frame['headers']),
                        frame['complete']))
        for header in frame['headers'][:6]:
            lines.append('      urb %-3d kind 0x%02x clock %d state %d a %d b %d'
                         % (header['urb'], header['kind'], header['clock_us'],
                            header['state'], header['u16_a'], header['u16_b']))
    return '\n'.join(lines)


def format_records(result: dict) -> str:
    """The metadata-record framing, in the same shape as the bus framing."""
    group = result['group_summary']
    period = result['period_summary']
    lines = ['metadata records: %d over %d buffers, %d fragments did not decode'
             % (result['records'], result['buffers'],
                result['malformed_records'])]
    lines.append('  records per buffer          %s' % result['records_per_buffer'])
    lines.append('  record clock - buffer clock us %s'
                 % result['record_clock_minus_buffer_clock_us'])
    lines.append('  counter - header u16_b      %s'
                 % result['counter_minus_header_u16_b'])
    lines.append('  last-flagged headers/buffer %s'
                 % result['last_flagged_headers_per_buffer'])
    lines.append('  device clock span %d us across groups, host clock span %d us '
                 'across buffers'
                 % (result['device_clock_span_us'],
                    result['host_clock_span_across_buffers_us']))
    lines.append('  state words                 %s' % result['state_words'])
    lines.append('  kinds                       %s'
                 % {hex(kind): n for kind, n in result['kinds'].items()})
    lines.append('  exposure groups: %d (%d with a clock), headers/group %s'
                 % (group['count'], group['owned'], group['headers_per_group']))
    lines.append('  kind bit vs slot            %s'
                 % group['kind_low_bit_against_slot'])
    lines.append('  clock step us               %s' % group['clock_step_us_top'])
    lines.append('  periods paired from the tags: %d, %d groups rejected %s'
                 % (period['count'], period['rejected_groups'],
                    period['reject_reasons']))
    lines.append('  kind bit of the lit buffer  %s' % period['kind_bit_of_lit'])
    lines.append('  kind bit of the first one   %s' % period['kind_bit_of_first'])
    return '\n'.join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(
        description='Segment one bulk data endpoint of a usbmon capture into '
                    'frames, exposure groups and periods.')
    ap.add_argument('capture', nargs='?', default=None,
                    help='pcap/pcapng capture, or a fixture carved by '
                         'carve_bulk_fixture.py when --fixture is given')
    ap.add_argument('--fixture', action='store_true',
                    help='read the rows of a carved fixture instead of a capture')
    ap.add_argument('--records', metavar='RECORDS', default=None,
                    help='segment the metadata records of a tools/pika_capture.py '
                         'recording manifest (or of a fixture carved by '
                         'carve_bulk_fixture.py --records, with --fixture); the '
                         'records carry the same payload header, so the same '
                         'segmenters read them')
    ap.add_argument('--ep', type=lambda text: int(text, 0), default=0x81,
                    help='bulk IN endpoint to segment, 0x81')
    ap.add_argument('--device', type=lambda text: int(text, 0), default=None)
    ap.add_argument('--bus', type=lambda text: int(text, 0), default=None)
    ap.add_argument('--vid', default=None, help='vendor id to resolve, 0x2BC5')
    ap.add_argument('--pid', default=None, help='product id to resolve, 0x0C0B')
    ap.add_argument('--gap-us', type=int, default=2000,
                    help='silence that means a frame boundary, us')
    ap.add_argument('--limit', type=int, default=0,
                    help='stop after this many transfers (0 = all)')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()

    if args.records:
        records, malformed = (
            meta_records_from_fixture(args.records) if args.fixture
            else meta_records_from_manifest(args.records))
        result = analyse_records(records, malformed)
        print(json.dumps(result, indent=1) if args.json else format_records(result))
        return 0
    if not args.capture:
        ap.error('a capture (or fixture) path is required')
    if args.fixture:
        with open(args.capture) as handle:
            rows = json.loads(handle.read())['transfers_verbatim']
        if args.limit:
            rows = rows[:args.limit]
        result = analyse_transfers(transfers_from_rows(rows), args.ep, args.gap_us)
    else:
        device = resolve_device(args.capture, args.device,
                                int(args.vid, 0) if args.vid else None,
                                int(args.pid, 0) if args.pid else None, args.bus)
        result = analyse(args.capture, args.ep, device, args.gap_us, args.limit)
    print(json.dumps(result, indent=1) if args.json else format_analysis(result))
    return 0


if __name__ == '__main__':
    sys.exit(main())
