#!/usr/bin/env python3
"""Pin the bit-to-store-camera mapping from content: the card plane test.

Measurement only (CLAUDE.md bench exemption): it answers one question about
code and data, with the store's intrinsics/extrinsics as ground truth.

The two exposure bits are two physical cameras' views (fourteenth section).
The shipped per-camera calibration names its halves IR_L (bit 0's lines) and
IR_R (bit 1's lines) provisionally - the cover test says bit 0 is the LEFT
camera and the store says IR_L is the scanner's left window, but the chain
crosses a viewpoint frame and was never checked from content.

Test: each bit's scene reconstructs the same physical card in that bit's
camera frame (to_xyz: x=(col-cx)d/fx, y=(row-cy)d/fy, z=d - the store's own
convention, so left_to_right applies directly). Under the correct assignment
the store's rotation+translation maps one cloud's card plane onto the other
at millimetre residuals. Under the flipped assignment the transform is
applied the wrong way round and the planes miss by baseline scale (~68 mm
translation, 8.35 deg yaw over the cloud's extent). Whichever hypothesis
lands at mm residuals is the mapping.

Usage: .venv/bin/python scratchpad/bit_camera_plane_probe.py [capture ...]
"""
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from pika_replay import load_recording, buffer_of, exposure_slot  # noqa: E402

import all3dscan_engine as engine  # noqa: E402

STORE = json.loads((ROOT / "resources" / "pika_stereo_store.json").read_text())
CAL = json.loads((ROOT / "calibrations" / "pika_per_camera_bench10.json").read_text())

# The calibration's own distances, keyed by capture, as the fit used them.
DISTANCES = {}
for src in CAL.get("sources") or []:
    DISTANCES.setdefault(src.get("capture"), src.get("distance_mm"))

R = np.array(STORE["left_to_right"]["rotation"], dtype=float).reshape(3, 3)
T = np.array(STORE["left_to_right"]["translation"], dtype=float)
CAM = {"IR_L": STORE["ir_left"], "IR_R": STORE["ir_right"]}


def project(cam, p):
    """The store's full Brown projection: u = cx + fx xn f, f the radial
    factor - the same model pika_stereo.rs uses, so a correct mapping
    should reproduce measured columns to about a pixel."""
    k = cam["distortion"]
    x, y, z = p
    xn, yn = x / z, y / z
    r2 = xn * xn + yn * yn
    f = 1.0 + k[0] * r2 + k[1] * r2 * r2 + k[2] * r2 * r2 * r2
    return cam["cx"] + cam["fx"] * xn * f, cam["cy"] + cam["fy"] * yn * f


def per_identity(points):
    groups = {}
    for q in points:
        groups.setdefault(q["identity"], []).append(q)
    return groups


def single_camera_calibration(half_name):
    """The shipped calibration with one camera's half as the whole thing:
    no `cameras` array, so reconstruct_scene cannot pick a richer half and
    the test's geometry is exactly the assignment under test."""
    cam = next(c for c in CAL["cameras"] if c["name"] == half_name)
    return {
        "axis": CAL.get("axis"),
        "lines": cam["lines"],
        "intrinsics": cam["intrinsics"],
        "cameras": [],
    }


def periods_of(directory):
    """(bit0 buffer, bit1 buffer) pairs, grouped by arrival: the captures
    alternate bits frame by frame, so each buffer pairs with the next
    buffer carrying the other bit."""
    recording = load_recording(str(directory))
    entries = sorted(recording["entries"], key=lambda e: e["index"])
    buffers = []
    for entry in entries:
        bit = exposure_slot(entry)
        if bit is None:
            continue
        image = np.frombuffer(buffer_of(recording, entry), np.uint8)
        buffers.append((bit, image.reshape(960, 1280)))
    pairs = []
    i = 0
    while i + 1 < len(buffers):
        b0, b1 = buffers[i], buffers[i + 1]
        if b0[0] != b1[0]:
            lo, hi = (b0, b1) if b0[0] < b1[0] else (b1, b0)
            pairs.append((lo[1], hi[1]))  # (bit0 buffer, bit1 buffer)
            i += 2
        else:
            i += 1
    return pairs


def reconstruct_bit(pairs, half_name, camera_bit, distance_mm, tracer="lines"):
    cal_path = ROOT / "scratchpad" / ("_probe_cal_%s.json" % half_name)
    cal_path.write_text(json.dumps(single_camera_calibration(half_name)))
    lits = [hi for _lo, hi in pairs]      # bit1 buffer: diff = bit1 - bit0
    ambs = [lo for lo, _hi in pairs]      # bit0 buffer
    result = engine.pika_reconstruct(
        lits, ambs, str(cal_path), tracer=tracer,
        distance_mm=distance_mm, source="probe", camera_bit=camera_bit)
    cal_path.unlink(missing_ok=True)
    pts = [p for p in result.get("points") or []
           if p.get("x_mm") is not None]
    return pts, result


def plane_of(points):
    """Least-squares plane n.p = d, and the per-point residual."""
    p = np.array([[q["x_mm"], q["y_mm"], q["z_mm"]] for q in points])
    centroid = p.mean(axis=0)
    _u, _s, vt = np.linalg.svd(p - centroid)
    n = vt[-1]
    d = float(n @ centroid)
    residual = np.abs((p - centroid) @ n)
    return n, d, centroid, residual


def main():
    names = sys.argv[1:] or [
        "captures/bench10-walk/flat-150mm",
        "captures/bench10-walk/flat-150mm-r2",
        "captures/bench10-walk/flat-200mm",
        "captures/bench10-walk/flat-200mm-r2",
    ]
    print("store: baseline %.3f mm, yaw from R; translation %s"
          % (STORE["left_to_right"]["baseline_mm"], T))
    for name in names:
        directory = ROOT / name
        pairs = periods_of(directory)
        if len(pairs) < 4:
            print("\n== %s: only %d usable periods, skipped" % (name, len(pairs)))
            continue
        print("\n== %s (%d periods)" % (name, len(pairs)))
        clouds = {}
        distance = DISTANCES.get(name)
        for bit, half in ((0, "IR_L"), (1, "IR_R")):
            pts, result = reconstruct_bit(pairs, half, bit, distance)
            clouds[bit] = pts
            problems = result.get("problems") or []
            print("  bit %d via %s half: status %s, %d xyz points%s"
                  % (bit, half, result.get("status"), len(pts),
                     (" problems: %s" % problems[0][:80]) if problems else ""))
        if len(clouds[0]) < 50 or len(clouds[1]) < 50:
            print("  too few points, skipped")
            continue

        # Decisive test: predict the other camera's measured line columns.
        # Under the correct assignment the store maps the source cloud onto
        # the target's lines to about a pixel; under the flipped assignment
        # the 68 mm baseline translation lands ~500 px away at these
        # distances - far outside the ~277 px set separation.
        g0, g1 = per_identity(clouds[0]), per_identity(clouds[1])
        measured = {b: {i: float(np.median([q["column"] for q in g]))
                        for i, g in groups.items()}
                    for b, groups in ((0, g0), (1, g1))}
        for label, src_bit, src_frame, tgt_bit, tgt_frame in (
                ("H1 bit0=IR_L", 0, "IR_L", 1, "IR_R"),
                ("H2 bit0=IR_R", 1, "IR_L", 0, "IR_R")):
            deltas = []
            for identity, group in sorted(per_identity(clouds[src_bit]).items()):
                if identity not in measured[tgt_bit]:
                    continue
                preds = [project(CAM[tgt_frame], np.array([q["x_mm"], q["y_mm"], q["z_mm"]]) @ R.T + T)[0]
                         for q in group]
                deltas.append(float(np.median(preds)) - measured[tgt_bit][identity])
            if deltas:
                arr = np.array(deltas)
                print("  %s: predicted-vs-measured column delta rms %.1f px, "
                      "max |delta| %.1f px over %d lines"
                      % (label, np.sqrt((arr ** 2).mean()),
                         np.abs(arr).max(), len(arr)))

        n0, d0, c0, r0 = plane_of(clouds[0])
        n1, d1, c1, r1 = plane_of(clouds[1])
        print("  plane rms: bit0 %.2f mm (max %.2f), bit1 %.2f mm (max %.2f)"
              % (np.sqrt((r0 ** 2).mean()), r0.max(),
                 np.sqrt((r1 ** 2).mean()), r1.max()))
        # H1: bit0 = IR_L, bit1 = IR_R. T maps the bit0 cloud into the
        # bit1 cloud's frame; it must land on the bit1 plane.
        p0 = np.array([[q["x_mm"], q["y_mm"], q["z_mm"]] for q in clouds[0]])
        p0_t = p0 @ R.T + T
        h1 = np.abs((p0_t - c1) @ n1)
        # H2: bit0 = IR_R, bit1 = IR_L. Then the bit1 cloud is the IR_L one
        # and T maps IT into the bit0 cloud's frame.
        p1 = np.array([[q["x_mm"], q["y_mm"], q["z_mm"]] for q in clouds[1]])
        p1_t = p1 @ R.T + T
        h2 = np.abs((p1_t - c0) @ n0)
        for label, res in (("H1 bit0=IR_L", h1), ("H2 bit0=IR_R", h2)):
            print("  %s: transformed-plane residual rms %.1f mm, max %.1f mm"
                  % (label, np.sqrt((res ** 2).mean()), res.max()))
        verdict = "bit0 = IR_L" if np.sqrt((h1 ** 2).mean()) < np.sqrt((h2 ** 2).mean()) else "bit0 = IR_R"
        print("  verdict on this capture: %s" % verdict)


if __name__ == "__main__":
    main()