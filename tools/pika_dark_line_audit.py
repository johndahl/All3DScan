#!/usr/bin/env python3
"""Why the dark items reconstruct incompletely: measure it, per stage, per floor.

The live line-stereo path traces each IR camera's view with the Steger ridge
tracer (`all3dscan_engine.pika_trace_curves`, the Rust `pika_tracer`) and
matches the two cameras' tracks across the rig baseline
(`all3dscan_engine.pika_line_stereo`).  The operator's "stereo floor" knob is
the tracer's `min_signal`, and in the ridge follower it is a *raw-light* floor
enforced at every step: `ridge_across` samples the raw brightness along the
line normal and returns None the instant it drops below `min_signal`
(engine_rust/src/pika_tracer.rs).  A laser line on a dark surface peaks only a
hand's breadth above that floor, so the follower can break wherever the line
dips under it -- the track comes back sparse, broken, or not at all, and a
sparse track also matches unreliably in stereo.  Whether that is the dominant
loss on a given scene, or the stereo match is, is precisely what this tool
measures rather than assumes.  The GUI's own docstring concedes the floor
matters: "weak-return scenes (painted metal, dark targets) trace nothing at 60
and need it lower" (gui_python/app.py, measured 2026-12-08).

This tool does not change any of that.  It measures it, so the fix can be
chosen against numbers instead of impressions:

  * load a recording's two camera views (averaged per exposure slot, exactly
    as `pika_preview.preview_for_stereo_periods` does for the live stream);
  * sweep the floor and, at each step, report how many lines each camera
    traces, how many survive the stereo match, and the coverage;
  * report the dim tracks' brightness against the scene background and noise,
    which is the quantity a *local* gate would use instead of a global one.

Read the table as two questions.  (1) Does the count of traced and matched
lines climb as the floor drops below the live one?  If yes, the global floor is
the loss and lowering (or localising) it recovers the dark lines.  (2) Are the
dim tracks' peaks still several noise-sigma above the background they sit on?
If yes, they are locally significant and a local-contrast gate would keep them
without admitting the noise a low global floor would.

Point it at any recording directory that carries `frames.raw` +
`manifest.json` -- the GUI's debug-log recordings (`debug_logs/live-*/frames-*`)
or a `tools/pika_capture.py --out` capture.  The camera slot is read from the
manifest's `exposure_slot`, falling back to the device's field-4 metadata bit
for captures that only carry the raw records.

    .venv/bin/python tools/pika_dark_line_audit.py                 # newest log
    .venv/bin/python tools/pika_dark_line_audit.py --recording debug_logs/live-.../frames-01-...
    .venv/bin/python tools/pika_dark_line_audit.py --floors 60,40,30,25,20,15,10
"""

import argparse
import glob
import json
import os
import sys

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

# The live window's default floor is 60; the log this was written against ran
# at 25.  Sweep across both and through the middle so the shape of the loss is
# visible, not just its ends.
DEFAULT_FLOORS = "60,40,30,25,20,15,10"
# A track whose peak is under this is a "dim" track: on this scene the mat's
# lines peak at 255 and a dark-surface line peaks in the 30-70 band, so anything
# under 80 is a line that a global floor is most likely to break.
DIM_PEAK = 80.0


def latest_recording(root):
    """The newest `frames-*` directory under the debug logs, newest session first."""
    pattern = os.path.join(root, "live-*", "frames-*")
    candidates = sorted(glob.glob(pattern), key=os.path.getmtime)
    if not candidates:
        raise SystemExit("no recordings under %s - run the GUI once, or pass "
                         "--recording" % root)
    return candidates[-1]


def _slot_of(frame_entry, fallback_index):
    """The camera slot of one recorded frame.

    The GUI's debug-log manifest writes `exposure_slot` directly.  A
    `pika_capture.py` recording does not; its camera identity is the device's
    field-4 bit inside the metadata record (the window's `_pika_recon_pair`
    rule).  Fall back to that, then to the frame's order, so both sources load.
    """
    slot = frame_entry.get("exposure_slot")
    if slot is not None:
        return int(slot)
    records = (frame_entry.get("metadata") or {}).get("records") or []
    for rec in records:
        fields = rec.get("fields") or []
        if len(fields) >= 5:
            return int(fields[4]) & 1
    return fallback_index % 2


def load_views(rec_dir):
    """The recording's camera views, each the mean of its slot's frames.

    Averaging is what the live path does (`preview_for_stereo_periods` sums
    float64 and divides), so the view audited here is the view the tracer saw.
    Returns {slot: float view}, plus the frame geometry.
    """
    manifest_path = os.path.join(rec_dir, "manifest.json")
    raw_path = os.path.join(rec_dir, "frames.raw")
    with open(manifest_path) as handle:
        manifest = json.load(handle)
    negotiated = manifest["negotiated"]
    width = int(negotiated["width"])
    height = int(negotiated["height"])
    frame_bytes = int(negotiated["frame_bytes"])
    with open(raw_path, "rb") as handle:
        raw = handle.read()

    by_slot = {}
    for index, entry in enumerate(manifest["frames"]):
        offset = entry.get("offset", index * frame_bytes)
        size = entry.get("bytes", frame_bytes)
        chunk = raw[offset:offset + size]
        if len(chunk) != width * height:
            # A GREY frame is width*height bytes; anything else is not a frame
            # of this geometry and would poison the mean.
            continue
        frame = np.frombuffer(chunk, dtype=np.uint8).reshape(height, width)
        slot = _slot_of(entry, index)
        by_slot.setdefault(slot, []).append(frame.astype(np.float64))

    views = {slot: np.mean(frames, axis=0) for slot, frames in by_slot.items()}
    if not views:
        raise SystemExit("%s carries no whole frames of %dx%d" % (rec_dir, width, height))
    return views, width, height


def background_and_noise(view):
    """The scene's background level and its noise, as robust estimates.

    The infrared background is near-uniform across a scene (the dark box and
    the mat sit at the same IR level; only the *lines* differ), so the frame
    median is a fair stand-in for the local background a gate would compare
    against, and the median absolute deviation is the noise floor a local
    contrast has to clear.
    """
    flat = view.ravel()
    bg = float(np.median(flat))
    mad = float(np.median(np.abs(flat - bg)))
    # A dark, flat IR background often has MAD exactly 0 (most pixels sit on the
    # median), which would make every contrast/sigma ratio meaningless. Estimate
    # the noise from the spread of the background band - pixels within a few
    # levels of the median - and floor it, so a ratio is always defined and a
    # flat background reads as "very significant" rather than "undefined".
    band = flat[np.abs(flat - bg) <= 8.0]
    band_sigma = float(band.std()) if band.size > 1 else 0.0
    sigma = max(mad / 0.6745, band_sigma, 0.5)
    return bg, sigma


def trace_view(engine, view, floor):
    """Trace one camera view at a floor; return (tracks, axis)."""
    tracks, axis = engine.pika_trace_curves(view, min_signal=float(floor))
    return tracks, axis


def stereo_best(engine, view_a, view_b, floor):
    """Run line stereo both ways round, keep the ordering that covers more.

    The rig is not symmetric, so - as the live path does - the pair whose
    lines actually land on the other camera's epipolar curves (the higher
    coverage) is the real one; the other is a mis-identified ordering.
    """
    left = np.clip(view_a, 0, 255).astype(np.uint8)
    right = np.clip(view_b, 0, 255).astype(np.uint8)
    best = None
    for first, second in ((left, right), (right, left)):
        result = engine.pika_line_stereo(first, second, min_signal=float(floor))
        coverage = result.get("coverage", 0.0)
        if best is None or coverage > best.get("coverage", 0.0):
            best = result
    return best


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--recording", default=None,
                        help="a frames-* directory; default is the newest debug log")
    parser.add_argument("--floors", default=DEFAULT_FLOORS,
                        help="comma-separated min_signal floors to sweep")
    parser.add_argument("--live-floor", type=float, default=25.0,
                        help="the floor the live window is assumed to run at, "
                             "for the contrast call-out (default 25)")
    args = parser.parse_args()

    rec_dir = args.recording or latest_recording(os.path.join(REPO, "debug_logs"))
    floors = [float(f) for f in args.floors.split(",") if f.strip()]

    import all3dscan_engine as engine  # compiled; imported on use like the GUI

    views, width, height = load_views(rec_dir)
    slots = sorted(views)
    if len(slots) < 2:
        raise SystemExit("%s carries %d camera slot(s); line stereo needs two "
                         "(the two IR cameras of one period)" % (rec_dir, len(slots)))
    view_a, view_b = views[slots[0]], views[slots[1]]
    bg, noise = background_and_noise(view_a)

    print("recording : %s" % rec_dir)
    print("geometry  : %dx%d, camera slots %s" % (width, height, slots))
    print("          : view[%d] mean %.1f max %.0f | view[%d] mean %.1f max %.0f"
          % (slots[0], view_a.mean(), view_a.max(),
             slots[1], view_b.mean(), view_b.max()))
    print("background: median %.1f, noise sigma %.2f" % (bg, noise))
    print()

    header = ("floor", "trkA", "trkB", "axis", "stL", "stR", "cover", "pts", "dimA")
    print("%6s %5s %5s %-9s %4s %4s %6s %5s %5s" % header)
    print("-" * len("%6s %5s %5s %-9s %4s %4s %6s %5s %5s" % header))

    results = []
    for floor in floors:
        tracks_a, axis_a = trace_view(engine, view_a, floor)
        tracks_b, _ = trace_view(engine, view_b, floor)
        stereo = stereo_best(engine, view_a, view_b, floor)
        dim_a = sum(1 for t in tracks_a if t["peak"] < DIM_PEAK)
        coverage = stereo.get("coverage", 0.0)
        points = len(stereo.get("points", []))
        row = (floor, len(tracks_a), len(tracks_b), axis_a,
               stereo.get("tracks_left", 0), stereo.get("tracks_right", 0),
               coverage, points, dim_a)
        results.append({"floor": floor, "row": row, "tracks_a": tracks_a,
                        "coverage": coverage, "points": points, "axis": axis_a})
        print("%6.0f %5d %5d %-9s %4d %4d %6.2f %5d %5d" % row)

    print()
    print("trkA/trkB = lines traced in each camera; stL/stR = tracks handed to the")
    print("matcher; cover = fraction of left tracks that landed on a right track;")
    print("pts = triangulated points; dimA = view-A tracks peaking under %d." % DIM_PEAK)
    print()

    # Where the floor actually pays.  Only rows that kept the vertical axis are
    # candidates: below the flip the tracer is following background texture, and
    # a coverage number read off that is not about lines at all.
    vertical = [r for r in results if r["axis"] == "vertical"]
    pool = vertical or results
    best_cover = max(pool, key=lambda r: r["coverage"])
    best_points = max(pool, key=lambda r: r["points"])
    live = next((r for r in results if abs(r["floor"] - args.live_floor) < 1e-6), None)
    flipped = [r["floor"] for r in results if r["axis"] != "vertical"]
    print("best coverage : floor %.0f -> %.2f (%d points)" % (best_cover["floor"], best_cover["coverage"], best_cover["points"]))
    print("best points   : floor %.0f -> %d points (coverage %.2f)" % (best_points["floor"], best_points["points"], best_points["coverage"]))
    if live is not None:
        print("live floor %.0f -> coverage %.2f, %d points" % (live["floor"], live["coverage"], live["points"]))
    if flipped:
        print("note: at floor(s) %s the axis detection flipped to horizontal and the" % ", ".join("%.0f" % f for f in flipped))
        print("      sweep is following background texture, not lines - ignore those rows.")
    print()

    # The call-out: at the live floor, how significant are the dim tracks that
    # did survive?  A peak many sigma over the background is *locally*
    # significant - the quantity a local gate would compare against.
    if live is not None:
        dim = sorted((t for t in live["tracks_a"] if t["peak"] < DIM_PEAK),
                     key=lambda t: t["peak"])
        print("At the live floor (%.0f), the %d dim view-A tracks that survived:" % (live["floor"], len(dim)))
        if not dim:
            print("  none under %d - the dark-surface lines are not traced here at all." % DIM_PEAK)
        for track in dim:
            peak = track["peak"]
            sigma_ratio = (peak - bg) / noise if noise > 0 else float("inf")
            print("  id=%-3s peak=%5.0f  contrast over bg=%5.0f (%5.1f sigma)  arc=%5.0f"
                  % (track["id"], peak, peak - bg, sigma_ratio, track["arc"]))
        print()
        print("Read together: dim tracks that are many sigma over the background are")
        print("present and locally significant, so a low coverage is the match (or the")
        print("global floor) dropping them, not the lines being absent.  A local-contrast")
        print("gate - comparing each line to its own neighbourhood instead of one constant")
        print("- is the change that speaks to both.")


if __name__ == "__main__":
    main()