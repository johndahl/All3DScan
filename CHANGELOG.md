# Changelog

All notable changes to All3DScan are logged here, newest first. Versions
follow `Alpha-vYYYYMMDD-HHMM` (local time at the point of the change) — this
project is pre-release reverse-engineering work, not semver.

## Alpha-v20261211-2035

### Added
- **The short shadow-edge lines now get matched, on ridges no full line
  uses** (`engine_rust/src/pika_line_stereo.rs`). A left track the
  regularizer left unassigned may claim a right ridge in a fragment stage:
  the ridge must be unused by any assigned track (so no full line is
  displaced), the pair must carry `fragment_min_matches` (12) corroborated
  samples with `min_pair_inband_frac` of them in the depth band, and the
  pair's depth must sit within `band_jump_mm` of the depth median of the
  band's already-matched lines (a fragment belongs to a surface the band
  already has). Measured on recs 02/09/10: tr4->R6 (212.3 mm) and
  tr7->R8 (212.2 mm) match on all three records, coverage 0.88/0.88/0.89
  (was 0.85-0.87), and both new matches re-project through the factory
  calibration at 0.13-0.40 px. tr10 stays unmatched on purpose: its pairs
  to unclaimed ridges triangulate at 156/180 mm while its band lives at
  ~210, so the surface test rejects them instead of inventing a partner.
  The lowered floor is *not* safe in the regularizer's depth table: with
  12 there, shadow fragments with wrong-but-in-band depths displaced full
  tracks (tr4->R1 said 160.9 mm while tr1->R1 on the same ridge said
  205.5; coverage fell to 0.68-0.82), so `min_pair_matches` stays at 64
  there. A per-ridge "strongest pair wins" agreement gate was also tried
  and rejected: long wrong tracks hog ridges with more samples than the
  true owner, and curved scenes vary more than the tolerance per ridge.
  Also added `min_pair_inband_frac` (default 0.85): share of a pair's
  assigned samples that must triangulate inside `depth_range_mm` for the
  pair to supply a depth. Noise guard; measured on recs 02/09/10 the pair
  DP only assigns in-band samples, so the share is 1.0 everywhere there.

## Alpha-v20261211-1937

### Fixed
- **The 33 mm A/B misalignment is gone: track assignment no longer forces
  interleaved surfaces through one monotone chain**
  (`engine_rust/src/pika_line_stereo.rs`). The depth table showed the true
  partners were present and wall-consistent all along (tr5->R5 210.7 mm,
  tr8->R9 212.6, tr10->R10 214.9); the globally monotone one-to-one DP
  could not express them because the lower box lines interleave the upper
  wall lines in left column order while the right camera orders them
  differently, so its only feasible chain was the 33 mm zig-zag. Left
  tracks now cluster into surface bands by trace start
  (`band_split_rows`); the continuous regularizer runs globally and only
  bands whose chain steps more than `band_jump_mm` are re-solved per
  surface, yielding a right ridge already used by a kept band. Per-band
  regularisation alone was tried and rejected: it preferred a smooth wrong
  surface (145 mm stub plane, 2 mm spread) over the true box lines (4 mm
  spread). Factory calibration only - `pika_stereo_store.json` as shipped.

### Added
- `scratchpad/ab_consistency.py`: the A<->B check - same lines at the same
  time. Per matched track it reports the row coincidence of the two sides
  and the factory-model reprojection residual of the triangulated point in
  both cameras. recs 02/09: residuals 0.1-0.4 px, row offset uniform
  19-27 px across every track - no mispaired line survives the check.

### Changed
- Per-record medians now agree across recs 02/09/10 to <=0.4 mm (wall
  203.1-213.7 smooth family, box 195.5-199.6); the 177-180 mm zig-zag and
  the 145-150 mm stub chain are gone; coverage 0.76 -> 0.85-0.87; tr10
  stays unmatched (its true right ridge is occlusion-untraced) instead of
  being guessed at. 230 lib tests pass, including the miniature regression
  `banded_assignment_keeps_wall_lines_on_the_wall_across_surfaces`.
  `scratchpad/pipeline_stages.png` re-rendered from the new dump.

## Alpha-v20261211-1830

### Changed
- **Stage 4 labels every matched line** (`scratchpad/pipeline_stages.py`).
  Stages 4 and 5 are parsed from the same MATCH set (verified: identical
  track sets, empty diff), but stage 4 drew unlabelled curves, so a matched
  line like tr5/tr8/tr10 was unfindable while stage 5 showed it plainly.
  4a now labels each segment's deepest point and 4b each curve's end with
  its track id, making the invariant "everything matched in stage 5 is in
  stage 4" visible at a glance.

## Alpha-v20261211-1821

### Changed
- **Stage figure is scene-agnostic** (`scratchpad/pipeline_stages.py`).
  Record and dump path come from argv (`pipeline_stages.py [rec] [dump]`,
  dump defaults to /tmp/dump<rec>.txt); the 4b title now derives the
  unpaired-track list from the dump's assignment instead of hard-coding
  "tr7 has no partner in this record". Verified by rendering rec 02 and
  rec 09 from the same dump.

## Alpha-v20261211-1816

### Fixed
- **Unpaired right tracks no longer render grey in the stage figure**
  (`scratchpad/pipeline_stages.py`). The two cam-B shadow-band stubs (R6/R8)
  are traced but unpaired, and 2b drew them grey-dashed, which read as
  "untracked" next to the pink/purple verticals. Unpaired right tracks now
  keep their own palette colour, dashed, so both cameras show the short
  lines; grey is gone from the track palette.

## Alpha-v20261211-1755

### Fixed
- **Track dedup deleted real shadow-band fragments**
  (`dedup_duplicate_tracks`, `pika_line_stereo.rs`). Single-linkage on mean
  column alone merged row-disjoint fragments of one fan line (the bright
  dashes at the shadow-band edge, rec09 cols 778/865) with their neighbours
  and kept only the longer trace, deleting two short vertical lines from the
  reconstruction. Dedup now requires the row spans to touch or overlap:
  overlapping spans are a double-trace (the 2026-12-09 regression, still
  deduped), disjoint spans are separate segments and each survives.
- **Support gate raised 16 -> 64 so fragments stay out of the DP**
  (`min_pair_matches`). With the fragments surviving as tracks, a 16-sample
  gate let their ambiguous depths into the smoothness DP, which then skipped
  three full tracks (rec09 coverage 0.88 -> 0.64). Bench over rec02/09/10:
  fragments corroborate <= 45 samples, true partners >= 106; a gate in
  46..=106 is identical. At 64 every full track is assigned again
  (coverage 0.85-0.87) and the fragments stay traced but unpaired. The stage
  figure now shows both short vertical lines as labelled tracked curves.
  Full suite after: 228 Rust + 466 Python, green.

## Alpha-v20261211-1740

### Fixed
- **Track assignment sent rec09's two right fragments to 3-4-sample
  shadow-edge stubs; `min_pair_matches` default 3 -> 16**
  (`pika_line_stereo.rs`). The track-level DP saw each pair's median depth
  and mean epipolar error but not its sample count, so stubs won whenever
  their depths happened to sit smoother on the column-rank chain (rec09:
  L7/L8 assigned stubs R6/R8 at Σ|Δdepth| 43 mm over the true R7/R9 at
  88 mm) and corroborated 4 and 3 samples instead of 176 and 250. Bench over
  rec02/09/10: stubs corroborate 3-4 samples, every true partner >= 106; any
  gate in 8..=64 gives identical results and lifts coverage 0.73-0.76 ->
  0.88-0.89 (rec09 matched 2065 -> 2484; assignment now L7->R7, L8->R9).
  Default 16 sits four times above the stub noise, six times below the
  weakest true support seen. Full suite after: 228 Rust + 466 Python, green.
- **The stage figure marked two tracked, matched top fragments as
  "untracked"** (`scratchpad/pipeline_stages.py`). Its coverage rule demanded
  >= 80 samples and >= 150 rows of span per bright cluster; tr1 is sparse in
  the top (58 samples) and tr10 enters the 1014-1023 window over 127 rows,
  so both failed the figure's threshold despite real matched partners
  (106/107 and 461/480). Rule loosened to 40/60; the dashed "2 UNTRACKED dim
  top fragments" annotation is gone. The earlier "below detection floor"
  reading of the right sliver measured rows where no line exists - retracted.

## Alpha-v20261211-1716

### Changed
- **Tracer seed-strength floor lowered from 2.5 to 1.0** (`FOLLOW_SEED_STRENGTH`,
  `pika_tracer.rs`). The dim-top probe on the live records showed the old floor
  sat exactly between two populations: rec 09's untracked top fragments carry
  ridge strength up to 2.82 with a single ridge >= 2.5, while the tracked top
  fragment medians 2.45. At 1.0 all three of rec 09's missing fragments trace,
  and rec 02's extra curve is likewise a real 245-sample fragment; matched
  samples rise 12-27% on all three live records (rec 09: 1846 -> 2065) with no
  spurious curve observed. The follower's light gate still kills seeds that
  cannot keep finding lit ridge. The geometry bench was not run for this
  change (operator waived it); `TraceOptions::seed_strength` lets a caller
  restore or raise the floor. Full suite after: 228 Rust + 466 Python, all
  green.

### Fixed
- **The line-stereo window/coverage filter read the track tuple backwards**
  (`track_pixels`, `pika_line_stereo.rs`): `(along, across)` was swapped, so a
  vertical line's column window was tested against its row extent. The swap
  silently corrupted every window/coverage decision the pairer made about
  orientation; fixed. With both fixes in, the live records pair 2065-2409
  samples at floor 20.

### Known limitation
- The recovered dim top fragments trace on both sides but the depth-continuity
  assignment still skips them on rec 09 (`DBG depths rank2` shows L2's
  triangulated depth only against out-of-order right ranks; the geometric
  partner breaks the chain's rank order). Matched samples rise while the
  coverage *ratio* dips on that record, because the denominator now includes
  real-but-unconfirmed lines. Relaxing the DP without depth ground truth is
  open work.

## Alpha-v20261210-0803

### Fixed
- **Line stereo no longer stalls on a frame whose floor sits below the scene's
  signal.** The matcher's cost was unbounded in one pathological case: when the
  ridge floor (`min_signal`) is below the scene's signal, the tracer's follower
  never finds a ridge dim enough to quit, so noise traces *wander* — one "track"
  accumulated 16 456 samples against a 25 100-sample one on a dim recording at
  floor 13 (measured 2026-12-10). That blows the cost up twice over: the
  candidate allocator builds an n×m matrix over the two views' sample pairs
  (16 456 × 25 100 ≈ 413 M cells, ~3.3 GB, per camera ordering), and the
  follower itself runs thousands of steps per wandering seed. Before the fix a
  floor the scene could not resolve ran past 25 s without finishing, and the
  ladder's 2 s abandonment (`MATCH_TIMEOUT_S`) was the only thing keeping the
  live window alive.

  The cost is now bounded by two physical facts rather than tuned constants:

  - **A track longer than the frame cannot be a line** (`pika_line_stereo.rs`).
    `drop_wandering_tracks` drops any traced track longer than the frame's long
    edge (1280 px). The follower moves `FOLLOW_STEP` (2 px) per step, so a
    full-frame line is ~640 samples; 1280 is ~2× headroom. Dropping rather than
    truncating is deliberate — a truncated wanderer would stay in the geometry
    as a physically impossible object, and truncation left the clustered-pool
    candidate blow-up in place.
  - **A follow cannot run further than the frame is wide** (`pika_tracer.rs`).
    `FOLLOW_GUARD = 1200` caps one follow direction's steps. A real line on the
    1280×960 frame is at most its diagonal (1600 px), i.e. 800 steps at 2 px
    each; 1200 leaves 1.5× headroom for gap extrapolation. The bare cap it
    replaces was 5000 — over six times the physical maximum.

  Measured after both bounds (2026-12-10): the worst case (dim recording, floor
  13) went from running past 25 s to **0.33 s with a poor result**; per-phase
  instrumentation put the match phase itself at **35 ms**, the residual being
  tracing, which `FOLLOW_GUARD` now bounds. Healthy floors are **bit-identical**
  (floor 25 on the 2026-12-10 session: 0.86 coverage / 1033 points before and
  after; floor 30 on the dim recording: 0.97). The 2 s Python timeout stays as a
  safety net but no longer needs to fire. Full Rust suite: 223 passed, 0 failed.

## Alpha-v20261210-0014

### Added
- **The live line-stereo floor is now chosen per scene ("Auto").** The floor —
  the ridge-strength threshold (`min_signal`) the line-stereo matcher traces
  against — was a fixed constant, and measured 2026-12-09 it was wrong in both
  directions across real scenes: the dark-box bench scene wants 30 (coverage
  0.52 → 0.85), brighter scenes want 50–62, and no single scene statistic
  predicts the optimum (p99 33.3 wants ~46–50, p99 36.9 wants 30). The app now
  measures the floor instead of assuming it: a small ladder of candidate floors
  around a p99-seeded guess is run through the matcher — both camera orderings
  at every rung — and the best result is kept, coverage first with a points
  guard so a near-empty high-coverage read cannot win. The Live panel's floor
  knob reads **Auto** at 0 (the new default); any manual value still overrides
  and is pinned for the session.
  - The ladder is paid **once per session**, not per job: ~0.8 s on the first
    stereo job (measured 2026-12-09), cached, and re-run only when the scene's
    p99 drifts far enough to be a new scene.
  - Candidate floors are whole grey levels: the tracer's response is a
    staircase at integer thresholds (measured: floor 29.9 covers 0.24, floor
    30.0 covers 0.64 on the same scene), so a fractional floor can sit in the
    gap below a cliff and miss the scene's optimum.
  - The chosen floor is reported on the result and written to the debug log
    (`stereo_floor`), so a log says which floor the scene picked.
  - Robustness: a candidate that overruns 2 s is abandoned — a floor below the
    scene's signal can make the tracer's track count explode (measured: floor
    13 on a dim session ran past 25 s without finishing) — and a scene with no
    structure above the noise skips the ladder and runs one candidate.

## Alpha-v20261209-1751

### Added
- **The Pika's colour camera gives the debug log one picture per session.**
  The app no longer keeps the RGB node streaming. A continuous colour capture
  was measured on the bench unit 2026-12-09 to make the *projected* laser
  lines flicker at roughly 10 Hz (colour off → no flicker; colour on at 5 or
  15 fps → flicker), so the GUI now grabs **exactly one frame when a
  debug-log session starts** — open the RG node best-effort, capture one
  JPEG, close it — and keeps that frame for the session's log entries. The
  node is dormant the rest of the session. A unit whose colour node is held by
  another program — or has none — simply gets no `color.jpg`: no colour is
  never a fault, and the colour path never blocks or slows the depth path.
  - The engine hands over the JPEG bytes as the node delivered them (the RG
    node's enumerated YUYV mode does not stream — measured — so MJPG is the
    only mode the hardware has); 1280x960, the node's only mode.
  - The live-reconstruction debug log writes the frame beside the recording
    as `color.jpg`, verbatim: a reader who has never held the unit can see
    what the scanner was looking at when a period was captured or refused.
    A node that refuses to open is said on stderr and skipped; a frame that
    arrives corrupt — some do while the depth stream runs, measured
    2026-12-09 — is retried up to five times before giving up, so the picture
    lands even when the first frame is bad. The recording stands without it
    only if the node truly gives nothing.
  - **Confirmed on the bench 2026-12-09: the flicker is gone** with one frame
    per session. What remains open is the *mechanism* (firmware gating vs.
    power-protection cycling); the continuous encoder load that was the
    trigger is gone either way.
  - New engine surface: `PikaColorSensor`, `pika_color_present()`,
    `pika_color_default_fps()`.

### Fixed
- **Switching away from a Pika no longer lets an in-flight frame put its
  captions back.** A depth period still in the GUI queue when the device was
  switched to another scanner could re-apply the Pika's feed captions over
  the scanner that replaced it; frames that arrive after the Pika is gone
  are now dropped, and a colour grab in flight when the session ends drops
  its frame (the session counter invalidates it) rather than writing it into
  the next session's log.

## Alpha-v20261018-1400

### Added
- **File -> Merge Scan…** — line a separately captured scan up with the one
  you have open. Scan the front, scan the back, then merge them into a single
  model. The two scans need no shared starting position: the alignment
  searches orientations for itself.
  - It runs in the background, so the window stays usable.
  - When the match is good it merges and reports how much of the second scan
    landed on the model and how closely.
  - When it is close but not certain it says so, with the numbers, and asks
    whether to merge anyway — rather than silently merging something wrong or
    silently refusing something right. Measured on two real scans: 69%
    overlap at 1.9 mm, which is a correct merge on noisy scan data but sits
    just outside what the engine accepts unaided.
  - When the scans genuinely do not overlap, it merges nothing and says why.
- `all3dscan --merge-scans <base.ply> <incoming.ply> [out.ply]` does the same
  from the command line.

## Alpha-v20261018-0030

### Fixed
- **Scans were losing most of the object before it ever reached the model.**
  The step that isolates your object from the background kept only the single
  largest connected piece of it. A close object with patchy depth arrives as
  five to eight pieces, so most of it was thrown away every frame. It now
  keeps the other pieces when they sit at the object's own depth, while still
  rejecting the background behind it.
  - Measured on a real 400-frame hand-held sweep: **frames tracked 213 ->
    340, frames lost 187 -> 60, model 16k -> 53k points.**
  - Ruled out along the way, each by measurement: the scanning-distance
    preset (250-500 mm is the best of the three) and the dominant-plane
    removal (already off, and discarding nothing).

### Added
- Loop closure (in Rust) for the drift that leaves a swept object with two
  surfaces slightly apart. The engine is tested against synthetic loops;
  wiring it into live scanning is next.
- Replay diagnostics for recorded scans: `ALL3DSCAN_REPLAY_STAGES=1` reports
  what each filter keeps, `ALL3DSCAN_REPLAY_RANGE=<near>,<far>` replays
  against other distance presets, and `ALL3DSCAN_REPLAY_NOISOLATE=1`
  separates "the scanner saw little" from "a filter discarded it".

## Alpha-v20261017-0040

### Fixed
- **The exposure control never reached the sensor.** Changing it rewrote a
  settings block the scanner accepts and ignores: sweeping it 15x left the
  image byte-for-byte equally saturated. The vendor's real exposure register
  was recovered from its SDK and verified on hardware (saturation 19.4% ->
  0.3% across the range), and the Exposure slider now drives that.

### Tried and not shipped
- Automatic exposure (hill-climbing on depth yield) measured *worse* than a
  fixed exposure twice (2.5% vs 3.7%, then 2.8% vs 4.1% after a bug fix):
  frame-to-frame yield noise exceeds the real exposure effect. It stays
  available behind `ALL3DSCAN_POP4_AUTOEXPOSURE=1`, default off.

### Also
- Recording directories (`ALL3DSCAN_POP4_DUMP_DIR`) are created instead of
  failing silently; a scan-merge engine (global alignment with overlap+RMSE
  gates) landed for the upcoming multi-scan feature.

## Alpha-v20261016-2337

### Added
- **Scans now come out in the object's real colours.** Meshes and point
  clouds were grey because the colour attached to each frame was made from
  the infrared images — four of them averaged, then written into red, green
  and blue alike. The scanner's own 1280x1024 colour camera only fed the
  preview panel.
  - The scanner stores its colour calibration next to the depth one, and the
    app now reads and caches it per device: the colour camera's lens, its
    distortion, and its 24 mm offset from the depth camera.
  - Every depth pixel is mapped through that offset into the colour image
    and sampled, so colours land on the right geometry rather than smearing
    sideways.
  - Confirmed on a printed carton: 74.6% of the sampled pixels were
    genuinely coloured, with the blue banner, magenta panel, red flower,
    green leaves and yellow flowers each sitting on their own part of the
    box. A plain white wall cannot show this, which is why it took a
    coloured object to verify.
  - Needs `libturbojpeg` (already present on most systems). Without it the
    app still runs and falls back to the old grey.
  - `ALL3DSCAN_POP4_COLOR=0` restores the previous behaviour.

### Known gaps
- Whether the colour survives into the **finished mesh** after Complete is
  not yet verified; the point cloud is confirmed.
- Depth coverage on a flat, lightly-textured object held close is narrower
  than the object itself, so its edges come back without geometry.

## Alpha-v20261016-0030

### Fixed
- **Blue laser would not turn on at all in some sessions.** The app
  remembered the scan mode across connects, but reconnecting reboots the
  scanner back into infrared. If you had used the blue laser earlier, the app
  still believed it was in blue-laser mode, so picking it again was skipped
  as "already there" and the laser never came on.
  - Connecting now records the mode the scanner is actually in (infrared).
  - Picking blue laser (or speckle) always re-sends the commands. Only the
    return to infrared is skipped when already there, because that one costs
    a 45 s reboot.
- Verified with the scanner's colour camera at every step: off, on, **on
  again when picked twice**, off, on again after a full return to infrared,
  off. And through the window itself — the RGB preview shows the blue lines
  with "Blue laser (visible)" selected.

## Alpha-v20261015-0010

### Added
- **The blue laser now actually projects.** Scan Mode -> "Blue laser
  (visible)" lights the POP4's blue laser lines — visible to the eye and to
  the scanner's own colour camera (measured: 0% blue pixels before, 24-27%
  during). This is a genuinely different emitter from the infrared
  projector, and it uses the scanner's blue factory calibration.
  - What was missing before: the vendor's sequence has two halves, a mode
    register *and* an "enter laser line group" command. The earlier build
    sent only the first half, which selects the mode but leaves every
    emitter off — so nothing came out.
- Scan Mode now offers three choices, each saying what it really does:
  - **Infrared (default)** — the normal invisible projector.
  - **Blue laser (visible)** — the blue laser lines.
  - **Infrared speckle (sharper)** — invisible, but a much stronger pattern
    and 20-30% more depth points.

### Fixed
- The colour camera stayed dead after returning to infrared: that path
  reboots the scanner, which also takes away the colour camera's device
  node, and only the depth node was being reopened.

## Alpha-v20261014-2330

### Fixed
- **Blue laser mode did nothing when you picked it.** The Scan Mode box was
  usable before the scanner was connected — and connecting can take up to a
  minute when the scanner has to reboot. Picking blue laser in that window
  was silently rejected and the box snapped back to Infrared, which looked
  like the feature simply did not work.
  - The scanner controls (scan mode, lights, exposure) are now greyed out
    until the scanner is actually connected, and say so.
  - They also grey out while connecting, and again when you disconnect.
- Found by driving the real window — pressing Connect and changing the box —
  rather than the protocol underneath it, which is why the earlier round of
  testing missed it. Verified: two full round trips through the window,
  infrared -> blue laser -> infrared, both clean.

### Added
- `all3dscan --gui-mode-test` drives the actual window (Connect, then the
  Scan Mode box) and reports what the widgets do, so this class of bug is
  reproducible without clicking.

## Alpha-v20261014-2300

### Fixed
- **Blue laser mode did nothing when you selected it.** Two causes, both
  found by driving the same code path the window uses:
  - The scanner's command channel is not ready for the first few seconds
    after it attaches — it answers "extension unit not found" even though
    the camera is already streaming. The mode and light commands are now
    retried for a few seconds instead of failing on the first try.
  - The mode change ran on its own thread while the app kept reading frames
    from the scanner, and switching back closes and reopens the camera
    underneath. Mode changes now suspend frame polling for their duration,
    exactly as Connect already did.
- Verified end to end on hardware, three times in a row: switching to blue
  laser is immediate and keeps streaming, and switching back restores
  infrared in about 45 s with frames resuming.

### Added
- `all3dscan --pop4-mode-cycle` drives a full mode switch through the real
  controller (with frame polling running), so this class of problem shows up
  in a test instead of only in the app.

## Alpha-v20261014-2219

### Added
- **The scanner's built-in lights are now controllable**, using the
  scanner's own commands (recovered from the RevoScan Android SDK and
  checked against the hardware — see `docs/protocol/RE_NOTES.md`):
  - **Pattern projector** on/off. This is the infrared projector that draws
    the scan pattern; switching it off makes the pattern vanish from the
    camera images.
  - **Fill light** on/off with a brightness slider. These are the white LEDs
    for the colour camera; RevoScan turns them on for marker scanning.
  - "Emitters Off" now really turns both off.
- **Blue laser speckle mode** (Scan Mode -> "Blue laser speckle"). The POP4
  has a second, stronger projector with its own factory calibration on the
  device (`/data/camparam_blue`), which the app now reads and caches. In
  this mode the projected pattern is **62% stronger** and the scanner
  returns **about 20-30% more depth points** per frame.
  - Switching back to infrared reboots the scanner (~40 s) — that is the
    only way back that works. It runs in the background, so the app stays
    responsive, and the controls are disabled while it happens.
- `all3dscan --pop4-lights-test <dir>` and `--pop4-mode-test <dir>` record
  what each light and mode actually does, for future work.

### Fixed
- **Connect failed if you pressed it too soon after the previous session.**
  The scanner drops off USB and re-enumerates after every session, and its
  permissions land a moment later still; the app now waits for it instead of
  giving up. Reconnecting after a USB reset is also retried until the
  scanner settles, rather than once.
- The controls that were never confirmed against the hardware (alignment
  light, illumination and laser sliders) are hidden instead of looking
  functional.

## Alpha-v20261013-2327

### Added
- **Automatic alignment while scanning.**
  - Each frame starts from a predicted pose (the last motion, damped), then
    runs a coarse alignment and a fine one.
  - A frame is fused only if at least 30% of it lies within 4 mm of the
    scanned surface, with an error of 2.5 mm or less. The old check counted
    anything within 35 mm, so badly placed frames got fused and doubled
    surfaces.
  - **Auto re-align:** when tracking is lost, each new frame is tried
    against the poses of earlier keyframes. Move back over an area you
    already scanned and the scan continues by itself. Tested with simulated
    jumps of up to 72°, with no loss of accuracy.
  - The tracking bar says what to do when tracking is LOST and shows
    "(re-aligned)" when the scan snaps back in.
- Replay test options: `ALL3DSCAN_REPLAY_REALTIME=1` (feed frames at camera
  rate, as live) and `ALL3DSCAN_REPLAY_BLACKOUT=a,b,r` (blank frames a..b,
  then resume r frames back).

### Fixed
- **Tracking ran far slower than it should.** The decoder and the tracker
  each started a full set of CPU threads on the same cores, and the two
  stalled each other, making alignment about 20× slower. Each now uses half
  the cores. On a real recording played at camera speed, 367 of 400 frames
  are processed (167 before).
- Camera poses could slowly stop being rigid transforms. They are now kept
  rigid after every step.

## Alpha-v20261013-2242

### Added
- **New Scan** button (scan page and Edit page) and File → New Scan
  (Ctrl+N). It discards the current model, mesh, keyframes and live mesh,
  then returns to the scan page with the scanner still connected and the
  preview running. It asks for confirmation when there is a scan to lose.
- `all3dscan --screenshot <file.png>` renders the main window to an image.

### Fixed
- Cancel cleared the point model but left the pipeline's keyframes, live
  TSDF and live mesh behind: the old live mesh stayed on screen, and old
  keyframes leaked into the next Complete. It now resets the pipeline too.
- After Complete or Cancel stopped the camera stream, Scan did nothing until
  you reconnected. Scan now restarts the stream.

## Alpha-v20261013-2235

### Fixed
- **Calibration: the app now uses the scanner's own factory calibration.**
  It is read from the scanner on Connect (`/data/camparam/camparam.yaml`,
  over the vendor's read-only file channel) and cached per device. This
  replaces the guessed 28 mm baseline and the fitted rectification.
  - Real metric depth: 118.6 mm baseline, factory lens model.
  - Correct vertical scale: the images are x/4, y/2 of the 1280×1024
    sensors, so point clouds and meshes were stretched about 2× vertically
    before.
  - Flatter surfaces (19–30% less depth noise) and better tracking on real
    scans (351/400 frames, was 332).
  - CPU and CUDA decode stay byte-identical; without a factory file the
    previous behaviour is unchanged.

### Added
- `all3dscan --read-device-file <path> <out>` (read-only file transfer from
  the scanner) and `all3dscan --usb-reset`.
- `ALL3DSCAN_CAMPARAM=<camparam.yaml>` for offline decode and replay.

## Alpha-v20261013-2159

### Changed
- **New app logo.** It is used for the menu entry, the taskbar and window
  icon, the About dialog (with the live version number instead of a stale
  hard-coded one) and the README. It is installed as hicolor PNG icons
  (16-512 px), with a 1024 px master in `resources/branding/`. The old
  placeholder SVG and the generic "camera-photo" window icon are gone.

### Fixed
- Complete builds the mesh in the background instead of freezing the window.
- Data race between scan fusion and the UI that crashed the 3D view.

## Alpha-v20261013-2133

### Added
- Live 3D polygon model while scanning (see the live TSDF commit): Live Mesh
  is on by default and no longer needs Live Fusion.
- Opt-in `ALL3DSCAN_POP4_FRINGE=<0..6>` sends the vendor SDK's validated
  fringe-pattern command over the selector-7 command channel (found by
  static analysis of the RevoScan Android SDK).

### Changed
- RE notes: exposures 0–3 / 5–8 do contain four-step fringes after ~1 s of
  streaming (the earlier "no fringes" claim came from a capture inside the
  warm-up). They are in a different geometry from the speckle pair, and
  phase refinement is not working yet.

## Alpha-v20261012-2310

### Fixed
- **Flat surfaces decoded as bowls.** The POP4 pair has a horizontal lens bias:
  matched disparity on flat surfaces rises by ~24 px toward the left/right
  edges. The decoder now subtracts a fitted quadratic bias and widens the
  search band to cover it. Plane-fit residual on two real scenes went from
  ~3.9 px to 0.37 px, which removes the streaky "fan" artefacts in fused
  scans and the edge drop-outs at the 250–500 mm preset.
- **Connect froze the window.** Connecting (projector arming, uvcvideo
  rebinds, and a possible ~40 s reboot after a USB reset) now runs on a
  worker thread. The button shows "Connecting…" and the UI stays live.
- **USB reset storms.** The "no video node" fallback reset the scanner and
  retried after 1.5 s while it was still rebooting. Both reset paths now
  share one reset-and-wait helper, used at most once per connect.

## Alpha-v20261012-2229

### Added
- **CUDA speckle decoder.** `Pop4StereoCuda.cu` is rewritten for the speckle
  pipeline: row alignment, blur, census, cost volume, 4-path SGM (one warp
  per scan line, shuffle exchange, no block barriers) and winner-take-all with
  the same gates as the CPU. Output matches the CPU path exactly on real
  frames (built with `--fmad=false`; parity unit test). On an RTX 5060 the
  full decode takes ~9 ms, against ~32 ms CPU-only. The decoder uses CUDA
  automatically when available and falls back to the CPU on device errors;
  `ALL3DSCAN_POP4_CUDA=0` forces the CPU.
- `ALL3DSCAN_POP4_DEBUG=1` prints the backend, matching time and per-stage
  CUDA timings. `--decode-dump` reports steady-state and first-call times.

## Alpha-v20261012-2202

### Fixed
- **POP4 depth decoding rewritten — scans were noise.** The packed 640×2560 Y16
  frame is ten 320×512 images (images 0–4 from the right camera, 5–9 from the
  left), not five 640×512 planes with L|R halves. The images the old decoder
  ran four-step phase on contain no fringes, so it was matching noise, which
  gave "Depth lock ~6%" and blob-shaped scans. `Pop4DepthDecoder` now matches
  the two speckle images (9 = left, 4 = right) with census + 4-path SGM, a
  uniqueness gate, a left-right check, a texture gate, and speckle-region
  removal. It outputs 320×512 depth with ambient-IR texture. On live frames
  this gives ~50k valid samples per frame instead of ~5k noisy ones.
- **Right-camera row alignment.** The speckle pair is not row-aligned (row
  offset swings ±10 px across the frame). A fitted quadratic row map is
  applied before matching; override it with `ALL3DSCAN_POP4_RECT`.
- **L/R flipping between frames.** Calling `setCalibration()` on every frame
  reset the auto-swap cache, so the left/right choice was re-scored per frame
  and flipped. Auto-swap is removed; the camera order is now fixed.
- **Scanner access on Arch/Fedora.** The udev rule is now
  `70-all3dscan-scanners.rules` with `TAG+="uaccess"` instead of the
  Debian-only `plugdev` group.
- **Menu launcher.** The desktop entry gets `Icon=` and `StartupWMClass`, the
  icon is installed to hicolor, and `Exec` is an absolute path so `~/.local`
  installs launch from the KDE menu.

### Added
- `ALL3DSCAN_POP4_DUMP_DIR` dumps raw packed frames (`--probe-pop4` captures a
  burst of 30).
- `all3dscan --decode-dump <frame.y16> [disp.pgm]` decodes a dump offline.
- `tools/re_probe/pop4_rectify_fit.py` fits the per-unit row map.
- Decoder hot loops use OpenMP (113 → 63 ms per frame).

### Changed
- Provisional POP4 baseline is 28 mm (was 70 mm), scaled so the measured
  disparity maps to ~300 mm. Verify with a ruler; Z ∝ `ALL3DSCAN_POP4_BASELINE_MM`.
- The CUDA phase path is no longer called by the decoder; it needs a rewrite
  for the speckle pipeline.

## Alpha-v20260802-1557

### Fixed
- **Stereo Auto-Swap Startup Lock Fix**: Fixed a bug where `commitAutoSwap()` locked `autoSwapCache()` on frame 0 during startup when illumination/power was initializing:
  - Added a minimum valid point threshold (`validPoints >= 100`) before committing auto-swap orientation, preventing unilluminated startup frames from permanently caching the wrong L/R view order.
  - Added `resetAutoSwapCache()` inside `Pop4DepthDecoder::setCalibration()` to reset cached orientation whenever the scanner connects or updates calibration, allowing continuous accurate orientation scoring under active illumination.

## Alpha-v20260802-1550

### Fixed
- **Emitter Control Power Scaling & Shutter Fix**: Corrected raw default values in `ScannerControlState` ([ScannerProtocol.h](file:///home/br1zb3ar/Reverse-Engineer-All3DScan-On-Linux/src/protocol/ScannerProtocol.h#L102)):
  - Updated illumination, laser, and exposure to default to their proper 50% / 70% raw byte constants (`kIllumDefault = 130`, `kLaserDefault = 180`, `kExposureDefault = 3000us`).
  - Previously, setting small percentage values (e.g. 50) directly into 0..255 and 500..6000 hardware fields clamped exposure to 500us (minimum shutter time / 0% exposure) and laser/illumination to <10%, starving the camera of structured light.
  - Now on connect, the scanner emits bright structured light patterns at 50% illumination, 70% laser, and 3000us exposure.

## Alpha-v20260802-1538

### Fixed
- **Fringe Modulation Threshold Adjustment**: Lowered `kModulationMin` from `6.5f` to **`2.5f`** in both CPU ([Pop4DepthDecoder.cpp](file:///home/br1zb3ar/Reverse-Engineer-All3DScan-On-Linux/src/decoder/Pop4DepthDecoder.cpp#L25)) and CUDA ([Pop4StereoCuda.cu](file:///home/br1zb3ar/Reverse-Engineer-All3DScan-On-Linux/src/decoder/Pop4StereoCuda.cu#L21)) kernels to match the official APK `libRPASpeckleStereo.so` threshold:
  - Previously, `6.5f` was over 2x too strict, discarding valid low-contrast fringe phase data across 97% of the surface and starving the decoder (`Depth lock: 2%`).
  - Setting it to `2.5f` allows the phase decoder to process valid fringe signals across the full object surface.

## Alpha-v20260802-1534

### Fixed
- **Fringe Period Uniqueness Exclusion Fix**: Resolved the mathematical bug causing 3% depth lock and concentric funnel ring steps:
  - Previously, the rival cost search only excluded $\pm 1\text{px}$ (`|d - bestD| <= 1`), accidentally comparing the winner against the shoulder of its own local cost bowl ($\pm 2, \pm 3\text{px}$) rather than actual rival fringe periods ($\approx 8\text{--}16\text{px}$).
  - Updated the exclusion window to **`|d - bestD| < 6`** in both CPU ([Pop4DepthDecoder.cpp](file:///home/br1zb3ar/Reverse-Engineer-All3DScan-On-Linux/src/decoder/Pop4DepthDecoder.cpp#L280)) and CUDA ([Pop4StereoCuda.cu](file:///home/br1zb3ar/Reverse-Engineer-All3DScan-On-Linux/src/decoder/Pop4StereoCuda.cu#L165)) kernels.
  - This allows real surface points to easily pass uniqueness against actual rival periods, unlocking dense valid 3D points and eliminating concentric ring step artifacts.

## Alpha-v20260802-1528

### Fixed
- **Structured Light Projector / Laser Default Power Fix**: Fixed a critical bug in control initialization where `illuminationPower` and `laserPower` defaulted to `0%`. This caused the projector hardware to stream without active fringe patterns, leading to 2% depth lock and noisy funnel clouds. Default active power levels are now initialized on connect (`Illumination: 50%`, `Scan Laser: 70%`, `Exposure: 50%`, `Emitters On`).

## Alpha-v20260802-1516

### Added
- **PCL Moving Least Squares (MLS) Surface Smoothing**: Integrated PCL's native `pcl::MovingLeastSquares` polynomial surface reconstruction engine (inspired by `3DScanr` and `pointclouds.org`):
  - Smooths out depth sensor noise while preserving sharp feature edges.
  - Re-computes accurate surface normals for high-fidelity meshing.
  - Added the **MLS Smooth Surface (PCL)** button in the post-processing Edit panel.

## Alpha-v20260802-1504

### Fixed
- **Specular & Metallic Target Support**: Resolved the fronto-parallel cone/vase deformation on highly specular/reflective surfaces (e.g. metallic soda cans):
  - Balanced the intensity weighting to `0.05f` to prevent specular highlight mismatches from corrupting phase matching.
  - Tightened the Left-Right consistency check from `3.5px` to `1.2px` (`lrMaxDiff`) to geometrically filter out wrong-period ghost layers rather than relying heavily on surface albedo.
  - Set uniqueness ratio to `0.93f` for a balanced match selection.

## Alpha-v20260802-1453

### Added
- **PCL (Point Cloud Library) Integration**: Fully linked PCL (v1.14.0) into the build system and replaced the slow, custom $O(N^2)$ outlier removal algorithm in the edit panel with a high-performance, KdTree-based `pcl::StatisticalOutlierRemoval` filter.

## Alpha-v20260802-1112

### Added
- **Immediate Live Preview (Preview Mode)**: Automatically start streaming and polling from the scanner immediately on connection to show the live camera view in the viewport.
- **Fringe Ambiguity Resolution**: Tightened matching parameters to resolve true 3D shape and eliminate concentric ghost layers:
  - Tightened uniqueness ratio from `0.95f` to `0.90f` to reject ambiguous rival matches.
  - Increased minimum cost margin from `0.001f` to `0.005f`.
  - Tuned default modulation threshold to `6.5f` and intensity weighting to `0.08f`.

### Fixed
- **Scan Accumulation Control**: Rewired the Scan/Pause button to toggle point cloud accumulation/fusion, keeping the live stream running in preview mode prior to scanning.

## Alpha-v20260802-1033

### Fixed
- **Clean Grayscale IR Stream**: Removed the experimental blue/cyan coverage overlay tint from the IR Stream albedo view, restoring a pure grayscale feed that matches Revo Scan.
- **Pill-shaped Zoom Button Layout**: Embedded the `1x`, `1.5x`, and `2x` zoom buttons inside a semi-transparent floating pill-shaped overlay widget directly on top of the video container, preventing them from shifting the video layout downward.
- **Default Mode to Depth**: Set the default camera mode of the Depth Camera view to the colorized Depth Map on launch/stream.

## Alpha-v20260802-1025

### Added
- **Depth Map View Mode in Depth Camera**: The depth camera panel can now toggle between displaying the raw IR stream (grayscale fringes) and a colorized metric depth map. The colorization uses standard zone colors matching the working distance widget (Too Near: red, Excellent: green/cyan, Good: green, Far: orange, Too Far: red).
- **Digital Zoom Crops**: Added `1x`, `1.5x`, and `2x` digital zoom buttons inside the depth camera preview to crop and focus on fine-grained areas during scans.

### Fixed
- **Distance Scale Edge Sync**: Dynamic band edges are now updated dynamically on the vertical scale widget alongside scanning distance combo selections.

## Alpha-v20260802-1009

Prompted by a real-hardware scan of a small object (Revopoint POP4) where the
live point cloud was a shapeless blob unrelated to the object's actual shape,
even though tracking/fusion reported success. Root cause: the ribbon's
"Scanning Distance" presets (120-219mm / 210-400mm / 250-500mm) only ever
adjusted post-decode `ForegroundIsolation` clipping — the POP4 stereo phase
decoder itself always searched a fixed disparity window (8-120px) and clamped
to a fixed 200-650mm depth band, regardless of the selected preset. Objects
closer than ~220mm produce real disparities the decoder structurally couldn't
search, so it locked onto the best *available but wrong* fringe-period match
inside the fixed window — producing incoherent, noisy geometry that still
passed the decoder's own validity gates.

### Fixed
- **Decoder search band now follows the selected scanning distance.**
  `Pop4DepthDecoder::setDepthRange(minMm, maxMm)` derives the disparity
  search range `[dispMin, dispMax]` from the calibration's stereo Q matrix
  each decode, instead of a hardcoded band tuned for one preset. Both the CPU
  path (`Pop4DepthDecoder.cpp`) and the CUDA kernel (`Pop4StereoCuda.cu`) take
  this as a runtime parameter now. `MainWindow::onScanDistanceChanged` calls
  `IScannerProtocol::setDepthRangeHint()` alongside the existing isolation/
  depth-clip updates, so picking "120-219mm" for a close-up object actually
  retunes the decoder instead of only affecting downstream cropping.
- **"Accuracy" ribbon control was decorative.** The "High Accuracy" /
  "Standard" dropdown existed but had zero signal connections; fusion voxel
  sizes were hardcoded `constexpr`. `ScanPipeline::setPointDistance(mm)` makes
  the fused-model point spacing (Revo Scan's "point distance") a runtime
  atomic; the combo now drives it (1.0mm / 2.2mm), matching the point-distance
  quality/speed trade-off praised in the POP4 hands-on review this update was
  based on watching.

### Added
- **Live depth-decode confidence readout.** A new "Depth lock: NN% (CUDA/CPU,
  σ=X.Xpx)" label next to Tracking status, driven by
  `IScannerProtocol::depthDecodeStats()` / `Pop4DepthDecoder::lastStats()`.
  Surfaces per-frame valid-match fraction and disparity spread that were
  previously only visible via `ALL3DSCAN_POP4_DEBUG=1` stderr logging, so a
  garbage frame is visibly flagged (red/amber) instead of silently accepted.

### Known limitation (not fixed by this update)
This does not make POP4 depth reconstruction calibrated or accurate — the
decoder is still a clean-room approximation (`ApproximatePop4FullField`
calibration, single-frequency phase matching) without Revopoint's factory
calibration or exact algorithm. Single-frequency phase matching is inherently
period-ambiguous; even with the search band now correctly targeted, textureless
or repetitive-pattern surfaces can still produce wrong-period matches. The new
"Depth lock" readout is meant to make that visible and actionable (reposition
the object, adjust the distance preset) rather than to eliminate it. See
`docs/protocol/RE_NOTES.md` and `docs/protocol/USBCAP_CHECKLIST.md` for the
path to real calibration.

### Also in this session
- Wired the previously-decorative "Accuracy" ribbon dropdown (see Fixed,
  above) after a review of the Revopoint POP4 hands-on video prompted a
  broader pass over scan-mode / quality UI stubs.
