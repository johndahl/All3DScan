#!/usr/bin/env python3
"""Per-track match status at the live floor: which lines fail, and are they the dark ones?

`pika_line_stereo` already returns `per_track` (samples / matched /
rejected_gap / unmatched / median_depth per left track) and per-point
`track_id` + `column`, but neither carries a track's brightness.  This
probe traces the left view on its own to recover each track's peak, then
ties each traced track to its stereo outcome by column, so the question
"does matching fail specifically on the dark-surface lines, or evenly?"
gets a direct answer instead of an aggregate coverage number.
"""
import json, os, sys
import numpy as np

REPO = "/home/john/creality_scanner_native"
sys.path.insert(0, REPO)
import all3dscan_engine as engine

REC = sys.argv[1] if len(sys.argv) > 1 else \
    REPO + "/debug_logs/live-2026-12-09-193014/frames-01-193014"
FLOOR = float(sys.argv[2]) if len(sys.argv) > 2 else 25.0
DEDUP = 10.0  # the matcher's track_dedup_px default; column-match tolerance

man = json.load(open(os.path.join(REC, "manifest.json")))
neg = man["negotiated"]; W = neg["width"]; H = neg["height"]; fb = neg["frame_bytes"]
raw = np.fromfile(os.path.join(REC, "frames.raw"), np.uint8)
by = {}
for i, e in enumerate(man["frames"]):
    off = e.get("offset", i * fb)
    fr = raw[off:off + W * H].reshape(H, W)
    s = e.get("exposure_slot")
    if s is None:
        recs = (e.get("metadata") or {}).get("records") or []
        s = int((recs[0].get("fields") or [0] * 5)[4]) & 1 if recs else i % 2
    by.setdefault(int(s), []).append(fr.astype(np.float64))
slots = sorted(by)
view_a = np.mean(by[slots[0]], axis=0)
view_b = np.mean(by[slots[1]], axis=0)
ua = np.clip(view_a, 0, 255).astype(np.uint8)
ub = np.clip(view_b, 0, 255).astype(np.uint8)

# Stereo, both orderings, keep the higher coverage (as the live path does).
# Remember which view won the "left" seat: the points' columns and the
# per_track rows are in THAT view's frame, so the correlation trace below
# has to use the same one.
best = None
best_left = None
for left_view, right_view in ((view_a, view_b), (view_b, view_a)):
    r = engine.pika_line_stereo(np.clip(left_view, 0, 255).astype(np.uint8),
                                np.clip(right_view, 0, 255).astype(np.uint8),
                                min_signal=FLOOR)
    if best is None or r["coverage"] > best["coverage"]:
        best = r
        best_left = left_view
stereo = best
print("floor %.0f  track_assignment=%s  median_depth=%s  coverage=%.2f"
      % (FLOOR, stereo["track_assignment"], stereo["median_depth_mm"], stereo["coverage"]))
print("tracks_left=%d tracks_right=%d  per_track entries=%d"
      % (stereo["tracks_left"], stereo["tracks_right"], len(stereo["per_track"])))

# Trace the winning left view with the matcher's own settings so the track
# sets align.
tracks, axis = engine.pika_trace_curves(best_left, min_signal=FLOOR, min_length=24.0)
print("left-view axis=%s, traced %d tracks (min_length=24)" % (axis, len(tracks)))

# Matched tracks: group points by track_id -> mean column + matched count.
matched_col = {}
for p in stereo["points"]:
    matched_col.setdefault(p["track_id"], []).append(p["column"])
matched_col = {t: float(np.mean(cs)) for t, cs in matched_col.items()}
per_track = {t["track"]: t for t in stereo["per_track"]}

def track_col(tr):
    pts = tr["points"]
    if not pts:
        return float("nan")
    if axis == "vertical":
        return float(np.mean([p[1] for p in pts]))
    return float(np.mean([p[0] for p in pts]))

print("\n%-4s %7s %9s %8s   %-22s %s" %
      ("id", "peak", "col", "arc", "stereo outcome", "matched/samples depth"))
print("-" * 88)
rows = []
for tr in sorted(tracks, key=lambda t: track_col(t)):
    c = track_col(tr)
    # nearest matched stereo track within the dedup window
    hit = None
    if matched_col:
        tid = min(matched_col, key=lambda t: abs(matched_col[t] - c))
        if abs(matched_col[tid] - c) <= DEDUP:
            hit = tid
    if hit is not None:
        pt = per_track.get(hit, {})
        outcome = "MATCHED (track %d)" % hit
        detail = "%d/%d  d=%s" % (pt.get("matched", 0), pt.get("samples", 0),
                                   ("%.0f" % pt["median_depth_mm"]) if pt.get("median_depth_mm") else "-")
    else:
        outcome = "unmatched"
        detail = ""
    rows.append((tr["peak"], outcome.startswith("MATCHED")))
    print("%-4d %7.0f %9.0f %8.0f   %-22s %s" %
          (tr["id"], tr["peak"], c, tr["arc"], outcome, detail))

print("\n--- the question ---")
dim = [(p, m) for p, m in rows if p < 80]
bright = [(p, m) for p, m in rows if p >= 80]
print("dim tracks (peak<80): %d traced, %d matched" % (len(dim), sum(1 for _, m in dim if m)))
print("bright tracks (>=80): %d traced, %d matched" % (len(bright), sum(1 for _, m in bright if m)))
# Also: stereo per_track tracks that matched nothing at all.
dead = [t for t in stereo["per_track"] if t["matched"] == 0]
print("stereo left tracks with ZERO matched samples: %d of %d" % (len(dead), len(stereo["per_track"])))
for t in dead:
    print("   track %d: samples=%d unmatched=%d rejected_gap=%d" %
          (t["track"], t["samples"], t["unmatched"], t["rejected_gap"]))