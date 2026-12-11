"""Show the raw frame pair behind a problematic track.

Rec 09's left column-517 line matched only 22% of its samples. This figure lays
out the 16 raw frames of each camera as a grid, stretched per panel like
tricky_frames_clean.py, each titled with whether the tracer found a track at the
line's column (A: 517, B: its ~216 counterpart). The point is the asymmetry:
which frames each camera's accumulation contains.
"""
import glob
import os
import sys

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.gridspec import GridSpec

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import all3dscan_engine as engine


def frames_of(rec):
    import json
    man = json.load(open(os.path.join(rec, "manifest.json")))
    neg = man["negotiated"]
    w, h = neg["width"], neg["height"]
    raw = np.fromfile(os.path.join(rec, "frames.raw"), dtype=np.uint8)
    by = {0: [], 1: []}
    for i, e in enumerate(man["frames"]):
        off = e.get("offset", i * neg["frame_bytes"])
        chunk = raw[off:off + w * h]
        if len(chunk) != w * h:
            continue
        by[int(e["exposure_slot"])].append(chunk.reshape(h, w))
    return by


def enhance(img, lo=2.0, hi=98.0):
    a = np.asarray(img, np.float64)
    p_lo, p_hi = np.percentile(a, [lo, hi])
    return np.clip((a - p_lo) / max(p_hi - p_lo, 1e-6), 0.0, 1.0)


def present(img, col, tol=12):
    """does the tracer find a track near `col` in this single frame?"""
    tracks, axis = engine.pika_trace_curves(img, min_signal=8.0, min_length=24.0)
    for t in tracks:
        pts = np.asarray(t["points"])
        c = pts[:, 1].mean() if axis == "vertical" else pts[:, 0].mean()
        if abs(c - col) <= tol:
            return True
    return False


def main():
    rec = sorted(glob.glob(os.path.join(REPO, "debug_logs/live-2026-12-10-073216/frames-09-*")))[0]
    by = frames_of(rec)
    fig = plt.figure(figsize=(26, 5.6))
    gs = GridSpec(2, 16, figure=fig, wspace=0.06, hspace=0.22,
                  left=0.02, right=0.99, top=0.97, bottom=0.03)
    for row, (slot, col, label) in enumerate([(0, 517, "cam A"), (1, 216, "cam B (counterpart)")]):
        for i, img in enumerate(by[slot]):
            ax = fig.add_subplot(gs[row, i])
            ax.imshow(enhance(img), cmap="gray", vmin=0, vmax=1)
            ok = present(img, col)
            ax.set_title(f"{i}\n{'hit' if ok else '—'}", fontsize=8,
                         color="tab:green" if ok else "tab:red")
            ax.set_xticks([]); ax.set_yticks([])
        fig.text(0.005, 0.72 if row == 0 else 0.36, label, rotation=90, fontsize=10, va="center")
    fig.savefig(os.path.join(REPO, "scratchpad/problem_pair.png"), dpi=110)
    print("wrote scratchpad/problem_pair.png")


if __name__ == "__main__":
    main()