#!/usr/bin/env python3
"""Milestone 12 item 4: does the wall's pose explain the across-column
disparity spread the store model does not predict for an untilted plane?

Model: ZERO free geometry. The store's fresh dump (paramstore-2026-12-05):
IR_L/IR_R intrinsics + rotation + t=(67.66 mm) are used exactly as read.
The only unknowns are the wall plane in one camera's frame:
    z = z0 / (1 - xn*tan(alpha) - yn*tan(beta))
(alpha: tilt about Y, beta: tilt about X, in that camera's coordinates.)

Measurements: per line (rank-paired, offsets are small against the pitch
at these distances) and per row band, sub-pixel centroid columns of the
same physical DOE line in each camera's band-averaged profile.

The test is not that 3 parameters can fit the offsets - it is:
  * residual of the fit (should be at measurement noise);
  * fitted z0 vs the TAPE distance (front face, ~7 mm reference
    ambiguity - agreement within ~10 mm corroborates stereo geometry
    independently of the earlier fit, which used this same z);
  * fitted tilts physically plausible (BENCH-01 saw ~5-10 deg);
  * how much spread an untilted plane would have needed vs showed.

Both label assignments (which tag is the store's IR_L) are tried; the
correct one must win by residual and by z0 landing on the tape.
"""
import json
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, 'tools')
from pika_dualcam_test import load_recording, frame_slots, frame_peaks

DUMP = 'scratchpad/paramstore-2026-12-05'
CAPTURES = [('captures/bench08/stereo-200', 200.0),
            ('captures/bench08/stereo-400', 400.0),
            ('captures/bench03-dropout/cellA-lit', 150.0)]

# --- store parameters, read fresh (item 1 dump) ----------------------------
sys.path.insert(0, 'tools')
from pika_param_store import camera_models, extrinsics

_manifest = json.load(open(os.path.join(DUMP, 'manifest.json')))
_PAGES = [dict(address=e['address'],
               data=open(os.path.join(DUMP, e['raw_file']), 'rb').read(),
               warnings=e.get('warnings'))
          for e in _manifest['pages'] if e.get('raw_file')]
_MODELS = {m['name']: m for m in camera_models(_PAGES)
           if m['name'] in ('IR_L', 'IR_R') and '004' in
           format(m['address'], '04x') or m['name'] in ('IR_L', 'IR_R')}
# camera_models() lists six entries; the FIRST pair (0x4e8/0xd6a) are the
# ones November recorded (fx ~1498.6/1498.9), the second pair a variant.
_ALL = camera_models(_PAGES)
IR_L = [m for m in _ALL if m['name'] == 'IR_L'][0]
IR_R = [m for m in _ALL if m['name'] == 'IR_R'][0]
_EXT = [e for e in extrinsics(_PAGES) if e['baseline_mm'] > 50][0]
R_MAT = np.array(_EXT['rotation']).reshape(3, 3)
T_VEC = np.array(_EXT['translation'])


def undistort(cam, u, v):
    xn = (u - cam['cx']) / cam['fx']
    yn = (v - cam['cy']) / cam['fy']
    x, y = xn, yn
    for _ in range(10):
        r2 = x * x + y * y
        f = 1 + cam['distortion'][0] * r2 + cam['distortion'][1] * r2 ** 2 + cam['distortion'][2] * r2 ** 3
        x, y = xn / f, yn / f
    return x, y


def distort_u(cam, x, y, z):
    xn, yn = x / z, y / z
    r2 = xn * xn + yn * yn
    f = 1 + cam['distortion'][0] * r2 + cam['distortion'][1] * r2 ** 2 + cam['distortion'][2] * r2 ** 3
    return cam['cx'] + cam['fx'] * xn * f


def predict_d(camA, camB, rot, t, alpha_deg, beta_deg, z0, u, v):
    """u_R - u_L style offset for a plane z0/tilted, point (u,v) in camA."""
    xn, yn = undistort(camA, u, v)
    ta, tb = math.tan(math.radians(alpha_deg)), math.tan(math.radians(beta_deg))
    z = z0 / (1.0 - xn * ta - yn * tb)
    P = np.array([xn * z, yn * z, z])
    P2 = rot @ P + t
    return distort_u(camB, P2[0], P2[1], P2[2]) - u


# --- measurement -----------------------------------------------------------

def band_centroids(img, rows_a, rows_b, seed_cols):
    """Sub-pixel line centroids near each seed column in one row band.

    The window is re-centred on the local maximum nearest the seed
    before taking the centroid: windows fixed on a cross-view seed
    slid off the line whenever the wall sat further off the gross lag
    than half a line pitch, and the centroid then averaged two
    shoulders and a neighbouring line."""
    prof = img[rows_a:rows_b, :].mean(axis=0)
    base = np.median(prof)
    out = []
    for c in seed_cols:
        if c is None:
            out.append(None)
            continue
        near = prof[max(0, c - 15):min(len(prof), c + 16)]
        if len(near) == 0:
            out.append(None)
            continue
        pk = int(np.argmax(near)) + max(0, c - 15)
        lo, hi = max(0, pk - 14), min(len(prof), pk + 15)
        seg = prof[lo:hi] - base
        w = np.clip(seg, 0, None)
        if w.sum() <= 0:
            out.append(None)
            continue
        xs = np.arange(lo, hi)
        out.append(float((xs * w).sum() / w.sum()))
    return out


def find_peaks(prof, min_prom=8.0):
    base = np.median(prof)
    peaks = []
    for i in range(3, len(prof) - 3):
        v = prof[i] - base
        if v < min_prom:
            continue
        if prof[i] >= prof[i - 1] and prof[i] >= prof[i + 1] and \
                prof[i] > np.median(prof[max(0, i - 40):i - 10] + 0.0) + min_prom:
            if peaks and i - peaks[-1][0] < 20:
                if v > prof[peaks[-1][1]] - base:
                    peaks[-1] = (i, i)
                continue
            peaks.append((i, i))
    return [p[0] for p in peaks]


def content_groups(frames, slots):
    """Group frames by WHICH LINE SET the frame shows, not by its tag.

    At 150-200 mm the tag tracks the content tightly; at 400 mm it does
    not (measured 2026-12-05: both sets appear under both tags) so the
    stereo pair must be found by content. Classify by the offset of
    each frame's peak columns against the first good frame's list."""
    ref = None
    offsets = []
    for f in frames:
        pk = frame_peaks(f)
        cols = [p[0] if isinstance(p, (tuple, list)) else p for p in (pk or [])]
        if ref is None and len(cols) >= 5:
            ref = cols
        if ref is not None and len(cols) >= 5:
            # rank pairing breaks when a ghost line joins at one end
            # (stereo-200 frame 1 leads with a ghost 213 and rank-paired
            # one step off, an 88 px alias of the true 285); try rank
            # shifts and keep the most overlap with the tightest spread
            best = None
            for k in range(-6, 7):
                if k >= 0:
                    pairs = list(zip(ref, cols[k:]))
                else:
                    pairs = list(zip(ref[-k:], cols))
                if len(pairs) < 5:
                    continue
                ds = [c - r for r, c in pairs]
                spread = max(ds) - min(ds)
                if spread < 12 and (best is None or len(pairs) > best[0]):
                    best = (len(pairs), float(np.median(ds)))
            offsets.append(best[1] if best else None)
        else:
            offsets.append(None)
    good = sorted(o for o in offsets if o is not None)
    lo, hi = good[0], good[-1]
    if hi - lo < 20:
        return [], [], {}, 0.0  # one content set only
    # two clusters split at the widest gap, anchors are cluster medians
    gaps = [(b - a, a, b) for a, b in zip(good, good[1:])]
    gap, a, b = max(gaps)
    split = 0.5 * (a + b)
    anchorA = float(np.median([o for o in good if o <= split]))
    anchorB = float(np.median([o for o in good if o > split]))
    A = [i for i, o in enumerate(offsets)
         if o is not None and abs(o - anchorA) <= abs(o - anchorB)]
    B = [i for i, o in enumerate(offsets)
         if o is not None and abs(o - anchorB) < abs(o - anchorA)]
    coupling = {}
    for i, (o, s) in enumerate(zip(offsets, slots)):
        if s in (3084, 3340) and o is not None:
            view = 'A' if i in A else 'B'
            coupling[s] = coupling.get(s, [0, 0])
            coupling[s][0 if view == 'A' else 1] += 1
    return A, B, coupling, anchorB - anchorA


def measure(rec_dir):
    frames, manifest = load_recording(rec_dir)
    slots = frame_slots(manifest)
    idxA, idxB, coupling, gross0 = content_groups(frames, slots)
    print(f'  tag->content coupling (tag: A-content/B-content): '
          f'{ {s: tuple(c) for s, c in coupling.items()} }')
    avgs = {0: np.mean([frames[i] for i in idxA], axis=0),
            1: np.mean([frames[i] for i in idxB], axis=0)}
    tagA, tagB = 0, 1
    # seed line columns from the full-frame profile of each view
    profA = avgs[tagA].mean(axis=0)
    seeds = find_peaks(profA)
    bands = [(a, a + 72) for a in range(288, 721, 72)]
    # one global lag over the whole row window first: on the dim 400 mm
    # wall a 72-row band alone can vote for a neighbouring 88 px pitch,
    # and a per-band peak within +-15 of the global one cannot.
    def corr_lag(pa, pb, lo=-600, hi=601):
        pa = pa - np.median(pa)
        pb = pb - np.median(pb)
        lags = np.arange(lo, hi)
        corr = np.array([np.dot(pa[max(0, -L):len(pa) - max(0, L)],
                                pb[max(0, L):len(pb) - max(0, -L)])
                         if abs(L) < len(pa) else 0.0 for L in lags])
        i = int(np.argmax(corr))
        denom = corr[i - 1] - 2 * corr[i] + corr[i + 1]
        sub = 0.5 * (corr[i - 1] - corr[i + 1]) / denom if denom else 0.0
        return float(lags[i]) + sub

    # the content-cluster offset is the principled gross lag; the
    # averaged-profile correlation alone re-aliased by one 88 px pitch
    # at 400 mm, where the true lag sits far inside its own side lobes.
    global_lag = gross0
    meas = []  # (u_A, v, d)
    for (ra, rb) in bands:
        pa = avgs[tagA][ra:rb, :].mean(axis=0)
        pb = avgs[tagB][ra:rb, :].mean(axis=0)
        pa = pa - np.median(pa)
        pb = pb - np.median(pb)
        # gross lag per band by cross-correlation over +-600 px, sub-pixel
        # by parabola on the correlation peak; seeding B at A's columns
        # aliased onto neighbouring 88 px pitches and measured ~0.
        gross = corr_lag(pa, pb, int(global_lag) - 15, int(global_lag) + 16)
        ca = band_centroids(avgs[tagA], ra, rb, seeds)
        cb_seed = [int(round(c + gross)) if c is not None else None
                   for c in ca]
        cb = band_centroids(avgs[tagB], ra, rb,
                            [c for c in cb_seed if c is not None])
        k = 0
        for cA, cBseed in zip(ca, cb_seed):
            if cA is None or cBseed is None:
                k += 1
                continue
            cB = cb[k]
            k += 1
            if cB is None or abs(cB - cBseed) > 10 or \
                    abs((cB - cA) - global_lag) > 15:
                continue
            meas.append((cA, 0.5 * (ra + rb), cB - cA))
    return meas


def fit(meas, camA, camB, rot, t, z_guess):
    def resid(params):
        z0, a, b = params
        return sum((predict_d(camA, camB, rot, t, a, b, z0, u, v) - d) ** 2
                   for u, v, d in meas)
    # coarse then fine coordinate refine
    best = (resid((z_guess, 0.0, 0.0)), z_guess, 0.0, 0.0)
    steps = [(8.0, 2.0, 2.0), (2.0, 0.5, 0.5), (0.5, 0.1, 0.1)]
    for sz, sa, sb in steps:
        improved = True
        while improved:
            improved = False
            for axis, step in ((0, sz), (1, sa), (2, sb)):
                for sign in (+1, -1):
                    p = list(best[1:])
                    p[axis] += sign * step
                    r = resid(p)
                    if r < best[0] - 1e-9:
                        best = (r, *p)
                        improved = True
    return best


if __name__ == '__main__':
    print(f"store yaw from R: {math.degrees(math.asin(np.clip(-R_MAT[2,0],-1,1))):+.2f} deg")
    for rec, tape in CAPTURES:
        meas = measure(rec)
        us = [m[0] for m in meas]
        print(f'\n== {rec} (tape {tape:.0f} mm): {len(meas)} band x line offsets, '
              f'u from {min(us):.0f} to {max(us):.0f}')
        # contentA is the first good frame's content set; which tag
        # dominates it is reported by the coupling line above. The
        # label says which store camera must stand at contentA.
        for label in (('contentA = store-IR_L (store rot/t)', 0, IR_L, IR_R,
                       R_MAT, T_VEC),
                      ('contentA = store-IR_R (inverse rot/t)', 1, IR_R, IR_L,
                       R_MAT.T, -T_VEC)):
            name, camA_key, camA, camB, rot, t = label
            r, z0, a, b = fit(meas, camA, camB, rot, t, tape)
            n = len(meas)
            print(f'  {name}: rms={math.sqrt(r/n):6.2f} px  '
                  f'z0={z0:7.2f} mm  alpha={a:+5.2f} deg  beta={b:+5.2f} deg')
            # spread with and without tilt, at the fitted depth
            u_lo, u_hi = min(us), max(us)
            d_flat = predict_d(camA, camB, rot, t, 0.0, 0.0, z0, u_hi, 504.0) \
                - predict_d(camA, camB, rot, t, 0.0, 0.0, z0, u_lo, 504.0)
            d_fit = predict_d(camA, camB, rot, t, a, b, z0, u_hi, 504.0) \
                - predict_d(camA, camB, rot, t, a, b, z0, u_lo, 504.0)
            meas_d = {}
            for u, v, d in meas:
                meas_d.setdefault(round(v), []).append(d)
            spread_meas = [max(ds) - min(ds) for ds in meas_d.values() if len(ds) > 3]
            print(f'      spread: untilted model {d_flat:+6.1f} px, fitted '
                  f'pose {d_fit:+6.1f} px, measured per band '
                  f'{[round(s,1) for s in spread_meas]}')
            # unshifted comparison: what an untilted plane predicts vs measured means
            dm = np.array([d for _, _, d in meas])
            print(f'      measured offsets: mean {dm.mean():+7.2f} px, '
                  f'sd {dm.std():5.2f}, range {dm.min():+.1f}..{dm.max():+.1f}')
