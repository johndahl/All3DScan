#!/usr/bin/env python3
"""raw vs 3x3-median front end across sessions, in the live path's currency.

Per session, mirroring how the live system behaves:
  1. frames-01 sets the session floor: pika_floor.choose_floor on the raw
     views, and separately on the med3 views (the median keeps absolute
     levels, but not the floor statistics).
  2. every recording runs at its variant's session floor, both orderings,
     best coverage kept - each run bounded so a hang costs one recording,
     not the sweep.

Reports coverage / points / good tracks (matched > 50%) per recording and
a per-session win/loss tally.
"""
import glob
import os
import sys

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (REPO, os.path.join(REPO, "tools"), os.path.join(REPO, "gui_python")):
    if path not in sys.path:
        sys.path.insert(0, path)

import all3dscan_engine as engine
from pika_dark_line_audit import load_views
import pika_floor as pf

SESSIONS = [
    "live-2026-12-09-193014",  # dark-box bench (study: optimum 30)
    "live-2026-12-09-134025",
    "live-2026-12-09-234635",  # biggest session, 30 recordings
    "live-2026-12-10-073216",  # box/mat bench (this week's diagnosis)
    "live-2026-12-10-082550",
    "live-2026-12-08-223342",  # box scene (study: optimum 30)
    "live-2026-12-06-225719",  # dim session family (study: optimum ~20-33)
    "live-2026-12-05-202821",
]


def med3(img):
    p = np.pad(img, 1, mode="edge")
    win = np.lib.stride_tricks.sliding_window_view(p, (3, 3))
    return np.median(win, axis=(2, 3)).astype(np.uint8)


def pair_run(a, b, floor):
    """Both orderings at one floor, best coverage kept, hang-bounded."""
    best = None
    for l, r in ((a, b), (b, a)):
        try:
            res = pf._run_bounded(
                lambda L, R, f: engine.pika_line_stereo(L, R, min_signal=f),
                l, r, floor, pf.MATCH_TIMEOUT_S)
        except (OSError, ValueError, TimeoutError):
            continue
        if best is None or res["coverage"] > best["coverage"]:
            best = res
    return best


def stats(res):
    good = sum(1 for t in res["per_track"]
               if t["matched"] / max(t["samples"], 1) > 0.5)
    return res["coverage"], len(res["points"]), good, len(res["per_track"])


tot = {"raw_wins": 0, "med_wins": 0, "ties": 0, "refused": 0}
for s in SESSIONS:
    recs = sorted(glob.glob(f"{REPO}/debug_logs/{s}/frames-*"))
    if not recs:
        continue
    views01 = load_views(recs[0])
    slots = views01[0]
    a0, b0 = slots[0], slots[1]

    floors = {}
    for name, prep in (("raw", lambda v: v.astype(np.uint8)),
                       ("med3", med3)):
        a, b = prep(a0), prep(b0)
        floor, _, _ = pf.choose_floor(
            lambda l, r, f: pair_run(l, r, f), a, b)
        floors[name] = floor
    print(f"\n=== {s} ({len(recs)} recordings) floors: raw={floors['raw']} med3={floors['med3']}")
    print(f"{'rec':4} | {'raw cov/pts/good':>22} | {'med3 cov/pts/good':>22} | verdict")
    wins = {"raw": 0, "med3": 0, "tie": 0}
    for rec in recs:
        key = rec.split("/")[-1].split("-")[1]
        slots, _w, _h = load_views(rec)
        row = {}
        for name, prep in (("raw", lambda v: v.astype(np.uint8)),
                           ("med3", med3)):
            fl = floors[name]
            res = pair_run(prep(slots[0]), prep(slots[1]), fl) if fl else None
            row[name] = res
        def cell(name):
            res = row[name]
            if res is None:
                return "refused".rjust(22)
            c, p, g, n = stats(res)
            return f"{c:5.2f} {p:5d} {g:2d}/{n:<2d}".rjust(22)
        # verdict by (coverage, good): coverage first, good tracks as the
        # line-count currency, both pre-registered by earlier work
        rv, mv = row["raw"], row["med3"]
        if rv is None or mv is None:
            verdict = "refused"
            tot["refused"] += 1
        else:
            rk = (rv["coverage"], stats(rv)[2])
            mk = (mv["coverage"], stats(mv)[2])
            if mk > rk:
                verdict = "med3"
                wins["med3"] += 1
                tot["med_wins"] += 1
            elif rk > mk:
                verdict = "raw"
                wins["raw"] += 1
                tot["raw_wins"] += 1
            else:
                verdict = "tie"
                wins["tie"] += 1
                tot["ties"] += 1
        print(f"{key:4} | {cell('raw')} | {cell('med3')} | {verdict}")
    print(f"session tally: raw {wins['raw']}, med3 {wins['med3']}, tie {wins['tie']}")

print("\n=== TOTAL:", tot)