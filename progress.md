# Progress: Pika laser-line scanning

Companion to `plan.md`. Update this after every milestone, including the ones
that do not go well.

Status as of 2026-11-23: **milestone 1 is done. Milestone 2 has been run on the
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
