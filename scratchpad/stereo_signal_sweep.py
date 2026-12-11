#!/usr/bin/env python3
"""Measure whether the line-stereo signal floor is the binding constraint
on a dim/mixed-material scene, using frames kept from failed live runs.

For each kept recording:
  - average each exposure slot into one camera view (the live path's rule),
  - report frame intensity statistics and how many curves the tracer finds
    at several signal floors,
  - rerun pika_line_stereo at those floors and report coverage/points/depth.

If coverage recovers as the floor drops and depths land at scene distance,
the floor is filtering real signal out. If nothing traces even at floor ~0,
the frames genuinely carry no lines (illumination/geometry, not the filter).
"""
import json
import sys
from pathlib import Path

import numpy as np

import all3dscan_engine as engine  # installed in .venv site-packages


def load_recording(directory: Path):
    manifest = json.loads((directory / "manifest.json").read_text())
    raw = (directory / "frames.raw").read_bytes()
    width = manifest["negotiated"]["width"]
    height = manifest["negotiated"]["height"]
    frame_bytes = manifest["negotiated"]["frame_bytes"]
    frames = []
    for entry in manifest["frames"]:
        off = entry["offset"]
        buf = np.frombuffer(raw[off:off + frame_bytes], dtype=np.uint8)
        slot = entry.get("exposure_slot")
        if slot is None:
            meta = entry.get("metadata", {}).get("records", [{}])[0]
            fields = meta.get("fields", [])
            slot = fields[4] if len(fields) > 4 else None
        frames.append((slot, buf.reshape(height, width)))
    return frames


def views_by_slot(frames):
    sums, counts = {}, {}
    for slot, frame in frames:
        sums.setdefault(slot, np.zeros(frame.shape, dtype=np.float64))
        sums[slot] += frame
        counts[slot] = counts.get(slot, 0) + 1
    return {s: (v / counts[s]).astype(np.uint8) for s, v in sums.items()}


def stats(view):
    return {
        "mean": round(float(view.mean()), 1),
        "p99": round(float(np.percentile(view, 99)), 1),
        "p999": round(float(np.percentile(view, 99.9)), 1),
        "max": int(view.max()),
    }


def main():
    recordings = [Path(p) for p in sys.argv[1:]]
    floors = [60.0, 40.0, 25.0, 15.0, 8.0]
    for rec in recordings:
        print("=" * 72)
        print(rec)
        frames = load_recording(rec)
        views = views_by_slot(frames)
        for slot, view in sorted(views.items()):
            print(f"  view slot {slot}: {stats(view)}")
        slots = sorted(views)
        if len(slots) != 2:
            print("  not two slots; skipping stereo")
            continue
        left, right = views[slots[0]], views[slots[1]]
        # tracer track counts per floor (both orderings' views)
        for floor in floors:
            n_tracked = []
            for view in (left, right):
                tracks, axis = engine.pika_trace_curves(
                    view.astype(np.float64), min_signal=floor)
                n_tracked.append(len(tracks))
            print(f"  floor {floor:>5}: tracks left/right = {n_tracked[0]}/{n_tracked[1]}")
        for floor in floors:
            try:
                res = engine.pika_line_stereo(left, right, min_signal=floor)
            except (OSError, ValueError) as exc:
                print(f"  stereo floor {floor:>5}: failed: {exc}")
                continue
            pts = res.get("points") or []
            depths = [p["depth_mm"] for p in pts]
            med = (round(float(np.median(depths)), 1) if depths else None)
            print(f"  stereo floor {floor:>5}: coverage "
                  f"{100*res.get('coverage', 0):.0f}%  points {len(pts)}  "
                  f"median depth {med}")
        # reversed ordering at the app's floor, to mirror the app's rule
        res = engine.pika_line_stereo(right, left, min_signal=60.0)
        print(f"  stereo floor 60.0 (reversed): coverage "
              f"{100*res.get('coverage', 0):.0f}%  points {len(res.get('points') or [])}")


if __name__ == "__main__":
    main()