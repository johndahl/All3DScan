#!/usr/bin/env python3
"""Fan-grid measurement on a recording: does each camera's lines sit on an
evenly-spaced grid, and what is that grid?

Why this exists
---------------
The DOE is an evenly-spaced angular fan, so each IR camera sees the projected
lines as an evenly-spaced pixel grid (pika_scene.py, BENCH-03 2026-12-03;
relabelled 2026-12-05: the two apparent "fans" are the two cameras' views of
ONE fan, at slightly different pitches, and the grid-phase gap between them is
the stereo disparity folded mod pitch).  `pika_summary.rs` and
`pika_reconstruct.rs` already fit this grid on the fly for the fan-triangulation
channel - but the LINE-STEREO channel, the only depth path for line-mode
illumination, ignores it entirely.  Before that grid is wired into line stereo
we need to see, on a real scene, whether the fan is actually clean: do the
traced tracks land on one evenly-spaced grid per camera, how wide is the pitch,
how many lines, and what is the phase gap between the two cameras.

This probe traces both camera views of a recording and fits `pika_scene.fan_fit`
through each camera's own tracked line centres.  It reports the grid per camera
and the tracks that fall off it (optical ghosts / split tracks / background
texture), which is exactly the set a fan-aware matcher would have to reject or
re-assign.

Usage:  .venv/bin/python tools/pika_fan_probe.py [recording] [floor]
"""
import json
import os
import sys

import numpy as np

REPO = "/home/john/creality_scanner_native"
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))
import all3dscan_engine as engine  # noqa: E402
from pika_scene import fan_fit, on_fan, FAN_RESIDUAL_ROWS  # noqa: E402

REC = sys.argv[1] if len(sys.argv) > 1 else \
    REPO + "/debug_logs/live-2026-12-09-193014/frames-01-193014"
FLOOR = float(sys.argv[2]) if len(sys.argv) > 2 else 25.0
MIN_LENGTH = 24.0


def load_views(rec):
    """Average each device exposure slot into one view. Slot is the camera
    identifier (field-4 bit); never the noisy field-1 tag."""
    man = json.load(open(os.path.join(rec, "manifest.json")))
    neg = man["negotiated"]
    W, H = neg["width"], neg["height"]
    raw = np.fromfile(os.path.join(rec, "frames.raw"), np.uint8)
    by = {}
    for i, e in enumerate(man["frames"]):
        off = e.get("offset", i * neg["frame_bytes"])
        fr = raw[off:off + W * H].reshape(H, W)
        s = e.get("exposure_slot")
        if s is None:
            recs = (e.get("metadata") or {}).get("records") or []
            s = int((recs[0].get("fields") or [0] * 5)[4]) & 1 if recs else i % 2
        by.setdefault(int(s), []).append(fr.astype(np.float64))
    slots = sorted(by)
    return {s: np.mean(by[s], axis=0) for s in slots}, slots


def track_centres(view, floor):
    """Traced line centres (the across-axis coordinate) + per-track peak/id."""
    view = np.clip(view, 0, 255).astype(np.uint8)
    tracks, axis = engine.pika_trace_curves(view, min_signal=floor,
                                            min_length=MIN_LENGTH)
    out = []
    for tr in tracks:
        pts = tr["points"]
        if not pts:
            continue
        if axis == "vertical":
            c = float(np.mean([p[1] for p in pts]))
        else:
            c = float(np.mean([p[0] for p in pts]))
        out.append({"col": c, "peak": float(tr["peak"]), "id": tr["id"],
                    "arc": float(tr["arc"])})
    return out, axis


def main():
    views, slots = load_views(REC)
    print("recording %s" % REC)
    print("floor %.0f  min_length %.0f  slots %s" % (FLOOR, MIN_LENGTH, slots))
    print("fan residual tolerance %.1f px\n" % FAN_RESIDUAL_ROWS)

    fits = {}
    for s in slots:
        tracks, axis = track_centres(views[s], FLOOR)
        centres = sorted(t["col"] for t in tracks)
        print("=== camera slot %d  (axis=%s, %d traced tracks) ===" %
              (s, axis, len(tracks)))
        fit = fan_fit(centres) if len(centres) >= 2 else None
        fits[s] = fit
        if fit is None:
            print("  no evenly-spaced grid fits these centres "
                  "(too few, or not a fan)")
        else:
            print("  GRID: pitch=%.2f px  offset=%.2f  lines=%d  rms=%.2f px"
                  % (fit["spacing"], fit["offset"], fit["lines"], fit["rms"]))
        for t in sorted(tracks, key=lambda t: t["col"]):
            tag = ""
            if fit is not None:
                tag = "on-grid " if on_fan(t["col"], fit) else "OFF-GRID"
            print("    id %-3s col %7.1f  peak %5.0f  arc %5.0f  %s"
                  % (t["id"], t["col"], t["peak"], t["arc"], tag))
        print()

    # Phase gap between the two cameras' grids: the stereo disparity folded
    # mod pitch, per pika_scene.py. Only meaningful when both fit.
    if len(slots) == 2 and fits.get(slots[0]) and fits.get(slots[1]):
        f0, f1 = fits[slots[0]], fits[slots[1]]
        print("=== grid phase between the two cameras ===")
        print("  pitch slot %d = %.2f px, slot %d = %.2f px" %
              (slots[0], f0["spacing"], slots[1], f1["spacing"]))
        d_off = f1["offset"] - f0["offset"]
        print("  offset gap (slot%d - slot%d) = %.2f px" %
              (slots[1], slots[0], d_off))
        # Fold the gap into one camera's pitch: the line-index shift this
        # implies at zero parallax. A real scene adds parallax on top.
        if f0["spacing"]:
            print("  offset gap mod pitch(slot %d) = %.2f px  (= %.2f line "
                  "pitches)" % (slots[0], d_off % f0["spacing"],
                                (d_off % f0["spacing"]) / f0["spacing"]))


if __name__ == "__main__":
    main()