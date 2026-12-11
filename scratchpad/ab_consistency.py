#!/usr/bin/env python3
"""A<->B line-consistency check for the line-stereo pairing.

The fact this exploits: the two cameras see the *same* laser lines at the
*same* time, so for a correct pairing of a matched track the two traced
samples sit at (nearly) the same row, and the triangulated 3D point
re-projects onto both observations with factory-calibration residuals only.
A wrong pairing (off-by-one ridge) breaks the row coincidence even when the
rays still intersect.

Usage: ab_consistency.py [rec] [dump]   (defaults 09 /tmp/dump09.txt)
Intrinsics come from resources/pika_stereo_store.json as shipped.
"""
import json
import re
import statistics
import sys

import numpy as np

ROOT = __file__.rsplit("/", 2)[0]
STORE = json.load(open(f"{ROOT}/resources/pika_stereo_store.json"))


def undistort(u, v, c):
    fx, fy, cx, cy = c["fx"], c["fy"], c["cx"], c["cy"]
    k1, k2, k3 = c["distortion"]
    xn, yn = (u - cx) / fx, (v - cy) / fy
    for _ in range(30):
        r2 = xn * xn + yn * yn
        f = 1 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2
        xn, yn = (u - cx) / (fx * f), (v - cy) / (fy * f)
    return xn, yn


def project(p, c):
    """Distort a camera-frame point to pixels (factory model, as shipped)."""
    xr, yr = p[0] / p[2], p[1] / p[2]
    k1, k2, k3 = c["distortion"]
    f = 1.0
    for _ in range(30):
        r2 = xr * xr + yr * yr
        f = 1 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2
    return c["cx"] + c["fx"] * xr * f, c["cy"] + c["fy"] * yr * f


def main():
    rec = sys.argv[1] if len(sys.argv) > 1 else "09"
    dump = sys.argv[2] if len(sys.argv) > 2 else f"/tmp/dump{rec}.txt"
    L, R = STORE["ir_left"], STORE["ir_right"]
    Rot = np.array(STORE["left_to_right"]["rotation"]).reshape(3, 3)
    t = np.array(STORE["left_to_right"]["translation"])

    per = {}
    # Section-aware parse: MATCH lines belong to the last "== rec" header.
    cur = None
    for line in open(dump):
        m = re.match(r"== rec (\d+):", line)
        if m:
            cur = m.group(1)
            continue
        if cur != rec or not line.startswith("MATCH"):
            continue
        f = line.split()
        tr = int(f[1])
        lx, ly, rx, ry = map(float, f[2:6])
        x, y, z, gap = map(float, f[6:10])
        per.setdefault(tr, []).append((lx, ly, rx, ry, np.array([x, y, z])))

    print(f"rec {rec}: A<->B consistency (factory calibration only)")
    print(f"{'tr':>3} {'n':>5} {'z med':>7} {'|rowL-rowR| med':>16} "
          f"{'reproj A px':>12} {'reproj B px':>12}")
    for tr in sorted(per):
        rows = per[tr]
        n = len(rows)
        zmed = statistics.median(r[4][2] for r in rows)
        rowdiff = statistics.median(abs(r[1] - r[3]) for r in rows)
        rA, rB = [], []
        for lx, ly, rx, ry, p in rows:
            pl = Rot @ p + t  # left frame -> right frame is Rot@p+t
            ur, vr = project(p, L)
            rA.append(((ur - lx) ** 2 + (vr - ly) ** 2) ** 0.5)
            ur, vr = project(pl, R)
            rB.append(((ur - rx) ** 2 + (vr - ry) ** 2) ** 0.5)
        print(f"{tr:>3} {n:>5} {zmed:>7.1f} {rowdiff:>16.1f} "
              f"{statistics.median(rA):>12.2f} {statistics.median(rB):>12.2f}")


if __name__ == "__main__":
    main()