#!/usr/bin/env python3
"""Validate a temporal-consistency gate for line-stereo against the real
logged dip/stable sequence (debug_logs/live-2026-12-09-094514).

The artifact (Observed): 7 fan lines at columns ~500/594/683/771/857/944/1034.
In stable jobs every line sits at 211-225 mm (the box). In "dip" jobs the
middle lines jump to 178-188 mm (the desk ~35 mm nearer) while their image
columns stay within a few px. col500 and one edge line never flip.

The gate's premise: a line whose column has not moved should not have moved in
depth. It tracks each physical line by column, keeps a short window of recent
*accepted* depths, and drops any reading that jumps more than eps_d from the
window median.

Ground truth is the absolute depth layering, NOT the gate's own logic:
  box layer 206-230 mm  -> "stable", must be KEPT
  desk layer 170-195 mm -> "flip artifact", must be DROPPED
  anything else          -> "other" (stray/mis-trace), reported, not scored

Metrics per parameter combo:
  artifact suppression = dropped desk-layer readings / all desk-layer readings
  stable harm (FP)     = dropped box-layer readings / all box-layer readings
"""
import json
import sys
from collections import deque
from statistics import median

LOG = "debug_logs/live-2026-12-09-094514/log.jsonl"

BOX_LO, BOX_HI = 206.0, 230.0
DESK_LO, DESK_HI = 170.0, 195.0


def load_jobs(floor):
    recs = [json.loads(l) for l in open(LOG)]
    res = [r for r in recs if r.get("event") == "result" and r.get("lines")]
    res.sort(key=lambda r: r.get("ts", 0))
    jobs = []
    for r in res:
        if r.get("stereo_floor") != floor:
            continue
        lines = [(float(l["column"]), float(l["depth_mm"]))
                 for l in r["lines"]
                 if l.get("column") is not None and l.get("depth_mm") is not None]
        if lines:
            jobs.append(lines)
    return jobs


def classify(depth):
    if DESK_LO <= depth <= DESK_HI:
        return "desk"
    if BOX_LO <= depth <= BOX_HI:
        return "box"
    return "other"


def run_gate(jobs, eps_d, eps_col, window):
    """Stateful windowed-median gate. Returns per-job list of (col, depth, kept)."""
    tracked = []  # {"col": float, "depths": deque}
    out = []
    for job in jobs:
        jr = []
        for col, depth in job:
            best, best_d = None, eps_col
            for t in tracked:
                d = abs(t["col"] - col)
                if d <= best_d:
                    best, best_d = t, d
            if best is None:
                tracked.append({"col": col, "depths": deque([depth], maxlen=window)})
                jr.append((col, depth, True))
                continue
            depths = best["depths"]
            if len(depths) < window:
                kept = True  # seeding: window not yet full, accept to build history
            else:
                kept = abs(depth - median(depths)) <= eps_d
            if kept:
                depths.append(depth)
                best["col"] = col
            jr.append((col, depth, kept))
        out.append(jr)
    return out


def score(jobs, gated, label):
    tp = fp = desk_n = box_n = other_n = other_drop = 0
    latch = 0  # box readings dropped after a desk reading on the same line
    for job, gjob in zip(jobs, gated):
        for (col, depth), (_, _, kept) in zip(job, gjob):
            kind = classify(depth)
            if kind == "desk":
                desk_n += 1
                if not kept:
                    tp += 1
            elif kind == "box":
                box_n += 1
                if not kept:
                    fp += 1
            else:
                other_n += 1
                if not kept:
                    other_drop += 1
    supp = (tp / desk_n * 100) if desk_n else float("nan")
    harm = (fp / box_n * 100) if box_n else float("nan")
    print(f"  {label:<34} desk {tp:>3}/{desk_n:<3} suppressed ({supp:5.1f}%)   "
          f"box FP {fp:>2}/{box_n:<3} ({harm:4.1f}%)   other dropped {other_drop}/{other_n}")
    return supp, harm


def main():
    floor = float(sys.argv[1]) if len(sys.argv) > 1 else 25.0
    jobs = load_jobs(floor)
    print(f"floor {floor:.0f}: {len(jobs)} jobs, "
          f"{sum(len(j) for j in jobs)} line readings")
    kinds = {}
    for job in jobs:
        for _, d in job:
            kinds[classify(d)] = kinds.get(classify(d), 0) + 1
    print("layer counts:", kinds)
    print()
    print("Sweep (eps_d, eps_col, window):")
    best = None
    for eps_d in (8.0, 10.0, 12.0, 15.0):
        for eps_col in (10.0, 15.0, 20.0):
            for window in (3, 5, 7):
                gated = run_gate(jobs, eps_d, eps_col, window)
                supp, harm = score(jobs, gated, f"d={eps_d:.0f} c={eps_col:.0f} w={window}")
                # rank: maximise suppression, then minimise harm
                rank = (round(supp, 1), -round(harm, 1))
                if best is None or rank > best[0]:
                    best = (rank, eps_d, eps_col, window, supp, harm)
    print()
    print(f"BEST: eps_d={best[1]} eps_col={best[2]} window={best[3]} "
          f"-> suppression {best[4]:.1f}%, stable harm {best[5]:.1f}%")


if __name__ == "__main__":
    main()