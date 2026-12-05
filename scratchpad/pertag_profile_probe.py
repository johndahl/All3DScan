#!/usr/bin/env python3
"""Per-tag vs per-bit column profiles: is the fourth section's 'shared fan'
claim real, or a tag-noise mixture artifact?

The 2026-12-06 fourth section concluded 'one shared fan, parallax < 1 px' from
'the per-tag difference shows the same seven columns under both tags'. If the
tag were a camera key, each tag's frames would show ONE clean 7-column set. If
the tag is noisy (spans both cameras), each tag's profile is a SMEAR of both
sets. Group by tag and by bit; compare peak structure.
"""
import sys, numpy as np
sys.path.insert(0, 'tools')
from pika_replay import (load_recording, buffer_of, exposure_slot,
                         camera_tag_of, group_frame_pairs)

def col_profile(frames, w, h, band=200):
    y0 = h // 2 - band // 2
    prof = np.mean([f[y0:y0 + band, :].mean(axis=0) for f in frames], axis=0)
    return prof

def peaks(prof, n=8, thresh_frac=0.25):
    thr = prof.max() * thresh_frac
    idx = np.where(prof > thr)[0]
    if len(idx) == 0:
        return []
    # group contiguous above-threshold runs, take argmax of each run
    groups, start = [], idx[0]
    for a, b in zip(idx, idx[1:]):
        if b - a > 5:
            groups.append((start, a)); start = b
    groups.append((start, idx[-1]))
    out = []
    for lo, hi in groups:
        seg = prof[lo:hi + 1]
        out.append(int(lo + np.argmax(seg)))
    return out[:n]

for cap in ('captures/m4/flat-150mm',):
    rec = load_recording(cap)
    w = rec['negotiated']['width']; h = rec['negotiated']['height']
    usable = [e for e in rec['entries'] if len(buffer_of(rec, e)) == w * h]
    by_tag = {}; by_bit = {}; by_tagbit = {}
    for e in usable:
        img = np.frombuffer(buffer_of(rec, e), np.uint8).reshape(h, w)
        tag = camera_tag_of(e); bit = exposure_slot(e)
        by_tag.setdefault(tag, []).append(img)
        by_bit.setdefault(bit, []).append(img)
        by_tagbit.setdefault((tag, bit), []).append(img)
    print('==== %s  (%d usable frames) ====' % (cap, len(usable)))
    print(' by BIT (the camera key):')
    for bit in sorted(by_bit, key=lambda b: (b is None, b)):
        pk = peaks(col_profile(by_bit[bit], w, h))
        print('   bit %s  n=%2d  peaks=%s' % (bit, len(by_bit[bit]), pk))
    print(' by TAG (the noisy label):')
    for tag in sorted(by_tag):
        pk = peaks(col_profile(by_tag[tag], w, h))
        print('   tag %s  n=%2d  peaks=%s' % (tag, len(by_tag[tag]), pk))
    print(' by (TAG,BIT) cell:')
    for (tag, bit) in sorted(by_tagbit, key=lambda k: (k[0], k[1] is None, k[1])):
        pk = peaks(col_profile(by_tagbit[(tag, bit)], w, h))
        print('   tag %s bit %s  n=%2d  peaks=%s' % (tag, bit, len(by_tagbit[(tag, bit)]), pk))
    print()
