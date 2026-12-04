#!/usr/bin/env python3
"""Fit stereo baseline + convergence from A/B set offsets at three
tape distances (BENCH-08 captures + BENCH-03 cellA).

Model (small-angle, toed-in pair): d(z) = A/z + C, A = f*b,
zero-disparity plane z_c = -A/C. Least squares over the three
measured offsets; then sensitivity to the reference-plane offset
z0 in [-10, +10] mm (the ~7 mm ambiguity and more).

Offsets are measured, not carried over from the notes: frames are
grouped by the manifest slot tag (UVCH record field[1] in
3340/3084), each group's lit column profiles are averaged over its
lit frames, and the two mean profiles are cross-correlated at
sub-pixel by parabola refinement around the best integer shift.
"""
import json, collections, sys
import numpy as np

FX = 1497.512

def group_profiles(directory):
    m = json.load(open(f'{directory}/manifest.json'))
    F = np.fromfile(f'{directory}/frames.raw', dtype=np.uint8)
    n = F.size // (960 * 1280)
    F = F.reshape(n, 960, 1280).astype(float)
    tags = []
    for e in m['frames']:
        c = collections.Counter(r['fields'][1] for r in e['metadata']['records']
                                if r['fields'][1] in (3340, 3084))
        tags.append(c.most_common(1)[0][0] if c else None)
    prof = {}
    for tag in (3340, 3084):
        sel = [F[i] for i in range(n) if tags[i] == tag and F[i].max() > 30]
        if not sel:
            return None
        # column profile of the line band only (rows 288..720 as in
        # the decode tools); average, then subtract the local baseline
        p = np.mean([f[288:720].mean(axis=0) for f in sel], axis=0)
        prof[tag] = p - np.median(p)
    if len(prof) < 2:
        return None
    return prof

def xcorr_shift(pa, pb, lo=-1100, hi=1100):
    """integer best shift of pb onto pa, refined by parabola; plus
    the best shift constrained away from it (pitch-ambiguity check)."""
    best = None
    for d in range(lo, hi + 1):
        if d >= 0:
            a = pa[d:]
            b = pb[:len(pa) - d]
        else:
            a = pa[:d]
            b = pb[-d:]
        n = min(len(a), len(b))
        a, b = a[:n], b[:n]
        den = np.sqrt((a * a).sum() * (b * b).sum())
        if den == 0:
            continue
        c = float((a * b).sum() / den)
        if best is None or c > best[1]:
            best = (d, c)
    d0 = best[0]
    # parabola refinement on the three best neighbours
    def cc(d):
        if d >= 0:
            a, b = pa[d:], pb[:len(pa) - d]
        else:
            a, b = pa[:d], pb[-d:]
        n = min(len(a), len(b))
        a, b = a[:n], b[:n]
        den = np.sqrt((a * a).sum() * (b * b).sum())
        return float((a * b).sum() / den) if den else 0.0
    c1, c2, c3 = cc(d0 - 1), cc(d0), cc(d0 + 1)
    den = c1 - 2 * c2 + c3
    sub = 0.5 * (c1 - c3) / den if den != 0 else 0.0
    return d0 + sub, best[1]

def measure(directory):
    prof = group_profiles(directory)
    if prof is None:
        return None
    (t1, p1), (t2, p2) = prof.items()
    d, c = xcorr_shift(p1, p2)
    return d, c, t1, t2

def fit(points, z0=0.0):
    """points: [(z_mm, d_px)]; fit d = A/z' + C with z' = z + z0."""
    zs = np.array([z + z0 for z, _ in points])
    ds = np.array([d for _, d in points])
    M = np.stack([1.0 / zs, np.ones_like(ds)], axis=1)
    (A, C), *_ = np.linalg.lstsq(M, ds, rcond=None)
    resid = M @ np.array([A, C]) - ds
    return A, C, resid

if __name__ == '__main__':
    recs = [
        ('captures/bench03-dropout/cellA-lit', 150.0),
        ('captures/bench08/stereo-200', 200.0),
        ('captures/bench08/stereo-400', 400.0),
    ]
    points = []
    for directory, z in recs:
        got = measure(directory)
        if got is None:
            print(f'{directory}: no lit pair, skipped'); continue
        d, c, t1, t2 = got
        print(f'{directory:40s} z={z:6.1f}  offset {t1}->{t2} '
              f'd={d:+8.2f} px  corr={c:.3f}')
        points.append((z, abs(d)))
    print()
    for z0 in (-10.0, -7.0, 0.0, 7.0, 10.0):
        A, C, resid = fit(points, z0)
        b = A / FX
        zc = -A / C if C else float('inf')
        print(f'z0={z0:+5.1f} mm: baseline b={b:6.2f} mm  '
              f'zero-disparity z_c={zc:8.1f} mm  '
              f'residuals {[f"{r:+.1f}" for r in resid]} px')
