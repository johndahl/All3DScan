"""Trace both stereo views and compare left vs right tracks.

The matcher traces each view with trace_curves. This shows how many tracks
each camera produces per fan line, and whether a straddling line is traced
as ONE track or split into TWO (box + desk) in each camera - the difference
that decides whether the one-to-one track assignment can pair a straddling
left track with both of its right surfaces.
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


def trace_view(view, axis, min_signal=25.0, min_length=24.0):
    tracks, ax = engine.pika_trace_curves(
        view.astype(np.float64), min_signal=min_signal, axis=axis,
        min_length=min_length)
    return tracks, ax


def column_of(track, axis):
    # points are (along, across); for a vertical axis, across is the column.
    pts = track["points"]
    if not pts:
        return 0.0
    if axis == "vertical":
        return float(np.mean([p[1] for p in pts]))
    return float(np.mean([p[0] for p in pts]))


def analyse(frames_dir):
    recording = pika_replay.load_recording(str(frames_dir))
    views, counts = pika_preview._stereo_views(recording)
    if len(views) != 2:
        print(f"{frames_dir.name}: {len(views)} views")
        return
    (ta, va), (tb, vb) = sorted(views.items())
    print(f"\n=== {frames_dir.name} (cam{ta} vs cam{tb}) ===")
    for name, view in ((f"cam{ta}", va), (f"cam{tb}", vb)):
        tracks, axis = trace_view(view, None)
        # vertical fan lines expected
        print(f"  {name}: axis={axis}, {len(tracks)} tracks")
        for i, t in enumerate(tracks):
            col = column_of(t, axis)
            n = len(t["points"])
            print(f"    track {i}: col~{col:.0f} n={n} span={t['span']:.0f} "
                  f"peak={t['peak']:.0f} arc={t.get('arc', 0):.0f}")


def main():
    session = sys.argv[1] if len(sys.argv) > 1 else \
        "debug_logs/live-2026-12-09-094514"
    for d in sorted(Path(session).glob("frames-*")):
        analyse(d)


if __name__ == "__main__":
    main()