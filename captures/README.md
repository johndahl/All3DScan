# Captures

Raw USB sessions from the bench, kept here so the analysis in
[`docs/protocol/RE_NOTES.md`](../docs/protocol/RE_NOTES.md) stays reproducible.

**These files are not in git.** `.gitignore` line 6 is `*.pcapng`, which matches
anywhere in the tree, so a capture dropped here is ignored by default and cannot
be committed by accident. They are also large. If the machine goes away, the
captures go with it — the small fixtures under `tests/fixtures/pika/` exist so
that the specific claims in the notes can still be tested without them.

The same rule covers the recordings this repo's own tools write here.
`pika_capture.py --out` and `pika_session.py --out` produce a directory of
`frames.raw` plus `manifest.json`, which is not a `.pcapng` and so was not
covered by that line; `captures/*/` is what keeps them out. Only this README is
in git.

## Recordings of the unit, not of the bus

`m2-acceptance/` holds what milestone 2's bench run left behind — `frames.raw`
of the infrared function plus a manifest naming the negotiated format, the
function's interface and role, and the exposure the run ran at. These are read
back by `tools/pika_replay.py`, which is the point of them: the milestone 2
session tool's output has to be workable offline by milestone 3's decoder.

```sh
python3 tools/pika_replay.py captures/m2-acceptance/warm-1
```

About 29 MB each. What the run said, and what the replay made of it, is written
up under "Milestone 2 acceptance" in `progress.md`, which is the durable record;
these directories are the evidence behind it and are expected to be regenerated
rather than kept.

## The milestone 4 depth sweep (`m4/`)

`m4/` is the distance sweep the depth fit was validated on, taken 2026-11-22
between 21:30 and 21:36 by `tools/pika_collect_distance.py`: four placements —
150, 200, 250 and 300 mm off the tape — each with a back-to-back repeat, and each
placement recorded twice, once with the projector lit and once dark beside it.
Sixteen directories of `frames.raw` + `manifest.json`, 39.3 MB of frames each
(37.5 MiB), 606 MB for the sweep; the `-control` ones are the dark pairs the
tracer subtracts, and every lit one also holds the `scene.json` the tracer wrote
over it at 22:05.

`collect.json` is the bench record of that run: the distances, the holdout
(250 mm) and the tolerance (10 mm) fixed **before** the sweep started, the preset
(`line-mode-0`) and exposure (1000), and one entry per placement with the
distance actually measured, the deviation from what was asked for, its role, and
the reason it was refused. Every placement measured within 0.00 mm of what was
asked for, and every one traced 7 lines — except one:

| Placement | Tape mm | Role | Status | Lines |
| --- | --- | --- | --- | --- |
| `flat-150mm` | 150.0 | train | done | 7 |
| `flat-150mm-r2` | 150.0 | train | **rejected** | 6 |
| `flat-200mm` | 200.0 | train | done | 7 |
| `flat-200mm-r2` | 200.0 | train | done | 7 |
| `flat-250mm` | 250.0 | holdout | done | 7 |
| `flat-250mm-r2` | 250.0 | holdout | done | 7 |
| `flat-300mm` | 300.0 | train | done | 7 |
| `flat-300mm-r2` | 300.0 | train | done | 7 |

`flat-150mm-r2` is refused, not quietly dropped: it traced six lines where every
other capture traced seven — an interior line gone at column ≈448. A traced
identity is a rank across the frame, so when one line drops out every line after
it moves up a number and `line-1` in that run is not `line-1` in the others; a fit
over the lot would average two different physical laser planes into one curve and
report no problem doing it. So the 150 mm placements are not in the fitted set,
and the fit's range is 200-300 mm. Whether the projector or the geometry caused
that dropout is still open, and these captures cannot answer it — that needs the
unit in hand.

Two numbers in this directory are not the same measurement, and reading one as
the other overstates the result:

- `collect.json`'s `fit` block is `pika_scene.py --fit`'s own summary, taken at
  the end of the sweep: status `validated`, worst held-out **point** 4.81 mm.
- `depth_calibration*.json` are `pika_depth.py`'s fits over the same captures:
  worst held-out **line median** 4.52 mm (4.5214 `flat-250mm`, 4.5098
  `flat-250mm-r2`), worst single reconstructed point 8.25 / 8.36 mm, 100% of
  points inside the 10 mm.

Both are inside the tolerance. Neither says anything about the millimetres
*across* the target, which have never been measured — that is the one reading
still outstanding, and `--lateral-span-mm` is what scores it.

**Distance reference plane.** Every distance in this sweep — and every depth the
calibration reports — is measured from the front surface of the lens, not from
the casing or the camera's optical centre. A spot-check on 2026-11-27 confirms
it: a flat wall held 180 mm off the lens face reconstructed at 182.3 mm median
across all seven lines (one plane, rms 0.18 mm), i.e. **+2.3 mm**, inside the
2.5 mm the holdout was scored to. Measure from any other plane and the
calibration reads that offset straight through, so a target believed to be at
250 mm but actually at 180 mm off the lens reads ~182 mm, not ~250 mm.

At 180 mm the target sits on the near edge of the calibration's supported range
(180–320 mm: the fitted 200–300 mm widened by `RANGE_SLACK`), so a large share
of traced positions land just below 180 mm and are rejected as `out-of-range`
(807 of 1081 here); only the central band reconstructs. That is the near-edge
limit, not a fault — the 150 mm placements that would have pushed the fitted
range down were refused (a line dropped out at column ≈448), so 200 mm is the
lowest fitted distance and 180 mm the lowest the fit will answer for.

`flat-250mm/depth/` is a reconstruction output, not evidence: `depth_report.json`,
`sparse_depth.csv` and `sparse_depth.ply` from one `pika_depth.py --reconstruct`
run against the calibration beside it.

## What is here

| File | Bytes | SHA-256 |
| --- | --- | --- |
| `pika-laser-startup.pcapng` | 1,046,560,840 | `046cd519746803ad0787b71af297564ceb4ed0757271cadb73eb95355ee4f279` |
| `pika-speckle-startup.pcapng` | 882,550,008 | `16dda01d1e3de9c32c0d484ea35be4698eb23b9a0094fa8aa63b41f269c58a36` |

Both are 120 s sessions of the same unit — Creality Pika `2bc5:0c0b`, bus 2
device 9 — captured 2026-11-21 with `usbmon` and Wireshark, the method recorded
in `docs/protocol/RE_NOTES.md`. One session is the vendor app selecting
"Laser Lines Scan", the other selecting "Speckle Scan"; the difference between
them is what most of the laser-mode findings rest on.

Check them with `sha256sum captures/*.pcapng` before trusting any analysis run
against them.

### The `m4/` artifacts

| File | Bytes | SHA-256 |
| --- | --- | --- |
| `m4/collect.json` | 8,018 | `f25e63ef0a2c421a27755a91b27b156e3b03997a88b5853d8aaf839b53ef7bbd` |
| `m4/depth_calibration.json` | 18,497 | `f62c3e4011a0399019b1ce02f04e9a28e97b6e34bb4984a0656e0309be826bc4` |
| `m4/depth_calibration_report.txt` | 5,263 | `150eff264026e3eedcfa9d5f9a6636a2dd770e032309dc5fab5f6440ba710fc2` |
| `m4/depth_calibration_geometry.json` | 25,403 | `6bdb67fb482352a998c1204a63fef36528f6f1abce30ca409513dbf05b38fdce` |
| `m4/depth_calibration_geometry_report.txt` | 8,371 | `dd5d7dffdeee65b8fba9e69445a8cfc97b1ae9b0d5f319c22e3273745c87810c` |
| `m4/depth_calibration_decoded.json` | 25,575 | `acdcb64c1bfa23902d3227e770a78493425a8af6311683e24cc0f9b3c3cf6ba7` |
| `m4/depth_calibration_decoded_report.txt` | 8,528 | `6b01bbe36860e28295564f153a3ee8ab21abdaddb407293caf887a5aef9791d1` |

`depth_calibration.json` is the artifact the notes in `progress.md` were written
against. It predates the tool's geometry blocks, so it carries no `fan` and no
per-line `plane`. `depth_calibration_geometry.json` is the same sweep refitted on
2026-11-23 by the current tool: same seven lines, same chosen orders, coefficients
apart by at most 1.3e-9 on values of order 4e4, the same 4.52 mm held-out answer —
plus the seven planes, the fan check, and the lateral prediction. The original is
kept unmodified so the older notes still point at something real.

`depth_calibration_decoded.json` is the whole eight-capture sweep, fitted on
2026-12-03 by the tool with position-based line identity decoding
(`decode_line_identities`). It includes `flat-150mm` and `flat-150mm-r2`, the
pair whose six-line/traced-seven disagreement made the old rank guard refuse the
sweep: the partial capture's lines are now matched onto the provisional lines by
position at their own known distance instead of by rank. Status `validated`,
worst held-out line median **4.36 mm** at both 250 mm placements (better than
the 4.52/4.54 mm of the six-capture identity-consistent subset, as expected from
adding 2849 samples at 150 mm to the near end of the range), 99.7% of both
held-out captures' points inside the 10 mm. Whether that fit is *allowed* to
exist rests on the decoding being right; the decoding is exercised by
`PikaDepthTests.test_a_sweep_whose_captures_lose_a_line_is_decoded_not_refused`
and the refusal of genuinely ambiguous sweeps by
`test_a_sweep_whose_full_captures_disagree_on_their_lines_is_refused`.

The intrinsics those files quote come from `calibration/20261121-222346/`, the
factory calibration read off the unit by `tools/pika_calibration.py`:
`manifest.json` sha256 `4c5f0bc88736eef48ab21ad224db7fd8956cd9288958afb8bbf2fb39e443bca2`,
and `prop_4027.bin`, the camera parameter, is 152 bytes whole.

Reproduce the fit from what is in this directory:

```sh
python3 tools/pika_depth.py --calibrate \
    captures/m4/flat-200mm captures/m4/flat-200mm-r2 \
    captures/m4/flat-300mm captures/m4/flat-300mm-r2 \
    captures/m4/flat-250mm captures/m4/flat-250mm-r2 \
    --holdout-mm 250 --max-error-mm 10 \
    --intrinsics calibration/20261121-222346/manifest.json \
    --write captures/m4/depth_calibration_geometry.json
```

Reproduce the decoded eight-capture fit (this is the run that writes
`depth_calibration_decoded.json`):

```sh
python3 tools/pika_depth.py --calibrate \
    captures/m4/flat-150mm captures/m4/flat-150mm-r2 \
    captures/m4/flat-200mm captures/m4/flat-200mm-r2 \
    captures/m4/flat-300mm captures/m4/flat-300mm-r2 \
    captures/m4/flat-250mm captures/m4/flat-250mm-r2 \
    --holdout-mm 250 --max-error-mm 10 \
    --intrinsics calibration/20261121-222346/manifest.json \
    --write captures/m4/depth_calibration_decoded.json
```

Without `--intrinsics` the depth still validates and `fan`/`lateral` come back
null, which is the honest answer: a pixel position has no angle and no
millimetres.

### The `m4/` recordings

Check them before trusting any fit run against them:
`sha256sum captures/m4/*/frames.raw captures/m4/*/scene.json`.

| Placement | `frames.raw` | `scene.json` |
| --- | --- | --- |
| `flat-150mm` | `ed73d4cdfb38583079a1f13277c704345a4aa1d748bd13ded6812fdf2edcc0e7` | `5f0049e57e4f2933c3877a19879cc941e22791ef1875bf4b51bfc664ee35884e` |
| `flat-150mm-r2` | `ac1e3b27bf6b3928632f0761da03b25a0454fe19ca2a661657216b285b94ad1f` | `d20465636611eb8ca870545756a711ed332f551015a19e9873319fcd2043b151` |
| `flat-200mm` | `f28722670d02c12f5f7e9cb4717cea367ee3c0472f5a4ba8287b0f3d6ed3246a` | `2f2dc9618255a65b20b3498eeccaacae7004f5f05c52c077dbf11f805ce7fba3` |
| `flat-200mm-r2` | `4719e90d9be838690b9cb86b7da2f68f5d7adfedf70ec0dd36e6519eb3cc9c53` | `80e207f104356b227fb131b46a475fbcef7d1b4683fd48463773620ef174f804` |
| `flat-250mm` | `230df0d55a135919c91c5aa573831023a127a63a81d24a65ab8ad17fa7e816f4` | `dfd46548445ab303021faf9138759e45f4bbeedd53a0f0bc5c222567f1c34b03` |
| `flat-250mm-r2` | `27e28229ea40454e661b10877a505f77c72565c4b685093557e49ac790c787e6` | `61be888d773f2e5d3947d4af06c934226354ad695eef68454b8c961c629748f0` |
| `flat-300mm` | `dd6510f3af3280ab4bd5638eb50f9049d4552af95a0355f682b6785f6a21cb96` | `9c60ac73ec95bd4e022d4703776528c4546002ef4e847318eea181085895e803` |
| `flat-300mm-r2` | `864e99f3db49c3e4a8943b56128d5e3dbf4d4cc8e47cfc9887291c8d4cbbaff4` | `9c3413ec12a5290545e823d5509e24b1649af71adec97bd8a879dc3f14c10eb3` |

The dark pairs beside them, same sweep, same order:

| Control | `frames.raw` |
| --- | --- |
| `flat-150mm-control` | `0f49394cc04252fa9e8b57d5aac1881d41b4ee05665a0930a3c9c5bb81ea335b` |
| `flat-150mm-r2-control` | `d4fafb46b6b92a3fd43314942cfcefbbfe7b0a6bcf5e8524f3b5259de513f404` |
| `flat-200mm-control` | `c0a393be0a1bf1253eea03915c529a7b236917b7535375b470d8b1e5c3473792` |
| `flat-200mm-r2-control` | `c0105d2e301a84cebbc9803a52bebae8f65244463bbffed085251a8967105e9c` |
| `flat-250mm-control` | `ee775f4522a75a6d70d894df608f28be9f1dd44bdbd35c01b4bd7715d1d4028f` |
| `flat-250mm-r2-control` | `00102214d4e56d0251cc98f717f027fb466df2c16526796a023d6e7b69ad14c7` |
| `flat-300mm-control` | `cc6442462fc087fd6a756f408536cdd87bf5091353ad2ebf87dc8f966a1bba20` |
| `flat-300mm-r2-control` | `df7547f8bb361f2e97bff08d829274ffa7d53ac8e4698dbcf5992d6f0ed8e6a9` |

## Reading them

```sh
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --summary
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --descriptors
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --protocol
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --timeline
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --streams
python3 tools/re_probe/pcapng_usb_extract.py captures/pika-laser-startup.pcapng --compare captures/pika-speckle-startup.pcapng
```

## Cutting a fixture out of them

`tools/re_probe/pika_fixture_extract.py` carves a small, still-valid pcapng out
of one of these captures — whole control URBs, selected by time window or by the
HP opcode and property they carry — and writes a manifest of what the result is
evidence for. Those fixtures are small enough to commit and are what
`tests/test_python_tools.py` reads, so the notes' claims survive the loss of this
directory.

```sh
python3 tools/re_probe/pika_fixture_extract.py captures/pika-laser-startup.pcapng --set
```

## `m5-lateral` - BENCH-01 first run, 2026-12-04 (partial, not scored)

New placement: A4 card on the table, rule read 200 mm from the unit
(1 mm graduations). Ran under `pika_capture.py` with the unit verified
clean before and after (`state: clean`, exposure 1000, Laser Lines Scan).
Full run log lives at BENCH-01 in `docs/PIKA_BENCH_PROTOCOL.md`.

| Directory | Frames | What it is |
|---|---|---|
| `flat-lit` | 32 | line-mode-0 at the new placement; all frames line-like, 7 lines traced |
| `flat-control` | 32 | all gates dark; max 18 - used as the subtraction control |
| `rule-check` | 32 | rule propped on the card; rule invisible in a laser-only scene (greys 16-18) |
| `rule-check-flood` | 16 | gate 6 ('flood') produces no light at all on this unit |
| `rule-check-fill` | 16 | gate 156 fill at exposure 1200: card + rule visible |
| `rule-check-fill3000` | 16 | same at exposure 3000, rule too low in frame |
| `rule-check-fill3000b` | 16 | rule raised; scale band rows ~530-590, inside the ±100-row window |
| `lines-rule-e1000` | 32 | lines (preset 0) + gate 156 fill together; 19 lit / 13 dark |
| `lithold-check` | 16 | lines held lit for a manual step (2026-12-03); max 255 on-sensor while the bench eye saw nothing |
| `gauge-lit` | 32 | 2026-12-04 retry with two white tape strips 52 mm apart: **tape is invisible in IR** (grey 16, same as card) - gauge failed, marker-line path next |
| `gauge-control` | 32 | dark control for the above |
| `ink-lit` / `ink-control` | 32 | two black marker lines 66 mm apart, exposure 1000: no dark band (nothing illuminates the card to shadow) |
| `ink-lit3000` | 16 | same at exposure 3000: card sits at 21.6, ink invisible |
| `ink-fill-lit` / `ink-fill-lit3000` | 16 | lines + gate-156 fill at 1200/3000: fill reads back on but the card stays ~20; no ink band |
| `ink-fill-only` | 16 | fill alone at 3000: card 20.2, max 28 - the fill is far weaker than yesterday's apparently similar capture; unexplained, recorded |

Not scored: the rule's graduations could not be read through the imaging
chain to the needed 0.5 mm (two comb estimators self-contradict; card
texture sits at tick frequency). The first amendment (white tape gauge) also
failed - white tape, white card and the sensor's IR view are all grey 16;
the gauge needs something that **absorbs** IR (black marker ink), not
something bright. `flat-lit` + `flat-control` remain valid raw material for
a re-score without re-capturing the span itself.

## `bench03-dropout/` - the BENCH-03 line-presence matrix at 150 mm (2026-12-03)

Six cells, each a lit capture plus its closed-gate control, driven by
`tools/pika_bench.py bench03`; the session directory holds `bench.json`
(the record: audits, answers, per-cell line counts) and
`bench_results.md` (the rendered sheet), and `cellX-traced.png/` holds
the traced overlay for each cell. Verdict and mechanism notes live in
the protocol's BENCH-03 run log; the headline for anyone re-reading
raw frames: **7/7 lines in every cell**, and the structural finding is
under the headline: **the projector alternates two line groups
between frames** - group L, seven lines at columns 181-704, and
group R, five at 782-1126, each frame showing one group clipped at
240 (exposure 1000). Frame means mix the phases and show twelve
lines; no single frame ever does. The m4 captures show group L only,
alternating with fully dark frames, at 60-100 levels unclipped -
same byte-identical request. Faint optical ghosts sit between lines
(+5 to +25 at exposure 1000, +14 to +46 at 2000; column 1005 tracked
in `cellB-lit` as an eighth line). Both sessions' target was a wall
filling the view, per the operator. See the protocol's BENCH-03 run
log for what that does and does not establish.

## `m5-sweep/` - the BENCH-02 distance sweep taken by the tool (2026-12-03)

`tools/pika_collect_distance.py` walked 150/175/200/250/300 mm with one
repeat each, 250 mm held out, 10 mm tolerance fixed before the run.
Exposure **300**, not the written 1000: e1000 was refused at 150 mm with
4.476% of the frame at the clip (m4's same placement had clipped ~0 -
the BENCH-03 brightness change again). Every placement: 7 tracks, 15-16
observations, control correlation <= 0.027, identical read-backs.
**The tape readings were keyed as the requested placements, not read**
(operator-confirmed), so absolute claims are off the requested numbers;
the repeatability and residual claims are unaffected. Verdict
`validated`: holdout worst **1.2 mm**, repeatability widest **0.2 mm**.
Full record: BENCH-02 run log in `docs/PIKA_BENCH_PROTOCOL.md`.

| Artifact | Bytes | sha256 |
|---|---|---|
| `m5-sweep/collect.json` | 9,790 | `fd16dd453ee44f35355032b6e76faf75c8bdac8fff0cc2391e8b9a1dda1edf82` |
| `m5-sweep/fit_report.txt` | 11,760 | `cdc307ceca8e4ab40cc550eb9439713576561ec8bf0938e4240a7b0f3abfa775` |

Ten lit recordings (`flat-<d>mm`, `-r2` repeats) and their ten closed-gate
controls (`flat-<d>mm-control`), 32 frames each, plus a `scene.json` in
each lit directory. No `depth_calibration` artifact was written from this
sweep - its distances carry the keyed-tape caveat.

## `step5-ball/` - BENCH-07 first sphere capture (2026-12-04)

A 40 mm ping-pong ball, nearest point 175 mm (taped), against the room
wall at ~330 mm. Exposure 300, unit clean before and after. Two
recordings, 32 frames each: `ball-lit` (line-mode-0) and `ball-control`
(closed gates). Scored by `tools/pika_shape_test.py --analyze`.

The scene JSONs are regenerated by the driver, not stored. The scoring
used a scratch working model built from the matching-exposure sweep
(`pika_depth.py --calibrate` over the ten `m5-sweep` recordings,
`--intrinsics calibration/20261121-222346/manifest.json`) - deliberately
not promoted here, since the sweep's distances are keyed, not read.
Verdict and stage-by-stage record: BENCH-07 run log in
`docs/PIKA_BENCH_PROTOCOL.md`. The ball is lit in the frames (4 arcs)
and never reconstructed - the fan-phase filter drops the arcs and both
tracers stop at the silhouette.

**Added 2026-12-05 (step 10).** `depth_calibration_m5curves.json` -
the curves-tracer calibration over `m5-sweep` flat-150/200/300mm and
their -r2 repeats (exposure 300, no holdout, fitted 150-300 mm,
supported 120-330 mm), rebuilt reproducibly with
`pika_depth.py --calibrate <six captures> --tracer curves --intrinsics
resources/pika_stereo_store.json --write ...` (the store's ir_left
node gives the reconstruction its XYZ; store vs 4027 cx differs by
128 px and neither is laterally audited - recorded in
`load_intrinsics`). With it, `ball-lit` reconstructs in both implementations:
11/11 tracks, ~1000 points, wall at 328-330 and nearer surfaces at
165-207 mm sharing line identities (`scratchpad/step10_replay.py`,
pinned by `MultiSurfaceReconstructParityTests`). The distances are
still keyed, not tape-read, so the depth scale keeps the BENCH-02
caveat; the artifact exists to pin decoding behaviour, not to
advertise millimetres.

## `bench08/` - BENCH-08 part 1: two projector line-sets (2026-12-04)

Wall filling the view, typed distances (not tape readings - flagged in
the protocol). Four 32-frame recordings at exposure default:

- `stereo-200/` - slot 3340 = line-set A' [247..771], slot 3084 = B'
  [525..1058], separation +287 px, slot-bound 16/16.
- `stereo-200-covered/` - right-from-behind window covered (finger,
  unsteady): 3340 black 12/16 (max 18 = dark scene), its 4 lit frames
  carry B' columns; 3084 lit throughout.
- `stereo-400/` - sets A [360..899] and B [386..924], ~+29 px apart,
  beating across slots (period 4); cross-slot neighbours at 0 px.
- `stereo-400-covered-left/` - left window steady: 3084 black 16/16,
  3340 lit 16/16 with set A only.
- `finger-front-left/` - finger 1-2 cm in front of the left window:
  B-phase frames fall to lines [834,924], A untouched, both slot
  streams - a shadow on B's emitter path, not a camera event.
- `finger-front-middle/` - finger 1-2 cm over the middle window: all
  lines of both sets gone from all 32 frames; frames identical to the
  dark scene (which, note, an unlit wall also is - this capture does
  not by itself locate a camera).

The A/B separation (426 -> 287 -> 29 px at 150/200/400 mm) was read
that night as projector pattern geometry ("not camera disparity") -
that intermediate reading was superseded within the same night by the
vendor manual's two-camera architecture: the numbers ARE stereo
disparity of one DOE pattern. Analysis and withdrawn claims in
`progress.md` 2026-12-04 (evening, and the later sections) and
`docs/PIKA_BENCH_PROTOCOL.md` BENCH-08 run log. Cell A's (-426.5 px)
and the ball scene's (+385 px arc pairing) measurements point at the
same A/B structure; as stereo they are now usable, with the pairing
rules pinned in `progress.md` 2026-12-05 (ghost-tolerant rank
pairing, content-cluster gross lag - rank or blind-correlation pairing
aliases by one 88 px pitch).

Hardware reading from the same session, CORRECTED the same night by
the vendor manual (3D Camera x2 + one DOE projector + RGB camera):
the side windows are the two 3D cameras' lenses - the stream that
blacks under a side cover is the camera behind it - and the middle is
the projector aperture (covering it visibly kills every line on the
wall). The A/B line sets are one DOE pattern seen from the two
cameras: disparity, not two beams. Exact baseline/convergence still
an open fit (store's 67.78 mm unconfirmed).

**Closed 2026-12-05, in one stated convention (viewpoint: as seen
from BEHIND the scanner, matching the GUI panes).** The fresh store
dump plus a full disparity-field fit of `stereo-200`, `stereo-400` and
`bench03-dropout/cellA-lit` (wall plane free, camera model fixed to
the store's numbers, `scratchpad/stereo_field_fit.py`) settles:
**tag 3084 = the store's IR_L = the window on the scanner's left
= the right-hand window when FACING the device; tag 3340 = IR_R.**
rms 0.75/0.72/1.29 px at 200/400/150 mm, fitted wall depth 203.0 /
402.0 / 161.5 mm against tape 200/400 and typed 150; the swapped
assignment gives 51-135 px rms. The store's baseline (67.836 mm fresh
dump, 67.78 as November recorded) and yaw +8.35 deg are confirmed, not
fitted. One measured caveat: at 400 mm the tag stops tracking the
camera (both content sets appear under both tags, 12/4 and 4/12;
14/2 at 200 mm, 16/0 at 150 mm - coupling loosens with distance, no
cliff) - tag-keyed identity is short-range only. The parameters live
in `resources/pika_stereo_store.json` and are consumed by
`engine_rust/src/pika_stereo.rs`.

## `bench10-walk/` - BENCH-10 honest-distance walk (2026-12-05, validated)

Ten flat-wall captures at tape-read distances 150/200/250/300/350 mm
plus -r2 repeats, exposure 300, taken by
`tools/pika_collect_distance.py`. Every typed reading equalled the
requested placement (keyed-input caveat from BENCH-02 cannot be
excluded from disk; between-capture numbers are immune).

Artifact: `depth_calibration_bench10_percam.json`, sha256
`e75a1ca3624068b17a269c2db205f5f088cf7af087ddd822bd2704f801cee751`,
built with `tools/pika_depth.py --calibrate captures/bench10-walk/flat-* --per-camera --tracer curves --min-signal 12 --holdout-mm 250 --write captures/bench10-walk/depth_calibration_bench10_percam.json`.

Both cameras scored: holdout rms 2.30-2.62 mm at 250 mm, fitted
150-350 / answering 110-390, seven lines named per camera,
`refused_lines` empty, consistent -2 to -3 mm short bias at the
holdout (the reference-plane question, open). This is the artifact
the shaped scenes need: the ball capture that refused on an unnamed
line now reconstructs 8/8 by position.

## `bench07-rerun*/` - BENCH-07 shaped-target attempts (2026-12-05/06)

Four tape-typed attempts at the 40 mm matte-ball gate with the BENCH-10
per-camera artifact; scorer `tools/pika_shape_test.py`, gates fixed before any
reading (>=30 inliers within 0.5 mm, radius within max(1.5 mm, 10%), front
pole within 10 mm of tape). None confirmed the sphere on the first pass;
`bench07-rerun-4` was re-scored and confirmed the same day, after the late
2026-12-06 matcher change (tape prior + depth-parameterised walk for taped
scenes - see its bullet and `progress.md`).

- `bench07-rerun/`: ball at ~275 mm (distances never taped). Arcs decode as
  coherent 268-308 mm clusters - the control observation showing the row-curve
  decode CAN place a wrapped ball at that range.
- `bench07-rerun-2` (front tape 240): ball never lit/wrapped; scene failure.
- `bench07-rerun-3` (front tape ~240): wrap at rows 686-959, below the
  artifact's along-support (~657); extrapolated ramp, not scoreable.
- `bench07-rerun-4` (front tape 180, ruler-checked; wall at ~238): good scene,
  11 tracks, bright wrap - but both artifacts put the nearest surface at
  237-240 (wall) and the ball's arc at 239-287, *behind* the occluding wall;
  nothing at 180. The decode fails at close range with a wrapped ball; see the
  2026-12-06 section of `progress.md`. Re-scored after the late 2026-12-06
  matcher change (tape prior + depth-parameterised walk for taped scenes):
  **VERDICT sphere ok** - 332 inliers within 0.5 mm, R 19.65 vs 20.0 fitted,
  front pole 172.5 vs taped 180. Taped scenes decode at close range now; the
  no-tape identity of a wrapped ball stays under-determined.

`bench07-rerun-4/ball-lit/frames.raw` sha256 starts `3ecc3cef4994eb0a`;
`bench07-rerun-3/ball-lit/frames.raw` starts `cb0132f3ae21ea65`.
