#!/usr/bin/env python3
"""Re-verify the SHIPPED StereoTemporalGate (gui_python/pika_preview.py)
against the real flip log, to confirm it reproduces the probe's validated
numbers (eps_d=10, eps_col=15, window=5 -> 93.5% desk suppression, 0% box
harm, 1/47 dip jobs left). The probe used its own inline gate; this runs the
code that actually ships, so a drift between the two would show up here.

Each logged line becomes one synthetic point (identity, mean column, mean
depth). The gate groups points by identity and judges on the group's mean, so
a single point per line is judged exactly as the real per-line mean would be.

Ground truth is the absolute depth layering, never the gate's own output:
  box  206-230 mm -> real scene, must be KEPT
  desk 170-195 mm -> flip artefact,  must be DROPPED
  else             -> reported, not scored
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "gui_python"))
import pika_preview as pp  # noqa: E402  (the shipped gate)

LOG = ROOT / "debug_logs/live-2026-12-09-094514/log.jsonl"
BOX_LO, BOX_HI = 206.0, 230.0
DESK_LO, DESK_HI = 170.0, 195.0


def load_jobs(floor):
    recs = [json.loads(line) for line in open(LOG)]
    res = [r for r in recs if r.get("event") == "result" and r.get("lines")]
    res.sort(key=lambda r: r.get("ts", 0))
    jobs = []
    for r in res:
        if r.get("stereo_floor") != floor:
            continue
        pts = [{"identity": line.get("identity"),
                "column": float(line["column"]),
                "depth_mm": float(line["depth_mm"])}
               for line in r["lines"]
               if line.get("column") is not None
               and line.get("depth_mm") is not None]
        if pts:
            jobs.append(pts)
    return jobs


def classify(depth):
    if DESK_LO <= depth <= DESK_HI:
        return "desk"
    if BOX_LO <= depth <= BOX_HI:
        return "box"
    return "other"


def main():
    floor = float(sys.argv[1]) if len(sys.argv) > 1 else 25.0
    jobs = load_jobs(floor)
    n = sum(len(j) for j in jobs)
    kinds = {}
    for job in jobs:
        for p in job:
            kinds[classify(p["depth_mm"])] = kinds.get(classify(p["depth_mm"]), 0) + 1
    print(f"floor {floor:.0f}: {len(jobs)} jobs, {n} line readings, layers {kinds}")

    gate = pp.StereoTemporalGate(max_jump_mm=10.0, max_column_px=15.0, window=5)
    tp = fp = desk_n = box_n = other_n = other_drop = 0
    dip_jobs_left = 0
    for job in jobs:
        kept, _dropped = gate.filter(job)
        kept_idents = {p["identity"] for p in kept}
        job_still_has_desk = False
        for p in job:
            kind = classify(p["depth_mm"])
            is_kept = p["identity"] in kept_idents
            if kind == "desk":
                desk_n += 1
                if is_kept:
                    job_still_has_desk = True
                else:
                    tp += 1
            elif kind == "box":
                box_n += 1
                if not is_kept:
                    fp += 1
            else:
                other_n += 1
                if not is_kept:
                    other_drop += 1
        if job_still_has_desk:
            dip_jobs_left += 1

    supp = tp / desk_n * 100 if desk_n else float("nan")
    harm = fp / box_n * 100 if box_n else float("nan")
    print(f"  SHIPPED gate (d=10 c=15 w=5):")
    print(f"    desk  {tp:>3}/{desk_n:<3} suppressed ({supp:5.1f}%)")
    print(f"    box   FP {fp:>2}/{box_n:<3} ({harm:4.1f}%)")
    print(f"    other dropped {other_drop}/{other_n}")
    print(f"    jobs still containing a desk point after gating: "
          f"{dip_jobs_left}/{len(jobs)}")


if __name__ == "__main__":
    main()