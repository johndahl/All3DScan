# Pika IR-Stereo Depth Reconstruction

## Status: Milestone 1 in progress

## Open question (blocks live acquisition, not reconstruction math)

The param store carries IR_L and IR_R intrinsics (fx~1499, cx~640, cy~480)
and an IR_L->IR_R extrinsic with 67.8 mm baseline. The V4L2 enumeration shows
one "De" capture node (1280x960 GREY, two buffers per period). Whether the
two buffers are (a) left/right stereo views, (b) ambient/pattern-lit exposures
of one camera, or (c) something else, is unresolved. The reconstruction math
below is independent of the answer; acquisition is a separate milestone.

---

## Milestone 1: Stereo reconstruction module (Python, offline)

**File:** `tools/pika_stereo.py`

Accepts:
- Two 1280x960 uint8 grayscale images (left, right)
- Calibration dict: {fx_l, fy_l, cx_l, cy_l, dist_l, fx_r, fy_r, cx_r, cy_r, dist_r, R, T}
- Depth range (zmin_mm, zmax_mm)

Produces:
- Rectified left/right images + valid masks
- Disparity map (float32, subpixel)
- Depth map (float32 mm, NaN where invalid)
- XYZ point cloud (float32 mm)
- Confidence / rejection statistics

Implements:
- Brown-Conrady undistortion (k1, k2, k3 radial; no tangential in Pika data)
- Bouguet rectification (same algorithm as StereoRig.cpp stereoRectifyRotations)
- Block-matching disparity with left-right consistency check
- Triangulation from rectified disparity

Tests (in `tests/test_python_tools.py`):
- Synthetic plane at known depth reconstructs within tolerance
- Epipolar constraint: rectified points share the same row
- Blank images produce no valid matches
- Calibration provenance is preserved in output metadata

---

## Milestone 2: Resolve image acquisition

Determine how two IR views arrive:
- Check for additional V4L2 nodes (interface 2+)
- Probe XU properties for camera-select or mode-switch
- If the two buffers per period ARE stereo, update pika_replay.py pairing
- If a second node exists, extend pika_capture.py to open both

---

## Milestone 3: Wire into pika_preview.py offline path

Add a "stereo" reconstruction mode alongside the existing laser-plane preview.
Show rectified views, depth heatmap, and point cloud.

---

## Milestone 4: Live engine integration (Rust/C++)

Port the reconstruction into engine_rust or call the Python module from the
app worker. Feed depth into the existing registration/fusion pipeline.

---

## Milestone 5: Enable Pika scanning in the app

Only after end-to-end acceptance with real captures.
