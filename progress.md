# Progress: Pika laser-line scanning

Companion to `plan.md`. Update this after every milestone, including the ones
that do not go well.

Status as of 2026-11-21: **plan approved, no driver code written yet.** The
protocol work that got us here is uncommitted in the working tree
(`docs/protocol/RE_NOTES.md`, `docs/WORK_LOG.md`, `tests/test_python_tools.py`,
`tools/re_probe/pcapng_usb_extract.py`), and `plan.md` and this file are new and
untracked — commit them before the next session, or this checkpoint is the first
thing to lose.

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

- [ ] **1. Evidence and baselines** — baselines are recorded above; still to do:
      move the captures out of `/tmp`, and cut small fixtures so the decoder
      tests do not depend on gigabyte files.
- [ ] **2. Reliable laser-mode session** — mode discovery, select with streams
      stopped, pattern actually on the sensor, clean shutdown from every exit
      path including unplug.
- [ ] **3. Data and timing model** — controlled scenes, which streams and
      metadata matter, lit/ambient exposure relation, record and replay.
- [ ] **4. Calibration for reconstruction** — resolve `z0 = 0` and the 98
      unreachable bytes of 4027, or define external calibration; validate
      against measured targets.
- [ ] **5. Laser depth offline** — first proof point: one correct Pika depth
      frame, with invalid observations rejected.
- [ ] **6. Native Pika sensor backend** — C++ sensor plus the Rust/Python frame
      contract, app still not advertising scanning.
- [ ] **7. Tracking** — measure whether existing registration holds on laser
      data before building the marker path.
- [ ] **8. App workflow** — device selection, states, controls, threading.
- [ ] **9. Fusion, meshing, saving, export.**
- [ ] **10. Qualification, then `2bc5:0c0b` into `DRIVABLE`.**

## Next action

Milestone 1: copy both captures to durable storage outside `/tmp`, then extract
fixtures — a handful of laser-mode frames, the decoded transaction list around
the mode-selection write at t+55.048, and the opcode-25 page map — into a
directory the tests can read.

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
- **Property 4027** declares 152 bytes and returns the same first 54 at every
  offset. Do not conclude the rest is zeros.

## Blockers

None. The open questions in `plan.md` ("What is not established") are work, not
blockers — they are answered by captures and experiments, not by waiting.

## Environment note

The `build-test-repair` skill is not installed here, so its workflow could not be
loaded; its discipline (increment, build, test, fix the cause) is applied by hand.
