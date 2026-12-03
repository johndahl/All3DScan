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
      --sphere-diameter-mm 40 --front-mm 175

  The verdict separates the stages on purpose. A target can fail because
  the detector never saw it, because the tracer never followed it, or
  because the reconstruction refused it; the report says which.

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


def fit_sphere(csv_path: str, expected_diameter_mm: float,
               expected_front_mm: float, tag: str) -> None:
    """Kasa fit re-seeded on its own inliers; report against the shape."""
    import numpy as np
    d = np.genfromtxt(csv_path, delimiter=',', names=True)
    P = np.column_stack([d['x_mm'], d['y_mm'], d['z_mm']])
    if len(P) == 0:
        print('  %s: no points at all' % tag)
        return
    def kasa(Q):
        A = np.c_[2 * Q, np.ones(len(Q))]
        sol, *_ = np.linalg.lstsq(A, (Q * Q).sum(1), rcond=None)
        c = sol[:3]
        return c, float(np.sqrt(sol[3] + c @ c))
    c, R = kasa(P)
    for _ in range(12):
        dist = np.linalg.norm(P - c, axis=1)
        keep = np.abs(dist - R) < 1.5
        if keep.sum() < 30:
            break
        c, R = kasa(P[keep])
    dist = np.linalg.norm(P - c, axis=1)
    inliers = np.abs(dist - R) < 0.5
    front = c[2] - R
    print('  %s: sphere R=%.2f mm (expected %.1f), inliers %d/%d, '
          'front pole %.1f mm (taped %.1f)'
          % (tag, R, expected_diameter_mm / 2.0, int(inliers.sum()), len(P),
             front, expected_front_mm))
    z = P[:, 2]
    print('    point z range: %.1f .. %.1f mm' % (z.min(), z.max()))
    if inliers.sum() < 30:
        print('    no sphere-sized cluster exists in the cloud: the target '
              'was never reconstructed (detector/tracer stage, not depth)')


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--capture', metavar='DIR', help='record into DIR')
    ap.add_argument('--analyze', metavar='DIR', help='analyze DIR')
    ap.add_argument('--exposure', type=int, default=300)
    ap.add_argument('--frames', type=int, default=32)
    ap.add_argument('--skip', type=int, default=10)
    ap.add_argument('--fps', type=int, default=30)
    ap.add_argument('--calibration')
    ap.add_argument('--sphere-diameter-mm', type=float, default=40.0)
    ap.add_argument('--front-mm', type=float, default=None,
                    help='operator tape: distance to the nearest point')
    a = ap.parse_args()

    if not a.analyze and not a.capture:
        ap.error('one of --capture / --analyze is required')
    if a.capture and not a.calibration:
        ap.error('--capture also needs --calibration to score the capture')

    d = a.capture or a.analyze
    if a.capture and not capture(d, a.exposure, a.frames, a.skip, a.fps):
        return 1

    ctl = os.path.join(d, 'ball-control')
    lit = os.path.join(d, 'ball-lit')
    if not (os.path.isdir(ctl) and os.path.isdir(lit)):
        print('%s must contain ball-control/ and ball-lit/' % d)
        return 1

    tmp = tempfile.mkdtemp(prefix='shape-')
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
        fit_sphere(csv, a.sphere_diameter_mm, a.front_mm or float('nan'), tracer)
    return 0


if __name__ == '__main__':
    sys.exit(main())
