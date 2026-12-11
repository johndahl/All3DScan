# Progress: Pika laser-line scanning

Companion to `plan.md`. Update this after every milestone, including the ones
that do not go well.

Status as of 2026-11-23 (superseded in parts - the newest dated section at
the end of this file is the live ledger; this paragraph remains as context):
**milestone 1 is done. Milestone 2 has been run on the
bench and is qualified except for one case (pulling the cable mid-stream), which
needs a hand on the cable. Milestone 3's offline half is done — framing, replay,
the axis, the tracer, control subtraction, and a distance fit that now reports
its own validity, and that fit has been run on a real sweep: `captures/m4`, four
measured distances, the held-out 250 mm recovered to 4.5 mm worst against a 10 mm
tolerance — and the fit now enforces the identity rule it has documented since
it was written and never applied, which is what withdrew the 3.17 mm this file
used to carry. The window can open one of these recordings and show it, warning
and all. What is left of milestone 4's metric half is one measurement and one
run: a rule read across the lines on the target — the calibration says what to
expect, 88.30 mm at 250 mm — and a sweep taken by the tool itself rather than
measured again from frames already on disk.** Both are now written out as bench
procedures — `docs/PIKA_BENCH_PROTOCOL.md` says how they are measured,
`docs/PIKA_BENCH_RESULTS_TEMPLATE.md` is the sheet that gets filled in — and
neither has been run. The unit is on the bus
at port `2-1` (`2bc5:0c0b`, bus 002 device 011) and was left in
`Laser Lines Scan` with every emitter gate at 0 and exposure at the device
default.

The geometry claim now has a file behind it. The sweep was refitted with the
current tool into `captures/m4/depth_calibration_geometry.json`, which carries the
per-line `plane` blocks, the `fan` check and the `lateral` prediction, and
reproduces the recorded answer exactly — coefficients apart by about 1e-9, 4.52 mm
worst, both held-out captures 100% inside the 10 mm. Its plane offsets match the
read-only `/tmp` re-fit of the same sweep to 8e-13 mm; the original file has no
`plane` block at all, which is what writing this one was for.
`captures/m4/depth_calibration.json` was left unmodified, so the notes written
against it still point at the file they were written against. `captures/README.md`
carries the hashes of both and of every recording in the sweep.

The one distance claim in this file is `captures/m4`: a flat target at 150, 200,
250 and 300 mm, the 250 mm held out of the fit and recovered to **4.52 mm** worst
against a tolerance of 10 mm fixed before the sweep started — 4.46 mm with the
150 mm placement in the fit, which is the 4.44 mm this file used to headline, and
which costs 0.9 mm on the worst single point (9.22 mm against 8.36 mm). All four
distances have back-to-back repeats on disk, and the widest gap between a
placement and its repeat — per-line median reconstructed depth, the depth fit —
is **0.054 mm at 200 mm, 0.045 mm at 250 mm, 0.245 mm at 300 mm**. The 1.0 mm bar
this file carries at 150 and 200 mm is a different measurement from a different
fit (`pika_scene.py`'s repeatability block, over the placements that fit saw at
the time), so it is not comparable with these and is not the bar on this claim.
Every other capture on this bench is at one distance, 200 mm, and the fit says so
instead of printing slopes and exiting 0.

**The 3.17 mm this file carried until 2026-11-22 is withdrawn.** It came from a
fit that was handed `flat-150mm-r2`, which traces six lines where every other
capture in the sweep traces seven. A traced identity is a rank across the frame,
so `line-3` in that capture is a different physical laser line from `line-3` in
the rest of the sweep, and the fit merged the two into one curve — which showed
up as a 29.7-column residual on that line against 0.78 on the lines that agree.
That sweep is refused now, and the two numbers above are what an
identity-consistent fit of these captures actually gives.

The distinction that matters when reading the rest of this file: a tool that
exists and a milestone that is *qualified* are not the same thing. Running
milestone 2 on the unit found two defects that the fake-unit tests could not
have found — a mode restore the unit walked back after the tool had reported it
done, and a stream that failed as a traceback instead of as a result. Both are
written up under "Milestone 2 acceptance" below.

| Milestone | State |
| --- | --- |
| 1 Evidence and baselines | done |
| 2 Reliable laser-mode session | **run on the bench 2026-11-22**; unplug case not run |
| 3 Data and timing model | offline half done — framing, replay, axis, tracer, control subtraction, distance-fit code; **bench half run 2026-11-22 at 150/200/250/300 mm (`captures/m4`); all four distances have a back-to-back repeat on disk, each replaying to 16 whole observations; `flat-150mm-r2` traces six lines where the sweep traces seven, and the fit refuses it** |
| 4 Calibration for reconstruction | 4027 access closed; the fit tool exists, runs on the captures and reports its own validity; **m4 came back validated at 4.52 mm worst (per-line median) against a 10 mm tolerance, 100% of both held-out captures' points inside it, with repeat-to-repeat bars of 0.045-0.245 mm. The 3.17 mm this row carried is withdrawn: that fit merged two different physical laser lines into one curve, and the tool refuses that sweep now. The artifact on disk now carries the geometry the report describes — `captures/m4/depth_calibration_geometry.json`, refitted 2026-11-23, original left in place** |
| 5 Laser depth offline | **the tool exists and has been run on real captures** — `pika_depth.py` reconstructs a distance the fit never saw and validates it, and the window previews one recorded capture. **Not qualified**: no stepped or curved target has been reconstructed, no observation has been rejected on purpose to see what happens, the lateral scale has never been measured so XYZ is provisional where depth is right, and the float-millimetre audit has not been done |
| 6–10 Native backend, tracking, app, fusion, qualification | not started |

## 2026-12-09 (latest) — the Pika's colour camera joins the app: one picture beside the debug log, and the laser flicker it exposed

Not part of the laser-line milestones — a second scanner's feature, built so
that an agent reading a debug log or a live scenario can see what the scanner
was actually looking at. Everything below was measured on the bench unit
(`2bc5:0c0b`, on the bus at port `2-1`) on 2026-12-09.

**Observed — the RG node's enumerated format is a lie.** The colour camera is
`/dev/video2,3` ("Creality Pika RG"); it enumerates YUYV 4:2:2 1280x960, and
`v4l2-ctl --stream-mmap` in that format fails with `VIDIOC_DQBUF: Invalid
argument` at 15, 30 and 60 fps (640x480 opens and writes zero bytes). MJPG at
the same rates streams. The full account, with the frame sizes and the control
list, is in `docs/protocol/RE_NOTES.md` under the 2026-12-09 section. The
corollary the code is built on: **read MJPG and hand the JPEG over untouched**
— decoding is the consumer's business, and the engine copies the frame through
after checking its SOI/EOI markers.

**Observed — what the streams do together.** Depth at 60 fps on one thread,
colour at 15 fps on another: depth 60.0 fps, colour 13.5 fps, neither losing
frames (depth alone in the same session: 52.0 fps). A colour frame is a
155–556 kB JPEG, handed over as bytes and written verbatim beside the
recording — decoding is the consumer's business, and cv2 is not available nor
libturbojpeg installed (the same absence that makes the C++ side's build.rs
warn).

**Built.** `hw_cpp`'s `PikaColorSensor` (non-copyable, `read()` validates the
markers, `openPikaColorSensor()` searches for the RG node and opens MJPG);
the Rust `hw.rs` bridge and a frozen `engine.PikaColorSensor` pyclass
(`capture()` → `PyBytes`, width/height/fps cached outside the capture lock,
`frame_index` atomic); `pika_color_present()` / `pika_color_default_fps()`
(= 15). In the app: when a debug-log session starts, a background thread
opens the RG node best-effort, grabs **exactly one** JPEG, and closes it — the
node is dormant the rest of the session — and that frame is kept for the
session's `log_result`/`log_failure` entries, which write `color.jpg` verbatim
beside the recording, naming it in the manifest and the log line. A node that
refuses to open, or a frame that will not decode, is said on stderr and
dropped, never fatal, and never blocks the infrared path.

**Verified, layer by layer.** Unit: 4 debug-log tests (the JPEG lands
byte-for-byte, no frame leaves no file and no error, a non-JPEG frame is said
and skipped while the recording still replays, a failure keeps its picture)
and 4 window tests (the session grabs exactly one frame and closes the node,
closing the window joins the grab and releases the depth camera, a refusing
colour node leaves the session and the infrared stream alone, and the
`ALL3DSCAN_PIKA_COLOR=0` / `_FPS=0` switches never reach the opener) — the
refusal and switch tests exist because the first draft had two real bugs: a
frame in flight when the device was switched re-applied the Pika's feed
captions over the scanner that replaced it, and a zero colour rate was
silently swapped by the C++ open for the node's 15 fps default and streamed
at full rate. Both are fixed (`Fixed` in the changelog): late frames are
dropped, and "off" now means the opener is never called. Full Python suite:
384 tests, the only failures being the two `test_viewport3d` render tests that
fail the same way on the clean tree (a theme-state leak between tests,
unrelated to this work). C++: 62 979 assertions. Rust: 222 tests.

**Observed — and the trigger for a redesign — the projected laser flickers
while the colour node streams.** The bench unit's projected blue laser lines
flickered at roughly 10 Hz, visible to the naked eye. A/B: colour node off
(`ALL3DSCAN_PIKA_COLOR_FPS=0`) → no flicker; on at 5 fps, and at the 15 fps
default → flicker (the RG preview flickers with it). Rate, resolution, the MJPG
encoder, USB bandwidth and auto-exposure were each eliminated; what is left is
that the sensor being active at all is the trigger. That is why the continuous
stream was replaced by the one-frame-per-session grab above: the encoder now
runs for a couple of hundred milliseconds per session instead of continuously.
**Confirmed on the bench 2026-12-09: the flicker is gone** with the one-frame
grab. What remains unconfirmed is the *mechanism* (firmware gating vs.
power-protection cycling) — both predict the same A/B result.

**Observed — the colour frame was missing, and why.** The first bench run of
the one-frame design (`--sample-frames 0.5`, session
`live-2026-12-09-191705`) logged seven recordings and **no `color.jpg`**.
Reproduced on the bench: with the depth node streaming, some RG frames arrive
corrupt — the engine's marker check rejects them and `capture()` returns None
with "the colour node sent N bytes that are not a JPEG" (1 of 6 consecutive
captures corrupt, the rest clean 170–375 kB JPEGs; with depth idle the same
grab is always clean). The single grab calls `capture()` once, so a corrupt
first frame — roughly a 1-in-6 chance — logs nothing. **Fixed:** the grab now
retries up to five times and keeps the first clean frame (corrupt frames come
back in a fraction of a second); bench-verified 3 of 3 simulated sessions
clean, one needing three tries. Pinned by
`test_the_grab_retries_past_a_corrupt_colour_frame`. The full suite is now 385
tests with the same two pre-existing `test_viewport3d` failures.

**Unresolved, and said so.** The RG node's `auto_exposure` and `gain` controls
were listed and left alone; what they do to a frame was not measured. The RG
node's metadata pair was not examined. `color.jpg` is evidence for a reader,
not input to a replay: no tool yet opens a recording's picture, and the
DE→RGB extrinsics in the factory calibration are not used to overlay colour
on depth — that would be a next step, not a claim this work made.

## 2026-12-06 (latest) — BENCH-07 shaped target: scorer run, tape typed, and the decoder fails at close range

**Procedure.** Step 1 ran clean first: `tools/pika_state.py` reported all emitter
gates 0, modifiers 0, exposure 1000 (default), work mode `Laser Lines Scan`,
`heartbeat: UNSUPPORTED` (the firmware does not answer that probe; not a fault).
`tools/pika_shape_test.py` then captured control + lit pairs itself and scored
each against the tape-read BENCH-10 per-camera artifact with the operator's tape
reading typed in, never derived (BENCH-02). Gate tolerances were fixed in the
scorer's docstring before any reading: sphere needs a cluster of >=30 points
within 0.5 mm of one sphere, radius within max(1.5 mm, 10%), front pole within
10 mm of the tape.

**The runs, in order.**

- `captures/bench07-rerun-2` (front tape 240): scene failure, not pipeline
  failure. The ball was never wrapped - no diffuse reflection, lines graze only
  its top; every decoded ball point had `within_row_support=0` and was
  unconstrained polynomial extrapolation. Verdict NOT confirmed, and honestly so.
- `captures/bench07-rerun-3` (ball raised, front tape ~240): the wrap landed at
  frame rows 686-959, below the bench10 artifact's along-support upper bound
  (~657), so the arc decodes as a monotonic extrapolated ramp (177-375 mm),
  plane rms 13.6 mm. Not scoreable as a measurement; the fix was placement.
- `captures/bench07-rerun-4` (wall moved close, front tape **180**, re-checked
  with a ruler by the operator after this section was first drafted): scene
  good - median line max 182 (vs 194 on the bright walk wall), three arcs wrap
  the ball, 11 tracks traced, 2546 points reconstructed, five flat wall lines
  tight (spread 2-4 mm). **Both artifacts agree the nearest surface is
  237-240 mm (the wall) and place the ball's arc at 239-287 mm - behind the
  wall that occludes it. Nothing reconstructs at 180.** A surface validated to
  2.3-2.6 mm holdout that cannot see a 40 mm ball 58 mm in front of it is the
  decoder failing, not the tape. Verdict: NOT confirmed.

**The control observation that localises the failure.** `captures/bench07-rerun`
(ball at ~275 mm, distances never taped): the arcs decode as coherent
268-308 mm clusters per line, consistent with a ball at ~275. So on this bench
the row-curve decode *can* place a wrapped ball at ~275 and stops being able to
between ~240 and ~275. Mechanism unresolved. Inferred hypotheses, untested:
(a) at close range the traced arc is not the true laser-plane/ball intersection
(grazing scatter or DOE cone geometry); (b) the along-support does not cover the
arc's rows on this bench (the sweep's support bound 657 came from a bench whose
wall rows behaved differently); (c) identity misassignment where the ball
occludes that line's wall segment (line-1's wall run is fully occluded in
rerun-4 and the arc inherits its identity by position).

**Stereo is not the free remedy it looked like.** In line mode both imager
slots show identical peak columns (`pika_dualcam_test.py` view offset +0.0 px
across 7 peaks). If that holds, laser-line stereo triangulation is unavailable
and milestone 12's two-channel gate needs a speckle or pattern-phase source.
Open question.

**Ledger discipline.** The rerun-2/3 failures are scene failures and are
recorded as such; rerun-4 is the first shaped capture that reached the scorer
with a good scene and a tape-accurate placement, and it indicts the decode.
Until a shaped scene decodes consistently across two artifacts *and* against a
tape-read front pole, milestone 5 stays unqualified on shaped targets.

**Offline diagnosis of the close-range failure (same day, evening).** The
operator asked for the mechanism to be localised offline before any re-placement.
Four findings, all from replaying captures on disk and candidate dumps of the
matcher (no device touched):

1. **Observed - the arcs are real laser-on-ball, misidentified.** Numerically:
   at rows 600/700 the traced arc track 7 sits at columns 566/564, and the
   calibration predicts `line-4@180` at 569/568 (within 4-6 px). The arc is the
   *same physical sheet* as line-4's wall run at columns 634-646, shifted left
   by parallax at 180 mm. The position walk names tracks by their wall column
   band, so the arc inherited line-3's identity and inverted through the wrong
   curve. Hypothesis (c) above is confirmed in mechanism: it is parallax
   against the wall band, not occlusion per se.
2. **Observed/derived - the plane is a consistency device, not the decoder.**
   Back-projecting the wall CSV's own pixels through their fitted tangent planes
   gives medians 225-242 mm against 238-250 true. The <=2.5 mm off-plane
   approximation is amplified by 1/sin(triangulation_deg ~ 6.6 deg) ~ 8.7x in
   depth. Expected, not a bug; the curve model is the decoder and the holdout
   says it is sound.
3. **Observed - two concrete matcher defects** (`tools/pika_depth.py`, mirrored
   in `engine_rust/src/pika_reconstruct.rs`):
   - *A, the shared-offset simplification.* The order-preserving walk shares one
     parallax offset across lines, but B_j spans -44404..-49179, so at 238 mm the
     true offsets span -186..-207 px and one shared offset is up to ~20 px wrong
     on the outer lines. In rerun-4 round 1 matched only 6 of 8 wall tracks; the
     1.25x upper gate (487 mm) plus count-first candidate scoring then let a
     bogus ~479 mm surface consume the leftovers before the true ~178 mm ball
     surface could compete.
   - *B, the constant-depth hypothesis class.* A "surface" is the locus
     shape_at(j) + B_j/d. The laser-on-ball locus is not constant-depth (the wrap
     spans 180->220+), so whole-track residuals prefer wrong candidates: rerun-4
     round 2 picks line-1,2,3@261 (residual 1779) over the correct
     line-2,3,4@174 (2090); rerun-1 picks the two-step alias line-3@137 over the
     ~275 surface. Alias depths sit inside the supported range (110-390), so
     identity on a wrapped ball is under-determined from calibration alone. The
     2026-12-05 note ("the alias always lands nearer") only covers the one-step
     alias below the floor; it does not cover these.
4. **Attempted fix, reverted.** Depth-parameterised walk (per-line B_j/d) plus
   whole-track residual scoring improved the wall path (flat-250 holdout rms
   1.97-2.66 vs 2.30-2.62; rerun-4 round 1 matched 8/8 wall tracks) but
   regressed the rerun-1 control onto the 137 mm alias. Both edits reverted;
   after revert: 421 tests OK, rerun-1 coherent again (286.9/275.5/278.7),
   flat-250 unchanged. The diagnosis stands on the candidate dumps above, not
   on the reverted code.

**Unresolved.** A correct fix is an identity-assignment redesign (per-row
identity, order preserved against the wall grid, smooth-depth consistency
across a track, and optionally a tape prior when the bench supplies a front-pole
reading), with the Rust mirror moving in the same step. Until then the bench
route - ball at ~275, where the existing matcher decodes coherently - is the
only path to a BENCH-07 verdict, and the close-range failure stays open.

**The fix that shipped (same day, late).** The operator took path (c). Two
changes, Python and Rust in one step:

1. **Tape prior.** `--tape-mm` (Python) / `tape_mm: Option<f64>` (Rust). When
   the scene carries an operator tape reading, a round's secondary score becomes
   `|median - tape|` instead of the residual, with a 30 mm tie band
   (`SURFACE_TAPE_TIE_MM`). The tape separates identity hypotheses only: depths
   still come from the curve inversion and the pole still comes from the fit, so
   nothing is circular. Without a tape the scoring is the historical one, bit for
   bit.
2. **The depth-parameterised walk runs only for taped scenes.** Line j at
   `shape_at(j) + B_j/d` instead of one shared parallax offset. Measured twice
   unconditionally and rejected by the control rule twice (137 mm alias under
   whole-track residual; 184 mm alias under representative residual); taped, it is
   the configuration rerun-4 needs. Untaped scenes - rerun-1, flat-250, the m5
   fixtures, every calibration capture - stay on the shared-offset walk bit for
   bit, verified after the change: rerun-1 287/275/279 with the same ranges,
   flat-250 248 on all seven lines.

Evidence:

- **rerun-4 with tape 180: VERDICT sphere ok** - 332 inliers within 0.5 mm
  (gate >= 30), R = 19.65 mm vs 20.0 fitted, front pole 172.5 mm vs taped 180
  (gate 10 mm). The first true BENCH-07 pass. The pole sits 7.5 mm short, in
  line with the known -2 to -3 mm short bias plus the wrap geometry; the gate
  tolerates it and the number is reported as measured, not adjusted.
- **Pin tests, both languages** (`tape_reading_separates_a_wrapped_ball_from_its_alias`):
  a synthetic scene where the arc and its alias tie on matched count and
  residual; without a tape the walk keeps the historical (wrong) choice, with
  the taped front pole it places the ball. Pinned at the round walk, because on
  a scene the strict single-surface path can place whole the rounds never run -
  the tape prior deliberately does not preempt the strict path.
- Suites after the change: Python 422 OK (9 skipped); Rust `cargo test --lib`
  196 passed.

Still unresolved after this: no-tape identity on a wrapped ball stays
under-determined (the rerun-1 alias coin-flip is now documented as such rather
than read as ground truth); the Rust pipeline passes `tape_mm = None` (the tape
is a bench-harness input; the matcher API carries it); the lines tracer still
refuses rerun-4 and the decision rides on curves.

## 2026-12-05 — step 10 lands: the shaped scene the tracer already followed now decodes, in both languages

**What was built.** `match_tracks_multi_surface` (Rust
`engine_rust/src/pika_reconstruct.rs`, Python mirror
`tools/pika_depth.py`): the order-preserving anchor walk runs
repeatedly, one surface per round. A round seeds an offset from a
remaining track, matches the other remaining tracks against the
calibration grids shifted by that offset (tolerance
`SURFACE_MATCH_TOLERANCE_PX = 20`, min'd with half-spacing), gates
the round's median implied depth against the calibration's supported
range, and commits. The range gate is **one-sided**: slack of
`SURFACE_RANGE_SLACK = 1.25` ABOVE the range only. That is not
fudge — the line/depth alias (line j at depth d sits exactly where
line j+1 sits at 1/d' = 1/d + spacing/|c1|) always lands NEARER than
what it aliases, so widening below the floor is widening exactly the
hole the range gate exists to plug, and a synthetic three-line
fixture (`test_a_scene_that_traced_an_unfitted_line_is_refused`)
measured that a two-sided 1.25× lets a line-2-with-no-fit decode as
a line-1 at 160 mm against a 180 mm floor. When a nearer surface's
round sits within `SURFACE_RESIDUAL_TIE_PX = 5` of an alias of an
already-decoded surface, the nearer-to-decoded wins — the alias is
geometrically near-exact and residual cannot break it; only the
two-channel stereo gate (Milestone 12 item 7) can do better. A
single-surface scene takes the strict walk bit-for-bit; the rounds
run only when it fails.

**Gate 1 — the ball fixture (`captures/step5-ball/ball-lit`).**
Before: refused, "this scene traced line-7, line-8, which the
calibration has no fit for" (11 tracks, 7 fitted lines). After,
replayed through both implementations (`scratchpad/step10_replay.py`):
11/11 matched, 1021 points, wall at 328–330 and nearer surfaces at
165–207 mm, six of the seven identities carrying points on BOTH
surfaces. Python and engine counts identical. The calibration sits
with the fixture (bench data is not in git; only `captures/README.md`
is) and is reproducible:
`captures/step5-ball/depth_calibration_m5curves.json`, built by
`pika_depth.py --calibrate captures/m5-sweep/flat-{150,200,300}mm{,-r2}
--tracer curves` — the `--tracer` option is new, and re-measured
summaries now carry the tape distance over from the capture's own
scene.json instead of silently losing it (a calibration built with
any analyze option used to refuse for lack of tape while the numbers
sat on disk).

**Gate 2 — the user's layer.** The six logged refused windows of the
faceted-object session (`debug_logs/live-2026-12-04-182316`, the
"traced line-7, line-8" refusals reported that night) replay through
the engine and ALL SIX reconstruct: 9–10 tracks matched, 1,917–2,386
points each (`scratchpad/step10_live_replay.py`). Window 133: the
object face at 180–230 mm (median 198) named across all seven
identities, plus 285 out-of-range depth estimates — the wall named
(it is what let the object round decode; its ~332 mm sits past the
calibration's 320 mm ceiling, so its own points are honestly refused
while its identity is used). This does not yet prove the live view
will scan the operator's objects — the logged recordings are six of
148 windows and the replay passes the settings gate by standing in
the session's own agreement (recordings store no illumination) — but
the 138 refusals that night are now the same six, and they decode.

**Gate 3 — m4 unchanged.** Every m4 reconstruct parity and bench
number stands (1578 points at 250 mm lines mode, the cameras-routing
test, the axis-mismatch strings), the strict-walk unit test
(`a_single_surface_scene_never_sees_the_rounds`) pins that the rounds
never run there, and the tools suite's per-distance holdout numbers
are unchanged.

**Parity note.** `depth_estimates` is a list of bare floats, so the
comparator's per-key tiering fell through to ABS 1e-6 mm and failed
on 2.8e-5 mm — f32 hot-path pixel drift amplified into millimetres,
the same currency as `depth_mm`. The comparator now classifies that
list at the triangulated tier (1e-4 mm), stated in units, not
loosened to make a failure go away: 1e-4 mm remains four orders
under anything the bench resolves.

**Tool hygiene found on the way.** `maturin develop --release -m
engine_rust/Cargo.toml` run from the repo root installed a package
named `all3dscan` (a stray pyproject at the root), shadowing the
`all3dscan_engine` install path. Uninstalled; rebuilt from
`engine_rust/`. Stale-install mimicry is already a known trap; this
is its sibling, a mis-named install.

**Suites.** Rust 195 passed (3 ignored) + 4 integration + 2
hw; Python tools 424 OK (2 skipped) including the new
`MultiSurfaceReconstructParityTests` (the ball fixture against the
parent's exact comparator, m4-only tests skipped by name); GUI 313
OK (15 skipped).

**Open.** (a) Step 11 (BENCH-07 re-run scored against the 40 mm
sphere's known radius) is now unblocked and unrun — reconstruction
exists, shape *scoring* does not yet. (b) The wall's points at 332 mm
against a 320 mm ceiling is Milestone 12 item 6's distance walk, not
step 10's. (c) A foreground surface sitting exactly at an alias depth
of an already-decoded surface is unresolvable by one view; the prior
decides, and only the stereo gate can do better. (d) Live-view
replay used six logged windows; the session's other 132 refused
windows were never recorded, so their exact frames are gone — the
next live run is the measurement.

## 2026-12-05 (latest) — the distance gauge speaks when there is no cloud; the phone "specular" attribution is WITHDRAWN; light is not automatic and is not free

**The gauge fix.** A scene that traces cleanly but sits outside the
calibration's fitted distances used to invert every sample, throw the
depths away at the range gate, and leave the gauge blank. That depth
was measured - only its accuracy promise lapses off the fitted
distances - so the engine now keeps it: `depth_estimates` holds the
depths of samples whose only fault was the gate, the refusal text
names the middle of them ("the middle of those positions inverts at
about 161 mm"), and a refused live result feeds those depths to the
gauge, which shows them in its own band colours - a marker below the
180 mm floor, in the floor's colour, saying "you are 20 mm short"
without a banner being read. Pinned three ways: a Rust unit test
(`out_of_range_positions_still_hand_the_gauge_a_distance`), a
cross-language parity test (the estimate list and the refusal strings
must match between the engine and the prototype - a gauge that
disagreed between languages would be indistinguishable from a gauge
that lied), and a GUI test (refusal moves the marker; a refusal that
inverted nothing leaves it blank).

**Withdrawn: "specular ghosts off glossy glass".** The operator says
the phone back is matte. The observation stands - the phone window's
difference image really did show doubled clusters 9-13 px from the
line grid, brightness reaching 255 where the diffuse scene sat at 16
- but the cause attribution was inference dressed as fact. Open
candidates: the phone's rounded edge shearing a line along a slope
into a displaced shoulder that sums up as a companion cluster, glossy
camera lenses or a metal ring inside the matte shell, or a real
second reflection off something else in view. Unmeasured. What is not
in question: extra traced tracks plus an identity-incomplete
calibration equals a refused window, and that part is the standing
step-10/identities gap.

**"Auto intensity of the laser": what the knobs actually are.**
Observed on this unit: every Pika illumination gate (3, 6, 152, 153,
156, 157, 158, 219, 221) is boolean - on/off. No luminance knob has
ever been evidenced on the Pika (the POP 4 has `laserLuminance`; that
is a different device, and its calibration-write paths are forbidden
here). The one writable light control is **IR exposure 2026**
(10-3000, step 10, default 1000), and the app already writes
exposures for bench runs.

Why auto-exposure cannot simply be switched on: the calibration
records the device settings it was fitted at, and `reconstruct`
refuses any scene whose read-back settings differ - exposure included
when a session wrote one. That gate exists because pooling settings is
not a fit: m4 at one exposure and the BENCH-02 sweep at 300 are
deliberately separate calibrations. So automatic exposure today would
silently kill every reconstruction against a fixed calibration.

**The gate that would open it is a bench experiment, not a code
change** (written into plan.md as BENCH-09): same target, several
placements, one per exposure across the useful range, one calibration
fitted at a single exposure scored against scenes taken at the others.
If depth error is exposure-insensitive within a fixed tolerance, live
auto-exposure is honest against the existing calibration and can be
switched on. If not, the exposure loop must be locked to the
calibration's exposure and the auto part becomes "recalibrate per
exposure" - which the calibration tools already support.

Suites after this change: Rust 193+4+2, Python tools 437 (2 skipped),
GUI 313 (15 skipped).

## 2026-12-05 (latest) — first live clouds on the bench unit; the phone back is the shaped-target problem again

**Run three worked.** 109 logged results: 33 came back as clouds, up to
**3,223 points** per window, `Matched 7 of 7 lines by position`. On the
flat surface near the phone, live reconstruction now works on the bench
unit - the first clouds the operator has seen from a live session. The
run interleaves refusal and success with where the unit points, which
is itself the diagnosis.

**The phone back: two causes, both already known problems wearing new
clothes.**

- *Physical* (observed from the logged frames): a black glossy phone
  back is a mirror at this wavelength. **[Attribution WITHDRAWN the
  same day: the operator reports the back as matte. The doubled
  clusters and the 255-where-16-sits brightness are the observation
  and stand; the "mirror" explanation was inference, cause now
  unknown - see the entry above.]** The difference image of a phone
  window shows the ~88 px fan grid **plus doubled lines 9-13 px apart**
  (clusters at 610/619, 697/707) - specular ghosts - with local
  brightness reaching 255 while the diffuse scene sits at 16. Diffuse
  return from the glass is thin and angle-dependent; no calibration
  fixes a surface that reflects like metal.
- *Policy* (observed from the log): 68 of 109 results refused with
  "this scene traced line-7 (…line-13), which the calibration has no fit
  for". The ghost doubles and second-fan tracks become extra traced
  tracks; the identity rule refuses the whole window rather than guess
  over them. That is exactly the standing gap - five+ fan lines have no
  identities (the calibration knows line-0..line-6), and per-track
  identity (step 10) is what consumes extras instead of choking on
  them.

**What this run establishes.** The pairing fix holds on the bench (no
behind-asymptote families in run three), the logger records refused
windows for post-mortem, and the live pipeline reconstructs flat
surfaces at bench distance with thousands of points per window. What
stands between this and shaped-target scanning is unchanged: line
identities beyond 6 in the calibration, and per-track identity.

**Unresolved, stated:** whether an *identities-complete* calibration
would reconstruct the phone back at all - the specular ghosts may
survive as tracks even with every fan line named. The test is a
matte-finished object of known shape at bench distance (a phone with a
matte case), not more fitting.

## 2026-12-05 (latest) — second live run: pairing is a tag rule, not a level rule, and the wall sat at 160 mm

**Run two produced evidence.** The naming fix worked: six recordings
survived the second run, and replaying them through the engine settled
what the live refusals were.

**The pairing rule, finally settled (observed).** The live stream labels
its periods with exposure slots 0/1, stable every period. Ordered by
**tag size** — the rule `pika_replay.observations` uses and states ("the
tag is a statement about the stream rather than an inference from the
scene"; larger tag = lit) — five of six windows come back coherent:
`traced 7, matched 7`, all samples finite. Ordered by levels, or by the
app's pooled darkness vote, they come back as thousands of
**behind-asymptote** samples — the exact signature the live log carried.
Measured on the recordings: both halves carry the projector's pattern
(the slots differ by exposure, not by light; the pattern-delta sign
flipped 11 periods out of 16), so **no level evidence may order a tagged
period's subtraction**. The level-vote ordering introduced in the
previous session was itself the bug for tagged streams; it is replaced
by the offline tag rule, and levels remain evidence only for unlabelled
periods. The calibration was fitted under the tag rule — it belongs to
the calibration.

**And the calibration's range, not just the code, was working against
the run.** Reading what the correctly-ordered scenes actually triangulate
to (a scratch calibration with the range gate widened for measurement,
not promoted): the wall sat at **~158-165 mm** — below the calibration's
180 mm floor, which is why every finite sample counted `out-of-range`.
The sixth window (last taken) sits inside the fan fit's asymptote:
every sample behind-asymptote in any ordering, with both buffers
bright — target too close to decode at all, a real physical limit of
this model, not a pairing fault.

**Verified end-to-end from the logged frames:** new rule simulated over
all six recordings - lines tracer: five coherent (one line-7 refusal,
one too-close window); curves tracer (what live runs): refusal families
match the live log line for line. `tools`/GUI suites: GUI 312 OK (15
skipped), pairing tests rewritten to pin the tag rule, including the
measured case where levels shout 11/16 against it.

**For the next run, on evidence:** target **200-300 mm** (m4 replay: the
pipeline yields >1500 points/frame there), not held closer than ~180 mm.
Refusals naming line-7 and beyond are the missing identities - the
honest-distance walk remains the unlock, and it must also state the
below-180 mm behaviour in the calibration's own range.

## 2026-12-05 (latest) — the debug log's first run indicts the calibration's range, and convicts the logger itself

**Run.** The operator ran live reconstruction for 30-40 s on the bench
unit. Result: no cloud, warnings throughout. The log answered the
question immediately — 55 attempts, one result with a cloud (2 points),
and the refusals fell into three families, countable off `log.jsonl`:

- **~23/55** "no traced position came back inside the calibration's
  supported range … ~3,000 behind-asymptote … outside the 180-320 mm
  the calibration was fitted for" — **the target was beyond the m4
  calibration's fitted window for most of the run.** Behind-asymptote
  counts in the thousands: the fan fit puts nearly every sample at
  infinite/negative depth, which is what a wall at over ~320 mm looks
  like to a calibration swept at 150-300 mm.
- **~20/55** "this scene traced line-7 (…line-10), which the calibration
  has no fit for (fitted on line-0…line-6)" — the 12-line fan now
  reaches the detector (step-8 ladder), and the identity rule refuses
  rather than guess: **five fan lines still have no identities**, exactly
  the standing open item.
- **~10/55** partial traces whose ranks don't match — honest refusal.

All three are the refusal policy working as designed since the 3.17 mm
merge withdrawal. What live lacks is not detection; it is a calibration
that covers the room: wider distance coverage **and** the lines beyond
line-6. That is the honest-distance walk (Milestone 12 item 6), and the
warning counts now measure its payoff.

**And: the logger ate its own evidence.** No `frames-*` directory
survived the run even though the log lines named them. Naming was
`frames-<len(kept)>-<hhmmss>`: once the eviction cap pins the count at
6, and live reconstructs about twice a second, two warned results in
one clock second collide on the name — and the failed-write handler
`rmtree`'d the existing recording it collided with. A run of warned
results deleted all of its own frames. Observed by reproduction (8
warned results in one second → one directory left, `FileExistsError
last_error`). Fixed: a per-session monotonic counter in the name, and
the failure path only removes what that call created. Pinned by
`test_warned_results_inside_one_clock_second_survive` (5 warned results
in one second, cap 2: every logged name distinct, the two newest on
disk and replayable, the evicted ones gone). The operator's frames from
this run are unrecoverable; the next warned result keeps its own.

**Suites.** GUI debug-log suite 13 OK (+1 regression test).

**For the next live run, stated plainly.** The app reconstructs on the
m4 calibration: target 180-320 mm, seven identified lines. Pointed at a
far wall it will honestly refuse, and the warning now says so with
counts behind it. A cloud before the distance-walk re-calibration means
getting the target into that window; a cloud at room distances and on
shaped targets needs the walk (which also names line-7 and beyond).

## 2026-12-05 (latest) — live reconstruction gets a debug log, and labelled periods stop being silently discarded

**Reported.** "In the app, when it reconstructs, almost always a warning
comes up. Investigate, and add a log that collects frames and warnings so
this is debuggable."

**What the investigation found (derived from the code, pinned by tests
after).** The banner vocabulary has three sources and they were easy to
conflate:

1. *"Experimental Pika preview — metric scale unverified."* shown under
   every successful live result. That one is a standing honesty label, by
   design (the lateral scale has never been audited) — not a fault.
2. *"gathering periods… N/8 usable of M seen — cannot tell the lit half
   from the ambient one".* On the bench unit this is where the real bug
   lived. `_offer_live_reconstruct` kept only periods whose pane ordering
   came from level evidence (ordering `"level"`). A period the device
   labels with its camera tags (3084/3340 — what the bench unit does)
   orders its panes by tag and reports ordering `"cameras"` — so **every
   labelled period was rejected**, no matter how clear the level votes
   were. A tagged stream could never gather a single period: the banner
   sat on "gathering periods…", and any reconstruction the operator saw
   alongside a warning came from elsewhere. The rejection reason shown
   ("cannot tell the lit half") was also wrong for this case — the app
   *can* tell, from the pooled slot votes it was already keeping for the
   panes; it just never consulted them for reconstruction.
3. *"Nothing reconstructed: <reason>"* refusals — the interesting ones,
   which until now left nothing behind: the words vanished with the next
   period and the frames that produced them were never on disk.

**Fixed (2).** Reconstruction pairing is separated from pane ordering:
`_pika_recon_pair` orders the two buffers by the evidence that actually
means "lit" — the pooled level votes over the device's tags for a
labelled period (the same `_pika_slot_votes` the display uses, the same
semantics as `pika_replay.observations`' level clustering offline), and
the learned orientation for an unlabelled one. Tags name buffers, not
light: which tag carries the light moves (108/210 measurements), so a
tagged period with undecided votes stays correctly refused rather than
guessed. Pane ordering (`_stable_pika_pair`) is untouched.

**Added.** `gui_python/pika_debug_log.py` — a standing `LiveDebugLog`:
- `debug_logs/live-<stamp>/log.jsonl`, one JSON line per live
  reconstruction: status, seconds, point/traced/fitted/matched counts,
  rejection counts, the problems list verbatim, the exact warning, the
  calibration path and its status; failures log too, and gathering
  reasons log once per *change* (they repeat every frame). Warning
  frequency is now countable without opening a frame.
- For every warned or failed result, the exact periods that produced it
  are written as a `pika_capture.py --out`-format recording (`frames.raw`
  + `manifest.json`) — including the device's camera tag as a UVCH-shaped
  metadata record when the period arrived labelled — so **the unchanged
  offline tools replay them**: `pika_look.py`, `pika_depth.py
  --calibration …`, or the app's File ▸ Open Pika capture. Clean results
  log a line and keep no frames; at most 6 recordings per session (the
  ~40 MB kind), oldest deleted; log lines never pruned.
- File ▸ Open Pika live debug log… opens the folder; the session's
  README.txt states the replay commands.

**Gate.** "Any warning during live reconstruction leaves frames on disk
replayable by the existing offline tools" is pinned by tests, at two
levels: the logger's output round-trips through `pika_replay.load_
recording` + `observations` with the lit frames landing lit and the
camera tags surviving to `pika_depth.camera_tag_of` (5 tests + eviction,
clean-skip, note dedup, session restart — 8), the pairing rule by 4
`_pika_recon_pair` tests (swapped arrival order, split votes, unlabelled
orientation, tagged-never-falls-back-to-arrival), and 2 window-level
tests that the real `_on_live_reconstructed` handler logs and saves.

**Suites.** GUI 312 OK (15 skipped, +14 new). No engine, tools or
protocol change; Rust untouched.

**Unresolved.** Whether the operator's app sessions were in case 2
(tagged stream never gathering) or case 3 (real refusals) — the log now
answers that on the next run; nothing on disk yet says which. And case 1
stays: until the lateral audit exists, every clean live result carries
the unverified-scale line, and that is correct behaviour, not a bug to
fix.

## 2026-12-05 (later still) — per-camera reconstruction closes parity and ships its artifact

**Observed.** The three long-red `SummarizeRustParityTests` errors
(`int has no len()`) were one variable shadow in `pika_scene.py`:
`selected` (the fan index) was rebound to the per-observation line list
before the summary dict read it, so Python emitted `fan_selected` as a
list of lines while the engine emitted the index. Fixed; all three
parity tests green without touching the engine.

**Implemented.** Per-camera reconstruction is now tested across the
language boundary, not just inside Rust:
- New parity test `test_a_cameras_calibration_routes_both_sides_to_the_same_camera`
  (m4 flat-250mm, a `cameras` calibration where IR_NEAR matches and a
  500 px-shifted IR_FAR cannot). Both implementations must choose the
  same camera and produce the same points. It found two real gaps:
  the engine refused any `cameras` calibration whose entries lacked
  explicit ranges (now derived from each camera's own `sources`, same
  rule as the top level), and Python's `_camera_sub_calibration`
  dropped a camera's distances when the artifact stated them as
  `sources` records instead of a flat `distances` list — silently
  stripping the camera of any valid depth window. Both fixed.
- Engine `from_value` now refuses a camera entry without usable
  intrinsics (fx<=0 triangulates everything to zero).
- Fresh per-camera artifact `captures/m4/depth_calibration_percam.json`:
  IR_R fitted at 150/200/300 with 250 held out — **scored**, holdout
  rms 3.65 mm (line-0 worst 9.66 mm, at the edge of the bench gate);
  IR_L fitted at 150/300 — **no-holdout** (two distances; holding one
  out leaves the plane fit nothing). Top-level status is the worst of
  the cameras: no-holdout. That is the honest ceiling of the m4 set:
  its captures alternate camera tags by repeat, so no camera has
  enough distinct distances for both a fit and a holdout. A
  per-camera honest-distance walk (Milestone 12 item 6) is the way
  to change that, not more fitting.

**Test sweep.** Rust 192 passed (3 ignored) + 4 integration; Python
tools 436 OK (2 skipped); GUI 298 OK (15 skipped); ctest 2/2.

## Baselines, recorded before any Pika work

Recorded 2026-11-21 on this machine, so a later regression is distinguishable
from something that was already broken.

| Suite | Result |
| --- | --- |
| `python3 -m unittest discover -s tests -p 'test_python_tools.py'` | 99 passed, 0 failed, 2 skipped |
| `.venv/bin/python -m unittest discover -s engine_rust/tests` | 17 passed, 0 failed |
| `cargo test --release` in `engine_rust` — `unittests src/lib.rs` | 92 passed, 0 failed, 1 ignored |
| `cargo test --release` in `engine_rust` — `tests/other_tools.rs` | 4 passed, 0 failed |
| `cargo test --release` in `engine_rust` — doc tests | 0 tests |
| `.venv/bin/python -m unittest discover -s gui_python/tests` | 216 run, **1 failure**, 4 skipped — the failure predates this plan, see below. **Resolved 2026-11-23**; re-run the same day: 235 run, 0 failed, 4 skipped |
| `ctest` in `build/` | **2/2 passed on 2026-11-23.** Catch2 3 is now installed, so `build/` was reconfigured with `-DBUILD_TESTS=ON` and `ctest --output-on-failure -j4` leaves `unit_tests` (4.86 s) and `python_tools` (1.77 s) both passing. Run directly, `build/tests/unit_tests` reports **6621 assertions in 65 test cases, all passed**, exit 0. The row that said the C++ suite had never run here is withdrawn |
| `.venv/bin/python gui_python/app.py --smoke-test` | not run at baseline. **Run 2026-11-23** with `QT_QPA_PLATFORM=offscreen`: exit 0, 30 frames streamed, previews filled, 503,616 points in the 3D view, plane and cylinder fitted and read back out of the STEP it wrote, longest GUI pause 19.7 ms. It needs the venv — system `python3` has no PyQt6 |

The GUI suite takes ~112 s, so run it in the background and read the log rather
than expecting a synchronous shell call to survive it.

### The one failure, and why it is not a code defect

`gui_python/tests/test_app.py:1921`
`ShippedTests.test_the_pop4_is_the_only_scanner_listed` asserts the scanner list
is exactly `["Revopoint POP 4 (USB)"]`. With a Pika on the bus the app lists
`['Revopoint POP 4 (USB)', 'Creality Pika — cannot scan yet']`, because
`Scanner.name` falls back to naming the model from `resources/devices.json` and
`why_not()` says why it cannot be driven. So the test encodes "nothing else is on
this bench", and the bench now has something else on it.

It is left failing, not edited. It is the test that will have to be rewritten
deliberately at milestone 10, when the Pika either joins `DRIVABLE` or is
deliberately hidden — and a green suite that quietly deleted it would hide that
decision.

**Resolved 2026-11-23, in `3670820` ("the suite stops asking lsusb"), and the
decision it was protecting has been made explicitly rather than by accident.**
The scanner-list tests now mock `scanners.plugged_in`, so each one asserts about
the bench what it told the app is on the bench instead of asking the real USB
bus, and a second test —
`test_a_pika_on_the_bus_is_named_but_not_offered_as_a_scanner` — asserts the
Pika is listed as "Creality Pika — cannot scan yet", stays non-`drivable`, and
does not take the selection away from the POP 4. So the decision the old test
was guarding is now stated in a test rather than inferred from a failure. The
suite as of 2026-11-23: 235 run, 0 failed, 4 skipped.

The one ignored Rust test is the opt-in POP 4 hardware test at
`engine_rust/src/hw.rs:618`, `#[ignore = "needs a POP 4 plugged in"]`, run with
`cargo test --release -- --ignored pop4`. The two skipped Python tests skip for
missing dependencies, not missing hardware: `test_tsdf_reconstructs_mesh_from_synthetic_depth`
skips because open3d is not installed, and `test_recovers_planted_row_warp`
because numpy/opencv are not. Both would run in an environment built per the
README, so a Pika change that breaks them must not be written off as a skip.

## Evidence on this machine

Both captures are 120 s, taken 2026-11-21, device `2bc5:0c0b` at bus 2 device 9.
They now live in `captures/` at the repository root, which keeps them across
reboots but out of git — `.gitignore` line 6 is `*.pcapng`, so they are ignored
wherever they sit. `captures/README.md` is tracked and carries the same inventory.

```
captures/pika-laser-startup.pcapng    1,046,560,840 B
  sha256 046cd519746803ad0787b71af297564ceb4ed0757271cadb73eb95355ee4f279
captures/pika-speckle-startup.pcapng    882,550,008 B
  sha256 16dda01d1e3de9c32c0d484ea35be4698eb23b9a0094fa8aa63b41f269c58a36
```

Reproduce the analysis with:

```sh
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --timeline
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --streams
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --compare captures/pika-speckle-startup.pcapng
```

## Milestones

- [x] **1. Evidence and baselines** — baselines recorded above, captures moved
      out of `/tmp` into `captures/`, and the fixtures the decoder tests need are
      in `tests/fixtures/pika/`. Cutting them exposed a wrong finding: see
      "Corrections the fixtures forced" below.
- [ ] **2. Reliable laser-mode session** — *run on the bench 2026-11-22, which
      found two defects since fixed; see "Milestone 2 acceptance" below.*
      `tools/pika_session.py` reads the unit's own 4034 list, writes the
      selected entry to 1043 on the narrowest control wide enough for 66 bytes,
      settles, reads it back, optionally streams and lights the projector, and
      restores on every way out — refused write, a read-back that disagrees,
      Ctrl-C, SIGTERM, ENODEV, a stream that dies with the gates set. 23 tests
      against a fake unit cover those exits. `tools/pika_state.py` asks the unit
      itself whether any gate is still lit and whether the mode came back, and on
      the bench it is the one that caught the mode that had not come back. Five
      warm starts, both cancellation signals, `kill -9` and the mode round trip
      are done; pulling the cable mid-stream is not.
- [ ] **3. Data and timing model** — *the offline half is done, the bench half
      is not.* A frame period, cut on the device clock, is the unit; two whole
      buffers of one period are one observation; the low bit of the state word
      is the exposure tag (the kind byte orders the pair, it does not label it);
      and the same 12-byte payload header frames both the bulk-IN stream and the
      metadata node, so one segmenter reads both paths — `tools/pika_replay.py`
      and `tools/re_probe/pika_bulk_stream.py` implement it, with fixtures
      `de-buffer-timing.json`, `laser-bus-framing.json` and
      `laser-meta-records.json`. Device and host clocks diverge ~1.3%, so
      neither is a proxy for the other. What is missing is controlled scenes at
      known distances, the relation between the two exposures and the exposure
      property, and whether the device produces disparity at all.

      Worth stating precisely, because it changes what can start next: the
      milestone's own **Done when** — "the mapping from incoming buffers to one
      reconstructable observation is written down, and replay reproduces the
      grouping and rejects incomplete observations" — **is met**. The mapping is
      in `docs/protocol/RE_NOTES.md` (the buffer-to-observation section and the
      two framing sections), and replay reproduces the live grouping buffer for
      buffer on a real recording while naming every reject. What is *not* met is
      the milestone body's controlled scenes, and those are what decide the
      difference between "a decoder can be developed offline" and "we know what
      the decoder is supposed to output". Milestones 4 and 5 need the second.
- [ ] **4. Calibration for reconstruction** — the 4027 access question is closed:
      our own transport reads all 152 bytes in one READ by taking the reply off a
      wide-enough XU control (see below). What remains here is `z0 = 0` and
      validation against measured targets, or external calibration.
- [ ] **5. Laser depth offline** — first proof point: one correct Pika depth
      frame, with invalid observations rejected.
- [ ] **6. Native Pika sensor backend** — C++ sensor plus the Rust/Python frame
      contract, app still not advertising scanning.
- [ ] **7. Tracking** — measure whether existing registration holds on laser
      data before building the marker path.
- [ ] **8. App workflow** — device selection, states, controls, threading.
- [ ] **9. Fusion, meshing, saving, export.**
- [ ] **10. Qualification, then `2bc5:0c0b` into `DRIVABLE`.**

## Milestone 2 acceptance: run on the bench, 2026-11-22

The unit was on the bus in standby (`2bc5:0c0b`, bus 002 device 011, physical
port `2-1`). Every `pika_state.py` call below is the read-only audit. The
recordings are in `captures/m2-acceptance/`, alongside the pcap files and
equally out of git.

**Two things the checklist got wrong before it was run**, and both matter the
next time anyone runs it:

- It expected `--expect-mode 'Speckle Scan'`. This unit sits in **`Laser Lines
  Scan`** in standby, and `pika_session.py` restores the mode it found at
  connect — so the audit has to expect `Laser Lines`, read off the unit, not
  assumed from the old captures.
- It audits immediately after each session. **Right after a run closes the XU
  channel briefly refuses GETs**, and an audit then reports some or all gates
  `UNKNOWN` and exits 1. Seen three times (after `kill -9`, after a
  `probe_pika_protocol.py --force-clean`, after an ordinary lit capture), and it
  cleared within tens of seconds every time — measured window: `UNKNOWN` at +3 s,
  clean at +20 s. The audit is right not to certify on an unreadable property; the
  checklist is wrong to read that as a leak. Leave a few seconds.

What lights the sensor in `Laser Lines Scan`, measured rather than assumed:

| preset | what the sensor saw |
| --- | --- |
| `laser1` (gate 3) | dark, mean 16.9 |
| `laser2` (gate 152) | dark, mean 17.8, max 23 |
| `line-mode-1` (192=1, gate 3) | dark, mean 17.8 |
| `line-mode-3` (192=3, gate 3) | dark, mean 17.8 |
| `line-mode-0` (192=0, gate 3) | dim, mean 18.1, max 255 |
| `line-mode-6` (192=6, gate 3) | **lit/ambient x12/x12**, mean 25.4 |
| `speckle-lit` (192=6, 3, 152) | **lit/ambient x12/x12**, mean 25.3 |

So the checklist's `--lit laser1` could never have passed its own "reports lit
rather than dark" criterion: **gate 3 alone does not light this unit in `Laser
Lines Scan`.** What lights it is modifier **192 = 6 together with gate 3** — the
same combination `speckle-lit` uses, which says 192=6 is the projector drive and
not a Speckle-only pin. Gate 152 on its own does nothing. The runs below use
`line-mode-6`.

The commands, as they should be run next time — mode read off the unit, a lit
preset that actually lights it, and a pause before each audit:

```sh
# 0. what the unit is sitting in before anything is touched
python3 tools/pika_state.py; echo "exit=$?"      # note the work mode it reports
python3 tools/pika_session.py --list             # its own names for the modes

# 1. warm starts, repeated: switch, light, stream, come back, audit
for i in 1 2 3 4 5; do
  python3 tools/pika_session.py --mode laser --capture 24 --lit line-mode-6 \
      --out captures/m2-acceptance/warm-$i || break
  sleep 3
  python3 tools/pika_state.py --expect-mode 'Laser Lines' || break
done

# 2. the mode write itself, and the restore of it
python3 tools/pika_session.py --mode speckle --capture 24 --lit speckle-lit \
    --out captures/m2-acceptance/speckle-1
sleep 3
python3 tools/pika_state.py --expect-mode 'Laser Lines'

# 3. cancellation mid-stream, then the audit
python3 tools/pika_session.py --mode laser --capture 300 --lit line-mode-6 &
sleep 8; kill -INT $!; wait
sleep 3; python3 tools/pika_state.py --expect-mode 'Laser Lines'

# 4. the same with SIGTERM, and with SIGKILL. `kill -9` runs no finally at all,
#    which is exactly why the audit is a separate command and not a line the
#    session tool prints on its way out.
python3 tools/pika_session.py --mode laser --capture 300 --lit line-mode-6 &
sleep 8; kill -TERM $!; wait
sleep 3; python3 tools/pika_state.py --expect-mode 'Laser Lines'
python3 tools/pika_session.py --mode laser --capture 300 --lit line-mode-6 &
sleep 8; kill -9 $!; wait
sleep 3; python3 tools/pika_state.py --expect-mode 'Laser Lines'   # may
                                                                   # legitimately
                                                                   # report
                                                                   # UNKNOWN
# 5. pulled mid-stream, replugged, audited
python3 tools/pika_session.py --mode laser --capture 300 --lit line-mode-6 &
sleep 6; <unplug>; wait
python3 tools/pika_state.py; echo "exit=$?"                # 2: nothing to ask
python3 tools/pika_state.py --expect-mode 'Laser Lines'    # after replug

# 6. what the recordings that survived say
python3 tools/pika_replay.py captures/m2-acceptance/warm-1

# 7. and put the bench back: gates dark, exposure at the device's own default
python3 tools/probe_pika_protocol.py --preset off --no-capture --force-clean
```

### Passed

- **Baseline audit before anything was touched**: clean, exit 0. Nine gates 0,
  four modifiers 0, exposure 1000, mode `Laser Lines Scan`.
- **Five warm starts back to back** (`--mode laser --capture 24 --lit
  line-mode-6 --out ...`): every session exit 0, every one reporting
  `dark/ambient x12, lit/unclassified x12`, every audit after it clean.
- **No redundant write**: the unit was already in `Laser Lines Scan`, so nothing
  went to 1043 and it streamed anyway — the control for a run that does write.
- **The mode write path**: `--mode speckle` wrote 66 bytes to 1043, the unit
  reported `Speckle Scan`, and lit frames streamed in it.
- **Ctrl-C and SIGTERM mid-stream**: exit 130 and 143, `status: interrupted`,
  gates put back, audit clean both times.
- **SIGKILL mid-stream**: exit 137, no cleanup ran, and the audit exited 1 —
  reporting every gate `UNKNOWN` rather than 0. That is the case the audit exists
  for: the state could not be read, so it refused to call it clean. It read clean
  again within about 40 s, unaided.
- **The M2→M3 bridge**: `warm-1` replays as 24 buffers → **12 observations, 0
  rejected**, period ~11.7 ms, two exposures a period. `speckle-1`: 24 buffers →
  11 observations, 2 rejected, period ~10.5 ms.
- **Not hardcodeable**: the exposure-tag slot order is **`0/1` in `Laser Lines
  Scan` and `1/0` in `Speckle Scan`**. A decoder that decides which half of the
  period is lit by its position is wrong for one of the two modes; the replay
  reads the unit's own tag, which is why both come out right.
- **Bench left as found**: `--preset off --no-capture --force-clean`, then a
  clean audit — `Laser Lines Scan`, every gate and modifier 0, exposure back to
  the device default 1000.

### Found, and fixed

1. **A mode the unit leaves again after the restore was reported as restored.**
   The `--mode speckle` run wrote the restore, its own read-back said `Laser
   Lines Scan`, the run printed `restored: True` and exited 0 — and the audit,
   seconds later, found the unit back in **`Speckle Scan`**, the mode the run had
   selected. The first agreement is the switch still landing. `restore_mode()` now
   re-reads 1043 after `RESTORE_CONFIRM_SECONDS` (3 s) and reports the second
   answer, and a run whose mode did not stick exits 1 as `mode-not-restored`
   rather than 0. Re-run on the unit after the fix: `restore: still 'Laser Lines
   Scan' 3.0 s later`. The unit had settled back on its own by then, so the defect
   is in the report and not in the write — but a tool that exits 0 with the unit
   in a mode nobody asked for is exactly what this milestone forbids.
2. **A stream that never starts ended in a traceback.** One run in about twelve
   answered `no frame from /dev/video2 after 3 waits` and died in a `RuntimeError`
   traceback. The `finally` still put the gates back, but the output read as a
   broken tool and said nothing about the unit, and the audit run right after it
   exited 1. `run_session()` now reports `status: stream-failed` and exits 1.
   **Not reproduced**: holding `/dev/video2` open from another process does not
   trigger it — the second opener streams fine — so it is recorded as
   intermittent, roughly one run in twelve, cause unknown.
3. **A clean unit was reported as left lit.** A `--mode speckle --lit
   speckle-lit` run exited 1 with `illumination gates NOT all restored: [(192, 6,
   0)]`, and the audit minutes later found the unit dark, in `Laser Lines Scan`,
   with 192 at 0. The gates go dark *before* the mode goes back — the order
   `pika_capture` uses, emitters before state — and prop 192 refuses every write
   while Speckle still pins it. So the teardown's refusal described the mode, not
   the bench. After the mode restore the run now re-reads each property it could
   not set and reports the unit as it actually is: `prop 192 reads 0 again now the
   mode is back: it was held by the work mode, not left set by this run`, exit 0.
   A property that *still* reads elsewhere after the mode returns stays on the
   list and still fails the run — the re-check is not a way to lose the warning.

Five tests cover the three fixes and the boundary between the last two
(`test_a_mode_the_unit_leaves_again_is_not_reported_restored`,
`test_a_stream_that_never_starts_is_a_status_not_a_traceback`,
`test_a_protocol_error_on_the_stream_path_is_not_a_stream_failure` — needed
because `SessionError` is a `RuntimeError` subclass and the new handler would
otherwise report a refused control as a stream that did not deliver — and
`test_a_property_the_work_mode_holds_is_not_reported_left_set` with its
counterparts `test_a_property_still_elsewhere_when_the_mode_is_back_stays_reported`
and `test_a_property_that_cannot_be_read_is_not_treated_as_restored`, which keep
the re-check from becoming a way to lose the warning. The Python suite is 203
tests, OK, 2 skipped; 26 of them are the session tool's.

### Not run

**Pulled mid-stream.** It needs a hand on the cable, and there is no root on this
machine, so unbinding the USB driver as a stand-in is not available either. The
`ENODEV` path is unit-tested, and the SIGKILL case above is the closest bench
evidence: a session that dies without cleanup leaves a unit whose state cannot be
read, and the audit says so instead of saying clean.

### Measured, not defects

- The unit answers the **heartbeat (opcode 5) `UNSUPPORTED`**. Every property GET
  works anyway, so the audit's heartbeat is dead weight on this firmware — it is
  reported as a warning and does not change the verdict.
- Prop **192 is pinned by the work mode**: 0 in `Laser Lines Scan`, 6 in `Speckle
  Scan`, and every write to it in `Speckle Scan` answers `DEVICE_BUSY` (three
  retries, then reported). Gate **152 also refuses its write in `Speckle Scan`**
  and takes it in `Laser Lines Scan`. A run that selects Speckle therefore reports
  the refused write while the mode still holds it, re-reads it once the mode is
  back, finds 192 at 0 on its own, and exits clean — which is what the audit
  agrees with. The refusal is the mode defending its own property, not the run
  leaving the bench lit; only a property that still reads elsewhere after the mode
  returns is a leftover.
- Exposure is restored to **the value found at connect**, not to the device
  default, so a raised exposure survives every later run. That is the intended
  rule — a run must not invent a baseline — but it means the bench drifts, and
  `--force-clean` is how it comes back to 1000.

## Next action

**Current, as of 2026-11-23, in order:**

1. Read the span across the laser lines on the target with a steel rule at a
   measured distance and score it — `pika_depth.py --lateral-span-mm MM
   --lateral-distance-mm MM`. This is the one measurement that decides whether
   the XYZ can be trusted. The depth already has been scored; no further distance
   sweep, at any number of distances, substitutes for it.
2. Run a sweep end to end with `tools/pika_collect_distance.py`, so the capture
   half — state check, control run, lit run — has run on a real bench and not only
   inside a test.
3. With the unit in hand, settle why an interior line drops out at 150 mm
   (column ≈448) and why a different one drops between repeats.
4. Operator-assisted: pull the cable mid-stream and reconnect, to close
   milestone 2's last case.
5. Then milestone 5's acceptance — a stepped target, a curved one, an observation
   rejected on purpose, the float-millimetre audit — before any of milestone 6.

*(The entry below is left as it was written. The protocol it was pointing at is
now written out under "Step 2: the capture protocol for the distance sweep".)*

Milestone 2 is qualified except for the unplug case, which needs a hand on the
cable. Milestone 3's bench half is next: controlled scenes at known distances,
which the unit is now wired for — `pika_session.py --out` writes a recording
`pika_replay.py` reads, and the first ones are already in
`captures/m2-acceptance/`. Milestone 5 still cannot be honestly attempted until
one of those recordings is of a scene at a known distance rather than of the
bench.

## Things that have already bitten, so they get checked

- **Write order, and redundant writes.** Emitter gates go before the stream
  opens; the same writes mid-stream do nothing, and writing a property to the
  value it already holds answers `DEVICE_BUSY` — redundant writes are not
  harmless.
- **The first ~8 frames of any capture.** Settling is measured from stream start,
  not from the write: frames 0–3 still show the previous state, 4–7 dip dark,
  steady from 8 on. A ~12-frame capture straddles the dip.
- **Pairing buffers by index parity is the wrong key.** The lit/ambient order is
  not stable between runs (one run gave dim-then-lit 20/20, another lit-then-dim
  17/19); pair by kernel timestamp gap and classify by brightness.
- **Whole-millimetre truncation** into the engine's `u16` depth buffers.
- **Structure sizes.** The commit block is 26 bytes, six past UVC 1.1; a probe
  struct read as 20 bytes mis-parses `wMaxTransferSize` and everything after it.
- **Selector names.** Terminal and processing-unit selectors share numbers;
  `uvc_selector_name()` namespaces them, so do not read a raw selector number
  as if it were unique.
- **Property 4027** declares 152 bytes, and a reader that takes the reply off
  the 64-byte XU control gets the same first 54 at every offset. Do not conclude
  the rest is zeros, and do not conclude it is unreachable either: the answer is
  which control the reply is read from. See the correction below.
- **A mode write that the read-back agrees with has not necessarily landed.**
  Measured 2026-11-22: the restore's own GET of 1043 said `Laser Lines Scan`, and
  the unit was in `Speckle Scan` seconds later. Confirm a restore with a second
  read after a settle, and treat the second answer as the state.
- **Gate 3 is not the line laser.** In `Laser Lines Scan` the sensor stays dark
  on gate 3 alone, and lights on **modifier 192 = 6 with gate 3**. Gate 152 alone
  does nothing. A `--lit laser1` acceptance run reports `dark` and reads as a
  failure of the run rather than of the preset.
- **192 and 152 are pinned or refused by the work mode.** 192 reads 0 in `Laser
  Lines Scan` and 6 in `Speckle Scan` and refuses every write in Speckle; 152
  refuses its write in Speckle and takes it in Laser. Check the mode before
  treating a refused gate as a fault.
- **An audit run immediately after a session can read every property as
  `UNKNOWN`.** The XU channel briefly refuses GETs right after a run closes; it
  clears in tens of seconds. Leave a few seconds before concluding a leak.

## Corrections the fixtures forced (milestone 1)

Cutting the fixtures was supposed to pin down what was already known. It changed
two things, and both were things being relied on.

- **The 4027 "offset bug" was our own read path, not the device.** Across both
  full captures the app never sends a `READ_STRUCTURE_DATA` with a nonzero
  offset; every READ asks for the property's whole declared size, and the answer
  comes back on a wide control IN. All 152 bytes of 4027 are there, and they
  decode cleanly — orthonormal rotation, a 19.39 mm DE→RGB translation.
  `MAX_CHUNK = 54` and the "GET_CUR above 64 answers ENOBUFS" note in
  `tools/pika_calibration.py` were both about selector 2 only.
- **...and the capture's claim now holds off our own ioctl.** Running
  `tools/re_probe/pika_xu_selector_probe.py` on the bench unit: `GET_LEN` answers
  512 for selector 1, 64 for selector 2, 1024 for selector 3, and nothing for 4-6
  — matching the descriptor's `bmControls = 0x07`. Reading 4027 with the reply on
  selector 2 gives 54 bytes; on selector 1 or 3 it gives all 152, and those 152
  decode to exactly the values in the capture fixture. `XuTransport.use_wide_reply()`
  now picks the narrowest control that fits, and `pika_calibration.py` uses it:
  4027 reads 152/152 and 4034 reads 156/156, both in a single READ where 4034 used
  to take three pages. Paging survives only as the fallback for a unit with no
  wide control.
- **Selecting fixture traffic by usbmon `urb_id` is wrong, and was wrong in the
  first version of the extractor.** `urb_id` is a kernel pointer and gets reused:
  asking for "every record with these ids" pulled 2021 records for 28
  transactions, most of them from elsewhere in the 120 s, and the fixture looked
  plausible while containing traffic from the wrong part of the session. The
  extractor now keys on the packet blocks each transaction was built from. Any
  future carving has to do the same.

Also confirmed rather than changed: the mode-write checksums
(`0e73d8ce…` laser at t+55.048, `9ed34753…` speckle), the opcode-25 page map
(162 requests, 151 distinct addresses, three contiguous ranges
`0x400–0xc400`, `0x14000–0x18000`, `0x1e000–0x2a000`, 111 zero pages, 51 with
content, 50 distinct payloads), and that the speckle session issues opcode 25
zero times.

The Python tools suite is now **197 run, 0 failed, 2 skipped** (baseline 99).
The growth is 8 fixture evidence tests and 7 pinning the selector finding
(milestone 1), then the mode-write, session-exit, replay, bulk-stream framing and
metadata-record-framing tests, and 15 on the new `tools/pika_state.py` audit. One
of the fixture tests compares the capture's decoded 4027/4034 against the same
structures read live off the unit, so the two independent routes to those bytes
cannot drift apart silently. Everything else in the baseline table is unchanged.

## Milestone 3 scene measurement: what sets the threshold (2026-11-22)

`tools/pika_scene.py` measures where the projected lines are. The bench half of
milestone 3 turned into a question about the one number in it that the scene does
not settle for itself: the signal level above which a pixel counts as part of a
line.

**What the exposure sweep says.** `captures/m3-exposure/` is the same desk
(whiteboard at ~300 mm) at six IR exposures, 200 to 3000. At a fixed 2-level
threshold the scene is a different scene at every exposure:

| exposure | rows carrying signal (of 960) | median row, columns (of 1280) | widest row | peaks |
|---|---|---|---|---|
| 200  | 688 | 20  | 211 | 19  |
| 500  | 915 | 84  | 339 | 52  |
| 1000 | 958 | 168 | 489 | 59  |
| 1500 | 960 | 220 | 546 | 80  |
| 2000 | 960 | 274 | 600 | 90  |
| 3000 | 960 | 393 | 755 | 114 |

No fixed threshold reads that as a line pattern: at the low end the lines are
barely above the floor, at the high end the whole frame is above it and the
"lines" are the desk's own texture.

**What replaced it.** The threshold is now taken from the recording: the 99th
percentile of the pattern difference, clipped pixels left out, times
`SIGNAL_OVER_P99` (0.5), floored at `DEFAULT_MIN_SIGNAL`. Across the same sweep
that gives 7, 16, 28, 36, 40 and 45 levels, and the row profile stops moving with
the exposure:

| exposure | threshold | rows carrying signal | median row | widest row | peaks |
|---|---|---|---|---|---|
| 200  | 7.0  | 458 | 0  | 169 | 13 |
| 500  | 16.1 | 470 | 0  | 174 | 10 |
| 1000 | 27.5 | 487 | 1  | 178 | 11 |
| 1500 | 35.5 | 505 | 2  | 182 | 14 |
| 2000 | 40.5 | 524 | 3  | 190 | 14 |
| 3000 | 44.5 | 604 | 11 | 202 | 19 |

(The "peaks" column in both tables is the median number of lines measured per
observation; the sweep below counts peaks on the mean of the observations' row
profiles, which is a steadier number and not the same one.)

**Two defects the real data forced out of the unit tests.**

- *The clip is not a level of the scene.* Four columns pinned at the clip level
  set the 99th percentile at 230, which put the threshold above the 30-level line
  those same columns were meant to be ignored by, and the line vanished. The
  percentile now excludes exactly the pixels `centroid_rows` refuses to fit.
- *Track stealing in `aggregate`.* Matching each line to the nearest existing
  track let one line claim a track another line in the same observation had
  already reached, merging two lines into one. `_assign` sorts every candidate
  pair by distance and takes them greedily, so a track is claimed once per
  observation.

**What is still open, and is now reported instead of hidden.** The line count on
that desk is not a property of the desk: `analyze` prints the peak count at 0.25,
0.5, 1.0 and 2.0 times the scene level, and at exposure 200 it runs 11, 11, 20,
23 across that range. Settling it needs ground truth for how many lines the work
mode projects, which is a question for the device, not for the recording.
`MAX_PLAUSIBLE_LINES` (20) made an implausible count print a warning rather than a
table that reads like measurements. That constant is gone; why it is gone is the
next section.

The Python tools suite was then **224 run, 0 failed, 2 skipped** (21 of them on
`pika_scene.py`, including the two defects above as regression tests).

## A controlled target at 200 mm: lines at 192=0, a speckle field at 192=6

**The previous section's conclusion was wrong, and the way it went wrong is the
finding.** It said the projected pattern is not lines. That was measured at
`192=6` only, and the sweep that decided "only 6 puts light on the scene" used
the **frame mean** as the light detector. Seven lines two columns wide across
1280 columns move the frame mean by about 0.05 levels, so a run with lines in it
printed `no lit/ambient split` and got read as dark. `line-mode-0` - the run
recorded as "dark, buffer levels 16.09..16.41" - has seven lines in it.

Two things had to be fixed before the scene could be seen at all:

- **The mean is the wrong detector for a sparse pattern.** `pika_look.py` writes
  the buffers out as pictures instead: `ambient.png`, `lit.png`,
  `difference.png`, `difference-mean.png`, `difference-zoom.png`. It prints the
  stretch window it used with every picture, and a difference whose real range
  is under one level is written flat and called flat - auto-stretching a flat
  field to full contrast draws structure the scene does not have, and a picture
  persuades in a way a printed range does not.
- **A closed-gate run still yields lit/ambient pairs, and its difference repeats
  at r = 0.86.** `pika_replay.observations` labels the two buffers of a period
  from the device's own exposure tag, and the tag keeps talking when every gate
  is shut. The subtraction of two buffers of the same dark scene is not zero:
  the two tagged slots are not the same instrument, and bright scene features
  differ between them by up to 175 levels, period after period. So repetition
  proves the difference is not noise and proves nothing about the projector.
  `pika_look.py --control RUN` subtracts a closed-gate run of the same scene and
  reports how much of the difference that removes.

The sweep, redone at exposure 1000 on the same cardboard with a closed-gate
control of the same scene (`captures/m3-target/lines1000-*`), gate writes read
back on every run:

| 192 | gate 3 write | correlates with the closed-gate control | what the picture shows |
| --- | --- | --- | --- |
| 0 | taken | r = 0.54 | **seven lines, full frame height**, slightly curved |
| 1 | refused, reads 0 | r = 0.95 | nothing |
| 2 | refused, reads 0 | - | stream failed: no frame after 3 waits |
| 3 | refused, reads 0 | r = 0.99 | nothing |
| 4 | taken | r = 0.995 | nothing at exposure 1000 |
| 5 | refused, reads 0 | - | stream failed |
| 6 | taken | - | dense dot field inside a rectangular footprint (exposure 400) |

So the old table conflated two different failures: for 192 = 1, 2, 3 and 5
**gate 3 refuses its own write** (`prop 3 reads 0, not 1`), which is why those
runs are dark or do not stream at all, whereas 0, 4 and 6 take the gate. And
`192` is a pattern selector with two observed settings: **0 throws lines, 6
throws a dot field**. The dot-field analysis taken on
`cardboard-200-exp400` stands for `192=6` - 1341 pieces, median 4 x 5 px,
elongation 1.85, widest span fraction 0.013, `line_like: False` - it just does
not describe the whole device.

**Two axis bugs, both of which had to go before the lines could be counted.**
The 192=0 pattern runs **top to bottom**, and the tool was built for lines
running left to right:

- `measure_pattern` profiles rows. On vertical lines that profile is flat, and
  the peaks it returns are the profile's own texture: the 192=0 scene came back
  with **107 "lines" and none of the seven real ones**. The same difference
  image profiles at **580x contrast along columns and 2x along rows**.
  `line_axis()` now reads which axis carries the structure (margin 1.5, so a
  speckle field - equal on both axes - stays on the row profile it has always
  used), and the finder works on the transposed frame. The JSON carries
  `line_axis` and `line_axis_note`, because when the axis is vertical a line's
  `center` is a column and its profile runs down rows.
- `pattern_shape`'s span gate measured the longest piece only against the frame
  **width**. A line that runs the height of the frame is two columns of a
  possible 1280, so the gate that exists to reject speckle called the real lines
  blobs. The gate now takes the longer extent against the frame dimension that
  goes with it (`widest_span_fraction`, `tallest_height`, `orientation`): the
  192=0 scene reads `orientation: vertical`, `widest_span_fraction: 0.89`,
  `line_like: True`, while the speckle runs stay at 0.013 / `False`.

**What the tool says now, instead of a plausible count.**

- `pattern_shape` measures the pattern's shape and the report prints it: pieces,
  median span, elongation, neighbour spacing, widest piece. `line_like` is a
  rejection test and not a claim about the projector - a piece of pattern has to
  span a quarter of the frame and be three times longer than it is wide before a
  peak in the row profile is allowed to be called a line. On the cardboard the
  widest piece spans 13 of 1280 columns, so the report now prints: *"this pattern
  is not a set of lines, so those peaks are not lines either ... 119 peaks per
  observation is the texture of a blob field. That count holding steady across the
  threshold sweep (125, 117, 55, 0) does not make it a measurement."*
- `lit_clipped_pixels` counts the clip where the clip actually happens - the lit
  buffer. The cardboard had 0.002% / 0.167% / 1.489% of its lit pixels at the clip
  at exposures 400 / 1000 / 2000, and **zero** difference pixels at 255 in all
  three, because a lit pixel pinned at 255 over an ambient of 16 subtracts to
  239. The old single `clipped_pixels` reported the difference and said 0.
- `fit_distance` now carries `not_line_like`, and `format_fit` prints which runs
  it refuses to let join a straight line silently: a row matched across a speckle
  field is a match between grains, not between projected lines.

**Device state after every run** was checked with `pika_state.py`: `state: clean`
- every illumination gate 0, every modifier 0, exposure back to the default 1000,
still in Laser Lines Scan. The emitters are not left running, including after the
run where the unit stopped streaming.

**What this does to the plan.** The previous entry said the blocker was "a scene
whose projected pattern is resolvable at all". It is not: `192=0` resolves, on
the desk and on cardboard at 200 mm, into seven lines running 87 per cent of the
frame height. What is left
is a measurement problem inside a scene that now works:

1. **The peak finder split each curved line; the tracer settles it.** Profiling
   the whole frame at once, `192=0` at exposure 1000 returned 16 line centers for
   the seven the picture shows, in pairs 13-15 columns apart, because a line
   drifts as it runs and in the transposed frame one line occupies several rows.
   `pika_look.py --trace` now bands the frame **along** the lines instead - 32
   rows a band, the strongest level each position reaches inside that band, the
   peaks joined to whichever open track they are nearest to - and returns seven
   tracks, which is what the picture shows.
   Measured on `lines1000-line-mode-0`, control-subtracted, threshold 6.7 levels:

   | line | column at mid-frame | drifts along its run | covers | wide |
   | ---- | ------------------- | -------------------- | ------ | ---- |
   | 1 | 324 | 20 px | 0.87 of the frame | 2 px |
   | 2 | 413 | 17 px | 0.87 | 1 px |
   | 3 | 500 | 15 px | 0.87 | 2 px |
   | 4 | 587 | 14 px | 0.87 | 1 px |
   | 5 | 673 | 13 px | 0.87 | 2 px |
   | 6 | 762 | 14 px | 0.87 | 1 px |
   | 7 | 853 | 16 px | 0.87 | 2 px |

   Seven, spaced 88-89 columns apart, one or two columns wide, each running 87
   per cent of the frame height and sliding 13-20 columns along it. The count
   holds at thresholds from 4 to 15 levels, and the same seven peaks come back
   band after band, so it is the pattern and not the knob. The picture is
   `captures/m3-target/lines1000-line-mode-0/lines-traced.png`: the control-
   subtracted difference at window 0..60 magnified 2x, each track drawn over it
   in red and numbered in yellow.

   Two bright things are in that frame and are not lines, and the span filter is
   what keeps them out of the count: a five-column streak at columns 86-90
   reaching 12 levels, and a ten-column feature at the right edge, columns
   1234-1243, reaching 88. Neither sits on the 88-column grid the seven sit on,
   and neither runs along the frame.

2. **Then the distance fit can be attempted**, at several measured distances,
   with the closed-gate control run beside every capture.
3. `tools/pika_mode_probe.py --timeline-seconds 10-15` still has value: it says
   which of these settings the vendor pipeline actually drives, and whether
   values 1-5 of `192` are reachable at all (gate 3 refuses them in the current
   work mode).

The suite is now **240 run, 0 failed, 2 skipped**. Six are new on `pika_look.py`:
a drifting line stays one track rather than three, the same for lines running the
other way, a line that fades out over part of the frame is still one line, the
traced picture marks the lines and leaves every other pixel as the data had it,
an RGB PNG declares its three channels and stores its rows, and the array form of
the stretch keeps the flat rule.

Chasing the tracer also exposed a fault in the test file itself: the
`if __name__ == "__main__"` guard sat in the middle of it, above `PikaLookTests`,
so running the file directly collected 230 of the 240 tests and every
`pika_look` test in the file silently never ran. The guard is at the end now. The
count the previous entry quoted was the count of tests that were not being run.

## One finder for the picture and the measurement: shared tracer, control subtraction, first distance fit (2026-11-22)

Four changes, all on the offline half of milestone 3.

1. **The tracer moved into `pika_scene.py`.** `trace_lines` and its helpers were
   copied out of `pika_look.py` and the picture tool now imports them. A picture
   of lines and a report of lines that use different finders are two different
   measurements, and any disagreement between them would have been about the
   finder rather than about the scene. On `lines1000-line-mode-0` with the
   closed-gate control taken out, the two tools now agree to about one column:
   `pika_look.py --trace` says 324, 413, 500, 586, 673, 762, 853 and
   `pika_scene.py` says 325.3, 413.8, 500.4, 587.2, 673.8, 762.0, 853.4.

2. **The band is sized off the frame, not fixed at 32.** A band has to be smaller
   than the frame for the joining to have anything to join, and the extent that
   decides it is the one the lines run *along* - the height for lines running top
   to bottom, the width for lines running left to right. The rule is
   `max(4, min(TRACE_BAND, extent // 4))`, and it now lives inside `trace_lines`
   so the picture tool gets it too: 32 rows on the bench's 960-row frame, which is
   what the tracer was tuned at, and 10 columns on a frame whose lines run across
   40 of them rather than the 32 a band sized off the height would give there -
   four bands to join instead of two.

3. **A control run is subtracted before anything is measured.** `--control
   RECORDING` names a recording of the same scene with the gates closed; its mean
   difference comes out of every observation of the lit run, before the threshold,
   before the axis test and before the tracer - not merely off the reported mean,
   because the standing difference between the two tagged buffers of a period is
   inside each of them and a threshold computed on top of it is set by the sensor
   rather than by the projector. Measured on the bench, `lines1000-off` (16
   closed-gate observations) correlates with `lines1000-line-mode-0`'s difference
   at **r = 0.536**. The sentence that stood here — "over half of what that run's
   lit-minus-ambient difference was is not the projector" — was a wrong reading of
   that number; the measurement stands, the interpretation did not, and the
   correction is under "Two readings corrected" below. The same seven lines
   survive the subtraction, positions moved by about one column, and the wander
   along each track comes down — drift 16.7-31.1 px unsubtracted against
   16.8-27.7 px subtracted, and the residual against a straight line roughly
   halves (4.4-16.5 down to 2.4-8.7 — **columns**, a position residual, not
   levels; see the same correction). Refusing a control of another frame size, and
   refusing one with nothing in it, are both errors rather than silent zeros.

4. **The distance fit is built on traced lines.** `fit_distance` groups a line
   across runs by the tracer's rank identity (`line-0`, `line-1`, ...) instead of
   by proximity, because the position is the very quantity a distance fit expects
   to move. It reads the position on the axis the lines run *across* - a column
   for a line running the height of the frame, where `median_row` is the middle of
   the line's own run and fitting that fits the length of a line - and
   `--holdout-mm` keeps one distance out of the fit and then recovers it from the
   position alone.

Found by running the fit on real summaries rather than by a test: handing it a mix
of summaries - the 192=0 run, which has traced lines, and the 192=1/3/4 runs,
which have one whole-frame peak each - raised `TypeError: unsupported operand
type(s) for -: 'str' and 'str'` in the identity comparison. The grouping decision
had been taken once for the whole set ("are all the identities strings?"), so a
group opened with a `line-N` string was then compared against an integer center.
It is now taken per pair: two traced identities match exactly, two untraced peaks
match by proximity as they always did, and a traced line is never matched to an
untraced peak at all - a rank across the frame and a position in it are not the
same kind of identity. The fit result carries `mixed_identities` and the report
says so out loud, because a fit that mixes the two kinds can split one line in
two.

What the bench still cannot answer is the same as before: all four `lines1000-*`
runs are at the same 200 mm, so the fit has one x value and `_fit` returns
nothing. The holdout path runs on the real summaries and reports honestly; it
cannot be *scored* until there are captures at several measured distances.

Twelve tests are new on `pika_scene.py`: a drifting line stays one track, a traced
line is positioned on every row of it, a band is sized off the axis the lines run
along, a control run comes out of the pattern and is reported, a control of
another frame size and an empty control are both refused, the fit uses the column
a vertical line moved in, lines keep their identity across runs by rank rather
than by position, a held-out distance comes back from the fit, and a fit across
summaries of both identity kinds keeps them apart instead of crashing. The test
helpers (`image`, `recording`, `measure`, `traced`) now take a frame `size`,
because a band sized off the frame cannot be tested on a frame whose extent is
fixed at 16 columns.

The suite is now **258 run, 0 failed, 2 skipped**.

## The fit now says what it is, and what it is not (2026-11-22)

Milestone 3's offline half is closed with this. What is left of milestone 3, and
all of milestone 4's metric half, is one bench session. Before that session the
fit had to stop being able to report a success it had not earned: the previous
behaviour printed per-line slopes and exited 0 for a dataset of one distance, and
a false "calibrated" read off one distance would have been carried into the depth
decoder and noticed much later, as a reconstruction that is quietly the wrong
size.

**What the tool refuses now.**

| Input | Before | Now |
| --- | --- | --- |
| every run at one distance | per-line fits, exit 0 | `status: not-fitted`, each line `fit_status: one distance only`, exit 2 |
| `--holdout-mm 250` with no 250 mm run | printed the fit, exit 0 | `status: fitted-unvalidated`, `holdout_missing` per line, exit 3 |
| a distance of 0, negative, or nan | divided by it, or fitted a slope with the wrong sign | the run is named in `unusable_distances` and left out of the fit |
| runs whose lines run on different axes | fitted a column and a row together as "position" | `status: refused`, nothing fitted, exit 2 |
| runs at different device settings | pooled them into one fit | every distinct read-back state named in `settings_mismatch` |
| a traced line missing from one run | joined `line-1` to `line-1` | `identity_unstable`, and the report says a rank is not a name |
| a holdout position that inverts to a negative distance | printed a distance error in millimetres | `estimated_mm: null` — "the position is on the wrong side of the fit" |
| a nan position in a fitted point | poisoned the slope | that line is not fitted at all |
| `--distance-mm 0`, negative or nan at the bench | tagged the run and wrote it into `scene.json` | refused where the number is typed, exit 1 |

The verdict line is the part a person reads, and it is deliberately not a
gradient of confidence: `validated` only when a held-out distance came back;
`fitted` when a line went through two or more distances and nothing was scored;
`not-fitted` when every run sits at one distance; `refused` when the runs are not
comparable at all. Exit 0 is only the first two. `usable` and `validated` are in
the JSON for the same reason in machine form — a fit through every distance is
*consistent*, which is not the same claim as *correct*.

**Run on the real summaries**, which is the acceptance check that mattered:

```
$ python3 tools/pika_scene.py --fit captures/m3-target/*/scene.json
WARNING: 3 of these scenes are not a set of lines: their pattern is a field of
  blobs ...
WARNING: these runs were taken at 3 different device settings. ...
1: 3 points, measured as a row
     200.0 mm -> row     3.168  (captures/m3-target/cardboard-200-exp1000)
     200.0 mm -> row     3.670  (captures/m3-target/cardboard-200-exp400)
     200.0 mm -> row     4.150  (captures/m3-target/cardboard-200-exp2000)
  not fitted: one distance only
VERDICT: not fitted - no line has two different distances to go through. These
are measurements, not a calibration.
$ echo $?
2
```

Three cardboard runs at three exposures and one distance: the tool now names the
exposure difference it used to pool, refuses to call one distance a fit, and
leaves the shell a failure. That is the whole of what milestone 4's code half can
say before the tape measure is used.

Eight tests are new on `pika_scene.py`: a distance the tape could not have said
is named and left out of the fit, a distance is checked where it is typed, a fit
across two axes is refused, points at one distance are reported as measurements
and exit 2, a holdout that was never measured says so and exits 3, a holdout that
inverts to a negative distance is not reported as a distance at all, a fit that
loses a line between runs says its rank is not a name, and runs at different
device settings are named rather than pooled.

**Two readings corrected.** The measurements stand; what was written about them
did not, and the difference matters because both errors point the same way —
toward believing the signal is better characterised than it is.

- `r = 0.536` between `lines1000-off` and `lines1000-line-mode-0` was written as
  "over half of what that run's difference was is not the projector". It is not.
  r is a correlation: it says the two differences vary together, nothing about
  how much of either one the subtraction removes. The shared variance is
  r² = 0.287; the mean-ratio form of "how much came out", which is the quantity
  the subtraction actually performs, is 0.40. Neither is "over half".
- The straight-line residuals quoted as "4.4-16.5 levels down to 2.4-8.7" are
  **position** residuals in columns, not levels. Levels are what the signal
  threshold is stated in. A residual of 2.4 columns against 88-column line
  spacing is a few per cent of the gap to the next line; that is a claim about
  where a line is, and it is not interchangeable with a claim about how bright
  it is.

**Step 2: the capture protocol for the distance sweep.** One session, one set of
settings, several distances. The fit now refuses runs whose read-backs differ, so
the settings rule is not tidiness — it is what makes the set one experiment
instead of five.

1. Set the unit up once and do not touch it: `Laser Lines Scan`, `192=0`,
   exposure 1000, gates 152/153/156/157/158 = 0, modifier 6 = 0. Read them back
   after the last capture and check they match the manifest of the first.
2. Mark the datum. Tape a line on the bench at the front glass of the unit, and
   measure every distance from that line to the target face with the tape. Write
   the number and the datum into the directory name: `flat-150mm`, `flat-175mm`,
   `flat-200mm`, `flat-250mm`, `flat-300mm`.
3. For each distance, two captures back to back with no re-aiming between them:
   the lit run (`--lit line-mode-6 --exposure 1000 --fps 30 --frames 32 --skip
   10 --out captures/m4/flat-<d>mm`) and its closed-gate control
   (`captures/m4/flat-<d>mm-off`). A distance with no control is a distance whose
   standing offset has not been taken out, and the fit cannot tell.
4. Measure each: `pika_scene.py captures/m4/flat-<d>mm --distance-mm <d>
   --control captures/m4/flat-<d>mm-off --write`.
5. Repeatability, without moving the unit: re-place the target at 200 mm twice
   more and at 250 mm once. The spread across those is the error bar every
   distance number inherits; without it a holdout error is a single draw and
   cannot be called a precision.
6. Score it: `pika_scene.py --fit captures/m4/*/scene.json --holdout-mm 250`.
   The fit is believed only as far as that holdout comes back, and the exit code
   is 0 only when it did.

What milestone 4's "Done when" needs out of this is one number: the recovered
distance at a distance the fit never saw, in millimetres, with the repeatability
spread beside it. Until that exists, every slope in this file is a description of
one plane at one distance.

## The fit refuses what it cannot defend, and the sweep gets a driver (2026-11-22)

Two changes, both in service of the same line in `plan.md`: *no distance on this
bench has ever been recovered from a fit that did not see it.*

**The fit's warnings became refusals.** Two conditions that used to print a
warning beside a printed calibration now stop it, because in both cases there is
no calibration to annotate:

- `identity_unstable` — the traced lines are not the same set in every run. A
  traced identity is a rank across the frame, so when one line drops out at one
  distance every line after it moves up a number, and `line-1` in one run is
  `line-2` in the next. The fit joins `line-1` to `line-1` and the slope is the
  join, not the line.
- `settings_mismatch` — more than one settings signature across the runs. A
  distance fit assumes the only thing that changed is where the target stands;
  exposure and the gate writes change what the pattern looks like on the sensor,
  so a sweep that drifts is two experiments and pooling them is arithmetic on
  both at once.

Both now come back as `status: "refused"` with a `note` naming the signatures, and
exit 2. The warnings are still printed, above the refusal, so what to change is
legible; what is gone is the slope underneath them.

**The tolerance is fixed before the run.** `--max-error-mm` decides what the
holdout means, and choosing it after the error has been printed makes it a number
picked to pass. A fit that recovered a held-out distance with no tolerance set is
now `holdout-scored`, not `validated`, and exits 3; over the tolerance it is
`holdout-failed`, also 3. Only a holdout inside a tolerance fixed in advance exits
0. Alongside it the fit reports `repeatability`: placements measured twice, put
through the fit, and the widest spread in millimetres — the error bar every
distance number here inherits, and the number a holdout error has to exceed before
it means anything.

**`tools/pika_collect_distance.py` drives the bench half.** The Step 2 protocol
above was written as prose for a person to follow at a bench with a tape in one
hand. Prose
does not notice a duplicate distance, a control that is not dark, a line that went
out of trace at the fourth placement, or a gate write that took effect mid-sweep —
all of which the fit refuses afterwards, which is the expensive way to find out.
The tool asks for each distance rather than assuming the planned one (the plan says
200 mm, the rig says 199.5 or it says 203, and the number the fit divides by is the
second), records both and the gap between them, takes the closed-gate control
before the lit run it belongs to, checks each placement against the one before it
while the target is still clamped, and refuses to start a sweep that cannot produce
a fit. It resumes: `collect.json` records what has been captured, and a resumed run
does not ask twice for one placement. Its exit code is the fit's.

```
python3 tools/pika_collect_distance.py --session captures/m4 \
    --distances 150 200 250 300 --holdout-mm 250 --repeats 1
```

`--plan-only` prints the placements and their roles without opening the unit;
`--dry-run` prints the commands it would run. Exit codes: 0 a validated fit, 2
refused (bad plan, unit not clean, settings drift, fit refused), 3 a fit that was
not validated, 1 an incomplete sweep.

**Tests.** Nine new or rewritten on `pika_scene.py --fit` — a holdout that misses
the tolerance, a holdout scored with no tolerance fixed, a tolerance that is not a
tolerance, a fit that loses a line between runs refusing, settings that differ
refusing rather than warning, the repeatability spread reported, and the two
tolerance arguments checked where they are typed. Eighteen new on the sweep tool, at
the command boundary: the measured distance reaching the fit rather than the
planned one, the control taken before its lit run, a distance that is not one asked
again, a sweep that cannot produce a fit refused before the bench starts, a control
that is not dark stopping at its placement, a line that drops out named at that
placement, settings drift named at that placement, a speckle field not taken as
lines, resume without re-asking, a tolerance changed on a resume not taken, the
verdict as the exit code, an abandoned sweep fitting nothing, the plan readable
without opening the unit, a measurement that exited non-zero or came back as
something that is not a scene summary marking its placement failed and stopping
before the fit, and `--overwrite` replacing a finished placement's record instead
of adding a second entry for one label. `python3 -m unittest tests.test_python_tools`:
281 tests, OK (2 skipped, device-dependent).

## The sweep ran on the bench, and the repeats were the part that did not work (2026-11-22)

`captures/m4/` is a real sweep: 150, 200, 250 and 300 mm (the tape said 298 at the
last one), seven lines traced along the vertical axis at every placement, a
closed-gate control beside each, and the fit over 150/200/300 scored against 250
mm held out. It came back `validated`: the held-out 250 mm was recovered for all
seven lines to within **2.52 mm** of the tape, against the 10 mm tolerance fixed
before the sweep started, exit 0. That is the first number this project has
produced that says how far wrong it is, rather than that it made a point cloud.

It is also one draw. `--repeats 1` was in the command line and every `-r2`
placement was skipped, so the fit reports `repeatability.placements_measured: 0`
and there is no error bar under the 2.52 mm — nothing separates the rig's
repeatability from the toolchain's.

**Why the repeats were skipped, in the tool's fault.** At a repeat the tool said
exactly what it says at a fresh placement — "Put the target at 150 mm, clamp it
down, then read the tape" — and then refused the only correct answer: *"150 mm is
within 5 mm of flat-150mm, already captured at 150 mm"*. The separation check that
is documented to exempt a repeat matched on the **label**, and `flat-150mm-r2` is
not the label of the placement it repeats, so the exemption never fired. A
placement introduced in the same words as a new one, whose correct answer is then
refused as a clash, is a placement that gets skipped — and the sweep loses the
error bar it was there to get.

**Fixed.** The separation check matches the requested placement now, so the same
tape reading twice is accepted without being argued about. A repeat is asked for in
its own words: the target does not move, nothing is unclamped, and the gap between
the two readings is the error bar on every distance in the sweep. A repeat asked
for in a *later* run than the capture it repeats is said to be one — the target has
come off the rig since, so the number includes how well it goes back, which is a
wider bar than a back-to-back repeat, and both land in the same column of the same
report.

**And the skips had costed data.** `flat-150mm-r2` and `flat-200mm-r2` in
`captures/m4/` were captured at 19:32 and 19:36 — frames.raw, manifest, scene.json,
six lines at the first and seven at the second — and a later run recorded both as
`skipped` with no recording and no reason, because pressing enter at a placement
wrote a fresh empty record over whatever was there. Two directories of bench time
now sit in the session accounted for as never having happened, and the fit is not
given them. An empty line now means "no repeat for this placement" and leaves the
earlier record alone, and a measurement on disk that the sweep will not fit is
named out loud before anything is asked for.

**Tests.** Four more on the sweep tool at the same boundary: the same tape reading
twice accepted with no confirmation asked for, a repeat taken in a later run said
to be a re-setting rather than a second reading, a skip leaving a finished
placement's record and recording path intact and out of the fit, and an orphan
measurement on disk named before the first question. `python3 -m unittest
tests.test_python_tools`: 285 tests, OK (2 skipped, device-dependent).

**What the bench has to do next.** Re-run the sweep with `--repeats 1` and take
each `-r2` immediately after its placement without touching the clamp, the target
or the tape: that is the only way the pair says something about the toolchain
rather than about how well the target goes back. The 150 mm repeat is the one to
watch — the capture already on disk traced six lines where every other placement
traced seven, which is a line dropping out of trace at the near end and is exactly
what the fit refuses a sweep for.

**The Step 2 protocol above still stands; the tool now carries it.** One
difference worth knowing before reading a session directory: the tool names the
control `flat-<d>mm-control`, not `flat-<d>mm-off`, and defaults to `--lit
line-mode-0` (the mode every capture in `captures/` was taken at) rather than
`line-mode-6`.

## The line that was being counted twice, and the sweep that stopped asking for captures it already had (2026-11-22)

**The six lines at 150 mm were the tracer's fault, not the bench's.** The note
above said the 150 mm repeat was the one to watch, and it was. `trace_lines`
joins each band's peaks to the open track nearest that track's last position,
then opens a new track for every peak no track was handed. A line wide enough to
report two peaks in one band — a dip across the middle of it — therefore got a
second track beside the one already following it, and the next band that reported
a single peak handed it to whichever track was nearer, which was the fresh stub
rather than the line that had been running for twenty bands. The old half
starved, both halves fell under the span floor, and the line disappeared.
`captures/m4/flat-150mm` traced six lines and its repeat `flat-150mm-r2` traced
seven, from the same seven, every one of them visible in all sixteen frames of
both. The fit's identity check — the same line at every distance, or the fit is
refused — was right to refuse a scene whose lines change between distances; the
scene had not changed, the tracer had. A band position within one `max_jump` of a
line already being followed is now that line's second shoulder, not a new line.

**The sweep had been treating a measurement as a capture.** A capture costs the
rig — the target, the clamp, the tape, the emitters — and the measurement of
frames already on disk costs a second. `capture_one` was both, so a placement the
measurement refused was a placement that had to be captured again, and the only
way to look at the fix above was to stand in front of the unit. `frames_on_disk`
now says which placements have already been paid for, `measure_one` is the half
that runs without touching the unit, and `needs_bench` keeps the state check and
the setup checklist off a run that will not run the emitters at all. A resumed
sweep re-measures what is on disk instead of trusting the counts an earlier
version of the tracer wrote down — which is what makes the paragraph above
checkable at all: six lines and seven were the same frames, measured twice.

Three things follow from measuring without capturing, and each was wrong before:

- A placement on disk with no tape reading in the record gets a tape prompt, not
  a placement prompt. The old words asked someone to put the target down and
  clamp it, for frames already in the can and a target that has not moved.
  `flat-200mm-r2` was in exactly that state — frames on disk, no reading — which
  is why it was `skipped` and out of the fit.
- A re-measured entry keeps the `captured_at` of the frames it measured. The fit
  groups captures into repeats by that timestamp, so stamping a re-measure with
  the current time splits one capture into two readings of itself, and reports
  the toolchain's error bar for a number that also carries how well the target
  went back on.
- Only a placement whose emitters ran in this run counts as taken now. A repeat
  of a placement captured in an earlier run is not a back-to-back repeat of it,
  and both the wording and the fit's repeatability label said it was.

**Measured, not simulated.** `pika_collect_distance.py --distances 150 200 250
300 --holdout-mm 250 --skip-state-check --yes` over `captures/m4`: not one
`pika_session.py` command was issued, all six placements that have frames came
back `done` with seven lines each, `flat-150mm-r2` went `rejected → done` and
`flat-200mm-r2` `skipped → done`, and the fit validated — 7 of 7 held-out points
at 250 mm came back as a distance, worst **3.17 mm** off the tape against the
10 mm fixed before the run, with the widest back-to-back repeat gap 1.0 mm. The
holdout number moved from 2.52 mm to 3.17 mm because the fit is being handed more
than it was: the 150 mm line that used to be missing, and the 200 mm repeat. Same
tape, and the wider number is the one that describes the data.

**The run found one small thing.** A sweep driven through a pipe died with an
`EOFError` traceback once its answers ran out — after writing the record of
everything it had captured, so the traceback buried the record. The end of the
input is read as `q` now: the same stop the operator would have typed.

**Still missing.** `flat-250mm-r2` and `flat-300mm-r2` have no frames on disk, so
those two distances still have no error bar. And the capture half of the sweep —
the state check, the control run, the lit run — has still never run outside a
test: every placement in this run already had its frames.

*(Corrected 2026-11-23: those two repeats are on disk and whole, and both
distances have error bars — see "The two repeats the notes called missing are on
disk" below. What is still true here is that the capture half of the sweep has
never run outside a test.)*

**Tests.** Four more: a line that reports two peaks in one band is still one
line; a placement the measurement refused is measured again from the frames on
disk and not taken again; a placement on disk with no reading in the record is
asked for the number and not for the placement; answers that run out stop the
sweep where they stopped. The skip test now also checks that a re-measure leaves
the frames' own timestamp alone. `python3 -m unittest tests.test_python_tools`:
289 tests, OK (2 skipped, device-dependent).

## The fit now states the geometry, not just the curve (2026-11-22)

`plan.md` was read again from the other end this time. The previous passes asked
what the calibration could not *defend*; this pass asked what the model actually
*is*, and the answer turned out to be worth more than the question.

**The coefficients are a laser plane's shadow, not the geometry.** The model is
`across = A + B/Z + sum_k c_k t**k`. Put the pinhole image equations into it and
clear `Z`, and it collapses to one linear equation in X, Y, Z per line — so each
fitted line *is* a plane through the camera origin's neighbourhood, and its
normal and offset come out of `A`, `B` and the `c_k` with nothing added. That is
`line_plane`. The exactness of it is testable, so it is tested: a synthetic scene
built from four planes through a known apex is recovered as that apex to six
decimal places, and each recovered plane's angle and offset match the plane the
scene was made from to six decimal places.

**Planes from one rigid projector have to meet, and that is a check the
residuals cannot make.** `laser_fan` fits one line to all the planes by total
least squares and reports how far they miss it. On the bench sweep it is
**0.0194 mm** of non-concurrency against a **2.06 mm** spread of plane offsets —
the projector is one rigid fan, and that is now a measured fact rather than an
assumption in the reconstruction. The reason this matters is visible in the
synthetic test: shift one line sideways and **every per-line residual stays
exactly 0.0 columns**, because a curve through one line's samples can always be
found, while the fan goes from 3.6e-13 mm to 0.16 mm. The residuals are silent
about whether the device behind them exists. The fan is not.

**What the fan does *not* buy, and it is worth being exact about this.** The
non-concurrency residual is invariant to `fx` and `fy`: scaling the focal length
scales every lateral coordinate, the apex absorbs it, and the residual does not
move. So the fan proves the device is one fan and says nothing about how large
it is. That is the same obstruction the lateral caveat has always stated, and
this time it was pinned down instead of apologised for:

* The caveat is now a **test**, not a confession. Scale `fx` and `fy` by 1.1:
  every depth comes back identical to nine decimals, every lateral coordinate
  comes back divided by 1.1, and the fan's residual does not move. If that test
  ever fails, the sentence printed beside every calibration is no longer true of
  this model.
* The calibration now **states what the missing measurement would have to come
  back as**: `lateral_prediction` gives where each fitted plane puts its line on
  a target at a given depth, in millimetres — on the bench, 14.4-15.2 mm between
  neighbouring lines and **88.30 mm** from the first line to the last at 250 mm.
  `--lateral-span-mm` scores a tape read across the target against it, and since
  the predicted span goes as `1/fx`, the disagreement *is* the focal length's
  error. A calibration measured wrong on that axis keeps its depth and loses its
  clean exit: exit 3, not 0.

**Two things the fan says that were not wanted.** The apex is a line the fan
rotates about, not a point: its formal error bars on the bench are ±0.9, 26.3,
±0.4 mm, and refitting the same captures on different distance subsets moves the
apex by millimetres while the dihedral angles stay at 3.40 ± 0.10 deg. So the
angles are the measurement and the apex position is not, and the report says so
rather than printing a coordinate with a reassuring number after it. And the
angles themselves are a real result worth carrying: seven planes at 3.35-3.54
deg apart, evenly enough to be a designed fan.

**And the angle found a defect that had been reported as a result.** The
identity rule — runs must trace the same set of lines — has been written in this
tool's docstring since the tool existed, and was never applied. Applying it
refuses `flat-150mm` with `flat-150mm-r2`: seven lines against six, so `line-3`
names one physical laser line in one and a different one in the other. That is
exactly the pair the recorded sweep was fitted on, and the fit had averaged the
two into one curve and reported a 29.7-column residual on that line against 0.78
on the lines that agree — in a run whose status line said `validated`. So the
**3.17 mm headline this project has carried since the bench sweep is withdrawn**:
re-fitting with the identity-consistent captures gives 4.52 mm worst, and with
the 150 mm placement included, 4.44 mm. Still inside the 10 mm tolerance fixed
before the run, still the only held-out distance this bench has recovered, but
40% worse than the number in the notes, and the reason it was better is the
reason it was wrong.

**Tests.** Nine more, all against a synthetic scene whose geometry is known
before the tool sees it: a sweep that loses a line is refused and named; a sweep
that agrees is not refused for agreeing; a capture that traced nothing is not
mistaken for a rank shift; the recovered planes are the planes that made the
scene; planes no projector could build are reported as not meeting while every
residual stays zero; the fit predicts the lateral span the geometry says it
predicts; a measured span scores the focal length and moves the exit code; the
focal-length invariance holds. `python3 -m unittest tests.test_python_tools`:
**321 tests, OK (2 skipped, device-dependent)**.

## The window can open a recorded capture, and says what it is not (2026-11-23)

The offline reconstruction has been answering questions in CSVs. The one thing a
CSV cannot answer is what the traced lines look like as one object in three
dimensions, so the GUI now has **File → Open Pika capture…**: it takes a
placement written by `tools/pika_capture.py`, runs `tools/pika_depth.py`'s fit
over it, and shows the result in the viewport beside the scan models.

What was added, and what it refuses:

* `gui_python/pika_preview.py` — the bridge. It reads the placement's
  `scene.json`, finds the session's `depth_calibration.json`, builds the cloud,
  and returns `status`, `problems`, `cloud`, `overlay`, `difference`, `warning`
  and `properties`. Nothing raises for a directory that is not a capture, or for
  a capture that cannot be reconstructed: each comes back as a status the window
  says out loud and goes on after.
* The calibration search is bounded, at three levels above the placement, and
  that bound is a correction. The first version climbed to the filesystem root,
  so a `depth_calibration.json` left in `/tmp` by an earlier sweep reconstructed
  a target standing three levels below it — at a distance that target was never
  standing at. Three is the bench layout (the calibration beside the placements,
  one further up if the session is filed under a date) plus one. The
  calibration's **whole path** goes into the model's properties, because which
  session's calibration was used is the first thing to check when the distances
  look wrong.
* The warning is part of the result, not decoration. A cloud that was built
  carries `Experimental Pika preview — metric scale unverified.` plus the
  calibration's status and its intrinsics' own caveat. A cloud that was **not**
  built carries the reason it was not: a warning about the scale of nothing is
  not a warning anyone can act on.
* Depth without a lateral scale stays a report. A calibration with no
  `intrinsics` gives depths but no focal length, `reconstruct` returns no
  points, and the preview says `0 reconstructed (N depth-only)` rather than
  inventing a focal length to make a cloud out of it.
* The capture comes with its own pictures — the difference image (lit − ambient)
  and the traced lines over it — in two feeds that take no room until a model
  has them. They belong to the model, so choosing a scan taken here takes them
  down again.
* So does the warning, and only that warning is taken down. The viewport's
  warning label is also where a scanner the app cannot drive says so;
  `_model_note` remembers what this put there, so switching models clears the
  preview's note and leaves the scanner's alone.

**Tests.** Ten in `gui_python/tests/test_pika_preview.py` — no Qt, because what
is under test is the judgement: the search stops at its bound, the cloud lands at
the tape distance the placement was standing at, one colour per traced line, the
overlay paints a line, a capture with no calibration says so, a directory that
is not a capture is reported rather than raised, a calibration without intrinsics
gives depth but no cloud. Seven in `test_app.py`'s `PikaCapturePreviewTests` —
the model and the viewport, the warning coming and going with the model, the
scanner's own warning surviving a model change, the pictures not following the
selection onto a scan taken here, the menu item greyed mid-scan. Both are driven
by `gui_python/tests/pika_fixture.py`, which writes a capture of known geometry —
three lines whose column at any row and distance the test computes exactly, cubic
in the row so a low-order fit cannot represent it — plus a real
`frames.raw`/`manifest.json` pair at the cadence `pika_replay.py` pairs by.

`unittest discover -s gui_python/tests`: **233 tests, 4 skipped, one failure** —
and that failure is not this work. `ShippedTests.test_the_pop4_is_the_only_scanner_listed`
asserts the POP 4 is the only scanner in the list, and a real Pika is on the bus
right now, so it fails identically at `HEAD` (216 tests there, same single
failure). `tests.test_python_tools`: **329 tests, OK (2 skipped)**.

## The two repeats the notes called missing are on disk: replaying `captures/m4` (2026-11-23)

This file said `flat-250mm-r2` and `flat-300mm-r2` had no frames, and that the
two distances carrying the depth claim therefore had no error bar. They have
frames, and `captures/m4/collect.json` already said so — both are recorded there
as `done`, 7 tracks, 16 observations. Replaying what is on disk, with every
threshold left exactly where it was:

```sh
python3 tools/pika_replay.py captures/m4/flat-250mm-r2      # and -300mm-r2, -200mm-r2, -150mm-r2

python3 tools/pika_depth.py --calibrate captures/m4/flat-200mm*/scene.json \
    captures/m4/flat-300mm*/scene.json captures/m4/flat-250mm*/scene.json \
    --holdout-mm 250 --max-error-mm 10 \
    --intrinsics calibration/20261121-222346/manifest.json \
    --write /tmp/m4-recheck/depth_calibration.json
```

**The recordings are whole.** All four repeats replay to `32 buffers -> 16
observations, 0 rejected`: nothing dropped, nothing truncated, no timestamp
running backwards.

**The recorded fit reproduces.** Every number in
`captures/m4/depth_calibration.json` comes back the same to about 1e-11. One
thing does not come back, because it was never written: the file on disk predates
the fan block, so it carries no `fan`/`plane` geometry — no seven planes, no
3.35-3.54° dihedrals, no 0.019 mm non-concurrency. The depth is the same; the
geometry the current tool insists on stating is absent from the artifact on disk.
Nothing was written into `captures/` during this re-check; the re-fit went to
`/tmp`.

**Each held-out 250 mm capture, scored separately:**

| capture | rms | worst line median error | worst single point | within 10 mm |
| --- | --- | --- | --- | --- |
| `flat-250mm` | 2.915 mm | 4.52 mm (line-0) | 8.26 mm | 100% of 1536 |
| `flat-250mm-r2` | 2.917 mm | 4.51 mm (line-0) | 8.36 mm | 100% of 1539 |

The line-by-line errors run from −4.5 mm at line-0 to +0.6 mm at line-6. That
ramp is the target, not the fit: the plane through each capture's points is 3.46°
off perpendicular, so depth varies 15.5 mm across those points while the tape
measures one point of it. Over the rows every fitted capture traced, the plane
fit is 0.497 mm and 0.496 mm rms.

**Repeat-to-repeat, per-line median reconstructed depth:**

| distance | widest gap | mean gap |
| --- | --- | --- |
| 200 mm | 0.054 mm | 0.027 mm |
| 250 mm | 0.045 mm | 0.016 mm |
| 300 mm | 0.245 mm | 0.108 mm |

So the distances the claim rests on do have error bars, and they are one to two
orders of magnitude smaller than the holdout error — which says the holdout error
is something systematic the fit or the target carries, not the bench being noisy.
150 mm has no such bar, for two different reasons below.

**The 150 mm pair is a fact about the device, not a capture to discard.** The
refusal names the pair; the frames say which line goes and where:

* Each tracked line's column at row 500, `flat-150mm` against `flat-150mm-r2`:
  190.6/190.9, 277.8/278.8, 363.5/363.6, then a **169.5-column** gap where every
  other capture has ~85, then 533.1/533.1, 618.8/618.8, 708.2/708.1. The six
  lines the repeat does trace land within about a pixel of the first capture's,
  and the absent one is at column ≈448 — the fourth of seven, interior. Not
  framing, and not the target angled: the rest of the pattern is in the same
  place in both.
* Tracing at 150 mm is marginal on the left of the pattern. Ambiguous points per
  line: 54, 54, 29, 35 for the four left lines against 15, 13, 10 for the three
  right. At 200 and 250 mm the same counts are 0-1. In `flat-150mm` the line at
  column 363 is traced over rows 12-828 while its neighbours reach 952-956; in
  the repeat it is the line at 448 that is gone instead. Which line drops is not
  the same between repeats; that one drops is.
* Under the recorded calibration the two fail differently, and both refusals are
  honest: `flat-150mm` → `no-points` (150 mm is outside the fitted 200-300 and
  the supported 180-320 range), `flat-150mm-r2` → `refused` ("not the same set of
  ranks").
* `flat-150mm` alone can still join the fit, and that fit validates: worst line
  median error 4.46 mm — the 4.44 mm this file used to headline — but the worst
  single point moves from 8.36 mm to 9.22 mm, a quarter of the way to the
  tolerance. Reported, not tuned: the recorded calibration keeps the captures it
  was fitted on, and no threshold was touched.

**What this changes downstream.** The next bench session does not need to record
repeats at 250 and 300 mm. It needs the rule read across the lines, and it needs
the 150 mm question answered with the unit in hand — an interior line dropping at
close range is now something to look for rather than something to wonder about.

**Tests.** Two more in `test_app.py`, and the suite no longer asks the machine
what is plugged in. `ShippedTests` pins `scanners.plugged_in` to the bus each
test describes, so the POP 4-only assertion holds whether or not a Pika is
attached, and a new test asserts that an attached Pika is named
(`Creality Pika — cannot scan yet`) without taking the selection away from the
scanner that can be driven. The second new test covers the empty-viewport message
surviving a model round trip: a capture that recorded frames and reconstructed
nothing says `nothing reconstructed`, and looking at a scan that captured no
frames and coming back does not rewrite it as `no frames captured` — the note now
belongs to the model (`ScanModel.empty_note`) rather than to whoever added it.
`unittest discover -s gui_python/tests`: **235 tests, OK (4 skipped)** — the one
failure this file recorded earlier today is gone. `tests.test_python_tools`:
**329 tests, OK (2 skipped)**.

## The artifact on disk carries the geometry now, and the notes were reconciled with it (2026-11-23)

The earlier re-check refitted the sweep into `/tmp` and left `captures/` alone,
which was the right call for a read-only check and left the gap open: the file a
later run would load still had no `fan` and no `plane`. This time the refit was
written into `captures/` under a new name, so both files exist and neither
supersedes the other silently:

```sh
python3 tools/pika_depth.py --calibrate captures/m4/flat-200mm captures/m4/flat-200mm-r2 \
    captures/m4/flat-300mm captures/m4/flat-300mm-r2 \
    captures/m4/flat-250mm captures/m4/flat-250mm-r2 \
    --holdout-mm 250 --max-error-mm 10 \
    --intrinsics calibration/20261121-222346/manifest.json \
    --write captures/m4/depth_calibration_geometry.json
```

Exit 0 — `validated`. Against the original, line for line:

| | `depth_calibration.json` | `depth_calibration_geometry.json` |
| --- | --- | --- |
| lines, chosen orders | 7; 5,4,5,5,5,5,5 | same |
| coefficients | — | max difference 1.3e-9 on values of order 4e4 |
| plane offsets from the viewing axis, mm | absent — the file has no `plane` block | −27.176 … −29.235, identical to the `/tmp` re-fit of 2026-11-23 |
| worst held-out line median, mm | 4.5214 / 4.5098 | 4.5214 / 4.5098 |
| within 10 mm | 100% of 1536 / 1539 | same |
| `fan`, `lateral`, per-line `plane` | absent | present |

So the geometry the report has described since 2026-11-22 is now in the file a
later run loads: seven planes, normal rank 3, neighbouring dihedrals 3.35-3.54°,
planes missing a common point by 0.019 mm rms against a 2.06 mm spread of
offsets, and the lines landing 88.30 mm apart first-to-last at 250 mm
(14.44-15.21 mm between neighbours). The fan's apex is a fit artefact — the
normals share no direction, smallest over largest singular value 0.000281 — and
the file says so itself, in `apex_is_a_line: false` and
`normals_share_a_direction: false`, so nobody has to infer it from a coordinate.

**The scoring path was rehearsed, not measured.** Feeding the calibration its own
prediction — 88.30 mm at 250 mm — scores `consistent`, 0.00% off, exit 0. Feeding
it a deliberately wrong 80.00 mm scores `REFUSED`, 9.4% off against the 2% a steel
rule supports, exit 3, and the file records the caveat as "not closed, it is
confirmed". The new artifact also loads downstream: reconstructing `flat-250mm`
from it gives 1,536 points on 7 lines, exit 0, with the report, CSV and PLY
written. None of that is a lateral measurement. The 88.30 mm is still the fit's
own number until a rule says otherwise.

**Tests re-run against this tree.** `tests.test_python_tools`: **329 tests, OK
(2 skipped)**. `gui_python/tests`: **235, OK (4 skipped)**. The GUI smoke test
(`.venv/bin/python gui_python/app.py --smoke-test`, offscreen) exits 0 — 30 frames
streamed, 503,616 points in the view, plane and cylinder fitted and read back out
of the STEP it wrote, longest GUI pause 19.7 ms; it needs the venv, because system
`python3` has no PyQt6. The C++ suite still cannot be configured: Catch2 3 is not
installed, so `cmake -S . -B build -DBUILD_TESTS=ON` fails at configure and
`ctest --test-dir build` reports `Unable to determine timezone` because that tree
has no tests in it.

**Two numbers in `captures/m4` are different measurements, and reading one as the
other overstates the result.** `collect.json`'s `fit` block is `pika_scene.py
--fit`'s summary taken at the end of the sweep: worst held-out **point** 4.81 mm.
`pika_depth.py`'s is worst held-out **line median** 4.52 mm, with worst single
reconstructed point 8.25 / 8.36 mm. Both are inside the 10 mm; neither is the
other. `captures/README.md` now says which is which.

**The C++ suite has still never run on this machine, and the reason is not the
cache.** `plan.md` told anyone wanting it to reconfigure with `-DBUILD_TESTS=ON`;
doing that on 2026-11-23 fails at configure, because `tests/CMakeLists.txt` line
1 is `find_package(Catch2 3 REQUIRED)` and Catch2 3 is not installed here. The
`build/` tree was put back exactly as it was (`BUILD_TESTS=OFF`) and
`cmake --build build` is clean at 100% again. That is a missing dependency, not a
code failure — and it is why the C++ baseline row above still reads "never run
here" rather than "no tests configured".

Docs reconciled with what is on disk: `docs/HARDWARE_SUPPORT.md` (property 4027's
54-byte claim corrected to the whole 152-byte read, and the offline
reconstruction recorded as offline rather than as support), `README.md` and
`gui_python/README.md` (the Pika tooling and the labelled preview, without
calling it scanning), `captures/README.md` (the `m4` inventory, hashes, the
refused repeat, and the command that reproduces the fit), and `plan.md` (the
ctest command, the standing limitations, and the next move).

**What milestone 5's remaining gates can and cannot be closed from disk.** The
sub-millimetre question can, for the offline path: the reconstruction keeps it —
`sparse_depth.csv` carries `depth_mm 245.7737`, the PLY properties are `float`,
the report carries full doubles. So the whole-millimetre truncation this file has
warned about is confined to the engine's `u16` depth buffers in the live path,
which is where it still has to be audited; it is not being introduced by the
offline tools. The stepped and curved targets cannot: there is no such capture on
this bench. Everything recorded here is flat — `m3-target` is one flat target at
200 mm, `m4` is flat placements at four distances, `m2-acceptance` is the bench
itself. Milestone 5's shape gates need new captures of shaped targets, not a
replay of what is on disk.

## Blockers

**None on the bench.** The unit is on the bus (`lsusb` shows `2bc5:0c0b`), left
clean after every run. The distance model is written and has been run: the fit
exists, runs on `captures/m4`, refuses what it cannot defend, and recovered the
held-out 250 mm to 4.52 mm worst against the 10 mm fixed before the sweep, with
both held-out captures 100% inside it. What stands between that and a *qualified*
milestone 4 is measurements, not code:

* **The sweep has still never been taken by the tool itself.** The capture half —
  the state check, the control run, the lit run — has only ever run inside a
  test; every placement in the run on record already had its frames. The repeats
  are not the gap this file reported them to be: all four are on disk, whole, and
  scored (see the entry above).
* **The lateral scale, which is now a number to read rather than a caveat to
  carry.** The calibration says what it expects: 14.4-15.2 mm between
  neighbouring lines and 88.30 mm from the first line to the last at 250 mm.
  Read that across the target with a steel rule and pass it to
  `--lateral-span-mm`; the disagreement is the focal length's error directly.
  Until then XYZ is provisional and the depth is not.
* **The 150 mm line dropout is measured but not explained.** It is not framing
  and not the target angled: the six lines the repeat traces sit within about a
  pixel of the first capture's, and the absent one is interior, at column ≈448 of
  seven. Which line drops differs between repeats, and every line at 150 mm
  carries 8-58 ambiguous points against 0-1 at 200 and 250 mm. Whether the
  projector genuinely loses an emitter at close range or the exposure at 150 mm
  is simply too low to follow it needs the unit in hand.
* **Closed 2026-11-23 — the artifact on disk now carries the geometry.** The
  sweep was refitted with the current tool into
  `captures/m4/depth_calibration_geometry.json`: per-line `plane` blocks, the
  `fan` check, the `lateral` prediction, and the same numbers the original
  reports (coefficients apart by about 1e-9, 4.52 mm worst, both held-out captures
  100% inside). Its plane offsets match the `/tmp` re-fit to 8e-13 mm; the
  original has no `plane` block to compare them against. `depth_calibration.json`
  was left unmodified rather than rewritten in place, so the notes written against
  it still describe a file that exists.

The open questions in `plan.md` ("What is not established") are work, not
blockers — they are answered by captures and experiments, not by waiting.

## The bench work is written down before it is done: protocols and a results sheet (2026-11-23)

What was asked for was not "go and measure" but "write down how it will be
measured, before anyone stands at the bench". Two files:

- `docs/PIKA_BENCH_PROTOCOL.md` — five experiments: BENCH-01 lateral scale,
  BENCH-02 the sweep taken by the collector itself, BENCH-03 the 150 mm dropout,
  BENCH-04/05 the shaped targets. Each carries purpose, equipment, preconditions,
  the geometry being measured, a numbered procedure, what to record, the decision
  criterion fixed before the reading, what to do if it fails, and how the unit is
  left.
- `docs/PIKA_BENCH_RESULTS_TEMPLATE.md` — the sheet copied per session: unit
  audit, instrument register, raw readings and calculated values in **separate**
  tables, commands with exit codes, artifacts written, decision, unit state left
  behind, and a mandatory "what the protocol did not predict".

**Writing BENCH-01 properly turned something up.** The lateral span is not a
number that can be read at just any height on the card. `lateral_prediction`
evaluates each line where it crosses the principal row (`cy` = 487.488 for this
fit), and the separation of the outermost lines moves with the height it is read
at: 88.299 mm at the principal row, 88.858 at row 350, 90.910 at row 159, 92.248
at row 956. The 2% band is 1.77 mm wide, so a reading taken at the wrong end of
the lines sits outside the band on geometry alone, before the scanner has done
anything wrong. The protocol therefore fixes a ±100-row window around the
principal height — under 0.6 mm of predicted change at 250 mm — says how to put
the mark there from the capture, and asks for two further readings ±50 mm as a
squareness check rather than as the result.

The line identities are settled the same way, without trusting the projector's
numbering: the six gaps are 14.847, 14.552, 14.439, 14.493, 14.758 and 15.210 mm
— an asymmetric pattern, smallest between the two central lines and largest at
the `line-6` end — so matching the pattern on the card names `line-0`.

**The command was run before it was published.** BENCH-01's scoring line was
executed with a placeholder span, writing to `/tmp/bench01_check/` and not into
`captures/`: exit 0, and the report said "lateral scale, measured: 88.00 mm
across the lines at 250.0 mm, the fit predicts 88.30 mm - consistent, 0.34% off,
which implies fx 1502.6 against the 1497.5 the intrinsics give". Every path in
the protocol exists, and the fields the results sheet asks for are the fields the
tool prints.

**Nothing on disk moved.** `captures/m4/depth_calibration_geometry.json` is still
`6bdb67fb…38fdce` and `depth_calibration.json` still `f62c3e40…826bc4`, both
matching `captures/README.md`.

**The C++ suite has now run here.** Catch2 3 is installed, `build/` is configured
with `BUILD_TESTS=ON`, `ctest --output-on-failure -j4` passes 2/2 (`unit_tests`,
`python_tools`), and `build/tests/unit_tests` reports 6621 assertions in 65 test
cases, all passed.

**Still blocked, and it is not software.** Every measurement in the protocol
needs hands, a rule and a card. BENCH-04 and BENCH-05 additionally need targets
that do not exist yet; the protocol states which four things have to be written
down before those captures are taken rather than after.


## Environment note

The `build-test-repair` skill is not installed in this repository — `.github/`
holds only the issue templates and the CI workflow. A copy of it exists outside
the repo at
`~/Documents/llama-multi-agent-v0.6/.github/skills/build-test-repair/SKILL.md`,
and it was read and followed on 2026-11-23: narrowest validation first, smallest
coherent edit, re-run the same validation immediately, and distinguish a code
failure from a missing dependency.

Catch2 3 was missing on this machine until 2026-11-23: `tests/CMakeLists.txt`
line 1 is `find_package(Catch2 3 REQUIRED)`, so configuring with
`-DBUILD_TESTS=ON` used to stop there and the C++ suite could not be built or
run at all. It is installed now, `build/` is configured with the tests on, and
the suite runs — 6621 assertions in 65 test cases, all passing. Nothing written


## BENCH-01 reads the axis off the capture, not off the key names (2026-11-23)

`tools/pika_bench.py` asked for "the mark row" and scored the span against a
prediction made at the principal row, which is right for lines running top to
bottom and wrong in a way that does not announce itself for lines running left
to right. The capture already says which way the lines run — `line_axis` — and
says with it that the numbers are stated in the transposed frame: for vertical
lines a track's `mid` is a column and its `rows` pairs run (row, column). The
tool now carries that through everywhere it speaks or writes: `separation_axis`
is the axis the rule lies across, `read_axis` the axis the mark sits on, and
`span_at_height` shifts the intrinsic principal point along whichever of `cx`
and `cy` the shape term is actually read at.

Two things came out of reading `captures/m4/flat-250mm/scene.json` against the
code rather than against the key names:

- **The tracing has to use `tracks`, not `lines`.** That capture has 7 tracked
  lines and 16 entries under `lines`, because `lines` is every peak found in
  every one of the 16 observations. The fit is fitted over tracks and names its
  lines by track rank, so scoring against `lines` would have matched a
  seventeen-gap pattern against a six-gap prediction and called the card wrong.
- **The gap pattern is a warning, not a gate.** The fit's own six gaps differ
  from one another by 5%, which no steel rule ranks reliably. A read pattern
  that disagrees now lands in a `warnings` list — printed in its own section of
  the sheet, logged as `[warn]`, and absent from the reasons `decide()` weighs —
  because "which line is which may be wrong" is a different claim from "this
  measurement failed", and filing them together fails runs for the wrong thing.

Validated: `python3 -m py_compile` clean; `tests/test_python_tools.py` gained a
`PikaBenchLineAxisTests` class — 9 tests over the transposed-frame pair order in
both orientations, tracks-vs-lines, which intrinsic coordinate `span_at_height`
moves for each axis, gap-pattern wording naming the pair rather than the
position, and a warning not reaching the decision. The suite is 338 tests, OK
(skipped=2), and `ctest -R python_tools` passes. A full BENCH-01 rehearsal
(`--dry-run --answers`, with `captures/m4/flat-250mm/scene.json` standing in for
the capture) runs end to end: 7 lines traced as columns, the mark asked for as a
row within rows 59–959, the mismatched gap pattern recorded as a warning, and
the decision's reasons free of it. `captures/m4/depth_calibration_geometry.json`
is untouched.

before that date should be read as though the C++ baselines had been run here.

## The Pika reaches the engine: a V4L2 backend, a cxx bridge, and a Python sensor (2026-11-23)

Milestone 4's live half started: the Pika can now be opened and read from the
engine rather than only from `tools/pika_capture.py`.

**The split.** `hw_cpp/src/PikaSensor.cpp` owns what cannot be tested without a
scanner: finding the depth node by the "De" in its name, opening it at
1280x960 GREY with four buffers, asking for a rate with `S_PARM` and reading
back what the camera agreed to with `G_PARM`, and handing over one buffer at a
time with its kernel timestamp. `engine_rust/src/pika.rs` owns the arithmetic —
grouping buffers into exposure periods on the timestamp gap, calling the
brighter one lit, deciding whether the run's levels really sit in two clusters
before that claim is made, and counting the buffers that could not be paired.
The threshold between "same period" and "next period" is half the negotiated
period, so it follows the camera rather than a constant: 8333 us at 60 fps.

**What the bridge cost.** `V4l2Capture::open` gained an `fps` argument (default
still 15, so the POP 4 path is untouched). cxx reaches functions and not
`constexpr`s, so `kPikaDefaultFps` is handed over as `pikaDefaultFps()`. The
no-libusb build was broken in a way compiling does not catch: the Pika stub
built, the module linked, and importing it failed with `undefined symbol:
revoscan::usb::V4l2Capture::~V4l2Capture` — the stub held a `unique_ptr` into a
type its header only forward-declares, and a destructor cannot be instantiated
against an incomplete type. Including the header was the wrong fix, because the
premise was wrong: the Pika needs no libusb at all. Finding the depth node is a
sysfs match against the vendor/product pair, and reading it is the kernel's
video API; only the POP 4's protocol backend needs the library.
`hw_cpp/src/PikaSensorStub.cpp` is gone, and `build.rs` compiles
`PikaSensor.cpp` together with `src/usb/V4l2Capture.cpp` on a target of its own
(`all3dscan_pika`) whether libusb is found or not.

**Two pika.rs tests were wrong, not the pairing.** `a_buffer_of_the_wrong_size_is_dropped`
fed a buffer of exactly the right size, and `a_dropped_buffer_costs_one_period_and_not_the_rest`
spaced its buffers 6.9 ms apart and expected a new period at an 8.3 ms
threshold. The crate had never compiled, so neither had ever run. The fixtures
now say what the names claim; the assertions are the ones that were written.

**Measured on the unit on the bus, through the engine** (`ALL3DSCAN_PIKA_TESTS=1
.venv/bin/python -m unittest gui_python/tests/test_pika_hardware.py`, 7 tests,
OK with 1 skipped): opens at (1280, 960) at 60 fps with backend `V4L2`; the two
buffers of a period arrive 2981-3149 us apart against an 8333 us threshold;
**60.0 periods/s steady state** (59.7 on the repeat run) from a node that had
agreed to 60. That corrected what the code had assumed: a period is one frame
period, not two buffers' worth of time, so the rate periods arrive at is the
node's own rate. The earlier reading — 21.4/s, and the "a period is two buffers,
so expect half the node's rate" the test asserted — were both measuring the
six-period warm-up inside the window and the wrong physics at once. The
projector's 0.2 s settling is therefore waited out as a span on the stream's own
clock (`pika.rs`'s `settled()` against `PROJECTOR_SETTLE_US`, twelve periods at
60 fps) rather than as a count of periods, which skips half the ramp whenever
the node runs at half the rate it was asked for, and a period inside the ramp is
the spin-up dip that pairs cleanly and says nothing was projected.
`difference()` is a (960, 1280) int16 array whose largest excursion is 3 with
nothing projected, and `levels_alternate` is False — it refuses to call a split
of the noise a pattern, which is why test_3 skips until the projector is driven.
Before the first capture `difference()` and `ambient()` both answer a (0, 0)
array of the dtype a real one uses; after `close()` — idempotent, because a
`finally:` calls it behind the error that matters — `capture()`, `ambient()`,
`difference()` and `last_error()` all raise `ValueError`. `available_sensors()`
returns `['mock', 'pika']` on this machine.

The same suite against a build with libusb hidden from pkg-config
(`PKG_CONFIG_LIBDIR=/tmp/empty_pkgconfig`, `ldd` free of it): 7 tests, OK with 1
skipped, `available_sensors()` `['mock', 'pika']`, `pika_present()` True and
`pop4_present()` False. A machine without libusb loses the POP 4 and keeps a
working Pika. Rust side: `cargo test --lib` 106 passed, `cargo check
--all-targets` and `cargo fmt --check` clean.

**Left.** The projector-lit half of that check — `difference()` lighting up —
needed the gates driven, which the engine did not do for the Pika then; it does
now, and the section below is what driving them turned out to mean. The GUI's
device list still offers only mock and POP 4: the engine now answers
`pika_present()` and `available_sensors()`, but `gui_python/panels.py` has to
gain the entry and `app.py` the worker before a user can pick it. And there is
no laser decoder, so a Pika frame is an infrared image, not a range image.

**The projector, driven and read back — 2026-11-24.** The engine drives the
emitters itself now: `illuminate(preset)`, `dark()`, `set_exposure(value)`,
`probe_illumination()`, the getters `lit`, `lit_gates`, `illumination`,
`unrestored_illumination` and `illumination_refusals`, and
`pika_illumination_presets()`. `probe_illumination()` reads every illumination
property and writes none of them, which is the only way a program learns what it
inherited: `lit` before anything has been written is vacuously false, so the
close test that exists to catch a light left shining caught nothing until there
was a read to catch it with. `dark()` also drops from its list whatever the unit
took, so a second `dark()` — and the `close()` behind it — spends no transceives
re-asking for values the device already holds, while the ones it did not take
stay owed.

Measured through the engine, on the unit on the bus:

  - `probe_illumination()` at open answers all thirteen properties plus the
    exposure: every gate and modifier 0, the exposure 1000.
  - `set_exposure(2000)` is held at 2000, and the next program to open the
    scanner reads 1000 back — the exposure goes home with the light.
  - `laser1`, `line-mode-6` and `mixed-blue` take every gate they ask for;
    `mixed-blue` leaves [3, 152, 158] lit with no refusal at all.
  - `speckle-lit` does not. Gate 152 answers `152=1` with DEVICE_BUSY while
    modifier 192 holds 6 — six tries spread over 1.5 s, which is what the C++
    retry budget was raised to in order to find that out, and what it went back
    to afterwards — and the same write is accepted without a word under 192=4.
    That is a mode declining a gate, not a queue needing longer, so the wait
    between tries now grows (100 ms, 200 ms) inside three attempts rather than
    repeating, and the preset table says which gate this unit will not have. The
    engine answers Err, records the refusal, lists 152 in
    `unrestored_illumination`, and leaves gate 3 lit — the light that preset was
    measured for.
  - No preset put the two buffers of a period at different levels today: gaps of
    3.1-4.3 ms, and even/odd frame means identical to 0.01. The bench tooling
    measures the same thing on the same day — `off` mean 15.96 / max 20,
    `speckle-lit` mean 16.32 / max 72, `watch` (not one XU write) mean 15.96 /
    max 18, bimodal False for all three. The writes move the frame maximum and
    not the means, which is a scene too flat to see the light on rather than a
    preset that failed to apply. test_3 says that in its skip message.

**Not settled.** `hw_cpp/src/PikaSensor.cpp` sends neither the heartbeat
(opcode 5) nor `PROP_KEEP_ALIVE` (225) that `tools/pika_capture.py` sends — the
latter five times, 200 ms apart, after the preset — and it has no opcode-5 path
to send one with. The tooling has both and still measures no alternation today,
so nothing here blames the flat scene on a missing keep-alive. It is the next
thing to ask, with a target in front of the scanner.

Rust: `cargo test --lib pika::` 24 passed, three of them new — the survey finds
an inherited light without touching it, an exposure this engine raised goes back
with the light, and an exposure the unit refuses is reported rather than
believed. Python: `ALL3DSCAN_PIKA_TESTS=1 .venv/bin/python -m unittest
gui_python/tests/test_pika_hardware.py` 9 tests, OK with 1 skipped (test_3, for
the scene reason above). `cargo fmt --check` clean.

## The Pika in the window: picked, opened, watched — and never scanned with (2026-11-24)

The device list stopped being POP 4-only. A Pika on the bus is now offered, and
picking it does something — which is the whole of what milestone 8's device
selection was waiting for, taken a step early because the engine can already open
the unit even though it cannot yet decode it.

**The distinction is in the data, not in a flag.** `gui_python/scanners.py` gains
`PREVIEWABLE = {("2bc5", "0c0b"): ("Creality Pika", "pika")}` alongside
`DRIVABLE`, and `Scanner.previewable` / `Scanner.item_key` follow it. The Pika is
still not `drivable`, so nothing that asks "can this be scanned with" changes its
answer; `item_key` is what lets a previewable scanner reach the same
`device.currentData()` path as "pop4" and "mock" instead of being listed under its
own USB id and going nowhere. Its label says what picking it does —
`Creality Pika (infrared preview)` — and `why_not()` says what works (the camera,
the projector, `tools/pika_capture.py`, File → Open Pika capture…) and what does
not (nothing decodes the laser lines).

**Preview is a different capture, not a scan with the points missing.**
`ScanWorker` gains `open_pika`, a `_pika` flag, and `_capture_pika()`, which
returns a `PikaPreview` — `lit`, `ambient`, `difference`, `gap_us`, `alternates`,
`dropped` — over its own `pika_frame_ready` signal rather than `frame_ready`.
That separation is the engine's, not a convenience: `capture()` hands back the lit
buffer and the other two halves are read off the sensor afterwards, so a Pika
frame is three arrays and no points, and routing it through the scan path would
put a `Frame` with an empty point cloud in front of the viewport.
`_previewing()` returns True for a Pika at IDLE and nothing else, and
`scan_panel.set_ready(False)` keeps **Scan** out of reach for as long as one is
open.

**The illumination is read back before it is touched, and after every write.**
`_pika_settings()` surveys `illumination`, `lit`, `lit_gates`,
`illumination_refusals` and `unrestored_illumination` and emits them on
`sensor_changed`, both at open and after each control. Two reasons, both measured
on the bench yesterday:

  - A gate the previous program left lit is invisible otherwise — `lit` before
    anything has been written is vacuously false — so the app would show a dark
    projector over a unit that is shining.
  - A write the firmware refused looks exactly like a write it took from here.
    `gate 152` answering `152=1` with DEVICE_BUSY under `speckle-lit` is only
    knowable by asking the unit afterwards.

The unit gives no exposure back at all, so `exposure` in that dict is what *this
app* asked for, `None` until it asked — deliberately not a 0 that would read as
"the exposure is zero". `pika_illumination_note()` prints the lit gates, the
exposure, the refusals with their reasons, and the properties left off target,
naming property numbers because the hardware issues ask for them.

**The pattern feed is honest about being noise.** `pika_alternation_note()` says
whether the two halves of a period really sit at different levels. Yesterday's
measurement — every preset leaving even/odd frame means identical to 0.01 — is
exactly the case where a pane captioned "the pattern" would be showing sensor
noise and calling it the projector's work. So the caption and that line are
decided together, from `levels_alternate`, on every frame.

**Nothing is left shining.** `close()` on the worker puts the emitters out, and
the engine does it again as the sensor goes away. Choosing another scanner,
closing the window, and the Pika leaving the bus all reach it. The last of those
is noticed from the device list rather than from a failed capture:
`scan_panel.device.findData("pika") < 0` while a Pika is selected and not
connecting means the entry the user picked has gone away, which is what an unplug
looks like when no capture is in flight to notice it. `_on_sensor_lost()` splits
for the two scanners: the Pika's panel comes down, its feed captions go back to
"Depth camera"/"RGB camera", and the warning says the projector was put out on
the way out.

**Two bugs the writing of this turned up, both pre-existing.** The status bar's
`showMessage` draws *over* the bar's own widgets, so a Pika status message was
hiding the FPS and distance readouts it sits beside; the period and the
alternation now live in the panel instead. And `_on_frame` had a `now` that was no
longer bound — a `NameError` on the first frame of every streamed scan, which no
test reached because they drive `_on_frame` through the signal rather than through
the timer that arms it. Fixed, and the suite walks that path now.

`test_app.py` gains `FakePika` (answers the way the engine does — `capture()`
gives the lit buffer, `ambient()`/`difference()` are read afterwards, every call
recorded) and `PikaPreviewTests`, five tests: picking the Pika opens the camera
and reads the illumination back without offering a scan; a period lands in both
feeds and the button switches them without asking the scanner for anything; the
projector controls reach the unit and its answer comes back; choosing another
scanner closes the Pika and leaves the gates dark; and a Pika that leaves the bus
stops the preview, says so, and closes itself.

`ScannerListTests` had to stop using `0c0b` as its example of a scanner the app
cannot name — it can name that one now, and offer it — so the unknown-model case
uses `0712`.

Verified: `.venv/bin/python -m unittest discover -s gui_python/tests` — 259 tests,
OK with 13 skipped (those need a real scanner, a display, or the `rea` tool).
`gui_python/README.md`'s Pika section was rewritten for the same reason: it said
the Pika never appears in the scanner list, which stopped being true today.

**Still open.** The Pika is not in `DRIVABLE` and no scan is offered with it,
which is milestone 10's decision and unchanged. The heartbeat (opcode 5) and
`PROP_KEEP_ALIVE` (225) that `tools/pika_capture.py` sends are still not sent by
`hw_cpp/src/PikaSensor.cpp`, and whether they are what makes the lit/ambient
alternation real is still unmeasured — the window will now show the answer, which
is the point of having it.

## The Pika's buffers are named for arrival order, and the driver's own numbers come with them (2026-11-24)

The pairing was written up as a lit buffer and an ambient one. Nothing measured
that, and the one measurement that bears on it says the opposite of what the words
assume: on 2026-11-24 the lit gates moved the frame maximum from 18 to 72 and the
frame means not at all. Which of the two buffers the light lands in is a fact about
the scene in front of the scanner, so a backend that has decided in advance reads
the wrong half the day the scene changes — and a test that asserts the decision
cannot tell a broken pairing from a dark bench. The words are out of the API.

**The pair is now described by arrival order.** `capture()` hands back the period's
first buffer — the one the driver gave up first — and `second()` and
`difference()` the rest of it, with `difference()` defined as the second minus the
first *in that order*. The sign is therefore part of the answer the device gives
rather than a conclusion the backend reached by sorting the pair, and
`test_4_the_two_buffers_of_a_period_are_the_same_scene_twice` asserts exactly that
identity (`difference() == second - first`) while printing the two means instead of
asserting which is brighter: a run that puts the light in the second buffer is a
finding about the unit, not a failure of the pairing. `levels_alternate` says only
that the buffers sit at different levels over the run. The engine still hands the
pair over in arrival order; the window orders its display panes by the device's
own exposure labels when it has them, and falls back to putting the darker buffer
first when it does not. Captions then say `darker buffer`, `brighter buffer` and
`brighter minus darker`, or `exposure 0` / `exposure 1` when the labels are known
but the light has not settled onto one of the two slots — and never lit/unlit.
`panels.pika_alternation_note()` says they differ and how many milliseconds
apart, names the exposures only when the device said so for that period, and says
when the panes do not follow the arrival order that sentence describes.

**What the driver said, kept apart from what can be computed from the pixels.**
`src/usb/V4l2Capture.cpp` already carried the kernel's own `buffer.sequence` and
`buffer.flags` into its `Frame` (and `frame.error` out of `V4L2_BUF_FLAG_ERROR`);
`hw_cpp/include/all3dscan/PikaSensor.h` now publishes them as `bufferSequence()`,
`bufferFlags()` and `bufferError()`, `engine_rust/src/hw.rs` bridges all three, and
the `Pairer` in `engine_rust/src/pika.rs` reads the numbering for every buffer —
including the ones it refuses, because a refusal that hid the number would hide the
hole the number is reporting. Four numbers come out, and they mean four different
things:

- `dropped_buffers` — this reader could not pair it;
- `errored_buffers` — the device said the pixels came through damaged, and the
  buffer is refused before it is compared with its neighbour;
- `sequence_gaps` — the node's own numbering says buffers were delivered and never
  reached this reader, across the whole run;
- `missing_buffers` (`Period::missing_between()`) — how many the numbering says are
  missing between the two that made up the newest period, which is the case
  timestamps cannot see: two buffers 3 ms apart are not one exposure period if a
  third arrived between them and was not taken.

`last_buffer_flags` hands over the raw stamp as well, because when `errored_buffers`
moves the question is which bit the driver set. The chain is checked end to end:
`V4l2Capture.cpp` → `PikaSensor.h` → `hw.rs` → `lib.rs` getters →
`all3dscan_engine.pyi`, and `.venv/bin/python -c 'dir(all3dscan_engine.PikaSensor)'`
answers with all of them. `test_5_the_driver_says_what_it_delivered` prints the four
counts and the flags in hex, and refuses a newest buffer that was paired with the
driver's corrupted-data bit still set. `FakePika` in `gui_python/tests/test_app.py`
carries `last_buffer_flags` too, so the fake stays the same shape as the sensor.

**Verified.** `cargo test` in `engine_rust`: 123 lib tests and 4 integration tests,
0 failed, 1 ignored, and `cargo fmt --check` clean. Python:
`unittest discover -s gui_python/tests` — 260 tests, 14 skipped, and two failures,
both in `FusionTests` and neither reaching the Pika:
`test_fusion_runs_off_the_gui_thread` (the GUI thread measured stalling 0.245 s
against a 0.1 s limit while `cargo test` was running on the same machine) and
`test_completing_takes_the_stray_points_out`, whose `len(model.points) >
fused * 0.99` holds in some runs and not in others: `remove_speckle` took 17,087 of
37,187 points in the runs where it fails and 169 of 37,400 in the runs where it
passes. `remove_speckle` has not
been touched since `4bacaa5`, and nothing in this change reaches it — the mock
cloud's density sits close enough to the `radius_mm=3.0, share=0.2` threshold that
the two runs land on opposite sides of it. That is a flaky test worth its own look,
not something this change fixed or broke.

The hardware suite ran against a real Pika three times: 10 tests, OK, one skipped
(`test_3`, the flat-scene skip). `test_4` passed on the identity rather than on the
levels, and the means it printed say the order-neutral wording was the right call —
21.2 then 20.3, 21.2 then 20.4, and on the third run 20.4 then 21.2. Which buffer
the light is in moved between runs of the same bench, so an assertion that it is
always the first would have been a coin flip dressed as a fact.

**Still open.** What the counts are on a unit that is working, which is what the
next change will be judged against, is now measured rather than assumed: three runs
of the hardware suite on 2026-11-24 gave `sequence_gaps` 12, 13 and 12,
`dropped_buffers` 3, 5 and 4, `errored_buffers` 0 every time, `missing_buffers` 0
for the newest period, and the newest buffer stamped `0x00012001` each time —
mapped, monotonic timestamps, start-of-exposure source, and the corrupted-data bit
never set. So the node's numbering does jump by more than one across a run, and
buffers of the wrong length do arrive, while nothing the driver calls damaged ever
has. Whether the gaps are the node's own bookkeeping or this reader losing buffers
is the open half.

Reading the flags also caught a wrong bit in the test as it was first written:
`V4L2_BUF_FLAG_ERROR` is `0x40` ("buffer is ready, but the data contained within is
corrupted"), while `0x4` is `V4L2_BUF_FLAG_DONE` and `0x1` that the buffer is
mapped. The assertion passed on the bench either way, because the DONE bit happened
not to be set — which is exactly the kind of agreement that means nothing, and the
constant is spelled out in the test file now with the neighbouring bits named
beside it.

Whether the heartbeat (opcode 5) and `PROP_KEEP_ALIVE` (225) that
`tools/pika_capture.py` sends are what makes the two buffers sit at different levels
is still unmeasured. All three runs said no: `levels_alternate` false, gap about
3.1 ms, and the two means within a point of each other — the same flat scene the
illumination test already skips on. With the pairing no longer deciding which half
is lit, that answer will arrive as `levels_alternate` and the two printed means
rather than being read past.



## A clipped row stops being a position, and a reconstruction stops needing a tape (2026-11-24)

**What changed.** Two things, both in the depth path.

`tools/pika_depth.py` no longer refuses to reconstruct a scene that was never
taped. The tape reading was doing two jobs: it was the input that decided whether
a scene was allowed to be reconstructed at all, and it was the number the
per-point error was measured against. Only the second one is what it is for. A
scene's depth comes out of its traced positions and that line's fitted curve, and
the scene's own distance is not one of the inputs, so `reconstruct()` now takes
the distance as a score and nothing more: a scene with no `distance_mm`
reconstructs, and its points simply carry no `distance_error_mm`, which is the
difference between "not measured" and "measured and exact". Reconstruction reads
`traced_positions(summary)` and calibration reads `line_samples(summary)`, so the
two no longer reach for each other's requirements.

`tools/pika_scene.py` grew the same saturation guard the finder already had per
column, but row by row along a traced line, where a clip is worse than a flat
top: a profile with one side of its top flattened centroids to the side that
still has a top, so the row returns a position that is wrong by a fraction of a
line rather than no position at all. `_row_position` takes the *lit* frame the
difference was taken from - the difference of a clipped lit frame and a dark
ambient frame is still a tall number, so the difference alone cannot see the clip
- and refuses the row when a pixel inside the centroid's own window is at the
ceiling. Not the whole search window: a neighbour line clipping four columns
away is a rival, and the rival test is the one that names it. Each track reports
the count as `clipped`, and `track_repeat` leaves those rows out of the spread,
because clipped rows agreeing with themselves is the least informative agreement
there is.

**A number in the docstring that did not survive being checked.** The guard's
comment claimed the clip hit "10-20% of the rows of every line" on the bench at
150 mm and moved the traced position "by a column and a half, which is 15 mm of
depth". Measured against the recordings, both halves were wrong. `captures/m4`
holds no saturated lit pixels at all at 150 mm (0 of 1,228,800) and 20 at 300 mm,
and the guard refuses **none** of the ~1400 traced rows of any capture in that
set. And the calibration's own sensitivity - `across = A + B/d`, so
`d(depth)/d(across) = d^2/|B|` with `|B|` between 40.7k and 46.1k - is 0.55
mm/column at 150 mm and 1.95 mm/column at 300 mm: a column and a half is under a
millimetre there, not fifteen. What the guard is actually for turned out to be
the exposure rather than the distance, which the recordings say directly:

| capture | lit pixels at or over 250 | rows read | rows refused | share of what was sampled |
|---|---|---|---|---|
| `m4/flat-150mm` | 0 | 1396 | 0 | 0.0% |
| `m4/flat-300mm` | 20 | 1410 | 0 | 0.0% |
| `m3-target/cardboard-200-exp400` | 25 | 5630 | 4 | 0.1% |
| `m3-target/cardboard-200-exp1000` | 2258 | 6182 | 533 | 7.9% |
| `m3-target/cardboard-200-exp2000` | 19591 | 1862 | 578 | 23.7% |

The over-exposed cardboard scene is where the guard earns its place: at 2000 us a
quarter of its traced rows are refused, and on its worst line 71 of the 145
positions sampled along it are. The comment now says that, with those numbers,
instead of a bench claim that was never measured.

**Depth without a tape, on a real capture.** `captures/m4/flat-250mm/scene.json`
with its `distance_mm` deleted still reconstructs: 1536 points on 7 lines, the
same per-line medians (245.5 to 250.6 mm) and the same plane (rms 0.971 mm) as
the taped run, `problems` empty, and no point carrying `distance_error_mm`. The
same scene with `--distance-mm 250` puts an error bar on all 1536 points, worst
8.25 mm - inside the 10 mm the calibration was validated at. The artifact on disk
is untouched by either run.

**Tests.** Three scene tests and one depth test. A saturated shoulder of a line
is read without the lit frame and comes back wrong by well over the sub-pixel the
fit asks for, in one direction, and is refused and counted with it; a saturated
pixel six columns off the peak - inside the search window, outside the centroid's
- does not refuse the row; a line saturated over half its length is still traced
on the other half, and that is checked on **both** line axes, which is also the
end-to-end check that `analyze()` hands the tracer a lit frame turned the same way
as the pattern (`trace_lines` turns it itself and raises if the shapes disagree, so
`analyze()` no longer pre-turns it). The part-length test asserts the refused
count against the tracer's own `row_step` rather than against a guessed row count:
the refinement reads every fourth position along the line, so half a 24-column
line costs 3 samples and half a 40-row line costs 5, and every surviving row is
asserted to sit in the clean half at the line's true position.

`unittest tests.test_python_tools`: 342 tests, OK, 2 skipped. The stored
`captures/*/*/scene.json` files predate the `clipped` field and were left as they
are - nothing reads it back, and rewriting them would move the artifacts the
recorded calibration numbers were written against.

## Opcode-25 record framing, and what is actually on the unit (2026-11-25)

`tools/pika_param_store.py` now stitches the answered pages into one address
space and locates the record headers in it. Measured across all six headers in
the laser fixture, the header is 60 bytes: magic at `+0`, total length `+0x08`,
an address `+0x0c`, `+0x10`, a stamp `+0x14`, zeros `+0x18`-`+0x2b`, a second
magic `+0x30`, `+0x34`, inner length `+0x38`, 16 bytes `+0x3c`, an ASCII name
`+0x4c`, and `total = 60 + blocks x inner` exactly for every one of them. The
four checks (both magic ranges, the zero block, the length dividing) are what
keep float32 payloads - which are full of `DF` byte pairs - from being read as
headers; a page of float noise produces none of the six.

`+0x14` is a timestamp: 1787387059 in four records and 1794230082 in two, and
the build tag `B2608221623` sitting in the store reads as 2026-08-22 16:23, one
minute after the first of those in UTC+8. Two independent fields agreeing to a
minute is why it is called a timestamp. The fields are otherwise reported by
offset, not by name - `kind`/`sub`/`tag` were renamed to `field_0x10`,
`field_0x34`, `field_0x3c` because nothing here earns those names.

**The live read changes the inventory.** Read directly off the connected unit,
all 150 pages of the default plan come back at exactly the requested length - no
truncation, no refusal - and against the capture, `0x14000`-`0x18000` and
`0x1e000`-`0x2a000` are byte-identical while the entire remaining difference is
500 bytes inside `0x8400`-`0x85e3` and `0xa400`-`0xb837`. Those are the two
records that name another address, and on the idle unit they read as zero. So
the six-record inventory belongs to the captured laser session, not to the unit
at rest, and four records are stable across a vendor session and a later direct
read. Nothing yet says what writes those two.

No payload semantics are claimed. The `0x16000` payload is 128 entries of 40
bytes with 7 non-zero, three of whose four float32 columns are monotonic - a
correction-curve shape, and that is where the statement stops.

`unittest tests.test_python_tools`: **357 run, 0 failed, 2 skipped** (was 342).
The 15 new tests are `PikaParamStoreTests`: capture counts, selector pairing,
reply length, zero-vs-content, the three runs, the six-record inventory, the two
non-self references, float-noise false positives, stitch gaps, repeat
disagreement, page planning, the read-only source guard, and three against a
fake transport for the live path - including that a page too wide for any XU
control is not read at all, because a silent truncation is indistinguishable
from a short page.

## Live reconstruction: calibration replay

Implemented the first native runtime slice in `engine_rust/src/pika_calibration.rs`:

- Strict loading and validation of `captures/m4/depth_calibration_geometry.json`.
- Compatibility enforcement for line axis, device settings signature, traced line identities, frame size, and intrinsics.
- Per-line polynomial shape evaluation, inverse-depth reconstruction, supported-range rejection, and metric XYZ conversion.
- Replay integration test against recorded `captures/m4/flat-250mm/scene.json`.

Validation:

```text
cargo test --lib pika_calibration::tests
4 passed; 0 failed

cargo test --test pika_calibration_replay
1 passed; 0 failed
```

The replay compares native Rust output with `tools/pika_depth.py` for every reconstructed point. Depth and XYZ agree within `1e-9` millimetres on the recorded M4 scene. This proves the runtime calibration evaluator before live image tracing is connected.


## Strict Clippy cleanup and test validation

Validated on 2026-11-25 for the Rust engine crate only. The strict lint gate is
now clean when scoped to `engine_rust`:

```text
cargo clippy --manifest-path /home/john/creality_scanner_native/engine_rust/Cargo.toml --lib --tests -- -D warnings
Finished dev profile
```

Targeted regression checks passed:

```text
cargo test --lib -- pika_calibration:: pika_replay:: interchange:: mesh:: pika:: processing::
99 passed; 0 failed

cargo test --package all3dscan_engine --test pika_calibration_replay
2 passed; 0 failed

cargo test --package all3dscan_engine --test other_tools
4 passed; 0 failed
```

The previously slow fitting case also passed after the final formatting and
test-helper changes:

```text
cargo test --lib -- fitting::tests::a_fit_claims_the_noise_tail_beside_its_inliers
1 passed; 0 failed; finished in 140.40s
```

Process notes from this pass:

- Some follow-up commands initially ran from the repository root instead of
  `engine_rust`, which exposed unrelated `rust_core` lint failures and filtered
  the wrong test binary. Future checks should use `--manifest-path` or keep each
  command scoped to `engine_rust`.
- The interchange round-trip helper used a temp directory keyed only by process
  id and format, so parallel tests could delete each other's files. It now uses
  an atomic counter for unique directories.
- The fitting test is not hanging; it is simply slow in debug mode. Future runs
  should use bounded background logs instead of repeated foreground polling.

## Rust core lint cleanup

Fixed the strict lint failures in the separate `rust_core` crate without changing
the C ABI:

- Marked exported raw-pointer FFI functions as `unsafe extern "C"` and added
  safety documentation. The exported symbol names remain unchanged for C++
  callers.
- Replaced two index-based pose-graph loops with iterator/slice loops to satisfy
  `needless_range_loop`.
- Replaced a default-then-mutate protocol test setup with a struct literal to
  satisfy `field_reassign_with_default`.
- Ran `cargo fmt` for `rust_core`, which also normalized existing formatting in
  `ar.rs`, `exporter.rs`, `lib.rs`, and `posegraph.rs`.

Validation:

```text
cd /home/john/creality_scanner_native/rust_core
cargo fmt --check
cargo clippy --lib --tests -- -D warnings
cargo test
11 passed; 0 failed
```

Process note: the first attempted edit to `rust_core/src/lib.rs` did not apply
because it lacked enough surrounding context. It was redone against the exact
current file text and then verified by Clippy and tests.


## Pika pairing threshold and signed preview fix

Fixed the live Pika preview path after bench logs showed 60 fps buffers arriving
with ~3 ms inside a period and ~12-13 ms between periods, while the GUI still
showed alternating zoom levels.

Changes:

- `engine_rust/src/pika.rs`: adaptive pairer threshold learning now ignores gaps
  with missing driver sequence numbers, so dropped-buffer gaps caused by preview
  throttling cannot inflate the threshold to tens of milliseconds. Learned
  thresholds are kept below observed contiguous period edges using a lower
  median and margin, preserving closure on exact repeats.
- `engine_rust/src/hw.rs`: `pair_threshold_us` getter now reports the active
  `Pairer::threshold_us()` value instead of recomputing the nominal threshold.
- `gui_python/widgets.py`: added `_visualize_pixels` to normalize signed and
  integer numeric feeds to `uint8` before Qt display, preventing `int16`
  difference arrays from being interpreted as half-size grayscale images.
- `gui_python/app.py`: propagated `pair_threshold_us` through `PikaPreview` into
  `_pika_state` for live diagnostics.
- `gui_python/panels.py`: the Pika alternation note now reports the current
  pairing split point when one is known.

Validation:

```text
cd /home/john/creality_scanner_native/engine_rust
cargo test pika
44 passed; 0 failed

cd /home/john/creality_scanner_native
QT_QPA_PLATFORM=offscreen timeout 20 .venv/bin/python gui_python/tests/test_app.py VideoPreviewImageTests -v
2 passed

QT_QPA_PLATFORM=offscreen timeout 60 .venv/bin/python gui_python/tests/test_app.py PikaPreviewTests -v
5 passed

QT_QPA_PLATFORM=offscreen timeout 30 .venv/bin/python gui_python/tests/test_pika_preview.py -v
10 passed

maturin develop --release
built and installed all3dscan extension

.venv/bin/python /tmp/live_pika_gui4.py
observed threshold after frames: 10253 us (not inflated to 45 ms)
```



## Metadata-based left/right routing (milestone)

Replaced heuristic pixel-brightness guessing for lit/ambient routing with the
device's own V4L2 metadata exposure tags.

- C++ `V4l2Capture` opens and drains the `V4l2_BUF_TYPE_META_CAPTURE` node
  non-blocking; `PikaSensor` exposes raw `(timestamp, tag)` pairs via
  `takeMetadata()`. Buffer types use `int` in the header to drop the
  `videodev2.h` dependency across the FFI boundary.
- Rust `pika_replay.rs` owns the pairing arithmetic: `exposure_tag`,
  `buffer_exposure_slot`, and `pair_by_exposure_slots`. When every usable buffer
  carries a tag, pairing uses tags; otherwise it falls back to timestamp-gap
  grouping (and brightness only as a last resort for labelling).
- `pair_by_exposure_slots` follows the bulk path's (`pika_bulk_stream.py`)
  reject conventions: `no-exposure-tag`, `same-exposure-slot` (rejects the
  pending buffer, keeps the current one pending), and `no-partner`.

Regression tests added in `pika_replay.rs`:
- `pairs_and_labels_an_unlit_run_from_tags_alone` - flat scene where brightness
  cannot separate halves but tags pair/label correctly.
- `refuses_pairs_whose_tags_do_not_alternate` - same-tag neighbours rejected, not
  paired on a guess.
- `refuses_a_buffer_with_no_exposure_tag` - untagged member falls back to gap
  grouping and is never tag-labelled.

Validation:
- `cargo clippy --lib --tests`: clean.
- `cargo test --lib pika_replay`: 6 passed.
- `cargo test --test pika_calibration_replay`: 2 passed (parity holds).
- `cargo test --lib`: 139 passed, 0 failed, 1 ignored (~149s; one fitting test
  runs >60s - poll its log file rather than assuming a hang).
- C++: `g++ -std=c++17 -Wall -Wextra -I hw_cpp/include -I src -c
  hw_cpp/src/PikaSensor.cpp`: clean.

Open items:
- Python/Rust parity of reject *reasons* in edge cases (dropped buffers): Rust
  now reports more precise reasons (`same-exposure-slot`, `no-partner`) where
  Python reports generic `incomplete-period`. Counts match; reasons diverge.
- Live-path metadata flow (FFI vs direct Rust) in `hw.rs` not yet finalized.

## Live reconstructed-frame core (in-memory periods -> calibrated cloud)

First slice of the live-preview milestone: the reconstruction that the offline
preview runs on a recording can now run on lit/ambient periods held in memory,
with no recording on disk. No fusion, no tracking - one reconstruction of the
periods handed to it.

Changes:
- `tools/pika_scene.py`: split `analyze` into recording-loading plus a new
  `summarize_patterns(patterns, lit_frames, width, height, *, meta, ...)` that
  does the measurement (axis, line finder, tracer, sweep) from difference
  patterns and their lit frames alone. `analyze` reads the recording into
  patterns/lit_frames and a `meta` dict of recording-derived fields, then calls
  it. Behavior-preserving: `analyze` on `captures/m4/flat-250mm` reproduces the
  same summary and the same 1568-point cloud (xyz hash unchanged) as before.
- `gui_python/pika_preview.py`: `preview_for_periods(periods, calibration_path,
  *, illumination, distance_mm, label)` - the live counterpart of
  `preview_for_directory`. Takes (ambient, lit) pairs, runs the identical
  `summarize_patterns` + `pika_depth.reconstruct`, returns the same
  status/summary/result/cloud/warning shape. `illumination` is carried into the
  summary so `reconstruct`'s settings-signature refusal still fires for a live
  stream (a stream at different device settings comes back with no cloud).

Validation:
- `tests/test_python_tools.py`: 358 tests, OK (skipped=2) - refactor is
  behavior-preserving.
- `gui_python/tests/test_pika_preview.py`: 14 tests OK (10 existing + 4 new
  `LiveReconstructionTests`): live periods recover the fixture's known geometry
  (z=250, flat, three lines); live refuses on settings mismatch; live with no
  calibration / no periods reports rather than raises.
- Real hardware pixels (`captures/m4/flat-250mm`, 16 periods): live path gives
  `preview`, 1563 points, z 241.7-262.8 mm against a 250 mm target.

Open for the GUI wiring (next slice, needs Qt + hardware to test):
- lit/ambient labelling of a live `PikaPreview` (engine `exposure_slots` when
  validated, level fallback otherwise) feeding `preview_for_periods`.
- where a live session's `depth_calibration.json` comes from (no recording dir
  to search upward), and feeding the cloud to the 3D viewport.

## GUI live-3D wiring (2026-11-27)

Wired the live reconstruction into the window. Manual-testable; not runnable in
this environment (no PyQt6, no hardware), so validated by compile + focused
preview tests + a standalone end-to-end run of the worker's exact call shape.

- `gui_python/panels.py` (CameraPanel): two new Pika controls — "Load
  calibration…" (`pika_calibration_requested`) and a checkable "Reconstruct
  live 3D" (`pika_live_toggled`), plus a `pika_live_status` hint line.
  `set_pika_calibration` / `show_pika_live` drive them; the live toggle is
  disabled until a calibration is chosen, and `clear_pika` unchecks it without
  firing the signal.
- `gui_python/app.py`:
  - `LiveReconstructWorker` on its own `QThread` (apart from the capture
    thread): runs `preview_for_periods` off the UI thread. One job in flight
    max (`_live_recon_busy`); a token drops stale results after stop /
    disconnect / settings change.
  - `_offer_live_reconstruct` (called from `_on_pika_frame`) keeps only
    confidently-labelled periods — `_stable_pika_pair` ordering "level" and
    `levels_differ` — as (ambient, lit); ambiguous periods are skipped, never
    reversed. Window of `LIVE_PERIOD_WINDOW=16`, min `LIVE_RECON_MIN_PERIODS=4`,
    gap `LIVE_RECON_GAP_S=0.8`.
  - `_live_illumination` builds the signature dict from the device's own
    read-back (`pika.illumination` → `{str(prop): int(value)}` + preset), so
    `reconstruct`'s settings guard fires honestly for a live stream.
  - Calibration: auto-offered from `captures/m4/depth_calibration.json` on
    connect (`_discover_live_calibration`), or chosen via file dialog. Settings
    change clears `_live_periods` (different experiment, not pooled).
  - `_on_live_reconstructed` replaces the live cloud, framing the camera on the
    first cloud then preserving the angle; reports points / periods / seconds.
    "Stop / keep frame" (`_keep_live_frame`) turns the last cloud into an
    ordinary `ScanModel` carrying the preview's scale warning.
  - Live thread added to `_stop_worker`.

Validation:
- `python3 -m py_compile` + AST parse of app.py and panels.py: OK.
- `gui_python/tests/test_pika_preview.py`: 15 tests OK (added
  `test_a_device_read_back_reaches_the_calibration_signature`, locking the
  (u32,i32) read-back → signature mapping the GUI relies on).
- Standalone end-to-end (fixture periods + real calibration, worker's exact
  call): matching settings → `preview`, 423-pt cloud at z≈250 mm; mismatched
  preset → `refused`, no cloud, clear reason.

Manual trial steps (needs Qt + a Pika):
1. Launch the app, choose the Pika device, connect.
2. The panel shows the auto-offered calibration (or "Load calibration…").
3. Set the projector to the calibration's preset (e.g. line-mode-0) and the
   exposure it was fitted at, so the settings guard passes.
4. Toggle "Reconstruct live 3D": status shows periods gathering, then
   "N points from M periods in X s" as clouds replace each other in the 3D view.
5. Toggle off to keep the last cloud as a model for inspection/export.

## Live reconstruction: settings guard + dark-target sensitivity (2026-11-27)

With lit/ambient pairing fixed (status reads "level"), live reconstruct was still
refused for two independent reasons. Both fixed in commit b8d6a31:

- **Settings signature.** `reconstruct` required the scene's `as_read_back` to
  equal the calibration's exactly. A live read-back carries only the properties
  this session wrote/probed, so it is a strict subset of the recorded
  calibration's full dump and could never be equal. New
  `pika_scene.settings_match` (preset equal + agreement over the shared
  read-back keys) is used in `pika_depth.reconstruct`; mirrored in the Rust
  engine's `same_settings`. A subset that agrees now passes; a shared property
  that disagrees, or a different preset, still refuses.
- **Traced nothing.** On a dark target the thin lines are <1% of the frame, so
  the 99th-percentile `signal_level` falls into the background and the threshold
  sits at its `DEFAULT_MIN_SIGNAL` floor. Floor lowered 2.0 -> 1.0 (still ~30x
  the 0.02-0.03 level noise) so a faint line clears it and the ranks get traced.

Tests: 6 `SettingsMatchTests` + 1 `DarkTargetLiveTests` (confirmed refused at
floor 2.0, preview at 1.0). 26 preview tests, 358 tool tests, and the Rust
calibration unit + replay tests all pass. Bench still required to confirm on
real dark-target pixels; if lines appear in both buffers (no true ambient frame)
that is a stream/preset issue, not this statistic.


## Live reconstruction: steeply slanted lines traced nothing (2026-11-27)

The bench still reported "this scene traced nothing and the calibration was
fitted on line-0..line-6, which is not the same set of ranks" even after the
settings-guard and dark-target fixes. Reproduced it offline: a target held at an
angle puts the projected lines at a steep slant, and the tracer lost them.

Root cause, in `pika_scene.trace_lines`. The tracer bands the frame along the
lines and joins each band's peaks to the open track nearest where that track
**last sat**. A line at a slant drifts `slope * TRACE_BAND` columns between
bands; once that drift passes `TRACE_MAX_JUMP` (12) the join never happens, no
track accumulates enough bands to clear the span floor, and the trace comes back
empty - even though every band saw the line. The calibration's own lines sit at
slope ~0.04 (drift ~1.3 cols/band), comfortably under the jump, which is why the
offline captures the tracer was tuned on never showed this. A synthetic sweep
reproduced the bench exactly: slope 0.4, axis still vertical, zero tracks, the
rank-mismatch problem and nothing else.

Fix: join to where the line's own slope predicts it, not where it last sat.
New `_predict_across(track, middle)` extrapolates from the track's last two band
points; for a near-vertical line the slope is ~0 and this is just the last
position, so the offline baseline is untouched (verified: the flat-250mm cloud
hash is byte-identical before and after). With the prediction the steady-state
match is tight, so `TRACE_MAX_JUMP` only has to be wide enough to bootstrap the
*first* join, before a track has two points to read a slope from - raised 12 ->
32 (a 45-degree line moves a whole band-width a band), still under half the
88-column bench line spacing so it cannot merge neighbours.

Tests: `test_a_steeply_slanted_line_stays_one_line` (3 tracks now, 0 with the
old last-position join at max_jump 12) and `test_joining_follows_a_line_its_slope_predicts`
(the predictor on its own). 360 tool tests + 26 preview tests pass; offline cloud
unchanged. The Rust engine consumes pre-computed summaries and does no tracing,
so it is unaffected. Bench still required to confirm on a real angled target.


## Live reconstruction: a subset of the lines now reconstructs (2026-11-27)

The slant fix took an angled target from zero lines to five of seven, and the
live preview began producing a cloud (604 points) - but the bench still refused
some periods: "this scene traced line-0..line-4 and the calibration was fitted
on line-0..line-6, which is not the same set of ranks." The rank guard in
`reconstruct` demanded the traced set equal the calibration's exactly, so a
period that saw only the leftmost lines was thrown away whole.

The guard's fear is real: a traced identity is a rank across the frame, so when
a line drops out every rank after it moves up and rank-N names a different
physical line. But the guard was refusing the safe case (the rightmost lines
fall off the edge or go dark, and the ranks that remain still name the right
lines) along with the dangerous one.

It is the geometry, not the guard, that makes the dangerous case safe. A position
read through the wrong line's fit inverts to a depth far outside the supported
range: a one-rank shift on the m4 calibration gives ~163 mm or ~550 mm against a
supported 180-320 mm, so every shifted position comes back `out-of-range` or
`behind-asymptote` and the scene reconstructs to no points rather than a cloud of
wrong ones. Verified offline: a right-dropped subset reconstructs at the true
distance; a left-dropped (rank-shifted) subset yields zero points, 78 of them
out-of-range.

So `reconstruct` now accepts a subset of the calibration's lines and refuses only
a traced line the calibration has no fit for. Mirrored in the Rust engine. The
fit-side guard (`build_calibration`, "not trace the same set of lines") is
untouched - pooling captures that disagree on their lines into one calibration is
still refused.

Tests: `test_a_scene_that_traced_a_subset_of_the_lines_still_reconstructs`,
`test_a_scene_that_traced_an_unfitted_line_is_refused`, and
`test_a_scene_whose_ranks_are_shifted_by_a_dropped_line_reconstructs_nothing`
(the safety case); on the Rust side `refuses_a_scene_that_traced_an_unfitted_line`
and `accepts_a_scene_that_traced_a_subset_of_the_lines`. 362 tool tests + 26
preview tests + the Rust replay parity test pass; the offline m4 cloud is
byte-identical before and after (1568 points, sha256 6cf23d52...). Bench still
required to confirm the angled target now traces cleanly without the rank
refusal.

Follow-up on the bench: the angled target now reconstructs live (536 points from
16 periods), but periods where every traced position inverted out of range came
back `no-points` with an empty `problems`, so the live view said "Nothing
reconstructed: no reason given" - unhelpful when the geometry had a reason.
`reconstruct` now names it: when a scene traces fitted lines but keeps no points,
it reports the rejection counts ("no traced position came back inside the
calibration's supported range (78 out-of-range); a line may have dropped out and
shifted the ranks..."). Mirrored in the Rust engine; the replay parity test is
unaffected (it only compares points on the reconstructed scene). The safety net
that the subset acceptance leans on is now visible rather than silent.

that the subset acceptance leans on is now visible rather than silent.

## 2026-11-27 - is true stereo reconstruction possible on the Pika? (revised)

> **Correction (same day, live re-test).** An earlier draft of this section
> concluded flatly that "the Pika has no second IR imager." That was overstated.
> The device does have **two physical cameras** - an IR (De) and an RGB (RG) -
> and they are two different viewpoints with a real, readable stereo calibration
> (4027). What is *not* established is whether the **De stream's two buffers**
> are two IR imagers or two exposures of one IR sensor. The corrected state is
> below; the live evidence that forced the change is in the new bullets.

Question raised: the factory `OBDepthCalibrationParam` (4026) carries
`baseline_mm`/`focal_pix`/`disp_offset`, which is the shape of a disparity
equation `Z = focal_pix * baseline_mm / (disparity + disp_offset)`. Could we
reconstruct by IR-IR stereo instead of the per-stripe inverse-depth model?
Investigated against both the captured logs and the connected unit
(`2bc5:0c0b`, interface 0 `/dev/video2`), read-only throughout.

What the calibration actually describes:

- **4027 (`OBCameraParam_Internal_V0`, 152 B, read whole live)** holds exactly
  two intrinsics: the **depth-IR** (fx=fy=1497.5122, cx=518.157, cy=487.488,
  1280x960, distortion all zero) and the **RGB** (fx=1485.054, fy=1485.620,
  cx=639.394, cy=479.353, rational distortion). The single transform it carries
  is **depth-IR -> RGB** (trans -19.3226, 0.1099, -1.6649 mm, rotation ~identity).
  There is **no second IR intrinsic** and **no IR<->IR extrinsic** anywhere in it.
- **4026** gives baseline -67.9075 mm, focal_pix 1497.5122 (= the IR fx),
  disp_offset 250.0, but **z0 = 0**: the SDK's disparity->depth equation gets no
  absolute scale from this field, and the negative baseline's sign convention is
  not established. So even the disparity equation is not self-sufficient.
- The properties that *would* hold a stereo pair - **4037 `DE_IR_RECTIFY_PARAMS`**
  and **4045-4047 `DUAL_CAMERA_PARAMS_0..2`** (plus 4036 IMU, 4041 ext-info,
  4049 OpenNI) - are **refused `INVALID_REQUEST`** on this firmware. First seen
  2026-11-21; re-probed live today with `--extended --repeat 2` and still refused.
- The opcode-25 parameter store (the laser-mode calibration blob) was replayed
  from `tests/fixtures/pika/laser-param-store.pcapng` and re-read live
  (`--device --ranges 0x1e000:0x24000`). Its float-dense pages (0x1ef00..0x23700,
  inside the 0x1e000 record, total 24160) are **small-magnitude coefficient
  tables (+-0.3)** - the per-stripe laser-plane calibration, the same kind of data
  already in `captures/m4/depth_calibration_geometry.json`. Scanning the whole
  store for the known factory values: the baseline -67.9075 is **absent**, the IR
  cx/cy and RGB cx/cy are **absent**, the IR->RGB tz is **absent**; only the IR fx
  and RGB fx/fy echo inside config records. No clean intrinsic quadruple and no
  baseline hide in the store.
- The De stream's **two buffers per period ARE two physical IR sensors** (this
  corrects an earlier "one sensor" reading, which was wrong). The decisive test
  was a **lens-occlusion** run: with the unit in **Laser Lines Scan** mode
  (`--mode laser --lit line-mode-0 --exposure 2000`) the user covered the **left**
  IR camera. Tagging every buffer by its metadata slot field (field[1] = 3340 vs
  3084) and measuring brightness:
    * uncovered run: slot 3340 = 15 lit / 0 dark, slot 3084 = 15 lit / 0 dark.
    * covered run (left occluded): slot **3340 = 4 lit / 11 dark**, slot
      **3084 = 12 lit / 3 dark**.
  Covering one camera drove one slot dark while the other stayed lit -> two
  separate IR imagers (left = slot 3340, right = slot 3084). The "two exposures
  of one sensor" alternative is ruled out because lit/dark is **independent of the
  exposure field** (field[2] cycles high/low every frame; high-exposure frames go
  dark and low-exposure frames stay lit), so the darkening is spatial, not HDR.
- **The two IR cameras DO have a real baseline - IR-IR stereo is present.** Two
  independent proofs: (1) **finger-wiggle parallax** - moving a finger in front of
  one IR camera changes only that buffer, never both, so the two buffers are two
  spatially-separated viewpoints; (2) the live near-field line captures show the
  projected line pattern **shifted AND tilted** between the two buffers (a "brighter
  minus darker" diff does not cancel). My earlier "zero disparity" reading was a
  **measurement artifact**: the saved `/tmp/pika_lines` capture had the laser lines
  falling on the **far, IR-black desk**, where parallax is sub-pixel, so the
  same-pattern pairs `(12,13)`, `(14,15)` correlated at lag 0. (A naive period
  grouping `[13,14]` reports a spurious ~76 px offset, but that straddles a
  projector **pattern boundary** (seq13=X, seq14=Y) - it is the X-vs-Y pattern
  difference, not camera disparity.) To measure the IR-IR baseline cleanly, capture
  with a **near textured target** so the lines show clear per-line disparity.
- **Near-target capture: two viewpoints confirmed, but the baseline was NOT
  measured.** Captured `/tmp/pika_near` (`--camera de --frames 40 --lit line-mode-0
  --exposure 2000`) with a hand ~150-250 mm in front. A first pass (`/tmp/lines_match.py`)
  reported per-line x-offsets of ~50-130 px varying with row, but that method took the
  median over **all candidate line pairs within +-160 px without establishing actual
  correspondence**, so those numbers (and the "two depth planes / clusters ~20 and ~115
  px" reading) are **withdrawn - not a valid baseline measurement**. What the capture
  does support is only the qualitative fact already shown by occlusion + finger
  parallax: the two buffers are two distinct viewpoints. A real IR-IR baseline number
  still needs proper line correspondence + rectification. Scripts `/tmp/near.py`,
  `/tmp/lines_match.py` are diagnostic only.
- **The device's own calibration points to IR<->RGB, not IR-IR, as the depth pair.**
  The persistent on-device calibration (read read-only by `tools/pika_calibration.py`)
  is what Creality Scan uses; the user confirmed calibrating with an iPhone persisted
  and worked on PC, so it is stored on the scanner, not regenerated per host. The
  saved `calibration/20261121-222346` shows: **4027** = IR intrinsics (fx=fy=1497.5,
  cx=518.2, cy=487.5) + RGB intrinsics (fx=1485.1, fy=1485.6, cx=639.4, cy=479.4) + a
  transform `trans_mm=[-19.32,0.11,-1.66]` (the ~19.3 mm IR<->RGB baseline); **4026** =
  a depth model (`baseline_mm=-67.9`, `focal_pix=1497.5`, `disp_offset=250`). The
  stereo-shaped IR-IR properties (**4037 `DE_IR_RECTIFY_PARAMS`**, **4045-4047
  `DUAL_CAMERA_PARAMS`**) return `INVALID_REQUEST` on this firmware, so no IR-IR
  rectification is exposed there. The unresolved **`XIR_R`** name in the opcode-25
  parameter store is the one place an IR-IR (or second-IR) calibration could still
  live and is the next thing to decode.

Conclusion (corrected by the lens-occlusion + finger-parallax tests): **the Pika has
two physical IR imagers (De stream slots 3340 = left, 3084 = right) plus one RGB
imager, and the two IR cameras form a real stereo pair.** Covering the left IR camera
darkened slot 3340 while slot 3084 stayed lit (two sensors), and wiggling a finger in
front of one camera changed only that buffer (two spatially-separated viewpoints = a
baseline). An earlier "one IR sensor" reading and a later "zero disparity / not stereo"
reading were both wrong: the zero disparity came from measuring on a far IR-black desk
where parallax is sub-pixel. So **IR-IR stereo IS present** (left/right IR), and
**IR<->RGB** (4027, 19.3 mm baseline) is also available. The decisive evidence:

- The device enumerates as exactly **two UVC functions** - "Creality Pika De"
  (the infrared camera, GREY/MJPG 1280x960) and "Creality Pika RG" (the colour
  camera). The UVC descriptor declares **one Camera Sensor terminal per
  function** (media-ctl: `Camera 1 -> Processing 2 -> Extension 4 -> video2`),
  i.e. one IR + one RGB at the descriptor level. UVC multiplexing could still
  hide a second IR sensor behind the De terminal, so this bounds but does not
  settle the IR-IR question.
- **4027 is a complete IR<->RGB stereo calibration**: IR intrinsic
  (fx=fy=1497.5122, cx=518.157, cy=487.488), RGB intrinsic (fx=1485.054,
  fy=1485.620, cx=639.394, cy=479.353), and the IR->RGB extrinsic
  (trans -19.3226, 0.1099, -1.6649 mm, rotation ~identity). That is a real
  **19.3 mm baseline** between two physical cameras. At 250 mm the expected
  IR<->RGB disparity is ~fx*B/Z = 1490*19.3/250 ~ 115 px - a workable stereo
  signal. The projected laser/speckle pattern is visible in *both* the IR and
  the RGB view, so it can seed IR<->RGB correspondence.
- The Pika's XU **unit 4** selectors 1/2/3 (512/64/1024 B) are the OB property
  protocol itself; there is no separate file channel like the POP-4's
  `/data/camparam/camparam.yaml` (that whole file-channel section in RE_NOTES -
  baseline 118.6 mm, focal 1489, 1280x1024, cameraMatrixL/R - is the **POP-4**, a
  different Revopoint device, not the Pika). So there is no hidden file holding a
  stereo pair: the property system is the whole calibration surface, and we have
  read all of it that this firmware answers.

Reinterpretation of 4026 (superseded - the single-camera premise was ruled out
by the lens-occlusion test above, and -67.9 mm matches the param store's 67.8 mm
IR-IR extrinsic): the `baseline_mm` -67.9075 is the **IR-IR stereo baseline**,
not a projector<->IR-camera baseline. `focal_pix` 1497.5122 is the IR camera focal length, and the OB
equation `Z = focal_pix * baseline_mm / (disparity + disp_offset)` is the
**structured-light (projector-column) triangulation** equation - the same
principle as our per-stripe model `Z = B_i / (u - S_i(v))`, just with the
projector collapsed to a single global baseline. `z0 = 0` and the negative
baseline are why that global form is not directly usable; our per-stripe fit is
the working version of it.

Why the stereo-shaped properties are refused: 4037 `DE_IR_RECTIFY_PARAMS` and
4045-4047 `DUAL_CAMERA_PARAMS_0..2` are `INVALID_REQUEST` on this firmware. That
is *consistent with* there being no IR-IR stereo pair to rectify, but a refusal
is not proof of absent hardware - the firmware may simply not implement those
ids. The persistent memory holds what we read (one IR intrinsic, one RGB
intrinsic, the IR->RGB registration, the projector triangulation baseline, and
the laser-mode operating config in the opcode-25 store). The `XIR_R` name string
in the opcode-25 store's name index is still undecoded and is the one loose
thread that could point at a second IR imager; decoding those records is the
open task.

The single-camera per-stripe inverse-depth model in `tools/pika_depth.py` remains
the working depth path today. The newly-confirmed IR<->RGB stereo calibration
(4027) is a *separate* candidate path worth prototyping: triangulate the
projected pattern between the IR and RGB views using the 19.3 mm baseline.

How the IR-IR question was settled: the passive parallax test the IR-black desk
scene had blocked was run properly by switching the unit into **Laser Lines Scan**
mode (`pika_session.py --mode laser --lit line-mode-0 --exposure 2000`) so the
projector actually throws lines. The two buffers of a period then carried
*different* patterns (or lit/dark) rather than one pattern at two disparities,
which is the one-projector/one-sensor signature. A physical lens-occlusion check
(cover each IR lens, watch which slot goes dark) remains available as
belt-and-braces confirmation but is no longer needed to answer the question.


Note: `src/decoder/StereoRig.{h,cpp}` is a complete stereo rig (KL, KR, DL, DR,
R, T from `/data/camparam/camparam.yaml`) but belongs to the **Revopoint POP-4**
(`RevopointPop4Protocol.cpp`, `Pop4DepthDecoder.cpp`), not the Pika - it is not
applicable to the Pika laser path. No code changed this round; live dumps are in
/tmp/cal_live and /tmp/store_live (scratch, not committed).



## 2026-11-27 — Has anyone published a decoder for `XIR_R`? (external search)

Searched the web and public code for anyone who has decoded the opcode-25
parameter store / `XIR_R`. Result: **no public decoder exists**, and the
reason is now clear.

The Pika's control protocol and property naming are **Orbbec SDK / ObSense**
(Creality's ObSense is an Orbbec-derived SDK). Confirmed against the public
`orbbec/OrbbecSDK` header `include/libobsensor/h/Property.h`, which uses the
exact `OB_RAW_DATA_*` naming and shows `OB_RAW_DATA_CAMERA_CALIB_JSON_FILE =
4029` — the same 40xx band as our 4026/4027/4034/4037/4045.

But the decoder is **not in that repo**:

- The internal calibration structs we already decode (`OBCameraParam_Internal_V0`,
  `OBDepthCalibrationParam`) and `InternalProperty.h` are **not shipped** in the
  public repo — they exist only under `#ifdef OB_SENSOR_SDK_DEVELOPER` and are
  closed-source.
- The public repo has **no `src/` at all**: top level is `include/` (public
  headers) + `lib/` (a **prebuilt binary**). So the parameter-store parser —
  the thing that turns the `sDF`/`aDF` records into `XIR_R` etc. — is only ever
  distributed as compiled machine code, in `lib/` and in the ObSense SDK that
  ships inside Creality Scan.

So `XIR_R` is a **firmware/SDK-internal** name (the store's other names —
`LAS_L_SCAN_CE`, `spot_mode`, `rclose_mode`, build tag `B2608221623` — are
Pika-firmware-specific, not generic Orbbec). Nobody has published its layout.

Re-checked the record framing from the captured pages (read-only):

```
0x400:  12 73 44 46  fa e6 3e 15  30 3f 00 00  00 04 00 00  02 00 00 00  b3 5c 89 6a
        magic "sDF"  ????          len 0x3f30   addr 0x400   count 2      datestamp
0x030:  0f 61 44 46  ...            inner record magic "aDF"
0x14000: 11 73 44 46 ... 0e 61 44 46 ...   same sDF/aDF framing, len 0x14000
```

The framing (magic tag, total length, address, count, datestamp) is what
`pika_param_store.py` already locates; the **payload past the framing stays
encoded** and is the open question.

Search tooling notes (for next time): DuckDuckGo and Bing HTML/RSS were
bot-blocked or proxy-mangled; grep.app (literal-string code search) returned
HTTP 429 throughout; GitHub repo-search for "ObSense"/"CrealityCRScan" found no
official Creality SDK repo (Creality ships ObSense as a binary download).

**Two real paths to crack `XIR_R`, both grounded:**
1. **Disassemble the SDK binary** — `lib/libOrbbecSDK.so` in the public repo, or
   the ObSense `.so`/`.dll` inside the user's Creality Scan install. The
   parameter-store parser is in there; find the function that reads the `sDF`
   records and the `XIR_R` key, and read its decode (likely a simple XOR/length
   scheme, not strong crypto).
2. **Keep RE-ing the captured bytes** — compare the `sDF`/`aDF` records across
   pages (we have several) to identify the transform, then check whether
   `XIR_R` holds a second IR camera's intrinsics/extrinsics.

Either way: **read-only**. Do not write device calibration.

## Persistent on-device calibration - confirmed (2026-11-27)

The user reports Creality Scan runs **no inline calibration on PC**: it reads a
calibration that was written once by the iPhone calibration app and persists on the
scanner. That matches the architecture and is now confirmed read-only:

- `tools/pika_calibration.py` reads the calibration over the XU structure-list
  protocol (opcodes 29/30/31). A fresh snapshot taken today (`/tmp/cal_now`) is
  **byte-identical** to the saved `calibration/20261121-222346` for 4026/4027/4034/4024
  (`cmp` IDENTICAL on all four). The calibration is persistent and stable on-device;
  it is not regenerated per host.
- **4027 `OB_RAW_DATA_ALIGN_CALIB_PARAM` (152 B)** is the IR<->RGB calibration:
  IR intrinsics `fx=fy=1497.51, cx=518.16, cy=487.49` (1280x960); RGB intrinsics
  `fx=1485.05, fy=1485.62, cx=639.39, cy=479.35`; and a transform
  `trans_mm=[-19.32, 0.11, -1.66]` (the ~19.3 mm IR<->RGB baseline) with a near-identity
  rotation. This is the calibration the laser path's lateral geometry rests on.
- **4026 `OB_RAW_DATA_DEPTH_CALIB_PARAM` (28 B)** is a disparity->depth model:
  `baseline_mm=-67.91, focal_pix=1497.51, disp_offset=250, z0=0`. The tool itself
  flags that `z0=0` means the SDK's `zpd=z0` equation carries no absolute scale, and
  the baseline sign convention is unestablished - so 4026 is **not a working standalone
  depth equation**, it is the speckle-mode operating parameters.
- **IR-IR rectification is NOT exposed via structure reads.** On the live device
  `4037 DE_IR_RECTIFY_PARAMS` and `4045-4047 DUAL_CAMERA_PARAMS_0..2` all return
  `INVALID_REQUEST`. So there is no IR-IR stereo calibration in the readable
  structure properties.
- The only remaining place an IR-IR / second-IR calibration could live is the
  **opcode-25 parameter store** (the laser-mode blob, `tools/pika_param_store.py`),
  which carries the name `XIR_R` (page 0x2b00 +0x1ad). But that store's payload is
  **encoded/compressed** - the bytes around `XIR_R` do not decode as float32 - so it
  is not trivially readable. Decoding it is the open question, not a solved baseline.

**Correction to the prior round:** the earlier "IR-IR disparity 50-130 px, two depth
planes" claim is withdrawn (see the corrected bullet above) - it was a median over all
candidate line pairs with no real correspondence. No IR-IR baseline in mm has been
measured. The device's own calibration (4027) describes IR<->RGB, and the laser depth
path uses laser-plane triangulation, not IR-IR stereo.

Scratch this round (not committed): `/tmp/cal_now`, `/tmp/cal_ext`, `/tmp/store`,
`/tmp/xir.py`, `/tmp/xir2.py`. No device state changed (all reads read-only).


## Round: the opcode-25 payload is NOT encoded — it is plain float32 (IR-IR baseline found)

The previous round's "payload is encoded/compressed, bytes around `XIR_R` do not
decode as float32" was **wrong** — a misalignment artifact. The framing header is
plaintext (magic, lengths, the camera names), and the data past it reads directly
as little-endian float32 once the scan is aligned to where a field actually
starts. The high-entropy bytes that looked like "encoding" are a per-camera
id/hash in the sub-record header, not the calibration.

What the store actually contains (decoded by `tools/pika_param_store.py`,
`camera_models()` + `extrinsics()`):

- **Camera models** (Brown-Conrady: fx, fy, cx, cy, k1, k2, k3) for **IR_L, IR_R,
  COLOR**, in two calibration variants (two `spot_mode` records at 0x400 and
  0x1e000). Variant A (0x400):
  - IR_L  fx 1498.56 fy 1498.55 cx 644.66 cy 484.36  k 0.093, -0.724, 0.893
  - IR_R  fx 1498.92 fy 1498.67 cx 648.30 cy 491.44  k 0.098, -0.751, 0.933
  - COLOR fx 1485.67 fy 1486.33 cx 638.33 cy 478.42  k 0.127, -0.839, 1.078
  Variant B (0x1e000) is the same cameras with fx≈1486.8, k2≈-0.96.
  The IR_R focal length (1498.9) matches the IR focal length 4027 reports
  (1497.51) to within the factory-vs-live difference — that agreement is what
  pins the layout rather than guessing it.
- **Extrinsics** (orthonormal 3x3 rotation + 3-float translation), two per
  `LAS_L_SCAN_CE` record (0x14000, backed up at 0x8400):
  - **IR_L→IR_R stereo baseline ≈ 67.8 mm**, t=(-67.78, 0.23, 4.92), rotation
    near-identity (~8° about Y). This is the IR-IR baseline the prior round
    recorded as unmeasured — it is present in the store, in the clear.
  - IR→RGB ≈ 19.3 mm, t=(-19.32, 0.05, -1.14) — the same vector 4027 reports as
    `trans_mm`, which cross-validates the decode.

So the blocker is resolved: there is no decoder to find because there is no
encoding. The IR-IR stereo calibration (both IR intrinsics + distortion + the
67.8 mm baseline + relative pose) is fully readable from the opcode-25 store.
The prior "no public XIR_R decoder exists" note stands in the narrow sense (no
one published it) but is moot: it decodes trivially.

Tooling: added `camera_models()`, `extrinsics()`, `_orthonormal()`,
`_plausible_camera()` to `tools/pika_param_store.py`; wired into `report()` and
the manifest. Corrected the module docstring and the closing report line that
previously said the payload layout was not decoded. 3 new tests
(`test_the_payload_is_plain_float32_not_encoded`,
`test_the_ir_ir_baseline_is_present_as_an_extrinsic`,
`test_float_noise_is_not_read_as_a_camera_model_or_pose`). Full suite: 364 tests,
OK (skipped=2). Read-only throughout — no device writes.

Next: with IR_L/IR_R intrinsics + distortion + the 67.8 mm baseline + relative
pose in hand, an IR-IR stereo depth path is now buildable offline from the
captured calibration; decide whether to pursue it against the laser-plane path.

## Stereo reconstruction module (2026-11-27)

**Done:** `tools/pika_stereo.py` — a complete stereo reconstruction pipeline:
- `StereoCalibration` container with `from_param_store()` and JSON round-trip
- Bouguet rectification (`stereo_rectify_rotations`, `build_rectify_map`)
- Block-matching disparity with uniqueness and left-right consistency checks
- Triangulation to metric depth/XYZ (float32 mm)
- Structured-light helpers (`pattern_contribution`, `disparity_range_for_depth`,
  `depth_from_known_disparity`)
- CLI: `--export-cal` dumps calibration JSON from a param-store pcapng
- **Cross-validated against OpenCV 5.0**: rectification rotations match to 1e-9,
  map values match to 2e-3 (same test as `tests/test_stereo_rig.cpp`)
- Integration test validates against the `laser-param-store.pcapng` fixture
- 14 tests in `TestPikaStereo`; full suite: 378 tests, OK (skipped=2)

**Key finding:** The Pika uses **structured light**, not passive stereo. The
two buffers per frame period are ambient (mean 18.5, max 38) and pattern-lit
(mean 26.2, max 255, 43k bright pixels). The 67.8 mm baseline is
projector-to-camera. The param store's "IR_R" is the projector model. The
second streaming interface (IF3) is the colour camera (YUY2/NV21/MJPEG), not
a second IR camera. Properties 4045-4047 (DUAL_CAMERA_PARAMS) are refused.

**Blocker for dense stereo:** The Pika exposes only one greyscale IR camera
via V4L2 (IF1, the "De" node). A second IR view is not accessible in the
current firmware. The "Factory Calibration" work mode might enable both
cameras (untested — needs device on bench).

**What works now:** The stereo geometry is correct and validated. For the
Pika's speckle mode, the same triangulation formula applies (Z = fx*B/d) but
disparity comes from pattern matching (camera vs known projector pattern),
not from matching two camera images. The projected pattern is stored in the
device firmware and not yet extracted.

**Next steps:**
1. Test "Factory Calibration" mode on the bench — does it expose both IR cameras?
2. If yes: capture stereo pairs, validate rectification on real data
3. If no: extract the projected speckle pattern from firmware, build a
   structured-light matcher that feeds disparity into `triangulate()`
4. Integrate into `pika_preview.py` as an alternative to the laser-line path

## Speckle pattern analysis (2026-11-27)

The projected pattern in `captures/m2-acceptance/speckle-1/` is a **fixed
random speckle** (laser + DOE, not a DLP/LCD structured light projector):

- 12 ambient / 12 pattern-lit frame pairs, perfectly alternating
- Pattern contribution: 26k bright pixels (>50) out of 1.2M (2.1% coverage)
- **Correlation between consecutive pattern frames: 0.9985** (all 66 pairs)
- **Bright pixel overlap: 97.8%** — the pattern is identical every frame
- Autocorrelation decays smoothly (0.94→0.50 at lag 5, 0.34 at lag 20) —
  no periodicity, confirming random speckle rather than phase-shift or Gray code
- FFT shows no dominant spatial frequency — the pattern is broadband random

This means the Pika's depth pipeline works as follows:
1. A fixed DOE projects the same random speckle pattern every frame
2. The IR camera sees the speckle deformed by the scene surface
3. The firmware matches observed speckle to the **known projector pattern**
4. Camera-to-projector correspondence gives disparity → triangulation

**What we have:** the pattern as seen by the camera (the contribution image),
the projector intrinsics (fx=1499, cx=640, cy=480 from param store "IR_R"),
and the camera-projector extrinsics (R, T with 67.8 mm baseline).

**What we lack:** the projector's reference pattern — what the DOE projects
at a known reference plane. Without this, we cannot establish the
camera-pixel → projector-pixel correspondence needed for triangulation.

**Paths to the reference pattern:**
- "Factory Calibration" mode likely captures this (project onto known target)
- Firmware extraction: the DOE pattern might be stored in the firmware image
- Self-calibration: project onto a flat surface at known distance, compute
  the mapping from observed speckle positions to expected projector positions

## Output helpers (2026-11-27)

Added `save_depth_png()` (16-bit grayscale PNG, closer=brighter) and
`save_point_cloud_ply()` (ASCII PLY with optional RGB and confidence
filtering) to `tools/pika_stereo.py`. These make the module immediately
useful when depth data becomes available. 2 new tests. Full suite: 381
tests, OK (skipped=2).

## Structured-light self-calibration (2026-11-27)

Added two functions that close the loop for structured-light depth without
needing the firmware's stored projector pattern:

- **`pattern_reference_from_plane(capture_dir, cal, z_ref_mm)`** — takes a
  speckle-mode capture of a flat surface at known distance, extracts the
  pattern contribution, and computes the camera-pixel → projector-pixel
  mapping using the known extrinsics (R, T). Returns lookup tables.

- **`depth_from_pattern_reference(pattern_observed, reference, cal)`** —
  matches observed speckle spots to the reference mapping (vectorized 2D
  lookup table), computes disparity per spot, and triangulates depth.
  115x faster than grid-based approach (0.012s for 24k points).

**One-command bench workflow:**
```
python3 tools/pika_stereo.py --self-calibrate REF_DIR SCENE_DIR \
    --pcapng tests/fixtures/pika/laser-param-store.pcapng \
    --z-ref 200 --out depth.npy --save-ply --ply-out cloud.ply
```
Outputs: depth.npy, depth.png (16-bit visualization), cloud.ply (binary LE).

**CLI modes:** `--export-cal`, `--pattern-analysis`, `--depth-npy`,
`--save-ply`, `--self-calibrate`.

**PLY format:** binary little-endian (faster write, smaller file, compatible
with Rust engine's interchange module).

2 new synthetic tests validate the geometry (disparity = fx*B/Z recovered
to within 10 mm at 500 mm reference). Full suite: **383 tests, OK (skipped=2)**.

---

## Live-reconstruction UI state machine — fixed (2026-11-27)

The live view could show a cloud and a "Nothing reconstructed: no reason given"
warning at the same time, and a point count that contradicted both. Cause:
`_on_live_reconstructed` in `gui_python/app.py` was asymmetric — an empty result
raised the warning but left the previous cloud up, and a successful result drew a
cloud but never took the earlier warning down. The banner, the point count and the
geometry on screen now all describe the same result: an empty result clears the
cloud (`clear_cloud`, `Points: 0`) as well as raising the reason; a cloud replaces
whatever warning an earlier empty result left, carrying the preview's own scale
caveat in its place.

The "two thin columns" the user saw is **near-edge rejection, not a coordinate or
rendering bug**. Probed on `captures/m4` (placements 150/200/250/300 mm,
`supported_range_mm = [180, 320]`): at 200/250/300 mm the scene reconstructs to a
filled ~7-line patch (~230 pts/line) with depth matching the tape to ~1–2 mm; at
150 mm every position is rejected `out-of-range` (below the 180 mm floor). A thin
patch is the sliver that inverts inside the range, not a wrong coordinate. Geometry
and line identity are therefore correct; the range was not widened to fake points.

Closed the one diagnostic gap the range message could not explain: when **nothing
was traced at all** (`points=[]` and `rejected=[]`), `pika_depth.reconstruct` now
says "no laser line was traced … is the projector on, aimed, bright enough?"
instead of falling through to "no reason given". And a thin-but-nonempty cloud now
appends "N positions fell outside the calibrated range: move the target back…" to
the live status line when out-of-range rejections outnumber survivors.

Verified end-to-end: the live app shows a cloud with only the scale caveat and no
contradiction; the 150 mm capture comes back `no-points` with the actionable range
message (1397 out-of-range, 31 row-untraced), not "no reason given".

Tests: `PikaLiveReconstructionTests` (4) in `gui_python/tests/test_app.py` —
empty→success clears the warning, success→empty clears the cloud, a stopped-stream
result is dropped, a thin cloud reports its rejections; the first two fail against
the old handler. `PikaDepthTests.test_a_scene_with_nothing_traced_says_so_rather_than_no_reason`
in `tests/test_python_tools.py`. Suites: **test_app 205 OK**, **test_python_tools
385 OK (skipped=2)**.

## 2026-11-27 — position-based line identity, validated on a live curved object

Committed `6b41adc` ("reconstruct: position-based line identity replaces rank").
A traced identity was the line's rank across the frame, which names one physical
line only while the same set of lines stays visible; a curved or partly-occluded
object drops lines and shifts every rank after them, so rank-N named a different
physical line and its position inverted through the wrong fit. `reconstruct` now
matches each traced line to a calibration line by position (`match_tracks_to_lines`),
falling back to rank only when no position interpretation is in range. Mirrored in
the Rust `pika_calibration::reconstruct` for parity, with a test that drops a line
and shifts the ranks. The GUI status line reports "Matched N of M lines by
position/rank". Also fixed a float-in-`range()` crash in `pika_look.paint_tracks`
that blocked rendering traced pictures of curved lines.

Validated on a live curved object in front of the scanner (`/tmp/curved`, laser
line-mode-0, exposure 1000 — the m4 calibration's own settings, so the signature
matches): the recovered tracks were matched to calibration lines **by position,
not rank** (`matching: {by_position: true}`), exactly the behavior the change is
for.

### Tracer limitation found (NOT fixed — span floor is the wrong lever)

The reconstruction on the curved object is poor because the **tracer**, not the
matcher, recovers only part of each line. Diagnosis on `/tmp/curved`:

- The lines are reliably near-vertical only in rows ~448–863 (~0.43 of the frame).
  Above that they bend toward horizontal, and the band-max profile
  (`work[start:stop,:].max(axis=0)`) smears a near-horizontal curve into a wide
  plateau, so `line_centers` finds no localized peak — the line is **not detected
  at all** in the upper region, not merely mis-joined.
- Lowering `TRACE_MIN_SPAN` from 0.5 to 0.33 recovers all 7 lines on the curved
  object (stable window 0.30–0.35) and leaves every flat m4 capture unchanged
  (flat lines span ~1.0). **But it is not a safe global change**: it breaks the
  guard `test_a_steeply_slanted_line_stays_one_line`, whose second assertion
  (`max_jump=12` → 0 tracks) relies on the 0.5 floor to reject the sub-0.5
  fragments the old narrow-jump join produces. More fundamentally, **span is the
  wrong discriminator**: in that synthetic slanted frame the fragments span
  0.45–0.85 while the real (heavily-smeared) lines span only 0.05–0.13. A span
  floor trades one failure for another. Reverted; `TRACE_MIN_SPAN` stays 0.5.

The proper fix is upstream of the span floor: detect the line where it bends,
e.g. trace along a curved path (predict position from a local tangent / quadratic
rather than a per-band linear slope) or use a 2-D ridge detector instead of
per-band 1-D peaks. That is a substantial change to `pika_scene.trace_lines` and
its band-max profile, deliberately left as follow-up work.


## 2026-11-27 — tracer/decoder improvement plan (ACT)

Approved plan: make the pipeline tolerant of shape/distance by design. Order:
(1) replay diagnostics + regression fixtures; (2) 2-D ridge detection + fragment
tracing (keep old tracer for comparison); (3) multi-hypothesis identity decoding
(explicit ambiguity, no trusted rank fallback); (4) wider calibration + known-shape
validation; (5) Rust parity + perf.

Root cause of distance/shape sensitivity (confirmed by reading the code):
- `trace_lines` models each line as across(along) (one column per row) and
  collapses each band with `work[start:stop,:].max(axis=0)`. A line that bends
  toward horizontal sweeps many columns inside one band -> plateau -> `line_centers`
  finds no peak -> line undetected there. This is representational, not a tuning gap.
- `match_tracks_to_lines` assumes a single shared offset (B/d) across all lines;
  an object with different depths per line violates it. `reconstruct` falls back to
  rank identity when position matching is incomplete -> wrong identities can be
  silently trusted.
- Calibration fit uses only 200/300 mm; lateral scale flagged provisional.

### Increment A (DONE): 2-D Hessian ridge detector primitive
`ridge_points()` in tools/pika_scene.py — pure-numpy (no scipy/cv2). Gaussian
derivatives -> 2x2 Hessian -> dominant eigenvector = line normal; subpixel center
by Newton step along the normal; strength = |dominant eigenvalue|; non-maximum
suppression along the normal. Orientation-agnostic, so it localizes a line where
the band-max profile cannot. Tests in PikaSceneTests: straight line at several
angles localized to sub-pixel; a curved line detected along its whole length
where the band-max profile finds nothing in the flat top.

### Increment B (DONE): link ridges into curve fragments
`link_ridges()` chains ridge points by growing from the strongest point outward,
each next point the nearest unclaimed one within radius that continues the
chain's running direction and whose tangent agrees. Direction-based growth (not
nearest-neighbour) is what bridges speckle gaps; the tangent test refuses to turn
onto a crossing line. Tests: one curve -> one chain; two parallel verticals and
two horizontals -> two chains each (the band tracer cannot follow horizontals).

### Increment C (DONE): trace_curves() emits tracks in trace_lines' form
Ridge+chain counterpart of trace_lines returning the same track-dict shape, so a
caller can A/B the two. Keeps a curve by arc length, not along-span. Width along
the line's normal. Test: a quarter-circle line (vertical top, horizontal bottom)
is covered 100% by trace_curves vs 74% by trace_lines.

### REAL-DATA FINDING (curved capture /tmp/curved) — production NOT changed
On the real curved capture the ridge detector is fine (strengths p50~12, plenty
of points) but the lines are laser-speckle: the ridge is interrupted along each
line, so chains fragment. Sweeping sigma/radius/align, the longest chain reaches
a full line (~460px) only at sigma=2.0/radius=40 and only for ONE of the three
lines; the others stay ~250-300px fragments. The band tracer wins on speckle
because it aggregates (row-max over a band) and predicts across gaps. So
trace_curves is an A/B alternative, NOT wired into summarize_patterns (that would
regress). Signal in this capture is only rows 421-959 (lower half); the upper
half has no projected signal at all.

### Increment D (DONE): follow_curves() — active-contour following
Chaining broke on speckle gaps. follow_curves() seeds from strong ridge points
and walks each line both ways: step along the running direction, search ACROSS
the line (along its normal) for the ridge, re-aim the direction at what was
found, tolerate a few empty steps (max_gap) so a speckle dropout is jumped.
trace_curves now builds from follow_curves, not link_ridges.

REAL A/B on /tmp/curved (mean pattern, thr 4.72, vertical axis):
- trace_lines (band): 3 tracks, cols ~471-497, 645-668, 679-761.
- trace_curves (follow): recovers 7 distinct line positions, cols ~125, 295,
  384, 476, 568, 655, 746 - i.e. it finds lines the band tracer misses entirely.
  Caveat: 15 tracks for 7 lines, so some lines are followed more than once from
  off-centre seeds; a merge/dedup pass over overlapping curves is future work.
Still NOT wired into summarize_patterns: the duplication and the un-proven
triangulation hand-off mean switching it in now would regress. It is a tested,
tunable A/B alternative. Tests: follow bridges a speckle dropout that chaining
leaves in two; quarter-circle coverage 1.00 (follow) vs 0.74 (band).

### Increment E (DONE): merge overlapping follows into one curve per line
_merge_overlapping(): two follows are the same line when they share a spot and
run the same way there; the merge is the union of their points, thinned and
ordered along the line. follow_curves now returns merged curves. On /tmp/curved
this collapses the 15 overlapping follows to 7 clean curves, one per line
(cols ~126, 295, 384, 476, 560, 654, 748) - 7 lines against the band tracer's 3.
Test: two overlapping follows merge to one, a far line stays separate.

### Increment F (DONE): follow output proven through triangulation (the gate)
The gate before any production switch: are trace_curves' tracks not just visually
plausible but triangulation-usable? Run on the m4 ground-truth sweep (flat target
at 200/250/300 mm, 250 held out, 10 mm tolerance fixed beforehand), through the
real `summarize_patterns` pipeline (control subtraction, auto threshold), with a
new `tracer` switch (`summarize_patterns`/`analyze`/`--tracer {lines,curves}`):

- band (trace_lines): all 5 captures trace 7 lines -> calibration **validated**,
  holdout 250 mm recovered to rms 3.17 mm, max per-line median error 4.54 mm
  (reproduces the production 4.52 mm claim).
- curves (trace_curves): **validated**, holdout rms 3.18 mm, max per-line median
  error 4.70 mm, with ~2x the depth points (3103 vs 1577) because the follow
  samples the ridge denser along the curve than the band's row step.

The one fix the gate required: `FOLLOW_SEED_STRENGTH` 6.0 -> 4.0. At 6.0 the
follow drops two of seven lines on the dimmest distance (300 mm, pattern peaks
42-50 but ridge strength just under 6) while the repeat of the same placement
keeps all seven - an inconsistency that trips the identity guard and refuses the
calibration. 4.0 recovers all seven on every m4 repeat and adds nothing spurious
on /tmp/curved (still 7 curves, same positions).

Note on /tmp/curved itself: it is a different object/pose than the m4 flat
targets, so pushing its tracks through the m4 calibration is a plausibility check,
not a proof - the extra edge lines the follow finds there invert out-of-range
against a calibration fitted on a different pose. The proof is the m4 A/B above.

Test: `test_the_curve_tracer_output_reconstructs_a_known_distance` renders the
model scene (cubic-curved lines) at 200/300/250, traces with trace_curves, and
asserts the calibration validates and the 250 mm holdout reconstructs within
tolerance. Suite: 396 green (was 395).

### Next increments
- G: multi-hypothesis identity decoding; remove trusted rank fallback.
- H: calibration coverage + known-shape validation; Rust parity.
- Optionally wire trace_curves into summarize_patterns as default (the flag and
  the A/B are in place; the gate passed), with A/B comparison in production output.





## 2026-12-03 — Increment G: position decoding replaces the rank guard (plan step 4)

`decode_line_identities()` in `tools/pika_depth.py`. A sweep whose captures
lose a line is no longer refused outright: the captures that see the full line
set are fitted provisionally by rank, and every partial capture is matched onto
those provisional lines **by position at its own known distance** — a small
order-preserving dynamic program (`_assign_tracks_to_lines`) that only allows a
match within half the narrowest line spacing, so a line that moved up a rank
cannot land on a neighbouring physical line. When no tape distance is known the
older global-offset walk still runs, and the refusal survives where it should:
if the *widest* captures disagree on which lines they saw there is no
provisional set to decode against, and the fit says so.

`reconstruct` no longer falls back to the tracer's rank when position matching
leaves a line unplaced. Rank is used only when the scene's identities are
exactly the calibration's — the one case where rank names physical lines
without decoding — and otherwise every point is refused with a named reason.
This removes the last path where a shifted rank could be *silently trusted*,
which is what the increment existed for. Mirrored in
`engine_rust/src/pika_calibration.rs` (`assign_tracks_to_lines`, the rank rule
in `reconstruct`) for parity.

**Run against the real captures, not just fixtures.** The eight-capture m4
sweep — the one containing `flat-150mm-r2`, whose six traced lines where the
rest trace seven made the old guard refuse the whole sweep and withdraw the
3.17 mm claim — now fits. New artifact `captures/m4/depth_calibration_decoded.json`
(+ report), hashes in `captures/README.md`; the two older artifacts were left
byte-identical (hashes re-checked against the README before writing). Observed:
status `validated`, worst held-out 250 mm line median **4.36 mm** at both
placements (against 4.52/4.54 mm for the six-capture identity-consistent
subset — expected, since decoding adds 2849 samples at 150 mm), 99.7% of both
held-out captures' points inside the 10 mm. The six-capture reproduction still
gives exactly the documented 4.54 mm, so decoding did not move the old answer;
it admitted captures the old guard threw away.

What is still open behind this: decoding a *scene* (not a sweep) at an unknown
distance still rests on the global-offset walk, and its ambiguity is refused
rather than multi-hypothesised — a curved object at an untaped distance can
come back "no line can be trusted" where a second interpretation existed.
Shaped-target proof (plan step 5) is a capture that does not exist yet.

Tests: `PikaDepthTests.test_a_sweep_whose_captures_lose_a_line_is_decoded_not_refused`
(the bench defect, now fitted), `...test_a_sweep_whose_full_captures_disagree_on_their_lines_is_refused`
(the ambiguous case still refused). Suites: **test_python_tools 397 green
(skipped=2)**, `cargo test --release` all green (157+4+2), and the m4
reproductions above run by hand, not inside a test.

## 2026-12-03 — BENCH-06: the cable-pull case gets its procedure and driver

Plan step 3's bench case ("pull the cable mid-stream", milestone 2's last open
case) had no procedure and no script. Per the standing rule — no bench test
runs without a written, script-driven procedure — this entry is the prep, and
nothing in it is a bench result: the pull has still not happened.

Written:

- `docs/PIKA_BENCH_PROTOCOL.md` **BENCH-06** — purpose, equipment, six numbered
  steps, and the criterion fixed before any pull: C1 the session log ends
  `device-gone` with no `Traceback`; C2 the post-replug audit reads every gate
  and every gate is 0 (unreadable is a failure, never an absence); C3 the
  driver exits 0. A session that finishes `status: ok` means nobody pulled —
  inconclusive, repeated, not a pass. The caveat is pre-declared: the audit
  speaks to the unit only after re-enumeration, so the seconds between pull
  and replug are outside what this can measure.
- `tools/pika_cable_pull.py` — the operator harness. Pre-audit (GET-only,
  reuses `pika_state.audit`), a lit laser session run as a `pika_session.py`
  subprocess so its exit path and log are evidence rather than in-process
  memory, a `>>> PULL THE CABLE NOW <<<` prompt keyed to the session's own
  stream-open marker (so the pull lands mid-stream with gates lit), a
  reconnect loop that waits for the node *and* the late udev ACL (the
  measured re-enumeration behaviour from RE_NOTES), the post-replug audit, and
  a verdict written to `pull_record.json` with timings. The driver itself never
  writes to the unit.
- The BENCH-06 sheet in `docs/PIKA_BENCH_RESULTS_TEMPLATE.md` — attempt log
  (failed attempts included), timings, the nine gates, the C1-C3 check, and
  the human-observations table.

Tests: `PikaCablePullTests` (9) pin `decide` on every branch — dark replug
qualifies, lit replug does not, an unreadable gate is never counted as off, a
crash on the pull is *not qualified* (the milestone-2 defect class), a session
that saw no pull is inconclusive — plus `classify_session_exit` reading the
status/Traceback out of the log text, and the reconnect loop retrying ENODEV
and EACCES the way the bench actually behaves. Suite: test_python_tools 406
green (skipped=2).

Next is the two-person run itself; until it prints QUALIFIED, milestone 2
keeps its "except the unplug case" asterisk.

## 2026-12-03 — float-millimetre audit of the live depth path (milestone 5 gate, closed)

The gate this file has warned about for weeks — "the whole-millimetre
truncation is confined to the engine's u16 depth buffers, and that audit has
not been done" — is now done, by walking every crossing where a metric depth
changes representation on the live path, and probing the one boundary where
the behaviour was not visible from the source alone.

**Observed, crossing by crossing:**

1. `hw_cpp/PikaSensor.cpp` / the POP4 sensor path: depth **arrives from the
   device as u16 millimetres**. The metric source is already integer-mm; no
   truncation happens on our side that the device did not do first.
2. `hw_cpp/MockDepthSensor.cpp:176`: float z crosses with
   `static_cast<uint16_t>(std::lround(z))` — rounds, does not truncate.
3. `engine_rust/src/mesh.rs` and `processing.rs` `round() as u16` sites: both
   inside `mod tests` (a synthetic ball/grid fixture). No production site.
4. `engine_rust/src/fusion.rs`: `keep_view`/TSDF consume `Vec<u16>` by design.
   With (1) that loses nothing beyond the device's own quantisation today.
5. `gui_python`: the gauge/coverage read `frame.depth_mm` (display); the Pika
   live-preview cloud is float32 points end to end — **today's Pika
   reconstruction never crosses a u16 buffer**, confirming the earlier
   `sparse_depth.csv 245.7737` / float-PLY finding.
6. `engine_rust/src/lib.rs` `Fusion.add(depth_mm=...)` — **the defect the
   audit found.** The argument was declared
   `PyArrayLike2<u16, AllowTypeChange>`, and probing the real built module
   showed it *accepting* float64 and int64 arrays and casting them
   elementwise: `-1.0` was accepted with only a numpy `RuntimeWarning`
   (invalid-value cast), i.e. a depth of -1 mm could be kept as a fusion view
   at ~65535 mm — a silent sign-wrapped truncation at the Python→Rust
   boundary, the exact class the audit was for.

**Fixed:** `depth_mm` is now `PyArrayLike2<'py, u16>` (numpy's `TypeMustMatch`
default). Re-probed after the change: u16 accepted, float64/int64 refused
with `TypeError: type mismatch from=float64, to=uint16`. The two call sites
(`app.py`, GUI tests) already pass `np.uint16`, so nothing legitimate moved.
`points`/`colors`/`normals` keep `AllowTypeChange` — they carry shape and
colour, not a millimetre measurement. Pinned by
`FusionDepthBindingAuditTests` (2), which exercises the real module and skips
where it is not installed.

**Consequence for milestones 6/9:** when Pika float-millimetre depth enters
fusion for real, this boundary now *refuses* floats rather than silently
swallowing them — the interface is where the float-millimetre design decision
will have to be made explicitly, and it can no longer be made by accident.

Suites re-run after the change: test_python_tools 406 (system python3; +2
skipped where the module is absent, the 2 audit tests run under `.venv`),
`cargo test --release` green, GUI 293 run 0 failed.

## 2026-12-03 — Rust mirror of the curve tracer (plan step 6, Rust half)

`engine_rust/src/pika_tracer.rs` mirrors `pika_scene.trace_curves`: Steger
ridge detection (Gaussian-Hessian, dominant eigenpair, sub-pixel Newton
step, thinning along the normal), the active follower that re-detects the
ridge at every step, and the merge of overlapping follows — with the
numpy conventions that make parity testable carried over deliberately
(`np.convolve(...,'valid')` on edge-replicated data, `np.rint`'s
half-to-even, stable sorts on ties, numpy's even-count median). The
bench-derived tuning constants are pinned in the mirror with the
measurements that set them (seed strength 4.0 from the m4 seven-line
recovery, not a guess).

Exposed to Python as `pika_trace_curves(pattern, min_signal=, axis=,
min_length=)` returning `(tracks, axis)` with the same track dict keys
the tools emit — so the step-7 tracer-switch decision can be made against
either implementation, and the Rust engine can trace without a Python
round trip when the native backend (milestone 6) arrives.

Verified, not assumed:
- Rust tests (4): straight-line localization at three slopes (mean error
  < 0.5 px), the quarter-circle fixture at coverage ≥ 0.9 through the
  bend, two seeds on one stroke merging to one track, ids following mid
  order. All passed on first run of the mirror.
- Python↔Rust parity (3, `CurveTracerRustParityTests`, skipped where the
  module is absent): on the same synthetic frames both return the same
  track count, axis, ids, and fields in the units the consumers read —
  mid within 0.5 px, arc within 3 px, slope/residual/width/peak within
  0.2. Green first run.
- The *contract* is the parity, not the bit pattern: the consumers are
  identity decoding and triangulation, which read the numbers.

Not in this step: widening the calibration fit's distance coverage —
that needs bench captures at more distances and is gated on the BENCH
runs like the rest of step 5's shape work.

Suites: venv `test_python_tools` 411 (parity +3), system python3 406
(4 skipped without the module), `cargo test --release` 161 (+4), `ctest`
2/2, GUI 293 run 0 failed.

## 2026-12-03 — Milestone 11a: Pika pipeline cost profile (no GPU)

`tools/pika_gpu_profile.py` drives the production call paths on saved
bench captures and writes `artifacts/pika_gpu_profile.json`. Run on this
laptop (Snapdragon X Elite, 12 Oryon cores) against
`captures/m4/flat-250mm` + its control, the decoded calibration, repeat
5, min/median close enough to be stable (numbers below are medians).

| Stage | Cost | Per frame |
| --- | --- | --- |
| `load_recording` | 5.7 ms once | — |
| `observations` (frame grouping) | 4.3 ms | — |
| `pattern_difference` ×16 obs | 11.6 ms | 0.7 ms |
| `summarize_patterns` trace=False | 604 ms | 37.7 ms |
| band tracing (derived: lines−no-trace) | 59 ms | 3.7 ms |
| curve tracing in Python (derived: curves−no-trace) | 1.40 s | 87 ms |
| curve tracing in Rust (`pika_trace_curves`) | — | 122 ms |
| `pika_depth.reconstruct` | 2.9 ms | — |
| `Fusion.add` (640×480 mock proxy) | 0.32 s per add | — |

Hotspots inside the no-trace summarize (cProfile, ~15 % profiler
overhead, share only): `centroid_rows` 46 % — 553k Python-level
`argmax` calls, overhead-bound, not compute-bound; `signal_level`
percentiles 20 %; `pattern_shape`/`_components` union-find 8 %.

**What this says about the GPU port order (revises 11c/11d):**

1. **Fusion TSDF is the live hot path** — 320 ms per add against a
   33 ms/frame budget at 30 fps, 3× worse than anything else. Port
   first among GPU candidates. (Proxy caveat: mock cloud, not a saved
   Pika cloud; still the only stage whose cost is an order of
   magnitude off, so the ordering is safe.)
2. **Curve tracing is next** — 87–122 ms/frame, 3–4× over budget. The
   ridge-detection stage (separable convolutions + per-pixel eigen)
   is the GPU-fit part; `follow_curves` is sequential search and
   stays on CPU.
3. **Triangulation is NOT worth porting** — 2.9 ms whole, as
   suspected.
4. **Two CPU fixes come before any GPU work for the summarize
   stage**: `centroid_rows` is numpy-call-per-row overhead — vectorize
   it (argmax over an axis, or Rust) and expect ~10×; and the Rust
   curve-tracer mirror is currently *slower* per frame than numpy
   (122 ms vs 87 ms — naive convolutions), which its first optimization
   pass should fix regardless of GPU plans.

Live budget context: 30 fps = 33 ms/frame total. Nothing in the
summarize stage (37.7 ms) or tracing or fusion fits; the difference
stage (0.7 ms) and reconstruction (2.9 ms) are irrelevant to GPU
questions.

## 2026-12-03 — Milestone 11b: the Vulkan compute seam, running on both devices

`engine_rust/src/compute.rs` is the layer every GPU workload plugs
into: loader discovery, device choice, host-visible persistently
mapped buffers, SPIR-V shader modules, one compute dispatch, one fence.
Deliberately boring — no suballocator, no async, one command buffer per
dispatch — because 11a says the work dominates, and if submission ever
shows up in a measurement the fix lands here behind that number.

**Deviation from the plan's build seam, on purpose.** The plan said
"GLSL→SPIR-V at build time when `glslangValidator`/`shaderc` is found,
otherwise committed `.spv` blobs". Neither tool exists on this machine,
and both routes (external tool, or blobs that can silently drift from
their sources) are worse than the one that was available: shaders are
authored in WGSL and compiled at build time by **naga** (30.0.2), a
ordinary build dependency in the lockfile. Nothing is optional about
the shader build, and nothing can drift. What stays optional is what
should be: the Vulkan loader at *run time* — ash dlopens
`libvulkan.so.1`, and a machine without one just gets
`vulkan_status() -> {"available": false, "reason": ...}`. No system
package changes were made.

Reported by the engine on this machine, measured not assumed:

```
{'available': True, 'device': 'Adreno X1-85', 'device_type': 'integrated_gpu',
 'selection': 'gpu', 'smoke_exact': True}
```

The seam's proof is `shaders/seam_smoke.wgsl`: exact i32 addition over
4096 words. Exactness is the point — the expected output is exact by
definition (WGSL i32 add wraps like Rust's `wrapping_add`), so a
mismatch can only be machinery, never shader arithmetic. It runs bit-
exact under **Turnip on the Adreno** and under **llvmpipe** (selection
`cpu`), asserted in three Rust tests. Device selection: default is
GPU-only so headless CI says "unavailable" rather than quietly
measuring llvmpipe; `ALL3DSCAN_VULKAN_DEVICE=gpu|cpu|any` overrides;
`ALL3DSCAN_VULKAN=0` refuses the whole layer, pinned by a Rust test and
two Python ones.

Known limits recorded with the code, not discovered later: buffers are
host-visible coherent and mapped for life (right for this iGPU and for
llvmpipe, wants a staging dance on a real discrete card — 11e
measures); one descriptor set allocation per dispatch; the seam has no
opinion yet about which workloads exist.

Tests now: Python 413 (skipped=2, +2 seam), Rust 164+4+2 (+3 seam),
ctest 2/2, GUI 293 (0 failed, 15 skipped).

## 2026-12-03 — 11c reality check before porting: Fusion.add has no TSDF

The plan called the first GPU workload "Fusion TSDF integration". The
code says otherwise, and the label was inherited from the POP 4-era
plan without being re-checked against the Pika's actual class.

`Fusion.add` (engine_rust/src/fusion.rs → C++ `FrameFusion::add`) is:

1. `voxelDownsample` of the frame on first contact; afterwards
   **`voxelDownsample` of the *entire accumulated model* on every
   single add** (`FrameFusion.cpp`: `model = voxelDownsample(model,
   ...)` — O(model size) per frame, by construction);
2. two point-to-plane ICP passes (coarse 35 mm, fine 8 mm) against a
   `PlaneIcpTarget` kd/hash structure, rebuilt every 4 merges;
3. an overlap/RMSE gate, then append + transform.

Measured on this laptop (640×480 mock, 301k points/frame, default
voxel): add #0 127 ms → add #5 355 ms as the model grew 282k → 981k
points; re-adding the same frame still costs 150–423 ms (full-model
re-downsample + registration run regardless). The growth of the per
-add cost with model size is the signature of (1), and it is an
algorithmic problem before it is a GPU problem: a live 30 fps scan
would pay it every frame and get worse every frame.

What a port of the downsample stage must preserve (from reading
`Registration.cpp:627`): key = floor(p/voxel) as int32 per axis;
`emplace` means the **first** input point per voxel wins; output
*order* comes from `unordered_map` iteration and is unspecified — the
parity contract is "same voxel set, same winner per voxel (input
order), output order free". Sort keys with indices, keep the minimum
index per key, is exactly first-wins and is GPU-sortable.

Decisions this forces on 11c, recorded before any code:
- the GPU candidate is the **downsample + registration** stage, not
  any TSDF; the plan's wording is corrected;
- a CPU-side incremental downsample (touch only new points' voxels)
  is licensed by these numbers and may retire the O(M)-per-frame
  term outright — it is the cheaper fix and must be A/B'd against the
  GPU port rather than assumed;
- 11c's parity oracle is `FrameFusion`'s own `voxelDownsample` on
  saved/mock clouds, in the "same set, same winner" terms above.

## 2026-12-03 — Language of record: Rust, not Python (policy + first fix)

Decision (owner directive): the Rust engine is the implementation of
record. Performance is evaluated in `engine_rust`/C++; Python is the
bench harness (capture, replay, measurement) and non-critical glue.
Python output is not the specification of Rust math - correctness of a
hot routine is against bench ground truth with consumer-unit tolerances.

Why it mattered immediately: `pika_tracer.rs` was written mirroring
numpy's *internal* conventions - per-element summation order matching
`np.convolve`, so LLVM could not vectorize (no f64 reassociation). The
stage bench (this session) showed the cost: of the Rust tracer's
131 ms/frame, the five convolutions were 128 ms; eigen+NMS 3 ms,
follow 5 ms. Meanwhile numpy's version - same math, same f64 - ran
87 ms because its inner loop is C. The mirror had pinned the wrong
thing as the contract.

Fix, licensed by the new rule: `convolve_axis` restructured to
accumulate per tap over contiguous lanes (identical per-element
arithmetic up to f64 summation order, ~1e-14 relative; parity tests
are stated in px and already tolerate 0.5 px). Measured on the same
real m4 frame (`stage_timings_on_a_saved_m4_frame`, --ignored):

| stage | before | after |
|---|---|---|
| conv ×5 | 128 ms | 31.8 ms |
| trace total | 131 ms | 51 ms |
| ridge points / curves / tracks | 6110 / 8 / 7 | 6110 / 8 / 7 |

(57.4 ms on the first rep - cache; 31.7-31.8 steady.) Decision-level
output on the real frame is unchanged. Tests: Rust 164+4+2 green,
Python 413 green (skipped=2) with the 3 Python↔Rust parity tests
passing under the new summation order.

## 2026-12-03 — Band tracer ported to Rust (the implementation of record)

The band path - `centroid_rows`, `measure_pattern`, `trace_lines` - now
exists in `engine_rust/src/pika_lines.rs`, exposed as
`pika_measure_pattern` and `pika_trace_lines`. Under the language-of-record
rule this is not a mirror kept honest by numpy; it is the implementation,
and `pika_scene.py` keeps the prototype whose bench behaviour the parity
tests pin. What the port had to reproduce is the *decisions*: which peaks
are lines (valley-walk prominence, shoulders merged), which band position
joins which track (drift prediction, the second-shoulder refusal), and
which rows are refused and why (empty, rival peak, clipped lit pixels) -
the cost structure underneath was rebuilt.

Two things the parity run caught, both worth recording:

- **Rounding mode.** Rust's `.round()` is half-away-from-zero; Python's
  `round()` is half-to-even. `int(round(predict))` centres the ±6 search
  window of `_row_position`, so a .5 prediction shifts the whole window a
  column and moves a row between found and refused. On the real capture
  it showed as ±1 jitter in the weak/ambiguous counts across most tracks.
  Fixed with `round_ties_even` at the three sites Python rounds.
- **A fixture lesson, not a port bug:** a synthetic straight line of
  constant brightness gives a perfectly flat band profile; the peak
  finder (identically in both implementations) declines to call a
  plateau that runs into the frame edge a line, because there is no
  valley beside it. The first slant test failed for that reason and the
  fixture, not the code, changed.

Parity, `BandTracerRustParityTests` (3 tests) on a real observation from
`captures/m4/flat-250mm` - 84 tracks, chosen because every constant in
the tracer was tuned on that bench:

| Quantity | Result |
| --- | --- |
| `measure_pattern`: center, window, columns, first/last column, saturated_columns | identical |
| `measure_pattern`: median_row, per-column profile rows | within 0.01 px |
| `trace_lines`: track count, ids, points | identical (84 tracks) |
| `trace_lines`: weak / ambiguous / clipped refusal counts | identical per track |
| `trace_lines`: refined rows | same along values, across within 0.01 px |

Timings on the same capture (mean of 3, per observation / per mean frame,
16 observations):

| Stage | Python | Rust | |
| --- | --- | --- | --- |
| `measure_pattern` | 4.8 ms/obs | 1.7 ms/obs | 2.8× |
| `trace_lines` (lit-guarded) | 30.8 ms | 6.0 ms | 5.1× |

The 11e "vectorize centroid_rows" item is thereby retired on the CPU side:
the row-argmax is one pass down contiguous rows in the Rust module, and
the numpy original is no longer a performance target. What remains of the
summarize stage in Python is the correlation/bookkeeping glue, which the
profile does not rank as hot.

Tests: Rust 170 passed + 2 ignored; Python 416 green (skipped=2); ctest
2/2. Unchanged and still true: no shaped-target capture exists, so the
step-7 tracer-switch decision still waits on the bench, and this port
changes no production default - it makes the Rust band tracer ready to
be that default when the decision is made.

## 2026-12-03 — Pipeline straightness: the boundary map and the rule

Rule (owner directive, in `CLAUDE.md`): Python and Rust must not
alternate inside one process. A phase - frames to points, points to
model - runs end to end in one language; handoffs happen only at phase
boundaries where the state lives. Promoting a Rust stage into the
running Python chain one stage at a time is the forbidden shape.

The map this was checked against, per process as it runs today:

| Process | Chain | Language path |
| --- | --- | --- |
| Bench capture (`pika_session.py`, `pika_capture.py`) | pyusb through `probe_pika_protocol`, writes `frames.raw` | all Python, straight |
| GUI sensor feed (`app.py` ScanWorker) | `engine.PikaSensor` / `Pop4Sensor` periods | all Rust, straight |
| Preview reconstruction (`pika_preview.preview_for_periods`, called at `app.py:604`) | `pattern_difference` → `summarize_patterns` → `pika_depth.reconstruct` → cloud | all Python, straight |
| Model (`FusionWorker`, `app.py:623`) | `engine.Fusion.add` / `.cloud` / `.surface` | all Rust, straight |
| Offline analysis (`pika_replay`, `pika_scene`, `pika_depth`, `pika_collect_distance`) | replay → summarize → fit → sweep | all Python, straight |
| GPU profiler (`pika_gpu_profile.py`) | crosses the boundary every stage, by design | exempt: it measures, it is not the process |

So no *stage* alternates today. What is true at session level is the
GUI scan: Rust (sensor) → Python (reconstruct) → Rust (fusion) - each
phase internally straight, the phase in the middle in the wrong
language per the implementation-of-record rule. That is the phase to
move, and the rule pins how: not by swapping `pika_measure_pattern` /
`pika_trace_curves` into `summarize_patterns` stage by stage (the
obvious next edit after the band-tracer port, and exactly the
forbidden shape - a copy at every crossing and the pipeline's
behaviour split across two languages), but by the whole reconstruct
phase landing in the engine as single-call entries - `pika_summarize`
(periods in, summary out) and `pika_reconstruct` (summary plus
calibration JSON in, points out) - tested against the prototype and
switched over in one step. Until that exists, the Python chain runs
whole as the prototype and the Rust stages sit in the engine tested
but unwired - which is where `pika_measure_pattern`, `pika_trace_lines`
and `pika_trace_curves` are.

Calibration *fitting* (`--fit`, cross-validation, holdout) stays Python:
it is bench harness, run once by a person, and its JSON is a pipeline
input, not a pipeline stage.

No code changed in this entry; plan.md step 7 was reworded to say
"phase switch, not stage swap" before anyone made the obvious wrong
edit.

## 2026-12-03 — Summarize phase as one Rust entry point (`pika_summarize`)

The scene measurement moved to the engine whole, as the straightness
rule requires (CLAUDE.md, 2026-12-03): one call in, one summary out, no
Python stage between the difference and the numbers.

**What landed.** `engine_rust/src/pika_summary.rs` (~780 lines): the
signal threshold from the scene's own p99 with clipped pixels excluded,
the axis decision on the mean pattern, per-observation line measurement
(on top of the already-ported `pika_lines`), the greedy closest-pair
line merge with per-column medians, the blob-vs-lines shape verdict
(connected pieces, covariance elongation, span fraction), the threshold
sweep, control correlation-before-subtract, tracing on the mean
pattern behind the max-lit clip guard, and each track's `repeat`
across observations. The pyo3 binding takes the **u8 lit and ambient
frames** — the difference itself is taken inside the engine, so the
bench harness hands over exactly what the sensor produced. The Python
`summarize_patterns` stays as the prototype and the harness view.

**The gate.** `SummarizeRustParityTests` (3) compares the two whole
summaries on the real `captures/m4/flat-250mm`, 16 observations: every
key both produce, floats within 1e-9, ints exact, None matched against
None — for the band tracer, the curve tracer, and with control
subtraction. The harness-only keys (`analyze`'s meta merge, the control
note's recording/observations/rejects fields) are not the engine's and
are not compared; the engine returns `control: None` exactly when no
control was given, because a reader branches on that.

**The parity gate earned its keep.** Two port bugs and one fixture
trap, none visible to the stage tests alone:

- The shape covariance's cross term was summed but never divided by
  n, so elongation came back 9074 where the prototype said 11.0. The
  unit fixtures were all axis-aligned — cross term exactly zero — so
  only the real capture could see it. A 3-px-thick diagonal unit test
  now covers the case (a *perfect* rank-1 staircase is a bad fixture:
  numpy's `eigh` and the closed form both hit the 1e-6 clamp there and
  agree at 41231; real lines have thickness).
- `track_repeat` transposes the opposite way from measurement: for
  horizontal lines a track's `along` is a *column* of the frame as it
  stands, so feeding it the measure-oriented frames scored 0
  observations out of 16. The Rust version gathers the row or column
  per axis instead of transposing — one line per observation per
  track, not a fresh 10 MB copy of the frame.
- Rounding mode again: `int(round(mid_along))` is half-to-even in
  Python; `round_ties_even` used there too.

**Measured** (16 observations of 1280×960, m4, best of 3):

| path | numpy prototype | Rust engine |
|---|---|---|
| summarize, band tracer | 520 ms | **305 ms** (1.7×) |
| summarize, curve tracer | 1907 ms | **349 ms** (5.5×) |

Splitting the Rust call: `trace=False` gives 296 ms, so tracing plus
repeats is ~14 ms and the remaining ~296 ms is bookkeeping — sixteen
full-frame sorts for the p99, the per-observation transposes and
copies, the four-sweep re-profiling. The obvious next CPU wins (a
selection instead of a full sort for p99; transposing once per
observation instead of per use) are **not taken**: this is the phase
landing, not its optimization, and nothing here is hot enough yet to
justify the risk. Recorded, not assumed.

**Tests.** Rust `cargo test --release`: 175 passed, 2 ignored (+5 new
unit tests). Python `tests/test_python_tools.py`: 419 OK (skipped=2,
+3 parity). ctest 2/2 (build-test had to be reconfigured — scratchpad
venv/Catch2 wipe, as CLAUDE.md warns). GUI
`unittest discover -s gui_python/tests`: 293, 0 failed, 15 skipped.

**What this does and does not do for step 7.** The reconstruct phase's
measurement half now exists in the engine. The phase still has not
switched: switching is one step, gated as step 7 says (step 5's
known-shape captures first), and the remaining half of the phase —
`pika_reconstruct`, identity decode and triangulation from summary
plus calibration JSON to points, with the decode currently living in
Python — has to be ported before there is a whole to switch. Nothing
in `pika_depth.py` or the GUI changed; the Python chain is still what
runs, and now provably agrees with an engine path that doesn't.

## 2026-12-03 — Reconstruct phase whole: `pika_reconstruct` (the phase entry point is complete)

The second half of the reconstruct phase moved the same day as the
first, completing what step 7 will switch in one step: the engine now
has one call that takes raw periods and a calibration and returns the
cloud, with no Python stage in between (CLAUDE.md, 2026-12-03).

**What landed.** `engine_rust/src/pika_reconstruct.rs`: calibration
parsing (the JSON `load_calibration` reads, with its no-`lines`
refusal), the polynomial shape/predict/`depth_at` with its four
rejection reasons, `supported_range` widened by `RANGE_SLACK`, the
settings gate that compares only what both sides report, the
order-preserving dynamic program when a tape distance is given, the
order-and-offset anchor walk when it is not, the rank fallback that
fires only when the scene's rank set is exactly the calibration's,
`to_xyz` with the axis handled, and every whole-scene refusal text
portated verbatim — an operator reads those. The pyo3 binding
`pika_reconstruct(lit, ambient, calibration, ...)` runs `pika_summary`
internally first, so the phase is one crossing; `calibration` is a
path or the parsed dict, and the parse lives in the engine either way.

**Fidelity details the prototype only reveals when ported:**

- The anchor walk returns its pairs in **sorted-by-across order**, not
  track order, and the point loop iterates those pairs. A port that
  zipped assignment with tracks pairs the Nth traced line with the
  Nth fit — for a shifted scene that is a wall of wrong points, the
  exact failure the decode exists to prevent. Caught while writing;
  the Rust pairs carry track indices.
- A DP failure is **not** retried with the anchor walk, and a partial
  anchor assignment is discarded, not kept — the whole-scene refuse is
  decided before any point exists.
- `matching['by_position']` reports what the **matcher** achieved,
  before the rank fallback replaced a partial answer.
- The anchor walk's median implied distance must sit inside the
  supported range, or that whole anchor is rejected: this is what
  turns a uniform one-rank shift from plausible into refused.

**Known divergences, both unreachable on real files, recorded:** a
calibration with no `sources` makes the prototype raise unpacking
`None`; the engine refuses through the matching path instead. Two
representatives with equal across and along make the prototype compare
dicts and TypeError; Rust keeps insertion order. No calibration or
scene on disk has either shape.

**The gate.** `ReconstructRustParityTests` (6) on the real
`captures/m4/flat-250mm` and `depth_calibration.json`: band and curves,
with and without the 250 mm tape — both whole outputs compared key for
key, integers and strings exact, millimetres within 1e-6 (nine orders
under the bench; the summarize gate already pins px to 1e-9, and depth
amplifies px by ~20). **1578 points, 1 refusal (`row-untraced`), 7/7
lines matched by position, identical between prototype and engine in
all four combinations** — including `x_mm/y_mm/z_mm`,
`within_row_support` and `distance_error_mm`. Two refusal tests compare
the problems lists character for character: an axis-mismatched
calibration and a calibration with no lines. The 1578/1 is today's
fresh summarize; the older 1568/2 in the notes came from a stored
`scene.json` written by an earlier summarize, and the fresh numbers
are what both implementations reproduce now.

**Rust unit tests** (5): each `depth_at` refusal names its kind; the
DP puts a two-line scene onto `line-1`/`line-2` despite ranks 0/1; the
anchor walk refuses the one-rank shift whose implied distance is out
of range; settings agree only on the shared read-back subset; and at
reconstruct level, a shifted rank is overruled by position where the
fit supports it, and unreadable settings refuse the whole scene with
the same first words.

**Measured** (m4, 16 observations, best of 3): the Python decode and
triangulation alone cost **2.9 ms** — triangulation stays where it is,
and 11a's "probably not worth a GPU dispatch" is now confirmed rather
than guessed. Whole phase through the engine: **306 ms** band
(vs Python summarize+decode 523 ms), **349 ms** curves (vs 1910 ms).

**Tests.** Rust `cargo test --release`: 180 passed, 2 ignored (+5).
Python `tests/test_python_tools.py`: 425 OK (skipped=2, +6 parity).
ctest 2/2. GUI 293, 0 failed, 15 skipped.

**What this does and does not do for step 7.** The engine side of the
switch is now complete: both halves exist behind two entry points and
each is parity-gated whole. The switch itself is still one step, still
gated on step 5's known-shape captures, still not taken. `pika_depth.py`
and the GUI are unchanged — the Python chain still runs in production,
and now provably agrees with an engine path that could replace all of
it.

## 2026-12-03 — The live Pika view switched to the engine phase

A bench try of the app said the live view crawled: at most 1 Hz, points
vanishing. Reading the loop back, the 1 Hz was `LIVE_RECON_GAP_S = 0.8`
plus a ~0.5 s numpy phase **holding the GIL** — the floor was set at
0.8 s precisely because the Python trace froze the capture thread
while it ran. That reason died with `pika_reconstruct`; the gate that
seemed to block the switch conflated two different switches.

**What the gate really separates.** Step 7 gated "the switch" on step
5's known-shape captures. Two things were folded in:

- the **tracer decision** (band vs curves as default) — genuinely
  needs known-shape captures, still gated, unchanged;
- the **implementation switch** (who computes the same decisions) —
  pinned not by new captures but by the whole-reconstruction parity
  that had already passed: same tracer, same thresholds, same decode,
  same refusal words. Waiting for step 5 to move *that* was my error,
  and the user paid for it in a slow preview.

**What changed.** `pika_preview.preview_for_periods` now makes one
`all3dscan_engine.pika_reconstruct` call — the phase whole in Rust —
instead of `pika_scene.summarize_patterns` + `pika_depth.reconstruct`;
it builds the scene's settings signature exactly as the prototype
does and maps the engine answer into the shape the window draws. The
pyo3 bindings for `pika_reconstruct` and `pika_summarize` run their
compute under `py.detach` (pyo3 0.30's name for releasing the GIL),
so frame delivery no longer queues behind a reconstruction — the
worker docstring's old worry about GIL starvation is now the
*reason* to use the engine, not against it. `LIVE_RECON_GAP_S` came
down 0.8 → 0.4 s, with the reason for the old floor recorded where it
was set. `tracer="curves"` is plumbed through the live path but **not
flipped**: that flag is step 5's decision, not this one.

**Measured.** Whole live call (numpy handoff + phase + cloud mapping +
plane fit) on the real m4 capture, 16 periods: **350 ms**, vs ~520 ms
of phase alone plus GIL-hold before. Expected cadence ~0.7 s per
result where the cycle was ~1.3 s. The 1 Hz itself was the floor, so
the honest claim is "the floor and the job both came down", not
"smooth".

**The gate.** The six existing `LiveReconstructionTests` now run the
engine path, and they are the right gate because they assert the
outcomes, not the plumbing: the target recovered at 250±1 mm from
live frames, flat to rms < 1 mm, three lines in three colours,
"Matched 7 of 7 lines by position" in the warning, settings-mismatch
refused, no-calibration and no-periods reported not raised. All pass.
Suites: GUI 293 OK (skipped=15), Python tools 425 OK (skipped=2),
cargo 180 passed / 2 ignored.

**What this does NOT fix.** "Points often vanish" is the refusal
policy, which is character-identical to before — a stale cloud under
a fresh refusal was removed on purpose. If the refusals are frequent
on the bench the cause is one of the refusal paths (settings drift,
no tape distance so the anchor walk, target outside the 200–300 mm
support), and it needs the banner text from a real run to pin which.
That stays open.

## 2026-12-03 — Live view tracer set to curves, by the bench operator

The step-5 gate on the **tracer decision** stays shut — no known-shape
capture has been measured yet. What changed is who decides for the
*live view*: the bench operator, on whose authority plan step 5's
qualification explicitly rests, asked to test curves on real objects.
`gui_python/app.py` now runs `LIVE_TRACER = "curves"`, with
`--pika-tracer lines` restoring the band tracer for point-for-point
A/B. The constant says in its own comment that this is an experiment
under a named owner, not a qualified default.

**Measured on the m4 flat capture** (16 periods, engine, best of 3):
band 322 ms / 1578 points, curves 368 ms / 3129 points — the
2×-points claim holds through the whole live path at ~14% cost. The
flat-ground truth numbers (2.17 mm median depth error) were taken with
band; the curve cloud's quality on flat ground is assumed from the
tracer's own flat gate, not re-measured here.

**What this experiment can settle, and what it cannot.** It can
establish, on curved real objects, whether curves keep lines where
band drops them — the failure the whole shape investigation started
from — and whether anything new refuses. It cannot qualify lateral
scale, and it does not close step 5: that needs the shaped target and
steel-rule numbers. If the operator's sessions show curves holding
bent lines with nothing newly refusing, that is strong evidence for
step 5's decision, gathered the way the plan says it would be — at
the bench — just out of the usual BENCH-script order, so say so
plainly in whatever writes the decision down.

## Bench session 2026-12-04: the live view switched to the engine, BENCH-01 run partial

Three things, one evening, one bench visit.

**The live Pika view now runs the engine's reconstruct phase**
(`b6ce63d`): `summarize_from_frames` became `grays_from_frames` +
`pika_reconstruct` with the GIL released during compute, so a preview client
keeping the GIL can no longer stall the camera thread. Points, refusals,
rejections and problems are computed once, in Rust, and shared with every
window. And `pika_preview.py`'s stale claim that "the Python and C++ paths
produce the same numbers" is gone; it says which one ran.

**Curves is the live tracer, on the operator's instruction** (`d9538ec`),
as a *live experiment* and not a qualified default: `DEFAULT_TRACER =
"curves"` in `pika_preview.py`, the preview header's tracer menu already
existed so the live mode can be switched and A/B'd against the band tracer at
will. This is step 7's implementation switch (gate already passed) plus the
operator's own call on the decision switch; step 5's known-shape captures
remain open, so the production default is still `lines`. What the operator
sees on real objects over the following days is the evidence step 5 lacks,
and it has no script driving it yet.

**BENCH-01, first run: partial, not scored.** New placement (card on the
table, rule read 200 mm, 1 mm graduations), clean captures under
`captures/m5-lateral/`, unit left dark and clean. Full run log at
BENCH-01 in `docs/PIKA_BENCH_PROTOCOL.md`; the parts that stand on their own:

- All 7 lines present at the new placement; the **neighbour-gap pixel
  fingerprint matched the fit's prediction** (smallest gap mid-pattern,
  largest before `line-6`) before any rule reading entered - identity decode
  held in a new pose.
- Scale-free and robust: **observed outer-line span 530.7 px at row 487 vs
  522-524 px predicted at any distance** - separations ~1.4% wider than the
  fit claims, stable across rows. Inside the 2% band; the systematic offset
  is not.
- **Unresolved, on the record**: triangulation puts the card at z = 193 mm
  on-axis (plane fit rms 0.79 mm) while the rule read 200 to the front face.
  A ~7 mm front-face-to-camera-plane offset would reconcile them and would
  be common mode in the m4 anchors - unmeasured, name recorded.
- **The run was not scored because the reading device failed, not the
  scanner**: two comb estimators of the rule's own graduations contradict
  each other (1 mm ticks 7.2-7.5 px, 10 mm marks 83-87 px; a true rule
  requires ratio exactly 10, observed 11.1-11.5). Card texture (~7 px
  striations) and rule speculars sit at tick frequency. The decision band
  needs 0.5 mm at 200 mm; this reading path delivers ~1.5 mm at best.
- Amended completion path recorded in the protocol: **two tape strips with
  edges exactly 50.0 mm apart** on the card at principal-row height; edges
  are sub-pixel measurable in ordinary laser frames, no optical tick reading.
  The operator ended the session before the gauge was set; the verdict stays
  open, milestone 5's lateral caveat stays unqualified.
- Device observations worth keeping: gate 6 ('flood' preset) is dark on this
  unit (gate 156 is the working weak fill); the line laser is effectively
  invisible to the eye here (lines at 255 in-sensor while the bench saw
  nothing) - illumination state is a sensor question, never an eye question;
  and `pika_session`'s exit-restore fights long manual steps, which is why
  the session used hold/clear helpers (`lit_hold.py`, `lit_off.py`,
  scratchpad).

Unresolved questions from this session, stated plainly: is `fx` right to
better than 2%? (open, pending the tape gauge); is the 7 mm reference-plane
offset real and constant? (open); does curves beat band on curved objects
in daily use? (open, unevidenced); does the line laser's eye-invisibility
matter for operator guidance in the README? (open, cheap to check).

## BENCH-01 dropped (2026-12-04, bench operator's decision)

The lateral-span audit is closed **without a verdict**. Three reading devices
failed on imaging physics, not on the scanner: the steel rule's graduations
cannot be read through this imaging chain (two comb estimators of the rule's
own ticks self-contradict); white and green tape are indistinguishable from
the card in IR (grey 16.0-16.2 everywhere, measured); marker ink showed no
band at any exposure and is in any case confounded by the tilted card's own
shadow under the only fill this unit has. The flush-paper-strip gauge remains
the designed path if anyone revisits.

What the aborted run banked, all of it measured and recorded in the BENCH-01
run log: 7 lines traced at a new ~200 mm placement; the neighbour-gap pixel
fingerprint matching the fit's prediction exactly (identity decode held);
observed outer-line separations **~1.4% wider in pixels than the fit
predicts, at any distance**; triangulation depth of the card at **193 mm
where the rule reads 200 mm to the front face**.

Unresolved by the drop, and it must be said plainly: **the lateral scale of
this calibration has never been audited.** `fx` could be right to 0.1% or off
by 5%; no measurement here can tell. Every XYZ output keeps the
"depth trusted, lateral provisional" caveat; the two numbers above (~1.4%
span offset, ~7 mm distance offset) are the closest this project came to an
answer and stay open. The bench operator chose to stop rather than keep
building gauges; that is recorded as a decision, not a deferral.

## 2026-12-04 — 11c measured on real Pika data: the Fusion stage is not hot, and there is nothing to port

The 11c plan (Vulkan downsample vs CPU incremental, A/B) was built on
11a's `Fusion.add` number — 320 ms per add. That number was measured on
the **640×480 mock** (`pika_gpu_profile.py` says so in its own note:
"proxy: no saved Pika cloud at this size yet"): ~300k points per frame.
A line-laser Pika frame does not produce 300k points. It produces
~1,500 — the m4 reconstructions are 1,461–1,583 points. The mock was
~150× the real workload, and the priority it set was an artifact.

Measured instead, in Rust, on the actual captures:
`cargo test --release --lib fusion -- --ignored --nocapture`
(`fusion::bench::add_timings_on_saved_m4_frames` — loads each m4 scene,
runs Rust summarize → Rust reconstruct → `Fusion::add` on the real
clouds, six frames added three times over):

- `Fusion::add`, all-in (C++ ICP, C++ model, Rust model, Rust
  `voxel_downsample_cloud`): **1.2–3.1 ms per add**, no growth curve
  across 18 adds (model settles at 1,267 voxels);
- `voxel_downsample_cloud` isolated at the size the model actually
  reached (2,534 input points): **0.13 ms median**;
- behaviour sanity held in passing: the two 250 mm frames merge at
  0.999–1.000 overlap / 0.61–0.65 mm rmse; 200 mm and 300 mm frames
  refuse to merge into a 250 mm model (overlap 0), which is the gate
  doing its job.

Consequence, stated as a decision not a deferral: **11c closes as a
measured null.** An incremental CPU downsample would optimize a 0.13 ms
stage; a Vulkan port of it is absurd on these sizes. `Fusion::add` also
runs once per observation period (about a second), not per 33 ms frame.
The O(model)-per-add term is real but its constant is tiny at Pika
point counts; it would only matter for models of order 10⁵ voxels,
which a line-laser scan does not build.

What this does *not* retire: the tracer (~50 ms/frame) and the ridge
convolutions (~32 ms/frame) are per-frame and were measured on real
frames. They are the GPU track's remaining candidates (11d), and the
f32 + scratch-arena CPU work still applies first.

The mock proxy stays in `pika_gpu_profile.py` — it is still the only
way to watch the O(model) term grow — but it now points at this bench
so nobody sets a priority from it again.

## 2026-12-04 — tracer CPU work: scratch arena, then f32 — 51 ms to 33 ms per frame

With 11c measured out (see above), the tracer is the live per-frame
cost. Two CPU increments, each gated on the real m4 frame:

1. **Scratch arena.** `ridge_points` allocated eleven 1.2M-element
   buffers per frame; they are now a thread-local arena resized in
   place. The convolution's first kernel tap seeds the accumulator
   instead of accumulating onto zeroed memory (`0.0 + x` is `x` bit for
   bit, so the f64 reference path is unchanged to the bit). First
   attempt *regressed* 3 ms: fresh mallocs are noalias to LLVM and the
   fused eigen loop vectorized; arena field accesses are not, and it
   stopped vectorizing. Fixed by taking the fused loop and the NMS
   pass as plain functions over slices (references carry noalias).
   Net 50.9 -> 48.6 ms.
2. **f32 working buffers.** The conv/eigen/NMS machinery is now
   generic over a private `Scalar` trait; the production path runs it
   in f32 (8-bit images; f64 stays as the reference path the stage
   bench exercises). Halving the conv's memory traffic is the whole
   win: ridge stage 41 -> 24 ms, **total 51 -> 33 ms per m4 frame**,
   with identical ridge point count (6110), curves (8) and tracks (7)
   on the real frame.

Parity: the python<->rust tracer parity tests state their tolerances
in consumer units (mid within 0.5 px, arc within 3 px, slope/residual/
width/peak within 0.2) - which is exactly the language that licenses
f32 arithmetic - and they pass, 416 python tests green. Rust 180
passed / 3 ignored. GUI 293 OK (skipped=15) against the rebuilt
extension. The Rust mirror is now ~3x faster than the Python
prototype it was validated against; the prototype stays the bench
harness, not the specification.

Remaining per-frame: conv x5 in f32 (~15 ms inside ridge), follow
5 ms, axis/rotate ~3 ms. The GPU candidate (11d) is these convolutions
plus eigen; the CPU number it must beat is now 24 ms, not 51.

## 2026-12-03 — BENCH-03 run: the 150 mm dropout did not reproduce, and the scene has faint companions

The dropout matrix ran end to end on the bench (`captures/bench03-dropout`,
full run log in the protocol's BENCH-03 section). Six cells at 150 mm -
baseline, exposure 2000, card +10 mm, 10 deg tilt, lamp off, 10 s settle -
and **every cell traced all seven lines**. The baseline itself did not
drop a line, so by the rule fixed before the run the verdict is
**finding**: the `flat-150mm-r2` defect is intermittent and none of the
six changes tested reproduces or clears it at this rig. BENCH-02's
150 mm placement is no longer blocked, with the caveat below.

The matrix also surfaced something it did not ask about, and reading
it honestly took four passes - which is the lesson, so the passes are
recorded. Pass one read a "faint companion beside every line" off
`cellA-traced.png`. Pass two noticed `difference.png` is min/max
stretched (`stretch_array` maps min..max to 0..255), so the picture's
mid-gray plateau **is zero** and a visually-50 % companion is not a
50 % companion. Pass three measured raw **frame means** and found
"twelve full-strength lines". Pass four measured **per frame** and
found the thing that is actually there:

**The projector multiplexes its fan into at least two groups and
alternates them between frames.** Group L is seven lines (columns
181-704), group R is five (782-1126). Each frame shows one group,
**clipped at 240** at exposure 1000, and essentially nothing of the
other; the alternation drifts against the capture stream (cell E:
L,R,L,R,...,L,L). "Twelve lines" was pass three mixing the two
phases by averaging - invalid arithmetic, and the scene summary's
per-observation 7-8 lines had it right all along. The m4 scenes
show group L only (60-100, unclipped) alternating with fully dark
frames: the R group was not lit in November at all, under a
byte-identical illumination request. Whether that is device state,
firmware, or something else is **unresolved** and is the biggest
question this session produced.

The operator's two bench answers pinned the rest: the target in both
sessions is a **wall filling the view** (no card involved), and
cells C/D were made by **moving the scanner** (up ~10 mm; tilt ~10
deg). What survived every pass: m4's seven lines sit at the same
angular positions as today's seven L lines (spacing 86.2 vs 87.2 px,
offsets -10 to -4 px with pose) - the calibration still names real
lines, all of group L. The ghosts are optical and an order of
magnitude weaker than a true line in the same frame (+5..+25 at
exposure 1000, +14..+46 at 2000, against 240). The `flat-150mm`
weak line at ~450 runs 39-42 against 60-100 in every L frame of m4 -
a real mid-slot dimming, not a detection fluke.

Consequences, stated carefully. Half of today's frames carry a
five-line group that has never been calibrated and never had an
identity, so any per-frame pipeline that assumes "the seven lines"
mis-identifies every R frame; and any pipeline that averages or
merges across frames without regard to phase mixes two different
projections - this session's own analysis did exactly that, twice.
The selection rule the operator set, and the one the evidence
supports: decide per frame, score candidates against the calibrated
angular grid of the projector (hardware intrinsics fitted to the
frame's alignment), classify by intensity (true lines hundreds of
levels and often clipped, ghosts a few tens), and group frames by
multiplex phase instead of summarising across them. Whether the
R group's sudden presence is benign for scanning is untested; the
dropout mechanism (dim mid-slot lines, phase boundaries) is now
concrete enough to design against.

Getting the matrix runnable took two tool fixes that say more than the
measurements do: `bench03` crashed on its first line (`--min-lines` was
declared only on `bench01`'s parser), and `audit_unit` fed the state
tool's stdout to `read_json`, which opens files - so the unit audit had
never once passed against a live unit for any subcommand. Both fixed
with tests at the command boundary (`04e376d`, `c8f3e8a`). The rule in
CLAUDE.md about testing at the layer the user operates caught this
third time in a row: a tool with 416 passing tests had never been
*invoked* as the bench invokes it.

## 2026-12-04 - fan-phase selection in the summarize phase; the Pika distance gauge gets fed

Two things landed together because the second depends on the first:
the summarize phase now knows the projector alternates fans, and the
live distance gauge now has something to read over a Pika.

**Fan-phase selection.** `pika_scene.py` gained `fan_fit` (best
evenly-spaced grid through one observation's centers, consecutive-steps
rule so a pitch-6 grid cannot thread seven split lines - measured on
cell A) and `classify_phases` (global pitch = median of the per-
observation fits; every line has a phase mod that pitch; phase clusters
name the fans; each line votes for its *nearest* phase, an observation
follows the majority of its votes). `summarize_patterns`/`analyze` keep
only the dominant fan's observations, filter each kept observation's
lines through its own grid (`on_fan` - how the cell-B ghost stays out),
and - the part the BENCH-03 post-mortem demanded - trace the mean of
the dominant fan only, never the mean across phases, which is a
twelve-line pattern no frame ever showed. The summary reports
`fan_phases`, `fan_dominant`, `fan_unclassified`.

Measured on the BENCH-03 cells: A splits 16/16 at pitch 87.54 with the
phases 4.2 and 79.9 - the two grids, exactly; C splits 15/17; E stays
one fan of 32 (its halves alternate on one grid, and the phase
histogram sees that without being told). Cell F is the known limit:
its two grids share a phase and differ ~1.7% in pitch (88.0 vs 86.5 -
a different wall distance), and single-pitch phase folding merges them
back into one group. That is no worse than summarising across phases
blindly, and it is stated rather than papered over; separating
same-phase grids is a model-selection problem (fit one grid, fit two,
compare) that nothing is asking for yet.

**The Rust side.** Rust is the implementation of record, so the whole
selector is ported into `pika_summary.rs` (`fan_fit`, circular phase
clustering, `classify_phases`, dominant-fan keep, per-observation
`on_fan` filter, the fan keys in `SceneSummary` and the Python
binding), and `summarize()` traces the dominant fan's mean exactly as
the prototype does. Three Rust unit tests mirror the Python ones; the
summarize/reconstruct parity gates on the real m4 capture now compare
the fan keys too, and the m4 scene agrees on both sides (one fan, no
unclassified).

**A parity finding worth keeping.** Three curve-tracer parity tests
were failing with ~1e-5 px errors and were *not* caused by this
change - stashing the working tree reproduces them at `593bec0`. They
broke when the f32 tracer hot path landed (`525f104`, ridge 41 to 24
ms): the summarize gate pinned every float at 1e-9 and the
reconstruct gate at 1e-6 mm, which are internals tolerances, not
consumer units, and f32 cannot honour them against an f64 prototype.
The comparators now pin what the tracer produces in the units the
tracer port was gated in - positions (along/mid/mid_along/drift/row/
column) within 0.5 px, slope and residual within 1e-6, triangulated
mm (across/x/y/z/depth/distance_error) within 1e-4 mm - and keep
1e-9/1e-6 everywhere the tracer does not reach. This is a tolerance
loosening and should be read as one; the loosened keys are still four
to five orders under bench resolution and a fan mis-selection would
move them by whole pixels and millimetres.

**Distance gauge over a Pika.** The gauge has always been fed a POP 4
depth image; a line scan has none. `DistanceGauge.set_distances` now
takes the flat list of reconstructed point distances plus the centre,
and `pika_preview` computes both off the engine's own cloud: histogram
from every point, marker from the median depth of the points whose
pixels fall in the middle fifth of the frame - the same two statistics
`center_distance_mm` takes off an image. The bands come from the
calibration itself (`gauge_bands`): Excellent over `fitted_range_mm`
(where the m4 placements actually stood, 200-300 mm), good out to
`supported_range_mm` (180-320), too-far past it - and the gauge's
tooltip says the whole caveat: these are the calibration's ranges, the
shape's one band below Excellent makes the supported-but-unfitted
180-200 stretch read as too-near, and the scanner's own usable range
is unmeasured until BENCH-02. Until a Pika cloud lands the gauge still
wears the POP 4 preset bands, and the tooltip says that too rather
than letting it read as a fact about this scanner.

Test baselines move: Python 431 (was 418), Rust 183 (was 180), GUI 236
(test_app + test_pika_preview), ctest 2/2. All four green.

## 2026-12-03 - BENCH-02 walked by the tool: validated, worst holdout 1.2 mm, error bar 0.2 mm

`captures/m5-sweep` is the distance sweep taken the way milestone 4
always said it should be: `pika_collect_distance.py` walked 150, 175,
200, 250, 300 mm with one repeat each, took every control, lit run and
measurement through its own subprocesses, and recorded the read-backs -
all ten identical. 250 mm held out, 10 mm tolerance fixed before the
run. Verdict **validated**: 14 of 14 held-out points came back as
distances, worst **1.2 mm** (m4's single draw was 4.52 mm), and this
time the error has a bar under it - the widest repeat pair is **0.2 mm**
(0.15 columns), so 1.2 mm is six times the bench's own spread rather
than a number with nothing to compare to. Every placement traced 7/7;
the inverse fits sit at 0.30-1.4 columns max residual against the
direct fit's 14.7-15.4.

Two deviations, both recorded in the protocol's run log, neither
quiet:

- **Exposure 300, not 1000.** e1000 was refused at 150 mm with 4.476%
  of the frame at the clip - 55,005 px where m4's capture of the same
  placement had 0. The BENCH-03 brightness change, now visible in a
  completely different measurement. Probes put the clip fraction at
  0.218% (e700) / 0.041% (e500) / 0.006% (e350); the operator chose
  300 and it carried every placement clean.
- **The tape readings were keyed, not read.** All ten came back exactly
  at the requested placement; the operator confirmed keying them. So
  every absolute claim from this sweep is "off the requested number",
  and the ~7 mm reference-plane ambiguity BENCH-01 walked into still
  rides inside the 1.2 mm unmeasured. The repeatability bars, residuals
  and the validation itself are arithmetic between captures and stand
  untouched. The 15 mm drift check exists exactly for this and never
  got the chance to fire.

The BENCH-03 defect did not reappear: 150 mm traced 7/7 in both
captures of the sweep. One artifact was written by the run -
`captures/m5-sweep/fit_report.txt` (exit 0) - and deliberately **no new
depth_calibration**: an artifact whose distances were keyed would launder
the caveat into the GUI's gauge bands. The sweep spans 150-300 mm where
m4 spanned 200-300, so a future sweep with genuinely read distances
extends the fitted range downward for free - that is the standing
invitation, and re-reading the tape at the existing placements is the
cheapest way to cash it.

## 2026-12-04 — Step 5 on a curved surface: the ball is lit, seen, and never reconstructed

The operator put a 40 mm ping-pong ball in front of the unit, nearest
point taped at 175 mm, room wall behind at ~330 mm. Unit audited clean
first; exposure 300 chosen to match the m5 sweep. Captured via
`pika_session.py` into `captures/step5-ball/` (`ball-control`,
`ball-lit`, 32 frames each).

**What the guard did right.** `pika_depth.py` refused to reconstruct
with the m4 calibration: that artifact was fitted at exposure 1000 and
the capture is exposure 300. The refusal is the designed behaviour and
it fired on a curved-surface capture on the first try. Scoring used a
scratch working model rebuilt from the ten `m5-sweep` recordings (same
readback as the capture; sha256 `09d4f877...` in /tmp, regenerable via
`pika_depth.py --calibrate` over the sweep). It is deliberately **not**
promoted into `captures/` - the sweep's distances are keyed, not read.

**Where the ball dies, stage by stage (observed, raw frames):**

1. *Detector*: 11 line candidates in every one of 15 observations -
   7 wall segments + 4 ball arcs. Raw difference peaks on the arcs
   reach 91; the ball silhouette is ~330 px wide, consistent with
   40 mm at 175 mm (40 x 1497/175 = 342). The ball is lit and seen.
2. *Fan gate*: one grid (pitch 89.32) fits all 15 observations; the
   arcs sit tens of pixels off it and are filtered out. 11 lines in,
   7 reach the tracer.
3. *Tracers (A/B, same frames)*: both trace only the 7 survivors.
   Tracks over the ball end at rows 508-515 - the silhouette. Tracks
   that miss the ball run to 684. Curves keeps 252-339 rows per
   track, band 16-22: direction of travel, but no ball data either way.
4. *Reconstruction*: both clouds are the wall and nothing else -
   z 327.8-330.0 mm, 73 points (band) / 206 (curves). A sphere fit
   finds no sphere-sized cluster (R=38.7/41.2 mm on 10/7 inliers -
   noise). The ball contributes zero points.

**The finding.** The fan-phase filter added for BENCH-03 is a
planarity gate: it keeps lines on the flat-target grid and drops line
segments a curved surface has moved off that grid. On flat targets it
repairs a real defect; on curved targets it discards exactly what the
curve tracer exists to follow. Separately, the occlusion break at the
silhouette is large (arcs restart tens of px off the wall grid), and
no tracer attempts to bridge or reason about such a break.

**Consequences.** The tracer decision stays gated: this capture cannot
decide it because both tracers are starved before they differ on shape.
Two software items precede any re-run of step 5: the fan gate must not
starve non-planar segments (it should classify *seeds/identity*, not
gate every measured segment), and the silhouette break needs a stated
policy - bridge by identity, or refuse with a visible reason; silently
truncating at row 510 is neither. The distance-gauge bands are
unaffected.

Artifacts: `tools/pika_shape_test.py` (BENCH-07 driver: capture + A/B +
reconstruct + sphere score), BENCH-07 section and run log in
`docs/PIKA_BENCH_PROTOCOL.md`, catalogue entry in `captures/README.md`,
plan step 7 annotated.

**Questions this raised, and their state:**
- Does the fan gate starve *moderately* curved surfaces too, or only
  silhouettes? unresolved - needs a gentle-curve target (cylinder).
- Would curves have followed the arcs without the gate? unresolved -
  the arcs were dropped before tracing, so the follow step never saw
  them.
- Do the wall points themselves differ band vs curves? partial - the
  row-retention gap is large, but shape-accuracy on the wall was
  already covered by m4 parity.

### Correction, same day: the ball died in the ridge detector, not the fan gate

The entry above blamed the fan-phase filter for starving the tracer of
the ball arcs. Measured afterwards, that attribution is **wrong for
this capture** and gets corrected here rather than silently:

- This scene classified as **one** fan group, so `keep = all
  observations`: the fan filter only pruned the summary's `lines` list
  (11 -> 7) and **the traced image still contained the arcs**.
- The stage that zeroed the arcs is `ridge_points`: in the ball region
  the Hessian strength maxes at **4.85**, the seed floor is
  `max(RIDGE_MIN_STRENGTH, min_signal)` = **5.03**. 5,540
  above-threshold pixels there produce **0 ridge seeds**. The floor is
  dimensionally wrong - a curvature (levels/px^2) gated by a light
  level (levels) - so wide soft stripes (grazing light on a curved
  surface) cannot pass, thin bright ones always do.
- Two further limits were found by reading the tracer and will bite
  even with seeds: `min_length = 0.25 x extent` (240 px) deletes every
  arc (they run 100-180 px), and the follow window (+/-4 px per 2 rows)
  caps slope near 2 px/row, below what an arc's ends need.
- The fan gate stays exactly where it is: it is correct as
  observation-level decoding of the alternating fans. The planarity
  worry is real only for its `lines`-list filtering, which no
  geometric consumer reads.

The BENCH-07 run log in `docs/PIKA_BENCH_PROTOCOL.md` is corrected to
match. The implementation response - scale-normalised multi-sigma ridge
detection (Steger + Lindeberg in the literature), tangent-stepped
following with a breakpoint policy (predictive tracking; Sudarsino &
Verbeek's model-free laser-curve tracing is the direct published
precedent), per-track identity at each track's own depth, then the
step 5 re-run - is planned as steps 8-11 of `plan.md`, with the fixture
gates fixed before any readings: >= 4 ridge chains in the ball region,
m4 wall unchanged, BENCH-03 cells unchanged.

## 2026-12-04 (later): two IR cameras - operator is right, raw frames agree

Operator stated the Pika has two IR cameras and a central projector. Our
own November record already proves it (lens-occlusion run: covering the
left IR camera darkened metadata slot 3340 while slot 3084 stayed lit;
the De stream interleaves the imagers frame by frame), and the param
store carries IR_L/IR_R Brown models + t = (-67.78, 0.23, 4.92) mm. The
"IR_R is the projector model / one IR camera" wording in `plan.md` was
wrong and is corrected there.

New measurements from existing raw frames (no new capture):
- `cellA-lit`: even frames peak at [605,695,783,869,954,1040,1126],
  odd at [182,270,357,442,528,615,705] - the SAME seven lines, offsets
  [423,425,426,427,426,425,421]: stereo-consistent (constant disparity
  across all seven at one wall depth). BENCH-03's "two fans with a
  ~76 px half-pitch phase offset" is this pair: 425 mod 87.54 = 75.9,
  matching the fan classifier's 75.7. "12 lines" = 7 left-view + 5
  right-view (2 off frame). The fan-phase filter has been selecting a
  camera, not a fan.
- `ball-lit`: ball arcs sit at columns 208,286,373,472 (strengths
  36-61) in even frames and nowhere in odd frames. A 67.8 mm baseline
  puts the right-view of a 175-215 mm ball ~470-580 px away: at the
  frame's left edge the right camera's view of the ball is off-frame.
  The ball was monoclear in that capture.
- **Unresolved**: wall-feature even/odd offsets differ by scene -
  cell A ~425 px, ball scene ~79 px (peaks [338..875] vs [415..950]).
  A fixed 67.8 mm baseline cannot give both at one depth, so sensor
  multiplexing and projector-pattern multiplexing (the November notes'
  seq13=X/seq14=Y pattern boundary) are superposed and the stream
  structure is NOT decoded. BENCH-08 is the settling bench: cover one
  camera, capture, tag which frames go dark; second capture at a
  known tape distance to pin disparity = B*f/z. Until then the fan
  calibration (which camera? which slot?) and stereo cannot be fused.

## 2026-12-04 (later still): stream structure decoded on disk; the 425-vs-79 "contradiction" was depth

> **Superseded - and the supersession's own reason was later corrected.** The
> slot-to-slot "parallax" here **is** camera disparity, not projector-pattern
> geometry: the rig is toe-in, so the offsets converge near the ~425 mm axis
> crossing instead of growing toward the unit. The same-evening "projector-
> pattern geometry, not camera disparity" reading was superseded by the vendor
> manual's two-3D-cameras entry and the stereo-200 replay (200.05 mm); see the
> corrected "BENCH-08 part 1" note.

`pika_capture.py` manifests carry each frame's UVCH metadata, and record
field[1] is the imager slot: 3340 / 3084 (November's occlusion run ties
3340 to the left lens). New BENCH-08 driver `tools/pika_dualcam_test.py`
reads those tags instead of guessing parity - necessary, because parity
is NOT stable across captures: cell A and `m5-sweep` start on slot 3084,
`ball-lit` starts on 3340. Every capture measured alternates slots frame
by frame, 16/16 in each 32-frame recording. 3 unit tests added
(`PikaDualcamDecodeTests`: slot tags incl. 3596/3852 transition records,
two-offset voting, slot-grouped analysis).

Resolved by measurement, no new capture:
- `cellA-lit`: slot-to-slot offset -426.5 px, 7/7 lines aligned
  (pitch-shifted copies align 6 or fewer at line width). Stereo depth
  67.78 x 1497.5 / 426.5 = **238 mm** for the wall BENCH-03 taped at
  150 mm and the fan fit put at ~152-160.
- `ball-lit`: wall offset -80.5 px (6/7) -> **1261 mm**. The ball
  scene's wall was never at 330 mm; that number was the fan fit's.
- The 425-vs-79 px puzzle in yesterday's entry dissolves: it is
  disparity versus depth, one baseline (67.78 mm) covers both scenes at
  their stereo depths. No projector-pattern multiplexing is visible in
  these captures - cell A peaks are frame-identical within a slot across
  8 consecutive slot frames.
- **Correction to yesterday's entry**: "ball arcs sit ... nowhere in odd
  frames" is wrong. In rows 560-900 the right slot (3084) carries arcs
  at 567/671/758/860/949 (values 34-91) against left-slot arcs at
  208/286/373/472; pairings 286->671, 373->758, 472->860 are a
  consistent ~+385-390 px -> z ~ 262 mm for the lit ball surface. Both
  imagers see the ball. The band-mean peak scan used for the tool misses
  them because at that pose the ball hangs below the 30-75% row band -
  the BENCH-07 re-run centers the target.
- **New disagreement, flagged not resolved**: stereo depth vs fan-fit
  depth vs tape differ by 60-900 mm (238 vs ~152 vs 150 in cell A;
  1261 vs ~330 in the ball scene). Either the fan calibration's depth
  scale, the store's B, or the reference plane (tape zero vs the
  baseline plane inside the housing) is off. Lateral scale is unaudited,
  so all three suspects stay live. BENCH-08 as now written in
  `docs/PIKA_BENCH_PROTOCOL.md` measures the reference plane and picks
  the trustworthy depth scale at two tape-read distances. Until that
  runs, two-channel triangulation of arcs (fan plane + stereo) is
  architecture, not output.

## 2026-12-04 (evening): BENCH-08 part 1 - the two "views" are two projector phases, not two camera viewpoints

**[SUPERSEDED - the two-camera model stands. The "converging near ~425 mm"
separations below are a toe-in rig's disparity (zero at the ~425 mm axis
crossing, growing to either side), not evidence against a baseline; and
`captures/bench08/stereo-200` triangulates through the IR-IR rig to 200.05 mm
at 99% coverage, which a "two phases of one sensor" stream cannot do. Read the
title as "unresolved at the time", not as a refutation.]**

BENCH-08's first runs falsified their own premise. Four recordings,
wall scene, `pika_dualcam_test.py`, all numbers from raw frames.

Observed (`captures/bench08/`):
- `stereo-200` (typed 200 mm, exposure default): slot 3340's 16 frames
  all carry line-set A' = cols [247,335,422,507,593,681,771]; slot
  3084's 16 frames all carry B' = [525,617,707,794,881,969,1058].
  Per-line A'->B' offset +278..+287 px, slot-bound 16/16.
- `stereo-200-covered` (operator's finger over one window, "right as
  seen from behind"): slot 3340 frames go **black** (max 18, a dark
  scene, not a dimmed one) in 12/16 frames; the 4 lit 3340 frames carry
  B' columns. Slot 3084 lit at B' throughout. Finger slip, not pattern
  loss - the operator's eyes and slot 3084 agreed.
- `stereo-400` (typed 400 mm, same wall): two sets again,
  A = [360,451,539,627,716,806,899] and B = [386,480,570,659,746,834,
  924], separated only ~+25..+32 px - and **beating across slots**
  (f0 A, f1 A, f2 B, f3 A, f4 B, f5 B, f6 A, f7 B): at this distance a
  slot is not bound to a set. Adjacent cross-slot frames carry
  identical columns (0 px offset) while being distinct frames
  (pixel MAD 0.2-1.3, all 32 frames unique).
- `stereo-400-covered-left` (left window covered steadily): slot 3084
  black **16/16**, slot 3340 lit **16/16 showing set A only** - set B
  is absent from every frame.
- A'->B' / A->B separation across the three distances: ~426 px at
  150 mm (cellA), ~287 px at 200 mm, ~29 px at 400 mm - **converging
  near ~425 mm**.

Derived (from the above, no extra assumptions):
- The slot-to-slot "constant offset" is **projected pattern
  separation, not stereo disparity**. A real camera baseline shows its
  biggest offset at the *shortest* distance; here the offset shrinks
  with distance to ~0, and at 400 mm cross-slot frames sit at 0 px
  offset where any usable baseline would show 150-250 px.
- Each slot's exposure is gated to one pattern phase: steady cover of
  the left window kills slot 3084's light entirely while slot 3340
  keeps seeing set A and never set B. The stream interleaves two
  **(pattern phase, slot)** states, with the phase-lock tight at
  150-200 mm and loose (period-4 beat) at 400 mm.
- Withdrawn, from the entry above: "cellA stereo depth 238 mm",
  "stereo-200 wall at ~354 mm", and the general "slot offset =
  disparity" reading. They measured pattern separation. The ball-arc
  "+385 px pairing" is now **suspect too** - it may pair an arc lit by
  phase A with the same arc's phase-B appearance rather than
  left/right views; it needs re-measurement with phase-aware matching.
- Consequence for the existing pipeline (derived): the fan-phase
  filter from cd23411 has been selecting a **pattern phase**, which is
  why m4-era fits stayed coherent (single phase, fan fit ~tape within
  ~7 mm). That machinery stands; only its label was wrong. BENCH-03
  cell B's "strong ghost" is plausibly phase-B light leaking into a
  phase-A exposure - flagged, checkable against that capture.

Still unknown, said plainly:
- **One-imager-vs-two is settled: two.** The lens-occlusion run
  (2026-11-27: covering one window drove its slot dark while the other
  stayed lit) and the stereo-200 replay (200.05 mm through the IR-IR rig,
  99% coverage) rule out the one-sensor model. The param store's IR_L/IR_R
  intrinsics and 67.78 mm extrinsic are that stereo pair's calibration.
- Which of the three front windows feeds which slot (today's steady
  cover: left window ↔ slot 3084 light), and where the two IR cameras
  sit among the windows. The two-camera model is settled; what remains
  open is the window-to-slot mapping, not whether a second imager exists.
- The reference-plane offset and the true depth scale: BENCH-08's
  stereo route as written is invalid; the tape-vs-fan-fit ~7 mm and
  the stereo-vs-fan 60-900 mm disagreements were largely the pattern
  offsets, now understood. Fan-fit depth remains the only working
  scale, provisional.
- Cover-test wording must pin the viewpoint: today's first cover said
  "right as seen from behind" (→ slot 3340 dim-out, finger slip);
  the second said "left camera" (→ slot 3084, steady, same behind
  viewpoint assumed). November's "left lens = 3340" was worded facing
  the scanner. Conventions clashed; hardware didn't.

Tool follow-ups: `pika_dualcam_test.py` darkness decided per frame by
frame max (18 vs 255) instead of group mean (16.0 vs 19.1 - not
separable); its representative frame per slot is now the brightest,
not the first; its "implied baseline" output is relabeled - what it
measures is pattern-phase separation until a real camera baseline is
established.

## 2026-12-04 (night): window probe - left/right/centre are all light paths; no second viewpoint found

**[SUPERSEDED the same night by the vendor-manual entry further down:
the two-camera model stands; read "no second viewpoint" as "none
resolved by these coarse covers", not as a refutation.]**

Two more captures plus the operator's eyes, closing what part 1 opened.
`captures/bench08/finger-front-left`, `finger-front-middle`; the
half-middle test was run by the operator in our app's two preview panes
and observed on the wall directly.

Observed:
- Finger 1-2 cm in front of the LEFT window: frames of the B phase
  drop to the two rightmost B lines [834,924]; set A untouched in both
  slot streams. A shadow on a B emitter's path, seen by both streams -
  not a camera event.
- Finger 1-2 cm over the CENTRE window: **every** line of **both**
  sets gone from **all 32 frames**; frames pixel-identical to the dark
  scene. Note the guard: an unlit wall IS the dark scene (mean 16.0,
  max 18), so this capture alone cannot separate "blinded camera" from
  "blocked projector". It did not, and saying it proved a camera there
  was wrong.
- Operator, eyes on the wall + our app's two panes: the centre window
  projects the blue lines - covering half of it visibly removes lines
  from the wall. And on the operator's own correction: the
  same-lines-in-both-streams observation came from **covering half of
  the projected lines**, not from half-covering the centre window -
  blocking half the lines in flight removes the same lines at the
  same positions from **both** streams. (My first paraphrase said
  half-window; corrected per the operator, 2026-12-04.)

Derived (from all bench08 captures together):
- Light paths: left window carries set B's light, right window set
  A's, and the centre aperture carries both beams (half-cover cuts the
  same columns of both sets, from both streams).
- Viewpoint: no measurement shows the two slot streams differing
  spatially - line columns agree to <1 px at 150-400 mm scenes, and
  half the projected lines, blocked in flight, are missing from both
  streams at the same positions. The two streams are two pattern
  phases (with an exposure pair folded in) of one shared viewpoint,
  to within what these scenes can resolve.
- The camera is NOT identified with a window. Nothing seen requires a
  window other than as a light path; a camera behind the centre glass
  (sharing the projector aperture) and a camera elsewhere are both
  open. The param store's IR_L/IR_R + 67.78 mm remains unexplained by
  measurement.

What would settle the camera's place (designed, not yet run): an
ACTIVE near-IR source that needs no projector - e.g. a TV remote's
LED aimed at the front, button pressed during a capture. The blob
appears in every frame regardless of pattern phase; whichever window's
cover hides or clips that blob carries the camera. Sub-millimetre
baselines between two imagers, if any, need a close-object two-shot
with sub-pixel cross-correlation, which nothing has measured yet.

Operator testimony recorded where it is the only source: the app shows
two previews (dark/bright panes = consecutive buffers, `panels.py
show_pika_feeds`), and an earlier reading of "the finger shows in one
camera only" now has a projector-shadow explanation (covering a
projector window dims exactly one phase's pane). No capture to date
shows two viewpoints.

## 2026-12-04 (night): line-mode ladder - the two slot streams are one imaging path, multiplexed

**[SUPERSEDED minutes later: the vendor manual (see the entry after
this one) documents 3D Camera x2 + one DOE projector. The probe
numbers below stand; the title's inference does not - one stream at
floor while the other reads ~60 is compatible with two toed-in
cameras whose fields of view differ, not proof of one path.]**

Unit-only probe at the 400 mm wall pose, exposure 1000, 16 buffers
each, all under `captures/bench08/probe-*`. Observed (per-frame max,
column peaks at floor 28):

| preset | gates | what the frames show |
|---|---|---|
| line-mode-0 | 192:0, 3 | 7 lines per phase: set A / set B (as before) |
| line-mode-1 | 192:1, 3 | diffuse glow, max ~63, ONLY in 3084-phase frames |
| line-mode-2 | 192:2, 3 | diffuse glow, max ~60, ONLY in 3340-phase frames |
| line-mode-3 | 192:3, 3 | session failed (exit 1), mode untested |
| line-mode-4 | 192:4, 3 | nothing (max 18 both phases) |
| line-mode-5 | 192:5, 3 | nothing (max 18 both phases) |
| line-mode-6 | 192:6, 3 | whole-frame white-out 255 in 3084-phase only |
| laser1 | 3 | diffuse glow ~60, ONLY 3340-phase |
| laser2 | 152 | diffuse glow ~61, ONLY 3340-phase |
| laser3 | 153 | diffuse glow ~58, ONLY 3340-phase |

Every mode lights exactly ONE phase and leaves the other at the sensor
floor (18). A second camera looking at the same diffusely lit wall
cannot sit at floor while the first reads 60 - the two slot streams
are **two exposure phases of one imaging path**, strobed in sync with
the projector. This is the measurement that ends the two-imager model
for the slot streams: the vendor app's two previews, and our own two
panes, show the two phases, not two viewpoints. (Operator testimony
about finger-visible-in-one-stream now has its projector-shadow
explanation on the record above.)

Derived, with care:
- Which phase a given mode lights is MODE-RELATIVE (line-mode-1 lights
  the 3084 phase; laser1 lights the 3340 phase). Never hardcode
  slot->phase; read the tag per capture, as the tools already do.
- The window map is an APERTURE map, not an emitter map: set B's light
  goes out left, set A's right, both through the middle. Whether that
  is two emitters or one engine sweeping two fans is unresolved and
  the pipeline does not depend on it.
- line-mode-6 is a whole-field IR flood (saturates at exposure 1000):
  the bench's usable fill/presence light, one phase only.
- Consequence for the pipeline: the fan-phase classifier is exactly
  the right de-multiplexer - it separates interleaved exposures of
  one sensor, and the A and B fan observations of the same surface
  remain a cross-check channel for later reconstruction work.

Still unassigned: which aperture (if any) the imager sits behind. The
designed test stands: an active NIR blob (TV-remote LED) localizes it
by cover.

## 2026-12-04 (later that night): the vendor manual says TWO 3D cameras - the "one imaging path" inversion is WITHDRAWN

The operator pointed to the product manual
(https://wiki.creality.com/en/3d-scanner/pika-series/manual; read via
curl, saved to /tmp/pika_manual.html). It is vendor documentation, so
it is testimony - but it is the manufacturer's own component list, and
it outranks my overnight reinterpretation. Observed from it:

- Front components: **DOE Projector** (one), **3D Camera x 2**, RGB
  Camera, 4x IR supplemental + 4x blue/white LEDs. NIR filters mount
  on "the front 3D camera lenses" - two IR lenses on the front.
- Two scanning modes: 7 parallel blue laser (working distance
  160-400 mm; single capture 101x107 mm @ 160 mm) and NIR structured
  light (140-1,000 mm, markerless). The bench range 150-400 mm sits
  squarely in the blue-laser spec.

Consequences, stated plainly:

- **WITHDRAWN** (from commits 878c50c and 7faee8b, minutes old): "the
  slot streams are one imaging path, multiplexed", "the two-imager
  reading is dead on measurement", and the window map as an aperture
  map (left=light B, right=light A). Their decisive "fact" - a mode
  lighting one stream while the other sits at floor - fits the
  manual's two-camera hardware at least as simply: two cameras with
  partly distinct fields of view (toed-in, see below) can see a
  diffuse beam one way and not the other, and the metadata fields of
  probe-laser1 show comparable exposure-ish values in both streams
  (7-52k), so the exposure-ratio escape is not even needed.
- **Re-read with the manual, every measurement fits more simply:**
  covering the left window blacks 3084 frames 16/16 = a hand over a
  LENS; covering the middle kills every line, visible on the wall =
  the projector aperture; the vendor app's two preview streams with a
  finger in one and not the other = the two 3D cameras (operator
  testimony, vindicated); A/B line sets with distance-dependent
  offsets (426/287/29 px at 150/200/400 mm) = STEREO DISPARITY of one
  DOE pattern between two toed-in cameras; the param store's
  IR_L/IR_R intrinsics and 67.78 mm extrinsic = the 3D camera pair,
  finally with a referent.
- Derived, flagged as derived: the disparity trend's apparent "zero
  near 425 mm" means toe-in. A purely parallel baseline does not fit
  the three offsets (implied 42.7/38.3/7.7 mm); a converging pair
  does qualitatively. Exact baseline/convergence is a calibration
  fit, not established - the store's 67.78 mm is the best current
  guess, unconfirmed.
- **Two-channel triangulation is OPEN again** (the plan's "closed by
  measurement" line is corrected below): an arc pixel has ray_L x
  ray_R (stereo) AND ray x DOE-fan-plane (structured light), and the
  two must agree - a built-in validity check. Detection at the ridge
  detector remains the blocker.

Process lesson, added to CLAUDE.md: check the vendor documentation
BEFORE building hardware architecture out of inference. I inverted a
correct model twice in one day from measurements under-determined for
the question asked.

## 2026-12-04 (night): the store's stereo parameters predict the measured set offsets - the 67.78 mm baseline is real

BENCH-08(c) ran against captures already on disk (no new hardware
time; the unit was off the bus anyway). Two scripts in scratchpad:
`stereo_fit.py` (profile cross-correlation + a 2-parameter parallel/
toed toy fit - it FAILS, residuals 200-500 px, so the set offsets
cannot be read as a parallel pair), and `stereo_store_predict.py`
(the test that worked).

Method: take the param store's own numbers - IR_L and IR_R Brown
intrinsics and t=(-67.78, 0.23, 4.92) decoded in November - project
a fronto-parallel plane through L into R, and compare predicted
u_R - u_L against the measured A/B set offsets at the taped
distances. The store record lacks the exact rotation, so yaw is ONE
free parameter (the record says "~8 deg about Y"); it was fit to the
unambiguous 200 mm point (both cameras see all 7 lines; sorted-list
pairing, median 278 px) and used to PREDICT the other two. Reference
plane offset z0 scanned (the ~7 mm BENCH-01 ambiguity).

Observed (predicted |d| vs measured, px):
- joint best yaw=+8.2 deg, z0=+2.0 mm, **rms 3.4 px** over all three:
  150 mm: 428.0 vs 426.0 | 200 mm: 272.5 vs 278.0 | 400 mm: 29.8 vs 29.0
- zero-disparity plane near 455 mm (sign of d flips between 450 and
  500 mm) - the "convergence near ~425 mm" read off the offsets.
- The 150 mm aliasing (426 vs 601 candidates) is resolved by the
  prediction: 426 is the true pair, as the fan-phase analyses used.

Derived: the two decoded 3D cameras of the manual ARE the two slot
streams; the A/B line-sets are one DOE pattern seen from them; the
param store's IR_L/IR_R intrinsics + 67.78 mm baseline + ~8 deg
toe-in reproduce the bench to ~1 px at 400 mm, ~2 px at 150, ~6 px
at 200. Two-channel triangulation now has a calibrated stereo pair
in hand - from factory values cross-checked by bench, which is the
strongest calibration state this project has ever had for depth.

Honest bounds:
- yaw and z0 are fitted (2 dof over 3 points): confirmation, not
  absolute validation. The ~7 mm reference-plane offset is still
  unmeasured - it just rode inside the fit (best z0=+2 mm).
- Measured across-column disparity spread (278->287 at 200 mm) is
  SMALLER than the model predicts for an untilted plane (42 px):
  wall tilt almost certainly explains it (tilt trades against
  disparity-vs-column); not yet checked.
- Distances are the operator-typed tape numbers with the standing
  BENCH-02 caveat; tape-vs-store agreement at z0=+2 mm is consistent
  but the face-of-reference question stays open.
- The parameter store was re-read from the device for a fresh dump
  and the unit was OFF the bus; the numbers used are the November
  decode recorded in this file. Re-dump when the unit is back.

## 2026-12-05 (early): Milestone 12 opened; preview panes are now the two cameras

plan.md gained **Milestone 12 - two-camera stereo: driving down the
2026-12-04 consequences**: fresh store dump when the unit returns, cover
confirmation + convention recording (tag->IR_L/IR_R still unrecorded),
the across-column spread disagreement (model ~42 px, measured ~9 px at
200 mm - wall tilt is the suspect, unchecked), per-camera calibration
in the pipeline (reconstruction still assumes ONE intrinsic set fitted
under the single-camera assumption), the honest-distance walk that folds
BENCH-02's tape caveat into BENCH-08(c), the two-channel triangulation
gate on the BENCH-07 re-run, label corrections, line-mode-3 parked.

GUI (operator instruction): the Pika preview's two panes are the two
3D cameras - **left window's camera (tag 3084) top, right window's
(tag 3340) bottom**, keyed by the device's own tags whenever a labelled
period carries that pair, whatever order the buffers arrive in and
whatever their levels say (a level majority no longer moves a camera
out of its pane). Unlabelled periods and unknown tag pairs keep the old
level/arrival ordering untouched. Titles say "Left camera (tag 3084)" /
"Right camera (tag 3340)" (difference feed: "Right camera minus left
camera"); the alternation note says "camera tag", not "exposure", for
that pair. `test_camera_tags_put_the_left_window_camera_on_top` pins
it, including the level-majority inversion. GUI suite 298 OK (15
hardware skips); tool suite 434 OK.

Unresolved: the tag->manual-name mapping (which tag is the manual's
IR_L, stated facing the device) is Milestone 12 item 3 and gates the
calibration artifacts; the panes' left/right is the behind-the-scanner
convention and says so nowhere on screen except the tag numbers.

## 2026-12-05 (later): Milestone 12 items 1, 3, 4 closed on data; the stereo model holds to sub-pixel; the engine gains a stereo calibration module

**Item 1 - fresh store dump (gate passed).** The unit was back on the
bus; `pika_param_store.py --device` read 150 pages to
`scratchpad/paramstore-2026-12-05/` (manifest + per-page bins). The
decode reproduces the November record within float32 rounding: IR_L
fx 1498.555419921875 @0x04e8, IR_R cx 648.2989501953125 @0x0d6a,
extrinsics @0x14104 t=(-67.662704, 0.242413, 4.83533), baseline
67.836 mm (November recorded 67.78). The rotation read straight from
the store gives yaw asin(-R[2][0]) = **+8.35 deg** - the November-night
fit had fitted +8.2; the store carries it.

**Items 3 and 4 - the full disparity field, one fit, zero free
geometry.** `scratchpad/stereo_field_fit.py` measures per line x per
row band sub-pixel centroid offsets between the two camera views
(content-grouped, ghost-tolerant rank pairing, correlation lags
seeded from the content-cluster offset), then fits ONLY the wall plane
(z0 + two tilts per capture) against the fresh store's intrinsics +
extrinsics used exactly as read. Observed (rms | fitted z0 - tape):

| capture | tape | rms px | fitted z0 | fitted tilt |
|---|---|---|---|---|
| cellA-lit (BENCH-03) | 150 (typed) | 1.29 | 161.5 | +3.8/-1.2 deg |
| bench08/stereo-200 | 200 (read) | **0.75** | **203.0** | +0.5/-0.1 deg |
| bench08/stereo-400 | 400 (read) | **0.72** | **402.0** | +5.2/-0.5 deg |

The alternative camera-to-model assignment leaves rms 135/51/5.4 px
with absurd tilts. That decides the convention:

**tag 3084 = store IR_L, tag 3340 = store IR_R.** The store names the
cameras from the scanner's own point of view, so IR_L sits behind the
window on the scanner's LEFT, which is the right-hand window when
facing the device - which agrees with the November cover test
("covering the left lens, facing the scanner, darkened 3340") and with
the GUI's behind-view pane ordering. Item 3 closes on data already
captured; the operator cover run stays as a one-minute formality.

**Item 4 - the "model ~42 px vs measured ~9 px spread disagreement"
is withdrawn: both numbers were my own measurement artifacts, not
hardware.** The ~42 came from a single-median yaw fit evaluated over a
column range the captures do not cover; the ~9 came from rank-pairing
line lists through a ghost line, which shifts the pairing by one 88 px
pitch. With the field measured properly, the model's own spread at
200 mm is ~10-12 px and the measured per-band spreads are 6.3-10.9 px,
rms 0.75 px. The extrinsic reading stands; nothing reopens.

**Measured alongside, consequential: at 400 mm the slot tag stops
tracking which camera an image came from.** Per-frame peaks in
stereo-400 show both line sets under both tags (12/4 and 4/12) where
the 150 mm capture is 16/0 and 200 mm is 14/2 - coupling loosens
steadily with distance, no cliff. The tag-based camera identity is
safe only at short range; content-based grouping (which the fit used)
works at all three. Consequence for the GUI: pane titles keyed by tag
can mislabel cameras at long range.

Derived: the camera plane sits ~2-3 mm inside the housing face the
tape touched (+3.0/+2.0 mm at the two honest reads; cellA's +11.5 mm
is a typed placement, not a measurement). This corroborates the
November best-fit z0=+2 and sharpens what the honest-distance walk
(item 6) has to say: the ~7 mm reference ambiguity is ~2-3 mm on this
geometry - it never was the depth scale's biggest error.

Landed artifacts:
- `resources/pika_stereo_store.json` - the store's two-camera
  calibration as an engine-readable artifact: values as dumped,
  pixel/extrinsic semantics, the tag-to-camera convention with its
  evidence, the bench confirmation table, and its caveats.
- `engine_rust/src/pika_stereo.rs` - `PikaStereo`/`PikaCamera`:
  Brown project, fixed-point ray inversion, `project_point`, and
  `triangulate` returning the two-ray closest meet PLUS a gap (mm)
  as its own consistency signal. 6 unit tests: parses and carries the
  store values; projection matches the reference model to 1e-4 px;
  triangulation recovers points to 1e-3 mm with micron-level gaps;
  the gap's meaning is pinned (row/off-epipolar mismatches show up -
  10 rows ~ 1 mm; column/epipolar mismatches move depth instead and
  keep the rays meeting - that is disparity working, not failure);
  behind-camera meets refused; wrong-scale extrinsics refused at load.
  Rust suite 189 passed (was 183).
- `scratchpad/stereo_field_fit.py` (scratch; its numbers are quoted
  in the artifact).

Method ledger, same honesty as the inversions above: three "mysteries"
in this session were my own measurement bugs, each fixed with the
evidence visible - (a) rank-pairing line lists through a ghost line
gave a pitch-aliased 198-vs-285 offset; (b) blind global
cross-correlation re-aliased by one pitch on the dim 400 mm wall
(119 vs 29) - the content-cluster offset is the principled gross lag;
(c) rotating the right-frame ray with R instead of R^T pinned every
ray meet near the zero-disparity plane (~455 mm) whatever the depth.
The physics survived all three being fixed: rms under 1.3 px at three
distances with NOTHING fitted but the wall.

Honest bounds: confirmation, not proof - three captures, one rig, one
operator, tape against a housing face whose datum is still not defined
(item 6). Each fit had 3 free parameters against 38-49 measured
offsets. No yaw, baseline or distortion was refit anywhere in this
entry (unlike the November-night fit, which fitted yaw and z0). The
store's SECOND model pair (0x2462/0x2ce4, fx 1486.8) is recorded as
unused in the artifact; what it is for is unknown.

Unresolved: per-camera intrinsics consumed by reconstruction (item 5
- the store half is now in the engine, the use of it is not); the
honest-distance walk (item 6); why tag-content coupling loosens at
long range; whether it affects the live view there (GUI mislabeling
at 400 mm not checked live); the reference face datum (item 6).

## 2026-12-05 — Step 8 lands: scale-space ridge detection (Python + Rust)

**What changed.** `ridge_points` (`tools/pika_scene.py`, mirrored in
`engine_rust/src/pika_tracer.rs`) now runs the Hessian over a sigma
ladder `(1.4, 2.0, 2.8)` and keeps, per pixel, the rung that maximises
the scale-normalised strength sigma^2 * lambda. Two floors, in their
own units: `amp_floor` (light, same currency as `min_signal`) and
`RIDGE_MIN_STRENGTH` (curvature/shape only, now 1.0 - it was doing
double duty as a light gate before, which is what starved the ball
arcs; see the 2026-12-04 BENCH-07 correction). `FOLLOW_SEED_STRENGTH`
went 4.0 -> 2.5: the follower is itself gated on light, so a weak seed
that cannot keep finding a lit ridge dies in a few steps, and the
lower seed floor only lets real lines start.

**Observed (ball fixture, `captures/step5-ball/`, existing capture,
re-analysed).** The gate was ">= 4 ridge chains in the ball region,
currently 0". Result: 9 curve tracks; two of them (ids 0, 2) are ball
arcs - 315 and 331 px long, rows 518-824, width 5 px, peaks 43
levels. Wall lines are now followed to the ball silhouette (rows
~510) instead of being truncated early, and two right-side wall lines
that the old detector pruned entirely are traced (ids 7, 8, columns
780-795 and 873-893). Arc seeds: 2,174 in the ball region (was 0).
**The reconstruction still refuses the ball** - but the refusal moved:
it is now `line-7, line-8 not in the calibration`, i.e. the identity
ranker puts the arcs and the recovered lines into the calibration's
line numbering at the wall's single claimed distance. That is exactly
step 10 (per-track identity at the track's own depth); the detection
blocker is closed.

**Observed (m4 wall, replay).** lines mode unchanged. curves mode:
same 7 matched identities at 200/250/300 mm; reconstructed coverage
roughly doubles (3206 vs 1626 points at 200 mm - the ladder follows
lines through their dim ends and edges), plane rms moves
+0.06/+0.24/-0.24 mm at 200/250/300 mm. The added points are at line
edges where fan-plane and calibration error are largest; nothing that
was measured before moved.

**Observed (BENCH-03 replay).** lines mode: unchanged, cell B still
7+1 ghost, all others 7/7. curves mode on the same cells: D/E/F gain
2-3 tracks each - and the added tracks are the real 6th/7th fan lines
(columns ~610 and ~700), saturated (peak 238), previously pruned at
column ~706 (the standing "why does detection stop at 706?" question).
They arrive split at occlusion gaps (e.g. cell E id 5/6/7: rows 0-366,
406-642, 663-958 of one line at column ~610) - which is the
breakpoint-policy gap of step 9, now visible as data rather than
theory.

**Cost, Rust, m4 frame.** Ridge stage 24 -> 80 ms; whole trace
33 -> 88 ms. The 3-rung ladder roughly triples the convolutions; a
fused multi-kernel pass (`convolve_axis_multi`, bit-identical per
output, shared loads) bought back ~9 ms. CPU-side headroom remains
(down-sampling the coarse rungs is the standard next trick, and 11d
has to be re-scoped: the GPU target for the ridge stage is now 80 ms,
not 24 ms). This is a real cost of the change and is stated, not
hidden.

**Gates.** Python 434 OK (2 skipped), Rust 189 + parity 3 OK (the
parity suite initially failed at 0.58 px because the installed
editable `.so` was from Dec 3 - stale install, not a mirror drift;
after `maturin develop --release` it passes at the existing
tolerances), GUI 298 OK (15 skipped).

**Prototype.** `scratchpad/ridge_scale.py` is the A/B harness the
ladder was designed against (its numbers seeded the constants above).

## 2026-12-05 (later) — Step 9 lands: tangent-stepped following with a breakpoint policy

**What changed** (`engine_rust/src/pika_tracer.rs` record,
`tools/pika_scene.py` mirror, same-order semantics):

- **Gap tolerance**: `FOLLOW_MAX_GAP` 3 → 12 steps. Stated in line
  widths, not frames: 12 steps of 2 px is ~24 px along the line,
  about eight widths of a 3 px line. Speckle gaps get jumped;
  silhouette occlusions (tens of px — ball, some BENCH-03 cells)
  stay BEYOND the tolerance BY DESIGN: extrapolating that far wanders
  onto neighbouring structure, so those breaks must be closed by
  identity (step 10), not by blind following.
- **Gate widening during extrapolation**: while the follower is
  running on prediction, the across-search widens one pixel per two
  missed steps, to at most +4. Constant gates refused re-acquisition
  because prediction uncertainty grows with extrapolation distance.
- **`min_length` in line widths**: the default floor is now
  `max(8 × median line width, 8 px)` instead of a quarter of the
  frame's along-extent. The old rule deleted every ball arc (100–180
  px) while admitting 240 px of noise on a big frame (measured
  2026-12-04, BENCH-07 correction). An explicit `min_length` argument
  still pins an absolute bound.
- **Breakpoints**: every curve track carries `breaks` —
  `[row_a, col_a, row_b, col_b]` pairs marking where consecutive
  along-curve samples are farther apart than one legitimate follow
  step (`FOLLOW_STEP + FOLLOW_SEARCH`). A normal step can move at
  most that far, so anything wider brackets a stretch that was
  extrapolated, never measured. Read off the SAMPLE spacing, not a
  per-point flag: curve merging reorders and joins points, and a flag
  mislabels across joins (measured during development — a flag-based
  first attempt put a break at the wrong end of the gap). The
  follower emits NOTHING between the two ends of a break: the
  prediction advances, but no point appears until the follower lands
  on light again.

**Replay outcomes on the existing fixtures** (all Python reference;
engine agrees to parity tolerances):

- Ball (`captures/step5-ball/`): 9 → 11 tracks. The two ball arcs
  (ids 1,3: 315/331 px, width 5, peaks 43–44) unchanged; wall tracks
  still END at the ball silhouette (the silhouette gap is beyond the
  policy — those get closed by step 10's identity, not by the
  follower); and short wall segments (134–195 px, left of the ball)
  that the 240 px rule deleted now survive with honest peaks 16–23.
- m4 wall (`captures/m4/flat-*`): 3210 points at 200 mm (step 8:
  3206), 250 mm 3110, 300 mm 2824; all seven identities, ~450 points
  each, positions unchanged within parity.
- BENCH-03 cell E: the line at column ~610 that step 8 replayed as
  three split tracks is now ONE track (rows 1–952) — the mid-frame
  occlusion jumps are inside the widened tolerance and get jumped,
  recorded as 93 small breaks (the follower lost and re-found the
  line repeatedly in that dim cell; each jump is 1–2 steps of
  extrapolation, honestly recorded). The fully occluded lines still
  refuse to bridge.

**Tests.** Rust: `follow_crosses_an_occlusion_break_and_records_it`
(one track, one recorded break spanning the gap, no point inside it,
both sides present) and `segment_minimum_length_is_measured_in_line_widths`
(same short run: kept narrow, dropped wide). Python↔Rust parity:
`test_an_occlusion_break_is_one_track_with_one_break_both_ways` —
both implementations report the break at the same place within
0.5 px. Parity comparator: `breaks` tiered at the 0.5 px tracer
tolerance (its floats are tracer-produced sample positions, not
phase-boundary state; the tiering is a loosening for that key only).

**Suites** (after `maturin develop --release`): Rust 191 passed
(3 ignored) + integration 6, Python tools 435 OK (2 skipped), GUI 298
OK (15 skipped).

**Known limits, stated.** (a) `breaks` counts re-acquisitions after
even 1–2 missed steps (cell E: 93 on one line) — the number is a
speckle-quality signal as much as an occlusion signal; the
downstream consumer must care about WHERE breaks are, not HOW MANY.
(b) arc length inflates with centroid jitter on very wide soft
ridges (measured: a 28 px sigma-4 blob reports arc ~65), so the
8-width rule is lenient toward wide blobs — the width itself is the
honest discriminator if that ever matters. (c) Breaks are computed
from samples sorted by (row, col); for a curve that turns back on
itself (hook), consecutive sorted samples can sit at the turn —
distance stays small there, no false break observed in the fixtures.

## 2026-12-05 (latest) — the exposure lock is removed by operator decision; the settings gate compares experiments, not brightness

**The ruling.** The operator states, from bench experience, that the
light on the target tracks the IR exposure slider (property 2026,
10..3000) directly on this unit, that BENCH-02 already ran whole
calibration cycles at 300, and that locking scenes to a calibration's
exposure makes no sense. Implemented same day. The GUI never had the
lock — its exposure slider already writes 2026 to the Pika; the lock
lived only in `reconstruct`'s settings gate, which compared every
shared property including 2026 and refused a scene over an exposure
difference.

**What changed.** `settings_match` (engine and prototype) now exempts
key `2026` from the equality: preset and every emitter gate both
sides report must still match. The same exemption reaches the three
places that compared whole signature strings for set-dedup:
`fit_distance` (via a new `_settings_key`, which drops exempt keys for
equality while the full signature stays what is recorded and
reported), `build_calibration`'s pooling check, and the calibration
stamp — which previously went *empty* (switching the whole gate off)
when captures differed at all, and now keeps one representative
signature when the captures are one experiment at different
brightness. Per-camera calibration merges get the same rule.
Mechanism note, stated honestly: the bench evidence shows the scene's
light tracks the slider (BENCH-02 measured pattern contribution
0.79 levels near exposure 200 against 7.19 at 3000); whether that is
the laser's drive or the sensor's integration time is not
distinguished by any measurement here — the operator says drive, and
for signal amplitude it does not matter which.

**What is exempt is equality, not physics.** The depth model's
exposure sensitivity has never been scored cross-exposure: no
calibration on disk was ever scored against a scene taken at a
different exposure. BENCH-09 is re-scoped from a permission gate into
the measurement that prices the exemption (tolerance unchanged, still
fixed before any reading: worst cross-exposure error ≤ the m4
holdout's 10 mm). Pass: honest across the slider, the live loop may
choose exposure. Fail: the exemption stands only inside the band that
passed, and wider coverage means calibrate-per-exposure.

**Tests.** Rust `settings_agree_on_what_both_report_and_only_on_that`
gains both halves of the rule: a scene at exposure 300 matches a
calibration stamped at 1000, and a moved emitter gate (192: 0 vs 4)
still refuses. Python: `test_exposure_alone_does_not_split_an_experiment`
(fit pools 300 and 2000 runs, status fitted, no mismatch list), and
the two doctrine tests that used exposure as their mismatch driver
(`test_a_fit_across_runs_at_different_settings_says_they_differ`,
`test_settings_that_move_mid_sweep_are_said_at_the_placement`) now
drive the mismatch with a gate write instead, which is what the rule
actually turns on.

**Verified at the layer that matters.** Replay of the logged live
recording `debug_logs/live-2026-12-04-161043/frames-49-161108` with
the scene read back at exposure 300, against the m4 calibration
stamped at 1000: the gate lets it through and the result is
identical to the same-exposure replay — 2,890 out-of-range samples,
median estimate 160.8 mm handed to the gauge. (The frames were taken
at 1000, so this proves the gate's behaviour, not the physics; the
physics is BENCH-09.)

**Suites.** Rust 193 passed (3 ignored) + 4 + 2; Python tools 438 OK
(2 skipped); GUI 313 OK (15 skipped). Engine rebuilt with
`maturin develop --release` before the cross-language runs.

## 2026-12-05 (latest) — first shaped-scene live session: the tracer follows the folds; the NAMING breaks

The operator scanned a new target (session `live-2026-12-04-182316`,
77 s, 148 windows, m4 calibration validated). Result: **10 clouds**
(741-2179 points, 7/7 lines matched) and **138 refusals - every one
an identity refusal** naming line-7 upward, never a range refusal.

**The scene** (replayed from the 6 surviving recordings): a large
FACETED object filling the upper half of the frame in front of the
wall. The fan lines kink sharply at horizontal surface edges (frame
rows ~150 and ~370), the between-kink segments shifted up to ~60 px
from the wall lines; below row ~490 the wall lines run straight and
evenly spaced. No 9-13 px doubled clusters this time - unlike the
phone session, there are no ghost companions. The extra tracks are
the SAME seven physical lines SPLIT at creases and silhouettes: the
six surviving windows trace 9-10 tracks for seven lines (histogram
over all 138 refusals: 1-6 identities beyond line-6 per window, one
window fragmenting into 18 extras).

**What worked.** The step-8/9 detector and follower did their job:
the traced image shows tracks running the zigzags - over the folds -
coherently, with full-height wall tracks at 970-997 px arcs and
peaks 157-238. The 10 clouds are the windows that happened to see
only seven tracks.

**What broke.** Rank identity. `reconstruct` refuses the whole
window when any track's rank has no calibration fit, and on a shaped
scene rank is not a name - a line that zigzags over three planes
arrives at ranks the calibration never saw. This is the documented
failure mode ("a traced identity is the line's rank across the
frame, which names one physical line only while the same set of
lines is visible") meeting its first real scene. Step 10 (per-track
identity at the track's own depth) has its strongest exhibit: 138
refused windows of a scene whose lines the tracer already follows.

**Gauge note, stated honestly.** Those windows left the distance
gauge blank, correctly: identity refusal happens before any
inversion, so there is no `depth_estimates` to hand over. The
gauge fix covers range refusals; a scene refused at identity has
genuinely measured no distance. Whether it should show anything at
all there is a design question, not a bug.

## 2026-12-05 (latest) — Step 11 scorer built; re-scoring the old ball capture, curves returns a 40 mm sphere and lines returns nothing

Step 10 closed identity, so BENCH-07's capture can now be *scored*
against the ball's known shape instead of just chased through the kill
chain. What changed, and what it said.

**The scorer (`tools/pika_shape_test.py`), tolerances fixed in its
docstring before any reading.** Three shapes: sphere (cluster >= 30
inliers within 0.5 mm; radius within max(1.5 mm, 10%) - a shape check,
not a metrology check, because the lateral scale is unaudited; front
pole within 10 mm of tape), cylinder (circle fit in the horizontal
(x,z) plane, axis from the y extent - the tube is stood vertical on
purpose), and step (two clusters >= 50 points, medians apart by the
known step within max(5 mm, 3%), and <= 2% of the cloud strictly
between the planes, each plane's own tilt measured as its p95 thickness
plus 2 mm). The step gate scores the step 9 breakpoint policy AS
OUTPUT: samples in the gap band can only come from an interpolating
tracer. Five synthetic tests pin all three, including a negative that
catches fabricated in-between points.

**XYZ plumbing.** The fixture calibration now carries intrinsics, so
reconstructions emit x_mm/y_mm instead of empty columns: `--intrinsics
resources/pika_stereo_store.json` is accepted by `load_intrinsics`
(store schema, takes the ir_left node, camera named in the artifact).
Recorded in the code: the store's cx (645-648) and the 4027
depth-intrinsic cx (518) disagree by 128 px; neither is audited
laterally, and a mixed-stream fan fit is one image geometry anyway.

**The first score (diagnostic: the 2026-12-04 capture, keyed
placement, no new bench time).**
- lines tracer: 158 points, ZERO in the taped front band - the band
  tracer still produces no ball at all.
- curves tracer: 787 of 1,018 points in the band; sphere **R = 19.63 mm
  against the known 20 mm**, **204 inliers within 0.5 mm**, front pole
  165.9 mm against the keyed 175 (inside the 10 mm gate; the m5-sweep
  distances are keyed, not tape-read).
That is the first time this pipeline has returned the shape of a
non-flat object, and it says curves pass / lines fail on the same
frames - exactly the evidence the step 7 tracer decision waits on,
modulo the operator run (BENCH-07 part 2, numbered procedure added to
the protocol: fresh taped capture in 200-280 mm, optional tube and box
for the cylinder/step gates).

**Method finding: a free sphere fit is not a shape search.** Kasa
re-seeded on its own inliers converged on a R = 50 mm attractor built
from the silhouette-blend tail (pixels where the arc grazes into the
wall behind carry intermediate depths - a smooth contamination, not
random noise). The scorer now seeds from the reconstruction's own
nearest apex (pole-median and paraboloid seeds, best attractor by
inlier count) - legitimate only because the procedure claims the ball
is the nearest thing in frame, and that claim is written in the
procedure.

Tests: ShapeScoringTests x5; full tools suite green (see below).
Unresolved: the part 2 bench verdict (operator run); the 9.1 mm
pole/tape gap needs the honest-distance walk to become a statement
about millimetres rather than about keyed placements; BENCH-04/05-style
tube and box targets are optional in the procedure but not captured.

## 2026-12-05 (latest) — BENCH-07 re-run refused on a real line 7; the old ball decode carries an alias; BENCH-10 written

The re-run at ~180 mm refused. Diagnosed from the capture on disk, no
new bench time, and the answer is not a code fault.

**The decode works; the naming runs out.** The multi-surface walk on
`captures/bench07-rerun/ball-lit` separated the two surfaces cleanly -
wall at median 238.6 mm (tracks 0,2,4,6 -> lines 1,2,3,6) and the
ball face at median 283.9 mm (tracks 1,3,5 -> lines 1,2,3) - 7 of 8
tracks matched by position. The eighth track (cols 905-927, arc 617)
is a genuine **physical line 7**: at 180 mm the ball scatters the
eighth DOE line into the sensor's field, and every m5-sweep flat
capture at 150-300 mm traces exactly 7 tracks. The calibration never
saw line 7, so it cannot name it, and the refusal is the identity
rule doing its job. Same mechanism, same cause, as the 138
shaped-scene live refusals.

**Correction to the old step5-ball result.** Re-running that
capture's decode showed round residuals of 66.6 and 42.9 px - inside
the per-point 20 px tolerance, but not by any honest naming. The
track near mid 877 was named "line-6 at 350 mm"; by the line/depth
alias relation that image position is where line 7 sits at ~350 mm.
The "matched 11/11" headline is partly an alias naming. The sphere
score stands as a diagnostic (it lives in the front band, and the
placement was keyed anyway), but the wall half of that cloud was
mislabelled. Fitting line 7 should name it truly and collapse the
residuals; that is now a falsifiable expectation of the walk.

**BENCH-10 written** (`docs/PIKA_BENCH_PROTOCOL.md`): the
honest-distance walk - flat wall, no ball, >= 4 distinct tape
placements (150/200/250/300/350 at exposure 300), distances typed AS
READ (BENCH-02's rule; this time the artifact gets written, because
the distances are honest), fitted **per camera by tag** with
store intrinsics, curves tracer. Gates fixed before readings:
per-camera holdout <= 10 mm; the artifact names >= 8 lines per
camera AND the lines-traced count is equal at every placement (a
placement that clips the fan is retaken - this gate also decides
whether the ball scene's line 7 is reachable from flat-wall
captures at all); fitted range spans 150-350 mm; >= 3 fit distances
plus holdout per camera. Both drivers already exist
(`pika_collect_distance.py`, `pika_depth.py --per-camera`). The
BENCH-07 part 2 verdict runs against the walk's artifact.

Unresolved: whether the flat wall at any pose shows 8+ lines (the
ball scene showed 14 observed lines per observation, the flat walls
never traced more than 7 - if the walk's line gate fails, the scene
needs a wider fan view, and line 7 stays unnamed either way); the
walk itself; then the ball re-run at a taped distance, expected 8/8
and scored.

## 2026-12-05 (latest) — BENCH-10 mid-walk: the fan is wider than seven lines, and the sweep's count gate was stricter than the fit

The walk is on the bench: 150/200 mm and their repeats captured,
tape readings exact (0.0 mm deviation on every placement). flat-250mm
traced 8 identities where 150/200 traced 7 and the collect tool
refused it. What the frames actually say, measured that night:

**The DOE fan is wider than the strong seven - on the flat wall, at
every swept distance.** Raw frames (uint8; an intermediate reading
of "1000+ level peaks" was me misreading the 8-bit stream as u16,
withdrawn) carry a second set beyond the strong seven: 793/879/966/
1052/1139 at 150 mm, 792/878/966/1054 at 200, 740/827/915/1004 at
250 - at 20-46 levels where the strong seven sit at 69-188. That is
the other camera's view of the fan (BENCH-03 cellA's 782-1126 set),
drifting across the frame edge with distance. So equal identity
counts across placements was not a property of this bench.

**The gate's premise measured false.** The refusal message claimed
"the fit will refuse the sweep". The fit that runs now decodes
identity by position (increment G), and it took the 7-vs-8 sweep on
the spot: per-camera artifact from the five bench10 captures, 7
lines named per camera, intrinsics carried, and its only honest
complaint was the 250 mm holdout sitting outside the 150-200 fitted
range of an incomplete sweep - nothing about counts. The count gate
was demoted to a stated note at the placement (an aiming slip looks
the same from the frame; the operator keeps the choice to retake
one run) and the sweep continues to the fit's holdout, which is the
gate that was always real. Tool test rewritten to pin the new
behaviour; the resume test's refusal switched to an axis misread,
which stays fatal.

**Why the auto threshold moved the count at all:** it resolved to
17.4 / 10.5 / 3.5 levels at 150 / 200 / 250 mm. The fit command in
the procedure now pins `--min-signal 12` - fixed from the measured
spread (phantom ridge 6.4; outer set 20-46; strong seven 69-188),
not tuned after the fact.

Open, for the artifact to answer rather than guessing: whether the
28.6-level line at 915 in one 250 mm stream is a dim line 7 (the
left grid's eighth slot sits near 910) or the other set's member -
the ball scene's unnamed 905-927 track is exactly there. The
artifact's `refused_lines` will say which lines the walk could not
name; that is the honest limit of flat-wall coverage, and anything
past it belongs to the two-channel gate (Milestone 12 item 7), not
to another sweep.

Tests: full tools suite 421 OK (9 skipped). Bench resume: rerunning
the walk re-measures flat-250mm from the frames on disk (no
re-taping) and continues to 300/350.

## 2026-12-05 (night) — BENCH-10 walk validated; the line-7 blocker is gone

Ten tape-read flat captures 150-350 mm with repeats, exposure 300.
Step 6's per-camera fit (`--per-camera --tracer curves --min-signal
12 --holdout-mm 250`) scores: holdout rms 2.30-2.62 mm per camera,
fitted range 150-350 (answering 110-390), seven lines per camera,
`refused_lines` empty on both. All four gates pass; verdict
recorded in the protocol: **walk validated**.

Two findings the gates don't show: the flat wall names seven lines
per camera at every distance - line 7 is a permanent absence, not a
clipping accident (the outer-set ridges are the other camera's
grid); and the old keyed-"180 mm" ball sits at ~275 mm in every
calibration, so that placement number was never trustworthy.

The payoff demo, run offline on the capture that motivated the
walk: `captures/bench07-rerun` through the new artifact - traced 8,
matched 8 by position, reconstructed, zero problems; the wall at
~427 mm honestly rejected out-of-range instead of poisoning the
scene. The refusal is resolved by multi-surface identity, not by
naming an eighth line.

The collect tool's own fit step (`pika_scene.py --fit`) still
refuses on counts - it is the legacy single-camera consistency
check, not the bench gate; the protocol now says so where the
operator will hit it.

Next: BENCH-07 part 2 fresh taped run against this artifact, then
live shaped-scene qualification (the 138 refusals and the
out-of-range 23/55 both ride on it).

## 2026-12-06 (latest) — BENCH-07 reconfirm: the ball was there; the scorer's free Kasa was the problem

The operator's fresh 200 mm reconfirm scored NOT confirmed (R=487, 0
inliers at the taped pole). Diagnosis ran offline for a long time before
the operator said the quiet part: the ball is visible in BOTH cameras'
frames, and the curved sublines are the sheet cutting the sphere. What
the diagnosis actually showed, in claim order:

- **Observed**: the capture interleaves the two IR cameras, strictly
  LRLR, 16/16 per recording (tags 3084/3340); the scene tool pairs one
  camera's lit buffer with the other camera's ambient buffer. Every
  capture in this project carries the flaw, rerun-1/4 included. Rerun-4's
  pass stands but is re-verification-needed; the pairing fix is next.
- **Observed**: per-camera scenes rebuilt from the tags; the IR_L view
  decodes through IR_L's own calibration half, the IR_R view is refused
  by IR_R's half (tag->camera coupling is 14/2 at 200 mm; open item).
- **Derived**: the curved tracks ARE the wrap. Projecting the true
  40 mm circle at the taped pole through the calibrated planes lands on
  the traced arcs within 1.0-5.2 px (line-4/track-6: 1.0 px).
- **Observed**: ray-plane intersection of the three wrap arcs puts the
  points 17.9-20.8 mm from the anchored centre (median 20.13): the decode
  was never the problem.
- **Observed, and the real bug**: a free Kasa sphere fit is
  ill-conditioned on exactly this data. On the taped band (wall + wrap
  mixed) it returns R=487-1876; on a planar wrap it is rank-deficient
  (every sphere through the circle fits, Kasa picks noise). Two ad-hoc
  probe bugs of my own (sphere-fit centre factor, gradient ascent) hid
  this for a session.

Shipped: `pika_shape_test.fit_sphere` now searches the CENTRE on a
coarse 6 mm grid with the radius fixed at the known diameter, scores by
0.5 mm inlier count, tie-breaks on the taped pole, refines at 1 mm; the
free Kasa runs on the inlier set only and carries the radius gate when
the inliers are non-planar. A planar wrap reports the radius as not
verifiable from the data - honest, and the known-R search fixed it by
construction. Gates unchanged: >=30 inliers at 0.5 mm, radius within
max(1.5 mm, 10%) when verifiable, pole within 10 mm of the tape.

Results, same capture, same gates: reconfirm-200 **True** (247/314
inliers, Kasa R=20.06 on inliers, pole 194.0 vs tape 200.0); rerun-4
**True** (73/2149 inliers, Kasa R=21.07, pole 205.0 - stricter count
than the old 332 because 0.5 mm at known R is the stricter gate);
synthetic cap and wall controls unchanged. New pin test: narrow wrap
ring alone must score ok. Suite 423 OK (9 skipped). No Rust mirror
needed: the scorer is Python-only; `pika_reconstruct.rs` carries no
sphere code (checked).

Carry-forward: the lit/ambient pairing fix (next step); the -2..-3 mm
short bias (pole 194 vs 200 is inside it plus conditioning); the 128 px
intrinsics disagreement; `tape_mm` still unwired in the Rust live
pipeline; IR_R half refuses its own view.

## 2026-12-06 (latest) — the pairing fix was tried and REVERTED; the scorer's coarse grid was the real reconfirm bug

`observations()` groups each recording's buffers into periods of two and
labels them lit/ambient by level split. On a dual-camera run those two
buffers are the two IR cameras (tags 3084/3340 strictly interleaved), so
every "difference" was camera-A-minus-camera-B and the control mean was
the standing cross-camera offset (the r=0.86 repeating image the old
docstring measured). A per-tag pairing was implemented and scored: both
ball captures passed under it (reconfirm 177/920, rerun-4 73/2153, the
lines 7-9 refusal gone). But the walk's per-camera calibration rebuild
through the same path **refused**: IR_L's fit then saw horizontal and
vertical lines in different captures ("one calibration cannot be stated
in two axes at once"). (The diagnosis written here at the time - that
per-tag scenes expose mislabeled-tag frames' other-camera content - was
**retracted** on 2026-12-06: the two cameras share one fan, so there is
no other-camera content to expose; see the fourth section below. The
refusal's real cause is unexplained; the leading suspect is the tracer's
behaviour on full-line per-tag patterns, a hypothesis.) Per the control
rule the branch was reverted; `analyze` keeps the period difference with
a comment naming the experiment, and the per-tag helper went with it.
What stayed:
`camera_tag_of` now lives in `pika_replay` (one implementation, `pika_depth`
delegates) - the no-control walk rebuild is bit-for-bit the old artifact's
numbers (holdout rms 2.297/2.592/2.324/2.619 mm, all per-line stats
identical; the old file says `scored` where a fresh build says
`validated` only because it predates the tolerance gate).

The revert exposed the actual reconfirm-200 failure: `fit_sphere`'s 6 mm
coarse grid is too coarse for a thin wrap. Measured on the reverted-path
scene: true centre holds 141 inliers at 0.5 mm, its nearest grid cell 36,
while a flat strip's cell scored 51 and won - the scorer returned a false
sphere (pole 167.0, Kasa R=13.67, verdict False). Fixed by refining the
top five coarse cells at 1 mm and taking the winner after refinement.
Now: reconfirm-200 **True** (263/312 inliers, Kasa R=20.05, pole 194.0
vs tape 200.0); rerun-4 **True** (73/2149, Kasa R=21.07, pole 205.0);
the historical cloud unchanged (247/314, R=20.06). Pin test added on the
real cloud fixture (`tests/fixtures/reconfirm200_band.csv`); suite 424 OK.

Still open, said out loud: the BENCH-10 walk cannot be rebuilt through a
per-camera scene path (the per-tag rebuild refuses on the axis check;
cause unexplained - the "gate frames by content" idea that was written
here has been retracted, see the fourth section below); IR_R still
refuses its own view; the -2…−3 mm short bias, the 128 px intrinsics
disagreement and the unwired Rust `tape_mm` carry forward.

## 2026-12-06 (latest, second) — the content gate was tried and reverted: the two cameras' grids are not on one axis (claim refuted by the third section below)

The per-frame content gate (route each frame to the camera whose
provisional grid explains its line centres) was implemented in
`summaries_by_camera` and failed on the walk's own captures. Measured on
`flat-250mm`, frame 0, per-tag difference: `measure_pattern` finds **no
lines at min_signal >= 6** (123 noise "centres" at 1.0); the row profile
peaks in one contiguous blob at columns 550-631; the **column** profile
shows the real grid - rows ~291/380/469/641/731/823, ~90 px apart, i.e.
a HORIZONTAL line grid - while the artifact's axis says vertical and the
period difference measures vertical. So the per-tag pattern carries the
OTHER camera's grid orientation, the column-centre matcher measures
noise, and every frame was dropped (gate note: dropped 15-16, flipped 0
on all ten captures; the fit then refused on the empty groups).

## 2026-12-06 (latest, third) — the orthogonal-grid hypothesis is refuted; the gate's real blocker is the per-frame detector (superseded by the fourth section)

Tested the hypothesis from the previous section directly, with the
project's own discriminator (`pika_scene.line_axis`), on the per-tag
difference of every frame of all ten walk captures and both ball tags:
**every one measures 'vertical'** (10–16 of 15–16 per capture, both
tags, ball included). The two cameras do not project orthogonal grids;
the artifact's single `axis: vertical` claim stands. The "horizontal
grid" reading that started the hypothesis was a probe misreading (the
row profile's bright band at rows ~550-630 read as line rows).

What survives as the gate's blocker, sharper than before: `measure_pattern`
finds **no lines at min_signal >= 6 in the per-tag difference** on frames
the scene pipeline traces fine through the period-difference path (123
dense noise centres at 1.0). So the gate cannot use the simple column
matcher; it would need the ridge/curve tracer (`trace_curves` /
`follow_curves`) per frame, which is a larger change than a gate and is
left unresolved. (Superseded by the next section: the gate is not hard,
it is impossible - and the detector failure above has a mechanism.)

## 2026-12-06 (latest, fourth) — one shared fan: the content gate is impossible, and the "leak" premise dies

Observed, two probes on the walk captures and the ball captures:

1. The per-tag difference of every frame shows the **same seven line
   columns at the same amplitudes under both tags**: flat-250 gives
   291/381/469/555/641/731/823 (peaks 11.7-19.3) under tag 3084 and
   under 3340; flat-150 gives 173/262/349/433/514/603/693 under both.
   One DOE fan (the vendor manual's single projector) illuminates both
   IR cameras; the parallax between them is under one pixel at the wall.
2. Each observation's `ambient` buffer is the **other camera's** frame
   (tags (3340,3084) and (3084,3340) strictly interleaved, all captures
   checked). So the historical period difference `lit - ambient`
   subtracts two views of the same fan: what it leaves is the line
   **edge residual**, not the line. Derived: that is why the scene
   pipeline's ridge tracer (which follows gradient structure) works on
   it while `measure_pattern`'s centroid matcher does not - the
   per-tag difference against a laser-off control shows the full lines
   (max 167) and the column profile sees all seven peaks, but
   `row_profile`/`measure_pattern` still find nothing at min_signal >= 6
   on it.

Consequences, in order of how much they undo:

- The **content gate is impossible**, not merely hard: with a shared fan
  there is no positional signature that separates the cameras, so no
  content can route a frame. The 14-of-16 measurement that fed the
  "route by content" idea was meaningless (both "contents" are the
  same); the tag is the only camera identifier and is content-consistent
  by construction. `summaries_by_camera`'s docstring now says so.
- The **"per-tag scenes leak other-camera content" premise is false**
  and is retracted wherever it was written (the 2026-12-05/06 entries
  below this one that assert it). The per-tag pairing experiment's
  failure on the walk control is therefore **unexplained again** - it
  was not leakage; with the new facts the likely suspect is the tracer's
  behaviour on full-line per-tag patterns versus edge-residual period
  differences, but that is a hypothesis, not a measurement.
- The artifact's `axis: vertical` stands (line_axis: 'vertical' on
  every per-tag difference, all captures, both tags, ball included).

State unchanged: `summaries_by_camera` is the historical tag grouping;
the walk rebuild is bit-for-bit the old artifact (holdout rms
2.297/2.592 IR_L, 2.324/2.619 IR_R); suite 424 OK; ball verdicts
reconfirm-200 True 263/312 R=20.05 pole 194.0, rerun-4 True 73/2149
R=21.07 pole 205.0.

Reverted: `summaries_by_camera` is back to the historical tag grouping
(docstring names the experiment); the walk rebuild is bit-for-bit the
old artifact again (holdout rms 2.297/2.592 IR_L, 2.324/2.619 IR_R,
identical to four decimals). Suite 424 OK. The ball captures' verdicts
are untouched by any of this (they score against the old artifact with
the fixed scorer: reconfirm-200 True 263/312 R=20.05 pole 194.0;
rerun-4 True 73/2149 R=21.07 pole 205.0).

## 2026-12-06 (latest, fifth) — BENCH-07 part 2 verified end to end at the scorer CLI; the IR_R refusal is stale

The scorer CLI (`tools/pika_shape_test.py --analyze ... --front-mm 200`,
the layer the operator's verdict comes from) run against
`depth_calibration_bench10_percam.json`:

- reconfirm-200: lines tracer refused (9 tracks vs 7 fitted lines);
  curves tracer 2404 points, 312 in the taped band, **263/312 inliers at
  known R=20.0, Kasa R=20.05, front pole 194.0 vs tape 200.0 - VERDICT
  sphere ok**.
- rerun-4: lines refused (8 tracks); curves 2528 points, 2149 in band,
  **73/2149 inliers, Kasa R=21.07, pole 205.0 vs tape 200.0 - VERDICT
  sphere ok**.

The curves numbers reproduce the historical clouds exactly, so the
verdicts do not depend on which build of the cloud scored them.

Two carried claims retire here:

- **"IR_R's calibration half refuses its own view (0 points)" is stale.**
  Measured on reconfirm-200 with `--tracer curves --min-signal 12`: both
  camera halves reconstruct 2344 points, 11 matched lines, no problems.
  (The 0-point run that looked like a refusal was the DEFAULT tracer's
  scene, which traces line-7/line-8 the artifact has no fit for; the
  scorer's curves scene is the one that passes.)
- The default-tracer refusal is not a defect to fix: the lines tracer
  reports 9/8 tracks where the fan has 7 lines; the extra tracks are
  spurious ridges, and the scorer tries lines first and reports the
  refusal honestly before curves passes.

Still open, said out loud: the per-tag rebuild's axis refusal remains
unexplained (its code was reverted uncommitted; the per-tag patterns
measure 'vertical' at every threshold tried, so the refusal cannot be
reproduced from the data - the experiment's internal pattern construction
is the untested suspect); the -2..-3 mm short bias; the 128 px
intrinsics disagreement (store cx 645-648 vs depth-intrinsic cx 518);
`tape_mm` still unwired in the Rust live pipeline.

## 2026-12-06 (latest, sixth) — the live-tape wire and the 128 px cx: both need the operator, said plainly

Live tape wire: the Rust engine (`pika_reconstruct` pyfunction,
`reconstruct_scene`) and the GUI worker (`LiveReconstructWorker.
reconstruct`) both accept `distance_mm`; the offline preview passes the
scene's own `distance_mm`. The live window does not: `app.py`'s
`live_reconstruct_requested.emit(...)` passes `None` for distance, and
the window has **no operator tape input anywhere** (no `tape`/`front_mm`
field in `gui_python/`). Wiring it needs an operator-facing field -
placement and gating are an operator decision, not a code decision.

128 px cx: store `ir_left.cx=644.66`, `ir_right.cx=648.30`; the
device's own depth-IR intrinsics say cx=518.16 (progress.md:3084).
Derived: the walk's depth holdout (2.3-2.6 mm) is **blind to cx** - cx
enters only `to_xyz`, not `depth_of` - so the holdout cannot audit it.
An cx error shifts every X by a constant `dcx * Z / fx` (~25 mm at
300 mm for the 127 px gap) and preserves spacing, so a rule's spacing
cannot audit it either; `captures/m5-lateral/` holds no absolute
lateral reference. Auditing needs either the device file
(`/data/camparam*`, read with `--read-device-file`) or a new capture
with a laterally referenced target. Unresolved, awaiting the operator.

## 2026-12-07 (latest, seventh) — the live tape wire is in, and the cx audit's device-file route does not exist for the Pika

The sixth section asked the operator for two things. The tape one is now
built; the cx one turned out to have no device-file route on this scanner.

**Done — the live tape wire.** `CameraPanel` carries a `Tape (mm)` line edit
next to `Reconstruct live 3D`; `CameraPanel.pika_tape_mm()` reads it at emit
time and returns `None` when blank or not a reading a tape could have said,
via the one shared rule `pika_scene.tape_reading_from` (new public wrapper
over `_usable_distance`, so blank/garbage/negative/inf/nan are refused the
same way everywhere a tape is typed; BENCH-02). `_offer_live_reconstruct`
sends that reading in place of the hard-wired `None`, the worker passes it
whole through `pika_preview` to the engine, and `debug_logs/.../log.jsonl`
now carries `tape_mm` on every result line — null when the field was blank —
so a log says whether a result was tape-anchored. Pinned: `tape_reading_from`
behaviour in `PikaSceneTests`, the field in `PikaTapeFieldTests`, the worker
wire in the same class, and the log line in `PikaLiveReconstructionTests`
(200.0 typed appears as `tape_mm: 200.0`; blank as null). Tool suite 425 OK,
GUI suite 315 OK offscreen.

**What is NOT pinned:** the emit line itself (`_offer_live_reconstruct`
reading the field into the emit) is one line and untested — the field and the
worker ends are tested, the middle is not. The window has not been launched
on hardware with a tape typed: PyQt6 runs only in `.venv` offscreen here, and
the operator-layer claim ("the live walk anchors to my tape") stays the
operator's to confirm on the bench: type 200, reconstruct live at a 200 mm
ball, and the walk should place the sphere instead of walking it inside out.

**Observed — the cx audit's device-file route is POP4-only.** The device on
USB is the Creality Pika (`2bc5:0c0b`); `build-test/all3dscan
--read-device-file` names `Revopoint POP4 2207:110c` and finds nothing. The
XU file channel (`libuvcReadFile`, RE_NOTES §"File channel") was recovered
from the POP4's `lib3DCamera.so`; no Pika equivalent is implemented or
pinned, and CLAUDE.md forbids sending commands not recovered from a
vendor-gated function. So `/data/camparam*` is not reachable on this scanner
and the carried audit route through it is closed, not deferred.

**Derived — the two cx values are not a contradiction, they are two records.**
The store's IR_L cx 644.659 (and IR_R 648.299) is the opcode-25 laser-mode
camera model *with distortion coefficients* (k1 0.093, k2 −0.724, k3 0.893,
variant A at 0x400), read by `tools/pika_param_store.py`. The cx 518.157 is
from **4027 `OB_RAW_DATA_ALIGN_CALIB_PARAM`**, the IR↔RGB alignment record —
a different calibration for a different purpose, also labelled 1280×960.
Which one matches the frames `pika_depth` reconstructs is still open, and the
store's is the one the decoder uses; the disagreement would shift every X by
a constant `dcx·Z/fx` (~25 mm at 300 mm) while preserving spacing, so the
depth holdout (2.3–2.6 mm) and rule spacing cannot separate them. **Unresolved:**
a laterally-referenced capture (a ball at a known X, or a step edge at a known
lateral offset) is the only bench-side way to settle it. The Pika's factory
numbers are already in hand from the store; what is missing is a lateral
absolute reference, not a file.

## 2026-12-07 (latest, eighth) — the live view's latency was the reconstruction; the engine lost half its job, and the probe that measures it found an ordering anomaly

The complaint was "the live view is still sluggish and unresponsive", and the
question was which of two things it is: reconstruction delay, or the app's own
frame rate. Both were measured, in one place, on the machine the user sits at.

**Observed, from the session logs.** The latest three sessions' `log.jsonl`
carry 229–361 result events each; median recon 0.42–0.47 s; results arriving
exactly every 1.00 s; engine busy ~86% of the time. **Observed, from
`scratchpad/latency_profile.py` and `scratchpad/stage_times*.py`** against a
real live recording (`debug_logs/live-2026-12-05-011924/frames-56-012113`):
assembly, `cloud_from_points` and `distance_sample` are ~0.000 s; the engine
call is ~0.49–0.51 s, and essentially all of it is `pika_summary::summarize`,
scaling linearly with the period count (~40 ms/period). **Observed, from
`perf record -e cpu-clock`** (the default event is refused here,
`perf_event_paranoid=2`): `blas_thread_server` 36% of samples, the p99 sort
17%, `Gray::transposed` 8–17%, `convolve_axis_multi::<f32>` 7–15%,
`grays_from_frames` 5–10%.

So the answer to the question was: reconstruction. Not app FPS — the feeds,
the cloud and the mesh all live on their own threads, the engine's heavy phase
runs `py.detach`ed, and the GUI thread's per-frame work is two image draws and
some labels.

**What was changed, each step measured after it** (`scratchpad/stage_times.py`,
medians over a 32-buffer recording; reconstruct = whole `pika_reconstruct`):

- `gui_python/main.py` and `gui_python/app.py`: pin `OPENBLAS_NUM_THREADS=1`
  / `OMP_NUM_THREADS=1` before numpy loads. The 36% of BLAS spin threads was
  scheduler noise stealing cores, not work; pinning it did not move wall time
  (Observed) but removed 12 threads fighting the rayon pool for cores.
- `engine_rust/src/pika_summary.rs::signal_level`: the p99 is two
  `select_nth_unstable_by` partial selections, not a full sort, and the loop
  runs on rayon. Pinned by `the_level_picks_its_order_statistics_exactly_as_a_
  sort_would`, which now also exercises the non-integer fallback.
- `engine_rust/src/pika_summary.rs::summarize`: the control subtraction is the
  only place that mutates the patterns, and the live path passes no control, so
  on that path the slices are borrowed instead of copied a few hundred megabytes
  of f64 per job; same for the lit phase when nothing is selected out.
- `engine_rust/src/pika_tracer.rs::Gray::transposed`: blocked 32×32 tile,
  loaded row-contiguous and stored column-contiguous, and uninitialised rather
  than zeroed (the tile loop writes every index). Pinned by
  `the_blocked_transpose_is_the_transpose` against the index mapping on
  shapes that straddle tile edges both ways. The first tile attempt strided the
  *writes* and measured no better; the fix was putting the contiguous side on
  the destination. The first uninitialised attempt re-wrapped the pointer with
  `from_raw_parts` while the storage Vec still owned it: tcache double free,
  caught by the test suite, fixed with a transmute.
- `engine_rust/src/pika_summary.rs::signal_level`, again: a live pattern is a
  difference of two 8-bit buffers, so every value is an integer in [-255, 255]
  and the level is a 511-bin histogram; anything not an integer in range (a
  control mean subtracted off) falls through to the selection path. The
  per-observation million-float Vec was a third of the job.
- `gui_python/app.py`: `LIVE_RECON_GAP_S` 0.4 → 0.25, the same reasoning that
  took it from 0.8 to 0.4: the floor only ever existed to leave the GUI thread
  time after a Python trace holding the GIL.

Measured, before → after, reconstruct medians: n=16 periods 0.598 → 0.326 s;
n=8 0.326 → 0.171 s; n=4 0.168 → 0.137 s; the curves trace at n=16 0.742 →
0.326 s. `cargo test --lib`: 198 passed. The remaining profile is memory
traffic, not compute: `transposed` ~25%, memcpy ~15% — f64 buffers moved a few
times per job. Removing the transposes entirely needs an axis-aware
`measure_pattern`, which is a matcher change in both languages with parity pins;
that is a separate step and was not taken here.

**The probe, and what it measured.** `scratchpad/live_cycle_probe.py` drives
the real `MainWindow` offscreen with a replay sensor handing out recorded
periods (tags and all), with the engine reconstructing for real:
preview arrivals 9.7–10.0/s (the feed is at its 10 fps target), GUI event-loop
stall median 0.2 ms / p95 0.3 ms / max 2.4–19 ms (one hiccup, then quiet),
live cycle median 0.34–0.44 s at a 0.25 s job. The event loop is healthy; the
cloud cadence is the job plus the gap.

**Observed, and unresolved — the ordering anomaly.** On
`captures/bench10-walk/flat-200mm-r2`, against
`depth_calibration_bench10_percam.json`, the engine reconstructs the period
order `observations()` and the live path both produce (larger tag = lit, 3340
first) as *refused*: "2797 behind-asymptote … every position inverted outside
the supported range". The same eight periods with the two buffers swapped —
3084 taken as lit — reconstruct 2863 points at z = 199.3–200.0 mm, the wall the
tape says is there. Every calibration on this bench was fitted under the
tag rule, so either the tag rule mislabels this recording (the tags name
cameras, and both halves carry the fan — established 2026-12-07), or the
engine's inversion is sign-sensitive in a way nothing has pinned. Not touched
here: it is a correctness question with a bench capture as ground truth, and
the probe above is the harness to re-run it on. Until it is answered, treat
the live view's period ordering on this calibration as unverified.

Also observed on the way: the engine's settings gate compares the scene's
signature against the calibration's `settings_signature` *string*; the bench
calibrations carry it as a JSON string and a device still at the fitted
settings reproduces it exactly, but a device at different exposure refuses —
which is by design, and is worth saying out loud because it looks like a
reconstruction failure and is a settings one.

## 2026-12-07 (latest, ninth) — the flicker was the message box resizing, and the bench said so in five words

The report came in three pieces and the last one was the diagnosis: the left
panel flickers in fullscreen once the Pika is connected; the churn reductions
of the eighth section did not stop it; and then — "it still resizes the text
box over and over again."

**Derived from that observation and the code:** a word-wrapped `QLabel`'s size
hint grows with its text, and the three Pika message lines (`pika_status`,
`pika_alternation`, `pika_live_status`) sit in a `QFormLayout` field column.
Every message that wraps to a different line count re-sizes the column and
re-flows the panel; at message rate that reads as flicker, and in fullscreen
it is the whole window that moves. **Why the offscreen probes missed it:**
their live run repeated one identical warning, so the wrap height never
changed; a probe that replays constant text cannot see a reflow caused by
changing text. That is a measurement flaw, recorded here so the next probe of
this kind replays *varying* messages.

**The fix:** `hint_box()` in `panels.py` — each of the three message labels
now lives in a fixed-height, frameless `QScrollArea` (3, 3 and 4 lines). A
message shorter than the box leaves it empty; a longer one scrolls inside the
box instead of stretching the panel; the column and the panel never move.
Pinned by `test_a_longer_message_never_moves_the_panel`, which sets the
longest message the app emits and an empty one and holds the four heights
constant; the suites are 317 GUI / 425 tools.

**Kept, pending confirmation on the bench:** the diagnostic switches
(`ALL3DSCAN_FEED=0`, `ALL3DSCAN_MESSAGES=0`, `ALL3DSCAN_LIVERECON=0`) and the
churn reductions (alternation note at 2 Hz unless the pairing state changes;
identical message text not re-set). If the bench still shows movement after
this, the switches name the layer in one run each. **Unresolved:** the fix is
verified by height-invariance here and by the report's own description, not
yet on the display it was seen on.

## 2026-12-07 (latest, tenth) — the reconstruction got its stream back: the worker consumes the Pika at its own rate

The operator's words were the design brief: the preview can stay low, a human
does not see more than ~20 Hz of scanner anyway; the reconstruction FPS should
be as high as possible. What held the reconstruction down was not the engine
and not the gap — it was that **the window asked for one period every
1/PREVIEW_FPS and let the driver drop the rest**, so the 16-period window a
job saw was spread over 1.6 s of history at a 10 Hz preview, and back-to-back
jobs re-ran on the same periods.

**What changed (gui_python/app.py):**

- `ScanWorker.start_pika_stream()` / `stop_pika_stream()`: a daemon thread
  consumes the sensor at the rate it delivers, emitting every paired period on
  `pika_frame_ready`. `_take_pika_period(owned=…)` is the one place the sensor
  is read from: the stream thread owns the sensor while it runs, and a
  request-driven `capture()` mid-stream is refused rather than racing it.
  `threading.RLock` serialises the stream against illumination and exposure
  writes, which arrive from the GUI thread and must not enter a capture.
- The window throttles only what it **shows**: `_show_pika_feeds` runs at the
  preview rate, escaping the throttle when the state key changes so a period
  that changes what the panes mean is shown at once. State, the alternation
  note and the live offer run on every period.
- `_request_frame` is guarded off for a Pika; `_keep_previewing` starts the
  stream and stops it when the preview stops; `ScanWorker.close` stops it too.
  The stream loop re-checks the stop event after taking a period and treats an
  emit into a deleted worker as "the stream is over", not as an error.
- `LIVE_RECON_GAP_S` 0.25 → 0.05: with every period consumed, 16 periods are
  ~0.27 s of history at 60 fps, so the gap only has to cover the GUI's breath.

**Measured (scratchpad/live_cycle_probe.py, flat-200mm-r2, 20 s):** preview
arrivals 10 → **28.7/s** (the fake paces itself at the recording's 30 Hz);
live results 69, **cycle median 0.30 s → ~3.3 reconstructions/s** against
0.34–0.44 s before; engine job median 0.27 s; GUI stall med 0.1 ms. The job's
status on this recording is the known ordering anomaly (every period refused
in tag order), not a regression of this change — the probe measures cadence,
and the cadence is what moved.

**Pinned:** `PikaStreamTests` — a 250 Hz fake must be consumed above 50 Hz
while the feeds stay at the preview rate; a request mid-stream is refused and
works again after the stop; the thread joins on the stop. Suites: 319 GUI,
425 tools, both green.

**What is still the ceiling:** the engine job (~0.27–0.33 s for 16 periods) —
the transposes and the rest of the eighth section's hot list. And 120 fps
streaming is measured hardware behaviour but untested at app level; the pairer
is pinned at 60 and the projector settles 3.1 ms of every 8.3 ms period there.
The `FPS:` bar label now reads the stream's arrival rate (what arrives); the
`3D:` label next to it reads the cloud cadence (what the operator sees move).

## 2026-12-07 (latest, eleventh) — the bar's phantom rates were delivery bunching, and the job's shape is now measured

The operator saw `FPS:` climb past 600. Cause (Derived, then pinned): the label
was an EMA of **instantaneous** rates, `1/(now - last)`. Queued signals land
after a GUI stall as dozens of events a microsecond apart, so one bunched
delivery put ~1e6 on the bar and the 0.9/0.1 smoothing carried it for tens of
arrivals. Both bar labels now count arrivals over a 30-arrival window and
divide by the span those arrivals actually occupied: honest under bursts, zero
for a stopped scanner. `RateBarTests` pins both the burst case (a 25-arrival
burst at 100 µs spacing followed by 5 quiet seconds reads under 100/s; the old
EMA read ~9000) and the steady case (20 arrivals a second reads `FPS: 1`).
Suites: 321 GUI OK, 425 tools OK.

**Reconstruction job shape, measured this session** (flat-200mm-r2, medians,
`OPENBLAS_NUM_THREADS=1` as the app sets):

| periods | `pika_reconstruct` | `pika_summarize` |
|---|---|---|
| 2 | 122.0 ms | 34.6 ms |
| 4 | 145.8 ms | — |
| 8 | 188.4 ms | — |
| 16 | 253.1 ms | 175.5 ms |

Marginal cost ≈ 9.4 ms per period; the rest of a small-n job is per-frame
tracer work, not calibration parsing (`perf` at n=2: `convolve_axis_multi`
38 %, `ridge_points` 24 %, `summarize` 9 %, `Gray::transposed` 6 %). So
larger batches buy only the small-n baseline spread over more periods
(n=32 ≈ 376 ms → 11.8 ms/period against 15.8 at n=16) at the cost of a deeper
history window; the levers that move the marginal cost are algorithmic —
fusing the convolution and ridge passes, and the axis-aware `measure_pattern`
that removes the transposes — and both are engine changes that need parity
pins and a bench pass, not app tweaks. Recorded here so the next speed pass
starts from measurements instead of guesses.

## 2026-12-07 (latest, twelfth) — the tracer went parallel in row tiles, after the first fusion attempt measured slower

The operator approved the fused conv+ridge milestone. Two measurements shaped
what shipped, and the first one killed the obvious version.

**The per-pixel fusion was slower.** Fusing the five column taps and the
Hessian into one per-pixel loop inside a row tile - one buffer set, no
intermediate maps - measured **283.6 ms at n=16 against 253.1 ms** for the
whole-frame maps it replaced. Derived from the shape of the change: the
convolution sweeps are simple contiguous FMA loops the compiler vectorizes;
the fused loop interleaves five accumulators, a branch on the column edge and
a sqrt per pixel, and loses that. Recorded here because "fuse the passes" was
the recommendation and the measurement overruled its literal reading.

**What shipped: tiles across cores, scales inside a tile.** `ridge_points`
now walks 16-row tiles with rayon; each tile runs the whole ladder on its own
rows with the plain, vectorizable loops (row pass, three column passes,
`eigen_and_flags`, merge), in a thread-local arena at tile height. This is
safe per element, not per tile-by-convention: the ladder merge is a strict `>`
against that element's own running best, and the row pass reads the source
through its clamped halo, so a tile's result depends only on its own rows. The
tile results are assembled in row order before the sequential thinning and the
point walk. `convolve_axis_multi` grew a row range for this.

**Measured (flat-200mm-r2, medians, BLAS threads as the app sets them):**

| periods | whole-frame maps | tiled + parallel |
|---|---|---|
| 2 | 122.0 ms | 64.0 ms |
| 4 | 145.8 ms | 86.5 ms |
| 8 | 188.4 ms | 120.6 ms |
| 16 | 253.1 ms | **189.2 ms** |

Tile height 8/16/32/64 measured 183.7/189.2/191.3/186.8 ms at n=16 - inside
noise, 16 kept. Live cycle on the probe: 0.30 → **0.23 s (~4.3 reconstructions
per second)**, arrivals 28.3/s.

**Pinned:** `the_fused_ladder_is_the_wholesale_ladder` runs the parallel path
and a copied whole-frame reference (same expressions, one element at a time)
over eight shapes - straight and bent lines, noise, flat, a 5x5 spot, a
tile-straddling strip, one-row and one-column degenerates - against three
ladders, and asserts the reported points are equal element for element.
Suites: 199 engine, 425 tools, 321 GUI, all green.

**Still on the table:** the marginal ~11.8 ms/period and the rest of the
eighth section's hot list (`summarize`, memcpy, the transposes); the assemble
copy of five tile-result arrays is small but new; 120 fps streaming remains
untested at app level.

## 2026-12-07 (latest, thirteenth) — the frames stopped being transposed to be measured, and the job got 1.7x faster

Step 2 of the engine lever list: the whole measurement axis is now chosen at
the call, not copied into existence. Before, every pattern was transposed
twice per job (once for the scene's own measurement, once per profile pass)
so a column-wise scene could be measured as rows; `perf` on a 16-period job
put `Gray::transposed` at 25.5% of a single-threaded job, and the real
copies lived inside `par_iter` in `pika_summary.rs` (`to_along`), where CPU%
overstates wall cost. Threading scaling on that job (1 thread 343.7 ms, 4
threads 251.6 ms, 12 threads 228.3 ms) says the parallel sections are
bandwidth-bound: the lever is traffic, not cores.

What shipped, all output-identical and pinned:

- `pika_tracer::column_profile` and `pika_lines::centroid_columns`, the
  column-wise twins of `row_profile` and `centroid_rows`. `line_axis` now
  profiles both axes in place; `measure_pattern` grew an `along_columns`
  flag (Rust keyword, Python mirror in `tools/pika_scene.py` with `.T` views,
  which are free in numpy). Pins: `the_column_profile_is_the_transposed_row_
  profile`, `the_column_measurement_is_the_transposed_row_measurement`,
  `test_along_columns_agrees_with_the_transposed_frame`.
- **A measurement flaw, recorded:** the first versions of those twins walked
  column-at-a-time, strided, and more than doubled the job (n=8 245.9 ms
  against 123.2 before). Rewritten row-major with per-column accumulators and
  the first-maximum tie rule preserved; then they were faster than the
  transpose they replaced.
- `pika_summary` lost `to_along` entirely: measurement, the profiles report
  and `profile_sweep` all profile the axis in place. memcpy fell 6.4% -> 1.9%
  in the profile.
- The clip guard (`lit_guard`) is built lazily: only the band tracer reads it,
  and the live path traces curves; the sequential max over every lit frame was
  inside the summarize body of a job that never used it. Where it is built it
  folds across cores (a max is exact and order-free).
- `grays_from_frames` copies across cores, but only for 8+ frames: a 2-frame
  job measured slower with the pool than without (58.5 -> 71.1 ms), so the
  parallel path is gated and the sequential one kept below it.
- The two profile maps (`summarize`'s and `profile_sweep`'s) compute per-pattern
  profiles with `par_iter().collect()` (order-preserving) and still sum in
  pattern order, so the sums are bit-identical.

Measured, `flat-200mm-r2`, medians of 5, `OPENBLAS_NUM_THREADS=1`:

| periods | session start | after step 2 |
|---|---|---|
| 2  | 122.0 ms | 59.1 ms |
| 4  | 145.8 ms | 73.1 ms |
| 8  | 188.4 ms | 105.4 ms |
| 16 | 253.1 ms | 152.6 ms |

1.66x at n=16. Live cycle re-measured after: 89 results in 20 s, cycle median
0.23 s, GUI stall med 0.2 ms / p95 2.3 ms - unchanged in cadence, because the
cadence is job time plus the 0.05 s gap and the job is no longer the whole
story (busy 413/506 offers).

**A probe flaw, recorded too:** `scratchpad/live_cycle_probe.py` reported 11
live results against 87 for the same command, and it was not the engine. The
window's USB presence poll (`_check_pop4_present`, app.py) drops a session
whose scanner is gone from the bus - correct on a bench with a Pika, fatal for
a replay on this hardware-less dev box, ~2 s in. The stack trace named
`_on_sensor_lost -> _clear_pika -> _stop_live` at offer 51. The probe now
stops `window._presence` before starting the stream; the app is untouched,
because on the operator's bench the device is present and the poll is right.
Lesson: a replay probe must neutralize hardware-presence logic or it measures
its own bench.

**Still on the table:** the rest of the hot list (signal_level's two reads per
pixel, the convolutions inside the tiles, `summarize`'s body); `Gray` is f64
and every pass re-reads it - switching it to f32 would halve that traffic,
which is the remaining big lever, but it is a precision change, not an
output-identical one, and needs its own parity pins and an operator decision;
the assemble copy of five tile-result arrays; 120 fps streaming untested at
app level.
## 2026-12-07 (latest, fourteenth) — the bit is the camera: field 4 says which IR camera took the frame, field 1 is a noisy label, and the two line sets are the cameras' true stereo views (fourth section retracted)

The A/B line-set question, reopened three times, is settled by measurement,
and it reverses the 2026-12-06 fourth section. The exposure bit (the low bit
of metadata field 4, the 50082/50083 state word) says which of the two IR
cameras took a frame. The camera tag (field 1, 3084/3340) is a per-frame label
whose coupling to the bit varies from capture to capture and inverts; it is not
a camera key. The two line sets are the two cameras' own views of one DOE fan,
separated by the stereo disparity of a 67.8 mm converged pair. The "one shared
fan, parallax under one pixel, the content gate is impossible" conclusion is a
tag-noise artifact and is retracted here.

Observed, four measurements, all on captures already on disk (probes:
`scratchpad/pertag_profile_probe.py`, `camera_offset_probe.py`,
`perbuf_peaks.py`, `tag_slot_probe.py`):

1. **The line set follows the bit in every (tag, bit) cell, zero exceptions.**
   `pertag_profile_probe.py` groups each capture's frames by bit, by tag, and
   by (tag, bit), and reads the centre-row column profile of each group.
   flat-200mm: bit0 = [524, 616, 704, 792, 878, 965, 1053], bit1 = [248, 337,
   423, 510, 596, 684, 775]; all four (tag, bit) cells carry the set their bit
   dictates (tag3084-bit0 = bit0's set, tag3084-bit1 = bit1's set, likewise
   tag3340). The same holds at stereo-200, flat-150mm and flat-350mm. But the
   per-tag profile is not a clean set: flat-200's tag3084 pool is 12x bit0 +
   4x bit1 and its profile smears both sets together ([248, 337, 423, 510,
   524, 596, 616, 684]); flat-150's tag profiles degenerate to one peak each.
   The fourth section's "the same seven columns under both tags" is this smear
   - a mixture, not a shared fan.

2. **Same-bit frames are the same camera view whatever the tag; different bits
   are different views.** Pixel MAD on flat-200mm: same-bit cross-tag pairs
   0.19, same-cell repeats 0.18 (identical images), cross-bit pairs 1.39 with a
   max of 209 (genuinely distinct phases). Two cameras 67.8 mm apart cannot
   produce bit-identical images of an 800-px-wide seven-line pattern.

3. **Cover-test darkness follows the bit and spans both tags.** In
   `bench08/stereo-200-covered` every dark frame is bit1 and they carry both
   tags (5x 3084, 12x 3340); in `stereo-400-covered-left` every dark frame is
   bit0. A covered physical camera's frames span both tags, so the tag does not
   identify the camera - the bit does. (Which bit is the store's IR_L vs IR_R is
   a separate naming question; operationally bit0 and bit1 are two distinct
   imagers.)

4. **The set separation is converged-pair disparity.** The two sets converge
   with distance - the store's fitted disparity is 426/287/29 px at 150/200/400
   mm and the raw column separations measured here (about 440/277/28 px at
   150/200/350 mm) track that shape toward the zero-disparity distance near
   455 mm. The overnight field fit (`scratchpad/stereo_field_fit.py`) predicts
   both sets' columns from the fresh store with ZERO free geometry at rms
   1.29/0.75/0.72 px - which only works if the two sets are the two cameras'
   views.

Derived:

- **The bit (field 4) is the camera identifier.** Each IR camera carries its own
  bit across every capture; the line set is a function of the bit alone. The
  two buffers of a frame period are the two cameras' simultaneous views, not a
  lit exposure and an ambient one.
- **The tag (field 1) is a noisy per-frame label, not a camera key.** Its
  majority coupling to the bit is capture-dependent and inverts: flat-150mm
  pairs bit0 with 3340, while stereo-200/flat-200/flat-350 pair bit0 with 3084.
  Any code that names a frame's camera from the tag alone is unsafe at every
  distance, not just at 400 mm.
- **RE_NOTES's "bit = lit vs ambient" reading was an artifact.** It was pinned
  on `laser1`, where the two buffers' levels differed (24.5 vs 29.96) and read
  as lit/ambient. On the fan captures both bits are patterned at equal levels
  (flat-200: 16.7 vs 16.7, both with seven line peaks - an ambient buffer would
  be dark and lineless), and RE_NOTES's own evidence - the bit splits every
  period even in an unlit run where lit/ambient is meaningless - is explained by
  the bit being the camera, not the exposure.
- **The fourth section is retracted.** "One shared fan, parallax under one pixel,
  the content gate is impossible" does not follow: its premise (per-tag profiles
  show one clean set under both tags) is the mixture artifact of observation 1.
  The content gate is not impossible - the bit IS the content gate, and it routes
  every frame perfectly (observation 1, zero exceptions). The per-tag pairing
  experiment's earlier failure is again attributable to tag noise, not to
  "leakage" and not to a shared fan.

Consequences, in order of how much they undo:

- **The camera key is the bit, everywhere.** `summaries_by_camera` groups by
  tag; it must group by bit. `camera_tag_of`'s docstring ("It says which IR
  camera took the frame") and `summaries_by_camera`'s ("the tag is the only
  camera identifier") are both wrong and need correcting. plan.md items 2, 3 and
  5 carry the tag-as-key framing and are amended below.
- **The pipeline's period structure is built on the mislabel.** `observations()`
  pairs a period's two buffers as lit (bit1) / ambient (bit0), and `analyze`
  differences them (`pattern_difference(lit, ambient)` = camera-against-camera).
  The "ambient" buffer is the other camera's view, not a background. The
  per-camera fits are therefore built from one buffer per period (bit1) split by
  a noisy tag - the left camera's (bit0) frames are discarded, and each
  "per-camera" calibration is a tag-split mixture. This is the root of the IR_L
  no-holdout ceiling.
- **The IR_L no-holdout ceiling (plan item 5) is a grouping-key gap, not only a
  bench-coverage gap.** Grouped by bit, each camera has its own frame at every
  distance the walk visited, so both cameras get a fit and a holdout. The fix
  falls at item 5's grouping, ahead of item 6's z0 work.
- **The "per-frame content gate" `analyze`'s docstring waits for is the bit.**
  It is now measured: set-to-bit coupling has zero exceptions across
  150/200/350/400 mm and both cover runs.

What is next, and what is not done:

- No pipeline code was changed this session - this is measurement only, and the
  suites stand as they were (201 engine / 457 tools). The grouping fix is scoped
  but not applied, because it is not local to `summaries_by_camera`: per-camera
  analysis needs each buffer treated as an independent single-camera frame rather
  than half of a lit/ambient period, which touches `observations()`, `analyze`'s
  difference, the per-camera artifact and its tests, and a refit. That is an
  operator-visible change and gets its own commit with pins.
- The item-7 two-channel gate (stereo vs fan-plane agreement on the BENCH-07
  ball) is blocked on that refit: it needs a clean per-camera calibration (bit
  grouping) before the stereo half and the fan-plane half can be required to
  agree.
- Unresolved, said out loud: which bit is the store's IR_L vs IR_R (the cover
  runs plus the store convention should pin it, but the tag noise means it must
  be re-derived from content, not from the tag); the flat-350 profiles collapse
  to one peak per bit because the sets are only about 28 px apart there, so
  per-camera line separation at long range needs the ridge tracer, not the
  centroid profile; and the -2..-3 mm short bias and the 128 px cx disagreement
  (store cx 645-648 vs depth-intrinsic cx 518) recorded in the fifth section are
  untouched by this.

## 2026-12-07 (latest, fifteenth) — the per-camera fit is regrouped by the sign of the period difference, and the 250 mm holdout answers with a line split (fifteenth)

The fourteenth section scoped the grouping fix and deliberately did not apply
it. This is that fix applied, pinned, and then run - and what the refit said
when it ran.

### Observed

- **`analyze` grew a `camera_bit` selector and `summaries_by_camera` groups by
  the bit, not the tag.** `camera_bit=1` keeps the positive half of the signed
  period difference (`clip(lit - ambient, 0)`, the bit1 camera's lines) and the
  bit1 frames with it; `camera_bit=0` keeps the negative half
  (`clip(ambient - lit, 0)`, the bit0 camera's lines) and hands back the
  *ambient* buffers as that camera's lit frames, because bit0's lines ride in
  the buffer the period calls "ambient". `camera_bit=None` (the default) is the
  historical merged measurement, so every existing caller is untouched.
- **On bench10-walk/flat-200mm the two cameras now get distinct line sets, seven
  each, about 274 px apart.** IR_L (bit0, D-) centres
  [523, 615, 704, 792, 879, 967, 1055]; IR_R (bit1, D+) centres
  [247, 336, 424, 512, 595, 684, 775]. Both read set Q before; that was the
  mislabel, not a measurement.
- **A pin holds the split.** `PikaSceneTests.test_camera_bit_selects_one_cameras_view_out_of_a_period`
  builds a period whose lit (bit1) buffer carries a line at row 4 and whose
  ambient (bit0) buffer carries one at row 8, and requires `camera_bit=1` to
  return row 4, `camera_bit=0` row 8, and the default to return row 4 (the
  merged measurement under a positive threshold). The tools suite is 458 green.
- **The bit-grouped refit of the bench10 walk REFUSED at the 250 mm holdout, and
  the refusal is a line split, not a fit failure.** The fit distances
  (150/200/300/350 mm) trace a clean seven lines per camera; the 250 mm holdout
  traces eight for the bit0 camera - [470, 557, 562, 652, 741, 828, 916, 1005]
  - where 557 and 562 are 5 px apart and `MIN_LINE_SEPARATION` is 4, so one
  physical line is found twice. The bit1 camera is a clean seven at 250 mm
  ([290, 380, 469, 557, 642, 731, 824]). The scene then "traced line-7, which
  the calibration has no fit for", and the holdout gate refused it.

### Derived

- **The sign split is the camera split, confirmed at the pixel level and in the
  summaries.** `pattern_difference(lit, ambient)` is `bit1 - bit0`, i.e.
  camera-against-camera; its positive half is the bit1 camera's view and its
  negative half the bit0 camera's. Clipping each half and pairing it with the
  frames that camera actually exposed puts each camera through the ordinary
  single-camera finder, tracer and fit.
- **The 250 mm refusal is something the regroup exposed, not something it
  caused.** The old tag-grouped IR_L was a set-Q subset, and set Q is clean at
  250 mm, so the old fit never saw the split. Set P (the bit0 camera) has a
  split line at 250 mm exactly where set Q's 557 line overlaps it: the two
  cameras' bands cross there (set P [470-1005], set Q [290-824]). The D-
  subtraction suppresses set Q's 557 line, but the finder still splits the
  structure 5 px apart.
- **The bit-to-IR_L/IR_R naming stays provisional.** bit0 = the left camera is
  pinned by the cover run (covering the left lens darkened every bit0 buffer);
  the bit-to-store-name assignment is not yet pinned from content, and the tag
  cannot do it (fourteenth section).

### Consequences

- **The grouping fix is applied, pinned and suite-green; the per-camera
  calibration now fits each camera's own view instead of one camera twice.**
  This is the operator-visible change the fourteenth section deferred, and it
  carries its own commit.
- **The per-camera holdout refit is blocked on the 250 mm line split.** Before
  it can score, one of three has to happen: raise the line separation for the
  per-camera fit (the fan lines are ~88 px apart at 250 mm, far above the 4 px
  floor, but the long-range sets converge), merge detections closer than half
  the median line pitch, or let the holdout gate reject a phantom line per line
  instead of refusing the whole scene. That is a line-finding decision, not a
  grouping one, and it is left open rather than guessed at.
- **The committed bench10 per-camera artifact is still the old tag-grouped
  one** - "scored", but with both cameras on set Q, so its agreement was the
  same geometry measured twice. It should be regenerated once the split is
  resolved; until then it overstates what the per-camera fit proves.
- **Unresolved, said out loud:** the 250 mm set-P line split (above); which bit
  is the store's IR_L vs IR_R; the flat-350 collapse to one peak per bit (needs
  the ridge tracer); and the -2..-3 mm short bias and 128 px cx disagreement,
  untouched by any of this.

## 2026-12-07 (latest, sixteenth) — the tracer stops tracing smudges: a scene-relative faint floor clears the 250 mm holdout and the per-camera refit scores (sixteenth)

The fifteenth section left the 250 mm holdout blocked and offered three ways to
unblock it. None was taken. The blocker turned out to be something none of the
three would have fixed, and the fix is a floor in the tracer, mirrored in Rust
and pinned in both languages.

### Observed

- **The 250 mm blocker was frame-edge artifacts, not a line split.** Re-measuring
  both 250 mm captures with the floor disabled (TRACE_FAINT_FRACTION = 0) traces
  eight tracks per camera. flat-250mm: IR_L [159.0, 470.9, 563.2, 652.8, 740.3,
  827.7, 915.2, 1002.9], IR_R [291.9, 381.3, 469.0, 556.5, 644.1, 732.5, 825.4,
  1131.0]; flat-250mm-r2 the same shape (artifact peaks 7.9 and 8.4). The extra
  tracks sit at mid 159.0 and 1131.0 - the frame edges, hundreds of pixels from
  the fan - with peaks 9.67 and 6.4 against genuine fan peaks of 78-169. There
  is no 557/562 pair in either camera, which refines the fifteenth section's
  reading of the blocker as one physical line found twice.
- **A scene-relative floor drops exactly those two.** TRACE_FAINT_FRACTION = 0.15
  keeps a track only if its peak is at least 0.15x the brightest track in the
  same frame. The artifacts are 9.67/136.3 = 0.071x (IR_L) and 6.4/168.7 =
  0.038x (IR_R); the weakest genuine fan is 0.46x here and 0.38x across the
  bench (captures/m4/flat-250mm), so 0.15 sits in the gap with room on both
  sides. With the floor on, both cameras trace a clean seven and the holdout no
  longer meets a line-7 the calibration has no fit for.
- **The floor lives in the tracer, before ids are handed out, in both
  languages.** tools/pika_scene.py's _finish_tracks and engine_rust/src/
  pika_lines.rs's finish_tracks drop the faint tracks before the kept ones are
  re-ranked, so the survivors stay contiguous and still line up with
  line-0..line-n. The strongest track always survives (its ratio is 1.0), so a
  scene is never emptied.
- **The first attempt kept the gate in Python only and broke two parity pins.**
  BandTracerRustParityTests.test_trace_lines_agrees_on_tracks_and_refusal_counts
  went 84 != 52 and SummarizeRustParityTests.
  test_control_subtraction_happens_inside_the_engine went 99 != 125 on
  len(tracks): the Python tracer had dropped tracks the Rust one still traced.
  Probing the raw parity frame (captures/m4/flat-250mm, grouped[0]) settled
  where the gate belongs - ungated it traces 84 tracks with a brightest peak of
  185.0, a 0.15x floor drops 32 of them, every dropped track peaks at 1.0-5.0
  (0.005x-0.027x of brightest, pure noise) and every kept track is at least
  0.5x - so the gate never touches a genuine line at the tracer layer and
  mirroring it in Rust is correct rather than relocating it.
- **Mirroring in Rust needed the extension rebuilt.** cargo test --lib alone is
  not enough for the Python parity pins to see the change; .venv/bin/maturin
  develop --release has to rebuild all3dscan_engine. After that the suite is
  green: 459 Python tests (OK, 10 skipped) and 202 Rust tests (3 ignored), each
  one up by the new pin.
- **Two pins hold the behaviour.** PikaSceneTests.
  test_a_faint_track_is_dropped_and_the_ids_close_up and the Rust
  a_faint_track_is_dropped_and_the_ids_close_up each draw three 60.0 lines and
  one 5.0 smudge - 0.08x, under the floor but well above min_signal - and
  require three contiguous tracks at the bright columns, so each proves the
  drop rather than a non-detection.
- **The bit-grouped refit now scores.** The same 8-dir / 250 mm-holdout command
  that refused in the fifteenth section writes scratchpad/percam_refit_fixed.json
  with status scored and problems []. IR_L holdout rms is 3.27 mm at
  flat-250mm and 8.33 mm at flat-250mm-r2; IR_R is 2.57 mm and 5.42 mm.

### Derived

- **The floor is immune to the threshold's spread.** min_signal runs from 3.0 to
  18.5 across the bench captures, so no absolute signal level separates artifact
  from line; a fraction of the frame's own brightest track does, because
  artifact and line scale together with exposure. The tracer's own unit-test
  lines at 4x threshold overlap the artifacts' 1.7-3.2x, which is why the gate
  is scene-relative and not threshold-relative.
- **The fifteenth section's three unblocking options would not have worked.**
  Raising line separation, merging near detections and rejecting a phantom line
  per line all assume two real peaks a few pixels apart. The extra tracks are
  one faint smudge at the frame edge; they are removed upstream in the tracer,
  and the all-or-nothing refusal of 1928694 is left intact.
- **The -r2 siblings carry the higher holdout error.** The r2 captures put a few
  lines at depths ~365-375 mm against a 250 mm target, lifting IR_L's rms to
  8.33 mm; the accept fraction (0.9) still clears, so the status is scored, but
  the r2 agreement is worse than the first captures' and is left as an open
  observation rather than explained.

### Consequences

- **The per-camera calibration is unblocked and the tracked artifact is
  regenerated.** scratchpad/percam_bitgrouped_bench10.json now carries the
  scored, bit-grouped, floor-applied fit (was the refused one); it and
  scratchpad/percam_refit_fixed.json are committed with the gate, the pins and
  scratchpad/track_signal_probe.py, the probe that found the discriminator.
- **The bench10-walk working artifact is still the old vacuous one.**
  captures/bench10-walk/depth_calibration_bench10_percam.json is untracked and
  still the tag-grouped fit that put both cameras on set Q (rms 2.30-2.62 mm,
  the agreement the fourteenth section called vacuous). Replacing it with the
  scored per-camera fit is a separate regeneration, left open rather than done
  silently.
- **Unresolved, said out loud:** the -r2 outlier lines above; which bit is the
  store's IR_L vs IR_R; the flat-350 collapse to one peak per bit (needs the
  ridge tracer); the -2..-3 mm short bias; and the 128 px cx disagreement -
  none of them touched by the floor.

## 2026-12-07 (latest, seventeenth) — exit 3 was "no tolerance fixed": the per-camera calibration validates against the bench's pre-registered 10 mm gate, and the shipped artifact carries the verdict (seventeenth)

The sixteenth section left the per-camera refit at `scored` and the run exited
3. This section records why that 3 is not a failure, and that the same fit
validates against the tolerance the bench protocol fixed before the sweep.

### Observed

- **`scored` exits 3 by design.** `calibration_exit_code` returns 0 only for
  `validated`; `scored` falls through to 3. The `--max-error-mm` help says it
  outright: "the tolerance the holdout is judged against; without it the holdout
  is scored and not validated." The sixteenth refit ran with no tolerance, so
  `holdout_status` hit `if tolerance is None: return 'scored'` - and that
  function's docstring is explicit that a number without a threshold "is not a
  validation." Exit 3 here means exactly "judged with no tolerance."
- **The same fit validates against the pre-registered 10 mm gate.** Re-running
  the 8-dir / 250 mm-holdout command with `--max-error-mm 10` gives
  `depth calibration: validated`, exit 0. Both cameras validate: IR_L
  within_tolerance is 0.994 (flat-250mm) and 0.978 (flat-250mm-r2); IR_R is
  0.999 and 0.989 - all well above the 0.9 accept fraction. Per-line medians
  run -1.1 to -3.0 mm, far inside 10 mm.
- **Adding the tolerance changed the verdict, not the fit.** The 14 fitted lines
  (7 per camera) are byte-identical between the `scored` run and the `validated`
  run (same MD5 over every line): `max_error_mm` feeds the holdout judgment
  only, never the coefficients.
- **The large errors are outlier points, not bad lines.** The `max_abs_error_mm`
  values reaching ~125 mm on flat-250mm-r2 are individual points making up
  under 2.2% of the capture (within_tolerance stays at 0.978+); they are the
  same -r2 outlier lines the sixteenth section left as an open observation.

### Derived

- **The calibration was always sound; it had not been judged.** `scored` is
  deliberately "not a success" - the milestone-4 lesson that a number without a
  threshold must not leave the shell as one. The fix was never the fit; it was
  pinning the bench's own pre-registered tolerance (10 mm, fixed before the
  sweep) and re-judging against it.
- **The validated verdict is robust, not marginal.** The tightest
  within_tolerance is 0.978 (IR_L, flat-250mm-r2), comfortably above 0.9, and
  the per-line medians (~2-3 mm) are a third of the tolerance, so the verdict
  does not hinge on the -r2 outliers.

### Consequences

- **The shipped artifact now carries the verdict.**
  scratchpad/percam_bitgrouped_bench10.json is regenerated with
  `--max-error-mm 10`: `status: validated`, `max_error_mm: 10.0`, `problems:
  []`, both cameras 7 lines / no refused lines. This supersedes the sixteenth
  section's "now carries the scored" note - same fit, now judged.
- **The bench10-walk working artifact is still the old vacuous one**, unchanged
  from the sixteenth section: captures/bench10-walk/depth_calibration_bench10_
  percam.json is still the untracked tag-grouped fit, still left open rather
  than replaced silently.
- **Unresolved, said out loud:** which bit is the store's IR_L vs IR_R; the -r2
  outlier points (now confirmed inside tolerance, still unexplained); the
  flat-350 collapse to one peak per bit; the -2..-3 mm short bias; and the
  128 px cx disagreement.

## 2026-12-07 (latest, eighteenth) — the strafe refusal was the merged difference carrying both cameras' lines: the engine now routes a period to one camera, and two of the six refused live recordings reconstruct (eighteenth)

The live window refused to reconstruct while the scanner was slowly strafed in
X, and reconstructed "ok-ish" held still. This section records the diagnosis,
the fix, and what the fix does and does not do to the refused recordings the
bench operator already saved.

### Observed

- **The refusal log.** `debug_logs/live-2026-12-06-101626/log.jsonl`: 1424
  windows - 753 `preview`, 626 `refused`, 45 `no-points`. `line-7` appears in
  621 of the 626 refusals; every refusal says "traced line-7[, line-8, ...],
  which the calibration has no fit for (it was fitted on line-0..line-6)".
  `tape_mm` is null everywhere. Successes matched 8-18 tracks (median 9), so
  "more than seven tracks" is not the trigger.
- **The merged half is both cameras at once.** A period's signed difference
  `bit1 - bit0` is camera-against-camera (the fourteenth section): its positive
  half is the bit1 camera's seven lines, its negative half the bit0 camera's,
  ~274 px apart. Held still, dominant-fan selection usually isolates one
  camera; strafed, the parallax shifts the two cameras' line sets and the
  classifier reports `groups: 1`, so the averaged pattern carries both cameras'
  lines and the tracer names families the per-camera calibration has no fit
  for. Offline replays of the saved refused recordings (`frames-666..671`,
  960x1280, 16 periods) confirm: 10-12 tracks, several short fragments
  (5-34 pts), `groups: 1`.
- **The fix, at the parity gate.** `grays_from_frames` takes `camera_bit`:
  `Some(1)` clips the difference to the positive half with the bit1 buffer as
  its lit set, `Some(0)` to the sign-flipped half with the ambient buffer,
  `None` keeps the historical merged difference. On `captures/m4/flat-250mm`
  (a single-camera-card scene) bit 1 reproduces the merged scene exactly -
  the same 1578 points, identity/row/column/depth-for-identity - and bit 0
  comes back as the noise it is: axis horizontal, 0 tracks, refused. Engine
  and prototype agree clause for clause at both bits.
- **The fix, on the refused recordings themselves.** Replaying the six saved
  refusals through `engine.pika_reconstruct` with the session's own validated
  calibration (`percam_bitgrouped_bench10.json`, its own signature as the
  scene's): merged refuses all six (as logged). Per bit: **`frames-670-102018`
  reconstructs at bit 0 (494 points), `frames-671-102018` at bit 0 (394
  points)**; `frames-666..669` still refuse, now at "traced line-7/8/9, no
  fit" on one camera's half alone.

### Derived

- **The strafe refusal was not a decoder bug.** It was the all-or-nothing
  identity policy meeting the failure it was written to catch: the merged
  scene's extra families are the other camera's lines, and routing each
  camera's half on its own gives the tracer the seven lines the calibration
  was actually fitted on.
- **The remaining four refusals are a different cause.** The "no fit" string
  fires only when the position walk fails *and* unfitted ranks remain
  (`pika_reconstruct.rs`: the multi-surface walk places a track even when its
  identity exceeds the fitted lines - one line, two surfaces, two tracks - so
  unfitted ranks are secondary text, not the blocker). Bit 0's half of
  `frames-666..669` traces eight or nine families from seven physical lines:
  motion fragmentation the ladder merge (~6 px reach) does not unify, plus the
  anchor walk with `tape_mm: null` that strafing invalidates. That is fix (2)
  territory (partial placement with a reported drop count), an operator call.
- **Routing is gated on device-tagged batches.** The window routes `[0, 1]`
  only when every kept period's exposure slot is present and the two slots
  differ; a batch ordered by level keeps the merged run, because a level's
  camera identity is a guess and routing a guess is worse than not routing.
- **One job, one result.** The worker runs the phase once per bit and keeps
  the preview whose cloud has the most points, so a routed batch still yields
  one cloud, one debug-log line (now carrying `camera_bit`), and the richer
  camera's scene.

### Consequences

- **Two commits.** The engine change (`grays_from_frames` / `pika_summarize` /
  `pika_reconstruct` `camera_bit`) with its parity pin lands as its own
  commit; the window's routing decision, the worker's orchestration, the
  preview's `camera_bit`, the debug-log field and their pins land after.
- **Pins, at the layers the operator touches:** window routing decision
  (`test_tagged_periods_route_the_job_per_camera`,
  `test_level_ordered_periods_run_the_merged_difference`), worker
  orchestration with the real engine (`test_the_worker_keeps_the_camera_that_
  saw_the_scene`), per-bit preview (`test_camera_bit_one_keeps_the_positive_
  half`, `::test_camera_bit_zero_keeps_the_negative_half_and_finds_nothing_
  there`), and the whole-scene parity pin above. Suites: engine 202 passed /
  3 ignored; `tests.test_python_tools` 461 OK (11 skipped); `test_app` 224
  OK; `test_pika_preview` 29 OK; `test_debug_log` 12 OK.
- **The fix is not yet verified on the hardware.** The replay above is the
  device's own evidence re-run through the fixed path; the live window on a
  strafing scanner has not been re-run. That is the next bench step.
- **Unresolved, said out loud:** the four still-refused recordings (motion
  fragmentation + anchor walk at null tape - fix (2)); the app still
  auto-discovers `captures/m4`'s older calibration instead of the validated
  per-camera one (`_discover_live_calibration`); which bit is the store's
  IR_L vs IR_R; and everything the seventeenth section left open.

## 2026-12-07 (latest, nineteenth) — a scene that placed part of its tracks is no longer refused whole, and the live window defaults to the repo's validated per-camera calibration (nineteenth)

The eighteenth section left two things open, and this section closes both.
The four still-refused live recordings were called "fix (2) territory
(partial placement with a reported drop count), an operator call", and the
app was still auto-discovering `captures/m4`'s older single-view calibration
instead of the validated per-camera one. The operator made the call: partial
placement, with the drops reported. This section records the fix, the
calibration default, and what each does and does not change.

### Fix (2): partial placement with a reported drop count

**Derived** from the eighteenth section's diagnosis: the strafe refusal was
the all-or-nothing identity policy meeting the failure it was written to
catch. One traced fragment no surface could place threw away every placed
track with it. The fix keeps the placed tracks, drops the rest, and says how
many and which.

- **The anchor walk returns a partial assignment.** `match_tracks_multi_surface`
  (prototype) and `walk_one_surface` / `match_tracks_multi_surface` (engine)
  now return the assignment when at least one track placed, and `None` only
  when nothing did. A surface round that places nothing stops the walk and
  keeps what the earlier rounds placed; the final guard refuses only when
  *nothing* was decoded.
- **Dropped tracks are reported, not rejected.** A track with no identity
  never had a depth to invert, so it is counted in `matching["dropped"]` and
  named in `matching["dropped_ids"]` (sorted, deduped), and never appears in
  `rejected` with a reason. The point loop skips it. Both `matching` dicts and
  the port carry the new keys, so the parity gate compares them.
- **A scene that placed nothing is refused exactly as before.** Both refusal
  strings are gated on `not partial`, and the rank fallback only runs when the
  scene is not a partial. A scene placed wholly by the strict walk is
  untouched. So every existing calibration, gate and refusal string stays
  byte-identical for the scenes it can already place - which the m4 flat-card
  pins and the calibration replay still confirm.
- **The rank fallback still wins over the drop report.** When the traced ranks
  equal the fitted names, the rank assignment replaces the partial matcher's,
  so `rank_used` is tested before `partial` in both languages and the drop
  text does not belong in that message.
- **The window says what the cloud lost.** The preview warning carries
  "Dropped N tracked lines (...): position matching could not place them on
  the calibration" over a partial cloud, and the debug log records
  `dropped` / `dropped_ids`, so a replayed partial result tells the operator
  what it lost instead of the scene being refused whole.

### The live window defaults to the validated per-camera calibration

**Observed:** `calibrations/pika_per_camera_bench10.json` is the repo's only
`status: validated` per-camera fit (accept_fraction 0.9, max_error_mm 10.0,
IR_L + IR_R, line-0..line-6 each, fitted on the bench10-walk flats at
150/200/300/350 mm, scored on held-out 250 mm). It used to live in the wiped
scratchpad. It is now committed in a tracked `calibrations/` directory with a
README, and `_discover_live_calibration` offers it first, falling back to the
captures/m4 single-view fit only if it is absent. A calibration chosen by hand
or by an earlier connect still wins - this is only the fallback.

### Pins, at the layers the operator touches

- **Engine:** `a_track_no_surface_can_place_is_dropped_and_reported` (with the
  `curve_track_summary` helper): two of three tracks placed come back as
  points with `dropped=1` and `dropped_ids` naming the third, status
  reconstructed; a stranded scene under a two-line calibration is still
  refused with "no fit for".
- **Prototype:** `test_a_scene_that_traced_an_unfitted_line_drops_it_and_
  reconstructs` (re-pinned from the old all-or-nothing refusal): a line the
  calibration never fitted drops, the rest reconstruct.
- **Window:** `test_the_warning_reports_dropped_tracks`; **log:**
  `test_a_partial_result_logs_what_was_dropped`.
- **Calibration:** `test_discovery_offers_the_validated_per_camera_
  calibration`: a fresh window discovers the committed default, and a
  hand-chosen calibration is kept.
- **Parity:** the new `matching` keys are compared on both sides; the
  fully-placed m4 scenes still match clause for clause.

### Verdict

Engine 203 passed / 3 ignored (the new pin included); `tests.test_python_tools`
461 OK (11 skipped); `test_app` 225 OK; `test_pika_preview` 30 OK;
`test_debug_log` 13 OK. Four commits: the engine (`7500428`), the prototype +
window readouts (`0fd4316`), the calibration default (`500d9f4`), and this
ledger.

### Unresolved, said out loud

- **Fix (2) is implemented and pinned but not re-run on the hardware.** The
  live window on a strafing scanner has not been re-run, and the four
  still-refused recordings (`frames-666..669`) have not been re-replayed
  through the partial path. The fix is derived from the diagnosis and pinned
  at every layer, but "the strafe now reconstructs" is not yet observed.
- **A cross-language partial-scene parity pin is not constructible from the
  m4 fixture.** `flat-250mm` places every track (`matched == traced`), so no
  existing parity scene drops a track. The partial contract is pinned by the
  engine's synthetic test and the prototype's capture test separately, not by
  one shared partial scene run both ways.
- **Which bit is the store's IR_L vs IR_R** is still open (bit 0 = left camera
  is pinned by `bench08 stereo-400-covered-left`, but the store entry is not).
- Everything the eighteenth section left open.

## 2026-12-07 (latest, twentieth) — the live window's panes and cloud stop trading places while the scanner moves: two different exposure slots are the two IR cameras, and the worker keeps the left camera's cloud (twentieth)

The nineteenth section closed the strafe *refusal*. The same live sessions also
showed the view was unstable while the scanner moved — the two video panes
traded places period to period, and the 3D cloud leaned left, then right — and
the operator asked for it all fixed, legacy tests removed or adapted. The
diagnosis localised three layers, and all three were the same confusion in
different places: treating a period's two buffers as a lit and an unlit half of
one camera, when on the Pika they are the two cameras' views of the same scene.

### What was wrong

**Derived** from the code and the logged run
(`debug_logs/live-2026-12-06-182850`, 147 result events):

1. **The pane ordering's "cameras" branch was dead.** `_pika_left_slot`
   returned "cameras" only when a period's two slots were exactly
   `{3084, 3340}` — the window-camera tag pair. But `shot.slots` can only ever
   be `0` or `1`: the driver stamps `exposure_tag(field) = field & 1`
   (`pika_metadata.rs`), and pairing returns `None` unless both buffers agree.
   So the tag-set comparison never fired on the device, and the panes fell
   through to the pooled darkness vote — not a stable signal on this hardware
   (the level between the two lit viewpoints moved 108 times in the 210
   measured periods). The panes swapped.
2. **The worker kept the richest cloud.** `LiveReconstructWorker.reconstruct`
   ran the scene once per camera bit and kept the preview with the most points.
   The two cameras' counts sit close together (2000–2700 in the logged run), so
   the winner alternated job to job — the cloud flipped left↔right.
3. **The engine's `reconstruct_scene` also keeps the richer cloud**
   (`pika_reconstruct.rs`, best by `(points.len(), matched)`). The worker's
   per-camera routing feeds it a single camera's scene, so this was not what
   moved the cloud, but the selector is unchanged for any caller that hands it
   a merged multi-camera scene.

### The fix

- **Two different exposure slots are the two IR cameras.** Every period carries
  one buffer per camera, so a period whose two slots differ is a stereo pair,
  not a lit/unlit half. The BENCH-08 cover test darkened every bit0 buffer when
  the left lens was covered, so bit0 — the lower slot — is the left camera.
  `_pika_left_slot` now returns `min(first, second)` ("cameras") whenever the
  two slots differ: the lower slot holds the top pane every period, whichever
  half arrived first, and no level evidence is consulted. The
  same-slot-on-both-buffers case keeps the old level-then-slot reasoning, so
  the pooled dimmer vote is now only a fallback for that case.
- **The worker keeps bit 0's cloud.** Instead of the richest, the worker keeps
  the left camera's (bit 0) reconstruction, falling back to the richer traced
  cloud only when bit 0 traced nothing. Bit 0 is also the camera the video
  panes pin to the top, so the cloud and the feeds now agree — one consistent
  view instead of a cloud that leans left then right.
- **The difference is negated with the swap**, so it always reads right camera
  minus left camera, however the pair arrived.

### Re-pinned legacy tests

Three ordering tests asserted the old level-driven pane order and were re-pinned
to the stereo-pair model (the operator authorised removing or adapting legacy
tests):

- `test_the_device_slots_hold_the_panes_while_arrival_order_wanders` — the
  lower slot holds the top pane whatever the arrival order and whatever the
  levels say.
- `test_buffers_at_the_same_level_are_still_told_apart_by_their_slots` — a flat
  scene is ordered by camera, not abandoned to arrival order.
- `test_the_light_moving_to_the_other_slot_is_followed` — the pooled vote still
  follows the stream, but the camera panes do not move with it.

The worker's `test_the_worker_keeps_the_camera_that_saw_the_scene` passes
unchanged: its fixture has bit 0 empty, so the "prefer bit 0, else the richer
traced cloud" rule still keeps bit 1.

### Verdict

The combined battery (`test_app` + `test_pika_preview` + `test_debug_log` +
`tests.test_python_tools`) ran 729 tests, OK (11 skipped); the Rust suite is
untouched and green (203 + 4 + 2). One commit (`0583f1c`) for the window, panel
and test changes.

### Unresolved, said out loud

- **Not re-run on the hardware.** The strafing scanner has not been re-run since
  this fix; "the panes no longer swap and the cloud no longer leans" is derived
  and pinned, not observed. The operator's bench re-run is still pending, and it
  also covers fix (2) from the nineteenth section.
- **The engine's `reconstruct_scene` still keeps the richer cloud.** The
  worker's per-camera routing means each live reconstruction reaches it as a
  single camera's scene, so the layer's cross-camera choice no longer moves the
  cloud. The selector itself is unchanged: a caller that hands it a merged
  (`camera_bit=None`) scene with a multi-camera calibration still gets whichever
  camera traced more points, not a fixed one.
- **The `camera_tags` note path is vestigial.** `PIKA_WINDOW_SLOTS = (3084,
  3340)` still keys the note's "camera tag" wording, but real hardware stamps
  exposure bits 0/1, so the flag is always False there. It is kept and tested by
  the synthetic 3084/3340 case but never fires on the device; it could be
  removed or re-keyed to exposure bits.
- **Which bit is the store's IR_L vs IR_R** is still open (the nineteenth
  section's item): bit 0 = left camera is pinned by BENCH-08, but the store
  entry mapping is not.
- Everything the nineteenth section left open.

## 2026-12-06 (latest, twenty-first) — the debug log says which camera the engine's selector chose: the rich-cloud question is now answerable from a log line, not a rerun-by-feel (twenty-first)

The operator asked whether the lateral flicker could be the most-dense-cloud
selection even though the GUI always shows the left camera's stream. The
answer has two layers. **Derived** from the code: the worker has not kept the
richest cloud since `0583f1c` - it pins bit 0 - and in the 22:30 live run all
106 jobs were bit 0 with clouds, so the worker-level fallback never fired. But
`pika_reconstruct` (lib.rs) still hands `reconstruct_scene` the FULL
calibration on a bit-routed scene, and `reconstruct_scene`
(`pika_reconstruct.rs`, the `(points.len(), matched)` best-by selector) keeps
whichever camera half traced more points - so the engine-level rich-cloud
choice is still live per job, and the two cameras sit 67.836 mm apart. A flip
there would move the whole cloud laterally while the panes stayed put. The
twentieth section had listed this selector as unresolved; the operator asked
for it to be settled by evidence, not argument.

**Observed** from the 22:30 log (`debug_logs/live-2026-12-06-223005`, 106
result events): the log records `camera_bit` - the routing request - but not
`camera`, the selector's answer, and no frame recordings were written (all 106
results had clouds), so the question could not be answered from the run. The
per-line depths added by `5771e8a` do show the jitter is real and discrete:
per-line median absolute deviation 0.1-1.2 mm, but line-2 alternates 289/299
and line-3 269/289 mm (30/106 frames each), line-5 is bimodal (39/106), lines
1/4 alternate by ~30-40 mm, and rare drops reach 30-115 mm (line-2 to 184 mm).
Those jumps are consistent with a camera-half flip, with rank-identity
permutation (`by_position: false`) or with rim-vs-interior surface hopping on
the bucket - the log as written cannot tell them apart.

### The change

- `gui_python/pika_debug_log.py`: the result record now carries `camera` -
  `result.get("camera")`, which the engine fills with the chosen half's name
  when the calibration knows cameras, and leaves null when it does not.
  `camera_bit` remains the routing request; the new field is the answer.
- Pinned in `gui_python/tests/test_debug_log.py`:
  `test_the_record_says_which_camera_the_engine_chose` (a routed bit-0 job
  whose engine picked IR_R logs `camera: "IR_R"` beside `camera_bit: 0`) and
  `test_a_calibration_without_cameras_logs_a_null_camera`.

### Verdict

The combined battery ran 733 tests, OK (skipped=11); the Rust suite is
untouched. This is an observability change only: no selection behaviour moved.

### Unresolved, said out loud

- **The flicker's cause is still not attributed.** The next live run will say
  whether the `camera` name flips between jobs (selector culpable) or never
  does (rank permutation or surface hopping next, separable with the
  per-line depths against a flat-card comparison). Nothing here is observed
  yet - the field exists, the hypothesis does not have its evidence.
- **If the selector is culpable, the fix is bit-aware selection** (restrict
  `reconstruct_scene` to the routed camera's half when `camera_bit` is
  given), the same spirit as the worker's pin - not made, deliberately: a
  behaviour change before the evidence would be the inference-first mistake.
- Everything the twentieth section left open, including the hardware re-run
  this field is meant to serve.

## 2026-12-06 (latest, twenty-second) — the first log with the camera field: the rich-cloud selector never flipped, and the jitter is discrete multi-state, not camera motion (twenty-second)

The twenty-first section's field earned its keep on the operator's next live
run. `debug_logs/live-2026-12-06-225141`: 48 result events over 14 s, the
tripod/bucket scene, all status preview, 1798-2095 points.

### Observed

- **The engine's camera selector chose IR_L in all 48 jobs. Zero flips.** The
  rich-cloud selector (`reconstruct_scene`'s best-by-points over the
  calibration's camera halves) is exonerated as the cause of the lateral
  flicker on this scene: it never moved between viewpoints. (This run is the
  first evidence; "exonerated always" would be over-reading one scene.)
- **The jitter persists and it is discrete.** Per-line depths sit in small
  quantised state sets, not a noise band: line-1 in {219, 260} mm (~41 mm
  apart, 19/48 frames low); line-3 in {221, 252, 269, 289}; line-4 in
  {231, 236, 239, 259, 277, 297}; line-5 in {286..296} vs ~281; lines 0/2/6
  mostly stable. In several frames (22:51:42, 22:51:49-52) three or four
  lines change state together.
- **No clean correlation with the matching mode or the drop.** by_position
  ran False in 27 jobs and True in 21; the dropped eighth line alternated
  line-20 (23), line-19 (4), none (21); neither predicts which frames hold
  the low states. Traced counts wander 19-21 fragments for 7 fitted lines.

### Derived

The discrete multi-state pattern with several lines moving together, on a
static tripod scene, is not what a camera flip or a global rank permutation
looks like (a rank shift moves every identity at once; here most lines hold
while individual lines hop). It reads as **per-line fragment/surface
switching**: a fan line crossing the bucket meets the front wall, the rim and
the interior, and the traced fragment - hence the mean depth - lands on a
different surface from frame to frame. ~41 mm is a plausible wall-to-wall
span. Untested; the flat-card comparison (states vanish -> surfaces; states
persist -> tracer/rank) is the next discriminator, and the bucket may simply
be the wrong first scene for a jitter verdict.

### Unresolved, said out loud

- Attribution of the flicker: camera flip **ruled out for this run**
  (observed); surface hopping vs. rank/tracer behaviour **open**.
- The selector remains bit-blind in code; it is now observed not to flip on
  this scene, but the bit-aware-selection fix was deliberately not made.
- Everything the twentieth and twenty-first sections left open.

## 2026-12-06 (latest, twenty-third) — the flat-card side of the discriminator: every line inside 0.2 mm, no states, nothing dropped (twenty-third)

The twenty-second section left one discriminator: the same window on a
featureless flat target. `debug_logs/live-2026-12-06-225522`, 43 results over
14 s, is that run (depths 250.9-257.5 mm, seven near-parallel lines - a flat
surface at ~250 mm; the operator's report is "very stable").

### Observed

- Every line's median absolute deviation is 0.02-0.16 mm; total spread
  <= 1.6 mm; no frame is off its line's median by more than 5 mm. The
  bucket run's discrete states (line-1 {219, 260}, line-4 six states) are
  absent entirely.
- All 43 jobs: IR_L, camera bit 0, status preview, by_position true (the
  bucket run mixed rank 27 / position 21), dropped 0, median 3293 points
  (the bucket run's median was 1935).

### Derived

The tracker holds sub-0.2 mm on a flat target, so the bucket's discrete jumps
were not the tracer or the camera selector failing; the twenty-second
section's surface/fragment-switching reading (fan line meeting front wall,
rim and interior of an open bucket) stands as the best explanation of the
bucket jitter. The operator's original "unstable tracking" had two separate
stories: the pane/cloud swap (fixed in 0583f1c, never re-observed since) and
the bucket's geometry (not a defect). The all-position matching here vs. the
bucket run's rank mix is the same story from the matcher's side: a stable
fragment set matches by position; a hopping one falls back to rank.

### Unresolved, said out loud

- Both runs are static scenes; tracking WHILE MOVING is untested since the
  fixes, and the strafing re-run the twentieth section wants still stands.
- The bucket's surface hopping is explained but not mitigated; if the bucket
  is to be a usable live scene, fragment choice per line (longest? nearest?)
  is a design question, not made here.
- Everything the twentieth through twenty-second sections left open.

## 2026-12-07 (latest, twenty-fourth) — the bit->camera mapping is pinned from content: the store's own extrinsics predict bit0 as IR_L to ~7-10 px, and the flipped assignment misses by the baseline (twenty-fourth)

The fourteenth section left one link of the chain open, verbatim: "the
bit-to-store name assignment has not yet been pinned from content, and tags
cannot do it." The cover test says bit0 is the scanner's physical left
window; the store names its IR_L the scanner's left window; but joining those
two crossed a viewpoint frame and was an inference, not a measurement. This
section closes it with the store as ground truth and no new capture.

### Observed

- **The test.** `scratchpad/bit_camera_plane_probe.py` reconstructs each
  exposure bit's scene in its own camera frame (single-camera calibration per
  bit, so the rich-cloud selector is out of the loop and the geometry under
  test is exactly the assignment under test), maps one bit's reconstructed
  line points through the store's `left_to_right` into the other camera, and
  projects with the store's full Brown model. The correct assignment must
  reproduce the other camera's measured line columns; the flipped assignment
  applies the transform the wrong way round and misses by the 68 mm baseline
  projected at the working distance.
- **Measured, flat-150mm / flat-150mm-r2 / flat-200mm / flat-200mm-r2:**
  H1 (bit0=IR_L) predicted-vs-measured column residual **9.9 / 9.8 / 6.6 /
  6.6 px rms** (max 12.4 px); H2 (bit0=IR_R) **868.7 / 869.4 / 554.8 / 555.1
  px rms** (max ~901 px). Margin **88x / 88x / 84x / 84x**, four captures, no
  free geometry. The residual band under H1 is the known distortion-ignoring
  back-projection (`to_xyz` is pinhole) plus the -2..-3 mm depth bias, not a
  mapping error.
- **Card-plane cross-check** (the weaker, independent test, kept in the
  probe): bit0's cloud mapped through `left_to_right` lands on bit1's fitted
  card plane to 2.6-3.7 mm rms; flipped, 6.5-6.7 mm. The plane test alone is
  only ~2x, because the card sits near-perpendicular to the baseline
  translation and slides along its own plane; the column test is the decisive
  one and the plane test agrees with it on every capture.
- **Live corroboration.** The strafe run `debug_logs/live-2026-12-06-225719`
  (94 results) pairs `(bit, camera)` as `(0, IR_L) x 71`, `(1, IR_R) x 18`,
  and `(0, IR_R) x 5`. Under the now-pinned mapping bit0 *is* IR_L, so those
  five `(0, IR_R)` jobs are the engine's rich-cloud selector flipping to the
  other half on a bit-0 scene - not a mapping disagreement. Had the mapping
  been inverted, the bit-0 jobs would have preferred IR_R systematically.
- **Pinned in code.** `pika_depth.CAMERA_BITS = {0: 'IR_L', 1: 'IR_R'}` keeps
  its value; its comment and the `summaries_by_camera` docstring now cite this
  measurement and drop the "NOT yet pinned from content" caveat. New
  `PikaCameraBitMappingTests` (3 tests) pins the constant, the shipped
  calibration's per-capture bit assignment, and re-runs the column-prediction
  measurement on flat-150mm and flat-200mm, demanding H1 < 20 px and an H2/H1
  margin > 10x (observed 84-88x). Battery: 736 tests OK (skipped=11), up from
  733.

### Derived

The store's IR_L is the left window under the same convention as the cover
run, so the scanner's-own-view caveat that kept the mapping open is closed.
The bit is the exact camera key and the tag remains a noisy label; nothing
here changes that. The five `(0, IR_R)` strafe jobs are the selector, and
they are the concrete case the pending bit-aware selection change (restrict
`reconstruct_scene` to the camera matching `camera_bit`) is meant to remove.

### Unresolved, said out loud

- The mapping is pinned for the bench10 walk's two cameras at 150-200 mm;
  the 350 mm capture needs the ridge tracer and was not part of this test.
- Bit-aware selection in the engine is still not implemented; this section
  supplies the mapping it needs, not the change itself.
- The fallback display policy (bit0 traces nothing: fall back to IR_R vs
  hold the last good view) is still open.
- Merging the two cameras and the Milestone-12 item-7 agreement check remain
  blocked on nothing now except their own work; the mapping prerequisite is
  met.

## 2026-12-07 (latest, twenty-fifth) — bit-aware camera selection lands in the engine: a routed scene reconstructs its own camera's half, and the richer-half selector can no longer flip it (twenty-fifth)

The twenty-fourth section pinned the bit->camera mapping and named the change
it was waiting for: "the pending bit-aware selection change (restrict
`reconstruct_scene` to the camera matching `camera_bit`)." This is that change.
The strafe run's five `(bit 0, IR_R)` jobs were the engine's rich-cloud selector
handing a bit-0 scene to the other half whenever IR_R happened to trace more
points; the bit is the exact camera key, so the selection is no longer up for
grabs.

### Observed

- **The change.** `reconstruct_scene` (engine_rust/src/pika_reconstruct.rs)
  now takes a `camera_bit`. When it is set and the calibration carries that
  bit's camera - `bit_camera_name` maps 0->IR_L, 1->IR_R, mirroring
  `pika_depth.CAMERA_BITS` - that camera's half is reconstructed alone and the
  richer-half selector never runs. When the bit's camera is not in the
  calibration there is no half to pin to, so the selector runs unchanged rather
  than answering for a different camera; a calibration with no `cameras` array
  is still plain `reconstruct`. The chosen camera's name lands in the report's
  `camera` key either way.
- **Call sites.** The live path (`pika_reconstruct`, engine_rust/src/lib.rs)
  passes the `camera_bit` it already routes the patterns with. The fusion
  harness (engine_rust/src/fusion.rs) reconstructs stored scenes that were not
  bit-routed, so it passes `None` and keeps the selector's old answer.
- **The prototype mirrors it.** `pika_depth.reconstruct` gains `camera_bit=None`
  with the same rule, so the docstring's promise that it routes "exactly as the
  engine's `reconstruct_scene` does" stays true; its richer-half path is
  untouched for callers that pass no bit.
- **Pinned on both sides.** Rust: `camera_bit_overrides_the_richer_half` (a
  scene the selector wants for IR_R comes back as IR_L under bit 0, and as IR_R
  under bit 1) and `camera_bit_falls_back_when_the_calibration_lacks_that_camera`
  (bit 1 with only an IR_L half present falls back to the selector, answering
  IR_L). Python: `test_camera_bit_reconstructs_that_camera_even_when_the_other_
  is_richer` on the same rule. The engine was rebuilt with
  `.venv/bin/maturin develop --release` so the parity pins and the live GUI see
  it - cargo test alone does not reach the Python module.
- **The live wiring is pinned end to end.** `PikaCameraBitMappingTests.
  test_camera_bit_routes_the_scene_to_its_own_camera_end_to_end` drives the
  real `pika_reconstruct` entry point on the two-camera bench10-walk capture
  with the shipped per-camera calibration: bit 0 comes back `camera=IR_L`
  (1309 points), bit 1 `camera=IR_R` (1271 points), both reconstructed. The
  same scene with no bit is answered by the richer-half selector as IR_R -
  the flip, caught in the act - so the bit is what pins the camera. The
  calibration's device-settings signature is stripped for the test so the
  settings gate (pinned elsewhere, sidestepped the same way by the
  column-prediction test) does not refuse the scene before selection runs.
- **Suites.** Rust 205 lib tests pass (3 ignored) plus 4 and 2 integration, 0
  failed. Python battery: **738 tests OK (skipped=11)**, up from 736 - the two
  new Python pins. The existing cross-language parity tests (blended calibration,
  and the IR_NEAR/IR_FAR cameras test without a bit) still pass against the
  rebuilt engine, so nothing on the no-bit path moved.

### Derived

The flip source is closed at the engine layer: a scene routed to a bit can no
longer be answered for by the other camera's half. The end-to-end pin observes
that routing on a bench capture - bit 0 to IR_L, bit 1 to IR_R, and the same
scene with no bit answered by the selector as IR_R, the flip caught in the act.
What is *not* yet observed is the live consequence - the strafe run's `(0,
IR_R)` jobs should disappear on a re-run, but that needs the scanner and a
strafe pass, and the bench pin replays a static recording, not a live strafe.
The fallback display policy is untouched: when a bit-0 scene traces nothing on
IR_L the engine honestly reports IR_L with no points, and what the window shows
then is the worker's decision, still open.

### Unresolved, said out loud

- The live confirmation (a strafe re-run showing zero `(bit 0, IR_R)` jobs) is
  pending hardware; until then the fix is pinned by the unit tests and the
  bench-capture end-to-end pin, not by a live measurement.
- The fallback display policy (bit0 traces nothing: fall back to IR_R vs hold
  the last good view) is still open. The engine's half of it is honest - a
  bit-0 scene with nothing on IR_L reports `camera=IR_L` and no points - but
  what the window then shows is the worker's call, unmade.
- The bit-aware end-to-end pin runs on one capture (flat-150mm) at one
  distance; the other bench10 distances are not routed through it. The rule
  itself is distance-independent, so this is coverage, not a known gap.
- The 350 mm mapping coverage and the Milestone-12 item-7 agreement check remain
  open on their own work.

## 2026-12-07 (latest, twenty-sixth) — the strafe pass gets a written capture procedure: BENCH-11, decision fixed before any log is read, analysis command verified against the pre-fix run (twenty-sixth)

The twenty-fifth section landed the bit-aware selection; what it left open was
the live confirmation - that the strafe no longer flips. That confirmation needs
a person at the bench, so this unit is its preparation: a procedure that can be
run as printed, with its criterion fixed before anyone reads a log.

### What was written

`docs/PIKA_BENCH_PROTOCOL.md` BENCH-11 - "the strafe pass: does a routed scene
stay on its own camera?" (NOT RUN). It follows the document's conventions: what
it decides and what a pass does *not* settle, equipment, preconditions P1-P5,
the numbered procedure, the analysis command, the decision table fixed in
advance, the failure modes, and leaving the unit. Its shape is the live-window
analogue of the offline benches: the flip is a property of the live job
sequence, so it can only be observed where those jobs are produced, and the
debug log (`gui_python/pika_debug_log.py`, one `result` line per reconstruction
carrying `camera_bit` and `camera`) is what makes the sequence countable.

### The decision, fixed before any run

The run confirms the fix iff, in the session's `log.jsonl`: **C1**
`(camera_bit=0, camera="IR_R")` pairs = 0; **C2** `(camera_bit=1,
camera="IR_L")` pairs = 0; **C3** routed jobs (`camera_bit` 0/1) are a clear
majority - a merged-dominated run (`camera_bit=None` throughout) is
*inconclusive*, not a pass, because the fix only engages on routed jobs. The
fallback display policy is deliberately kept out of the gate: the log records
the *chosen* camera per job, not each bit's outcome, so a fallback to bit 1
looks like an ordinary `(1, IR_R)` job. That question is answered by watching
the window during the strafe, or by adding per-bit observability - not by
counting this log, and BENCH-11 says so in as many words.

### Verified (observed, not inferred)

The analysis command exactly as printed in the document was extracted and run
against the pre-fix strafe log (`debug_logs/live-2026-12-06-225719/log.jsonl`).
It reproduces the pair table the twenty-fourth section recorded: `(0, IR_L)
x71`, `(0, IR_R) x5`, `(1, IR_R) x18`, status `preview x87 / refused x7` - so
the command is executable as written, and the pre-fix baseline it compares
against is the five flips, with zero inverse `(1, IR_L)` flips.

### Unresolved, said out loud

- The run itself is pending hardware. Until someone strafes the scanner, C1/C2
  are criteria, not a result; the fix's live confirmation is not made by writing
  the procedure.
- The fallback display policy stays open. BENCH-11 records that this log cannot
  answer it and that watching the window (or per-bit log observability) must.
- The procedure assumes the per-camera bench10 calibration (P2/P3): a
  single-view calibration carries no `cameras`, the log's `camera` is null for
  every job, and the run cannot answer C1. That is stated as a precondition,
  not pinned in code - the window offers the per-camera fit automatically, so
  the wrong file is an operator slip, and BENCH-11 tells the operator to check.

## 2026-12-07 (latest, twenty-seventh) — the strafe confirms the flip fix on hardware (BENCH-11 passes), and the bucket's residual internal motion gets its first instrumentation: every point now carries the fragment that made it (twenty-seventh)

### The strafe run, against gates fixed before it was run (BENCH-11)

The operator strafed the scanner: `debug_logs/live-2026-12-07-000124` — 93
results over 28 s, two kept frame recordings. BENCH-11's gates, fixed in the
twenty-sixth section before any log was read:

- C1 `(camera_bit=0, camera="IR_R") = 0` — **met** (it was 5 pre-fix).
- C2 `(camera_bit=1, camera="IR_L") = 0` — **met**.
- C3 routed jobs a clear majority — **met**, 93/93 routed: `(0, IR_L) x59`,
  `(1, IR_R) x34`.

Status `preview x91 / refused x2`. The calibration is
`calibrations/pika_per_camera_bench10.json`, status `validated`, so BENCH-11's
precondition (P2/P3) held. The twenty-fifth section's bit-aware selection is
confirmed on hardware: a routed scene reconstructs its own camera's half.
**Observed.**

The two refusals are both `camera_bit=0`, `points 0`, and the problem text
reads "this scene traced line-7..line-13, which the calibration has no fit for
(it was fitted on line-0..line-6)" — the known BENCH-10 line-coverage gap, not
a camera bug. Of the 92 displayed-camera transitions, 5 changed the displayed
camera; reading the worker's display policy (`gui_python/app.py` ~779-786), a
`(1, IR_R)` job means IR_L traced zero points and the view fell back to IR_R —
not a flip. The fallback-display question stays open; this log cannot answer
it.

### The residual symptom, and what the code says about it

The operator reports the live cloud still shows "strange internal motion of
reconstructed lines close to the bucket" — more precisely, "the lower part of
lines moved diagonally upwards occasionally. More than one line at a time.
Sometimes only one."

This is separate from the (fixed) pane swap. The prior static bucket run
(`live-2026-12-06-225141`, twenty-second section) showed **discrete multi-state
depths per line**: line-1 took {219, 260} mm about 41 mm apart; line-3
{221, 252, 269, 289}; line-4 six states. Discreteness is the discriminating
evidence: a flat card holds inside 0.2 mm, so the bucket's line depths are not
smooth averaging — the fragment set switches wholesale between surfaces, and 3-4
lines switch together because the surface rounds share one track pool.

**Derived** (from code, `engine_rust/src/pika_reconstruct.rs`): what the window
draws per line identity is the **mean of every point triangulated for that
line** (`gui_python/pika_debug_log.py` `_line_summary`, `depth_sum/depth_n`). A
line fed by fragments on two surfaces (the bucket's near wall and its far
wall/opening) gets a mean that sits between them and drifts as the fragment mix
changes. So "the line moved" can be "a different fragment of the line is being
drawn." The mechanism is pinned; **what drives the hop** — why fragments land on
different surfaces frame to frame — is **not confirmed**.

The strafe log's per-line spreads conflate with the strafe motion itself, so
they cannot isolate the cause; and the prior bucket runs kept **no frames**,
while the strafe run's two kept recordings belong to the two *refused* jobs. So
the surface-hopping hypothesis cannot be tested on existing pixels — only with
new instrumentation and a stationary run.

### The instrumentation: every point carries the fragment that made it

To turn "the line moved" into "a different fragment is being drawn", the
tracer's per-scene fragment id now rides on every reconstructed point:

- `engine_rust/src/pika_reconstruct.rs`: `ReconPoint` gains `track_id: usize`,
  set from `track.id` — the tracer's own fragment number. `identity` is the
  fitted line; many fragments map to one line, and that many-to-one is exactly
  what the instrumentation exposes.
- `engine_rust/src/lib.rs`: the point dict exposes `track_id`.
- `tools/pika_depth.py` (the prototype and the offline path): the point dict
  gains `track_id` from `track.get('id')` — the Python tracer numbers fragments
  the same way (`kept.sort(key=mid)` then `track['id'] = number`), so the two
  agree.
- `gui_python/pika_debug_log.py`: `_line_summary` keeps, per identity, a
  `fragments` list — one entry per `track_id` with `n`, mean/min/max depth and
  row/column spans. The per-line mean still rides (the window draws it); the
  fragments sit beside it.

Pinned:

- Rust `each_point_knows_the_fragment_that_made_it`: two fragments placed on
  their own lines carry their tracer ids into the points.
- Python `test_a_line_split_across_fragments_keeps_each_one`: one identity, two
  track_ids, two depths — the record keeps the fragments apart instead of one
  drifting mean.
- The parity battery now compares `track_id` values on real captures
  (flat-250 and friends), so the engine's exposure and the prototype's agree.

Battery: Rust 206 lib tests (0 failed); Python 739 OK (skipped=11). The live
path (`gui_python/pika_preview.py` ~400) runs the reconstruction in the engine
whole and stores it as the preview's `result`, so the window's debug log reads
engine points carrying `track_id`.

### What this sets up, and what it does not settle

- The next move is one short **stationary** bucket run: if line-1 carries
  fragments at both 219 and 260 mm and the reported mean follows the mix,
  fragment hopping is confirmed on pixels. **Not yet run** — it needs the
  scanner.
- The driver of the hop (why fragments land on different surfaces) is
  **unresolved**. The instrumentation exposes it; it does not explain it.
- The fallback display question (the hand-off to IR_R mid-strafe) stays open;
  this log cannot answer it.

## 2026-12-07 (latest, twenty-eighth) — the stationary run confirms the mechanism: a stateless matcher re-assigns boundary fragments and per-line fit inversion turns it into a depth jump; the frames-kept toggle makes the trigger testable (twenty-eighth)

### The stationary run, and what it rules out

The operator held the scanner still on the bucket:
`debug_logs/live-2026-12-07-004255` — 89 results, every one `status: "preview"`,
every one `camera: "IR_R"` / `camera_bit: 1`, zero camera flips, `tape_mm: None`,
calibration `calibrations/pika_per_camera_bench10.json` (`validated`). So the
symptom is **stationary, single-camera** — not the camera selector, not scanner
motion. **Observed.**

The per-line depth spread over the 89 results is the symptom, quantified:

| identity | depth_min | depth_max | spread | col | row |
| --- | --- | --- | --- | --- | --- |
| line-0 | 256.2 | 258.1 | 1.9 | 287-290 | 478-481 |
| line-1 | 258.3 | 258.8 | 0.4 | 380-381 | 479-481 |
| line-2 | 257.6 | 272.3 | 14.7 | 469-476 | 478-543 |
| line-3 | 257.1 | 282.5 | 25.4 | 556-581 | 219-495 |
| line-4 | 259.0 | 274.7 | 15.7 | 648-656 | 475-544 |
| **line-5** | **224.8** | **306.2** | **81.4** | 681-766 | 346-554 |
| line-6 | 255.0 | 280.8 | 25.8 | 829-852 | 304-478 |

The right-most lines move; the left-most hold inside 2 mm. **Observed.**

The fragment budget is conserved across the run: `traced: {11: 47, 10: 37, 9: 3,
12: 2}`, `matched` identical per record, `fitted: {7: 89}`, `dropped: {0: 89}`,
`dropped_ids` always `[]`. So the hop is **pure re-assignment** — no fragment
appears or vanishes; they move between lines. **Observed.**

### The decisive pair: rec05 vs rec06

Two records at identical `traced: 10`, one second apart. The stable fragments keep
position, depth *and* line; the flippers change depth exactly when they change
line. **Observed.**

- Stable: 282 mm @ c735-769 (line-5) and 281 mm @ c830-861 (line-6), both records.
- Flipper 1, the c676-724 fragment: rec05 puts it on **line-5 at 224 mm**
  (n142, r670-954); rec06 puts it on **line-4 at 347 mm** (n97, r759-954).
- Flipper 2, the c772-800 fragment: rec05 on **line-6 at 210 mm** (n36); rec06 on
  **line-5 at 369 mm** (n102) plus a 387 mm sliver (n11).

Depth comes from the matched line's fit (`depth_of`/`depth_at`,
`engine_rust/src/pika_reconstruct.rs` ~88-120:
`depth = fit.coefficients[1] / (across − shape_at(fit, along))`). The matcher is
stateless: `match_tracks_to_lines` / `match_tracks_multi_surface` re-derive the
whole assignment from the current frame's tracks and keep no memory of the
previous job's lines. So a fragment that lands on a different adjacent line is
read through a different fit, and the depth jump is the **fit inversion**, not a
measurement change. **Derived** (from code).

The flippers localise to the line boundaries (line-4 ≈ c581-680, line-5 ≈
c676-770, line-6 ≈ c773-862). The states flip together with line-6 leading, and
`traced` alone does not determine the state. `row-untraced` is ruled out as the
driver — it is a per-point rejection, not a fragment-level one. **Observed.**

### What is confirmed, and what is not

- **Confirmed (Observed):** the mechanism. A stateless matcher re-assigns
  boundary fragments between adjacent lines, and per-line fit inversion turns that
  into a depth jump. The bucket's right-most bottom line moves while the scanner
  is held still. The twenty-seventh section's instrumentation is what made this
  readable.
- **Not confirmed — the trigger.** Why a boundary fragment's assignment flips from
  frame to frame. Two candidates: the fragment's own pixels move (tracer jitter or
  scene/illumination drift), or the pixels hold and the global assignment shifts
  under them (matcher sensitivity to *other* tracks). The log's fragment extents
  do change at the flip (c676-724 → c676-709, r670-954 → r759-954), but that
  extent is measured over the fragment's *reconstructed points*, which a
  re-assignment to a different line's extent gate can trim — so the log cannot
  tell "pixels moved" from "gating trimmed". **This needs the pixels**, and the
  run that best shows the symptom kept none.

### Why the run kept no frames, and the toggle that fixes that

The keep-condition in `LiveDebugLog.log_result` was
`if problems or preview.get("cloud") is None:` — a clean preview logs one line and
discards its periods, by design (the module docstring says so). A stationary scene
produces only clean previews, so the trigger test was impossible on the very run
that shows the symptom.

`gui_python/pika_debug_log.py` gains the `ALL3DSCAN_DEBUGFRAMES` env var
(constant `DEBUGFRAMES_ENV`, line 62) and a
`keep_preview_frames: bool | None = None` constructor argument — `None` asks the
environment, an explicit `True`/`False` wins. The keep-condition is now
`if (problems or preview.get("cloud") is None or self._keep_preview_frames):`. It
defaults **off**, so a clean result still keeps no frames and
`test_a_clean_result_logs_a_line_and_keeps_no_frames` still passes. The env-var
route follows the `ALL3DSCAN_FEED` / `ALL3DSCAN_MESSAGES` precedent and needs no
app change — the window builds the log bare at `gui_python/app.py:1165`. The kept
recordings are already in the `pika_capture.py --out` format, so they stay the
replay path; no new capture tool is needed.

Pinned:

- `test_a_clean_result_keeps_frames_when_preview_frames_are_asked_for` — a clean
  preview with `keep_preview_frames=True` keeps a recording that replays through
  `pika_replay.load_recording` + `observations` with `rejects == []`.
- `test_the_debugframes_environment_variable_turns_preview_frames_on` — the env
  var turns preview frames on for a bare log; an explicit `keep_preview_frames=False`
  overrides it.

`gui_python.tests.test_debug_log`: **20 OK** (was 18).

### BENCH-12, the frames-kept capture

Written into `docs/PIKA_BENCH_PROTOCOL.md` with its decision and gates fixed
before any log is read. The run is a stationary bucket capture under
`ALL3DSCAN_DEBUGFRAMES=1`. Gates: **C1** at least one boundary-fragment flip in
the log (else inconclusive); **C2** the boundary fragment's tracked `(row, column)`
set before vs. after the flip — holds ⇒ re-assignment (matcher-driven), moves ⇒
tracer/scene-driven; **C3** the log's extent change agrees with C2. Every analysis
command was verified to run verbatim: the per-record fragment dump needs only
`log.jsonl`, and the offline re-trace (`tools/pika_depth.py --json`) carries a
device-settings caveat — `settings_match` in `tools/pika_scene.py` may refuse, as
it did on the strafe recording — and a gating caveat. **Not yet run** — it needs
the scanner and the operator.

### What this sets up, and what it does not settle

- The trigger test (BENCH-12) is the next move; it needs the operator.
- The fix is gated on the trigger and is **not** attempted yet: temporal hysteresis
  (prefer the previous job's line within tolerance) if the pixels hold, tracer or
  scene work if they move.
- The fallback display question (the IR_R hand-off mid-strafe) stays open; this
  log cannot answer it.

## 2026-12-07 (latest, twenty-ninth) — live line-stereo: the verification burst proves the two-camera split, and the window grows a second live mode that needs no calibration (twenty-ninth)

The operator chose option A: real live stereo, not an offline recording. Two
things landed - the measurement that makes it possible, and the mode itself.

### The burst (observed)

`tools/pika_dualcam_test.py --capture captures/live-stereo-verify --frames 32`
on the connected scanner (already in `Laser Lines Scan`, so no mode write and
no DEVICE_BUSY; `tools/pika_state.py` had probed clean first, exit 0). 32
frames from `/dev/video0`, 0 short, `frames.raw` 39,321,600 B, gates restored
to dark afterwards.

Census: exposure slot (field 4) `{0: 17, 1: 15}`; camera tag (field 1)
`{3084: 16, 3340: 16}`; the (slot, tag) pairs are crossed on 9/32 frames -
the tag is noise, the slot is exact, exactly as `tools/pika_depth.py`'s
retraction of 2026-12-07 said.

Verification (`/tmp/verify_stereo.py`, kept in the session log): average the
views each way, `np.correlate` the column lag, run `pika_line_stereo`:

| Split | Column lag | Result | Verdict |
|---|---|---|---|
| exposure slot | **217 px** | cov 0.646, **277.2 mm** (883 pts); reversed → 548.6 mm | real inter-camera stereo |
| camera tag | 0 px | cov 0.18–0.27, medians 271–521 mm | views are identical blends |

Slot 0 = the left camera, matching the `stereo-200` convention. **The 277 mm
verifies the mechanism, not accuracy** - the target was not tape-measured -
so the ±10 mm claim stays with M13.2.

### The mode (built)

Strictly additive; the fan path (`preview_for_periods` → `pika_reconstruct`)
is untouched, byte for byte.

- `gui_python/pika_preview.py`: `preview_for_stereo_periods(periods)` - the
  live counterpart of `preview_for_stereo_directory`. Averages every slot0
  frame into one camera's view and every slot1 into the other's (float64
  sums → u8), runs `all3dscan_engine.pika_line_stereo` in **both orderings**,
  keeps the higher-coverage one (content decides left/right, never the tag),
  stamps `"identity": "line-N"` per point, reuses M13.2's 25% gate as the
  weak-stereo line, and rides the gauge off the points with no centre marker
  (no fan calibration frame to read).
- `gui_python/panels.py`: a `Live line-stereo` checkable button under
  `Reconstruct live 3D`, enabled with the device (not with a calibration),
  reset signal-blocked by `clear_pika` like its fan neighbour.
- `gui_python/app.py`: `live_stereo_requested(token, periods)` signal;
  `LiveReconstructWorker.reconstruct_stereo` slot (lazy engine import, same
  two answer signals as the fan job); `_on_live_stereo_toggled` flips
  `_live_stereo` and lifts the live button's calibration gate while stereo is
  on; `_offer_live_reconstruct` dispatches the slot-ordered periods to the
  stereo signal, **refuses a period whose two buffers are not two different
  exposure slots** (`stereo-slot` note in the debug log - a guessed half
  blended into the averages is the zero-lag view that matches nothing), and
  needs no calibration at all (the rig is embedded via
  `PikaStereo::from_resource`); `_keep_live_frame` and `_clear_pika` carry
  the mode through.

### Pinned (observed)

- `gui_python.tests.test_pika_preview.LiveStereoPreviewTests`: **7 OK** -
  averaging into one view per camera, both orderings run with content
  deciding, line identities, the weak-stereo line, the no-periods refusal,
  the shape refusal, the gauge.
- `gui_python.tests.test_app.PikaLiveStereoTests`: **7 OK** - the stereo
  dispatch, no-calibration dispatch, the slot refusal, the worker slot, the
  toggle flag, a stereo result presenting like any other cloud, and the
  panel button riding with the device not the calibration.
- Full GUI suite: **350 tests, the same 2 pre-existing `test_viewport3d`
  gradient failures as before the change** (confirmed by stashing: 336 tests,
  identical 2 failures; they pass in isolation - an ordering artifact of the
  suite, not of this work).
- Offscreen wiring: button exists/disabled-by-default, one receiver on each
  new signal, fan signal and button intact, `set_pika`/`clear_pika` sync.
- **The burst through the new path**: the 28 slot-ordered adjacent pairs of
  `captures/live-stereo-verify` through `preview_for_stereo_periods` →
  status `preview`, **889 points, median 281.6 mm, coverage 0.652**, no
  problems. Same mechanism as the scratch verification (277.2 mm / 0.646);
  the small difference is the averaging window (28 adjacent pairs here vs
  the full-buffer average there).

### What it does not settle

- The metric scale of live line-stereo is **unverified** - no tape-measured
  live distance yet. M13.2's multi-distance evidence still needs the
  operator and a tape (150/250/300 mm); `stereo-200` remains the only clean
  offline distance.
- Only slot-labelled periods are used; a stream whose metadata never
  validates will gather nothing (the `stereo-slot` note says why).
- The toggle takes effect on the next job; periods gathered under the fan
  mode are (slot0, slot1) pairs either way, so nothing is wasted by a
  mid-session switch.

## 2026-12-08 (latest, thirtieth) — the line-stereo audit comes back clean and the smoothness regularizer lands: the burst's outliers are gone and its spread halves, but its scale is still untaped (thirtieth)

### The audit (operator's, this session)

The line-stereo implementation was audited before any change: the rig maths
in `pika_stereo.rs`, the epipolar polyline and both `dp_assign` DPs
(sample-level and track-level) are **correct** — there is no coding bug.
The ±30 mm errors and the job-to-job flips are **fundamental**: the parallel
DOE fan makes per-pair correspondence ambiguous (a neighbouring ridge sits
at near-zero epipolar distance, and the ray-gap cannot separate them
either), which lets the track-level rank assignment pick wrong pairings off
an ambiguous cost — made worse by extra/flickering tracks (10–12 detected
vs ~7 real lines) and a narrow usable `min_signal` band. **Observed /
derived** as stated by the audit; the mechanism below is what the fix had
to work around.

### What landed (engine_rust/src/pika_line_stereo.rs)

- `assign_tracks_continuous`: among monotone, one-to-one left→right track
  pairings, the one whose per-pair median depths (triangulated from each
  pair's matched samples, gap- and band-gated, via `pair_depth_summary`)
  are smoothest along the column order wins. Cost = skip penalty ×
  unmatched tracks + Σ |Δdepth| + a small epipolar tie-break; the DP runs
  over (left rank, its right rank), paying skips between consecutive
  matches on the transition.
- `LineStereoConfig` grows `track_smoothness` (default on — every M13.1
  gate now exercises the regularizer), `min_pair_matches` (3: a pair must
  triangulate at least this many in-band samples to supply a depth) and
  `smoothness_tie_break` (0.05 px per mm — can never override a 1 mm
  roughness difference, since per-match epipolar distance tops out near
  `max_epipolar_px`).
- `LineStereoResult` grows `track_assignment` ("continuous" / "epipolar" /
  "none"), exposed in the `pika_line_stereo` dict and the `.pyi`: the same
  observability move the chosen camera got, so a log can say which path
  ran.

### One deliberate deviation from the approved plan

The plan said: fall back to the epipolar-only matching if **any** left
track lacks a usable pair. Built as specified, that veto fired on the
burst and threw the regularizer away for every good track. Temporary
instrumentation showed why: the refusing rank was a junk track with 2
candidate pairs and zero usable depths — and the "safe" epipolar fallback
is exactly what had been matching things to 216 mm. The safety property
the fallback exists for (never guess about an unplaceable track) the DP
already provides structurally: a rank with no usable pair stays unmatched.
The refusal now fires only when **no pair anywhere** supplies a depth.
Recorded here because the ledger's job is to keep the plan honest.

### Measurements (observed, `.venv` + `maturin develop --release` from the repo root)

Burst — `captures/live-stereo-verify`, 28 slot-ordered pairs through
`preview_for_stereo_periods` (the same harness that produced 281.6 mm /
0.652):

| | before | after |
|---|---|---|
| track_assignment | epipolar | **continuous** |
| coverage | 0.652 | **0.813** |
| median depth | 281.6 mm | 281.0 mm |
| per-track medians | 216.3, 217.5, 254.0, 274.1, 275.8, 285.0, 288.7, 294.9 | 254.0, 274.1, 275.8, 277.1, 277.3, 285.0, 288.7, 294.9 |
| per-track spread | 78.6 mm | **40.9 mm** |

The 216/217 mm outliers are gone; the chain the DP chose (274.1 → 275.8 →
277.1 → [skip] → 254.0 → 277.3 → [skip] → 285.0 → 288.7 → 294.9) is what
the diagnostics predicted before the code ran. The median did **not** move
toward the fan's ~255 mm, and it could not: the fan path **refuses** this
capture (`preview_for_periods` against `pika_per_camera_bench10.json`:
"taken at different device settings than the calibration"), and the target
was never tape-measured — the 277 mm burst has always verified the
mechanism, not accuracy. The 254.0 track sits ~23 mm under its column
neighbours: true geometry (the bucket run showed real per-line motion of
that order) or a residual mis-pairing is **unresolved** without a tape.

`captures/bench08/stereo-200` (tape-typed 200 mm): 200.05 → 200.1 mm
through the **continuous** path, spread 1.1 mm, unchanged.

### Suites and artifacts

- `pika_line_stereo` module: **13 tests** (7 existing, all now running
  with the regularizer on by default — the M13.1 gates pass unchanged —
  plus 6 new: skip-vs-roughen, tie-break, pair-less-rank-skipped,
  nothing-usable refusal, continuous-path-runs, fallback equivalence).
- Full Rust: **219 lib** (baseline 213) + 4 + 2 integration + scratch
  files, all green. GUI suite: 350 tests, the same 2 pre-existing
  `test_viewport3d` failures (suite-ordering artifact, unchanged).
- Wheel: `maturin build --release` from the repo root (the root
  `pyproject.toml` is the correct build config — `module-name =
  all3dscan_engine`; a first `maturin develop` misstep cost one
  uninstall/reinstall cycle, the known trap, resolved) →
  `engine_rust/target/wheels/all3dscan-0.1.0-cp314-cp314-linux_aarch64.whl`
  with the stub.

### What stays open

- **The burst's absolute scale.** No tape on that target; the fan
  cross-check is impossible on this capture. M13.2's 150/250/300 mm tape
  runs remain the gate for any metric claim, regularizer or not.
- **The remaining 40.9 mm spread**, including the 254.0 track's 23 mm dip
  under its neighbours — unresolved between true geometry and residual
  mis-pairing.
- **Job-to-job stability on hardware** — the flips the audit named are a
  live-window symptom; the offline burst cannot show whether the
  regularizer also stabilises them. The strafe/stationary re-run through
  the live window still needs the scanner.
- The narrow usable `min_signal` band the audit named is untouched by this
  change — it is a capture-side knob, not an assignment-side one.

## 2026-12-09 (latest, thirty-first) — the job-to-job depth flip was a double-traced fan line pressuring the skip-minimising matcher: a temporal gate withholds the jump, and left-track dedup removes the cause (thirty-first)

### The flip, observed

The thirtieth section left "job-to-job stability on hardware" open: the audit
named flips, and the offline burst could not show whether the regularizer
stabilised them. The scanner answered. Session
`debug_logs/live-2026-12-09-094514` (162 results, ~31 s, a floor sweep ending
at 25) shows the median depth flipping bimodally between ~218 mm and ~185 mm
every ~1-2 s while the rig and the scene are static. **Observed** from the
session's `log.jsonl`: at floor 25, 47 jobs / 350 line readings, layering
254 box (206-230 mm) / 93 desk (170-195 mm) / 3 other; 20 of the 47 jobs
contain a desk-layer dip. The box-vs-desk identification is **inferred** (the
target was not re-taped); the flip itself is measured.

The working hypothesis at this point was that the tracer's filter
"discriminates too much". That was wrong — `pika_tracer.rs` is purely
image-domain. The fix belongs in the matcher's track model.

### The mechanism, measured

A temporary, env-gated (`ALL3DSCAN_LS_DEBUG`) dump was compiled into
`pika_line_stereo` to print, per left track, every candidate right track's
assigned-sample depth range. It was removed before shipping; production output
is byte-identical without the env var. On the session's two flip frames:

- **Observed** — the left camera traces **8** tracks in both frames, but two of
  them (col 1036 and 1039) sit 3 px apart with `span=0`: one fan line
  double-traced. The right camera traces 8 tracks in frames-56 but **9** in
  frames-57 — it splits a line into fragments (252 + 260).
- **Observed** — the dump shows the straddling left track L1 (col 595)
  committed to a desk-only right fragment in frames-57 (168-194 mm) while a
  straddling right track (189-245 mm) sat available — and the straddling pair
  is exactly what frames-56 chose (188-246 mm).
- **Derived** — the cause is `TRACK_SKIP_PENALTY = 1.0e6`: skips are minimised
  first and roughness only breaks ties. The extra left track plus the
  right-camera fragments pressured the DP into the all-8-matched i-th→i-th
  chain, committing the straddling tracks to desk-only fragments. The
  straddling solution lost on **skip count**, not roughness. Camera ordering
  is not the cause: the reverse ordering measures worse (coverage 0.15-0.18,
  median ~545 mm).

### The stopgap: a temporal gate

Before the matcher could be fixed, the flip had to stop reaching the cloud.
`StereoTemporalGate` (`gui_python/pika_preview.py`) holds each live line to
its recent depths: lines are tracked by **image column** (the engine's
`track_id` churns job to job; the fan's columns do not), a short window of the
line's recent accepted depths is its reference — a median, so a stray reading
cannot drag it — and a reading that jumps more than `max_jump_mm` (10 mm) while
its column holds (within `max_column_px`, 15) is withheld from the job. The
first `window` (5) observations are accepted unconditionally (seeding). The
gate is result-level policy at the phase boundary, owned by the live worker
and reset via a queued signal; the per-job Rust matcher stays stateless, as
its contract requires.

**Observed**, scored against the flip log's absolute layering (box 206-230 /
desk 170-195), never the gate's own output: 87 of 93 desk-layer readings
suppressed (93.5%), 0 of 254 box-layer readings falsely dropped (0.0%), 0 of
3 "other", one dip job of 47 surviving (the seeding transient).

The user field-tested the gated build: the lines were "stationary, which is an
improvement" — but they "come and go". **Observed** from
`live-2026-12-09-103605` (108 results): 95 of the 108 withheld lines
**vanished** (no kept line within 15 px of their column). Withholding a wrong
depth cannot substitute for producing the right one. The gate suppresses the
flip's symptom; it does not reconstruct both surfaces of a straddling line.
That is the matcher's job.

### The fix: left-track dedup

The originally authorised fix was a literal edge-aware split (a straddling
track divides into two fragments at a depth discontinuity, each assigned to
its own right track). The instrumented diagnosis showed a narrower cause —
the track-count mismatch — so the narrower fix landed first.

`engine_rust/src/pika_line_stereo.rs` grows `track_dedup_px` (default 10.0,
`0` disables) and `dedup_duplicate_tracks`: left tracks whose mean columns
fall within a single-linkage run of `track_dedup_px` are one physical line,
and the run's **longest** trace is kept. The shorter duplicate is dropped,
not merged — merging would need the samples re-sorted and risks duplicate rows
tripping `dp_assign`'s strict-increase uniqueness constraint (the 2026-12-07
pile-up). The fan's lines sit ~85-90 px apart, so 10 px cannot merge two real
lines. Dedup runs before any pairing, so the DP sees one track per line;
`tracks_left` / `per_track` now report distinct lines. The cost model is
untouched.

**Observed**, on the session's six recorded frame pairs (the same
`pika_line_stereo`, both-orderings harness as the thirtieth):

| frames | before | after |
|---|---|---|
| 56 | 212 mm (straddle) | 217.7 mm (straddle) |
| 57 | **187 mm — desk commit, the flip** | **218.6 mm (straddle)** |
| 58-61 | (bimodal) | 218.2 / 217.4 / 217.4 / 218.4 mm (all straddle) |

Every left track now straddles (points on both the desk and box layers), the
median holds within ~1.2 mm across all six jobs, and `tracks_left` falls 8→7
(the double-trace is gone). Re-running the shipped gate over the same six jobs
**withholds 0 lines** — it was withholding in every dip job: the matcher
straddles stably, so the gate has nothing to catch. It stays as a safety net.

### Suites and artifacts

- `pika_line_stereo` module: **16 tests** (the thirtieth's 13, plus 3 new dedup
  tests — keeps-the-longer-of-a-double-trace, leaves-well-separated-tracks-
  alone, disabled-at-zero). `cargo test --release --lib` green.
- Full Python suite: 365 tests, the same 2 pre-existing `test_viewport3d`
  OpenGL failures (suite-ordering artifact, unchanged).
- The env-gated diagnostic was removed before shipping; the installed editable
  wheel carries the clean build. The `.pyi` documents that `tracks_left`
  counts distinct fan lines.

### What stays open

- **Hardware re-validation.** The fix is proven offline on recorded frames; the
  live sessions after the install (`live-2026-12-09-112703*`) are single-job
  tests that were refused (weak stereo / file-not-found), not a field run. The
  strafe/stationary re-run through the live window still needs the scanner.
- **The 10 px threshold** is tuned for this fan's ~85-90 px spacing. Whether it
  generalises is unresolved, and `track_dedup_px` is not yet a Python parameter.
- **The right camera still splits lines** (the 252 + 260 fragments). Left-dedup
  was sufficient here; right-fragment grouping is the next lever if another
  scene still flips.
- **The literal edge-aware split** remains the general solution for a straddling
  track whose other layer is not available on any right track; it was not needed
  for these frames.
- The desk identification (~185 mm) and the box/desk absolute scale remain
  **untaped** (M13.2's gate). Why col 500 was immune to the flip (0/108
  withheld) is unresolved.

## 2026-12-10 (latest, thirty-second) — the live line-stereo floor is no longer a constant: the scene measures its own, and the ladder is validated against every recording on disk (thirty-second)

Follow-up to the thirtieth and thirty-first. The floor (`min_signal`) handed
to `pika_line_stereo` was a single constant — `AUTOSTART_PIKA_FLOOR = 25`, or
the operator's spinbox. Measured 2026-12-09 with `tools/pika_floor_study.py`
over the dark-box session (`live-2026-12-09-193014`, seven recordings) and a
diverse set of sessions on disk, the constant is wrong in both directions, and
the response that makes it wrong is not smooth.

**Observed — the floor is not a pure gate.** `min_signal` plays a triple role
in the ridge tracer (`engine_rust/src/pika_tracer.rs`): the seed amplitude
floor, the follower's break threshold (`ridge_across` returns None once the
profile drops below it), and — through `normal_width` — the follower's search
width. Changing it changes the follower's geometry, not just what it admits.
Coverage's response to it is non-monotonic and matcher-driven: on frames-01 of
the dark-box session, floor 25 gives coverage 0.52, floor 20 gives 0.68, floor
30 gives 0.85.

**Observed — the response is a staircase at integer grey levels.** On the
2026-12-08 box scene (`live-2026-12-08-220514`), floor 29.9 gives coverage
0.24 while floor 30.0 gives 0.64: a 0.1 grey-level shift flips the follower's
geometry. A fractional floor can therefore sit in the gap below a cliff and
miss the scene's optimum by a hair. The ladder's seed and rungs are whole
levels for this reason.

**Observed — no single statistic predicts the optimum.** Across the diverse
set: p99 33.3 (the 2026-12-07 high-contrast session) wants ~46–50, while p99
36.9 (the box scene) wants 30; the background is pinned near 16 everywhere
while p99 spans 16.3–49.4 and local contrast spans 0.12–4.06. A formula
fitted on this data would be a tuned constant in disguise — the dark-box scene
alone wants 30, so "30" fitted there is that constant again. The floor is
chosen by measurement instead.

**Built — `gui_python/pika_floor.py`.** The seed is `p99 + 3` (whole levels),
the ladder is `{seed−10, seed, seed+10}` clamped to [10, 90], and a scene with
no structure above the noise (`p99 ≤ bg + 2σ`, the m4 flat-field frames) runs
one candidate instead of six. `choose_floor(run, view_a, view_b, ...)` takes
the matcher as a callable — no engine or Qt import — runs both orderings at
every rung, and keeps the best by `(coverage, points, −floor)` under a points
guard (`MIN_POINTS_FRACTION = 0.5`): coverage alone would crown the dim
session's 29-point single track (coverage 0.97) over the 190-point six-track
run. A run that raises — or overruns `MATCH_TIMEOUT_S = 2.0` — is skipped, not
fatal. The worker caches the chosen floor and re-ladders only when p99 drifts
by more than `P99_DRIFT = 8`; `reset_temporal` clears the cache. `average_
periods` was extracted from the live preview so the worker's statistics and
the matcher read byte-identical views.

**Built — the knob.** The Live panel's floor spinbox now reads **Auto** at 0
(range 0–255); `AUTOSTART_PIKA_FLOOR = 0`. Auto is normalised to `None` at the
emit point so 0 never reaches the engine, and `live_stereo_requested` /
`reconstruct_stereo` carry the floor as `object` (a `float` signal type would
coerce `None`). A manual value stays an override. The chosen floor is written
to the result (`stereo_floor`) and to the debug log.

**Observed — a floor below the scene's signal can hang the matcher.** Floor 13
on the dim 2026-12-06 session (`live-2026-12-06-101626`) ran past 25 s without
finishing: at a floor that admits noise the tracer's track count explodes. The
binding releases the GIL during the call (`py.detach`), so the ladder runs each
candidate in a daemon thread and abandons one that overruns 2 s. This is a
safety net, not the plan — the proper fix is a track cap in the Rust matcher,
which is open below.

**Validated against every recording on disk** (replaying through the real
engine, `/tmp/ladder_validate.py`). No hangs; the chosen floors:

| session | scene | p99 | ladder | chosen | coverage | points |
|---|---|---|---|---|---|---|
| 193014 | dark box | 27.5 | 20/30/40 | **30** | 0.85 | 1405 |
| 220514 | box scene | 36.9 | 30/40/50 | **30** | 0.64 | 1055 |
| 000124 | high contrast | 33.3 | 26/36/46 | 46 | 0.93 | 1447 |
| 011924 | bright | 49.4 | 42/52/62 | 62 | 0.81 | 461 |
| 101626 | dim (degenerate) | 19.7 | 13/23/33 | 23 | 0.70 | 150 |
| 202821 | garbage | 28.8 | 22/32/42 | 22 | 0.00 | 0 |

The dark-box and box scenes land on their measured optimum (30); the bright
scene's 62 covers more than the study's swept 50 (0.81 vs 0.79); the dim scene
completes (floor 13 timed out and was skipped) and the points guard correctly
refused its degenerate 29-point track in favour of the 150-point run; the
garbage scene completes with an empty result that the weak-stereo warning
catches downstream.

**Suites.** `gui_python/tests/test_pika_floor.py`: 14 hermetic tests (the
selection rule with the matcher replaced by a table, the whole-level ladder,
the clamps, the degenerate-scene guard, and the timeout skip). The live-preview
and window tests gained the Auto-floor cases (the scene picks and reports it,
a flat scene runs one candidate, a manual floor is recorded, the cache holds
across the session and re-picks on drift, `reset_temporal` clears it). Full
Python suite: 405 tests; the failures are the two pre-existing
`test_viewport3d` render tests and the scanner-presence-dependent colour test
(`findData("pika")`), neither related to this work.

### What stays open

- **The matcher hang is worked around, not fixed.** `pika_line_stereo` should
  cap its track count (or bound its matching) so a low floor degrades instead
  of running forever. That is a Rust change; the Python timeout is the stopgap.
- **Camera A's missing lines are scene-side.** On the dark-box session the
  slot-0 camera resolves only 4 of the 7 fan lines at any floor (a fan-fit
  sweep, 2026-12-09); matting spray or a lighter target is the lever, not code.
- **The ladder's rungs are tuned to the scenes measured.** ±10 around the seed
  bracketed every optimum on disk and each rung proved load-bearing, but a
  scene whose optimum sits further from the seed would be missed. The timeout
  and points guard keep such a scene from being *wrong*, only from being
  suboptimal.
- **Hardware re-validation.** The ladder is validated offline on recorded
  frames; the live window under Auto has not been run on the bench since the
  change (the scanner is off the bus).

## 2026-12-10 (latest, thirty-third) — the matcher's worst case is bounded by a physical fact, not a tuned constant: a wandering track cannot outlive the frame, and a follow cannot outlive the diagonal (thirty-third)

Follow-up to the thirty-second. The adaptive floor runs the matcher at several
candidate floors, and the ladder's 2 s abandonment (`MATCH_TIMEOUT_S`) was
holding the live window together while a too-low floor hung underneath it. This
section removes the hang at its source and records where the cost actually was.

**Observed — the hang is wandering tracks, not track count.** On the dim
2026-12-06 recording at floor 13, the tracer returned a 16 456-sample track
against a 25 100-sample one (measured 2026-12-10, `pika_trace_curves`). The
matcher's candidate allocator (`dp_assign`) builds an n×m matrix over the two
views' sample pairs — 16 456 × 25 100 ≈ 413 M cells, ~3.3 GB, per ordering —
and the run never finished (past 25 s, measured 2026-12-09). At floor ≥18 both
scenes are clean (8–9 tracks, max 160–480 samples) and the matcher is ~135 ms.

**Observed — the residual cost is tracing, not matching.** Per-phase
instrumentation (`Instant` inside `line_stereo`, added and since removed) put
the match phase at 35 ms and the trace at 3.14 s of a 3.18 s total on floor 13.
An earlier out-of-band `pika_trace_curves` probe had read tracing as 0.32 s and
sent the investigation to the wrong phase; measuring inside the function is what
settled it. A first bound — dropping tracks longer than the frame — took the
worst case to 3.15 s by killing the candidate blow-up, leaving tracing as the
residual.

**The fix — two physical bounds, no tuned constants.**
- `drop_wandering_tracks` (`pika_line_stereo.rs`) drops any track longer than
  the frame's long edge (1280 px): the follower moves 2 px per step, so a
  full-frame line is ~640 samples and 1280 is ~2× headroom. Drop, not
  truncate — a truncated wanderer stays in the geometry as an impossible object
  and keeps the clustered-pool blow-up.
- `FOLLOW_GUARD = 1200` (`pika_tracer.rs`) caps one follow direction's steps.
  A real line is at most the 1280×960 frame's diagonal (1600 px), 800 steps at
  2 px each; 1200 leaves 1.5× for gap extrapolation. The bare cap it replaces
  was 5000. Phase timing before/after: one view's follow ran 2.61 s under 5000
  and 0.22 s under 1200.

**Measured — the worst case is bounded and the healthy floors are untouched.**
Floor 13 on the dim recording: 0.33 s (was >25 s). Floor 25 on the 2026-12-10
session: 0.86 coverage / 1033 points, bit-identical before and after; floor 30
on the dim recording: 0.97, unchanged. Full Rust suite: 223 passed, 0 failed,
3 ignored. The 2 s Python abandonment stays as a safety net but no longer fires.

**What stays open.** The bounds are sized for the Pika's fixed 1280×960 frame
and `FOLLOW_STEP = 2`; a different frame or step would need them revisited
(noted in the code). The shaky reconstruction the operator reported (35.5 mm
median fragment depth spread over 1084 fragments in the same session) is a
separate thread and is not addressed here.

## 2026-12-11 - the seed gate was the wall; lowering it recovers the dim top, the DP is the next wall

**Observed - the untracked top fragments sit below the old seed floor.** The
dim-top probe (`engine_rust/tests/scratch_dim_top.rs`) measured the window of
rec 09's missing top fragments (cols 750-990): ridge strength up to 2.82 with
exactly one ridge >= 2.5, while the tracked top fragment medians 2.45. The
old `FOLLOW_SEED_STRENGTH = 2.5` sat between the two populations and refused
the seeds. At 1.0 all three fragments trace on rec 09 and rec 02's extra curve
is a real 245-sample fragment (`[c754-811 r1-495 n245]`), not noise; matched
samples rise 12-27% on all three live records (rec 09: 1846 -> 2065; rec 02:
1901 -> 2405). The operator waived the geometry bench for the promotion; the
follower's light gate still kills seeds that cannot keep finding lit ridge.
Full suite after the default change: 228 Rust unit/integration + 466 Python,
all green.

**Observed - the next wall is the depth-continuity DP, not the tracer.** The
recovered fragments trace on both sides, but rec 09's assignment leaves L2
(250 samples, cols 754-811) unassigned and L7/L8 confirm 4 and 3 samples.
`DBG depths rank2` shows L2's triangulated depth only against right ranks out
of the chain's order (its geometric partner, the top fragment at B cols
590-630, sits at rank 9 while L3 must take rank 2), and
`assign_tracks_continuous` (`pika_line_stereo.rs:407`) skips rather than
roughens - the documented protective behaviour. Consequence for the metric:
the coverage *ratio* dips on rec 09 (0.85 -> 0.73) because the denominator now
includes real-but-unconfirmed lines, while matched samples rise 12%. The
stage figure (`scratchpad/pipeline_stages.png`, regenerated from the new dump)
shows the fragments as traced curves; the remaining untracked top clusters are
a 50 px and a 10 px sliver.

**Unresolved - relaxing the DP needs ground truth.** Accepting dim top pairs
despite the rank-order/continuity cost (per-row ordering, or a margin-based
accept) would put real 3D lines back on rec 09's top, but without depth ground
truth it risks emitting wrong lines. Left open on purpose; the seed option
(`TraceOptions::seed_strength`) stays as the caller-side knob.

## 20261211-1740 - the last two short lines: DP support blind spot, fixed

Operator question: why are the last two short lines not tracked/matched.
First answer chased the two dashed top slivers and was wrong twice: they are
tracked and matched (tr1 106/107, tr10 461/480); the figure's "untracked"
markers were a coverage-rule artifact (>=80 samples / >=150-row span per
cluster; tr1 is sparse up top, tr10 enters the narrow window over 127 rows).
Figure rule loosened to 40/60 and the annotation removed.

The real miss was tr7/tr8 (rec09 cols 870-991, the two right fragments):
traced 191/253 samples but confirmed 4 and 3. Root cause: the track-level
smoothness DP is blind to pair support - it sees median depth and mean
epipolar error per pair, not the sample count - so the 45/33-sample
shadow-edge stubs R6/R8 won the roughness contest (Σ|Δdepth| 43 mm) against
the true partners R7/R9 (88 mm), and the stubs' row ranges barely overlap
the fragments, so the per-sample gates confirmed almost nothing.

Fix: `min_pair_matches` default 3 -> 16 (the pair must corroborate with 16
passing samples to inform the assignment). Bench rec02/09/10: stubs
corroborate 3-4, true partners >= 106; gate 8..=64 identical; coverage
0.75/0.73/0.76 -> 0.88/0.88/0.89; rec09 matched 2065 -> 2484; assignment
now L7->R7, L8->R9. Suite: 228 Rust + 466 Python green. Figure regenerated:
pairing panel joins both fragments left<->right.

Still unresolved: rec09 t2 (the recovered top fragment) remains skipped -
it has usable pairs but the roughness DP leaves it unassigned; coverage
0.88 is capped by it. Open, needs the same ground truth the 1716 entry
wanted. The 1716 entry's "remaining untracked top clusters (50 px and 10 px
sliver)" is superseded: those clusters are tracked and matched.

## 20261211-1755 - the two short vertical lines: dedup deleted them

Follow-up to the 1740 entry. The operator meant the bright dashes at the
shadow-band edge (rec09 cols 774-782 rows 496-569 and 859-869 rows 501-581),
not tr7/tr8. They were traced (37/41 samples) but `dedup_duplicate_tracks`
dropped them: single-linkage on mean column merged row-disjoint fragments of
one fan line with their neighbours and kept only the longest trace.

Fix 1: dedup requires row spans to touch/overlap. Overlapping = double-trace
(2026-12-09 regression, still deduped); disjoint = separate segment, survives.
Fix 2: with fragments surviving, the 16-sample support gate let their depths
into the smoothness DP and it skipped three full tracks (cov 0.88 -> 0.64 on
rec09, verified optimal by an independent Python DP - the DP is not buggy,
the fragment depths genuinely displaced the full lines). Gate raised to 64,
middle of the measured gap (fragments <= 45, true partners >= 106; plateau
46..=106 identical on rec02/09/10). Result: every full track assigned again,
coverage 0.85-0.87, fragments traced but unpaired; figure shows both short
lines as labelled curves (L4/L7). Suite green; CHANGELOG Alpha-v20261211-1755.

Unresolved: the fragments are physically the ends of the full lines (same
line broken by the shadow band: L5+L4+L6 and L8+L7+L9 chain with mean-column
gaps <= 27 px vs >= 60 px between distinct lines). Merging them into one
track per line, symmetrically on both cameras, would match the short lines
end-to-end; not attempted - it changes pairing support on both sides and
needs its own bench. Still open from before: rec09 t2 skipped by the DP.
