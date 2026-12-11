#!/usr/bin/env python3
"""Screen the stereo signal floor against scene signal level.

The debug logs do not label illumination, so recordings are organised by
their own frame statistics (mean/p99 move with the projector/LED level).
For every kept recording and every floor: stereo coverage, point count,
median depth -- mirroring the app's rule of trying both camera orderings
and keeping the higher-coverage match.

Then per recording: the highest floor still passing the app's 25% coverage
gate, and the highest floor passing it with a depth inside the scene band
(tonight's box+desk runs recovered 184-230 mm; the bright control is a
farther scene, so it gets its own band).

Usage: stereo_floor_screen.py <recording-dir>...
"""
import json
import sys
from pathlib import Path

import numpy as np

import all3dscan_engine as engine

FLOORS = [60.0, 50.0, 40.0, 32.0, 25.0, 15.0, 8.0]
GATE = 0.25  # the app's pre-registered coverage gate (M13.2)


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
    return (round(float(view.mean()), 1),
            round(float(np.percentile(view, 99)), 1),
            round(float(np.percentile(view, 99.9)), 1))


def best_match(left, right, floor):
    """The app's rule: try both orderings, keep the higher coverage."""
    best = None
    for a, b in ((left, right), (right, left)):
        res = engine.pika_line_stereo(a, b, min_signal=floor)
        cov = float(res.get("coverage", 0))
        if best is None or cov > best[0]:
            best = (cov, res)
    return best


def main():
    for arg in sys.argv[1:]:
        rec = Path(arg)
        band = (250.0, 315.0) if "verify" in str(rec) else (160.0, 290.0)
        print("=" * 78, flush=True)
        print(f"{rec}  depth band {band}", flush=True)
        try:
            frames = load_recording(rec)
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            print(f"  load failed: {exc}", flush=True)
            continue
        views = views_by_slot(frames)
        slots = sorted(views)
        if len(slots) != 2:
            print(f"  {len(slots)} slots; skipping stereo", flush=True)
            continue
        for slot in slots:
            mean, p99, p999 = stats(views[slot])
            print(f"  view {slot}: mean {mean}  p99 {p99}  p99.9 {p999}",
                  flush=True)
        left, right = views[slots[0]], views[slots[1]]
        tracks8, _ = engine.pika_trace_curves(
            left.astype(np.float64), min_signal=8.0)
        print(f"  lines in scene (tracks @ floor 8, left view): {len(tracks8)}",
              flush=True)
        best_cov_floor = None
        best_ok_floor = None
        for floor in FLOORS:
            try:
                cov, res = best_match(left, right, floor)
            except (OSError, ValueError) as exc:
                print(f"  floor {floor:>5}: failed: {exc}", flush=True)
                continue
            pts = res.get("points") or []
            depths = [p["depth_mm"] for p in pts]
            med = round(float(np.median(depths)), 1) if depths else None
            in_band = med is not None and band[0] <= med <= band[1]
            passes_gate = cov >= GATE
            if passes_gate and best_cov_floor is None:
                best_cov_floor = floor
            if passes_gate and in_band and best_ok_floor is None:
                best_ok_floor = floor
            flag = "OK" if (passes_gate and in_band) else (
                "gate-only" if passes_gate else
                ("band-only" if in_band else "-"))
            print(f"  floor {floor:>5}: cov {100*cov:>3.0f}%  pts {len(pts):>4}"
                  f"  med {med}  {flag}", flush=True)
        print(f"  SUMMARY {rec.name}: highest floor >=25% cov: {best_cov_floor}"
              f"; highest OK (cov>=25% and in band): {best_ok_floor}",
              flush=True)


if __name__ == "__main__":
    main()