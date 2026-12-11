#!/usr/bin/env python3
"""Does a cheap front-end filter help the line stereo on the tricky frames?

The live first stage is one thing: temporal averaging of each camera's
frames (`average_periods`), then the ridge detector's own internal Gaussian.
No denoise, no flat-field, no background subtraction, no local normalisation.

This probe puts four established cheap filters in front of the *unchanged*
live path (`pika_floor.choose_floor` -> `engine.pika_line_stereo`) and
reports, per recording, the floor the ladder picks and the good tracks it
gets - so the comparison is in the currency the system actually uses:
coverage, points, matched fraction per track.

Variants (all pure numpy, no cv2/scipy in the venv):
  raw    - the live path unchanged (slot means).
  med3   - 3x3 median: the classic impulse/shot-noise kill before edges.
  dog    - difference of Gaussians (img - blur sigma 8): removes the
           illumination gradient - the dim left region - and keeps the
           local line contrast. Same idea as the audit's local contrast,
           at the scale of the shading, not the line.
  lcn    - local contrast normalisation: (img - box mean) / (box sigma + c).
           Established as V1-simple-cell normalisation; here it flattens
           both shading and gain across the frame.

Caveat the numbers must be read with: the tracer's floor is an absolute
ridge-strength level, so every variant changes what a floor *means*; that
is why each variant gets its own ladder rather than a shared floor.
"""
import glob
import os
import sys

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (REPO, os.path.join(REPO, "tools"), os.path.join(REPO, "gui_python")):
    if path not in sys.path:
        sys.path.insert(0, path)

import all3dscan_engine as engine
from pika_dark_line_audit import load_views
import pika_floor as pf

SESSION = "live-2026-12-10-073216"
FLOORLESS = ("02", "09", "10")


def gauss_blur(img, sigma):
    """Separable Gaussian, edge-padded, float64."""
    r = int(3 * sigma + 0.5)
    x = np.arange(-r, r + 1)
    k = np.exp(-x * x / (2 * sigma * sigma))
    k /= k.sum()
    p = np.pad(img, ((0, 0), (r, r)), mode="edge")
    tmp = np.apply_along_axis(lambda m: np.convolve(m, k, "valid"), 1, p)
    p = np.pad(tmp, ((r, r), (0, 0)), mode="edge")
    return np.apply_along_axis(lambda m: np.convolve(m, k, "valid"), 0, p)


def med3(img):
    """3x3 median via stride tricks."""
    p = np.pad(img, 1, mode="edge")
    h, w = img.shape
    win = np.lib.stride_tricks.sliding_window_view(p, (3, 3))
    return np.median(win, axis=(2, 3))


def box_stats(img, k=5):
    pad = k // 2
    p = np.pad(img.astype(np.float64), pad, mode="edge")
    ii = np.pad(p.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    ii2 = np.pad((p * p).cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    h, w = img.shape
    s = ii[k:k + h, k:k + w] - ii[0:h, k:k + w] - ii[k:k + h, 0:w] + ii[0:h, 0:w]
    s2 = (ii2[k:k + h, k:k + w] - ii2[0:h, k:k + w]
          - ii2[k:k + h, 0:w] + ii2[0:h, 0:w])
    n = k * k
    mean = s / n
    var = np.maximum(s2 / n - mean * mean, 0.0)
    return mean, np.sqrt(var)


def to_u8(img, lo=None, hi=None):
    """Clip/stretch to uint8 the way the engine takes it."""
    img = np.asarray(img, dtype=np.float64)
    lo = np.percentile(img, 0.5) if lo is None else lo
    hi = np.percentile(img, 99.9) if hi is None else hi
    return np.clip((img - lo) / max(hi - lo, 1e-9) * 255.0, 0, 255).astype(np.uint8)


def variant(name, a, b):
    if name == "raw":
        return a.astype(np.uint8), b.astype(np.uint8)
    if name == "med3":
        return to_u8(med3(a)), to_u8(med3(b))
    if name == "dog":
        out = []
        for v in (a, b):
            d = v - gauss_blur(v.astype(np.float64), 8.0)
            out.append(to_u8(d, 0, None))
        return tuple(out)
    if name == "lcn":
        out = []
        for v in (a, b):
            mean, sig = box_stats(v, 5)
            out.append(to_u8((v - mean) / (sig + 2.0), 0, None))
        return tuple(out)
    raise ValueError(name)


def good_stats(res):
    good = sum(1 for t in res["per_track"]
               if t["matched"] / max(t["samples"], 1) > 0.5)
    n = len(res["per_track"])
    return good, n


print(f"session {SESSION}, floor from each variant's own ladder")
print(f"{'variant':7} {'rec':6} {'floor':>5} {'cov':>5} {'pts':>5} {'good':>5}")
for name in ("raw", "med3", "dog", "lcn"):
    for key in FLOORLESS:
        rec = sorted(glob.glob(f"{REPO}/debug_logs/{SESSION}/frames-{key}-*"))[0]
        slots, w, h = load_views(rec)
        a, b = variant(name, slots[0], slots[1])

        def run(left, right, floor, _a=a, _b=b):
            best = None
            for l, r in ((_a, _b), (_b, _a)):
                res = engine.pika_line_stereo(l, r, min_signal=float(floor))
                if best is None or res["coverage"] > best["coverage"]:
                    best = res
            return best

        floor, res, _first = pf.choose_floor(run, a, b)
        if res is None:
            print(f"{name:7} {key:6}  refused")
            continue
        good, n = good_stats(res)
        print(f"{name:7} {key:6} {floor:5} {res['coverage']:5.2f} "
              f"{len(res['points']):5} {good:2}/{n}")