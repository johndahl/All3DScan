#!/usr/bin/env python3
"""Test the param store's stereo parameters against measured A/B set
offsets at three taped distances.

Store (decoded 2026-11 from opcode-25, recorded in progress.md):
  IR_L fx 1498.56 fy 1498.55 cx 644.66 cy 484.36 k 0.093 -0.724 0.893
  IR_R fx 1498.92 fy 1498.67 cx 648.30 cy 491.44 k 0.098 -0.751 0.933
  t(L->R) = (-67.78, 0.23, 4.92) mm, rotation "near identity, ~8 deg
  about Y". The exact yaw was never recorded, so yaw is the ONE free
  parameter: fit it to the unambiguous 200 mm offset (both cameras
  see all 7 lines; sorted-list pairing, median 278 px), then PREDICT
  400 mm (measured 29 px) and 150 mm (measured 426 px, aliasing
  resolved by the prediction), and report the zero-disparity plane.

Distances are the taped numbers (front face); a z0 offset of the
reference plane is scanned too, since BENCH-01 left ~7 mm unmeasured.
"""
import numpy as np

L = dict(fx=1498.56, fy=1498.55, cx=644.66, cy=484.36, k=(0.093, -0.724, 0.893))
R = dict(fx=1498.92, fy=1498.67, cx=648.30, cy=491.44, k=(0.098, -0.751, 0.933))
T = np.array([-67.78, 0.23, 4.92])

def undistort(cam, u, v):
    xn = (u - cam['cx']) / cam['fx']
    yn = (v - cam['cy']) / cam['fy']
    x, y = xn, yn
    for _ in range(8):
        r2 = x * x + y * y
        f = 1 + cam['k'][0] * r2 + cam['k'][1] * r2 ** 2 + cam['k'][2] * r2 ** 3
        x, y = xn / f, yn / f
    return x, y

def distort_u(cam, x, y, z):
    xn, yn = x / z, y / z
    r2 = xn * xn + yn * yn
    f = 1 + cam['k'][0] * r2 + cam['k'][1] * r2 ** 2 + cam['k'][2] * r2 ** 3
    return cam['cx'] + cam['fx'] * xn * f

def rot_y(th_deg):
    c, s = np.cos(np.radians(th_deg)), np.sin(np.radians(th_deg))
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])

def disparity(yaw_deg, z, u_range=(250, 800), u_c=500.0):
    """mean u_R - u_L for a fronto-parallel plane at depth z from L."""
    ds = []
    for u in range(*u_range):
        xn, yn = undistort(L, u, L['cy'])
        P = np.array([xn * z, yn * z, z])
        Pr = rot_y(yaw_deg) @ P + T
        if Pr[2] <= 1:
            continue
        ds.append(distort_u(R, Pr[0], Pr[1], Pr[2]) - u)
    ds = np.array(ds)
    return ds.mean(), ds

MEASURED = [(150.0, 426.0), (200.0, 278.0), (400.0, 29.0)]

if __name__ == '__main__':
    print('fit yaw to the 200 mm offset (|d| = 278), predict the rest:')
    for yaw in np.arange(-12, 12.01, 0.25):
        m, _ = disparity(yaw, 200.0)
        if abs(abs(m) - 278) < 0.6:
            print(f'  yaw={yaw:+.2f} deg: d(200)={m:+8.1f}')
    print()
    for yaw in (-8.0, -7.5, 8.0, 8.5):
        print(f'yaw={yaw:+.2f} deg')
        for z, meas in MEASURED:
            m, ds = disparity(yaw, z)
            spread = ds.max() - ds.min()
            print(f'  z={z:5.1f}: predicted |d|={abs(m):7.1f} px '
                  f'(across-column spread {spread:4.1f}) vs measured {meas:6.1f}')
        # zero-disparity plane
        lo, hi = 100.0, 3000.0
        for _ in range(50):
            mid = 0.5 * (lo + hi)
            if abs(disparity(yaw, lo)[0]) < abs(disparity(yaw, hi)[0]):
                hi = mid
            else:
                lo = mid
        print(f'  zero-disparity plane near z={0.5*(lo+hi):.0f} mm\n')
    # best joint fit over yaw and reference-plane offset z0
    best = None
    for yaw in np.arange(-12, 12.01, 0.1):
        for z0 in np.arange(-15, 15.01, 1.0):
            r = sum((abs(disparity(yaw, z + z0)[0]) - m) ** 2
                    for z, m in MEASURED)
            if best is None or r < best[0]:
                best = (r, yaw, z0)
    r, yaw, z0 = best
    print(f'joint best: yaw={yaw:+.2f} deg, z0={z0:+.1f} mm, '
          f'rms={np.sqrt(r/3):.1f} px')
    for z, m in MEASURED:
        p, _ = disparity(yaw, z + z0)
        print(f'  z={z+z0:5.1f}: pred {abs(p):7.1f} vs meas {m:6.1f} '
              f'({abs(p)-m:+6.1f})')
