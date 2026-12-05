#!/usr/bin/env python3
"""Measure the between-camera line-column offset directly from captures.

The ledger carries two incompatible claims:
  - 2026-12-04 night: A/B set offsets are camera disparity,
    426/287/29 px at 150/200/400 mm;
  - 2026-12-06 fourth section: both tags show the SAME seven line
    columns, parallax under one pixel at the wall.

This probe reads the flat captures, groups buffers by camera tag,
averages the brightest buffers per tag (the lit ones), takes the column
profile and reports the top peak columns per tag plus their offsets.
Measurement only; nothing here is pinned.
"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
from pika_replay import load_recording, camera_tag_of, buffer_of  # noqa: E402


def column_peaks(image, k=7, min_prominence=5.0):
    """Top-k column peaks of a column-summed profile (row-major image)."""
    profile = image.astype(np.float64).sum(axis=0)
    profile = np.convolve(profile, np.ones(5) / 5, mode='same')
    order = np.argsort(profile)[::-1]
    peaks = []
    for idx in order:
        if all(abs(idx - p) > 30 for p in peaks):
            peaks.append(int(idx))
        if len(peaks) == k:
            break
    return sorted(peaks), profile


def main():
    root = Path(__file__).resolve().parent.parent / 'captures'
    dirs = [root / 'bench10-walk' / ('flat-%dmm' % d) for d in (150, 200, 250, 300, 350)]
    dirs.append(root / 'bench07-reconfirm-200' / 'ball-lit')
    for d in dirs:
        if not d.exists():
            print('%s: missing' % d.name)
            continue
        rec = load_recording(str(d))
        by_tag = {}
        for entry in rec['entries']:
            tag = camera_tag_of(entry)
            by_tag.setdefault(tag, []).append(entry)
        print('\n== %s (%d buffers, tags %s)' % (
            d.name, len(rec['entries']),
            {t: len(v) for t, v in sorted(by_tag.items(), key=lambda kv: str(kv[0]))}))
        profiles = {}
        for tag, entries in sorted(by_tag.items(), key=lambda kv: str(kv[0])):
            means = []
            for entry in entries:
                buf = np.frombuffer(buffer_of(rec, entry), np.uint8)
                means.append(buf.reshape(960, 1280).mean())
            means = np.array(means)
            top = entries[int(np.argmax(means))], entries[int(np.argsort(means)[-3])]
            imgs = []
            for entry in top:
                buf = np.frombuffer(buffer_of(rec, entry), np.uint8)
                imgs.append(buf.reshape(960, 1280).astype(np.float64))
            avg = np.mean(imgs, axis=0)
            peaks, profile = column_peaks(avg)
            profiles[tag] = peaks
            print('  tag %s: peaks %s' % (tag, peaks))
        tags = sorted(profiles, key=str)
        if len(tags) == 2:
            a, b = profiles[tags[0]], profiles[tags[1]]
            n = min(len(a), len(b))
            diffs = [b[i] - a[i] for i in range(n)]
            print('  offset (tag %s -> %s): %s  median %.1f px' % (
                tags[0], tags[1], diffs, float(np.median(diffs)) if diffs else float('nan')))


if __name__ == '__main__':
    main()
