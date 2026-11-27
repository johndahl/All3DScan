# Work log

What has been built, what was measured, and what is still open. Newest
first. Every number here was measured on this machine — a Revopoint POP 4
(serial D26545575B6S00E1B) on CachyOS with an RTX 2060 — not estimated.

The findings ledger for the scanner's protocol is
[`docs/protocol/RE_NOTES.md`](protocol/RE_NOTES.md); this is the record of
the application around it.

---

## 2026-11-27 — The Pika preview's panes follow the device's exposure labels, not the brightness guess

The preview kept darker and brighter in the same panes by predicting the pair's
phase: once it had seen the brighter buffer trading arrival slots it expected the
next period on the opposite phase, and only three consecutive disagreements
retuned it. That rule was written before the engine could read the device's own
labels, and the bench run logged below showed it was modelling the wrong thing.
The phase does not alternate — it wanders, 108 times in 210 periods — so a rule
built on alternating phases spends the run guessing, and swaps the panes on
nothing but a gap in the levels.

The window now orders the feeds by the device's own exposure numbers when it has
them. `slots_validated` and `slots` say which exposure the unit used for which
buffer, and that number names the same buffer every period; the left pane takes a
slot rather than the first buffer to arrive, and the difference is negated along
with the swap so it always reads the right pane minus the left one however the
pair turned up. Which of the two slots carries the light is still a level
question, and it is answered the way the measurement says it has to be: each
labelled period with a real level difference votes for the dimmer of its two
slots over a sliding window of 30 periods, and a slot has to reach 5 votes and
lead the other by at least one before the panes call it darker. One odd period
cannot flip it; a sustained run the other way pushes the older votes off the end
of the window and does.

The captions now distinguish three states instead of two:

- **darker / brighter** — the window knows which slot carries the light.
- **exposure 0 / exposure 1** — the device labelled the period but the light has
  not settled onto one of the slots: a flat scene, or the first fifth of a second
  after a preset change. The panes still follow the slots, so they do not trade
  places, and the names are the device's own words rather than a claim about the
  scene.
- **buffer 1 / buffer 2** — no label and arrival order, which is all the window
  can support.

A period that arrives without a label goes back to the old level rule unchanged,
so the labels stopping mid-run costs the certainty about which buffer is which and
not the preview's ability to keep the dimmer half in the same pane. A preset or
exposure change clears the pooled votes along with the learned phase: the device's
numbers survive that boundary, what the levels meant by them does not.

The alternation note now says when the panes are *not* in the order its own
sentence describes — "the left one holds exposure 1 and the right exposure 0" —
because a reader comparing the note with the screen otherwise gets a
contradiction.

`gui_python/tests/test_app.py` gains five cases in `PikaPreviewTests`: wandering
arrival order with the panes held and the difference sign held, equal-level
buffers still told apart by their slots, labels stopping mid-run, a new light
program relearning the slot, and a sustained reversal being followed. GUI suites
re-run against this tree: 221 passed across `test_app`, `test_main_window`,
`test_common` and `test_pika_preview` under `QT_QPA_PLATFORM=offscreen`.

## 2026-11-25 — The Pika's exposure labels reach the engine at all, and the pair's phase is the device's

`exposure_slots` had been `None` for every period of every run, and nothing in
the app could say whether that was a device that labels nothing or an engine that
never asked. It was the second one, and the reason was small: the Pika's metadata
node is a UVC payload-header stream, and it reports a packet size
(`buffersize` 10,240) with no record width (`bytesperline` 0). `V4l2Capture::openMetadata`
treated the missing width as an unusable node and refused it, so the node was
never opened and no record was ever read. It now takes the width when the node
offers one and leaves it at 0 when it does not, which means "this node streams
records it does not describe the width of"; `PikaSensor` then splits records with
the stride it measured (22 bytes) — and the node's own sequence numbering is one
packet per image buffer, sequence for sequence, over 426 buffers.

Three getters thread through C++ → cxx → Rust → Python so the three failure
modes can be told apart from the outside rather than by guessing:
`metadata_streamed` (did the companion node open), `metadata_records` (how many
records have been parsed out of it) and `metadata_record_bytes` (the stride the
node itself reported, 0 for this one). `gui_python/tests/test_pika_hardware.py`
reads the first two before it asserts anything about the labels, so a node that
never opens fails as "the node never opened".

With the node open, **60 of 60 periods come back labelled**, each holding one of
each slot. What did not survive the measurement was the test's belief that the
pair's phase is stable: the slot it names for the first buffer moves 28 times
over those 60 periods, and read straight off the nodes the same phase moves 108
times over 210 periods. That is the device, not the association — the bus-side
capture in `docs/protocol/RE_NOTES.md` counted the lit exposure landing first in
1,155 of 3,204 periods — so the test no longer requires a constant phase. It
requires the thing that actually distinguishes a label from a guess: both slots
have to turn up as a period's first buffer, because a label read off arrival
order could never produce the other one. `cargo test --lib` in `engine_rust/`
passes 154, and the hardware class passes 8 with one scene-dependent skip.

## 2026-11-25 — The Pika preview keeps darker and brighter in the same panes

The live Pika preview had been showing the engine's arrival order directly. That
is the right thing for the engine to preserve, because it is evidence about the
stream, but it is not what a viewer needs: on the bench unit the brighter buffer
alternates between arrival slots from one period to the next, so the two panes
would trade places under the user's eyes.

The window now keeps its own display orientation for the Pika feeds. It reads the
mean of `difference()` — second minus first in engine order — and, once the
difference is large enough to be more than noise, remembers whether the raw pair
or the reversed pair should be shown. The engine still hands over arrival order;
only the preview reverses it for display. The captions say **darker buffer**,
**brighter buffer**, and **brighter minus darker** when that ordering is known,
and fall back to buffer numbering before enough evidence exists. They still do
not call either buffer lit or unlit, because which exposure is which has not been
measured.

A hand held in front of the unit then showed the remaining weakness in that rule:
a single period's mean can be moved by highlights and motion artifacts, so the
preview could decide the phase had changed and swap the panes again. The window
now samples the difference with the engine's own stride, trims both ends before
taking the mean, and — once it has seen the brighter buffer trading arrival slots
— expects the next period to be on the opposite phase. One disagreeing period is
treated as scene evidence; only three consecutive disagreements retune the phase.
A preset or exposure change still clears the learned phase outright, because that
is a real boundary in what the unit is being shown.

The bimodality floor was lowered from `0.5` to `0.2` in both the Rust engine and
the Python capture tool. A flat scene with the projector driven alternates by
about `0.45`, while an unlit run drifts over about `0.3`; the ratio test (`gap >
4 * noise`) and balance test remain, so this widens detection without calling a
single drifting band alternating.

Suites re-run against this tree: Rust library tests 136 passed (1 ignored),
Python tool tests 357 passed (2 skipped), and the GUI app suite 195 passed under
`QT_QPA_PLATFORM=offscreen`.

## 2026-11-23 — Simplify thins a cloud on its own thread, and copying the cloud is what the window waits for

The point cloud tab's **Simplify** button was a placeholder. It now thins the
selected model to one point per cube — the engine's existing voxel downsample —
on its own `QThread`, as the fits do, and puts the cloud back when pressed
again. Two engine calls back it: `simplify_cloud(points, colors, normals,
voxel_mm)`, which answers with points, colours and normals together, one row of
each per surviving point, because `voxel_downsample` answers with points alone
and leaves a caller to guess what happened to the rest of the cloud; and
`typical_spacing(points)`, which gives the dialog something to offer that suits
the scan in front of it rather than one fixed number.

Measured on this machine — a Lenovo Yoga Slim 7x (Snapdragon X, aarch64,
Ubuntu 26.04, this build without libturbojpeg or CUDA), not the POP 4 bench the
head of this log names. A million and a half points 0.2 mm apart, thinned to
2 mm cubes (14,400 kept): one call 28–55 ms, and the longest stretch the GUI
thread cannot run through 2–19 ms. That stretch is the copy of the three arrays
into Rust, held with the GIL on purpose: another Python thread could resize the
cloud the moment the engine let go, which is the same reason `capture` and
`fit_plane` copy before detaching. The thinning itself runs detached.

The copy was also made cheaper on the way. `triples` and `colour_rows` walked
their arrays a row at a time — a bounds check per coordinate, over the millions
of points a scan has — and now take the flat slice in one chunk when the array
lies contiguously, which every cloud this module hands out does. The same
1.44 M-point thinning, measured the same way, held the GIL for 25 ms of a
33 ms call before that change and 2–19 ms of a 28–55 ms call after it. The
window's own test asks only that the freeze is shorter than a whole thinning,
which is what a missing `detach` would no longer pass.

Tested by nine new engine API tests (`engine_rust/tests/test_python_api.py`:
centroids, averaged colours and normals, an empty cloud, a cloud already one to
a cube, refused sizes, rows that do not match the points, the detached-work
check, and three for the spacing probe) and ten new window tests
(`gui_python/tests/test_app.py`: apply and undo, the other tools disabled while
a thinning runs, a second press refused, a failure leaving the cloud alone, a
cancelled dialog, nothing-to-take-out, the cube the dialog offers, stale fits
and surfaces dropped, undo taking an isolation with it, and a thinning that
comes back under another model). Full suites on this machine: 26 engine API
tests OK, the whole `gui_python/tests` suite — 245 tests — OK (4 skipped), and
96 Rust tests OK. Running `test_app.py` on its own while the machine was busy
did once fail the pre-existing `FusionTests.test_completing_takes_the_stray_points_out`,
which asks that speckle removal leave 99% of a fused cloud alone at a fixed
3 mm radius: how many frames the mock sensor had fused by then depends on how
busy the machine is, so that test is load-sensitive. It passes on its own and in
the full suite; nothing in the thinning path touches it.

---

## 2026-11-23 — The Pika depth fit's geometry is written down, and the docs are brought back in line with it

Milestone 4's fit was re-run on the sweep already recorded in `captures/m4` and
written to a new file rather than over the one the earlier notes were written
against: `captures/m4/depth_calibration_geometry.json` (sha256 `6bdb67fb…`, its
report `dd5d7dff…`), with the original `captures/m4/depth_calibration.json`
(`f62c3e40…`) left untouched as the artifact those notes describe.

The two agree. Same seven lines, same chosen orders, coefficients apart by at most
1.3e-9 on values of order 4e4 — float noise, not a different fit. The held-out
answer is unchanged: worst per-line median error at 250 mm is 4.5214 mm
(`flat-250mm`) and 4.5098 mm (`flat-250mm-r2`), 100% of points inside the 10 mm
tolerance in both, and the fan check reproduces at 0.019 mm rms non-concurrency
against a 2.06 mm spread of plane offsets. What the new file adds is the part the
old one predates — the old one has no `plane` block at all, so there is nothing in
it to compare the offsets against: a `plane` block per line, a top-level `fan` —
7 planes, normal rank 3, neighbouring dihedrals 3.35-3.54° — and a `lateral` block
putting the lines 88.30 mm apart first-to-last at 250 mm, 14.44-15.21 mm between
neighbours. That last block is what turns the outstanding lateral question into a
number a tape can score: `pika_depth.py --lateral-span-mm MM
--lateral-distance-mm MM` compares a reading against the prediction and adds a
problem — and a non-zero exit — when they disagree by more than the 2% a steel
rule supports. The depth does not depend on the focal length at all, so a lateral
failure leaves the depth valid and the XYZ not, and the tool says so rather than
exiting clean.

That path was rehearsed on 2026-11-23 without a tape, and the rehearsal is not a
result. Scoring the calibration against its own prediction — 88.30 mm at 250 mm —
comes back `consistent`, 0.00% off, exit 0. Scoring it against a deliberately
wrong 80.00 mm comes back `REFUSED: the lateral scale is wrong … 9.4% off, past
the 2% the ruler supports`, exit 3, with the file saying the caveat is "not
closed, it is confirmed". So the scoring works and refuses when it should; the
88.30 mm is still the fit's own number until someone reads it off the bench. The
new artifact was also checked downstream of itself: reconstructing `flat-250mm`
from it gives 1,536 points on 7 lines, exit 0, and writes the report, the CSV and
the PLY.

One thing in that block is not a finding, recorded here so the next reading of
the file does not re-derive it as one: the fan's apex at (-19.6, -226.7, 6.3) mm
is a fit artefact. The seven normals share no common direction (smallest over
largest normal singular value 0.000281), which one projector with one baseline
does not do; the angles between neighbouring planes are the part that means
something.

The docs were reconciled against what is actually on disk and in the suites:

- `docs/HARDWARE_SUPPORT.md` no longer says property 4027 answers 54 bytes. It
  answers 152, whole, in one READ, once the reply is taken off a control wide
  enough for it — the 54 was our reader asking a 64-byte control for 152 bytes.
  `docs/protocol/RE_NOTES.md` has carried the corrected reading since 2026-11-21;
  the hardware table had not caught up.
- `README.md` and `gui_python/README.md` now record the offline Pika tooling and
  the window's **File → Open Pika capture…** preview, and say plainly that it is
  a preview of an analysis result — the scanner stays out of `DRIVABLE`.
- `captures/README.md` carries the `m4` inventory and hashes, including the
  `flat-150mm-r2` repeat the fit refuses: six lines traced there against seven
  everywhere else, an interior line gone at column ≈448.
- `plan.md`'s C++ test command is now `cmake -S . -B build -DBUILD_TESTS=ON`
  followed by `ctest --test-dir build`. The `build/` tree on this machine was
  configured with `BUILD_TESTING=ON` but `BUILD_TESTS=OFF`, so it holds no test
  binaries and `ctest` there answers "No tests were found!!!" — which reads like
  a pass and is not one. Trying that reconfigure here on 2026-11-23 fails one
  step earlier: `tests/CMakeLists.txt` line 1 is `find_package(Catch2 3 REQUIRED)`
  and Catch2 3 is not installed on this machine. The build tree was put back as it
  was and `cmake --build build` is clean at 100% again. The C++ suite has never
  run on this machine, and the plan now says so where it gives the command.

Suites re-run against this tree: 329 Python tool tests, and the GUI's 235 tests
(4 skipped, no hardware). The GUI failure that earlier notes carried —
`test_scan_completes_and_reports_points` asking for a real POP 4 — was fixed on
2026-11-23 in `3670820` ("the suite stops asking lsusb"): the scanner-list tests
now mock `plugged_in`, so what a test asserts about the bench is what it told the
app is on the bench, and a second test asserts the Pika is named as
"cannot scan yet" without taking the selection from the POP 4. The notes that
still described it as open have been corrected.

What is open is measurement, not code: the lateral span read on the bench, a
sweep captured end to end by `tools/pika_collect_distance.py`, the 150 mm
interior-line dropout, and milestone 2's cable-pull case. Milestone 5's
acceptance is not met, and `2bc5:0c0b` stays out of `DRIVABLE`.

---

## 2026-11-22 — A session's cleanup is now a question asked of the unit, and its capture is a recording

Two gaps that the milestone list was papering over.

**Milestone 2 was being counted as more done than it is.** `tools/pika_session.py`
has a finally on every way out and 18 tests against a fake unit say so — but
"no path leaves a stream or emitter running" is a claim about the scanner, and
nothing in the tree could ask the scanner. A run that is `kill -9`d never runs a
finally at all, so no tool that reports its own cleanup can cover that case.

`tools/pika_state.py` is the question, asked of the unit, with an exit code: read
the nine illumination gates, the four modifiers, exposure 2026 and the current
work mode (1043, opcode 27), and say whether anything is lit and whether the mode
came back. Exit 0 clean, 1 not clean, 2 no unit to ask. It is read-only and a
test asserts that against the **opcodes actually put on the wire** (only 5, 1 and
27 appear), not merely against the source text.

Two judging rules, both of them the kind of thing that quietly makes a check
pass when it should not:

- **A property that could not be read is unknown, not off.** The XU transfer
  buffer is always the full negotiated length, so a refused GET or one that
  declares no payload still hands back twenty zero bytes. An audit that read
  those as "gate 0" would certify a lit scanner as clean. Unknowns fail the audit
  and are named.
- **A non-zero modifier is state, not light.** Prop 192 is pinned by the work
  mode — in `Speckle Scan` the unit holds it at 6 and refuses every write to it —
  so 6 there is the mode, and calling it a leftover emitter would send the next
  person chasing a gate that was never lit.

**Milestone 2's output was not readable by milestone 3.** `pika_session.py
--capture` streamed, classified the frames and threw them away; the recording
writer lived inside `pika_capture.py main()`. Factored out as
`pika_capture.write_recording()`, and `pika_session.py --out DIR` now writes the
same `frames.raw` + `manifest.json` a plain capture writes — so the first real
laser-mode capture goes straight into `pika_replay.py` instead of existing only
as a live report. `--out` without `--capture` is refused: an empty directory
reads as a capture rather than as a mistake.

What is **not** done: the bench runs. No Pika is on this machine right now, so
milestone 2 stays open. `progress.md` now carries the exact acceptance checklist
(cold start, five warm starts, Ctrl-C, SIGTERM, SIGKILL, unplug mid-stream, with
an audit after each) and says in its status block which milestones are qualified
and which are only implemented — the checkpoint had drifted to "no driver code
written yet" while 180 tests were passing.

Tests 180 → 197, all passing (2 skipped).

---

## 2026-11-21 — The device labels its own exposures, and a refused restore turns out to be a work mode

Three things, all of them about trusting the wrong signal.

**The device says which buffer is lit.** The fifth u16 of every metadata record
carries an exposure tag in its **low bit**: 1 is the pattern-lit exposure, 0 the
ambient one. Replay now labels from that bit and keeps brightness as the control
on it, counting any period where the two disagree. The evidence, across every
infrared capture on this bench: the bit matched the brighter buffer in 11 of 11
periods in one lit run and 15 of 15 across two runs, with no disagreement
anywhere; and in an unlit run sitting at level 15.96–15.98 with a max of 17 —
where the levels are one band and say nothing — the bit still split every period.
That is the case that makes it worth having.

Only the bit is the tag, which took a second look to see. The field takes exactly
two values one apart inside a run (50082/50083 in one, 50338/50339 in another),
so reading the whole field appears correct; but the upper fifteen bits are
constant within a run and differ *between* runs, so they are per-run state, and a
whole-field comparison would mislabel the moment they moved mid-run. The tag is
now masked explicitly, and a period whose two buffers share the bit is left
unlabelled rather than guessed.

**A refused restore was being printed and dropped.** `restore_baseline` treated a
`DEVICE_BUSY` answer as a completed write. It is not one: the device did not take
the value, so the emitter is still in whatever state the run left it, and the next
session reads that light as the baseline it should preserve. Refusals are now
retried (bounded, because some clear and some do not) and what is left over is
returned to the caller, which records it in the session result instead of
reporting a clean teardown.

**What was left over turned out not to be light at all.** Prop 192 had been
refusing every SET on this unit for several sessions, and the tooling was warning
"the unit may still be lit" about it. It is the work mode. In `Speckle Scan` the
device holds 192 at 6 and refuses every other value — `SET 192 = 0` answers
`UNKNOWN`, `SET 192 = 1` answers `DEVICE_BUSY`, and the value never moves — while
in `Laser Lines Scan` writes of 0, 1, 4 and 6 all answer OK and read back what
was written. No gate unlocks it: 192 was tried with 3, 6, 156, 158 and 221 held
at 1, and every attempt was refused. So the earlier failures were a baseline read
as 0 in one work mode being offered back to a unit now sitting in another, which
refuses by design. The error code is not the signal — it varies between
`DEVICE_BUSY` and `UNKNOWN` for the same refusal — the work mode is.

The warning now says which kind of leftover it is: a gate left non-zero is light
and is called that; every gate at 0 says the unit is dark, and a modifier among
the leftovers points at the work mode rather than at a fault. Gate 152 turns out
to be pinned the same way — `SET 152 = 1` answers `DEVICE_BUSY` in `Speckle Scan`
and reads back 0 — so a preset's error code is no longer trusted as the verdict
anywhere: `pika_capture.py` now reads every property back after writing it and
says when the device holds something else. A short `--lit mixed-blue` run in
`Speckle Scan` showed both refusals (192 stays 6, 152 stays 0) while gates 3 and
158 were taken, and the run still lit — mean 22.3–23.4, max 255, two exposures
per period — with the pattern left at the mode's own 192=6 rather than the
requested 4. Bench state after this: unit in `Speckle Scan`, 192 reading 6 (that
mode's own value), gates 3, 6, 152, 153, 156, 157, 158, 219 and 221 all reading 0
and exposure back at its default 1000 — dark, and the restore reported the
leftover as mode state, not as light.

Tests 152 → 158, all passing (2 skipped). Written down in
[`docs/protocol/RE_NOTES.md`](protocol/RE_NOTES.md): the exposure tag in the
buffer-to-observation mapping, and a new entry on the work mode pinning props 192
and 152.

---

Milestone 3 starts on the half that does not need the bench: what the incoming
buffers mean, and replay so a decoder can be built against a file.

`tools/pika_replay.py` reads back what `pika_capture.py --out` writes
(`frames.raw` + `manifest.json`), checks the manifest actually tiles the payload
— offsets contiguous, total length agreeing, entries in capture order — and
refuses the recording if it does not. It then applies the mapping now written
down in
[`docs/protocol/RE_NOTES.md`](protocol/RE_NOTES.md#the-mapping-from-buffers-to-one-reconstructable-observation-2026-11-21):
a frame period, cut by kernel timestamp gap, is the unit; a period is an
observation only if it holds exactly two whole buffers; each buffer is
classified by its level and only when the run's levels are genuinely two
clusters; and nothing broken is repaired — a one-buffer period, a short buffer
or a backwards timestamp is rejected with a reason.

Measured against a fresh recording rather than a fixture
(`--camera de --frames 24 --lit laser1`): **24 buffers → 11 observations, 2
rejected**, buffers 0 and 23 each being the half of a period that fell outside
the capture window. The levels sat in two tight clusters, 24.48–24.50 and
29.93–29.96, a gap of 5.43 against a noise of 0.01, and 11 of 11 complete
periods held one of each — dim-then-lit 9 times, lit-then-dim twice, which is
why classification is by level. Intra-period gaps ran 3.03–3.42 ms against an
inter-period ~30.2 ms. The replay's split matches the live report's
("1-buffer x 2, 2-buffer x 11") buffer for buffer, which is the claim that makes
a recording a stand-in for the device.

One trap that turned up while writing it: `group_frame_pairs` accepts any gap
under the threshold, and a **negative** gap passes that test — so an
out-of-order buffer would quietly join the previous period and turn a
two-buffer period into a three-buffer one. Replay detects the inversion, names
both neighbours and excludes them from grouping instead of absorbing them.

The timing of that real run is kept as a fixture
(`tests/fixtures/pika/de-buffer-timing.json`, 4.4 kB: the kernel timestamps and
metadata record counts verbatim, the 29 MB of pixel payloads not) so the
grouping thresholds are pinned against real arrival jitter and not only against
an idealised 3.1 ms.

What milestone 3 still needs is the bench half: controlled scenes with the unit
held still, what the seven u16s after each record clock mean, how the lit and
ambient exposures relate to the exposure property, and whether the device
already produces disparity before any host reconstruction.

Tests 141 → 152, all passing (2 skipped).

---

## 2026-11-21 — The work-mode switch is issued, and it changes what the sensor sees

`tools/pika_session.py` is no longer read-only. It resolves a mode name against
the unit's own 4034 list, writes the matching 4035 structure on the wide
control, reads 4035 back, and puts the unit back the way it was found on every
exit path — including a refused write and an interrupted run. `--lit` writes
illumination gates before the stream and restores them to dark afterwards.

Two bench facts came out of wiring it:

**The 4034 list reads empty immediately after another session.** A run that
followed a capture got `0 modes (156 bytes, complete=True)` — the page is full
length and the entries are all zero. One retry a second later returns the three
modes. The tool retries once and says so; a list that stays empty is refused
rather than guessed at.

**The mode write alone lights nothing.** `--mode laser --capture 20` with no
`--lit` gave 20 frames with a maximum pixel value of 18 and no pixel above 100.
The switch is not itself an emitter command, and no ~10 s spin-up appeared
either: with gates written after the switch, light was on the sensor inside the
0.4 s the tool waits before reading 4035 back.

**The same gate gives different pictures in different modes.** Brightest frame
of 20, 1280×960, counting pixels above 100:

| mode | gates | px > 100 | saturated | rows lit | cols lit |
| --- | --- | --- | --- | --- | --- |
| Laser Lines Scan | none | 0 | 0 | — | — |
| Laser Lines Scan | 3 = 1 (`laser1`) | 1,635 | 812 | 357 | 129 |
| Laser Lines Scan | 152 = 1 (`laser2`) | 0 | 0 | — | — |
| Laser Lines Scan | 192 = 0, 3 = 1, 158 = 1 (`marker-laser`) | 28,331 | 25,367 | 489 | 777 |
| Speckle Scan | 3 = 1 (`laser1`) | 35,252 | 14,022 | 639 | 1,207 |

Gate 3 in laser mode puts light in a band spanning y 386–959 but touching only
129 distinct columns — sparse and narrow, and reproduced to within 10 pixels
across two runs. The same gate in speckle mode spreads over 1,207 of the 1,280
columns. So the mode write does change what reaches the sensor, and gate 152 is
not a visible emitter in laser mode at all. Adding gate 158 (blue) to gate 3
raises the lit area seventeen-fold, which is why `laser1` alone reads as
`dim/unclassified` to the frame classifier rather than as a line.

**A run that skipped the redundant write also skipped the stream.** Asking for
a mode the unit was already in returned before the capture, so the control for
"what does this mode look like" could not be taken without switching twice. It
now streams anyway and still sends no write.

The restore path was seen working live, including the known quirk: a redundant
SET answers `DEVICE_BUSY` and the real one after it answers `OK`
(`restore 192 -> DEVICE_BUSY`, `restore 3 -> OK`). `tests.test_python_tools`
carries 141 tests, 12 of them on this tool, including that the gates go dark
when the stream dies mid-session and that a mode list which stays empty stops
before anything is written.

**Cold start, measured by unplugging and re-plugging the unit.** Enumeration is
clean (`2bc5:0c0b`, new device number, `/dev/video2`–`/dev/video5` for the De
and RG functions) and the protocol needs no special handling: 4034 returned all
156 bytes and three modes **on the first read** — the empty-list retry is a
warm-start artifact after a previous session, not a cold one. The unit reported
`Speckle Scan` at connect, the write verified 0.4 s later, 20 frames streamed
first try with none short, and the whole session took about three seconds.

What did *not* survive the power cycle is the picture. Comparing the brightest
frame of each run as sets of pixels above 100:

| pair | jaccard overlap |
| --- | --- |
| warm run 1 vs warm run 2 | 0.979 |
| cold run vs the run right after it | 0.986 |
| any warm run vs any cold run | 0.12 |

Within one power cycle the same pixels light up almost exactly; across a power
cycle only 12% do. The best rigid shift between the two patterns (searched to
±160 px) recovers only 0.23 overlap, which is what ruled out a pure translation.

**That comparison is void, and it was the scanner's fault.** After it was made,
it turned out the unit had been nudged before the cable was reconnected. The
bright pixels are a pattern reflected off whatever is in front of the device, so
a tilted scanner moves them without the projector changing at all — and a tilt,
unlike a shift, would defeat a translation search exactly as observed. The
within-cycle stability (0.98) stands; the cross-cycle difference is unexplained
and has to be measured again with the unit clamped or marked in place.

What does not depend on where the scanner was pointing: `tools/pika_calibration.py`
was run before the unplug and again after, and all four property dumps are
**byte-identical** — 4024, 4026, 4034, and 4027 (the 152-byte depth-to-colour
calibration) all match by md5. The unit's stored calibration survives a power
cycle exactly.

---

The fixture work left one claim unproven: the captures showed the vendor app
reading property 4027's full 152 bytes in one page, but this repo's transport had
only ever got 54, and the note in `tools/pika_calibration.py` said a `GET_CUR`
above 64 bytes answers `ENOBUFS`. `tools/re_probe/pika_xu_selector_probe.py`
settles it read-only. `GET_LEN` on unit 4 answers **512 for selector 1, 64 for
selector 2, 1024 for selector 3**, and nothing for 4–6 — exactly what the
descriptor's `bmControls = 0x07` implies. Reading 4027 with the reply on selector
2 gives 54 bytes; on selector 1 or 3 it gives **all 152**, and those 152 decode to
the same rotation and the same (−19.3226, 0.1099, −1.6649) mm translation the
capture fixture carries. The `ENOBUFS` note was a measurement of one control, not
of the device.

`XuTransport.use_wide_reply()` now picks the narrowest control that fits the
reply, and `tools/pika_calibration.py` uses it before it tries paging: **4027
reads 152/152 and 4034 reads 156/156, each in a single READ** where 4034 used to
take three pages. Paging stays as the fallback for a unit with no wide control,
and a short read is still reported as a partial rather than decoded as if whole.

The read-only sweep of the neighbouring ids found nothing new reachable: 4036,
4037, 4041, 4045–4047 and 4049 all answer `INVALID_REQUEST` on both the INIT (29)
and single-shot (3) route, so the ids in the app's `SET` table really are
write-only or absent.

`tools/re_probe/pika_xu_selector_probe.py` is deliberately not a cleaned-up
library module: it is a bench instrument, and its value is that it prints what the
device said. The conclusions it produced are what got folded into the transport
and the tests. The suite goes 106 → **114**, all passing (2 skipped), including a
test that decodes the capture fixture and the live bytes for 4027/4034 and fails
if the two ever disagree.

---

`tools/re_probe/pika_fixture_extract.py` carves the control traffic the protocol
notes rest on out of the two gigabyte captures into `tests/fixtures/pika/` —
five pcapng files totalling 515 kB, still readable by `pcapng_usb_extract.py`
unchanged — plus a `manifest.json` whose facts are read back out of the written
fixture rather than copied from its source. `PikaFixtureEvidenceTests` in
`tests/test_python_tools.py` (7 tests) asserts the mode-write checksums, the
opcode-25 page map, the 4026 values and both of its warnings, and that 4027
answers 152 bytes in one page. The Python tools suite goes 99 → 106, all
passing (2 skipped, as before).

Cutting them corrected a finding rather than confirming one. The notes had
recorded property 4027 as declaring 152 bytes and returning the same first 54 at
every offset — a device bug hiding the DE→RGB extrinsics. Across both full
captures the app never sends a `READ_STRUCTURE_DATA` with a nonzero offset: every
READ asks for the property's whole declared size, and the answer is read on a
1024-byte control IN on selector 3, not the 64-byte GET_CUR on selector 2 our
transport uses. All 152 bytes are there and they decode cleanly — rotation
orthonormal to 2.6e-8, `det = 1.0000000057`, translation
(−19.3226, 0.1099, −1.6649) mm, 19.39 mm; depth distortion all zeros, rgb
(0.123681, −0.815437, 1.021677, 0, 0, 0, 0.000175, −0.000112). The 54-byte wall
was `MAX_CHUNK = 54` in `tools/pika_calibration.py` and the ENOBUFS note beside
it, both measured on selector 2 and never re-tested on selector 3. The reader's
refusal to fabricate the missing 98 bytes stays — it was the right response to
the evidence available — but the bytes were reachable by asking differently, and
what is still unproven is whether our own ioctl is allowed to ask that way.

The first version of the extractor was wrong in a way worth recording: it selected
fixture traffic by usbmon `urb_id`, which is a kernel pointer and gets reused, so
"every record with these ids" pulled 2021 records for 28 transactions — a fixture
that looked plausible and contained traffic from elsewhere in the 120 s. It now
keys on the packet blocks each transaction was built from, and joins requests to
replies by request-id within one second.

Captures are in `captures/` (gitignored, 2.2 GB) instead of `/tmp`. The fixtures
are read with `pcapng_usb_extract.py` exactly as it already stood — no change to
it was needed, which is the point of carving rather than re-serialising.

---

## 2026-11-21 — A plan for actually scanning with the Pika, and the baselines it starts from

`plan.md` and `progress.md` at the repository root now hold the route from
"protocol understood" to "the app scans with a Pika": ten milestones, each with
what has to be true before it counts, ordered reliable laser startup →
understood data → calibration → offline depth → native backend → measured
tracking → app workflow → qualification. `DRIVABLE` moves last, deliberately, and
the plan says so in its ground rules.

Baselines were recorded before any driver code, so a later regression cannot be
confused with something already broken: 99 Python tool tests pass (2 skipped for
missing open3d and numpy/opencv), 17 engine Python tests, 92 + 4 Rust tests with
the POP 4 hardware test `#[ignore]`d, and 216 GUI tests with **one failure that
predates all of this** — `gui_python/tests/test_app.py:1921` asserts the scanner
list is exactly POP 4, while the app on this bench now also lists
"Creality Pika — cannot scan yet". That test is left failing on purpose. It is
the one that has to be rewritten deliberately at the end of the plan, and a green
suite that quietly deleted it would hide that decision.

The two captures the plan rests on are still in `/tmp`, and `*.pcapng` is
gitignored. That is why preserving the evidence is milestone 1 rather than an
afterthought.

---

## 2026-11-21 — Two captures of the same scanner now say what differs, and opcode 25 gets a name

`tools/re_probe/pcapng_usb_extract.py` had the device tree and the property
table but nothing about *when*. It now has `--timeline` (every control
transaction in order, HP frames decoded on the line, data endpoints underneath
on the same clock), `--streams` (per-endpoint first and last byte and every
silence longer than half a second) and `--compare OTHER.pcapng` (the two
sessions' transaction signatures diffed, so a thing one session does and the
other never does is named rather than counted). `--timeline --json` carries the
same structure the text prints.

Four fixes came out of running it on `/tmp/pika-laser-startup.pcapng` and
`/tmp/pika-speckle-startup.pcapng` (both bus 2, device 9, 120 s, captured
2026-11-21), and the first three are in `docs/protocol/RE_NOTES.md`:

- Opcode 25 is not a property read. Its first word is a byte address and the
  half-word after it is exactly the reply size, so the decoder reports
  `address`/`size` and claims no property id. The laser session reads 151
  distinct pages in three runs - `0x400`, `0x14000`, `0x1e000` - and the speckle
  session never issues the opcode at all.
- The probe/commit block is UVC 1.1's 20 bytes, not 21. The extra byte sat in
  front of `wMaxTransferSize` and shifted the six vendor bytes the Pika puts to
  use: the 5 fps commit reads 49152 and `12 00 00 00 01 00`, not 0 and
  `00 c0 12 ...`.
- A VideoStreaming selector name is only right for unit 0. `GET_CUR` on unit 1
  or 2 with selector 6 is not "Backlight Compensation"; the names are namespaced
  now, and unit 1/2 writes say which unit they belong to.
- `--xu` filtered transactions by the unresolved `--device` default instead of
  the device resolved from `--vid/--pid`.

Nine tests in `PcapngSessionTimelineTests` cover the decoders and the diff with
synthetic transactions - including that a vendor poll carrying no frame is not
reported as unparsed, and that stream activity ignores another device in the
same capture. The Python suite is 99 tests, OK.


## 2026-11-21 — One pcapng now gives up both the device tree and the property table

`tools/re_probe/pcapng_usb_extract.py` had only `--summary` and `--xu`. It now
also has `--descriptors` (the `GET_DESCRIPTOR` control traffic decoded into the
config tree: interfaces, IADs, endpoints, UVC format and frame blocks) and
`--protocol` (the HP traffic folded into a property table: per-property
GET/SET counts, ranges, written values, structure pages, device error codes),
with `--json` for either and `--vid/--pid` to resolve a device address instead
of passing `--device`. No second capture was needed: the enumeration is
already in the same file.

Two traps had to be settled, and both fail quietly:

- **The frame descriptors are not the book's.** The Pika's `VS_FRAME` fixed
  part is 26 bytes with a u32 default interval at 21 and the interval count at
  25, not the UVC 1.0 23 bytes with a u8 default at 21 and count at 22. Read
  the book's way and a 13-interval descriptor becomes three intervals plus a
  bit rate, printed as plausible frame rates. The decoder keeps whichever
  reading reproduces `bLength`.
- **Replies are not on the request's selector.** Requests are `SET_CUR` on
  selector 2; the answers come back on `GET_CUR` under selectors 1, 2 and 3.
  Pairing request and reply inside one transaction yields a table with no
  answers and no complaint. The join is the u16 request id.

Nine tests in `PcapngUsbExtractTests` cover both layouts, a truncated config,
and request/reply pairing across selectors; the Python suite is 90 tests, OK.
Findings the new output produced on the Pika are written up in
[`docs/protocol/RE_NOTES.md`](protocol/RE_NOTES.md) - two UVC streaming groups,
the extension unit the traffic actually addresses, and an unnamed opcode 25
carrying 162 large reads.


## 2026-11-21 — Watching the Pika's own startup, and the gates refusing to move mid-stream

The official app spends roughly ten seconds in line mode finding the object
before the line pattern settles. Reproducing that here meant watching the
scanner without competing with it, because the firmware owns the emitters
during its own auto-alignment — `OB_PROP_LASER_CONTROL_INT` is the property
that says so, and writing gates while the firmware is deciding fights it.

**What the tool gained.** `tools/pika_mode_probe.py` takes a `watch` preset
that opens the stream and writes nothing at all — no SET, no GET, no session.
It also gained `--baseline-seconds`, `--mid-stream-write`, `--max-frames`,
kernel-timestamp correlation for every sampled frame, and a `settled` figure:
the point at which the last pattern kind stops changing, rather than the first
frame in which it appeared. Frame saving went from every sampled frame to the
brightest frame plus the first frame of each detected kind, because 1.2 MB
each buys nothing over those.

**Passive watching shows nothing to watch.** Fifteen seconds on `/dev/video2`:
869 frames read, 0 dropped, and every one of the 57 sampled frames dark —
mean 17.0, max 20, bright fraction 0.000, no row or column peak. Opening the
capture node does not start an emitter. So the ten seconds the app spends
there is not the firmware reacting to a stream opening; it is driven by
whatever the app writes first, which is a work-mode switch, not a stream.

**The gates do not move under a running stream.** Written before the stream
opens, `mixed-blue` lights from the first sampled frame: mean 22.7, max 255,
bright fraction 0.019, row peak 5.11, column peak 5.72, and it holds for the
remaining 52 samples with no visible spin-up at one-second granularity. The
same preset written one second into a running stream changed nothing — every
frame stayed dark at mean 17.2, max 23 — and the preset after it got
`SET 3 = 1 err=DEVICE_BUSY(3)`. That is the same restriction the SDK states
for depth work modes, "cannot switch depth work mode while any stream is
started", and it evidently covers the emitters too. The write order is now the
default, with `--mid-stream-write` kept as the way to re-test it.

**What did not resolve.** `line-mode-1` (192=1, 3=1) stayed dark in both
timeline runs, gate 3 answering `DEVICE_BUSY(3)` there although the identical
write was accepted in the short captures. Whether a long-running stream leaves
the device in that state, or whether 192=1 is itself the problem, is not
established. And the passive run answers the question "does the stream open
start the laser" with no — it does not yet answer what does.

---

## 2026-11-21 — The Pika's calibration comes off the bus, and one property keeps its last 98 bytes

The open item left by the entry below was "no calibration has been read from
the device". Read it did — partly, and the part that is missing is specific.

**What is wired.** `tools/pika_calibration.py` reads the factory calibration,
read-only: the only opcodes it puts on the bus are 3, 17, 18, 26, 27, 28, 29,
30 and 31, and a test asserts that none of the SDK's write opcodes (2, 4, 19)
appear in any request it builds — those can rewrite factory calibration. A
structure read is a session: INIT (29) declares the size, READ (30) fetches it
in pages against an offset, FINISH (31) closes it. Bytes go to `prop_*.bin`
with a `manifest.json` carrying declared length, bytes read, page map, sha256
and the decoded fields.

**Measured on the bench unit.** 4026 `OB_RAW_DATA_DEPTH_CALIB_PARAM` — 28
bytes, whole: baseline −67.9075 mm, focalPix 1497.5122 px, dispOffset 250.0,
depthMode 1, **z0 = 0**. 4034 `OB_RAW_DATA_DEPTH_ALG_MODE_LIST` — 156 bytes,
whole, in three pages: "Laser Lines Scan", "Speckle Scan", "Factory
Calibration", all optionCode 6. 4027 `OB_RAW_DATA_ALIGN_CALIB_PARAM` — INIT
declares 152 bytes and every READ returns the same first 54 however the offset
is set. So the intrinsics are known (depth fx = fy = 1497.5122 px,
cx 518.157, cy 487.488 at 1280×960; rgb fx 1485.054, fy 1485.620, cx 639.394,
cy 479.353 at 1280×960) and the DE→RGB rotation, translation and both
distortion vectors are not reachable through that property.

**What it means for depth.** The intrinsics are enough to back-project;
`focalPix` from 4026 being exactly 4027's depth `fx` is two properties
corroborating the same offsets. But `z0 = 0` means the SDK's disparity→depth
equation gets no absolute scale out of 4026, and the extrinsic half is missing.
A decoder can be built against what is here; it cannot be finished from these
two properties alone.

**The reader refuses to fabricate.** When a page repeats the bytes already
served at offset 0 the read stops and reports `complete=False` with the 54 real
bytes, rather than stacking repeats into a plausible 152-byte structure.
Decoded values are checked before being reported: non-finite floats, a
structure shorter than its layout, and a rotation that is not orthonormal all
become warnings. Each property is read twice and the hashes compared — a
repeat that comes back empty is reported as uncomparable, not as agreement.

**Three defects the harness caught in the tool**, none of them on the bus: a
READ that raised an exception killed the whole dump instead of reporting that
one property short; a session opened by INIT was left open when INIT's reply
was too short to use; and a repeat read that returned nothing was dropped from
the comparison, which made a failed second read look like agreement. The test
harness had its own faults of the same kind — a fake device that reported the
bytes it held instead of the size INIT declares, a heartbeat handler that
unpacked a property id the request never carries, and cleanup that closed the
transport before restoring illumination.

**Suite.** 65 tests, 2 skipped (open3d/numpy not installed), all passing, and
clean under `-W error::ResourceWarning`. The calibration tests run against the
bytes this unit actually answers, so the decode paths are verified with no
scanner attached.

---

## 2026-11-20 — What the two buffers per frame period are: a lit exposure and an ambient one

The open question left by the entry below was whether the De camera's two
buffers per frame period are the same exposure twice or two different ones.
Settled, on hardware, with the projector driven.

**The answer.** They are two exposures. Driven with gates 3 and 152 and modifier
192=6 at exposure 2000, the buffer levels fall into two tight clusters — 16.0
and 22.8 — a cluster gap of 6.66 against cluster noise of 0.03, and **20 of 20
frame periods hold exactly one buffer from each cluster**. Subtracting the
ambient buffer of a pair from the lit one moves 13.5% of pixels by more than 20
levels, and those pixels sit in columns 192–704 of 1280 across the full height:
a projected band crossing the frame, not the scene brightening overall. With the
emitters off the same statistic reports one band (gap 0.02, noise 0.01) — the
control that makes the lit reading mean anything.

**How it is measured, because the obvious statistic lies.** "One bright and one
dim buffer in every pair" is also what a band of pure noise gives once it is
split at its midpoint, and an unlit control run scored 20/20 on that count. What
separates the two cases is the gap between the level clusters against the spread
within them, so that is what `pika_capture.py` prints, and it says in words when
the levels are one band rather than two.

**Two rules this puts on the next step.** Pair by kernel timestamp gap, never by
index parity — one dropped buffer shifts every later pairing, and dropped reads
happen. And do not assume which buffer of a period carries the light: one run
gave dim-then-lit in 20/20 periods, another lit-then-dim in 17/19, so a consumer
classifies by brightness.

**What the tool gained.** `--lit PRESET` drives the projector for the duration of
a capture and puts the device back in a `finally`, and raises `--skip` to the
measured 8-frame warm-up so the spin-up ramp cannot be read as signal. Every
uncompressed run now prints per-buffer brightness and the pair analysis. The
combination that reliably produced the alternation is a named preset,
`speckle-lit` (192=6 with gates 3 and 152). Five tests cover the pairing, the
brightness statistics and the restore rule below; the suite is 40 tests.

**What did not hold.** Writing the exposure before the gates was suspected of
being silently clamped — while every gate is off `GET 2026` answers a degenerate
range (max 1) instead of 10..3000 — but reordering the write changed nothing, so
the observation is recorded and the code was left as it was. Whether a preset
lights is a property of the device's state, not of the write: the same
`mixed-blue` command gave a brightest pixel of 255 in one session and 38 in the
next, and `SET 192 = 6` was refused with an unnamed error code in one run and
accepted in the next. That is exactly why the tool now reports the light it
actually got instead of being trusted to have applied one. `S_FMT` also needed
the EBUSY retry that `REQBUFS` and `STREAMON` already had — back-to-back runs
were failing there.

**A restore bug, caught by checking the device afterwards.** One run left
modifier 192 at 6. The next run read that as its baseline, so "restoring" it put
6 back and the scanner stayed lit — the exact failure the restore exists to
prevent, reproduced by the restore itself. Gates and modifiers now go back to
dark whatever was found at connect; only the exposure keeps its observed
baseline. The device was verified clean at the end of the session: every gate and
modifier 0, exposure back to its own default of 1000.

---

## 2026-11-20 — The Pika's frames come off the bus: whole infrared frames, and the device's own metadata

The capture path was the open item from the entry below. It exists now as
`tools/pika_capture.py`, measured against the physical scanner.

**What it does.** Picks the infrared (`De`) or colour (`RG`) function by the
kernel's card string, negotiates a format and frame rate, streams the video
queue and its paired metadata queue from one loop so the two stay correlated,
and writes `frames.raw` plus a `manifest.json` carrying per-frame offsets,
kernel timestamps, and the device's metadata records verbatim. It talks V4L2
directly — mmap'd buffers, no `v4l2-ctl` — because driving two external
processes cannot keep the two queues in step.

**Measured.** The De camera delivers whole 1228800-byte GREY buffers at 30, 60
and 120 fps — and it delivers *two* of them per frame period, ~3.1 ms apart,
the pair period being the negotiated frame period (3.1 + 30.2 ms at 30 fps,
3.1 + 13.5 ms at 60, 3.1 + 5.2 ms at 120). Every buffer of a run hashed
distinct, so they are not duplicates; with the emitters off the two buffers of
a pair are indistinguishable, so what a pair *is* was not settled by that run —
the entry above settles it.
The RG camera's YUYV is a trap: the
device accepts the format, declares 2457600 bytes a frame, and delivers
44011–300000 byte payloads that are neither JPEG nor whole frames. MJPG on the
same node delivers complete 1280x960 JPEGs, so MJPG is the default there and
short frames on uncompressed formats are now reported instead of written out
quietly.

**Measured — the metadata is bursts of 22-byte records, not one per frame.** The
metadata node carries `UVCH` packets that are runs of fixed 22-byte records,
each opening with a nanosecond clock on the *same clock as the kernel's*, to the
microsecond. They arrive in bursts of a few to about a dozen, and the count
attached to a buffer is not stable across rates (11 at 30 fps, 4 at 60, 11–12 at
120) nor is the rate constant. So a record count is neither a frame counter nor
a pattern counter — the record clock is the only sound link. Nothing has been
assumed about the seven 16-bit fields after the clock: they are stored unnamed
rather than guessed at, which is the difference between a finding and a fiction.

**Cost time, so it is pinned.** `v4l2_format`'s union is pointer-aligned and
sits at offset 8, not 4; writing at offset 4 makes `S_FMT` report success while
returning a shifted struct (`1280x1280`, a fourcc of `\x03\x00\x00`).
`v4l2_streamparm`'s union is at offset 4 — the two differ because one contains
a pointer. `VIDIOC_G_PARM`/`S_PARM` are 21/22, not 22/23. Restarting a capture
within about a second of the last one fails with `EBUSY` and succeeds a moment
later. Every struct size the ioctl numbers are derived from is now asserted, so
a struct that drifts from the kernel header fails at import instead of showing
up as an unexplained `ENOTTY` at 3 a.m.

**Pinned by tests.** `tests/test_python_tools.py` gained 8 tests, no scanner
required: role detection from the card string, function selection by role
rather than interface number, the ABI sizes and union offsets, fourcc round
tripping, the 22-byte record split against the packet sizes seen on the device,
and manifest offsets for variable-sized frames. Suite is 35 tests, 2 skipped
(numpy/opencv not installed), all passing.

**Still not built.** Nothing decodes these frames to depth, and no calibration
has been read from the device. The app still keeps the Pika out of `DRIVABLE`.
The next milestone is the pattern sequence and a depth decoder.

---

## 2026-11-20 — A second scanner on the bench: the Creality Pika is recognised, and its projector answers

A Creality Pika (`2bc5:0c0b`) was plugged in and worked on. The protocol
findings are in [`protocol/RE_NOTES.md`](protocol/RE_NOTES.md) (2026-11-20);
this entry is about where it landed in the application.

**What is wired in.** The scanner is in `resources/devices.json` and is
recognised on USB. `gui_python/scanners.py` lists it and deliberately keeps it
out of `DRIVABLE`, so the app says so in plain language instead of offering a
scanner it cannot drive: *"Creality Pika (2bc5:0c0b) is plugged in, and
All3DScan recognises it, but nobody has worked out how to take a scan from this
model on Linux yet."* Verified against the physical device.

Listing it as "Creality 0c0b" read like a fault rather than a model, so
`devices.json` gained a `model` field for the short display name — the Otter,
the Rockit and the POP 4 have one too. The `label` field stays what it always
was: a provenance note for whoever maintains the file. Where the list genuinely
does not know which model it is — vendor-wide lines like 2bc5, which could be a
Ferret or a Raptor — there is no `model`, and the app falls back to the bare id
rather than guessing. The vid:pid stays in the explanation, because that is what
a hardware support issue needs.

**What is not.** No depth decoder, no calibration reader, nothing in the
capture path. Lighting the projector is not scanning, and the app does not
claim otherwise. `README.md` and `docs/HARDWARE_SUPPORT.md` were corrected to
say the same thing — the previous wording implied the Pika shared the POP 4's
control channel, which measurement has now disproved.

**The tool.** `tools/probe_pika_protocol.py` speaks the Pika's vendor protocol
and measures what the infrared camera sees. It reads its V4L2 nodes from sysfs
rather than assuming `/dev/video2..5`, since the numbers move on every
re-enumeration. `tools/capture_pika.sh` had the same hardcoded node assumption
and the same wrong "same pattern as Revopoint POP 4" claim; both are fixed.
Two earlier scripts that guessed at the protocol are retired.

**Pinned by tests, because the hard parts read like they should be obvious.**
`tests/test_python_tools.py` gained 15 tests, no scanner required: the framed
request/response layout and the fact that the size field counts the payload
only; sysfs node discovery against a fake sysfs tree; and reply matching by
`requestId`. That last one was a live bug found while testing — a failed
transfer leaves its reply in the device's queue, and the next read returns it,
so a property silently reports another property's value. It had left the IR
exposure at 2000 after runs, and made a restore pass print
`restore 158 1000 -> 0`. The scanner is left clean: gates 0, exposure 1000.

**Also found on the way.** `third_party/nlohmann/` was vendored but unrecorded:
no `NOTICE.md`, not mentioned in `README.md`, and `find_package(nlohmann_json)`
only resolved because `nlohmann_json_DIR` had been passed by hand once into the
build cache — a fresh clone could not configure. It now has a `NOTICE.md`
(MIT, v3.12.0, single header) and `CMakeLists.txt` offers the vendored copy on
`CMAKE_PREFIX_PATH`. A clean configure into a fresh directory succeeds.

**Open.** The next Pika milestone is a capture path — IR stream, decoder,
calibration — not more projector work. Which gate drives which emitter is still
not established; only that `mixed-blue` measures bright.

---

## 2026-10-30 — Beads, and depth that was rounded to whole millimetres

**The beads had two causes in the renderer, both mine.** Eye-dome lighting
read the sub-millimetre depth steps between neighbouring splats as contours
and drew a dark ring round every splat; it now ignores steps under 1.5 mm,
three times the per-frame noise. And splats were hard-edged discs meeting
at edges; they are drawn in two passes now, depth then soft-rimmed colour,
blended where they overlap. Close up, a cloud 0.75 mm apart drawn 15 px
wide is still visibly a mosaic — at that zoom the view of a scan is its
mesh, which Live mesh is for.

**Depth was truncated to whole millimetres before the cloud was built.**
Found by holding the scanner still: 68% of pixels returned the identical
integer for 32 frames. Fixed by carrying the float depth through and
rounding the whole-mm copy. Measured: every point now sub-millimetre; the
systematic ~0.5 mm shrink toward the camera gone (per-point error −0.50 to
+0.50, mean +0.005); per-frame thickness 0.44–0.48 → **0.400 mm**.

**Tried and reverted:** re-seeding a lost frame from the centroids. A/B
showed no gain, and the test that keeps a frame half a metre away from
being merged went red — sliding middles together lets any similar shape
fit anywhere.

## 2026-10-30 — The 3D view, and settings for it

**The renderer was already on the GPU; shading was what was missing.**
Measured first: 350,000 points draw at 60 fps, which is the display's limit,
so speed was never the problem. Both shaders were a single lamp at the eye,
`0.3 + 0.7 * |N.z|`, which gives everything facing the viewer the same
brightness.

Now three lights — a key off to one side, a dim fill, a rim — the same for
splats and surfaces, so a scan does not change character when it is meshed.
The highlight is tinted towards the surface's own colour rather than left
white: the cloud's colour says whether a scan is running, and a white
highlight washes that out.

**Eye-dome lighting** draws a cloud offscreen and then shades it by its own
depth, so contours and holes show without meshing. 60.7 fps on a real
99,444-point scan.

| | |
| --- | --- |
| Anti-aliasing asked for | 4 samples |
| Granted | `GL_SAMPLES = 4`, `GL_SAMPLE_BUFFERS = 1` |
| Context on this machine | OpenGL ES 3.2 via EGL (Wayland) |

**Settings** sits in the menu bar beside About: smoothing, depth shading,
point size and how many points are drawn at once, behind Performance /
Quality / Custom presets, plus which window system to start on. Apply hands
the settings back without closing, so a change can be judged against the scan
behind it.

**Two bugs the tests caught, not the reasoning.** Giving a background
neighbour an invented distance turned every point with nothing behind it
black — most of a sparse cloud. And when Qt rebuilds the context the
offscreen target is remade, so the remembered size has to be cleared with it,
or the textures are never attached and everything draws into nothing.

## 2026-10-30 — Meshing a cloud with no depth views

Meshing only ever worked on a scan taken here, because it melts that scan's
own depth views together. Every scan from every other scanner had a dead
Mesh button.

Screened Poisson reconstruction fills the gap
(`third_party/PoissonRecon`, wrapped by `mesh_cpp/CloudSurface`). The
depth-view path is kept and still preferred where it applies: the views
record where the scanner looked and saw nothing, so a hole stays a hole.

**The fit closes over everything, including where the scan never reached**,
so each vertex carries how much data stood behind it and the thinnest are cut
away:

| | spans |
| --- | --- |
| the points | 270 × 152 × 131 mm |
| untrimmed | 297 × 233 × 214 |
| **trimmed 10%** (the default) | **276 × 156 × 129** |
| trimmed 25% | 254 × 143 × 117 — eating real surface |

End to end: 350,435 points opened from PLY → isolated to 99,444 → 100,425
triangles in 1.1 s.

**Licence.** Upstream's `LICENSE` says MIT; 94 of its 95 source files carry
BSD-3-Clause headers, and every vendored file is one of them. See
[`third_party/PoissonRecon/NOTICE.md`](../third_party/PoissonRecon/NOTICE.md).

## 2026-10-29 — Isolation, and the flashing lights

**Isolation** removes the flat surface the object stands on, then everything
not joined to the largest remaining piece — in that order, because the object
is joined to the room *through* the surface it stands on. On a real scan:
350,435 points spanning 471 × 492 × 311 mm → 99,444 spanning
270 × 152 × 131, in 0.05 s. Guarded both ways: a scan *of* something flat is
kept whole, and a step that would leave almost nothing is not taken.

**The flashing lights were a slow pulse at 500 ms**, chosen on the reasoning
that faster would crowd the captures. That was never measured, and is not
true:

| interval | 500 | 250 | 160 | 120 | 80 | 50 | 500 again |
| --- | --- | --- | --- | --- | --- | --- | --- |
| frames/s | 7.48 | 7.48 | 7.47 | 7.47 | 7.51 | 7.51 | 7.44 |

Against 6.56 with no flashing at all. Now 120 ms; below about 130 ms nothing
more is gained, since the light is only switched between captures.

## 2026-10-29 — Live preview, and reading other scanners' files

**The cameras only woke up once a scan started.** Connecting gave a status
bar saying "connected" and two panels saying "No signal", so there was no way
to aim the scanner. They are now live whenever a scanner is connected, at
10 fps, and nothing a preview frame carries is counted or kept.

**Interchange.** The app could read nothing and could save only STEP
primitives — a scan taken here could not even be kept. It now reads and
writes PLY (text, binary, either byte order), OBJ, STL, PCD, and plain
columns (`.asc` `.xyz` `.pts` `.txt` `.p3`). Checked against Blender 5.2 in
both directions, with four of its files committed as fixtures.

Two things files leave out are worked out: normals (0.994 median agreement
with the sensor's own, on 95% of points) and metres-vs-millimetres.

**Every known scanner on the bus is now named**, whether or not it can be
driven; one that cannot says so and points at File → Open.

## 2026-10-28 — Real scanning

**The mock was removed from the app.** The POP 4 is the scanner; the stand-in
survives behind `--mock` for development.

**A scanner held still kept almost no views to mesh from** — 3 views from a
142-frame scan, a 42-triangle surface. Now one is kept every few merged
frames: 47–80 views, 8,142–30,532 triangles.

**A narrower depth search finds more surface:**

| range (mm) | 250–500 | 250–420 | 270–400 | 290–370 | 250–500 again |
| --- | --- | --- | --- | --- | --- |
| points/frame | 4,161 | 4,724 | 5,172 | **5,336** | 4,106 |

Auto now narrows onto the object after setting exposure, but only when the
band is really narrower — whatever falls outside it is lost.

---

## Still open

- **Coverage is 2.5–3%** of the depth camera's pixels. This is the dominant
  limit on scan quality and nothing done so far touches it.
- **The fused model is 2.5× furrier than its own frames** (1.18 mm against
  0.47 mm), which is about 1 mm of pose error per frame. The obvious fix —
  pulling points onto their neighbours' plane — was built and **rejected**:
  measured against independent frames it moved the model *away* from them
  (0.359 → 0.629 mm) and halved real curvature.
- **Overlap, Smooth and Simplify** are still dead buttons. Smooth needs the
  quadric version and a measured check before it ships, given the above.
- **The flatness/bow question is unresolved.** Four frames of one unchanged
  scene gave bow estimates of −3.8, −25, +56 and +107 mm per 100 mm: the
  patches available span too little radius to fit a curve to. Settling it
  needs a flat surface filling the field of view.
- **Live capture is POP 4 only.** The Einstar Rockit protocol contributed in
  [issue #2](https://github.com/BR1ZB3AR/All3DScan/issues/2) is unverified
  here and nothing from it is wired up.
- **Format readers are checked against Blender only**, not against Revo Scan,
  Creality or Einstar exports — which is where such readers usually break.
- **The Pika's ~10 s line-mode startup is still not reproduced, and it is not
  the projector.** The work-mode switch is issued and verified now
  (`tools/pika_session.py --mode laser`), and with gates written after it light
  is on the sensor inside 0.4 s — no spin-up curve anywhere. So the wait belongs
  to something the vendor app does *after* switching, not to the emitter waking
  up. What that is remains unmeasured.
- **The laser-mode picture is sparse, not yet a line.** Gate 3 alone gives
  1,635 bright pixels over 129 columns and classifies as `dim/unclassified`;
  adding gate 158 fills the frame instead of sharpening it. There is now a
  concrete reason to doubt those runs reached line mode at all: the `line-mode-*`
  presets work by writing prop 192 to 1..6, and the unit refuses every write to
  192 while it is in `Speckle Scan` — the mode it rests in. Those presets have to
  be tried after `pika_session.py --mode 'Laser Lines Scan'`, with the write to
  192 checked against its read-back rather than against its error code. Whether
  the Pika's line pattern additionally needs a different gate value than 1, an
  exposure setting, or a pattern upload is still open behind that.
- **Whether the projector pattern survives a power cycle is still unknown.** The
  first attempt at that measurement is void: the unit had been nudged before the
  cable was reconnected, and the bright pixels are a pattern reflected off the
  scene, so a tilt moves them on its own. What is established is that within one
  power cycle the pattern is pixel-stable (0.98 jaccard between runs), and that
  the unit's stored properties 4024, 4026, 4027 and 4034 read byte-identical
  across a cycle. Re-running it needs the unit clamped or marked in place — which
  milestone 3 needs for other reasons anyway, since "a flat target at several
  measured distances" is meaningless if the device drifts between exposures.
  Related and still untested: whether the *work mode* itself persists across a
  power cycle, which needs a run with `--keep-mode` before an unplug.
