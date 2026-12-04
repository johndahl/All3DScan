#!/usr/bin/env python3
"""Step 10 probe: can each traced track be identified against the
calibration at its OWN depth, and are the wrong-line hypotheses
separable from the right one?

For every (track, calibration-line) pair: fit the per-point inverse
depth = c1 / (across - shape(along)), take the median as that track's
depth under that hypothesis, and measure the residual (max |across -
(c1/median + shape(along))|) the hypothesis leaves. The true identity
should sit inside the supported range with a residual of a few px;
spacing-offset aliases should either fall outside the range or leave
a residual that grows along the track (the fan is not parallel, so
the alias's implied depth drifts along the track's own length).

Usage: track_identity_probe.py <capture> <calibration.json> [--trace-out DIR]
"""
import json
import sys
import statistics
import numpy as np

sys.path.insert(0, "tools")
sys.path.insert(0, "gui_python")

import pika_scene  # noqa: E402
import pika_depth as depth  # noqa: E402


def shape_at(fit, along):
    t = (along - fit["along_centre"]) / fit["along_scale"]
    total = fit["coefficients"][0]
    for power, c in enumerate(fit["coefficients"][2:], start=1):
        total += c * t ** power
    return total


def probe(summary, calibration):
    lines = calibration["lines"]
    limits = depth.supported_range(calibration)
    low, high = limits if limits else (0, 1e9)
    rows = []
    for track in summary["tracks"]:
        points = track.get("points") or track.get("rows") or []
        tid = track["id"]
        best = []
        for line in lines:
            depths = []
            for along, across in points:
                denom = across - shape_at(line, along)
                if abs(denom) < 1e-9:
                    continue
                d = line["coefficients"][1] / denom
                if d > 0:
                    depths.append(d)
            if len(depths) < max(8, len(points) // 3):
                continue
            med = statistics.median(depths)
            resid = [abs(across - (line["coefficients"][1] / med + shape_at(line, al)))
                     for al, across in points]
            max_r = max(resid)
            med_r = statistics.median(resid)
            spread = (max(depths) - min(depths))
            best.append((max_r, med_r, med, spread, line["identity"], len(depths)))
        best.sort()
        span = [p[0] for p in points]
        print(f"track {tid}: points {len(points)}, along {min(span):.0f}-{max(span):.0f}")
        for max_r, med_r, med, spread, ident, n in best[:4]:
            gate = []
            if not (low <= med <= high):
                gate.append("depth-out-of-range")
            if spread > 30:
                gate.append(f"depth-drift-along-track")
            print(f"    {ident:>7}: depth {med:7.1f} med_res {med_r:5.1f} "
                  f"max_res {max_r:6.1f} spread {spread:7.1f} n {n}"
                  + (" <- " + ",".join(gate) if gate else ""))
    return rows


def main():
    capture = sys.argv[1]
    cal_path = sys.argv[2]
    control = None
    if '--control' in sys.argv:
        control = pika_scene.load_recording(sys.argv[sys.argv.index('--control') + 1])
    calibration = json.load(open(cal_path))
    recording = pika_scene.load_recording(capture)
    summary = pika_scene.analyze(recording, control=control, tracer='curves')
    print(f"{capture}: {len(summary['tracks'])} tracks, "
          f"{len(calibration['lines'])} calibration lines, "
          f"range {depth.supported_range(calibration)}")
    probe(summary, calibration)


if __name__ == "__main__":
    main()
