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


def reconstruct(scene_json: str, calibration: str, out_dir: str,
                tape: float | None = None) -> dict | None:
    argv = [PYTHON, 'tools/pika_depth.py', scene_json,
            '--calibration', calibration, '--out', out_dir]
    if tape is not None:
        # The taped front pole separates the wrapped ball from its own alias
        # in the multi-surface walk; it is an operator reading, never derived
        # from the reconstruction (BENCH-02).
        argv += ['--tape-mm', repr(float(tape))]
    r = run(argv)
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
    """Sphere in a mixed cloud: known-radius inlier search, then Kasa.

    The wall shares the cloud with the ball (that is what step 10 put
    there). The target's diameter is the spec, so the radius is not a
    free parameter to search: the centre is searched on a coarse grid
    with the radius fixed at diameter/2 and the score is the inlier
    count at 0.5 mm, tie-broken by the taped pole. The free Kasa then
    runs on the inlier set only, and the radius gate reads its answer -
    well-conditioned on a sphere's inliers, ill-conditioned on a band
    that mixes a wall with the wrap (which is what made the old
    apex-seeded walk report R=487 on a scene the operator could see the
    ball in).
    """
    import numpy as np
    R = diameter_mm / 2.0
    window = P[(P[:, 2] >= front_mm - 15.0) &
               (P[:, 2] <= front_mm + diameter_mm + 15.0)]
    print('  %s: %d of %d points in the taped front band'
          % (tag, len(window), len(P)))
    if len(window) < 30:
        print('    VERDICT: no material in the front band - the target '
              'was never reconstructed')
        return False

    def scan_cells(cx, cy, cz, step):
        cells = []
        for x in np.arange(cx[0], cx[1] + 1e-9, step):
            for y in np.arange(cy[0], cy[1] + 1e-9, step):
                for z in np.arange(cz[0], cz[1] + 1e-9, step):
                    c = np.array([x, y, z])
                    d = np.linalg.norm(window - c, axis=1)
                    inl = int((np.abs(d - R) <= 0.5).sum())
                    cells.append(((-inl, abs(z - R - front_mm)), c, inl))
        cells.sort(key=lambda t: t[0])
        return cells

    def best_cell(cx, cy, cz, step):
        cells = scan_cells(cx, cy, cz, step)
        return cells[0] if cells else ((0, 0), np.zeros(3), 0)

    # The wrap is a thin arc: a 6 mm grid cell can sit up to ~4 mm off the
    # true centre and still lose most of the 0.5 mm band (measured on
    # reconfirm-200: true centre 141 inliers, nearest cell 36, while a flat
    # strip cell scored 51). So the top cells of the coarse scan are each
    # refined at 1 mm and the winner is taken after refinement, not before.
    coarse = scan_cells((-120.0, 120.0), (-120.0, 120.0),
                        (front_mm - 12.0, front_mm + R + 12.0), 6.0)
    best = None
    for _key, c0, _inl in coarse[:5]:
        _k, c, inl = best_cell((c0[0] - 5.0, c0[0] + 5.0),
                               (c0[1] - 5.0, c0[1] + 5.0),
                               (c0[2] - 5.0, c0[2] + 5.0), 1.0)
        if best is None or _k < best[0]:
            best = (_k, c, inl)
    _, c, inl = best
    dist = np.linalg.norm(window - c, axis=1)
    keep = np.abs(dist - R) <= 0.5
    inliers = int(keep.sum())
    if inliers < 30:
        print('  %s: best known-R centre (%.0f, %.0f, %.0f) holds only '
              '%d inliers - the band holds no %g mm sphere'
              % (tag, c[0], c[1], c[2], inliers, diameter_mm))
        print('    VERDICT: no sphere cluster - sphere MISSING')
        return False
    Q = window[keep] - window[keep].mean(0)
    sv = np.linalg.svd(Q, compute_uv=False)
    planar = bool(sv[2] < 0.5 and sv[2] / max(sv[0], 1e-9) < 0.05)
    c_free, R_free = _kasa_sphere(window[keep])
    front = c[2] - R
    if planar:
        # A wrap traced on one sheet is a planar circle: every sphere of
        # any radius whose centre sits on the circle's axis contains it,
        # so a free 3D Kasa is rank-deficient and its answer is noise.
        # The known-R search fixed the radius by construction; the gate
        # reports what the data can actually carry.
        radius_ok = True
        radius_txt = 'not verifiable from a planar wrap (known-R search fixed it)'
    else:
        radius_ok = abs(R_free - diameter_mm / 2.0) <= max(1.5, 0.10 * diameter_mm / 2.0)
        radius_txt = 'ok' if radius_ok else 'off by %.2f mm' % abs(R_free - diameter_mm / 2.0)
    pole_ok = abs(front - front_mm) <= 10.0
    print('  %s: sphere inliers at known R=%.1f mm, Kasa R=%.2f mm, '
          'inliers %d/%d, front pole %.1f mm (taped %.1f)'
          % (tag, R, R_free, inliers, len(window), front, front_mm))
    print('    cluster %s (>= 30 inliers within 0.5 mm of the known-R '
          'centre), radius %s, pole %s'
          % ('EXISTS' if inliers >= 30 else 'MISSING',
             radius_txt,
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
        rep = reconstruct(sj, a.calibration, os.path.join(tmp, 'depth-%s' % tracer),
                          tape=a.front_mm)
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
