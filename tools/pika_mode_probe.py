#!/usr/bin/env python3
"""Probe the Creality Pika's laser and NIR operating modes, read-only where possible.

The device reports three work modes in property 4034 - "Laser Lines Scan",
"Speckle Scan" and "Factory Calibration" - but reading their names does not
establish how to select them or what each one puts on the infrared sensor. The
Orbbec SDK source in /tmp/orbbec_sdk_v2 says the selection path is
OB_STRUCT_CURRENT_DEPTH_ALG_MODE (1043): read it with GET_STRUCTURE_DATA_V1_1
(27), write a full 52-byte OBDepthWorkMode_Internal with SET_STRUCTURE_DATA_V1_1
(28) while no stream is active, then reinitialize the device. This tool reads
1043/1103 but does not send that write.

This tool separates two questions that have to stay separate:

  1. What does the firmware expose? Candidate property ids are read with
     GET_PROPERTY (1), GET_COMMAND_VERSION_V1_1 (26), GET_STRUCTURE_DATA_V1_1
     (27), and the read-direction INIT/FINISH pair (29/31). No unknown
     SET_PROPERTY or structure-write request is sent.

  2. What does the infrared camera see under each known illumination preset?
     The only writes are the already-known illumination gates/modifiers handled
     by tools/pika_capture.py, and they are restored in a finally.

The image classifier is deliberately conservative. It reports line-like,
speckle-like, lit/unclassified, or dark/ambient from measured projections,
run lengths and local differences. It does not claim a mode name from a preset
label. Use --timeline-seconds 10-15 when the official app's line-mode startup
behaviour matters: the blue lasers may spend several seconds finding the object
before the line pattern settles.
"""
import argparse
import json
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_pika_protocol import (  # noqa: E402
    PIKA_PRODUCT_ID, PIKA_VENDOR_ID, PRESETS, PROP_KEEP_ALIVE, WARMUP_FRAMES,
    XuTransport, build_command_version, build_finish_structure_list,
    build_get_property, build_get_structure_data_v1_1, build_heartbeat,
    build_init_structure_list, build_get_structure_data, describe_error,
    find_pika_nodes, property_values)
from pika_capture import (  # noqa: E402
    V4L2_BUF_TYPE_VIDEO_CAPTURE, V4l2Stream, bimodality, capture,
    group_frame_pairs, illuminate, pick_function, teardown_illumination)
from pika_calibration import (  # noqa: E402
    decode_work_mode_record, decode_work_modes, read_structure_list)

DEFAULT_PROPS = tuple(range(4020, 4050))
CURRENT_MODE_PROPS = (1043, 1103)
# Not an illumination preset: stream and classify without a single XU write.
# The firmware owns laser control (SDK OB_PROP_LASER_CONTROL_INT 182 is
# documented as 0 off / 1 on / 2 auto), so anything we write competes with it.
# 'watch' is how the firmware's own startup sequence gets observed unopposed.
PASSIVE_PRESET = 'watch'
DEFAULT_PRESETS = (
    'off', 'mixed-blue', 'speckle-lit',
    'line-mode-0', 'line-mode-1', 'line-mode-2', 'line-mode-3',
    'line-mode-4', 'line-mode-5', 'line-mode-6',
)
# The SDK's write directions. This tool's protocol probe must never send them.
WRITE_OPCODES = frozenset((2, 4, 28, 32, 33, 34))


def parse_props(spec):
    """Parse '4026,4034' or '4020-4049' into a tuple of property ids."""
    if not spec:
        return DEFAULT_PROPS
    props = []
    for part in spec.replace(' ', '').split(','):
        if not part:
            continue
        if '-' in part:
            a, b = part.split('-', 1)
            props.extend(range(int(a), int(b) + 1))
        else:
            props.append(int(part))
    return tuple(props)



def probe_property(transport, prop):
    """GET_PROPERTY only. Returns the five reported int32s when declared."""
    r = transport.transceive(build_get_property(prop))
    values = property_values(r)
    return {
        'property': prop,
        'opcode': 1,
        'error': describe_error(r['error']),
        'error_code': r['error'],
        'declared': r.get('declared', 0),
        'values': values,
        'raw_hex': r.get('data', b'').hex(),
    }


def probe_command_version(transport, prop):
    """GET_COMMAND_VERSION_V1_1 only. Records the raw reply if layout differs."""
    r = transport.transceive(build_command_version(prop))
    out = {
        'property': prop,
        'opcode': 26,
        'error': describe_error(r['error']),
        'error_code': r['error'],
        'declared': r.get('declared', 0),
        'cmd_ver': None,
        'raw_hex': r.get('data', b'').hex(),
    }
    if not r['error'] and len(r.get('data', b'')) >= 2:
        out['cmd_ver'] = struct.unpack('<H', r['data'][:2])[0]
    return out


def probe_structure_size(transport, prop):
    """INIT(29) then FINISH(31), without READ(30).

    This asks only whether the firmware will open a read session and what size
    it declares. FINISH is always attempted: an INIT that is not closed leaves a
    read session behind on the device.
    """
    out = {
        'property': prop,
        'opcodes': [29, 31],
        'error': None,
        'error_code': None,
        'cmd_ver': None,
        'declared_total': None,
        'finish_error': None,
        'raw_hex': '',
    }
    init = transport.transceive(build_init_structure_list(prop))
    out['error'] = describe_error(init['error'])
    out['error_code'] = init['error']
    out['declared'] = init.get('declared', 0)
    out['raw_hex'] = init.get('data', b'').hex()
    if not init['error'] and len(init.get('data', b'')) >= 6:
        out['cmd_ver'], out['declared_total'] = struct.unpack('<HI', init['data'][:6])
    try:
        finish = transport.transceive(build_finish_structure_list(prop))
        out['finish_error'] = describe_error(finish['error'])
    except Exception as exc:
        out['finish_error'] = 'finish failed: %s' % exc
    return out


def probe_candidates(transport, props=DEFAULT_PROPS):
    """Read-only discovery over a property range.

    The returned sent-opcode list is part of the evidence: a caller can assert
    that no write opcode was emitted.
    """
    sent = []

    class RecordingTransport:
        def __init__(self, inner):
            self.inner = inner

        def transceive(self, request, retries=3):
            opcode = struct.unpack('<H', request[4:6])[0]
            sent.append(opcode)
            return self.inner.transceive(request, retries=retries)

    rec = RecordingTransport(transport)
    properties = [probe_property(rec, p) for p in props]
    command_versions = [probe_command_version(rec, p) for p in props]
    structures = [probe_structure_size(rec, p) for p in props]
    return {
        'properties': properties,
        'command_versions': command_versions,
        'structures': structures,
        'sent_opcodes': sent,
        'write_opcodes_sent': [op for op in sent if op in WRITE_OPCODES],
    }


def read_work_modes(transport):
    """Read and decode 4034, preserving the paging warnings."""
    result = read_structure_list(transport, 4034)
    modes, warnings = ([], list(result.get('warnings', [])))
    if result.get('data'):
        try:
            modes, decode_warnings = decode_work_modes(result['data'])
            warnings.extend(decode_warnings)
        except Exception as exc:
            warnings.append('decode failed: %s' % exc)
    return {
        'property': 4034,
        'method': result.get('method'),
        'cmd_ver': result.get('cmd_ver'),
        'declared_total': result.get('declared_total'),
        'bytes_read': len(result.get('data', b'')),
        'complete': result.get('complete'),
        'offset_honored': result.get('offset_honored'),
        'modes': modes,
        'warnings': warnings,
        'raw_hex': result.get('data', b'').hex(),
    }


def read_current_work_mode(transport, prop):
    """Read one current depth-work-mode structure with opcode 27.

    1043 is the SDK's OB_STRUCT_CURRENT_DEPTH_ALG_MODE. 1103 is the V2 variant
    with a version field; many firmwares do not expose it, so a refusal is
    evidence, not a crash.
    """
    r = transport.transceive(build_get_structure_data_v1_1(prop))
    out = {
        'property': prop,
        'opcode': 27,
        'error': describe_error(r['error']),
        'error_code': r['error'],
        'declared': r.get('declared', 0),
        'cmd_ver': None,
        'record': None,
        'warnings': [],
        'raw_hex': r.get('data', b'').hex(),
    }
    data = r.get('data', b'')
    if r['error']:
        return out
    if len(data) < 2:
        out['warnings'].append('reply declared %d bytes, cmdVer needs 2' % len(data))
        return out
    out['cmd_ver'] = struct.unpack('<H', data[:2])[0]
    record = data[2:]
    if not record:
        out['warnings'].append('cmdVer answered but no structure bytes followed')
        return out
    decoded, warnings = decode_work_mode_record(record, versioned=(prop == 1103))
    out['record'] = decoded
    out['warnings'].extend(warnings)
    return out


def read_current_work_modes(transport, props=CURRENT_MODE_PROPS):
    """Read the current-mode properties and correlate them with 4034."""
    return [read_current_work_mode(transport, prop) for prop in props]


def match_current_to_list(current_modes, work_modes):
    """Return current records annotated with the list entry they match."""
    modes = (work_modes or {}).get('modes', [])
    matches = []
    for current in current_modes or []:
        record = current.get('record')
        if not record:
            continue
        by_checksum = [m for m in modes if m.get('checksum') == record.get('checksum')]
        by_name = [m for m in modes if m.get('name') == record.get('name')]
        chosen = by_checksum or by_name
        matches.append({
            'property': current.get('property'),
            'name': record.get('name'),
            'checksum': record.get('checksum'),
            'option_code': record.get('option_code'),
            'matched_by': 'checksum' if by_checksum else ('name' if by_name else None),
            'in_list': bool(chosen),
            'list_index': modes.index(chosen[0]) if chosen else None,
        })
    return matches


def _peak_ratio(counts):
    if not counts:
        return 0.0
    mean = sum(counts) / float(len(counts))
    if mean <= 0:
        return 0.0
    return round(max(counts) / mean, 3)


def _max_row_run(bright):
    best = 0
    for row in bright:
        run = 0
        for value in row:
            run = run + 1 if value else 0
            if run > best:
                best = run
    return best


def _max_col_run(bright):
    if not bright:
        return 0
    best = 0
    for x in range(len(bright[0])):
        run = 0
        for row in bright:
            run = run + 1 if row[x] else 0
            if run > best:
                best = run
    return best


def pattern_signature(frame, width, height, step=4):
    """Measure whether a raw GREY frame looks dark, line-like, or speckle-like.

    The classifier samples the frame rather than doing full-resolution connected
    components: this is a bench probe, not a reconstruction decoder. The values
    it returns are evidence for a human to compare, not a mode name.
    """
    if width <= 0 or height <= 0:
        raise ValueError('frame dimensions must be positive')
    if len(frame) < width * height:
        raise ValueError('frame is %d bytes, %dx%d needs %d'
                         % (len(frame), width, height, width * height))
    step = max(1, int(step))
    xs = range(0, width, step)
    ys = range(0, height, step)
    grid = [[frame[y * width + x] for x in xs] for y in ys]
    if not grid or not grid[0]:
        return {'kind': 'empty', 'mean': 0.0, 'max': 0}

    flat = [v for row in grid for v in row]
    mean = sum(flat) / float(len(flat))
    maxv = max(frame[:width * height])
    threshold = max(80, int(mean + 40))
    bright = [[v >= threshold for v in row] for row in grid]
    bright_count = sum(sum(1 for v in row if v) for row in bright)
    bright_fraction = bright_count / float(len(flat))

    row_counts = [sum(1 for v in row if v) for row in bright]
    col_counts = [sum(1 for row in bright if row[x]) for x in range(len(xs))]
    row_peak = _peak_ratio(row_counts)
    col_peak = _peak_ratio(col_counts)
    max_row_run = _max_row_run(bright)
    max_col_run = _max_col_run(bright)
    max_run = max(max_row_run, max_col_run)
    max_run_fraction = max_run / float(max(len(xs), len(ys)))

    horiz = 0
    horiz_n = 0
    for row in grid:
        for x in range(len(row) - 1):
            horiz += abs(row[x] - row[x + 1])
            horiz_n += 1
    vert = 0
    vert_n = 0
    for y in range(len(grid) - 1):
        upper = grid[y]
        lower = grid[y + 1]
        for x in range(len(upper)):
            vert += abs(upper[x] - lower[x])
            vert_n += 1
    local_diff = 0.0
    if horiz_n or vert_n:
        local_diff = ((horiz / float(horiz_n) if horiz_n else 0.0) +
                      (vert / float(vert_n) if vert_n else 0.0)) / 2.0

    line_like = ((max_row_run >= max(2, len(xs) // 4) and row_peak >= 2.0) or
                 (max_col_run >= max(2, len(ys) // 4) and col_peak >= 2.0))
    speckle_like = (not line_like and
                    bright_fraction >= 0.02 and
                    local_diff >= 18.0 and
                    max_run_fraction < 0.25)

    if maxv < 80:
        kind = 'dark/ambient'
    elif bright_fraction < 0.01:
        kind = 'dim/unclassified'
    elif line_like:
        kind = 'line-like'
    elif speckle_like:
        kind = 'speckle-like'
    else:
        kind = 'lit/unclassified'

    return {
        'kind': kind,
        'mean': round(mean, 3),
        'max': maxv,
        'threshold': threshold,
        'bright_fraction': round(bright_fraction, 5),
        'row_peak_ratio': row_peak,
        'col_peak_ratio': col_peak,
        'max_row_run': max_row_run,
        'max_col_run': max_col_run,
        'max_run_fraction': round(max_run_fraction, 4),
        'local_diff': round(local_diff, 3),
        'sample_step': step,
    }



def save_pgm(path, frame, width, height):
    with open(path, 'wb') as f:
        f.write(b'P5\n%d %d\n255\n' % (width, height))
        f.write(frame)


def capture_mode_evidence(node_pair, preset, exposure, fps, frames, skip,
                          width=1280, height=960, step=4, out_dir=None,
                          save_frames=False):
    """Capture one preset and return per-frame signatures plus pairing stats."""
    resolve_preset(preset)
    transport = None
    baseline = {}
    try:
        if preset != PASSIVE_PRESET:
            transport, baseline = illuminate(node_pair['capture'], preset,
                                             exposure)
        kept, packets, info = capture(node_pair, ('GREY', width, height),
                                      fps, frames, skip=skip, with_meta=True)
    finally:
        teardown_illumination(transport, baseline)

    entries = []
    for i, (seq, data, ts) in enumerate(kept):
        sig = pattern_signature(data, info['width'], info['height'], step=step)
        entries.append({
            'index': i,
            'sequence': seq,
            'kernel_ts_us': ts,
            'bytes': len(data),
            'signature': sig,
            'metadata_records': len(packets[i][1]) // 22 if packets[i] else 0,
        })

    groups = group_frame_pairs(entries, fps) if entries else []
    means = [e['signature']['mean'] for e in entries]
    gap, noise, bimodal = bimodality(means) if len(means) >= 4 else (0.0, 0.0, False)
    kinds = [e['signature']['kind'] for e in entries]
    dominant = max(set(kinds), key=kinds.count) if kinds else 'no-frames'
    representative = max(entries, key=lambda e: e['signature']['mean']) if entries else None

    if out_dir and representative:
        preset_dir = os.path.join(out_dir, preset)
        os.makedirs(preset_dir, exist_ok=True)
        save_pgm(os.path.join(preset_dir, 'representative.pgm'),
                 kept[representative['index']][1], info['width'], info['height'])
        if save_frames:
            with open(os.path.join(preset_dir, 'frames.raw'), 'wb') as f:
                for _seq, data, _ts in kept:
                    f.write(data)

    return {
        'preset': preset,
        'preset_settings': dict(PRESETS.get(preset, {})),
        'passive': preset == PASSIVE_PRESET,
        'capture': info,
        'dominant_kind': dominant,
        'frames': entries,
        'pair_groups': [[e['index'] for e in group] for group in groups],
        'bimodality': {'gap': gap, 'noise': noise, 'bimodal': bimodal},
        'warnings': [] if entries else ['no frames captured'],
    }


def resolve_preset(preset):
    """Gate settings for a preset name, or None when nothing must be written.

    'watch' is not in PRESETS on purpose: putting it there would make every
    other consumer of PRESETS (the illumination sweep in probe_pika_protocol)
    offer a preset that writes nothing, which reads as a dead emitter.
    """
    if preset == PASSIVE_PRESET:
        return None
    if preset not in PRESETS:
        raise ValueError('unknown illumination preset %r' % preset)
    return PRESETS[preset]


def _timeline_transitions(entries):
    """First observed time for each pattern kind, plus kind-change events.

    Times are measured from the gate write when the run made one (kernel
    timestamps, so the second illuminate() spends blocked does not shift them);
    otherwise from the start of the record.
    """
    def clock(entry):
        since = entry.get('since_write_s')
        return entry['elapsed_s'] if since is None else since

    first = {}
    events = []
    previous = None
    for entry in entries:
        kind = entry['signature']['kind']
        if kind not in first:
            first[kind] = clock(entry)
        if kind != previous:
            events.append({'elapsed_s': entry['elapsed_s'],
                           'since_write_s': entry.get('since_write_s'),
                           'frame_index': entry['index'],
                           'kind': kind})
            previous = kind
    settled = None
    if entries:
        # Where the final run of one kind begins: after that the pattern stops
        # changing for the rest of the record, which is what "settled" means
        # when the question is how long startup takes.
        last_kind = entries[-1]['signature']['kind']
        i = len(entries) - 1
        while i > 0 and entries[i - 1]['signature']['kind'] == last_kind:
            i -= 1
        settled = {'kind': last_kind,
                   'at_s': clock(entries[i]),
                   'stable_samples': len(entries) - i}
    return {'first_seen': first, 'events': events, 'settled': settled}


def capture_mode_timeline(node_pair, preset, exposure, fps, seconds,
                          sample_every=15, width=1280, height=960, step=4,
                          out_dir=None, save_frames=False, max_frames=None,
                          baseline_seconds=1.0, mid_stream_write=False):
    """Watch one illumination preset over time instead of one short burst.

    The official app's line-mode startup is not a 0.2 s projector spin-up: the
    user observed roughly ten seconds of blue-laser/object-finding before the
    line pattern settles. This records sampled signatures from t=0 so the
    transition can be seen rather than averaged away.

    The gates are written *before* the stream starts, which is the only order
    that has ever lit the projector here. Measured 2026-11-21 with
    --mid-stream-write: writing mixed-blue one second into a running stream
    left every frame dark (mean 17.2, max 23) and gate 3 answered DEVICE_BUSY
    on the next preset. That matches the SDK's rule for depth work modes -
    "Cannot switch depth work mode while any stream is started" - and says the
    same restriction covers the emitters. mid_stream_write exists to keep
    re-testing that, not as the default.

    Timing is carried on the kernel timestamp as well as the wall clock:
    illuminate() blocks for a second on its keep-alive, and the buffers queued
    during that second are the frames that actually straddle the change.
    """
    resolve_preset(preset)
    if sample_every < 1:
        raise ValueError('sample_every must be positive')
    transport = None
    baseline = {}
    video = None
    entries = []
    warnings = []
    frame_index = 0
    missed = 0
    start = time.monotonic()
    last_heartbeat = start
    # 'watch' never writes, so there is no step to locate: the whole record is
    # the firmware doing whatever it does on its own.
    applied = preset == PASSIVE_PRESET
    written = False
    applied_at_s = None
    applied_kernel_ts = None
    stream_opened_at_s = None
    order = ('none' if preset == PASSIVE_PRESET
             else 'mid-stream' if mid_stream_write else 'before-stream')
    last_kernel_ts = None
    brightest_mean = -1.0
    brightest_data = None
    kind_data = {}
    try:
        if order == 'before-stream':
            transport, baseline = illuminate(node_pair['capture'], preset,
                                             exposure)
            applied = True
            written = True
            applied_at_s = round(time.monotonic() - start, 3)
        video = V4l2Stream(node_pair['capture'], V4L2_BUF_TYPE_VIDEO_CAPTURE,
                           pix=('GREY', width, height), fps=fps)
        stream_opened_at_s = round(time.monotonic() - start, 3)
        while (time.monotonic() - start) < seconds:
            if max_frames is not None and frame_index >= max_frames:
                break
            got = video.read(2.0)
            if got is None:
                missed += 1
                if missed >= 3:
                    raise RuntimeError('no frame from %s after %d waits'
                                       % (video.node, missed))
                continue
            frame_index += 1
            now = time.monotonic()
            last_kernel_ts = got[2]
            if now - last_heartbeat >= 1.0:
                if transport is not None:
                    try:
                        transport.transceive(build_heartbeat())
                    except Exception as exc:
                        warnings.append('heartbeat at %.1fs failed: %s'
                                        % (now - start, exc))
                last_heartbeat = now
            if (not applied and mid_stream_write
                    and now - start >= baseline_seconds):
                applied_at_s = round(now - start, 3)
                try:
                    transport, baseline = illuminate(node_pair['capture'],
                                                     preset, exposure)
                    written = True
                    applied_kernel_ts = last_kernel_ts
                except Exception as exc:
                    warnings.append('illuminate at %.1fs failed: %s'
                                    % (now - start, exc))
                applied = True
            if frame_index % sample_every:
                continue
            seq, data, ts = got
            arrival = round(time.monotonic() - start, 3)
            sig = pattern_signature(data, video.width, video.height, step=step)
            entries.append({
                'index': frame_index,
                'elapsed_s': arrival,
                'since_write_s': (round((ts - applied_kernel_ts) / 1e6, 3)
                                  if applied_kernel_ts is not None and ts
                                  else (arrival if written else None)),
                'sequence': seq,
                'kernel_ts_us': ts,
                'bytes': len(data),
                'signature': sig,
            })
            if save_frames:
                entries[-1]['data'] = data
            # Keep just enough pixels to look at afterwards: the brightest
            # frame and the first frame of each kind. Every sampled frame is
            # 1.2 MB and buys nothing over those two.
            if sig['mean'] > brightest_mean:
                brightest_mean = sig['mean']
                brightest_data = data
            if sig['kind'] not in kind_data:
                kind_data[sig['kind']] = data
    finally:
        if video:
            video.close()
        teardown_illumination(transport, baseline)

    kinds = [e['signature']['kind'] for e in entries]
    dominant = max(set(kinds), key=kinds.count) if kinds else 'no-frames'
    saved = []
    raw_dump = None
    if out_dir and entries:
        preset_dir = os.path.join(out_dir, preset)
        os.makedirs(preset_dir, exist_ok=True)
        if brightest_data is not None:
            rep_path = os.path.join(preset_dir, 'timeline_representative.pgm')
            save_pgm(rep_path, brightest_data, video.width, video.height)
            saved.append(rep_path)
        for kind in sorted(kind_data):
            path = os.path.join(preset_dir,
                                'timeline_first_%s.pgm' % kind.replace('/', '_'))
            save_pgm(path, kind_data[kind], video.width, video.height)
            saved.append(path)
        if save_frames:
            raw_path = os.path.join(preset_dir, 'timeline_frames.raw')
            raw_count = 0
            with open(raw_path, 'wb') as f:
                for entry in entries:
                    if entry.get('data'):
                        f.write(entry['data'])
                        raw_count += 1
            saved.append(raw_path)
            # A 1.2 MB-per-frame dump nobody can decode afterwards is worse than
            # no dump: record enough to open it.
            raw_dump = {'path': raw_path, 'frames': raw_count,
                        'frame_bytes': video.frame_bytes,
                        'sampled_indices': [e['index'] for e in entries
                                            if e.get('data')]}
    for entry in entries:
        entry.pop('data', None)

    return {
        'preset': preset,
        'preset_settings': dict(PRESETS.get(preset, {})),
        'passive': preset == PASSIVE_PRESET,
        'illumination_applied_at_s': applied_at_s,
        'illumination_order': order,
        'stream_opened_at_s': stream_opened_at_s,
        'capture': {
            'node': video.node if video else node_pair['capture'],
            'fourcc': video.fourcc if video else None,
            'width': video.width if video else None,
            'height': video.height if video else None,
            'frame_bytes': video.frame_bytes if video else None,
            'fps': fps,
            'seconds': seconds, 'sample_every': sample_every,
            'frames_read': frame_index, 'dropped_reads': missed,
        },
        'dominant_kind': dominant,
        'frames': entries,
        'transitions': _timeline_transitions(entries),
        'saved': saved,
        'raw_dump': raw_dump,
        'warnings': warnings if entries else (warnings or ['no frames captured']),
    }



def print_summary(result):
    print('work modes:')
    for mode in (result.get('work_modes') or {}).get('modes', []):
        print('  %-20s optionCode=%d checksum=%s'
              % (mode['name'], mode['option_code'], mode['checksum']))
    for current in result.get('current_modes') or []:
        record = current.get('record')
        if record:
            print('current mode prop %-5d %r checksum=%s option=%s cmdVer=%s'
                  % (current['property'], record['name'], record['checksum'],
                     record['option_code'], current.get('cmd_ver')))
        else:
            print('current mode prop %-5d %s'
                  % (current['property'], current.get('error')))
    for match in result.get('current_mode_matches') or []:
        print('  current %r %s list index %s by %s'
              % (match['name'], 'is' if match['in_list'] else 'is not',
                 match['list_index'], match['matched_by']))
    candidates = result.get('candidates') or {}
    answered = [p for p in candidates.get('properties', []) if p.get('values')]
    print('candidate properties answered: %d' % len(answered))
    for p in answered[:20]:
        print('  prop %-5d current=%s max=%s min=%s default=%s step=%s'
              % (p['property'], p['values'][0], p['values'][1], p['values'][2],
                 p['values'][3], p['values'][4]))
    print('captures:')
    for cap in result.get('captures', []):
        sig = cap.get('frames', [{}])[0].get('signature', {}) if cap.get('frames') else {}
        print('  %-16s kind=%-16s mean=%6.2f max=%3d bright=%.3f '
              'rowPeak=%5.2f colPeak=%5.2f run=%.2f diff=%6.2f bimodal=%s'
              % (cap['preset'], cap['dominant_kind'], sig.get('mean', 0),
                 sig.get('max', 0), sig.get('bright_fraction', 0),
                 sig.get('row_peak_ratio', 0), sig.get('col_peak_ratio', 0),
                 sig.get('max_run_fraction', 0), sig.get('local_diff', 0),
                 cap.get('bimodality', {}).get('bimodal', False)))
        if 'transitions' in cap:
            first = cap['transitions'].get('first_seen', {})
            settled = cap['transitions'].get('settled')
            applied = cap.get('illumination_applied_at_s')
            print('    timeline: %s first: %s'
                  % ('passive (no writes)' if cap.get('passive')
                     else ('%s write at %.1fs, stream open at %.1fs'
                           % (cap.get('illumination_order'), applied,
                              cap.get('stream_opened_at_s'))
                           if applied is not None else 'write at start'),
                     ', '.join('%s@%.1fs' % (k, t)
                               for k, t in sorted(first.items(),
                                                  key=lambda kv: kv[1]))))
            if settled:
                print('    settled: %s at %.1fs (%d stable samples)'
                      % (settled['kind'], settled['at_s'],
                         settled['stable_samples']))


def run_probe(args):
    nodes = find_pika_nodes(PIKA_VENDOR_ID, PIKA_PRODUCT_ID)
    if not nodes:
        print('No Creality Pika (%04x:%04x) on the bus. Is it plugged in?'
              % (PIKA_VENDOR_ID, PIKA_PRODUCT_ID))
        return 1
    try:
        interface, pair, role = pick_function(nodes, 'de')
    except LookupError as exc:
        print(exc)
        return 1

    out_dir = args.out
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    result = {
        'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'device': {
            'interface': interface,
            'role': role,
            'capture': pair['capture'],
            'metadata': pair.get('metadata'),
        },
        'work_modes': None,
        'current_modes': None,
        'current_mode_matches': None,
        'candidates': None,
        'captures': [],
        'warnings': [],
    }

    if not args.no_probe:
        transport = XuTransport(pair['capture'])
        try:
            transport.get_len()
            result['xulength'] = transport.length
            keepalive = transport.transceive(build_heartbeat())
            if keepalive['error']:
                result['warnings'].append('heartbeat: %s' % describe_error(keepalive['error']))
            result['work_modes'] = read_work_modes(transport)
            result['current_modes'] = read_current_work_modes(
                transport, parse_props(args.current_props))
            result['current_mode_matches'] = match_current_to_list(
                result['current_modes'], result['work_modes'])
            result['candidates'] = probe_candidates(transport, parse_props(args.props))
        finally:
            transport.close()

    if not args.no_capture:
        for preset in args.presets:
            print('capturing preset %s...' % preset)
            try:
                if args.timeline_seconds > 0:
                    result['captures'].append(capture_mode_timeline(
                        pair, preset, args.exposure, args.fps,
                        args.timeline_seconds, args.sample_every,
                        args.width, args.height, args.step,
                        out_dir, args.save_frames, args.max_frames,
                        baseline_seconds=args.baseline_seconds,
                        mid_stream_write=args.mid_stream_write))
                else:
                    result['captures'].append(capture_mode_evidence(
                        pair, preset, args.exposure, args.fps, args.frames,
                        args.skip, args.width, args.height, args.step,
                        out_dir, args.save_frames))
            except Exception as exc:
                result['captures'].append({'preset': preset, 'warnings': [str(exc)]})
                print('  capture failed: %s' % exc)

    if out_dir:
        with open(os.path.join(out_dir, 'mode_probe.json'), 'w') as f:
            json.dump(result, f, indent=2, sort_keys=True)
    print_summary(result)
    return 0



def main():
    ap = argparse.ArgumentParser(
        description='Probe Creality Pika laser/NIR mode evidence without writing '
                    'unknown properties.')
    ap.add_argument('--out', default='/tmp/pika_mode_probe',
                    help='directory for mode_probe.json and representative PGMs')
    ap.add_argument('--props', default='4020-4049',
                    help='property ids/ranges for read-only probing (default: 4020-4049)')
    ap.add_argument('--current-props', default=','.join(map(str, CURRENT_MODE_PROPS)),
                    help='current depth-work-mode structure ids to read (default: 1043,1103)')
    ap.add_argument('--presets', default=','.join(DEFAULT_PRESETS),
                    help='comma-separated illumination presets to capture')
    ap.add_argument('--exposure', type=int, default=2000,
                    help='IR exposure for lit presets (0 leaves it alone)')
    ap.add_argument('--fps', type=int, default=30)
    ap.add_argument('--frames', type=int, default=6)
    ap.add_argument('--skip', type=int, default=WARMUP_FRAMES)
    ap.add_argument('--timeline-seconds', type=int, default=0,
                    help='capture each preset for N seconds instead of --frames; '
                         'use 10-15 to watch line-mode startup')
    ap.add_argument('--max-frames', type=int, default=None,
                    help='in timeline mode, stop after this many frames rather '
                         'than after --timeline-seconds. The point of a startup '
                         'record is usually its first seconds, not the whole wait')
    ap.add_argument('--sample-every', type=int, default=15,
                    help='in timeline mode, classify every Nth frame (15 ~= 0.5s at 30fps)')
    ap.add_argument('--baseline-seconds', type=float, default=1.0,
                    help='with --mid-stream-write, stream this long before the '
                         'gates are written so the write is a step in the record '
                         '(0 writes immediately after the first frame)')
    ap.add_argument('--mid-stream-write', action='store_true',
                    help='with --timeline-seconds, write the gates into the '
                         'middle of a running stream instead of before it starts. '
                         'Measured NOT to work (2026-11-21): mixed-blue written '
                         '1s into a live stream left every frame dark at mean 17.2 '
                         'and the next preset got DEVICE_BUSY on gate 3. The SDK '
                         'says the same of depth work modes, so this is kept as '
                         'the re-test and is not the default')
    ap.add_argument('--width', type=int, default=1280)
    ap.add_argument('--height', type=int, default=960)
    ap.add_argument('--step', type=int, default=4,
                    help='sampling step for image signatures')
    ap.add_argument('--no-probe', action='store_true',
                    help='skip read-only property probing')
    ap.add_argument('--no-capture', action='store_true',
                    help='skip illumination captures')
    ap.add_argument('--save-frames', action='store_true',
                    help='in timeline mode, additionally dump every sampled '
                         'frame as raw GREY (frame_bytes each, described in the '
                         'json under raw_dump). The brightest frame and the '
                         'first frame of each pattern kind are always written '
                         'as PGM without this flag')
    args = ap.parse_args()
    args.presets = tuple(p for p in args.presets.split(',') if p)
    return run_probe(args)


if __name__ == '__main__':
    raise SystemExit(main())


