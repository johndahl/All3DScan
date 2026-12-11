#!/usr/bin/env python3
"""Show the recordings where fan lines are hardest to match, with the
tracer's own tracks overlaid: green = line matched, red = traced but
failed to match. Rows are recordings, columns are the two camera views
(the slot means the matcher actually runs on) plus a local-contrast
enhancement of the left view. Writes scratchpad/tricky_frames.png.
"""
import glob
import json
import os
import sys

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (REPO, os.path.join(REPO, "tools")):
    if path not in sys.path:
        sys.path.insert(0, path)

import all3dscan_engine as engine
from pika_dark_line_audit import load_views

SESSION = "live-2026-12-10-073216"
FLOOR = 20.0
RECS = {
    "02": "reference: all lines match",
    "09": "left line (col ~517) 22% matched; one mid line 0%",
    "10": "left line 22% matched; right line (col ~1069) 0%",
}


def box_mean(img, k=5):
    """k x k box mean via integral image (no scipy in the venv)."""
    pad = k // 2
    p = np.pad(img.astype(np.float64), pad, mode="edge")
    ii = p.cumsum(0).cumsum(1)
    ii = np.pad(ii, ((1, 0), (1, 0)))
    h, w = img.shape
    s = (ii[k:k + h, k:k + w] - ii[0:h, k:k + w]
         - ii[k:k + h, 0:w] + ii[0:h, 0:w])
    return s / (k * k)


def enhance(view):
    d = view.astype(np.float64) - box_mean(view)
    lo, hi = np.percentile(d, (1, 99.5))
    return np.clip((d - lo) / max(hi - lo, 1e-6), 0, 1)


def stereo_tracks(view_a, view_b, floor):
    best = None
    for l, r in ((view_a, view_b), (view_b, view_a)):
        res = engine.pika_line_stereo(np.clip(l, 0, 255).astype(np.uint8),
                                      np.clip(r, 0, 255).astype(np.uint8),
                                      min_signal=float(floor))
        if best is None or res["coverage"] > best["coverage"]:
            best = res
    by_track = {}
    for p in best["points"]:
        by_track.setdefault(p["track_id"], []).append(p["column"])
    tracks = []
    for t in best["per_track"]:
        cols = by_track.get(t["track"], [])
        frac = t["matched"] / max(t["samples"], 1)
        tracks.append((int(np.median(cols)) if cols else None, frac))
    return best, tracks


fig, axes = plt.subplots(len(RECS), 3, figsize=(16, 12))
for row, (key, note) in enumerate(RECS.items()):
    rec = sorted(glob.glob(f"{REPO}/debug_logs/{SESSION}/frames-{key}-*"))[0]
    slots, w, h = load_views(rec)
    view_a, view_b = slots[0], slots[1]
    best, tracks = stereo_tracks(view_a, view_b, FLOOR)
    good = sum(1 for _, f in tracks if f > 0.5)

    panels = [
        (view_a, f"camera A view (slot mean), floor {FLOOR:.0f}\n"
                  f"coverage {best['coverage']:.2f}, good tracks {good}/{len(tracks)}"),
        (view_b, "camera B view (slot mean)"),
        (enhance(view_a), "camera A, local contrast (image - 5x5 box mean)"),
    ]
    for col, (img, title) in enumerate(panels):
        ax = axes[row][col]
        if img.ndim == 2 and img.dtype != float or (col == 0):
            lo, hi = np.percentile(img, (0.5, 99.9)) if col == 2 else (0, 64)
            ax.imshow(np.clip(img, lo, hi), cmap="gray", vmin=lo, vmax=hi)
        else:
            ax.imshow(img, cmap="gray", vmin=0, vmax=64)
        # the tracer's own tracks: green where the line matched, red where
        # it was traced but failed
        for tc, frac in tracks:
            if tc is None:
                continue
            ax.axvline(tc, color=("lime" if frac > 0.5 else "red"),
                       lw=1.5, alpha=0.85)
            if frac <= 0.5:
                ax.annotate(f"{frac:.0%}", (tc, 30), color="red",
                            fontsize=9, ha="center", weight="bold")
        ax.set_title(title + f"\n[{note}]" if col == 0 else title,
                     fontsize=9)
        ax.axis("off")

fig.suptitle(f"{SESSION} at floor {FLOOR:.0f} - the tracer's tracks over the views it ran on. "
             "Green line = matched, red = traced but unmatched (percentage = matched fraction).",
             fontsize=11)
fig.tight_layout(rect=(0, 0, 1, 0.97))
out = os.path.join(REPO, "scratchpad", "tricky_frames.png")
fig.savefig(out, dpi=110)
print(out)