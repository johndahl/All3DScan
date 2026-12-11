"""Bench gate for the two tracer upgrades (2026-12-10).

Runs the controlled exposure captures (and one warm debug recording)
through pika_line_stereo with baseline / width_refine / adaptive_floor /
both, and reports coverage, good tracks, points, depth, and per-track
depth parity against the baseline run of the same dataset+floor.

Good = matched/samples > 50% of a track's samples. Best of both camera
orderings, as the exposure sweep did (the rig is not symmetric).
"""
import sys

import numpy as np

sys.path.insert(0, "tools")
import all3dscan_engine
from pika_dark_line_audit import load_views

DATASETS = [
    ("/tmp/exp1000", 20, "exp1000 @ floor 20"),
    ("/tmp/exp3000", 25, "exp3000 @ floor 25"),
    ("debug_logs/live-2026-12-10-073216/frames-09-073231", 20, "073216 frames-09 @ floor 20"),
]


def good_tracks(res):
    return [
        t for t in res["per_track"]
        if t["samples"] and t["matched"] / t["samples"] > 0.5
    ]


def run(left, right, floor, **kw):
    """Best of both camera orderings by (good tracks, coverage)."""
    best = None
    for a, b in ((left, right), (right, left)):
        res = all3dscan_engine.pika_line_stereo(a, b, min_signal=floor, **kw)
        key = (len(good_tracks(res)), res["coverage"])
        if best is None or key > best[0]:
            best = (key, res)
    return best[1]


def parity(res, base):
    """Per-track depth deltas against the baseline, on common tracks."""
    bt = {t["track"]: t for t in base["per_track"]}
    deltas = []
    for t in res["per_track"]:
        b = bt.get(t["track"])
        if (b and t["median_depth_mm"] is not None
                and b["median_depth_mm"] is not None):
            deltas.append(abs(t["median_depth_mm"] - b["median_depth_mm"]))
    if not deltas:
        return "no common tracked depths"
    return (f"depth parity vs baseline: mean {np.mean(deltas):.2f} "
            f"max {np.max(deltas):.2f} mm over {len(deltas)} tracks")


def main():
    for path, floor, label in DATASETS:
        views, width, height = load_views(path)
        left = np.clip(views[0], 0, 255).astype(np.uint8)
        right = np.clip(views[1], 0, 255).astype(np.uint8)
        lo, hi = 0.3 * floor, 2.5 * floor
        configs = [
            ("baseline", {}),
            ("width_refine", {"width_refine": True}),
            (f"adaptive k1.2 [{lo:.0f},{hi:.0f}]",
             {"adaptive_floor": (1.2, 64, lo, hi)}),
            ("both", {"width_refine": True,
                      "adaptive_floor": (1.2, 64, lo, hi)}),
            (f"adaptive k1.5 [{0.3*floor:.0f},{3.0*floor:.0f}]",
             {"adaptive_floor": (1.5, 64, 0.3 * floor, 3.0 * floor)}),
        ]
        print(f"\n=== {label} ({width}x{height}) ===")
        base = None
        for name, kw in configs:
            res = run(left, right, floor, **kw)
            good = good_tracks(res)
            line = (f"{name:34s} cov {res['coverage']:.2f}  "
                    f"good {len(good)}  pts {len(res['points']):5d}  "
                    f"depth {res['median_depth_mm']}")
            if base is not None:
                line += f"  | {parity(res, base)}"
            print(line)
            if base is None:
                base = res


if __name__ == "__main__":
    main()