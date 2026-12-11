#!/usr/bin/env python3
"""Same views as tricky_frames.py but without the tracer's green/red track
overlay - just the two camera views the matcher ran on (the slot means) plus
the local-contrast enhancement of the left view. Writes
scratchpad/tricky_frames_clean.png.
"""
import glob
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
    # median-centred: the flat background sits at ~0 and reads black, the
    # ridges fill the scale, as in tricky_frames.png
    hi = np.percentile(d, 99.9)
    return np.clip(d / max(hi, 1e-6), 0, 1)


fig, axes = plt.subplots(len(RECS), 3, figsize=(16, 12))
for row, (key, note) in enumerate(RECS.items()):
    rec = sorted(glob.glob(f"{REPO}/debug_logs/{SESSION}/frames-{key}-*"))[0]
    slots, w, h = load_views(rec)
    view_a, view_b = slots[0], slots[1]

    panels = [
        (view_a, f"camera A view (slot mean), floor {FLOOR:.0f}"),
        (view_b, "camera B view (slot mean)"),
        (enhance(view_a), "camera A, local contrast (image - 5x5 box mean)"),
    ]
    for col, (img, title) in enumerate(panels):
        ax = axes[row][col]
        # the two camera views on the 0..64 scale the figures use; the
        # contrast map is already normalised 0..1 and fills the scale
        ax.imshow(img, cmap="gray", vmin=0, vmax=(1 if col == 2 else 64))
        ax.set_title(title + f"\n[{note}]" if col == 0 else title,
                     fontsize=9)
        ax.axis("off")

fig.suptitle(f"{SESSION} at floor {FLOOR:.0f} - the two camera views the "
             "matcher ran on (slot means), plus local contrast of the left view.",
             fontsize=11)
fig.tight_layout(rect=(0, 0, 1, 0.97))
out = os.path.join(REPO, "scratchpad", "tricky_frames_clean.png")
fig.savefig(out, dpi=110)
print(out)