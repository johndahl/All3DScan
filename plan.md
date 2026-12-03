# Pika Scanning — Plan

Updated 2026-12-03. Companion to `progress.md`, which carries the evidence
behind every claim below; this file only says what is decided, what is done,
and what comes next. When the two disagree, `progress.md` wins.

## Status: milestones 1–4 done or bench-qualified; milestone 5 is the gate

The active line of work is **laser-line scanning** on the Creality Pika
(`2bc5:0c0b`). Depth on flat targets is measured and validated; shape
tolerance is the open problem; nothing beyond offline reconstruction is
built yet.

| Milestone | State |
| --- | --- |
| 1 Evidence and baselines | **done** — baselines recorded, captures in `captures/`, fixtures in `tests/fixtures/pika/` |
| 2 Reliable laser-mode session | **bench-qualified** except the mid-stream cable-pull case, which needs a hand on the cable |
| 3 Data and timing model | **done** — framing, replay, observation grouping, exposure tag; controlled distance scenes (`captures/m4`) closed the bench half |
| 4 Calibration for reconstruction | **validated on flat targets** — held-out 250 mm recovered to 4.52 mm worst (per-line median) against a 10 mm tolerance fixed before the sweep; repeat-to-repeat bars 0.045–0.245 mm. An earlier 3.17 mm claim is withdrawn (the fit merged two different physical laser lines). Still open as *measurements*: the lateral-span check and a sweep taken end-to-end by `pika_collect_distance.py` itself |
| 5 Laser depth offline | **in progress** — `pika_depth.py` reconstructs a distance the fit never saw and validates it; **not qualified**: no stepped or curved target reconstructed, no observation rejected on purpose, lateral scale unmeasured (XYZ provisional where depth is right); the float-millimetre audit of the `u16` depth path is **done** (2026-12-03) and fixed one silent-cast defect in `Fusion.add` |
| 6 Native Pika sensor backend | not started |
| 7 Tracking on laser data | not started |
| 8 App workflow | not started (the window previews one recorded capture; that is all) |
| 9 Fusion, meshing, saving, export | not started |
| 10 Qualification, then `2bc5:0c0b` into `DRIVABLE` | not started |
| 11 POP 4 GPU depth decoding (parallel track) | not started — Vulkan-first so the Adreno X1-85 in the dev laptop decodes POP 4 depth; CUDA kept |

## Key finding (settled, keep for context)

The Pika is **structured light**, not passive stereo: one active IR camera
plus a projector, with a projector-to-camera baseline of 67.9 mm (property
4026). The param store's "IR_R" is the projector model. The three work modes
are Laser Lines Scan, Speckle Scan, Factory Calibration; there is no stereo
mode and the dual-camera properties are refused on the live unit. Evidence in
`progress.md` and `docs/protocol/RE_NOTES.md`.

## Superseded: the speckle self-calibration approach

The plan this file carried until 2026-11 was a speckle-correlation approach
(`pattern_reference_from_plane` / `depth_from_pattern_reference` in
`tools/pika_stereo.py`, `--self-calibrate`). It is code-complete and still
passes its tests, but the laser-line path superseded it: the line fit gives a
calibration that scores itself against held-out distances, which speckle
correlation never did. **Parked, not deleted.** Revisit only if the line path
fails milestone 5's shape gates and speckle's wider coverage is needed.

## Why shape is the hard part (2026-11-27, diagnosis settled)

On non-flat surfaces the laser lines bend toward horizontal in the frame, and
the production tracer (`trace_lines` in `tools/pika_scene.py`) models each
line as one column per row with a band-max profile — a bent line smears into a
plateau and is **not detected at all** in the bending region. On the curved
capture `/tmp/curved` the band tracer recovers 3 of 7 lines. This is
representational, not a tuning gap: lowering `TRACE_MIN_SPAN` trades one
failure for another and was reverted.

The answer, built and gated through increment F:

- **Increment A** — `ridge_points()`: 2-D Hessian ridge detector,
  orientation-agnostic, localizes a bent line where band-max cannot.
- **Increment B/C** — `link_ridges()` / `trace_curves()`: chain ridges into
  curves. On real speckle the chains fragment at speckle dropouts; kept as A/B.
- **Increment D** — `follow_curves()`: active-contour following, steps along
  the running direction, searches across the line's normal, jumps speckle
  gaps. On `/tmp/curved`: 7 line positions recovered vs the band tracer's 3.
- **Increment E** — `_merge_overlapping()`: 15 overlapping follows collapse to
  7 clean curves, one per line.
- **Increment F** — the triangulation gate on the m4 ground-truth sweep (250 mm
  held out, 10 mm tolerance): band tracer 4.54 mm worst / 1577 points; curve
  tracer **4.70 mm worst / 3103 points (~2× density)**. Both validate. Required
  one fix: `FOLLOW_SEED_STRENGTH` 6.0 → 4.0 so all seven lines are recovered on
  every m4 repeat.

`summarize_patterns` / `analyze` / the CLI now carry a
`--tracer {lines,curves}` switch. **Production default is still `lines`.**
`/tmp/curved` itself is only a plausibility check through the m4 calibration
(different object/pose); the proof so far is that the curve tracer's output is
triangulation-usable on flat ground truth.

## Next steps

In order. Items 1–3 close milestone 4's measurement half and need the bench;
items 4–6 close milestone 5; item 7 decides the production tracer. Each bench
item below must be turned into the script-plus-instructions form required by
the standing rule before it is run; where the script does not exist yet, that
is the first work item of the step.

1. **Lateral span measurement** — close the calibration's own numbers
   (14.4–15.2 mm between neighbouring lines, 88.30 mm first-to-last at
   250 mm) against the target with a steel rule, pass to
   `--lateral-span-mm`. The disagreement is the focal length's error
   directly; until then XYZ is provisional and only depth is trusted.
2. **End-to-end sweep by the tool** — run `tools/pika_collect_distance.py`
   through the whole capture half (state check, control run, lit run) on a
   real bench; so far that code path has only ever run inside a test.
   `docs/PIKA_BENCH_PROTOCOL.md` says how, `docs/PIKA_BENCH_RESULTS_TEMPLATE.md`
   is the sheet that gets filled. Neither has been run.
3. **Close milestone 2's last case** — *prep done 2026-12-03*: BENCH-06 is
   written (criterion fixed before any pull: session ends `device-gone` with
   no traceback; post-replug audit reads every gate and every gate is 0) and
   the operator harness `tools/pika_cable_pull.py` drives it end to end —
   pre-audit, lit laser session as a subprocess, the pull prompt keyed to the
   session's own stream-open marker, the reconnect/udev-ACL wait, the
   post-audit, a verdict in `pull_record.json`. **The pull itself has not
   happened**: it needs two people and the unit. Milestone 2 keeps its
   asterisk until the run prints QUALIFIED. Also open: why an interior line
   drops out at 150 mm (column ≈448) and why a different one drops between
   repeats — that one is BENCH-03 and its commands are already written out.
4. **Increment G** — *done 2026-12-03, committed with this plan*: multi-hypothesis
   position decoding (`decode_line_identities`) replaced the trusted rank
   fallback; rank is now used only when the scene's identities are exactly the
   calibration's. The refused eight-capture m4 sweep decodes and validates at
   4.36 mm worst (`captures/m4/depth_calibration_decoded.json`). Residual
   ambiguity — an unknown-distance scene with two position interpretations is
   refused rather than resolved — is acceptable until step 5's shaped captures
   say whether it bites.
5. **Increment H + milestone 5's shape gates** — capture stepped and curved
   targets at known geometry (no such capture exists; everything on disk is
   flat), reconstruct them, and validate against the known shape rather than
   a single distance. Then: one observation deliberately rejected on purpose.
   *The float-millimetre audit of the engine's `u16` depth buffers is done
   (2026-12-03): every crossing walked, one real defect found and fixed —
   `Fusion.add`'s `depth_mm` silently cast float/negative inputs into u16
   (a -1 mm depth could be kept at ~65535 mm); the binding now demands u16
   and two tests pin it. Pika float depth does not cross any u16 buffer
   today.*
6. **Calibration coverage + Rust parity** — the fit uses 200/300 mm captures;
   widen. *The Rust half is done (2026-12-03): `engine_rust/src/pika_tracer.rs`
   mirrors `trace_curves` — ridge detector, follower and merge with the numpy
   conventions that make parity testable — exposed as `pika_trace_curves`, and
   pinned by 4 Rust tests plus 3 Python↔Rust parity tests (same tracks, mid
   within 0.5 px on the same frames). Widening the fit's distance coverage
   needs bench captures and is gated with step 5.*
7. **Tracer switch decision** — `trace_curves` passed the flat gate with 2×
   the points and comparable error, and it is the only tracer that sees bent
   lines at all. Make it the production default *after* step 5 shows it
   triangulates a known *shape*, with A/B comparison kept in production output.

Only after milestone 5 is qualified: milestone 6 (native sensor backend) and
onward. With increment G (step 4) closed, the gate on advertising scanning is
milestone 5's qualification — a rank mis-assignment is a wrong 3-D point, not a
cosmetic miss, and step 4 removed the silent path to one.

## Milestone 11 — GPU depth decoding for POP 4 (parallel track, Vulkan-first)

The dev laptop is a Snapdragon X Elite: measured on it, Vulkan 1.4.335 on an
**Adreno X1-85** through Mesa Turnip, plus llvmpipe as a software Vulkan
device. CUDA is not coming to this platform (no CUDA hardware on Snapdragon,
and the aarch64 CUDA toolchain targets NVIDIA Grace hosts only), so Vulkan
is the only GPU path here — and it is also the path that covers Intel GPUs
later (ANV/Intel ICD), while CUDA stays the NVIDIA-specific backend it
already is. The workload is the one already GPU-shaped: the SGM stereo
matcher in `src/decoder/Pop4StereoCuda.cu`, behind a backend seam that
reports `CUDA` or `CPU` (`Pop4DepthDecoder.cpp:860`) and compiled with
`--fmad=false` so GPU and CPU match bit for bit. That bit-equality contract
is what makes a third backend testable rather than hopeful.

Not SYCL/oneAPI: it does not run on this platform, it would rewrite the CUDA
file anyway, and it would not retire CUDA. Vulkan + CUDA + CPU, one oracle.

Subtasks, in order — each one lands green on its own:

- **11a Port the SGM pipeline to SPIR-V.** GLSL compute shaders mapping
  kernel-for-kernel to `Pop4StereoCuda.cu` (prepare, blur rows/cols, census,
  cost, 8-direction aggregation, right disparity, winner). Build stays
  optional-toolchain-shaped like the nvcc gate: compile GLSL→SPIR-V when
  `glslangValidator`/`shaderc` is found, otherwise use committed precompiled
  `.spv` blobs with a `cargo:warning` and a no-Vulkan stub. FP contraction
  must stay off so shader semantics match the `--fmad=false` contract.
- **11b Vulkan layer.** Minimal loader use (instance, pick a device with a
  compute queue — prefer the Adreno, allow llvmpipe explicitly for CI),
  persistent device buffers and host staging mirroring the CUDA path's
  persistent `cudaMalloc`.
- **11c Backend chain CUDA → Vulkan → CPU.** Generalize
  `isBuilt() && available()`; `activeBackend()` reports all three; a
  `ALL3DSCAN_VULKAN=0`-style escape hatch mirrors `ALL3DSCAN_CUDA_ARCH`.
- **11d Differential acceptance test — the milestone gate.** Disparity maps
  from the Vulkan backend must be **bit-identical** to the CPU matcher on a
  saved bench Y16 stereo pair, run under Turnip on the Adreno and under
  llvmpipe in CI (deterministic, no GPU required). This test is also what
  keeps the existing CUDA path honest: three backends, one oracle.
- **11e Performance pass on the Adreno.** Wall-clock decode time per frame,
  Vulkan vs CPU matcher, numbers recorded in `progress.md` before any tuning
  claim. Tuning candidates after measurement: subgroup ops in aggregation,
  workgroup shapes, 16×16 tiling in cost.
- **11f CPU matcher SIMD (helps every platform, bench-free).** Census
  transform first — it vectorizes unusually well (per-pixel compares packed
  per word: NEON `vcgt` here, AVX2 on future Intel x86), runtime-dispatched
  once at startup. While there, A/B the deliberate half-core OpenMP setting
  at `Pop4DepthDecoder.cpp:871` on 12 Oryon cores.

Definition of done: this laptop decodes POP 4 depth on its GPU with
disparity bit-equal to the CPU matcher, the CUDA path untouched and still
pinned in `tests/test_pop4_protocol.cpp`-style tests, and the numbers
measured on the Adreno are on the ledger.

## Test baselines to beat

- `tests/test_python_tools.py`: 396 green (was 395 before increment F's gate test)
- `build/` `ctest`: `unit_tests` + `python_tools` passing (65 C++ cases, 6621 assertions)
- `gui_python/tests`: 235 run, 0 failed, 4 skipped (as of 2026-11-23)
- `gui_python/app.py --smoke-test` under `QT_QPA_PLATFORM=offscreen`: exit 0

## Standing rules for this work

- Every distance claim names its capture, its tolerance fixed in advance, and
  which distances were held out. A fit that cannot defend its line identities
  refuses the sweep instead of reporting a number (this withdrew the 3.17 mm).
- A tool that exists is not a milestone that is qualified. The capture path
  runs on the bench, not only inside a test, before the milestone moves.
- Bench hygiene per `docs/PIKA_BENCH_PROTOCOL.md`: leave the unit in a known
  mode with every emitter gate at 0 and exposure at the device default.
- **No bench test runs without a written, script-driven procedure.** Before
  anyone stands at the scanner, the test needs: (a) a Python script that
  drives it end to end — audit, capture, measurement, scoring — from the
  project's own tools (`pika_state.py`, `pika_session.py`,
  `pika_collect_distance.py`, `pika_scene.py`, `pika_depth.py`, and new
  drivers under `tools/` when none fits); and (b) numbered instructions in
  `docs/PIKA_BENCH_PROTOCOL.md` saying how to run it: rig setup, the exact
  commands, what to record as read, the pass/fail criterion fixed in advance,
  and where the results sheet goes. A person with a steel rule may supply a
  reading no script can take — that reading is still recorded inside the
  script's procedure, with the script doing everything it can around it.
  A measurement that cannot be expressed this way is not a milestone gate
  yet; it is an experiment to design first.
