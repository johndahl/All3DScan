"""Does the edge-aware fix stop the temporal gate from withholding lines?

The on/off flicker the user saw was the gate withholding lines whose depth
jumped while their column held - a symptom of the matcher committing each
straddling line to one depth layer and flipping which layer between jobs.
The left-dedup fix should make every job straddle stably, so the gate should
withhold ~nothing.

This runs the SHIPPED matcher (engine.pika_line_stereo) on each recorded
frames dir and the SHIPPED StereoTemporalGate over the jobs in order, and
reports withheld lines per job. Withheld ~0 means the flicker is gone.
"""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "gui_python"))

import pika_replay  # noqa: E402
import pika_preview  # noqa: E402
import all3dscan_engine as engine  # noqa: E402
from pika_preview import StereoTemporalGate  # noqa: E402


def job_points(frames_dir, min_signal=25.0):
    """Matcher output for one job, as the live path would hand the gate."""
    recording = pika_replay.load_recording(str(frames_dir))
    views, counts = pika_preview._stereo_views(recording)
    if len(views) != 2:
        return None
    (ta, va), (tb, vb) = sorted(views.items())
    best = None
    for lv, rv in ((va, vb), (vb, va)):
        res = engine.pika_line_stereo(lv, rv, min_signal=min_signal)
        if best is None or res["coverage"] > best["coverage"]:
            best = res
    pts = []
    for p in best["points"]:
        pts.append({
            "identity": p["track_id"],
            "column": p["column"],
            "depth_mm": p["depth_mm"],
        })
    return pts, best


def main():
    session = sys.argv[1] if len(sys.argv) > 1 else \
        "debug_logs/live-2026-12-09-094514"
    dirs = sorted(Path(session).glob("frames-*"))
    if not dirs:
        print(f"no frames in {session}")
        return
    gate = StereoTemporalGate()  # shipped defaults: 10 mm / 15 px / window 5
    gate.reset()
    total_withheld = 0
    for d in dirs:
        out = job_points(d)
        if out is None:
            print(f"  {d.name}: not stereo")
            continue
        pts, res = out
        kept, dropped = gate.filter(pts)
        total_withheld += len(dropped)
        med = res["median_depth_mm"]
        cols = sorted({round(np.mean([p["column"] for p in pts if p["identity"] == i]))
                       for i in {p["identity"] for p in pts}})
        print(f"  {d.name}: median={med:.1f} lines={len({p['identity'] for p in pts})} "
              f"withheld={len(dropped)}" + (f"  {dropped}" if dropped else ""))
    print(f"\nTOTAL withheld across {len(dirs)} jobs: {total_withheld}")


if __name__ == "__main__":
    main()