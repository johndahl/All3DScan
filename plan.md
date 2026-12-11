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
| 12 Two-camera stereo rig | **done** (section below) — store calibration + `pika_stereo.rs` primitive, golden-pinned; drive-down items 6, 7, 9, 10 remain open |
| 13 Line stereo (second depth channel) | **in progress** — section below; the current single-camera fan mode is kept untouched |
| 11 GPU compute for the Pika pipeline (Vulkan-first) | 11a, 11b done; 11c closed as a measured null (real Pika `Fusion::add` is 1.2–3.1 ms, downsample 0.13 ms — the 320 ms figure was a mock artifact, see `progress.md` 2026-12-04); tracer CPU work landed (arena + f32, 51→33 ms/frame); 11d (ridge on GPU) re-scoped by step 8: the ridge stage is now the 80 ms scale-space ladder, not the 24 ms single-sigma detector (`progress.md` 2026-12-05) |

## Key finding: two IR imagers (settled - the operator is right)

The Pika is **structured light**: one DOE projector fan, **two IR imagers**
behind the three front windows, and one RGB camera. The two IR cameras are a
**real stereo pair** with a ~67.8 mm baseline - the param store's IR_L/IR_R
extrinsics, and property 4026's `baseline_mm -67.9075` is that same IR-IR
baseline (its sign is a convention, not a second projector baseline).

Measured, not inferred (`progress.md` 2026-11-27 lens-occlusion and finger
parallax; 2026-12-04 raw-frame re-test):

- **Lens occlusion.** Covering the left IR window drove metadata slot 3340 dark
  (4 lit / 11 dark) while slot 3084 stayed lit (12 lit / 3 dark). Two separate
  imagers: the darkening is spatial and independent of the exposure field, so it
  is not two exposures of one sensor.
- **Finger parallax.** A finger moved in front of one camera changed only that
  buffer, never both - two spatially-separated viewpoints, i.e. a baseline.
- **The baseline triangulates.** `captures/bench08/stereo-200` through the
  IR-IR rig replays to **200.05 mm at 99% coverage** (typed 200 mm); the
  reversed camera order collapses to 503 mm. The pair is real, and its identity
  is settled by content, not by the noisy slot tag.

**The line-set separations are stereo disparity, not projector phases.** The
two buffers' line sets sit ~426 px apart at 150 mm, ~287 px at 200 mm, ~29 px
at 400 mm. That shrink-with-distance was once read as proof against a baseline,
but the argument assumes a *parallel* rig. This rig is **toe-in**: its optical
axes cross near ~425 mm, so disparity runs as `B*fx*|1/Z - 1/Z_cross|` - zero at
the crossing and growing to either side - which is the measured shape. The
decisive point is empirical regardless: a "two phases of one sensor" stream does
not triangulate to the typed distance through a two-camera rig, and stereo-200
does.

**Withdrawn, corrected here.** The 2026-12-04 claims that "our measurements no
longer separate two-imager from one-imager-with-two-exposure-phases," that "the
stream alternates two projector line-sets, not two camera views," and that "IR_R
is the projector model / one IR camera" were wrong. IR_R is the second physical
imager. What genuinely stands: depth in laser mode is **active** fan-plane
triangulation; the modes are Laser Lines Scan / Speckle Scan / Factory
Calibration; DUAL_CAMERA_PARAMS (4045-4047) is refused on this firmware; and the
fan-fit-vs-tape disagreement (~7 mm) is the provisional error bar on the only
working depth scale.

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

1. **Lateral span measurement** — **dropped by the bench operator
   (2026-12-04)** after two gauge attempts failed on imaging physics
   (tape/ink invisible in IR, card-tilt shadows) - see the BENCH-01 run
   log in `docs/PIKA_BENCH_PROTOCOL.md`, which stays as evidence. The
   consequence stands and is not retired with the test: XYZ stays
   provisional and only depth is trusted, because no measurement has ever
   audited the lateral scale. What the aborted run did bank: observed
   outer-line separations ~1.4% wider in pixels than the fit predicts at
   any distance, and a 193 mm triangulation depth where the rule reads
   200 mm - both unresolved. If anyone ever revisits it, the flush-paper
   strip gauge is the designed path.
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
   repeats — BENCH-03 **ran 2026-12-03 and did not reproduce it**: 7/7 lines
   in all six cells, verdict *finding* (run log in the protocol). What the
   matrix did surface, per frame: **the projector alternates two line
   groups between frames** — L (seven lines, the calibrated set) and R
   (five lines, never calibrated), each frame one group clipped at 240;
   m4 showed L only, alternating with dark frames, same request. Frame
   means fake a twelve-line pattern (this log fell for it twice). Ghosts
   are optical and ~10× weaker than true lines. Selection must be per
   frame, grid-based (calibrated projector angles) and intensity-classed —
   the operator's rule and the evidence agree.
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
   implements `trace_curves` — ridge detector, follower and merge — exposed as
   `pika_trace_curves`, and pinned by 4 Rust tests plus 3 Python↔Rust parity
   tests (same tracks, mid within 0.5 px on the same frames). It was written
   mirroring numpy's internal conventions; the language-of-record rule
   (2026-12-03) retires that: the Rust implementation stands on its own,
   parity stays in consumer units, and its performance is no longer held to
   numpy's loop order.* Widening the fit's distance coverage
   needs bench captures and is gated with step 5.*
7. **Tracer switch decision — a phase switch, not a stage swap** —
   `trace_curves` passed the flat gate with 2× the points and comparable
   error, and it is the only tracer that sees bent lines at all. Make it
   the production default *after* step 5 shows it triangulates a known
   *shape*, with A/B comparison kept in production output. But "make it
   the default" must not mean swapping `pika_trace_curves`/
   `pika_measure_pattern` into the Python `summarize_patterns` chain
   stage by stage — that puts Python and Rust in alternation inside one
   process (copy at every crossing, behaviour split across two files).
   The switch is the reconstruction phase moving to the engine whole:
   one entry point taking raw periods plus the calibration JSON and
   returning the cloud — difference, summarize, identity decode,
   triangulation, all in Rust — with the Python chain retiring as the
   prototype in the same step. Half of that entry point
   was missing until the same day it was half-built: both halves now
   exist,
   `pika_summarize` (difference→scene summary, whole-summary parity
   gated 2026-12-03) and `pika_reconstruct` (the phase whole: the same
   periods plus a calibration in, points or a reasoned refusal out —
   identity decode and triangulation included — whole-reconstruction
   parity gated on the m4 capture for band and curves, with and
   without a tape distance, refusal texts compared character for
   character, 2026-12-03). What is left is the switch itself, and it
   waits on step 5.
   *Correction the same day:* that sentence conflated two switches.
   The **implementation switch** — the phase moving to the engine while
   the decisions stay identical, band tracer and all — is gated by
   whole-reconstruction parity, and that parity had already passed.
   It is done: the live Pika view runs `engine.pika_reconstruct`
   (2026-12-03, `progress.md`). What still waits on step 5 is the
   **tracer decision** — making curves the default, live or otherwise.
   One flag (`tracer="curves"`) is wired but not flipped.
   *Step 5, first attempt (2026-12-04):* the first shaped-target capture
   (BENCH-07 - a 40 mm sphere, nearest point taped at 175 mm) could not
   make the decision. The ball is lit and detected (4 arcs in every
   observation), but the arcs die in the ridge detector (Hessian
   strength 4.85 vs the 5.03 seed floor), then would die again at
   `min_length` and the follow window; the reconstruction returns only
   the wall. The prereqs are steps 8-10; the decision waits for step 11.
   Driver and full run log: `tools/pika_shape_test.py`, BENCH-07 in
   `docs/PIKA_BENCH_PROTOCOL.md`.
   Fitting the calibration (`--fit`,
   cross-validation) stays Python: it is bench harness, and its JSON is
   a pipeline *input*, not a pipeline stage.
8. **Step 5 prereq A — ridges at every line width (scale-space ridge
   detection)** — **DONE 2026-12-05** (Python + Rust mirror + parity;
   numbers in `progress.md` same date). Implemented as planned: sigma
   ladder (1.4/2.0/2.8), per-pixel best on sigma^2 * lambda, and the
   amplitude question (`amp_floor`, light units) separated from the
   curvature question (`RIDGE_MIN_STRENGTH` 1.0, shape units);
   `FOLLOW_SEED_STRENGTH` 4.0 → 2.5. Gate outcomes: ball fixture went
   from 0 to 9 curve chains, of which two are 315/331 px ball arcs —
   detection is no longer the blocker, the refusal now is the identity
   ranker (step 10). m4 wall: same 7 identities, coverage doubled,
   plane rms within ±0.24 mm. BENCH-03: lines mode unchanged; curves
   mode recovers the 6th/7th fan lines previously pruned at column
   ~706, arriving split at occlusions (step 9's breakpoint gap, now
   visible as data). Cost, stated: ridge 24 → 80 ms, trace total
   33 → 88 ms in Rust; a fused multi-kernel conv pass
   (`convolve_axis_multi`) bought back ~9 ms; down-sampling the coarse
   rungs is the CPU-side follow-up. The original text follows.
   — the ball capture killed the arcs at the ridge detector,
   measured 2026-12-04: the arcs' Hessian strength maxes at 4.85 and the
   seed floor is `max(RIDGE_MIN_STRENGTH, min_signal)` = 5.03. The floor
   is dimensionally wrong - it compares a curvature (levels/px^2) to a
   signal level (levels) - so any line wider than ~3 px is penalised
   quadratically for being wide, and a line lit at a grazing angle (a
   curved surface) is soft AND dim. What the literature does (named from
   established work, not fetched this session):
   - Steger (PAMI 1998), "unbiased detector of curvilinear structures"
     - already the shape of our detector, but run at ONE sigma;
   - Lindeberg's scale-space result: sigma^2 * lambda is the
     scale-normalised, width-comparable ridge strength - run the Hessian
     over a small ladder of sigmas and gate on the normalised value, not
     the raw one;
   - the laser-stripe-centre survey literature (Petkovic et al. 2013)
     classifies the alternatives (threshold, matched filter/correlation,
     parabolic, Gaussian, Steger); matched-filter extraction is the
     known robust answer for wide soft stripes.
   Implementation (Rust is the record: `engine_rust/src/pika_tracer.rs`,
   with the Python prototype chain kept for A/B): a sigma ladder
   (1.4/2.0/2.8), scale-normalised strength, and the amplitude question
   (is there enough light?) separated from the curvature question (is
   there a ridge at this width?) - each with its own threshold stated in
   its own units. Gates, fixed before readings: the ball fixture
   (`captures/step5-ball/`) yields >= 4 ridge chains in the ball region
   (currently 0); the m4 wall scene yields the same 7 tracks with
   positions unchanged within the existing parity tolerances; BENCH-03
   cells A-F keep their fan/ghost behaviour (the ghost rejection lives
   downstream and must not move).
9. **Step 5 prereq B — following curves: tangent stepping and a
   breakpoint policy** — **DONE 2026-12-05** (Rust record + Python
   mirror + parity; numbers in `progress.md` same date). Implemented:
   `FOLLOW_MAX_GAP` 3 → 12 steps (~24 px along the line, about eight
   widths of a 3 px line - speckle jumped, silhouette occlusions stay
   beyond it BY DESIGN and are closed by step 10's identity, not by
   blind extrapolation); the search gate widens one px per two missed
   steps to at most +4 during extrapolation; `min_length` default is
   now EIGHT OF THE SEGMENT'S OWN MEDIAN LINE WIDTHS (floor 8 px), not
   a quarter of the frame; and every track carries `breaks` -
   [row_a, col_a, row_b, col_b] pairs read off SAMPLE spacing (a
   normal step can move at most step+search, so anything wider
   brackets a stretch that was only extrapolated, never measured).
   No interpolated points are ever emitted across a break - the
   follower advances its prediction but emits nothing until it
   re-lands on light. Replay outcomes on existing fixtures: ball scene
   - arcs (ids 1,3: 315/331 px, width 5) unchanged, wall tracks still
   END at the ball silhouette (gaps beyond the policy, left as step 10
   will close them by identity), and short segments (134-195 px) that
   the old 240 px rule deleted now survive; m4 wall - 3210 points at
   200 mm vs 3206 at step 8, all 7 identities, positions unchanged;
   BENCH-03 cell E - the line at column ~610 that step 8 replayed as
   three split tracks is now ONE track (rows 1-952) with its occlusion
   jumps recorded as breaks. Tests: two new Rust unit tests (occlusion
   break → one track, one recorded break, nothing inside the gap;
   short wide blob dropped and short narrow line kept by the width
   rule), one new Python<->Rust parity test (breaks agree to 0.5 px),
   parity comparator tiered to carry `breaks` at 0.5 px. Original text
   follows.
   With seeds present, two further limits bite
   (measured on the same fixture): `min_length = 0.25 x extent` deletes
   every ball arc (they run 100-180 px), and the follow window (+/-4 px
   per 2 rows) caps slope near 2 px/row, less than an arc's ends need.
   Standard practice, again named from the literature: predictive
   tracking - step along the LOCAL tangent, not along rows; predict the
   next position from the local direction (constant-velocity model in
   tracking terms, Bar-Shalom; the weld-seam tracking literature is the
   industrial cousin), and widen the search gate by prediction
   uncertainty rather than by a constant. Breakpoints: a line that
   JUMPS discontinuously is an occlusion edge - a real feature of the
   scene, not a gap to interpolate. The policy to state and implement:
   close the segment at the break, re-acquire downstream as a NEW
   segment of the SAME line identity if the tangent extrapolation finds
   it inside the gate, otherwise start a new candidate; never emit
   interpolated points across a breakpoint. `min_length` becomes a
   per-segment minimum sized in line widths (a segment must span >= 8
   widths to measure a position honestly), not a fraction of the frame.
   Also model-free curve tracing for laser triangulation (Sudarsino &
   Verbeek 2002) is the direct published precedent for following
   triangular-range curves without assuming their shape. Same gate
   discipline: Rust first, Rust unit tests (synthetic arcs, silhouette
   jump, arc-length stepping), Python<->Rust parity in consumer units
   (0.5 px / 1e-6 slope as today), and the ball fixture shows wall
   segments ending at row ~510 and arc segments STARTING as separate
   tracks.
10. **Step 5 prereq C - per-track identity at the track's own depth** -
    **DONE (2026-12-05, implementation + validation).** increment G
    decodes identity against the calibration predicted at one scene
    distance. A ball + wall scene has two surfaces in one frame: wall
    tracks at ~330 mm and arcs at 175-215 mm, both legal instances of
    the SAME fan lines. The decode runs the order-preserving walk
    repeatedly, one surface per round (`match_tracks_multi_surface`,
    `engine_rust/src/pika_reconstruct.rs`, Python mirror in
    `tools/pika_depth.py`); a round's median implied depth must sit
    inside the supported range with slack ABOVE only - the line/depth
    alias (line j at d sits exactly where line j+1 sits at 1/d' = 1/d
    + spacing/|c1|) always lands NEARER than what it aliases, so a
    below-the-floor median is the aliasing the range gate exists to
    stop, and a synthetic three-line fixture proved a two-sided
    widening lets it through.
    Gates, all met: the ball fixture
    (`captures/step5-ball/depth_calibration_m5curves.json`, built
    reproducibly with the new `pika_depth.py --tracer curves`) decodes
    wall AND nearer-surface tracks to shared line identities, 11/11
    tracks, ~1000 points, in BOTH implementations to within the
    standing parity tiers (`MultiSurfaceReconstructParityTests`); the
    six refused windows of the shaped-scene live session
    (`debug_logs/live-2026-12-04-182316`, "traced line-7, line-8,
    which the calibration has no fit for") all reconstruct on replay -
    9-10 tracks matched, 1,900-2,400 points each, the object face at
    180-230 mm across all seven identities and the wall NAMED (which
    is what let the nearer surface decode) with its own points
    honestly out-of-range above the calibration's 320 mm ceiling; and
    m4 (flat, single surface) is unchanged - the strict walk still
    answers single-surface scenes bit-for-bit, and every m4 parity and
    bench number stands.
    The refusal text also changed: an unplaceable extra track is now
    refused as "no surface the calibration can name fits it", and a
    scene whose strict walk half-matched is no longer committed on
    partial credit from a global tolerance (the rounds start clean,
    because a nearer surface's tracks can join the wall's offset 30 px
    away under half-spacing and be misnamed).
11. **Step 5 re-run and the tracer decision** - only after 8-10: re-run
    BENCH-07 on the ball (scoring already in `tools/pika_shape_test.py`:
    a sphere cluster must EXIST, then radius vs known diameter - the
    scale-tolerant check - then front pole vs tape), plus a gentle-curve
    target (a cylinder - separates "fan gate over-removes" from "ridge
    detector starves") and a step edge (tests the breakpoint policy as
    output: two segments, no interpolated points). Then, and not before,
    the step 7 tracer decision can be made on shape, not on starvation.
    The fan-phase gating itself stays at observation level as designed
    (it fixes the alternating fans); the correction measured today is
    that in one-group scenes it never touched the traced image, and the
    starvation claim in the first BENCH-07 log named the wrong stage -
    the ridge detector was the gate that mattered here. Superseded
    wording, same day later: the "alternating fans" are the two
    projector pattern phases (sets A/B, slot-tagged - see the BENCH-08
    part 1 finding). The filter's behaviour was right all along (one
    phase per fit is exactly what the fan calibration needs); only its
    label was wrong, first "fans", briefly "cameras", now measured as
    pattern phases.
    *Status 2026-12-05: scorer built, first (diagnostic) score in.*
    `tools/pika_shape_test.py` now scores sphere/cylinder/step with
    tolerances fixed in its docstring before any reading, and handles
    the mixed cloud step 10 created (apex-seeded attractor search: a
    free Kasa lands on a silhouette-blend attractor - measured).
    Re-scoring the 2026-12-04 capture (no new bench time): curves
    gives a sphere R = 19.63 mm against the known 20 mm, 204 inliers
    within 0.5 mm, pole 9.1 mm from the keyed placement; lines gives
    no material in the front band at all. The bench verdict needs the
    operator run: BENCH-07 part 2 in `docs/PIKA_BENCH_PROTOCOL.md`
    (numbered, tape-read distances, optional tube and box for the
    cylinder/step gates). The fixture artifact also carries intrinsics
    now (stereo store ir_left, via `--intrinsics
    resources/pika_stereo_store.json`) so reconstructions emit XYZ;
    the store-vs-4027 cx disagreement (645 vs 518) is recorded in
    `pika_depth.load_intrinsics`.

12. **BENCH-08 - reference plane and depth scale** - *part 1 run and
    closed falsified (2026-12-04): the procedure's premise (slot-to-slot
    offset = stereo disparity) is wrong; the offsets are projector
    pattern separations converging near 425 mm. Run log in
    `docs/PIKA_BENCH_PROTOCOL.md`.* The reference-plane offset and the
    depth scale are still unmeasured; fan-fit remains the only working
    scale, provisional against the tape by ~7 mm. Next design, before
    any absolute-depth or two-channel claim:
    (a) probe line-mode semantics - **run (2026-12-04, same evening):
    no line-mode lights one 7-line set alone. line-mode-1/-2 light a
    diffuse glow in one stream each (mode-relative), line-mode-4/-5
    nothing, line-mode-6 a saturating whole-field flood; laser1/2/3
    each light one stream diffusely. The reading drawn from this
    ("one imaging path, the two-imager model dead") was WITHDRAWN
    the same night: the vendor manual documents 3D Camera x2 + one
    DOE projector, and one stream at floor while the other reads
    ~60 is compatible with toed-in cameras of partly distinct
    fields of view**;
    (b) cover tests - **run: covering a side window blacks that
    stream outright (a hand over a LENS - that stream is the camera
    behind that window); covering the middle kills every line of
    both sets, visible on the wall with the operator's own eyes (the
    projector aperture). The manual's component list agrees: DOE
    Projector x1, 3D Camera x2, RGB Camera**;
    (c) per-phase known-distance runs for the reference plane, now
    also pinning the stereo pair: the A/B set offsets are disparity
    of one DOE pattern between the two cameras (426/287/29 px at
    150/200/400 mm; a parallel 67.78 mm baseline does not fit, a
    toed-in pair converging near ~425 mm does qualitatively - the
    exact baseline/convergence is an open calibration fit).
    Two-channel triangulation of arcs (stereo x fan-plane) is OPEN
    again, the two channels agreeing as a built-in validity check;
    detection at the ridge detector remains the blocker. The follow-
    on work - and the store-parameter confirmation measured the same
    night - is tracked as Milestone 12.

Only after milestone 5 is qualified: milestone 6 (native sensor backend) and
onward. With increment G (step 4) closed, the gate on advertising scanning is
milestone 5's qualification — a rank mis-assignment is a wrong 3-D point, not a
cosmetic miss, and step 4 removed the silent path to one.

Off-plan, done 2026-12-09: the Pika's colour camera joined the app — a pane
beside the infrared feeds and a `color.jpg` beside every debug-log recording
(evidence and measurements in `progress.md` same date; the protocol finding in
`docs/protocol/RE_NOTES.md`). One follow-up came out of it and is not built:
a tool that opens a recording's `color.jpg` beside its frames, and the DE→RGB
extrinsics that would one day overlay colour on depth are unused.

## Milestone 12 - two-camera stereo: driving down the 2026-12-04 consequences

Closed the same night (full ledger in `progress.md`; do not re-litigate
from this section):

- the vendor manual's component list: 3D Camera x2 + DOE Projector x1
  + RGB Camera x1; side windows are the cameras' lenses, the middle is
  the projector aperture (cover runs agree);
- the A/B line sets are ONE DOE pattern seen from both cameras - the
  set offsets are disparity: 426/287/29 px at 150/200/400 mm;
- the param store's IR_L/IR_R intrinsics and t=(-67.78, 0.23, 4.92)
  mm, with yaw +8.2 deg fitted, predict all three offsets to rms
  3.4 px; zero-disparity near 455 mm; the 150 mm 426-vs-601 pairing
  ambiguity resolves toward 426 by prediction.

Drive-down list, dependencies at the foot:

1. [x] **Fresh param-store dump** (2026-12-05, this session): the unit
   was on the bus; `pika_param_store.py --device` read 150 pages to
   `scratchpad/paramstore-2026-12-05/`. Decode reproduces the November
   values within float32 rounding (IR_L fx 1498.5554, IR_R cx 648.2990,
   baseline 67.836 mm where November recorded 67.78), so every use of
   the store downstream rests on a current read.
2. [x] **Preview panes named and ordered by camera, not by level**
   (this commit): with the device's tags present, the top pane is the
   left-window camera (tag 3084, behind-view convention) and the
   bottom the right (tag 3340); unlabelled periods fall back to the
   level/arrival logic unchanged. `test_app` pins it.
3. [x] **Tag-to-camera convention: established by fit, cover run
   demoted to a formality** (2026-12-05): the disparity field of three
   captures (150/200/400 mm, `scratchpad/stereo_field_fit.py`) was fit
   with the fresh store's intrinsics+extrinsics and ZERO free geometry
   - only each wall's plane free. Tag 3084 = store **IR_L**, tag 3340
   = store **IR_R**: rms 1.29/0.75/0.72 px this way, 135/51/5.4 px the
   other way. The store names cameras from the scanner's own point of
   view, so IR_L sits behind the window on the scanner's left - the
   right-hand window when facing the device - which agrees with the
   November cover test ("covering the left lens, facing the scanner,
   darkened 3340"). One row, one convention, recorded in
   `resources/pika_stereo_store.json` and `engine_rust/src/pika_stereo.rs`.
   The operator cover run (cover the RIGHT window from behind, expect
   tag 3340 to black) remains worth one minute but no longer gates any
   artifact - the fit decided it on data already captured.
   **Measured alongside, and consequential: at 400 mm the slot tag
   stops tracking which camera an image came from** (content under
   tag 12/4 and 4/12 at 400 mm, 14/2 at 200 mm, 16/0 at 150 mm -
   coupling loosens with distance). Tag-based camera identity is
   safe only at short range; content-based grouping worked at all
   three and is what the fit used.
   **Correction (2026-12-07, progress.md fourteenth): the tag is never
   a camera key, at any range.** The coupling recorded above is
   capture-specific, not distance-specific: m4/flat-150mm is 16/0 but
   bench10-walk/flat-150mm - same nominal distance - is 10/6, and the
   coupling direction inverts between 150 mm (bit0 with 3340) and
   200 mm (bit0 with 3084). The reliable key is the exposure BIT
   (field 4): the line set follows it with zero exceptions in every
   (tag, bit) cell of every capture, and same-bit frames are
   pixel-identical whatever the tag (MAD 0.19 vs 0.18 repeat noise).
   The fit's tag-to-camera assignment was right for its captures because
   the tag majority happened to align with the bit there; pin camera
   identity by bit plus the store's column prediction, never by the tag.
4. [x] **The across-column spread disagreement: CLOSED as a scratch
   measurement artifact, not a hardware one** (2026-12-05). The "model
   ~42 px vs measured ~9 px" pair was my own: the 42 came from a
   single-median yaw fit evaluated over a column range the captures
   don't cover, and an earlier ~9 px came from rank-pairing line lists
   through a ghost line (rank-shifted by one 88 px pitch). Fitting the
   full field - per line, per row band, ghost-tolerant pairing - the
   same store numbers that win item 3 leave rms 0.72-1.29 px across
   all three captures at the model-predicted spreads (~10-12 px at
   200 mm, measured per band 6.3-10.9). The extrinsic reading stands.
5. [x] **Per-camera calibration in the pipeline** (2026-12-05):
   reconstruction routes a scene to one camera's half and names it.
   Python (`reconstruct` + `_camera_sub_calibration`) and Rust
   (`reconstruct_scene`, `camera` key in the PyO3 output) pick the
   same camera by the same rule (points, then matched lines, then
   file order) - pinned by a cross-language parity test, not just a
   Rust unit test. Grouping is by metadata TAG, never by fan grid
   (measured: at 300 mm one grid absorbed both cameras, tag
   agreement 0.667). The artifact `captures/m4/
   depth_calibration_percam.json`: IR_R scored (fitted 150/200/300,
   250 held out, rms 3.65 mm), IR_L no-holdout (only two distances -
   the m4 repeats alternate camera tags, so no single camera has
   enough distances for fit plus holdout). That ceiling is a bench
   coverage gap, not a code gap: it falls to item 6, not to more
   fitting.
   **Correction (2026-12-07, progress.md fourteenth): the grouping key
   is wrong, and it is the root of the IR_L ceiling.** Group by the
   exposure BIT, not the tag. Worse, `observations()` labels bit1
   "lit" / bit0 "ambient" and `analyze` differences them
   (camera-against-camera), so the per-camera fits are built from one
   buffer per period (bit1) split by a noisy tag - the left camera's
   (bit0) frames are discarded and each "per-camera" calibration is a
   tag-split mixture. Grouped by bit, each camera has its own frame at
   every distance the walk visited, so BOTH cameras get a fit and a
   holdout; the ceiling is a grouping-key gap, fixed ahead of item 6's
   z0 work. The fix is not local to `summaries_by_camera` - per-camera
   analysis needs each buffer as an independent single-camera frame, so
   it touches `observations()`, `analyze`'s difference, the artifact and
   its tests, plus a refit; it gets its own commit with pins.
   Store half: `resources/pika_stereo_store.json` +
   `pika_stereo.rs`. Tags still mislabel cameras at long range
   (item 3's consequence); live routing argues from content, and
   the per-camera FITS group by tag with that caveat recorded in
   `summaries_by_camera`.
6. [ ] **Honest-distance walk** - now written as **BENCH-10** in
   `docs/PIKA_BENCH_PROTOCOL.md` (drivers exist:
   `pika_collect_distance.py` + `pika_depth.py --per-camera`). The
   2026-12-05 BENCH-07 re-run refused on its 8th track - a genuine
   physical line 7 the flat-card calibration never saw (m5-sweep
   captures trace exactly 7 lines at every distance) - so this walk
   also names lines 7+ and gates on line coverage at every
   placement. (folds BENCH-02's tape caveat into
   BENCH-08 (c)): distances typed AS READ, per camera, several
   placements; derive each camera's housing-face-to-camera-plane z0
   (the ~7 mm reference ambiguity lives here), re-fit yaw and z0
   against measured, and only then write a per-camera
   `depth_calibration`. Provisional from the item-4 fit already: the
   camera plane sits ~2-3 mm inside the face the tape touched (fitted
   z0 minus tape at 200/400 mm; the two reads agree with the tape to
   3.0/2.0 mm without any fitted depth). Gate: z0 measured rather
   than scanned, rms stated before the artifact exists, and the
   artifact names the cameras by confirmed tags (item 3 first).
7. [ ] **Two-channel triangulation gate** - after step 8 (ridge
   detection) yields arc seeds: triangulate arc pixels by stereo
   AND by fan-plane; agreement is the built-in validity check, with
   its tolerance fixed BEFORE the capture. The capture is the
   BENCH-07 re-run with the ball centred so arcs sit in both
   cameras' bands. The stereo half of the primitive is now in the
   engine (`pika_stereo::triangulate`): it returns the ray-gap as
   its own consistency signal, and today's measurement pins what
   the gap means - off-epipolar (row) mismatches show up in it
   (10 rows ~ 1 mm, 100 rows ~ 10 mm), epipolar (column) mismatch
   does not, it moves depth instead. That is exactly the shape a
   two-channel agreement test needs.
   Payoff of item 6 now measures itself: the refusal census of the
   2026-12-05 live runs counted 23/55 out-of-range and 20/55
   line-7+ refusals, and out-of-range scenes now speak their own
   distance - the refusal names the middle of the inverted depths
   ("inverts at about 161 mm") and the gauge marker moves from the
   estimates with no cloud at all. The walk can be aimed by the
   gauge.
8. [x] **Label corrections** (commit `69cbd19`): fan-phase comments in
   `pika_scene.py` and `pika_summary.rs` relabelled "two alternating
   fans" -> "the two IR cameras' views of one DOE fan", with the
   tag-at-distance warning recorded. Labels only - parity unchanged.
9. [ ] **line-mode-3** (gate value 3) never ran: session exited 1.
   Parked unless mode semantics matter again.
10. [ ] **BENCH-09 - exposure sensitivity of the depth model**. Prices
   an exemption the operator has already made. Observed on the unit:
   every Pika illumination gate (3, 6, 152, 153, 156, 157, 158, 219,
   221) is boolean and no luminance register has ever been evidenced
   on the Pika (POP 4's `laserLuminance` is a different device, and its
   calibration-write paths are forbidden here), so the one writable
   light control is IR exposure 2026 (10..3000, step 10, default
   1000). Operator ruling, 2026-12-05: the light the scene carries -
   and on this unit the laser's own output, per the operator's bench
   experience - tracks the 2026 slider, the slider is a working
   control, and calibrations must not lock the operator to the
   exposure they were fitted at (BENCH-02 already fitted and
   validated a whole depth fit at 300). Implemented same day: the
   settings gate now compares presets and emitter gates and exempts
   2026 from the equality, engine and prototype alike
   (`settings_match`, `_settings_key`); a scene read back at 300
   scores against a calibration stamped at 1000. What is exempt is
   the equality, not physics: the depth model's actual exposure
   sensitivity has never been scored cross-exposure, and this bench
   measures it. Experiment (the driver script is the first work
   item): a flat target at N >= 3 taped placements, one capture per
   placement at each of E in {300, 1000, 2000} fixed BEFORE readings;
   fit one calibration at the device default 1000, then score every
   other-exposure capture against it cross-exposure. Tolerance fixed
   in advance: cross-exposure scoring error no worse than the m4
   holdout's own 10 mm gate. Pass -> the exemption holds across the
   slider and the exposure loop may go automatic; fail -> the
   exemption stays only where the sweep showed it honest, and
   "auto light" narrows to calibrate-per-exposure, which the tools
   already support.
   Follows BENCH-02's tape rule: readings keyed AS READ, never as
   requested.

Dependencies: 3 before 6 (tag names before artifacts - 3 closed, the
names are settled); 5 before 7 (stereo needs per-camera K - the store
half of it exists, `pika_stereo.rs`, per-camera use in reconstruction
does not); 4 closed for the fitted range, reopens only if a capture
lands outside 150-400 mm; 8 any time.
New consequence of item 3's measurement, for items 5 and 8: the fan
phases belong one to each camera at 150-200 mm, but the tag-content
decoupling at 400 mm means "which camera" must be argued from content
(the phase itself), never from the slot tag, at long range.
**Superseded (2026-12-07, progress.md fourteenth): the decoupling is not
400-mm-specific.** The tag is unreliable at every range (its coupling to
the bit inverts between captures and varies in tightness at the same
distance); the content key is the exposure BIT (field 4), which routes
every frame perfectly at 150/200/350/400 mm. "Which camera" is argued
from the bit, never from the tag, at any range.

## Milestone 13 — line stereo: a second depth channel, built beside the current mode

Opened 2026-12-07 on the operator's instruction: *keep the current mode and
build and evaluate stereo-with-lines too*. This is the correspondence half
that Milestone 12 item 7 asked for and that RE_NOTES 2026-10-30 named as
the only depth path for line-only illumination ("sub-pixel line-centre
detection in both images, matching line segments along epipolar lines,
triangulating those, and accumulating across a sweep").

**What exists already** (do not rebuild): `pika_stereo.rs` carries the
validated rig — store intrinsics + extrinsics, `project_point`,
`triangulate` with the ray-gap as its own validity signal, golden-pinned
to the 2026-12-05 store dump. `pika_tracer.rs` carries the sub-pixel ridge
tracer. What is missing is the middle: **correspondence** — which ridge
sample in IR_R is the same physical line point as this one in IR_L — and
the bookkeeping that turns matched pairs into a point cloud with honest
rejection counts.

**Ground rules:**

- The current mode (`pika_summary` → `pika_reconstruct`, single-camera
  fan triangulation) is **not modified**. The new subsystem is additive:
  a new module, new tests, no change to any existing code path's
  behaviour. Existing gates keep passing unchanged.
- Camera identity is argued from content, never from the slot tag
  (Milestone 12 item 3's correction, 2026-12-07). The pair selector below
  uses the rig's own zero-disparity plane to tell a same-camera pair from
  a two-camera pair, and the column prediction to name cameras.
- Tolerances below are fixed **before** any capture is scored. The m4
  captures already exist, so this is not a post-hoc fit; the ball captures
  get their gate before the run too.

### M13.1 — the matcher (engine module + synthetic coverage)

`engine_rust/src/pika_line_stereo.rs`: trace curves in both frames, build
each left sample's epipolar line in the right image from the rig, find
right ridge samples on it within tolerance, keep continuity along the
track, triangulate, reject on ray-gap and depth band. Per-track stats and
a coverage number come out with it.

Synthetic tests: a scene built by projecting known 3D lines through the
real rig into both frames, ridges drawn at the projected pixels.

- **Gate 13.1a**: flat scenes at 150/200/250/400 mm — per-line median
  depth error **< 1.5 mm**, sample coverage **≥ 85%** on every line.
- **Gate 13.1b**: occlusion — a line half-missing in IR_R matches on its
  visible half, unmatched counts are honest, no panic.
- **Gate 13.1c**: rig sanity — a deliberately wrong rig collapses the
  match (gap rejects or coverage < 50%); a same-frame pair (L used as
  both cameras) lands on the zero-disparity plane (> 420 mm), which is
  the selector's tell.

### M13.2 — replay on the m4 flat walls (tape ground truth)

Integration test over `captures/m4/flat-{150,250,300}mm`: lit buffers
grouped by exposure bit, every lit-frame pair traced once and matched,
pair selected by the zero-disparity tell, depth scored against the tape
reading **as read** in the capture.

- **Gate 13.2a**: selected pair's per-line median depth within
  **± 10 mm** of tape at every placement (the fan-fit-vs-tape ambiguity
  is ~7 mm and z0 ~2–3 mm, so 10 mm is the honest band, not a fudge).
- **Gate 13.2b**: coverage **≥ 25%** of left samples on the selected
  pair, and no same-camera pair passes the selector.
- **Gate 13.2c**: the two-channel seed — where a line exists in the
  single-camera reconstruction too, stereo and fan depths agree within
  **5 mm** (Milestone 12 item 7's agreement check, first instance).

### M13.3 — curved targets (step5-ball, bench07 ball-lit)

No tape on a ball, so the gate is internal consistency, fixed before the
run: the stereo cloud and the single-camera cloud of the same capture
agree within **5 mm** wherever both produce points, depths stay in
(100, 420) mm, and nothing panics on dropout.

### M13.4 — evaluation report

A metrics table (captures × coverage × depth error × rejections × time)
written to `artifacts/line_stereo_eval.json` by the bench test, summarised
in `progress.md`. Known limits stated out loud: phase alignment between
the two cameras' lit frames at long range (the period-4 beat), tag
unreliability, and the ~7 mm fan-vs-tape ambiguity this milestone does
**not** claim to resolve.

**Definition of done for the whole milestone**: every gate above green in
`cargo test`, the current mode's tests untouched and still passing, and
the report written. Anything short of that stays open and is named as
such — the blue-laser payoff (RE_NOTES 2026-10-30) is explicitly **not**
part of this milestone: it needs the matcher proven on IR captures first.

Dependencies: M13.1 before M13.2 (matcher before replay); M13.2 before
M13.3 (flat walls before curved); M13.4 last. Nothing here gates on
hardware — every input is a collected capture or synthetic.

**2026-12-08 — the track-level regularizer (post-audit addition to M13.1).**
The 2026-12-08 audit found the rig maths, the epipolar polyline and both
dynamic programs correct: the ±30 mm errors and the job-to-job flips are
fundamental to the parallel DOE fan, which leaves per-pair correspondence
ambiguous (a neighbouring ridge sits at near-zero epipolar distance; the
ray-gap cannot separate them either), so ranking track pairings by the
ambiguous epipolar cost picks wrong ones — worst when extra/flickering
tracks shift the ranks. The fix is the one cue a per-pair cost cannot
see: `assign_tracks_continuous` chooses, among monotone one-to-one
left→right pairings, the one whose per-pair median depths are smoothest
along the column order, with the epipolar cost as a small tie-break and a
skip penalty that dominates roughness. A left track whose pairs are all
unusable is skipped by the DP (left unmatched, never guessed at); the
epipolar-only assignment remains the fallback when smoothness is off or no
pair anywhere supplies a depth. The result carries `track_assignment`
("continuous"/"epipolar"/"none") so the logs can say which path ran. On
the burst (`captures/live-stereo-verify`, slot-split): coverage 0.652 →
0.813, per-track spread 78.6 → 40.9 mm, the 216/217 mm outliers gone;
`stereo-200` unchanged at 200.1 mm through the continuous path. The M13.1
synthetic gates all pass with the regularizer on by default (13 module
tests, 219 lib). What stays open is unchanged: the burst's absolute scale
still has no tape (the fan path refuses that capture — its device settings
differ from the bench10 calibration), so M13.2's tape gate is still the
next hardware step. Ledger: progress.md, thirtieth section.

## Milestone 11 — GPU compute for the Pika pipeline (Vulkan-first)

The dev laptop is a Snapdragon X Elite: measured on it, Vulkan 1.4.335 on an
**Adreno X1-85** through Mesa Turnip, plus llvmpipe as a software Vulkan
device — so a Vulkan compute path runs here *and* validates in CI without a
GPU. CUDA is not coming to this platform (no CUDA hardware on Snapdragon),
but the same machine class covers Intel GPUs later through the same Vulkan
path, and a CUDA slot stays in the backend chain for whatever x86 box has
it. Not SYCL/oneAPI: it does not run here, and it would rewrite the vendor
CUDA file anyway without retiring it.

This is the **Pika's** pipeline, not POP 4's: the Pika never runs the SGM
matcher, and the machine has no POP 4 attached. The candidate workloads,
in the order the offline pipeline says they cost (to be measured, not
assumed — 11a):

- **ridge detection** (`pika_tracer.rs`: Gaussian-derivative convolutions,
  per-pixel Hessian eigen, thinning) — the hot part of live curve tracing,
  separable convolutions and per-pixel math, the best GPU fit;
- **pattern difference and mean** across an observation set — small but
  trivially parallel;
- **triangulation** (`pika_depth`/`pika_calibration::reconstruct`) — a few
  thousand independent samples; probably *not* worth the dispatch overhead,
  measure before porting;
- **fusion** (`FrameFusion::add`, `fusion_cpp`/`fusion.rs`) — *measured
  on real m4 clouds (2026-12-04, `fusion::bench::add_timings_on_saved_m4_frames`):
  1.2–3.1 ms all-in per add, the downsample stage 0.13 ms; the 320 ms
  that set the priority was the 640×480 mock (~150× the real point
  count). Not a GPU candidate at Pika sizes; the O(model)-per-add term
  stays a known constant, not a task.*

Subtasks, in order — each one lands green on its own:

- **11a Cost profile first.** *Done (2026-12-03): `tools/pika_gpu_profile.py`
  on the saved m4 sweep, numbers in `progress.md`. The live hot path was
  read as `Fusion.add` (320 ms per 640×480 mock add) — *that reading was
  wrong: the mock carries ~150× the points a Pika frame produces, and
  the real-cloud bench (2026-12-04) puts `Fusion::add` at 1.2–3.1 ms.*
  Curve tracing (87–122 ms/frame — Python numpy vs the Rust
  mirror, which is currently the slower one; 51 ms/frame after the
  convolution fix) is the real per-frame cost; triangulation (2.9 ms) is
  confirmed not worth porting; and the summarize stage's 37.7 ms/frame is
  46 % `centroid_rows` — per-row numpy overhead, a CPU vectorization win,
  not a GPU candidate.*
- **11b Generic Vulkan compute layer in the engine.** *Done
  (2026-12-03): `engine_rust/src/compute.rs`. One planned detail
  changed on purpose: instead of glslang/shaderc-as-optional-tool plus
  committed `.spv` blobs, shaders are WGSL compiled at build time by
  naga (lockfile build-dependency) — no external toolchain, nothing
  to drift; the loader alone stays optional, at run time. Smoke
  kernel (`seam_smoke.wgsl`, exact i32 add) bit-exact under Turnip on
  the Adreno X1-85 and under llvmpipe; `ALL3DSCAN_VULKAN=0` and
  `ALL3DSCAN_VULKAN_DEVICE=gpu|cpu|any` implemented and pinned by
  tests.*
- **11c First workload: the downsample stage of `Fusion.add`** —
  **closed as a measured null (2026-12-04), no code.** The premise was
  11a's 320 ms, which came from the 640×480 mock; measured on the real
  reconstructed m4 clouds (`fusion::bench::add_timings_on_saved_m4_frames`),
  `Fusion::add` costs 1.2–3.1 ms all-in and `voxel_downsample_cloud`
  0.13 ms at the size the model actually reaches. Neither the Vulkan
  sort-first-wins port nor the CPU incremental downsample can win
  anything worth winning at Pika point counts, and the stage runs once
  per observation period, not per frame. The parity contract and the
  incremental-downsample design from the 11c reality check are recorded
  in `progress.md` unchanged in case a dense workload ever appears.
- **11d Second workload: the ridge detector.** Port `pika_tracer.rs`'s
  `ridge_points` stage (convolutions + eigen + thinning — the
  GPU-fit part; `follow_curves` is sequential search and stays on CPU)
  with parity stated the way the curve-tracer parity tests state it —
  same tracks in the units the consumers read (positions within a
  fraction of a pixel on saved m4/curved captures), Turnip + llvmpipe.
  CPU stays the oracle and the fallback: a backend chain Vulkan → CPU
  today, with the slot after CPU named CUDA for whoever adds it on an
  x86+CUDA box.
- **11e Numbers before tuning.** Vulkan vs CPU wall-clock per stage on
  the Adreno recorded in `progress.md` before any tuning claim; tuning
  candidates (workgroup shapes, shared-memory convolution tiling) only
  after. Two CPU fixes the profile already licenses, independent of GPU:
  vectorize `centroid_rows` (553k per-row `argmax` calls, ~10× headroom)
  and optimize the Rust tracer mirror's naive convolutions (it is
  currently slower than the numpy original it mirrors, 122 vs 87 ms).
  *Both landed (2026-12-03):* the convolutions were restructured the
  same day (122→32 ms, `progress.md`), and the band path —
  `centroid_rows`, `measure_pattern`, `trace_lines` — now has its
  implementation of record in `engine_rust/src/pika_lines.rs`
  (`pika_measure_pattern`, `pika_trace_lines`): exact decision parity
  on a real m4 observation, refusal counts included, at 2.8×/
  5.1× the numpy prototype. The summarize glue crossed to the engine
  with it — not for speed but because the straightness rule says the
  phase moves whole: `engine_rust/src/pika_summary.rs` is one entry
  point (`pika_summarize`) taking lit/ambient frames and returning the
  scene summary, whole-summary parity on m4 to 1e-9 for band, curves
  and control subtraction, 520→305 ms and 1907→349 ms
  (`progress.md`, 2026-12-03). The decode and triangulation half moved
  with it the same day: `pika_reconstruct` takes the same periods plus
  a calibration and returns the cloud — points in millimetres,
  rejection counts, refusal problems verbatim — parity-gated whole on
  the real capture (1578 points identical between prototype and
  engine across all four tracer/distance combinations, the
  axis-mismatch and not-fitted refusal texts character-identical).
  The numpy chain stays as the prototype
  and harness view until step 7 switches it off in one step.

**Harmonization, deferred but not forgotten:** POP 4's SGM matcher is the
most GPU-shaped workload in the tree (`Pop4StereoCuda.cu`, with a
`--fmad=false` bit-equality contract to its CPU matcher — the best
precedent in the repo for cross-backend testing). When POP 4 work
resumes, it plugs into the 11b seam and its differential test writes
itself (bit-identical disparity vs the CPU matcher). Nothing in the
Pika milestones waits on that.

Definition of done: the Pika's hot stages (ridge detection, and any
per-frame stage the bench proves hot) run on the Adreno with
consumer-unit parity to the CPU path on saved captures, numbers on the
ledger, and the backend seam documented so a CUDA or POP 4 backend can
join without redesign. (The Fusion downsample has been measured out of
that set: 0.13 ms at real point counts, see 11c.)

## Test baselines to beat

- `tests/test_python_tools.py`: 416 green (skipped=2); Rust `cargo test
  --release`: 170 passed, 2 ignored
- `build/` `ctest`: `unit_tests` + `python_tools` passing (65 C++ cases, 6621 assertions)
- `gui_python/tests`: 235 run, 0 failed, 4 skipped (as of 2026-11-23)
- `gui_python/app.py --smoke-test` under `QT_QPA_PLATFORM=offscreen`: exit 0

## Standing rules for this work

- **The pipeline is straight.** No Python↔Rust alternation inside one
  process: each phase (frames→points, points→model) runs end to end in
  one language; handoffs only at phase boundaries where state lives.
  Promoting a Rust stage into the running Python chain one stage at a
  time is forbidden; the chain switches whole, as one engine entry
  point, when it passes its gates whole. Measurement tools are exempt.
  (`CLAUDE.md`, 2026-12-03; the boundary map is in `progress.md`.)
- **Rust is the implementation of record.** All performance-critical code
  lives in `engine_rust` (with the C++ `fusion_cpp`/`src` engines) and is
  evaluated there — stage timings, GPU workloads, tuning. Python (`tools/`,
  `gui_python/`) is the bench harness and non-critical glue: capture,
  replay, measurement, GUI. Python output is not the specification of Rust
  math; parity tests pin what consumers read (mid within 0.5 px, arc within
  3 px, slopes/residuals in their units), never numpy internals like loop
  order or rounding mode. (Rule set 2026-12-03; it retires the numpy
  bit-fidelity conventions `pika_tracer.rs` was written under.)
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
