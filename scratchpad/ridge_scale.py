#!/usr/bin/env python3
"""Prototype: scale-space ridge with separated amplitude/curvature floors.

The BENCH-07 kill chain (progress.md 2026-12-04): the ball's arcs reach
5,540 lit pixels but zero ridge seeds, because trace_curves sets its
curvature floor to max(RIDGE_MIN_STRENGTH, min_signal) - a LIGHT-level
number (5.03 in that scene) compared against a CURVATURE (a second
derivative, levels per pixel^2 at one smoothing scale). The arcs' Hessian
peaks at 4.85: dimmer curvature than the wall's lines, not dimmer light.

This prototype separates the two gates, per plan.md step 8:
  amplitude:  the pattern level at the ridge >= min_signal (same currency
              as the follower, the band tracer and the row profiles)
  curvature:  sigma^2 x |dominant Hessian eigenvalue| >= a small floor
              (scale-normalized, Lindeberg - so a wider, blurrier ridge
              is judged on equal terms at its own best scale)
and picks, per pixel, the scale of a ladder that answers strongest.

Gate measurements printed here:
  - ball capture: seeds and follow chains, old detector vs new
  - m4 wall capture (x2 distances): the FOLLOW curves must come out
    unchanged - extra weak seeds may exist, but none may start a curve
    the old run did not, and none may move the ones it did.
Decides ladder / floors BEFORE anything is ported to Rust. Nothing here
is the implementation of record.
"""
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'tools'))

from pika_dualcam_test import load_recording                    # noqa: E402
from pika_scene import (_gaussian_derivatives, _smooth_deriv,   # noqa: E402
                        follow_curves, ridge_points, signal_level,
                        threshold_from_level, FOLLOW_SEED_STRENGTH)

LADDER = (1.4, 2.0, 2.8)
OLD_SIGMA = 1.4


def _rint(a):
    """Round-half-to-even, like np.rint, on a float array."""
    return np.where(np.isclose(a % 1.0, 0.5) & (np.floor(a) % 2 == 1),
                    np.ceil(a), np.round(a))


def hessian_maps(image, sigma):
    g, g1, g2 = _gaussian_derivatives(sigma)
    lxx = _smooth_deriv(image, g, g2)
    lyy = _smooth_deriv(image, g2, g)
    lxy = _smooth_deriv(image, g1, g1)
    lx = _smooth_deriv(image, g, g1)
    ly = _smooth_deriv(image, g1, g)
    trace = lxx + lyy
    det = lxx * lyy - lxy * lxy
    disc = np.sqrt(np.maximum(trace * trace - 4.0 * det, 0.0))
    lam_hi = 0.5 * (trace + disc)
    lam_lo = 0.5 * (trace - disc)
    take_hi = np.abs(lam_hi) >= np.abs(lam_lo)
    dominant = np.where(take_hi, lam_hi, lam_lo)
    a_x, a_y = lxy, dominant - lxx
    b_x, b_y = dominant - lyy, lxy
    a_norm = np.hypot(a_x, a_y)
    b_norm = np.hypot(b_x, b_y)
    use_a = a_norm >= b_norm
    norm_x = np.where(use_a, a_x, b_x)
    norm_y = np.where(use_a, a_y, b_y)
    norm = np.maximum(np.where(use_a, a_norm, b_norm), 1e-9)
    return dominant, lx, ly, norm_x / norm, norm_y / norm


def ridge_points_ladder(work, min_signal, curv_floor=1.0, ladder=LADDER,
                        suppress_radius=2, max_offset_sigma=1.0):
    """Scale-space ridge points, amplitude and curvature gates separated.

    Strength is sigma^2 x |dominant eigenvalue| (comparable across
    scales); the floor is given in the single-sigma detector's units at
    sigma=1.4 and converted once, so a pixel that passed there passes
    identically now. A pixel also has to carry the light: the pattern
    level at the pixel must reach min_signal, the same floor the
    follower and the band tracer use. Strength is REPORTED back in
    sigma=1.4 levels so FOLLOW_SEED_STRENGTH keeps its measured meaning.
    """
    floor_norm = curv_floor * ladder[0] ** 2
    rows_n, cols_n = work.shape
    best_norm = np.full(work.shape, -np.inf)
    win = {k: np.zeros(work.shape)
           for k in ('offset', 'nx', 'ny', 'sigma')}
    for sigma in ladder:
        dominant, lx, ly, nx, ny = hessian_maps(work, sigma)
        strength = -dominant * sigma * sigma
        directional = nx * lx + ny * ly
        with np.errstate(divide='ignore', invalid='ignore'):
            offset = -directional / dominant
        keep = ((strength >= floor_norm)
                & (work >= float(min_signal))
                & np.isfinite(offset)
                & (np.abs(offset) <= max_offset_sigma * sigma))
        better = keep & (strength > best_norm)
        for key, arr in (('offset', offset), ('nx', nx), ('ny', ny),
                         ('sigma', np.full(work.shape, sigma))):
            win[key][better] = arr[better]
        best_norm = np.maximum(best_norm, np.where(keep, strength, -np.inf))
    strength_full = np.where(np.isfinite(best_norm), best_norm, -np.inf)
    rows, cols = np.mgrid[0:rows_n, 0:cols_n]
    keep = np.isfinite(best_norm)
    # np.rint, not np.round: same convention as the pipeline detector.
    for step in range(1, suppress_radius + 1):
        for sign in (-1, 1):
            near = _rint(rows + sign * step * win['ny']).astype(int)
            ncol = _rint(cols + sign * step * win['nx']).astype(int)
            inside = ((near >= 0) & (near < rows_n)
                      & (ncol >= 0) & (ncol < cols_n))
            neighbour = strength_full[np.clip(near, 0, rows_n - 1),
                                      np.clip(ncol, 0, cols_n - 1)]
            keep &= (strength_full >= neighbour) | (~inside)
    points = []
    for row, col in zip(*np.nonzero(keep)):
        shift = float(win['offset'][row, col])
        nyv, nxv = float(win['ny'][row, col]), float(win['nx'][row, col])
        points.append({'row': float(row) + shift * nyv,
                       'col': float(col) + shift * nxv,
                       'strength': float(best_norm[row, col]) / ladder[0] ** 2,
                       'sigma': float(win['sigma'][row, col]),
                       'tx': float(-nyv), 'ty': float(nxv)})
    return points


def arc_lengths(curves):
    out = []
    for c in curves:
        arc = 0.0
        for a, b in zip(c, c[1:]):
            arc += ((a['row'] - b['row']) ** 2
                    + (a['col'] - b['col']) ** 2) ** 0.5
        out.append(arc)
    return sorted(out, reverse=True)


def centre_mass(points):
    if not points:
        return None
    r = sum(p['row'] for p in points) / len(points)
    c = sum(p['col'] for p in points) / len(points)
    return round(r), round(c)


def run(name, lit_dir, ctl_dir):
    lit, _ = load_recording(lit_dir)
    ctl, _ = load_recording(ctl_dir)
    pattern = lit.mean(axis=0) - ctl.mean(axis=0)
    level = signal_level([pattern])
    min_signal = threshold_from_level(level)
    print('\n== %s: scene level %.2f, min_signal %.2f' % (name, level,
                                                          min_signal))
    old = ridge_points(pattern, min_strength=max(1.0, min_signal),
                       sigma=OLD_SIGMA)
    new = ridge_points_ladder(pattern, min_signal=min_signal)
    print('  seeds: old %d (max %.2f)  new %d (max %.2f)' % (
        len(old), max((p['strength'] for p in old), default=float('nan')),
        len(new), max((p['strength'] for p in new), default=float('nan'))))
    by_scale = {}
    for p in new:
        by_scale[p['sigma']] = by_scale.get(p['sigma'], 0) + 1
    print('  new seeds by winning scale:',
          {k: by_scale[k] for k in sorted(by_scale)})
    for label, seeds in (('old', old), ('new', new)):
        curves = follow_curves(pattern, min_signal=min_signal, sigma=OLD_SIGMA,
                               seeds=seeds, seed_strength=FOLLOW_SEED_STRENGTH)
        lens = arc_lengths(curves)
        print('  %s follow: %d curves; arcs: %s' % (
            label, len(curves), [round(x) for x in lens]))
        for c, ln in zip(curves, lens):
            print('      arc %4d px  centre %s ends %s %s' % (
                ln, centre_mass(c),
                (round(c[0]['row']), round(c[0]['col'])),
                (round(c[-1]['row']), round(c[-1]['col']))))


CAP = os.path.join(HERE, '..', 'captures')

if __name__ == '__main__':
    run('ball (step5-ball)', os.path.join(CAP, 'step5-ball', 'ball-lit'),
        os.path.join(CAP, 'step5-ball', 'ball-control'))
    for dist in ('flat-200mm', 'flat-300mm'):
        run('m4 ' + dist, os.path.join(CAP, 'm4', dist),
            os.path.join(CAP, 'm4', dist + '-control'))
