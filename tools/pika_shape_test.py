#!/usr/bin/env python3
"""BENCH-07: a shaped target the pipeline can be scored against.

Step 5 of the plan needs captures of a KNOWN, NON-FLAT shape to decide the
tracer default (band vs curves). A flat wall cannot make that decision: both
tracers agree there. This driver captures (or reuses) a recording of a shape
whose dimensions are known independently, runs both tracers over the SAME
frames, reconstructs both into millimetres, and scores each against the
shape: a sphere's fitted radius must match its diameter, and the distance
from the scanner to the nearest pole must match the operator's tape.

Two modes:

  capture (hardware):
    tools/pika_shape_test.py --capture DIR --exposure N
      drives pika_session.py: dark control, then line-mode-0 lit frames

  analyze (no hardware, any recording):
    tools/pika_shape_test.py --analyze DIR --calibration CAL.json
      --shape sphere --sphere-diameter-mm 40 --front-mm 175
      --shape cylinder --cylinder-diameter-mm 50 --front-mm 175
      --shape step --step-height-mm 30

  The verdict separates the stages on purpose. A target can fail because
  the detector never saw it, because the tracer never followed it, or
  because the reconstruction refused it; the report says which.

Tolerances, fixed BEFORE any reading (step 11, 2026-12-05):

  sphere/cylinder: a cluster EXISTS when >= 30 points sit within 0.5 mm
    of the fitted surface; the radius must match the known diameter to
    within max(1.5 mm, 10% of the radius). 10% because the lateral
    scale has never been audited (BENCH-01 dropped) - this is the
    scale-tolerant check the plan asks for, a shape verdict not a
    metrology verdict.
  sphere front pole: c_z - R within 10 mm of the tape, the same
    tolerance the m4 depth calibration was validated at.
  cylinder: stood vertical on purpose (axis ~ the image's vertical), so
    the circle fit runs in the horizontal (x, z) plane and the axis is
    read from the extent of y_mm.
  step: two depth clusters of >= 50 points each, their medians apart by
    the known step height within max(5 mm, 3% of the near depth) - the
    faces' parallelism is the operator's, not the scanner's - and at
    most 2% of the cloud strictly between the planes (that band is
    where an interpolating tracer would fabricate points; step 9's
    breakpoint policy forbids samples in a gap, and this gate checks
    the FORBIDDEN thing did not appear rather than counting good ones).

See docs/PIKA_BENCH_PROTOCOL.md BENCH-07 for the physical procedure.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PYTHON = sys.executable


def run(cmd):
    print('$ ' + ' '.join(cmd), flush=True)
    return subprocess.run(cmd, capture_output=True, text=True)


def capture(out_dir: str, exposure: int, frames: int, skip: int, fps: int) -> bool:
    """Control (dark) then lit frames, via the session tool."""
    for args in (
        ['tools/pika_session.py', '--out', os.path.join(out_dir, 'ball-control'),
         '--capture', str(frames), '--skip', str(skip), '--fps', str(fps)],
        ['tools/pika_session.py', '--out', os.path.join(out_dir, 'ball-lit'),
         '--lit', 'line-mode-0', '--exposure', str(exposure),
         '--capture', str(frames), '--skip', str(skip), '--fps', str(fps)],
    ):
        r = run([PYTHON] + args)
        if r.returncode != 0:
            print(r.stdout, r.stderr)
            return False
    return True


def scene(rec_dir: str, tracer: str, control: str, json_out: str) -> bool:
    r = run([PYTHON, 'tools/pika_scene.py', rec_dir, '--tracer', tracer,
             '--control', control, '--json'])
    try:
        s = json.loads(r.stdout)
        with open(json_out, 'w') as fh:
            fh.write(r.stdout)
    except Exception:
        print(r.stdout[-800:], r.stderr[-800:])
        return False
    print('  %s: %d tracks from %d lines/obs, fan pitch %s' % (
        tracer, len(s.get('tracks', [])),
        (s.get('lines_per_observation') or [None])[0],
        round(s['fan_phases'][0]['spacing'], 2) if s.get('fan_phases') else None))
    return True


def reconstruct(scene_json: str, calibration: str, out_dir: str) -> dict | None:
    r = run([PYTHON, 'tools/pika_depth.py', scene_json,
             '--calibration', calibration, '--out', out_dir])
    report = os.path.join(out_dir, 'depth_report.json')
    if os.path.exists(report):
        return json.load(open(report))
    print(r.stdout[-800:], r.stderr[-800:])
    return None


def load_points(csv_path):
    """XYZ out of the reconstructed cloud, and what is missing.

    A calibration without intrinsics writes empty x_mm/y_mm: that is
    the stage answer to "why is there no shape" - depth was measured,
    XYZ was never computed - and it must not read as "no cluster".
    """
    import numpy as np
    d = np.genfromtxt(csv_path, delimiter=',', names=True)
    if len(d) == 0:
        return None, 'no points at all'
    try:
        P = np.column_stack([d['x_mm'], d['y_mm'], d['z_mm']])
    except (KeyError, ValueError):
        return None, 'no x_mm/y_mm columns'
    if not np.isfinite(P).all():
        return None, ('points carry no XYZ: the calibration has no '
                      'intrinsics (depth only)')
    return P, None


def _kasa_sphere(Q):
    import numpy as np
    A = np.c_[2 * Q, np.ones(len(Q))]
    sol, *_ = np.linalg.lstsq(A, (Q * Q).sum(1), rcond=None)
    c = sol[:3]
    return c, float(np.sqrt(max(sol[3] + c @ c, 0.0)))


def _kasa_circle(Q):
    import numpy as np
    A = np.c_[2 * Q, np.ones(len(Q))]
    sol, *_ = np.linalg.lstsq(A, (Q * Q).sum(1), rcond=None)
    c = sol[:2]
    return c, float(np.sqrt(max(sol[2] + c @ c, 0.0)))


def fit_sphere(P, diameter_mm, front_mm, tag):
    """Sphere in a mixed cloud: apex-seeded, not free-seeded.

    The wall shares the cloud with the ball (that is what step 10 put
    there), and a free Kasa over the band found a R=50 mm attractor in
    the silhouette-blend tail on first contact with real data (the
    pixels where the arc grazes into the wall behind carry a smear of
    intermediate depths). The procedure claims the ball is the NEAREST
    thing in the frame and tapes its front, so the seed is the apex of
    the reconstruction's own nearest cluster: a clean patch of a real
    sphere, not a guess at its centre.
    """
    import numpy as np
    window = P[(P[:, 2] >= front_mm - 15.0) &
               (P[:, 2] <= front_mm + diameter_mm + 15.0)]
    print('  %s: %d of %d points in the taped front band'
          % (tag, len(window), len(P)))
    if len(window) < 30:
        print('    VERDICT: no material in the front band - the target '
              'was never reconstructed')
        return False
    zmin = float(np.percentile(window[:, 2], 1))
    apex = window[window[:, 2] <= zmin + diameter_mm / 4.0]
    seeds = []
    pole_patch = window[window[:, 2] <= zmin + 3.0]
    if len(pole_patch) >= 5:
        seeds.append([float(np.median(pole_patch[:, 0])),
                      float(np.median(pole_patch[:, 1])),
                      zmin + diameter_mm / 2.0])
    if len(apex) >= 10:
        # A sphere near its pole is a paraboloid: z = z0 +
        # ((x-px)^2 + (y-py)^2) / 2R, linear in (x, y, x^2+y^2): one
        # lstsq through the apex patch. Real and synthetic clouds each
        # starved one of the two seeds, so both run and the better
        # attractor wins.
        A = np.c_[apex[:, 0], apex[:, 1], apex[:, 0] ** 2 + apex[:, 1] ** 2,
                 np.ones(len(apex))]
        sol, *_ = np.linalg.lstsq(A, apex[:, 2], rcond=None)
        a, b, e = sol[0], sol[1], sol[2]
        if e > 1e-6:
            z0 = sol[3] - (a * a + b * b) / (4 * e)
            seeds.append([-a / (2 * e), -b / (2 * e), z0 + 1.0 / (2 * e)])
    best = None
    for c0 in seeds:
        c = list(c0)
        R = diameter_mm / 2.0
        keep = np.ones(len(window), bool)
        for _ in range(12):
            # The first selection uses the EXPECTED radius at the seed
            # centre; only afterwards does the fit take over. Seeding
            # straight into a free Kasa is how the blend attractor was
            # reached on real data.
            dist = np.linalg.norm(window[keep] - c, axis=1)
            idx = np.flatnonzero(keep)
            chosen = np.abs(dist - R) < 1.5
            if chosen.sum() < 30:
                break
            full = np.zeros(len(window), bool)
            full[idx[chosen]] = True
            if (full == keep).all():
                break
            keep = full
            c, R = _kasa_sphere(window[keep])
        dist = np.linalg.norm(window[keep] - c, axis=1)
        inliers = int((np.abs(dist - R) < 0.5).sum())
        if best is None or inliers > best[0]:
            best = (inliers, c, R, keep)
    if best is None:
        # No attractor seed could be built: the front band's pole is
        # under-populated, so there is nothing to call a sphere. That
        # is a reading, not a crash - usually the scene reconstructed
        # as blend tails rather than a face.
        print('  %s: no sphere seed could be built from %d band points '
              '(pole patch and apex patch both under the minimum) - the '
              'band holds no face'
              % (tag, len(window)))
        print('    VERDICT: no sphere cluster - sphere MISSING')
        return False
    inliers, c, R, keep = best
    front = c[2] - R
    radius_ok = abs(R - diameter_mm / 2.0) <= max(1.5, 0.10 * diameter_mm / 2.0)
    pole_ok = abs(front - front_mm) <= 10.0
    print('  %s: sphere R=%.2f mm (expected %.1f), inliers %d/%d, '
          'front pole %.1f mm (taped %.1f)'
          % (tag, R, diameter_mm / 2.0, inliers, len(window), front,
             front_mm))
    print('    cluster %s (>= 30 inliers within 0.5 mm), radius %s, '
          'pole %s'
          % ('EXISTS' if inliers >= 30 else 'MISSING',
             'ok' if radius_ok else 'off by %.2f mm' % abs(R - diameter_mm / 2.0),
             'ok' if pole_ok else 'off by %.1f mm' % abs(front - front_mm)))
    return inliers >= 30 and radius_ok and pole_ok


def fit_cylinder(P, diameter_mm, front_mm, tag):
    """Vertical tube: circle in the horizontal (x, z) plane, axis from y."""
    import numpy as np
    window = P[(P[:, 2] >= front_mm - 10.0) &
               (P[:, 2] <= front_mm + diameter_mm + 15.0)]
    print('  %s: %d of %d points in the taped front band'
          % (tag, len(window), len(P)))
    if len(window) < 30:
        print('    VERDICT: no material in the front band - the target '
              'was never reconstructed')
        return False
    Q = window[:, [0, 2]]
    c, R = _kasa_circle(Q)
    for _ in range(12):
        dist = np.linalg.norm(Q - c, axis=1)
        keep = np.abs(dist - R) < 1.5
        if keep.sum() < 30:
            break
        Q = Q[keep]
        c, R = _kasa_circle(Q)
    dist = np.linalg.norm(Q - c, axis=1)
    inliers = int((np.abs(dist - R) < 0.5).sum())
    radius_ok = abs(R - diameter_mm / 2.0) <= max(1.5, 0.10 * diameter_mm / 2.0)
    extent = window[:, 1].max() - window[:, 1].min()
    print('  %s: cylinder R=%.2f mm (expected %.1f), inliers %d/%d, '
          'axis extent %.0f mm'
          % (tag, R, diameter_mm / 2.0, inliers, len(window), extent))
    print('    cluster %s (>= 30 inliers within 0.5 mm), radius %s'
          % ('EXISTS' if inliers >= 30 else 'MISSING',
             'ok' if radius_ok else 'off by %.2f mm' % abs(R - diameter_mm / 2.0)))
    return inliers >= 30 and radius_ok


def fit_step(P, step_mm, tag):
    """Step edge: two clusters, the right separation, nothing in between.

    The gate on the in-between band is the one that scores the step 9
    breakpoint policy AS OUTPUT: samples inside a gap would have to
    come from an interpolating tracer, and there must be (almost) none.
    """
    import numpy as np
    z = np.sort(P[:, 2])
    splits = [i for i in range(50, len(z) - 50) if z[i + 1] - z[i] > 10.0]
    if not splits:
        print('  %s: no split with >= 50 points on both sides and a > 10 mm '
              'gap: the step is one blob or one plane' % tag)
        print('    VERDICT: two clusters MISSING')
        return False
    # Widest gap: the step, not a depth-cluster ripple.
    i = max(splits, key=lambda k: z[k + 1] - z[k])
    near, far = z[:i + 1], z[i + 1:]
    separation = float(np.median(far) - np.median(near))
    tol = max(5.0, 0.03 * float(np.median(near)))
    # Each face's own thickness - tilt, curvature, noise - is measured
    # from the cluster (p95 of |z - median|, plus a 2 mm margin), not
    # assumed: a wall tilted 5 deg spans ~17 mm at this depth, and
    # counting that tilt as "in-between" would fail the cleanest step
    # edge ever scanned. The margin keeps the percentile's own tail
    # out of the band: without it, plane statistics alone would
    # contaminate the gate.
    t_near = float(np.percentile(np.abs(near - np.median(near)), 95)) + 2.0
    t_far = float(np.percentile(np.abs(far - np.median(far)), 95)) + 2.0
    between = int(((P[:, 2] > np.median(near) + t_near)
                   & (P[:, 2] < np.median(far) - t_far)).sum())
    between_pct = 100.0 * between / len(P)
    print('  %s: near median %.1f mm, far median %.1f mm, separation '
          '%.1f mm (expected %.1f, tol %.1f), between-band points %d (%.1f%%)'
          % (tag, np.median(near), np.median(far), separation, step_mm, tol,
             between, between_pct))
    ok = (abs(separation - step_mm) <= tol and between_pct <= 2.0)
    print('    separation %s, interpolation %s (<= 2%%)'
          % ('ok' if abs(separation - step_mm) <= tol else 'off',
             'clean' if between_pct <= 2.0 else 'CONTAMINATED'))
    return ok


SHAPES = {
    'sphere': fit_sphere,
    'cylinder': fit_cylinder,
    'step': fit_step,
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--capture', metavar='DIR', help='record into DIR')
    ap.add_argument('--analyze', metavar='DIR', help='analyze DIR')
    ap.add_argument('--exposure', type=int, default=300)
    ap.add_argument('--frames', type=int, default=32)
    ap.add_argument('--skip', type=int, default=10)
    ap.add_argument('--fps', type=int, default=30)
    ap.add_argument('--calibration')
    ap.add_argument('--shape', choices=('sphere', 'cylinder', 'step'),
                    default='sphere')
    ap.add_argument('--sphere-diameter-mm', type=float, default=40.0)
    ap.add_argument('--cylinder-diameter-mm', type=float)
    ap.add_argument('--step-height-mm', type=float)
    ap.add_argument('--front-mm', type=float, default=None,
                    help='operator tape: distance to the nearest point')
    a = ap.parse_args()

    if not a.analyze and not a.capture:
        ap.error('one of --capture / --analyze is required')
    if a.capture and not a.calibration:
        ap.error('--capture also needs --calibration to score the capture')

    if a.shape in ('sphere', 'cylinder') and a.front_mm is None:
        ap.error('--%s needs --front-mm (the operator tape)' % a.shape)

    d = a.capture or a.analyze
    if a.capture and not capture(d, a.exposure, a.frames, a.skip, a.fps):
        return 1

    ctl = os.path.join(d, 'ball-control')
    lit = os.path.join(d, 'ball-lit')
    if not (os.path.isdir(ctl) and os.path.isdir(lit)):
        print('%s must contain ball-control/ and ball-lit/' % d)
        return 1

    tmp = tempfile.mkdtemp(prefix='shape-')
    passed = False
    params = {'sphere': (a.sphere_diameter_mm,),
              'cylinder': (a.cylinder_diameter_mm,),
              'step': (a.step_height_mm,)}[a.shape]
    if params[0] is None:
        ap.error('--%s needs the matching dimension argument' % a.shape)
    for tracer in ('lines', 'curves'):
        sj = os.path.join(tmp, 'scene-%s.json' % tracer)
        if not scene(lit, tracer, ctl, sj):
            return 1
        rep = reconstruct(sj, a.calibration, os.path.join(tmp, 'depth-%s' % tracer))
        if rep is None:
            continue
        if rep.get('status') not in ('ok', 'reconstructed'):
            print('  %s: reconstruction status %r: %s' % (
                tracer, rep.get('status'),
                rep.get('reason') or rep.get('error') or ''))
            continue
        csv = os.path.join(tmp, 'depth-%s' % tracer, 'sparse_depth.csv')
        P, why = load_points(csv)
        if P is None:
            print('  %s: %s' % (tracer, why))
            continue
        args = params + ((a.front_mm,) if a.shape != 'step' else ())
        if SHAPES[a.shape](P, *args, tracer):
            passed = True
    print('VERDICT: %s %s' % (a.shape, 'ok' if passed else 'NOT confirmed'))
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
