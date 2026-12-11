"""Diagnose the straddling-line behaviour of the line-stereo matcher.

Runs all3dscan_engine.pika_line_stereo on the recorded frames of a session
and reports, per left track, the depth spread of the points it emitted:
does a track straddle two depth layers (box ~215 / desk ~185) or commit
to one? This is the evidence the edge-aware split must act on.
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


def analyse(frames_dir, min_signal=25.0):
    recording = pika_replay.load_recording(str(frames_dir))
    views, counts = pika_preview._stereo_views(recording)
    if len(views) != 2:
        print(f"  {frames_dir.name}: {len(views)} views - not stereo")
        return
    (ta, va), (tb, vb) = sorted(views.items())
    best = None
    for lt, lv, rt, rv in ((ta, va, tb, vb), (tb, vb, ta, va)):
        res = engine.pika_line_stereo(lv, rv, min_signal=min_signal)
        if best is None or res["coverage"] > best["coverage"]:
            best = res
            best_order = (lt, rt)
    res = best
    print(f"\n=== {frames_dir.name}  (left=cam{best_order[0]} right=cam{best_order[1]}) ===")
    print(f"  coverage={res['coverage']:.2f} tracks_left={res['tracks_left']} "
          f"tracks_right={res['tracks_right']} assignment={res['track_assignment']} "
          f"median={res['median_depth_mm']}")

    # group emitted points by track_id
    by_track = {}
    for p in res["points"]:
        by_track.setdefault(p["track_id"], []).append(p)

    # depth layers seen across the whole result (for straddle detection)
    all_depths = np.array([p["depth_mm"] for p in res["points"]]) if res["points"] else np.array([])

    print(f"  {'track':>5} {'col':>6} {'n':>4} {'depth min..max':>18} {'spread':>7}  layers")
    for tid in sorted(by_track):
        pts = by_track[tid]
        ds = np.array([p["depth_mm"] for p in pts])
        col = np.mean([p["column"] for p in pts])
        spread = ds.max() - ds.min()
        # does this track straddle a ~35mm gap (box vs desk)?
        # detect bimodality: are there points < 200 and > 205?
        lo = (ds < 200).sum()
        hi = (ds > 205).sum()
        straddle = "STRADDLE" if (lo > 0 and hi > 0) else ("desk" if lo else "box")
        print(f"  {tid:>5} {col:>6.0f} {len(pts):>4} {ds.min():>8.0f}..{ds.max():<9.0f} "
              f"{spread:>7.1f}  {straddle}  (lo={lo} hi={hi})")

    # per_track stats the engine reports
    print("  per_track (engine):")
    for t in res.get("per_track", []):
        if t["samples"]:
            print(f"    track {t['track']}: samples={t['samples']} matched={t['matched']} "
                  f"unmatched={t['unmatched']} rejected={t['rejected_gap']} "
                  f"median={t['median_depth_mm']}")


def main():
    session = sys.argv[1] if len(sys.argv) > 1 else \
        "debug_logs/live-2026-12-09-094514"
    dirs = sorted(Path(session).glob("frames-*"))
    if not dirs:
        print(f"no frames in {session}")
        return
    for d in dirs:
        analyse(d)


if __name__ == "__main__":
    main()