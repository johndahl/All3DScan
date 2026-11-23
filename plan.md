# Plan: run the Creality Pika in the app — laser-line mode first

A Pika (`2bc5:0c0b`) is on the bench. It is recognised, its protocol has been
read, its projector has been lit, it streams whole infrared and colour frames,
and part of its factory calibration has come off the bus. None of that adds up
to a scan: nothing decodes its frames to metric depth, and the app keeps it out
of `DRIVABLE` (`gui_python/scanners.py`) precisely because scanning it has never
worked end to end.

This plan takes it from there, one verifiable step at a time.

**Where this stands** (2026-11-23; `progress.md` carries the evidence):
milestones 1 and 2 are done, 2 qualified on the bench except the cable-pull case.
Milestone 3's offline half is done — framing, replay, the axis the lines run on, a
tracer that keeps a drifting line one thing, control subtraction, and a distance
fit that reports its own validity — and refuses it: a fit whose runs disagree on
which lines they traced, or were taken at different device settings, is refused
rather than warned over, and a holdout only counts as validated against a
tolerance fixed before the run. Milestone 4's code half is that fit, and it has
now been run on a real sweep: `captures/m4` validates at **4.52 mm** worst on the
held-out 250 mm against a 10 mm tolerance fixed before the sweep, both held-out
captures 100% inside it. The 3.17 mm this plan and `progress.md` carried is
withdrawn — that fit merged two different physical laser lines into one curve,
and the tool refuses that sweep now. The fit also states its own geometry now:
each line is carried as a laser plane, the planes are checked as one fan, and on
the bench they meet to 0.019 mm, which says the projector is one rigid device and
is a check no per-line residual can make. Replaying the sweep's own recordings
corrected two things in the notes: all four distances have a whole back-to-back
repeat on disk, so the claim now carries repeat-to-repeat bars of 0.045-0.245 mm,
and the 150 mm dropout is an interior line at column ≈448 rather than a framing
difference. What is left of milestone 4's metric half is one measurement and one
run: a tape read across the lines on the target — which the calibration now says
what to expect (88.30 mm from the first line to the last at 250 mm) so the
reading can be scored instead of described — and a sweep taken by
`pika_collect_distance.py` itself rather than measured from frames already on
disk. **No distance on this bench has ever been recovered from a fit that did not
see it** other than that held-out 250 mm, so nothing here is a validated metric
depth yet, and the tool refuses to be read as if it were.

The geometry is on disk now. `captures/m4/depth_calibration.json` predates the
plane blocks and carries no `fan`, so the sweep was refitted into a second file —
`captures/m4/depth_calibration_geometry.json` — with the original left where it
is, unmodified, as the artifact the notes above were written against. The refit
reproduces the recorded answer: same seven lines, same chosen orders, coefficients
apart by at most 1.3e-9 on values of order 4e4 (float noise, not a different fit),
worst held-out line median 4.52 mm, both held-out captures 100% inside the 10 mm.
Its seven plane offsets — −27.176 to −29.235 mm from the viewing axis — match the
read-only `/tmp` re-fit of the same sweep exactly; the original file has no plane
block to compare them against, which is the point of writing this one. What it
adds is the geometry stated as one object — seven laser planes, meeting to 0.019 mm
rms against a 2.06 mm spread of offsets, neighbouring dihedrals 3.35-3.54° — and
the lateral prediction those planes make: 88.30 mm first-line-to-last at 250 mm,
14.44-15.21 mm between neighbours. `pika_depth.py --lateral-span-mm` scores a tape
reading against that and refuses the calibration — exit 3 — if it disagrees by more
than the 2% a steel rule supports, so the outstanding lateral question is now a
measurement with a number attached, not a caveat.

**The next move is measurement, not code**, and in this order:

1. Read the span across the lines on the target with a steel rule at a measured
   distance, and score it. Until that is done the depth is validated and the XYZ
   is not, and no further depth sweep — however many distances it holds — closes
   it.
2. Run a sweep that `pika_collect_distance.py` captures itself, end to end,
   rather than one measured from frames already on disk.
3. Settle the 150 mm interior-line dropout at column ≈448 with the unit in hand;
   the offline captures cannot tell whether the projector or the geometry caused
   it.
4. Milestone 5's acceptance — stepped and curved targets, rejected observations,
   the float-millimetre audit — before any native backend (milestone 6) starts.

The first three of those have written procedures in
`docs/PIKA_BENCH_PROTOCOL.md` — BENCH-01 lateral scale, BENCH-02 the sweep taken
by the collector, BENCH-03 the dropout matrix — and the sheet to fill in while
doing them is `docs/PIKA_BENCH_RESULTS_TEMPLATE.md`. The measurements themselves
have not been taken: they need hands, a rule and a card.

## Scope

- **In:** the current PyQt6 desktop app, laser-line mode only, uncoloured
  scanning first.
- **Out, for now:** speckle mode, colour texture, the Einstar Rockit path, and
  any claim about marker-free scanning.
- **Untouched:** POP 4 behaviour. Every step keeps it working.

## Ground rules

These are the rules that keep the work honest, and each one comes from something
that went wrong before.

- **Do not assume the depth algorithm.** Establish whether laser mode hands over
  raw images, disparity, device-computed depth, or some combination, and build
  the simplest path that is actually there.
- **Do not assume ICP is enough.** Existing frame-to-model registration is
  geometry-based and works on the POP 4's dense frames. Laser-line observations
  may be sparser and more repetitive; that has to be measured, not assumed.
- **Do not claim marker-free works.** The vendor advertises it for suitable
  objects; this project has not reproduced any tracking for this device.
- **No guessed calibration.** A missing scale factor stays missing until it is
  measured or derived. `z0 = 0` from property 4026 is reported as a gap, not
  papered over.
- **No blind replay.** Replaying a whole captured transaction list is a way to
  get a demo that only works for that one session.
- **Read-only against factory calibration.** The SDK's write opcodes (2, 4, 19)
  must not appear in anything this plan builds, and a test already enforces that
  for `tools/pika_calibration.py`.
- **`DRIVABLE` is the last thing to change**, not the first.

## What is already established

Recorded so the next session does not re-derive it. Full detail in
`docs/protocol/RE_NOTES.md`.

- **The device.** `2bc5:0c0b`, a MIAC composite: 5 interfaces, two UVC streaming
  groups. IF1 advertises Y8 and MJPEG on endpoint 0x81, 13 frame intervals up to
  120 fps; IF3 advertises YUY2, NV21 and MJPEG on 0x82, 8 intervals up to 60 fps;
  every frame descriptor is 1280×960. The V4L2 nodes call them "De" (GREY) and
  "RG" (YUYV). **The descriptors do not settle which group carries depth** — that
  is milestone 3's question, not an assumption to carry forward. GREY delivers
  whole 1,228,800-byte buffers; YUYV on the RG node negotiates and then delivers
  payloads that are neither JPEG nor whole frames, so MJPG is the working colour
  path.
- **Work modes.** Property 4034 lists three: "Laser Lines Scan", "Speckle Scan",
  "Factory Calibration", all `optionCode` 6. The current mode is
  `OB_STRUCT_CURRENT_DEPTH_ALG_MODE` (1043), read with opcode 27 and written as
  a full 52-byte `OBDepthWorkMode_Internal` with opcode 28 — **while no stream
  is active**. The laser capture shows that write at t+55.048, checksum
  `0e73d8ce4f934fd38b0e813768728dc3`, answered 4 ms later.
- **Illumination is state-dependent, and writes are not idempotent.** Gates are
  properties 3, 6, 152, 153, 156, 157, 158, 219, 221; modifiers 98, 178, 179 and
  192 (which takes 0..6); IR exposure is 2026, reported 10..3000 step 10. Writing
  a property to the value it already holds answers `DEVICE_BUSY`, so redundant
  writes are not harmless. Gates written into a running stream changed nothing.
- **Settling is measured from stream start, not from the write.** Gates written
  before the stream opens give a repeatable sequence over 30 frames: 0–3 still
  show the previous state (emitters persist ~0.15 s after being cleared), 4–7 dip
  dark, and from frame 8 on it is steady. So skip the first ~8 frames of any
  capture, and expect a similar blind window after the projector goes off.
  Capturing only ~12 frames straddles the dip and gives a misleading median.
  `tools/pika_mode_probe.py` already writes gates before the stream by default.
- **Two buffers per frame period, and they are two exposures.** One lit, one
  ambient. Pair them by kernel timestamp gap, never by index parity, and
  classify by brightness — the order of the pair is not stable between runs.
- **Calibration, partly.** 4026 `OB_RAW_DATA_DEPTH_CALIB_PARAM` comes back whole
  (28 bytes): baseline −67.9075 mm, focalPix 1497.5122 px, dispOffset 250.0,
  depthMode 1, **z0 = 0**. 4027 `OB_RAW_DATA_ALIGN_CALIB_PARAM` declares 152
  bytes, and all 152 come back in one READ — the 54-byte ceiling was our reader
  taking the reply off the 64-byte control (selector 2). `GET_LEN` on unit 4
  answers 512 for selector 1, 64 for selector 2 and 1024 for selector 3, and
  reading 4027 with the reply on either wide control returns the whole structure
  through this repo's own ioctl. The values match what the vendor app's traffic
  carried in the captures, byte for byte.
  Intrinsics: depth fx = fy = 1497.5122, cx 518.157, cy 487.488 at 1280×960;
  rgb fx 1485.054, fy 1485.620, cx 639.394, cy 479.353. From the full 152:
  depth distortion all zeros, rgb (0.123681, −0.815437, 1.021677, 0, 0, 0,
  0.000175, −0.000112), DE→RGB rotation orthonormal to 2.6e-8 with
  trans (−19.3226, 0.1099, −1.6649) mm.
- **Opcode 25 is a paged read of a device-side parameter store** —
  `address:u32, sizeInHalfWords:u16`, reply exactly `size*2` bytes. The laser
  session reads 151 distinct pages in three runs (`0x400`, `0x14000`,
  `0x1e000`); the speckle session never issues it. It is a second window onto the
  device, not a copy of what the structure reads return.
- **Endpoints.** IF1 → 0x81, IF3 → 0x82, IF4 → 0x83 and 0x01. The commit block is
  26 bytes, six past UVC 1.1's `video_probe_and_commit_control`.
- **Permissions.** `resources/70-all3dscan-scanners.rules` already grants uaccess
  for vendor `2bc5`.

## What is not established

- What the vendor app writes that starts the ~10 s line-mode settle. Passive
  watching shows only dark frames; opening the capture node starts no emitter.
- Whether selecting a work mode needs reinitialisation or re-enumeration.
- Whether laser mode exposes depth or disparity on any stream.
- The absolute depth scale (`z0 = 0`). The 98 bytes of 4027 are not missing and
  our transport reads them in one page now, so the scale is not hiding in access:
  either the device genuinely reports no absolute scale here, or it lives in the
  opcode-25 parameter store.
- What the six vendor bytes past the UVC commit block mean.
- How any of this tracks. Nothing here has tracked a Pika frame yet.

## Milestones

Each one ends with something that can be run and believed.

### 1. Preserve the evidence and set baselines

Record test baselines, keep the useful captures and raw-frame sets somewhere they
will survive, and extract small fixtures for automated tests. `*.pcapng` is
gitignored, so fixtures have to be slices — raw frames, decoded manifests,
transaction lists — not whole captures.

**Done when:** baselines are recorded, and the observations in
`docs/protocol/RE_NOTES.md` can be reproduced from fixtures rather than from
files in `/tmp`.

### 2. A safe, reliable laser-mode session

Use the decoded timeline to work out the minimum sequence: discover modes, read
the unit's own work-mode record rather than a hardcoded checksum, select laser
mode with streams stopped, negotiate the streams that carry the data, and get to
a state where the pattern is actually on the sensor. Then stop cleanly —
including the emitters — from every path: success, error, cancellation, unplug.

**Done when:** repeated cold and warm starts produce a stable laser-mode capture
without the vendor app, and no path leaves a stream or emitter running.

### 3. The data and timing model of laser mode

Controlled scenes: a flat target at several measured distances, a stepped target,
an object with curvature. Identify every stream and metadata field that matters,
how the lit and ambient exposures relate, and whether depth or disparity already
exists before building any reconstruction. Test dropped, truncated and
out-of-order input. Add record/replay so the decoder can be developed offline.

**Done when:** the mapping from incoming buffers to one reconstructable
observation is written down, and replay reproduces the grouping and rejects
incomplete observations.

### 4. Calibration sufficient for laser reconstruction

Settle which calibration this mode actually needs. The first thing there is done:
`tools/pika_calibration.py` now asks 4027 the way the app does — the reply taken
off a control wide enough for the whole structure — and gets all 152 bytes, so
`MAX_CHUNK = 54` and the ENOBUFS note are confirmed to be selector-2 artifacts and
parsing is no longer blocked on access. What remains is the opcode-25 region,
without assuming either holds the absolute scale. If the factory data cannot
supply it, define an explicit external calibration against measured targets
instead of inventing one. Cache it by device, firmware and mode, with provenance.

**Done when:** independent measured targets validate absolute scale, and an
invalid or mismatched calibration stops the scan with a clear reason. The scale
question is now two questions with different answers, and the plan should say so:
distance along the viewing direction is validated by the held-out distance in a
sweep, and no such sweep can validate the lateral scale — scaling the focal length
scales every lateral coordinate and leaves every depth exactly as it was. The
lateral scale needs a lateral measurement, so `tools/pika_depth.py` now states
what that measurement would come back as (the spacing of the laser lines on a
target at a given depth, in millimetres) and scores the reading against it, which
makes the factory focal length a measured quantity rather than a trusted one.

Depth-to-colour alignment can wait. Calibration needed for metric depth cannot.

### 5. Laser depth, offline, validated

Implement the verified parser or reconstruction path. Reject ambiguous matches,
saturation and impossible geometry. Keep depth in float millimetres through the
pipeline and audit every conversion into the engine's `u16` buffers — whole
millimetre truncation was a real defect here once before.

**Done when:** a stationary target gives trustworthy metric geometry at several
distances, against thresholds fixed *before* tuning, and invalid observations are
rejected rather than turned into plausible-looking surface.

**This is the first real proof point: one correct Pika depth frame.**

### 6. The native Pika sensor backend

A Pika sensor beside the two that exist now — `Pop4Sensor`, the C++ class in
`hw_cpp` that `engine_rust/src/hw.rs` bridges over cxx, and the pure-Rust
`MockDepthSensor` — honouring the same surface the bridge already defines:
`capture`, `points` (f32), `depth_mm` (u16), `ir`, `depth_rgb`, `color_image`,
`width`/`height`, `color_width`/`color_height`, `fx`/`fy`/`cx`/`cy`,
`frame_index`, `valid_fraction`, `connected`. Reuse the USB/V4L2 plumbing; do not
route Pika commands through the POP 4 protocol. Touch points:
`engine_rust/build.rs`, `engine_rust/src/hw.rs`, `engine_rust/src/lib.rs`,
`all3dscan_engine.pyi`.

**Done when:** the engine captures validated Pika depth and previews, lifecycle
and buffer-consistency tests pass, and the app still does not advertise scanning.

### 7. Tracking, measured rather than assumed

First: does existing registration hold up on recorded laser data? Measure pose
stability, drift and failure on sparse, flat and repetitive scenes before
believing it. Then build the marker path — detection, 3D localisation,
constellation matching with outlier rejection, robust pose estimation, a
persistent marker map, and explicit tracking-loss and relocalisation handling.
ICP is refinement only, where it has been shown to help.

**Done when:** a controlled trajectory aligns consistently, losing the markers
stops fusion instead of corrupting the model, and returning to a known region
relocalises.

### 8. The app workflow

Capability-aware device selection instead of POP 4-only routing; Pika connect and
laser-mode controls; distinct states for loading calibration, starting, laser
settling, ready, tracking lost, disconnected; Scan enabled only when calibrated
depth and the chosen tracking are ready; preview, scan, pause, finish, cancel;
only the exposure and distance limits that have been validated; unsupported
controls hidden. Device work stays on the capture thread.

Main files: `gui_python/app.py`, `gui_python/panels.py`, `gui_python/scanners.py`.

**Done when:** the whole Pika workflow is usable without a terminal.

### 9. Fusion, meshing, saving, export

Feed accepted poses and metric points into the existing fusion path, check its
assumptions against sparse laser data, keep markers and background out of the
model, and test finish, save, reopen, mesh and export. Colour only after its
calibration is recovered and independently checked.

**Done when:** a moving handheld scan gives a coherent model, and the exported
geometry keeps its scale and orientation.

### 10. Qualification, then `DRIVABLE`

Repeated connect/start/stop and app restart; cancel during startup and during
capture; unplug and replug mid-scan; missing calibration, command failure,
stalled stream; dropped frames and tracking loss with recovery; a long session
watched for memory and latency; independent dimension checks and closed-loop
drift; POP 4 and mock regressions.

**Done when:** the automated suites pass, the hardware checklist passes with its
limitations written down, docs and packaging are updated — and only then does
`2bc5:0c0b` join `DRIVABLE`.

## Order of work

Reliable laser startup → understood data → sufficient calibration → correct
offline depth → native backend → measured tracking → app workflow → qualification.

A diagnostic live preview can come earlier than the end, but it must be labelled
as a preview and never presented as scanning support.

## How each step gets checked

```sh
# Python tools
python3 -m unittest discover -s tests -p 'test_python_tools.py'

# Engine (from the repository root, in .venv — see README, same order)
.venv/bin/maturin develop --release
.venv/bin/python -m unittest discover -s engine_rust/tests
.venv/bin/python -m unittest discover -s gui_python/tests
(cd engine_rust && cargo test --release)

# The hardware test stays opt-in: it is #[ignore]d, so it runs only on request
(cd engine_rust && cargo test --release -- --ignored pop4)

# C++ app and its tests. BUILD_TESTS follows BUILD_TESTING, and a build tree
# configured without it holds no test binaries at all — the `build/` on this
# machine was configured that way, so `ctest` there answers "No tests were
# found!!!" and proves nothing either way. This needs Catch2 3 as well:
# `tests/CMakeLists.txt` line 1 is `find_package(Catch2 3 REQUIRED)`, and Catch2
# is not installed on this machine, so as of 2026-11-23 the configure below stops
# there and the C++ suite has never run here. Install Catch2 first.
cmake -S . -B build -DBUILD_TESTS=ON && cmake --build build
ctest --test-dir build --output-on-failure

# GUI end to end, against the mock sensor
.venv/bin/python gui_python/app.py --smoke-test
```

Pika hardware tests are opt-in the same way the POP 4 one already is —
`#[ignore = "needs a POP 4 plugged in"]` in `engine_rust/src/hw.rs`, run with
`-- --ignored pop4`. A Pika equivalent joins it when there is a bench device to
run it against.


## Standing limitations

- Everything measured so far is one unit (`2bc5:0c0b`, serial `FBP42325100027`):
  the two 120 s captures from 2026-11-21, the milestone-2 acceptance captures from
  2026-11-22, and the eighteen `captures/m4` recordings from 2026-11-22/23.
  Nothing here is a claim about another Pika.
- The captures live in `captures/` at the repository root and are gitignored —
  `captures/*/` and `*.pcapng`, so only `captures/README.md` is in git. They
  survive a reboot but not a lost disk. `captures/README.md` is tracked and
  carries the inventory and the hashes; Milestone 1 exists because of that. A
  copy of the `m4` sweep was put on an external drive on 2026-11-23 with its
  sha256sums beside it; that drive is not mounted on this machine now, so the
  copy could not be re-verified while writing this. It is a copy of one sweep,
  not a backup policy.
- The `build-test-repair` skill is not installed in this repository — `.github/`
  holds only the issue templates and the CI workflow. A copy of it exists outside
  the repo at
  `~/Documents/llama-multi-agent-v0.6/.github/skills/build-test-repair/SKILL.md`;
  it was read and followed on 2026-11-23.



