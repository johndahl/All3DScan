#!/usr/bin/env python3
"""Per-buffer line peaks grouped by camera tag - is the 150 mm offset a
camera disparity or a line-set (A/B) selection artifact? Measurement only."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
from pika_replay import load_recording, camera_tag_of, buffer_of  # noqa: E402


def peaks_of(image, k=7):
    profile = image.astype(np.float64).sum(axis=0)
    profile = np.convolve(profile, np.ones(5) / 5, mode='same')
    order = np.argsort(profile)[::-1]
    peaks = []
    for idx in order:
        if all(abs(idx - p) > 30 for p in peaks):
            peaks.append(int(idx))
        if len(peaks) == k:
            break
    return sorted(peaks)


def main():
    root = Path(__file__).resolve().parent.parent / 'captures'
    for name in sys.argv[1:]:
        d = root / name
        rec = load_recording(str(d))
        print('\n== %s' % name)
        rows = []
        for entry in rec['entries']:
            buf = np.frombuffer(buffer_of(rec, entry), np.uint8)
            img = buf.reshape(960, 1280)
            rows.append((entry['index'], camera_tag_of(entry),
                         float(img.mean()), peaks_of(img.astype(np.float64))))
        for idx, tag, mean, peaks in rows:
            print('  buf %3d tag %s mean %6.1f peaks %s' % (idx, tag, mean, peaks))


if __name__ == '__main__':
    main()
