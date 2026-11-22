# Progress: Pika laser-line scanning

Companion to `plan.md`. Update this after every milestone, including the ones
that do not go well.

Status as of 2026-11-22: **milestone 1 is done. Milestone 2 is built and
unit-tested but not yet qualified on hardware. Milestone 3 is half done — the
offline half.** Everything through `9b422d7` is committed on `main` and the tree
is clean; the earlier "uncommitted protocol work" note in this file is out of
date.

The distinction that matters when reading the rest of this file: a tool that
exists and a milestone that is *qualified* are not the same thing. Milestone 2's
exit paths are covered by tests run against a fake unit, which is evidence about
the code and not about the scanner. The bench runs that would qualify it have not
been done, and as of this writing no Pika is on the bus (`lsusb` shows no
`2bc5:0c0b`).

| Milestone | State |
| --- | --- |
| 1 Evidence and baselines | done |
| 2 Reliable laser-mode session | tooling done, **bench acceptance not run** |
| 3 Data and timing model | framing and replay done for both paths; controlled-scene captures not run |
| 4 Calibration for reconstruction | 4027 access closed; metric scale not validated |
| 5 Laser depth offline | not started — waiting on milestone 3's bench half |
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
| `.venv/bin/python -m unittest discover -s gui_python/tests` | 216 run, **1 failure**, 4 skipped — the failure predates this plan, see below |
| `ctest` in the existing `build/` | **no tests configured** — that tree was built without `BUILD_TESTS`; re-run with `-DBUILD_TESTS=ON` before relying on it |
| `.venv/bin/python gui_python/app.py --smoke-test` | not run yet |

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
- [ ] **2. Reliable laser-mode session** — *tooling done, bench acceptance not
      run.* `tools/pika_session.py` reads the unit's own 4034 list, writes the
      selected entry to 1043 on the narrowest control wide enough for 66 bytes,
      settles, reads it back, optionally streams and lights the projector, and
      restores on every way out — refused write, a read-back that disagrees,
      Ctrl-C, SIGTERM, ENODEV, a stream that dies with the gates set. 20 tests
      against a fake unit cover those exits. `tools/pika_state.py` asks the unit
      itself whether any gate is still lit and whether the mode came back. What
      is missing is the repeated cold/warm start evidence: see "Milestone 2
      acceptance" below.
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

## Milestone 2 acceptance: the runs still owed

The tooling exists and 35 tests (20 session, 15 state audit) run against a fake
unit. What has not been done is the bench evidence the milestone asks for. When
a Pika is back on the bus, this is the whole checklist. Every `pika_state.py`
call has to exit 0; if one exits 1 it names the gate that was left lit, or the
mode that did not come back.

```sh
# 0. what the unit is sitting in before anything is touched
python3 tools/pika_state.py --expect-mode 'Speckle Scan'; echo "exit=$?"

# 1. warm starts, repeated: switch, light, stream, come back, audit
for i in 1 2 3 4 5; do
  python3 tools/pika_session.py --mode laser --capture 24 --lit laser1 \
      --pgm /tmp/laser-$i.pgm --out /tmp/laser-$i || break
  python3 tools/pika_state.py --expect-mode 'Speckle Scan' || break
done

# 2. a cold start: unplug, replug, audit before any write, then the same run
python3 tools/pika_state.py --expect-mode 'Speckle Scan'
python3 tools/pika_session.py --mode laser --capture 24 --lit laser1 \
    --out /tmp/laser-cold
python3 tools/pika_state.py --expect-mode 'Speckle Scan'

# 3. cancellation mid-stream, then the audit
python3 tools/pika_session.py --mode laser --capture 300 --lit laser1 &
sleep 8; kill -INT $!; wait
python3 tools/pika_state.py --expect-mode 'Speckle Scan'

# 4. the same with SIGTERM, and with SIGKILL. `kill -9` runs no finally at all,
#    which is exactly why the audit is a separate command and not a line the
#    session tool prints on its way out.
python3 tools/pika_session.py --mode laser --capture 300 --lit laser1 &
sleep 8; kill -TERM $!; wait
python3 tools/pika_state.py --expect-mode 'Speckle Scan'
python3 tools/pika_session.py --mode laser --capture 300 --lit laser1 &
sleep 8; kill -9 $!; wait
python3 tools/pika_state.py --expect-mode 'Speckle Scan'   # may legitimately
                                                           # report a lit gate
# 5. pulled mid-stream, replugged, audited
python3 tools/pika_session.py --mode laser --capture 300 --lit laser1 &
sleep 6; <unplug>; wait
python3 tools/pika_state.py; echo "exit=$?"                # 2: nothing to ask
python3 tools/pika_state.py --expect-mode 'Speckle Scan'   # after replug

# 6. what the recordings that survived say
python3 tools/pika_replay.py /tmp/laser-1
```

Passing means: every audit exits 0 except the deliberate `kill -9` and unplug
cases, which are recorded rather than excused; every `--capture` reports
`line-like` or `lit` rather than `dark`; and a 24-buffer recording replays to
about 11 observations with the two half-periods named as rejects, the way the
speckle recording did. Anything that fails gets written here as a failure. A
milestone qualified by deleting its failing check is not qualified.

## Next action

Milestone 2's bench acceptance, above, then milestone 3's controlled scenes —
which need the same unit. The offline half of milestone 3 is done, and
milestone 5 cannot be honestly attempted until a laser-mode recording exists:
`pika_session.py --out` now writes one, so the first real laser capture goes
straight into `pika_replay.py`.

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

## Blockers

**The unit is not on the bus.** As of 2026-11-22 `lsusb` shows no `2bc5:0c0b` and
`/sys/bus/usb/devices` has no Orbbec device. That blocks the two things that
need bench time — milestone 2's acceptance runs and milestone 3's controlled
scenes — and nothing else. Everything else in the plan is work, not waiting.

The open questions in `plan.md` ("What is not established") are work, not
blockers — they are answered by captures and experiments, not by waiting.

## Environment note

The `build-test-repair` skill is not installed here, so its workflow could not be
loaded; its discipline (increment, build, test, fix the cause) is applied by hand.
