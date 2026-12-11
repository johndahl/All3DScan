#!/usr/bin/env python3
"""What floor does each scene want, and which scene statistic predicts it?

The live line-stereo floor is a single constant (`AUTOSTART_PIKA_FLOOR`, or
the operator's spinbox).  Measured 2026-12-09 on the dark-target session
`live-2026-12-09-193014`, the constant is wrong in both directions: the
response is non-monotonic (floor 25 coverage 0.52, floor 20 0.68, floor 30
0.85 on frames-01) because `min_signal` is not a pure gate in the ridge
tracer - it is also the follower's break threshold and it scales the normal
search width (`normal_width` in engine_rust/src/pika_tracer.rs), so changing
it changes the follower's geometry, not just what it admits.  A constant
floor cannot track that; the floor should come from the scene.

This study measures, per recording:

  * the scene statistics a per-scene floor could be built from - background
    median, robust noise sigma (the audit's estimator), high percentiles,
    and local contrast (std of the image minus its 5x5 box mean, the
    projector-on discriminator the protocol notes recommend);
  * the coverage/points curve over a floor sweep, exactly as the live path
    runs it (both orderings, best kept);
  * the floor the curve actually wants.

With those two tables side by side, the estimator in gui_python/pika_floor.py
can be fitted to data instead of guessed.  The study changes nothing and
reconstructs nothing on hardware; it replays recordings.

    .venv/bin/python tools/pika_floor_study.py
    .venv/bin/python tools/pika_floor_study.py --session debug_logs/live-2026-12-09-193014
    .venv/bin/python tools/pika_floor_study.py --floors 20,25,30,35,40
"""

import argparse
import glob
import os
import sys

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (REPO, os.path.join(REPO, "tools")):
    if path not in sys.path:
        sys.path.insert(0, path)

# Reuse the audit's loaders and stereo runner so the numbers here are the
# same currency as the audit's table, not a second implementation.
from pika_dark_line_audit import background_and_noise, load_views, stereo_best

DEFAULT_SESSION = "debug_logs/live-2026-12-09-193014"
DEFAULT_FLOORS = "20,25,30,35,40"


def box_mean(img, k=5):
    """The k x k box mean of `img`, edge-padded, via an integral image.

    Local contrast - the image minus its box mean - is the discriminator the
    protocol notes recommend for "is the projector on", and it is what a
    *local* gate would compare a line against.  No scipy in the venv, so the
    integral image is done by hand; a constant image must read back exactly
    constant or the window arithmetic is wrong.
    """
    pad = k // 2
    p = np.pad(np.asarray(img, dtype=np.float64), pad, mode="edge")
    ii = np.cumsum(np.cumsum(p, axis=0), axis=1)
    ii = np.pad(ii, ((1, 0), (1, 0)))  # ii[i, j] = sum of p[0:i, 0:j]
    h, w = img.shape
    window = (ii[k:k + h, k:k + w] - ii[0:h, k:k + w]
              - ii[k:k + h, 0:w] + ii[0:h, 0:w])
    return window / float(k * k)


def _selfcheck_box_mean():
    """The window arithmetic must be exact on images whose mean is known.

    A constant image reads back constant (edge padding changes nothing), and
    an impulse reads back as 1/k^2 in a k x k patch - if either fails the
    index arithmetic is wrong and every contrast number downstream is junk.
    """
    const = np.full((9, 11), 7.5)
    if not np.allclose(box_mean(const), 7.5):
        raise AssertionError("box_mean is not constant-preserving")
    impulse = np.zeros((9, 11))
    impulse[4, 5] = 1.0
    patch = box_mean(impulse)
    if not np.isclose(patch[4, 5], 1.0 / 25.0) or patch.sum() != 1.0:
        raise AssertionError("box_mean impulse response is wrong")


def scene_stats(view):
    """The statistics a per-scene floor could be fitted from."""
    flat = view.ravel()
    bg, sigma = background_and_noise(view)
    return {
        "mean": float(view.mean()),
        "bg": bg,
        "sigma": sigma,
        "p99": float(np.percentile(flat, 99)),
        "p999": float(np.percentile(flat, 99.9)),
        "max": float(flat.max()),
        "contrast": float((view - box_mean(view)).std()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--session", default=DEFAULT_SESSION,
                        help="a debug-log session directory to study")
    parser.add_argument("--recording", action="append", default=None,
                        help="specific frames-* directory (repeatable); "
                             "default is every recording in --session")
    parser.add_argument("--floors", default=DEFAULT_FLOORS,
                        help="comma-separated floors to sweep")
    args = parser.parse_args()

    if args.recording:
        recordings = list(args.recording)
    else:
        recordings = sorted(glob.glob(os.path.join(REPO, args.session, "frames-*")))
    if not recordings:
        raise SystemExit("no recordings found under %s" % args.session)
    floors = [float(f) for f in args.floors.split(",") if f.strip()]

    import all3dscan_engine as engine

    for rec in recordings:
        views, width, height = load_views(rec)
        slots = sorted(views)
        if len(slots) < 2:
            print("%s: only %d camera slot(s), skipping" % (rec, len(slots)))
            continue
        view_a, view_b = views[slots[0]], views[slots[1]]
        stats_a = scene_stats(view_a)
        stats_b = scene_stats(view_b)
        name = os.path.basename(rec)
        print("== %s (%dx%d)" % (name, width, height))
        for tag, stats in (("A(slot%d)" % slots[0], stats_a),
                           ("B(slot%d)" % slots[1], stats_b)):
            print("   %-9s mean %6.1f bg %5.1f sigma %5.2f p99 %6.1f "
                  "p99.9 %6.1f max %3.0f contrast %5.2f"
                  % (tag, stats["mean"], stats["bg"], stats["sigma"],
                     stats["p99"], stats["p999"], stats["max"], stats["contrast"]))

        print("   %6s %6s %6s %5s %5s" % ("floor", "cover", "pts", "stL", "stR"))
        curve = []
        for floor in floors:
            best = stereo_best(engine, view_a, view_b, floor)
            coverage = best.get("coverage", 0.0)
            points = len(best.get("points", []))
            curve.append((floor, coverage, points))
            print("   %6.0f %6.2f %6d %5d %5d"
                  % (floor, coverage, points,
                     best.get("tracks_left", 0), best.get("tracks_right", 0)))
        best_floor, best_cover, best_points = max(curve, key=lambda r: (r[1], r[2]))
        live = next((r for r in curve if abs(r[0] - 25.0) < 1e-6), None)
        if live is not None:
            print("   wants floor %.0f (cover %.2f, %d pts); live 25 gives "
                  "cover %.2f, %d pts" % (best_floor, best_cover, best_points,
                                           live[1], live[2]))
        print()


if __name__ == "__main__":
    main()