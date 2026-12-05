#!/usr/bin/env python3
"""
Replay a recorded Pika capture and turn its buffers into observations.

`tools/pika_capture.py --out DIR` records: `frames.raw` (the buffers end to end)
and `manifest.json` (one entry per buffer: its index, the kernel's buffer
sequence, its byte count, its offset in frames.raw, its kernel timestamp, and
the metadata packet attached to it). This reads that back and applies the
mapping the bench established, so a decoder can be developed against a file
instead of against a device that has to be re-plugged for every experiment.

The mapping, in the words the measurements force:

  * The De camera delivers **two buffers per frame period**, ~3.1 ms apart, the
    pair period being the negotiated frame period. A period - not a buffer - is
    the unit a consumer wants, so this groups buffers into periods and calls
    each complete period one *observation*.
  * Grouping is by **kernel timestamp gap**, never by index parity: one dropped
    buffer shifts every later pairing, and dropped reads are counted for a
    reason. `group_frame_pairs` is reused rather than reimplemented, so replay
    and live capture cannot drift apart.
  * The two buffers of a period are **one pattern-lit and one ambient**, but
    **which comes first is not fixed** - one run gave dim-then-lit 20/20,
    another lit-then-dim 17/19, so position in the pair means nothing. The
    device itself says which is which: the low bit of the fifth u16 of every
    metadata record is an exposure tag, one buffer of each per period, and 1 is
    the pattern-lit exposure. The bit is right wherever brightness can tell the
    two apart at all - 15 of 15 buffers across two runs, never once disagreeing -
    and it still separates them in an unlit run where the levels say nothing. Only
    the bit is the tag: the field takes two values one apart inside a run and its
    upper bits differ between runs, so they are per-run state. A period whose two
    buffers share the bit falls back to the level, and only when the run's levels
    really are two clusters: `bimodality` is what separates a lit run (gap 6.66
    against noise 0.03) from an unlit one (gap 0.02 against noise 0.01), where
    labelling by midpoint would be splitting noise.
  * An observation that is **not whole is rejected, not repaired**. A period
    holding one buffer means a buffer was dropped; a buffer shorter than the
    negotiated frame size was truncated on the way in; a timestamp that goes
    backwards means the arrival order is not the order the grouping assumes.
    All three are reported with a reason. Nothing here invents a missing
    buffer, pads a short one, or reorders a stream to make a tidy pair.

Usage:
  python3 tools/pika_replay.py /tmp/pika_ir
  python3 tools/pika_replay.py /tmp/pika_ir --json
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pika_capture import (COMPRESSED_FORMATS, bimodality, buffer_stats,
                          group_frame_pairs)

MANIFEST_NAME = 'manifest.json'
RAW_NAME = 'frames.raw'

REQUIRED_ENTRY_KEYS = ('index', 'sequence', 'bytes', 'offset', 'kernel_ts_us')

# The fifth u16 of every metadata record carries the device's own exposure tag in
# its low bit: 1 is the pattern-lit exposure, 0 the ambient one. Measured on the
# bench the bit is right wherever brightness can tell the two buffers apart at
# all - 11 of 11 periods in a lit run, 15 of 15 across two runs, never once in
# disagreement - and it still separates them where brightness cannot: an unlit
# run sits at level 15.96-15.98 with a max of 17, where the levels say nothing,
# and the bit still splits every period.
#
# Only the bit is the tag. Across every infrared capture on this bench the field
# takes exactly two values one apart (50082/50083 in one run, 50338/50339 in
# another), and the upper fifteen bits are constant within a run but differ
# between runs - so they are some per-run state, not part of the label. Reading
# the whole field happens to work while those bits hold still and silently stops
# working if they ever move mid-run, which is why the bit is taken explicitly.
EXPOSURE_SLOT_FIELD = 4
EXPOSURE_SLOT_MASK = 0x0001


def exposure_tag(field_value):
    """The exposure tag out of the fifth u16 of a metadata record."""
    return field_value & EXPOSURE_SLOT_MASK


class RecordingError(Exception):
    """The recording is not a recording: wrong files, or files that disagree."""


def load_recording(directory):
    """Read a recorded capture back, checking the manifest describes the bytes.

    A recording whose offsets do not tile frames.raw is refused rather than
    sliced anyway: every consumer here indexes raw by the manifest's offsets, so
    a manifest that has drifted from the payload turns into silently wrong
    pixels rather than into an error.
    """
    manifest_path = os.path.join(directory, MANIFEST_NAME)
    raw_path = os.path.join(directory, RAW_NAME)
    for path in (manifest_path, raw_path):
        if not os.path.exists(path):
            raise RecordingError('%s is missing - this is not a directory written '
                                 'by pika_capture.py --out' % path)
    with open(manifest_path) as handle:
        manifest = json.load(handle)
    with open(raw_path, 'rb') as handle:
        raw = handle.read()

    entries = manifest.get('frames')
    if not isinstance(entries, list):
        raise RecordingError('manifest has no "frames" list')
    for entry in entries:
        missing = [k for k in REQUIRED_ENTRY_KEYS if k not in entry]
        if missing:
            raise RecordingError('manifest entry %r is missing %s'
                                 % (entry.get('index'), ', '.join(missing)))
    for position, entry in enumerate(entries):
        if entry['index'] != position:
            raise RecordingError('manifest index %r at position %d - the entries '
                                 'are not in capture order'
                                 % (entry['index'], position))
    expected_offset = 0
    for entry in entries:
        if entry['offset'] != expected_offset:
            raise RecordingError('buffer %d starts at %d, not %d - the manifest '
                                 'offsets do not describe a contiguous frames.raw'
                                 % (entry['index'], entry['offset'], expected_offset))
        expected_offset += entry['bytes']
    if expected_offset != len(raw):
        raise RecordingError('the manifest describes %d bytes of payload but '
                             'frames.raw holds %d' % (expected_offset, len(raw)))

    negotiated = manifest.get('negotiated') or {}
    fourcc = negotiated.get('fourcc')
    return {
        'directory': directory,
        'manifest': manifest,
        'negotiated': negotiated,
        'entries': entries,
        'raw': raw,
        'fourcc': fourcc,
        'compressed': fourcc in COMPRESSED_FORMATS,
        'frame_bytes': negotiated.get('frame_bytes'),
        'fps': negotiated.get('fps'),
    }


def buffer_of(recording, entry):
    """The payload of one recorded buffer, addressed by its manifest offset."""
    return recording['raw'][entry['offset']:entry['offset'] + entry['bytes']]


def find_out_of_order(entries):
    """Entries whose kernel timestamp precedes the buffer captured before them.

    Reported rather than fixed. group_frame_pairs tests the gap against a
    threshold, and a negative gap passes that test, so an out-of-order buffer
    would quietly join the previous period and turn a two-buffer period into a
    three-buffer one. Detecting it here is what keeps the grouping honest.
    """
    bad = set()
    for previous, entry in zip(entries, entries[1:]):
        if entry['kernel_ts_us'] < previous['kernel_ts_us']:
            bad.add(previous['index'])
            bad.add(entry['index'])
    return [entry for entry in entries if entry['index'] in bad]


def level_split(entries, recording):
    """The brightness level of every buffer, and whether they form two clusters."""
    means = [buffer_stats(buffer_of(recording, entry))['mean'] for entry in entries]
    gap, noise, bimodal = bimodality(means)
    return means, gap, noise, bimodal


def metadata_record_count(entry):
    """How many metadata records came with a buffer.

    A live capture stores the records themselves; a timing-only fixture stores
    just the count, because the records are not what the grouping turns on.
    """
    records = (entry.get('metadata') or {}).get('records')
    if records is not None:
        return len(records)
    return entry.get('metadata_records', 0)


def exposure_slot(entry):
    """The device's exposure tag for a buffer, or None if it has nothing to say.

    Every metadata record of a buffer carries the same field, so a buffer whose
    records disagree has no safe answer and gets None. A timing-only fixture
    carries the field directly instead of the records.
    """
    slots = {exposure_tag(record['fields'][EXPOSURE_SLOT_FIELD])
             for record in (entry.get('metadata') or {}).get('records') or []}
    if len(slots) == 1:
        return slots.pop()
    field = entry.get('exposure_slot')
    return None if field is None else exposure_tag(field)


def camera_tag_of(entry):
    """The metadata camera tag of a buffered frame, or None.

    The tag is the modal field 1 of the frame's UVCH records - 3084
    or 3340 on this device. It says which IR camera took the frame;
    at bench distances the tag tracks the frame's actual content only
    imperfectly (measured: 16/0 at 150 mm, 14/2 at 200 mm, 12/4 at
    400 mm), so a per-camera fit uses it to name a fan group, not to
    decide which camera a live scene came from - there the lines'
    positions do the deciding, against the fitted cameras.
    """
    tags = {}
    for record in (entry.get('metadata') or {}).get('records') or []:
        fields = record.get('fields') or []
        if len(fields) > 1 and isinstance(fields[1], int):
            tags[fields[1]] = tags.get(fields[1], 0) + 1
    if not tags:
        return None
    return max(sorted(tags), key=lambda tag: tags[tag])


def observations(recording, fps=None, label=True):
    """Map recorded buffers to (observations, rejects, summary).

    One observation is one complete frame period: exactly two whole buffers,
    grouped by timestamp gap. `label` asks whether the run's levels are two
    clusters; when they are not, the observation carries no lit/ambient labels
    rather than labels read off the midpoint of noise.
    """
    entries = recording['entries']
    fps = fps if fps is not None else recording.get('fps')
    frame_bytes = recording.get('frame_bytes')

    rejects = []
    out_of_order = find_out_of_order(entries)
    if out_of_order:
        rejects.append({'reason': 'out-of-order-timestamp',
                        'entries': out_of_order,
                        'detail': 'arrival order is not timestamp order, so the '
                                  'gap grouping cannot be trusted around these '
                                  'buffers'})
    unusable = {entry['index'] for entry in out_of_order}
    usable = [e for e in entries if e['index'] not in unusable]

    if frame_bytes and not recording['compressed']:
        short = [e for e in usable if e['bytes'] != frame_bytes]
        if short:
            rejects.append({'reason': 'truncated-buffer',
                            'entries': short,
                            'detail': '%d of %d buffers are not the %d bytes the '
                                      'negotiated %s declares'
                                      % (len(short), len(usable), frame_bytes,
                                         recording['fourcc'])})
            unusable.update(entry['index'] for entry in short)
            usable = [e for e in usable if e['index'] not in unusable]

    if label and usable:
        means, gap, noise, bimodal = level_split(usable, recording)
    else:
        # Levels need the payloads. A timing-only question - does the measured
        # cadence group the way the live report said? - should not have to
        # reconstruct 29 MB of pixels to be asked.
        means, gap, noise, bimodal = [], 0.0, 0.0, False
    labelled = bool(label and bimodal and means)
    if labelled:
        mid = (min(means) + max(means)) / 2.0
        level_of = {entry['index']: means[position]
                    for position, entry in enumerate(usable)}
    else:
        mid, level_of = 0.0, {}

    found = []
    disagreements = 0
    for position, group in enumerate(group_frame_pairs(usable, fps or 0)):
        if len(group) != 2:
            rejects.append({'reason': 'incomplete-period' if len(group) == 1
                            else 'period-buffer-count',
                            'entries': group,
                            'detail': 'a frame period holds %d buffer%s, not the '
                                      'two a reconstructable observation needs'
                                      % (len(group), '' if len(group) == 1 else 's')})
            continue
        observation = {
            'period': position,
            'buffers': group,
            'gap_us': group[1]['kernel_ts_us'] - group[0]['kernel_ts_us'],
            'metadata_records': sum(metadata_record_count(entry) for entry in group),
        }
        slot_a, slot_b = exposure_slot(group[0]), exposure_slot(group[1])
        tagged = slot_a is not None and slot_b is not None and slot_a != slot_b
        bright = dim = None
        if labelled:
            bright = [e for e in group if level_of[e['index']] > mid]
            dim = [e for e in group if level_of[e['index']] <= mid]
            if len(bright) != 1 or len(dim) != 1:
                bright = dim = None
        if tagged:
            # The tag is a statement about the stream rather than an inference
            # from the scene, so it comes first and the levels become the control
            # on it. Where both speak and disagree, that is counted - it has not
            # been seen, and if it ever is, the mapping above is wrong.
            observation['exposure_slots'] = (slot_a, slot_b)
            observation['lit'] = group[0] if slot_a > slot_b else group[1]
            observation['ambient'] = group[0] if slot_a < slot_b else group[1]
            observation['lit_by'] = 'device exposure tag'
            if bright is not None and bright[0] is not observation['lit']:
                disagreements += 1
                observation['level_lit'] = bright[0]['index']
        elif bright is not None:
            observation['lit'] = bright[0]
            observation['ambient'] = dim[0]
            observation['lit_level'] = level_of[bright[0]['index']]
            observation['ambient_level'] = level_of[dim[0]['index']]
            observation['lit_by'] = 'brightness level'
        found.append(observation)

    summary = {'buffers': len(entries), 'usable_buffers': len(usable),
               'observations': len(found), 'rejects': len(rejects),
               'levels_checked': bool(label), 'levels_bimodal': bimodal,
               'cluster_gap': gap, 'cluster_noise': noise,
               'tag_level_disagreements': disagreements}
    return found, rejects, summary


def report(recording, found, rejects, summary):
    """Print the mapping: what each period became, and what was refused."""
    negotiated = recording['negotiated']
    print('recording %s' % recording['directory'])
    print('  %s %sx%s, %s bytes a buffer, %s fps, %d buffers'
          % (recording['fourcc'], negotiated.get('width'), negotiated.get('height'),
             negotiated.get('frame_bytes'), negotiated.get('fps'), summary['buffers']))
    if not summary['levels_checked']:
        print('  levels: not examined, so no buffer is labelled lit or ambient')
    else:
        print('  levels: cluster gap %.2f against cluster noise %.2f -> %s'
              % (summary['cluster_gap'], summary['cluster_noise'],
                 'two exposures per period' if summary['levels_bimodal']
                 else 'no lit/ambient split, buffers stay unlabelled'))
    for reject in rejects:
        print('  rejected %s: %s'
              % (reject['reason'],
                 ', '.join('buffer %d' % e['index'] for e in reject['entries'])))
        print('    %s' % reject['detail'])
    for observation in found:
        detail = 'unlabelled'
        if 'lit' in observation:
            detail = 'lit %d ambient %d by %s' % (
                observation['lit']['index'], observation['ambient']['index'],
                observation['lit_by'])
            if 'lit_level' in observation:
                detail += ' (%.2f vs %.2f)' % (observation['lit_level'],
                                               observation['ambient_level'])
            if 'exposure_slots' in observation:
                detail += ' slots %d/%d' % observation['exposure_slots']
        print('  period %2d: buffers %d+%d  gap %6d us  %-52s meta %d'
              % (observation['period'], observation['buffers'][0]['index'],
                 observation['buffers'][1]['index'], observation['gap_us'],
                 detail, observation['metadata_records']))
    if summary['tag_level_disagreements']:
        print('  %d periods where the device tag and the brightness disagree about '
              'which buffer is the lit one' % summary['tag_level_disagreements'])
    print('%d buffers -> %d observations, %d rejected'
          % (summary['buffers'], summary['observations'], summary['rejects']))


def main():
    ap = argparse.ArgumentParser(
        description='Replay a pika_capture recording and map its buffers to '
                    'frame-period observations.')
    ap.add_argument('recording', help='a directory written by --out')
    ap.add_argument('--fps', type=int, default=None,
                    help='override the recorded frame rate used to separate '
                         'periods; the recording already carries it')
    ap.add_argument('--no-label', action='store_true',
                    help='never label lit/ambient, even when the levels split')
    ap.add_argument('--json', action='store_true',
                    help='print the observations as JSON instead of a report')
    args = ap.parse_args()

    try:
        recording = load_recording(args.recording)
    except (RecordingError, ValueError) as exc:
        print('%s' % exc)
        return 1

    found, rejects, summary = observations(
        recording, fps=args.fps, label=not args.no_label)
    if args.json:
        print(json.dumps({
            'summary': summary,
            'observations': [
                {'period': o['period'],
                 'buffers': [b['index'] for b in o['buffers']],
                 'gap_us': o['gap_us'],
                 'lit': (o.get('lit') or {}).get('index'),
                 'ambient': (o.get('ambient') or {}).get('index'),
                 'lit_by': o.get('lit_by'),
                 'exposure_slots': o.get('exposure_slots'),
                 'metadata_records': o['metadata_records']}
                for o in found],
            'rejects': [{'reason': r['reason'],
                        'buffers': [e['index'] for e in r['entries']],
                        'detail': r['detail']} for r in rejects]}, indent=1))
    else:
        report(recording, found, rejects, summary)
    # Nothing usable is a failure, not a zero: whatever consumes this should not
    # have to read the text to learn it was handed no input.
    return 0 if found else 2


if __name__ == '__main__':
    sys.exit(main())

