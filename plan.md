# Pika IR-Stereo Depth Reconstruction

## Status: Milestone 1 complete, Milestone 2 finding documented

## Key finding (2026-11-27)

The Pika uses **structured light** (one IR camera + projector), not passive
stereo. Evidence:

1. The two buffers per frame period on the "De" node are **ambient** (mean
   18.5, max 38) and **pattern-lit** (mean 26.2, max 255, 43k bright pixels)
   - confirmed by pixel analysis of captures/m2-acceptance/speckle-1.
2. The three work modes are "Laser Lines Scan", "Speckle Scan", "Factory
   Calibration" - no stereo mode.
3. Properties 4045-4047 (DUAL_CAMERA_PARAMS_0..2) and 4037
   (DE_IR_RECTIFY_PARAMS) are refused (INVALID_REQUEST) on the live unit.
4. Property 4026 reports baseline=-67.9075 mm with focalPix=1497.51 - this
   is the **projector-to-camera** baseline, not camera-to-camera.
5. The param store's IR_L and IR_R are both 1280x960 with cx~645/648. The
   live property 4027 "depth" camera has cx=518 (the rectified depth output,
   not a raw IR view).

**Interpretation:** IR_R in the param store is the **projector model** (a
virtual camera at the projector's position, used for triangulation). The
67.8 mm baseline is projector-to-camera. The hardware may have two physical
IR sensors (for factory calibration), but only one is active during scanning.

## What this means for the stereo module

The triangulation formula Z = fx * B / d is identical for stereo and
structured light. The stereo module (tools/pika_stereo.py) provides correct
geometry. To use it for structured light depth:
- "Left image" = the pattern-lit camera frame
- "Right image" = the projected pattern in projector coordinates (known)
- Disparity = pattern feature shift between projector and camera views

## Milestone 1: Stereo reconstruction module (DONE)

**File:** `tools/pika_stereo.py` - 19 tests passing (383 total).

Implements: Bouguet rectification, block-matching disparity with uniqueness
and LR-consistency, triangulation to metric depth/XYZ. Ready for:
- POP 4 stereo (which has true two-camera stereo)
- Pika structured light (with pattern-matching front-end)
- Future Pika firmware that exposes both IR cameras

Output helpers: `save_depth_png()`, `save_point_cloud_ply()`.
CLI modes: `--export-cal`, `--pattern-analysis`, `--depth-npy`, `--save-ply`.

## Milestone 2: Resolve image acquisition (BLOCKED)

The second IR view is not accessible in the current firmware. Options:
- Switch to "Factory Calibration" mode (untested, needs device)
- Firmware update adding a stereo/raw-IR-R mode
- Use structured light approach (pattern matching, not stereo matching)

## Milestone 3: Structured light depth (DONE - code complete, needs bench data)

Self-calibration approach implemented:
- `pattern_reference_from_plane()`: builds camera→projector mapping from a
  flat-surface capture at known distance
- `depth_from_pattern_reference()`: matches observed speckle to reference,
  triangulates depth via vectorized 2D lookup (115x faster than grid approach)
- Validated on real speckle capture: 23k points, 0.012s runtime
- CLI: `--self-calibrate REF_DIR SCENE_DIR --pcapng CAL --z-ref 200 --out depth.npy --save-ply`
- Outputs: depth.npy, depth.png (16-bit), cloud.ply (binary LE with IR colors)
- Needs: a capture of a flat target at known distance (bench task)

## Milestone 4: Wire into pika_preview.py

Add a depth preview mode showing reconstructed geometry from captures.

## Milestone 5: Live engine integration

Port to Rust/C++ engine, feed into registration/fusion pipeline.

## Milestone 6: Enable Pika scanning in the app

Only after end-to-end acceptance with real captures.
