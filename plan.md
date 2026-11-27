## 1. Qualify the calibration and stereo image source

This is the first implementation milestone—not another broad reverse-engineering exercise.

### Calibration

Harden the decoder in `/home/john/creality_scanner_native/tools/pika_param_store.py`:

- Parse camera models within their containing records and blocks, rather than searching for the first plausible float tuple.
- Preserve record address, timestamp, mode name, raw offsets, and source hashes.
- Establish image dimensions, distortion coefficient ordering, and rotation/translation conventions.
- Validate rotations using both orthonormality and determinant near __+1__.
- Reject truncated records, missing page coverage, inconsistent repeated reads, and unsupported layouts.

There are two specific corrections to make:

- All six models currently reported lie inside the __first `0x400` record__, not across both top-level `spot_mode` records.
- The previous test insertion accidentally absorbed an existing test into another method. Restore its independent test coverage.

### Image source

Establish exactly where the two IR views come from.

The current engine groups two buffers into a period and exposes exposure metadata. __A two-buffer period is not, by itself, proof of a stereo pair.__ Verify camera ownership, packing, orientation, timestamps, and illumination using recorded scenes and, if needed, a controlled camera-occlusion capture.

__Acceptance:__ one explicit, reproducible mapping from captured bytes to left/right IR images, with the matching calibration and timing limitations documented. If the existing capture does not contain both views, acquiring the second view becomes the blocker.

---

## 2. Implement offline rectification and geometry diagnostics

Create a hardware-independent Pika stereo module that accepts:

- Qualified calibration.
- Left/right grayscale images.
- Capture timestamps and validity metadata.
- A requested working-distance range.

Reuse the geometry in:

- `/home/john/creality_scanner_native/src/decoder/StereoRig.h`
- `/home/john/creality_scanner_native/src/decoder/StereoRig.cpp`

Remove POP-specific assumptions only where needed; do not apply POP-specific fitted corrections to Pika.

Produce:

- Rectified left/right images and valid-overlap masks.
- Epipolar overlays and correspondence residuals.
- Rectified projection matrices and coordinate-frame metadata.

__Acceptance:__ synthetic projected points rectify correctly; independent real correspondences have low vertical residual. Proposed initial real-data gate: median vertical error below __0.5 px__, 95th percentile below __1.5 px__, fixed before evaluating the qualification set.

---

## 3. Implement stereo matching and metric reconstruction

Use a CPU reference implementation first, reusing the existing census/SGM machinery where it can be separated cleanly from POP 4 frame unpacking.

Choose the input mode from the qualified captures:

- __Speckle/texture:__ dense stereo matching.
- __Laser lines:__ sparse, epipolar-constrained matching with explicit ambiguity rejection—not forced dense depth across unobserved areas.

Required behaviour:

- Derive disparity bounds from calibration and the requested depth range.
- Support subpixel disparity.
- Reject low-texture, saturated, ambiguous, occluded, and left/right-inconsistent matches.
- Reconstruct through the rectified projection geometry, including principal-point offsets.
- Preserve __float32 millimetres__ for geometry; any existing integer-depth adapter must not determine point precision.
- Return confidence and rejection statistics alongside depth and XYZ.

__Acceptance:__ synthetic planes, steps, and occlusions recover their known geometry; blank images and repetitive ambiguous patterns produce invalid pixels rather than plausible-looking surfaces.

---

## 4. Qualify reconstruction on real captures

Add a replay/report tool and compact regression fixtures.

Test:

- Independently measured near/middle/far planes.
- A tilted plane.
- A stepped target.
- An object with curvature and depth discontinuities.
- Dark, saturated, projector-off, and moving scenes.

Report:

- Depth bias and repeatability.
- Plane residuals and lateral scale.
- Valid coverage and rejected-match counts.
- Epipolar error and processing time.
- Motion sensitivity if the two views are time-separated.

__Proposed initial metric gate:__ median depth error within __max(2 mm, 1% of distance)__ over the explicitly qualified range. Confirm the measurement setup supports that tolerance before collecting the acceptance set.

Do not tune on the held-out captures or fit an arbitrary scale to make them pass.

---

## 5. Add stereo reconstruction to the app’s offline preview

Extend the existing entry point in:

`/home/john/creality_scanner_native/gui_python/pika_preview.py`

Add an explicit reconstruction choice:

- Existing laser-plane preview.
- Experimental stereo preview.

Show:

- Rectified IR views.
- Depth/confidence visualization.
- Reconstructed cloud.
- Calibration source, validation status, and rejection reasons.

Run reconstruction off the GUI thread, with cancellation and protection against stale results.

__Acceptance:__ opening a qualified recording produces the same geometry as the offline tool; invalid calibration gives an actionable error; existing laser previews still work.

---

## 6. Integrate live stereo into the active engine

The active app uses the Rust/C++ engine, so this must go beyond the legacy CMake backend.

Integration points:

- `/home/john/creality_scanner_native/hw_cpp/src/PikaSensor.cpp`
- `/home/john/creality_scanner_native/engine_rust/src/pika.rs`
- `/home/john/creality_scanner_native/engine_rust/src/hw.rs`
- `/home/john/creality_scanner_native/engine_rust/src/lib.rs`
- `/home/john/creality_scanner_native/engine_rust/build.rs`
- `/home/john/creality_scanner_native/all3dscan_engine.pyi`

Keep acquisition separate from decoding, use bounded queues, and discard stale work rather than accumulating latency. Preserve metadata association, settling checks, and emitter shutdown behaviour.

Audit the point/depth validity contract through normals and fusion so the float XYZ, organized depth, and confidence masks remain consistent.

__Acceptance:__ live and replayed input agree; mode changes invalidate stale calibration/results; disconnects stop decoding and clean up safely. Benchmark CPU performance before considering CUDA.

---

## 7. Enable scanning, registration, and surface reconstruction

Feed accepted stereo frames into the existing registration and fusion pipeline.

- Reject frames with insufficient geometry or poor tracking.
- Never integrate a frame using an untrusted pose.
- Validate a stationary accumulation, then a short moving scan.
- Verify saved scans, reload, meshing, and export.
- Enable Pika scanning in `/home/john/creality_scanner_native/gui_python/scanners.py` __only after end-to-end acceptance__.
