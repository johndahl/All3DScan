#!/usr/bin/env python3
"""Settle what the stream's two identifiers mean: camera tag (field 1,
3084/3340) vs exposure slot (field 4, 50082/50083).

Per capture: a (tag, slot) cell table - count, median peak columns, max
deviation - then between-tag offsets within a slot and between-slot
offsets within a tag. If the line sets follow the slot, cells sharing a
slot agree on columns; if they follow the tag, cells sharing a tag do.
Measurement only.
"""
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
from pika_replay import load_recording, camera_tag_of, exposure_slot, buffer_of  # noqa: E402

K = 7


def peaks_of(img):
    profile = img.astype(np.float64).sum(axis=0)
    profile = np.convolve(profile, np.ones(5) / 5, mode='same')
    peaks = []
    for idx in np.argsort(profile)[::-1]:
        if all(abs(idx - p) > 30 for p in peaks):
            peaks.append(int(idx))
        if len(peaks) == K:
            break
    return sorted(peaks)


def main():
    names = sys.argv[1:]
    root = Path(__file__).resolve().parent.parent / 'captures'
    for name in names:
        rec = load_recording(str(root / name))
        cells = defaultdict(list)
        for e in rec['entries']:
            img = np.frombuffer(buffer_of(rec, e), np.uint8).reshape(960, 1280)
            cells[(camera_tag_of(e), exposure_slot(e))].append(peaks_of(img))
        print('\n== %s (%d buffers)' % (name, len(rec['entries'])))
        med = {}
        for cell in sorted(cells, key=lambda c: (str(c[0]), str(c[1]))):
            arr = np.array(cells[cell])
            m = np.median(arr, axis=0)
            dev = float(np.max(np.abs(arr - m))) if len(arr) > 1 else 0.0
            med[cell] = m
            print('   tag %s slot %s: n=%2d peaks %s maxdev %.1f' % (
                cell[0], cell[1], len(arr), [int(x) for x in m], dev))
        slots = sorted({c[1] for c in cells}, key=str)
        tags = sorted({c[0] for c in cells}, key=str)
        for slot in slots:
            present = [t for t in tags if (t, slot) in cells]
            for a, b in zip(present, present[1:]):
                ma, mb = med[(a, slot)], med[(b, slot)]
                if len(ma) == len(mb):
                    print('   slot %s: tag %s vs %s offsets %s' % (
                        slot, a, b, [int(x) for x in (mb - ma)]))
        for tag in tags:
            present = [s for s in slots if (tag, s) in cells]
            for a, b in zip(present, present[1:]):
                ma, mb = med[(tag, a)], med[(tag, b)]
                if len(ma) == len(mb):
                    print('   tag %s: slot %s vs %s offsets %s' % (
                        tag, a, b, [int(x) for x in (mb - ma)]))


if __name__ == '__main__':
    main()
