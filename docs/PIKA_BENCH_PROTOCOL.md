# Pika bench protocol

Every measurement this project has not made yet is a measurement a person has to
go and take with a rule, a clamp and a card. This file is how those measurements
are set up before anyone stands at the bench: what to put where, in what order,
what to write down, and what the answer has to look like before it counts.

It exists because a bench session without a written protocol produces a number
and nothing else, and a number with no reference plane, no instrument
resolution, no capture it belongs to and no criterion fixed in advance cannot be
checked by anyone who was not standing there - including the person who took it,
a week later.

The results go in `docs/PIKA_BENCH_RESULTS_TEMPLATE.md`. Copy that file per
session; do not write readings into this one.

## Rules that apply to every experiment here

1. **Nothing is measured before its section has been read end to end**, including
   the decision criteria. A criterion looked at after the reading is not a
   criterion.
2. **Raw readings are recorded as read**, with the instrument and its resolution.
   A steel rule read between two marks is written as `88.4`, not as `88.30`
   because that is what the calibration predicted.
3. **The reference plane is the one the rig already uses.** `pika_collect_distance.py`
   says it in its own checklist: "the rig measures from one reference plane every
   time". Every distance in `captures/m4` is that plane to the card. A lateral
   reading taken at a distance measured from somewhere else is a different
   experiment and has to be labelled as one.
4. **Failed and ambiguous attempts are recorded too.** A reading thrown out
   because a line was faint is evidence about the rig; a reading silently
   discarded is a reading that never happened.
5. **Tolerances are not loosened to make a result pass.** They are written in the
   tools before the numbers are seen (`LATERAL_TOLERANCE_FRACTION = 0.02` in
   `tools/pika_depth.py`, `ACCEPT_FRACTION = 0.9`, `--max-error-mm 10` for the
   sweep). A disagreement is a finding, and the finding is what gets written up.
6. **Existing artifacts are never overwritten.** Every new run writes to a new
   directory. `captures/m4/` and `captures/m4/depth_calibration_geometry.json`
   are the record the notes are written against; they stay byte-identical.
7. **The unit is audited before it is driven** (`tools/pika_state.py`). A gate
   left lit by an earlier run sits in both the control and the lit capture, and
   the subtraction then removes the projector along with the scene.

## How to run one experiment

| Step | What happens |
| --- | --- |
| 1 | Read the experiment's section. Note the equipment and the criterion. |
| 2 | Copy the results template to `docs/results/<date>-<experiment>.md`. |
| 3 | Audit the unit, set up the rig, fill in the setup fields before capturing. |
| 4 | Work the numbered procedure. Record each raw reading as it is taken. |
| 5 | Run the listed commands, writing to a **new** output directory. |
| 6 | Record the exit code and the report lines verbatim. |
| 7 | Apply the criterion. Pass, fail, or inconclusive - and say which. |
| 8 | Leave the unit dark, in the mode it was found in, and note that you did. |

---

## BENCH-01 - lateral scale at one distance

**Status: DROPPED 2026-12-04 by the bench operator after one partial run
and three failed gauges (steel rule unreadable through the imaging chain,
white/green tape invisible in IR, marker ink confounded by card-tilt
shadows). Do not re-run unless a flush-to-card gauge goes on the rig; the
lateral-scale caveat in `plan.md` stays open either way. The run log at the
end of this section is kept as evidence of what was measured before the
stop.**

### Purpose

The depth sweep answers one question and cannot answer a second. Scaling `fx`
and `fy` scales every lateral coordinate and leaves every depth exactly as it
was, so no target distance measured along the viewing direction can test the
lateral scale at all. The calibration says this about itself, in the caveat
carried inside `captures/m4/depth_calibration_geometry.json`.

What does settle it is a rule laid across the card. The fitted laser planes say
where their lines land on a target at a known depth, in millimetres, and that
prediction goes as `1/f` - so a span measured wider than predicted means the
focal length behind it is that much too large, and the disagreement *is* the
focal length's error.

**What a pass settles:** the scale along the one axis the span was measured
across, at the one depth it was measured at, and the `fx` the XYZ output is
carried by.

**What a pass does not settle:** the other image axis (`fy`), the skew between
the axes, and how the scale behaves away from the depth it was measured at. The
report says so in those words; do not summarise a pass as "the calibration is
right".

### The quantity being measured, exactly

From `captures/m4/depth_calibration_geometry.json`, refitted 2026-11-23:

- the lines run **vertical**, so the separation is along the card's horizontal
  direction and the focal length in play is `fx`;
- intrinsics: `cx = 518.157`, `cy = 487.488`, `fx = fy = 1497.512`, frame
  1280x960, from `calibration/20261121-222346/manifest.json`;
- the span is evaluated **where the lines cross the principal row, `cy`** - the
  height at which the optical axis meets the card - and it is the widest
  separation between any two lines, which for this fit is `line-0` to `line-6`.

Predicted positions at 250 mm, in millimetres from the optical axis:

| Line | Position (mm) | Gap to next (mm) |
| --- | --- | --- |
| line-0 | -36.540 | 14.847 |
| line-1 | -21.693 | 14.552 |
| line-2 | -7.141 | 14.439 |
| line-3 | +7.298 | 14.493 |
| line-4 | +21.791 | 14.758 |
| line-5 | +36.549 | 15.210 |
| line-6 | +51.759 | - |

**Predicted span, line-0 to line-6 at 250 mm: 88.299 mm.**
The 2% band is **86.533 to 90.065 mm**.

The gap pattern is what identifies the lines on the card. The smallest gap
(14.44 mm) sits between the two central lines, `line-2` and `line-3`; the
largest (15.21 mm) is the last one before the `line-6` end. The pattern is not
symmetric, so reading it left to right and matching it against the table says
which physical line is `line-0` without trusting the projector's numbering. The
optical axis itself falls between `line-2` and `line-3`, 7.14 mm from one and
7.30 mm from the other.

### The height the span has to be read at

The span is **not** the same number at every height on the card. The lines fan
out, so the outer-line separation at 250 mm changes with the row it is read at:

| Read at row | Predicted span (mm) | Off the principal row by |
| --- | --- | --- |
| 159 (top of traced region) | 90.910 | +2.611 |
| 350 | 88.858 | +0.559 |
| **487.49 (principal row)** | **88.299** | 0 |
| 600 | 88.489 | +0.190 |
| 956 (bottom of traced region) | 92.248 | +3.949 |

At 250 mm one pixel row is 0.16694 mm of card height, and the traced lines cover
rows 131-959 - about 138 mm of card. The principal row sits 59.5 mm below the
top of that region and 78.7 mm above the bottom.

So: **read the span within about 100 rows (17 mm of card height) of the
principal height.** Inside that window the predicted span moves by less than
0.6 mm, well inside the 1.77 mm band. Read at the ends of the lines instead and
the height alone moves the expectation by 2.6-3.9 mm - outside the band, and a
failure that would be the protocol's fault rather than the scanner's.

### Equipment

- The bench rig: unit clamped, target clamped, the reference plane the sweep
  already used.
- A flat matte card, square to the unit - the same card as `captures/m4` if it
  is still clamped where it was.
- A steel rule with 0.5 mm graduations. The tolerance was set on the assumption
  of a rule reading to about half a millimetre across a span of eighty-odd;
  anything coarser has to be said so in the record.
- Fine marker (pencil), matte tape for the height marker.
- A unit on the bus: `2bc5:0c0b`, last seen bus 002 device 011 at port `2-1`.

### Preconditions

Record each of these before capturing anything. Any "no" stops the run.

| # | Check | How |
| --- | --- | --- |
| P1 | Unit is dark, every gate at 0 | `python3 tools/pika_state.py` |
| P2 | Unit is in `Laser Lines Scan` | same audit |
| P3 | Card is clamped, square, unobstructed | eye, and the ambient frame |
| P4 | All seven lines visible on the card | eye, then the capture |
| P5 | Card distance read from the rig's reference plane | steel rule |
| P6 | Nothing but the card has moved since `captures/m4` | the clamp and the unit's feet |

If P6 cannot be answered, the card distance is a new placement and BENCH-02's
capture procedure is what supplies it - do not borrow `captures/m4`'s distance.

### Procedure

Work top to bottom. Record as you go; do not remember.

1. Audit the unit: `python3 tools/pika_state.py`. Note the gates and exposure.
2. Read the card distance off the rig's reference plane. Write it down as read.
   This is the number the span will be scored at - not 250, unless the rule says
   250.
3. Capture a lit run and its control at that placement, same exposure as the
   sweep (1000), preset `line-mode-0`, into a **new** directory:

   ```sh
   python3 tools/pika_session.py --mode laser --capture 32 --skip 10 --fps 30 \
       --lit line-mode-0 --exposure 1000 --out captures/m5-lateral/flat-lit
   python3 tools/pika_session.py --mode laser --capture 32 --skip 10 --fps 30 \
       --lit off --exposure 1000 --out captures/m5-lateral/flat-control
   ```

   `--lit off` is the same control the collector takes: gates shut, exposure
   left where the lit run left it, so the subtraction removes the projector and
   nothing else. Each session puts the gates back to dark on the way out.
4. Measure the scene against that control, and see the lines numbered:

   ```sh
   python3 tools/pika_scene.py captures/m5-lateral/flat-lit \
       --control captures/m5-lateral/flat-control \
       --distance-mm <MEASURED_DISTANCE> --label flat-lateral \
       --write --json
   python3 tools/pika_look.py captures/m5-lateral/flat-lit \
       --control captures/m5-lateral/flat-control --trace
   ```

   `lines-traced.png` is at pixel scale and numbers the lines. If fewer than
   seven are traced, stop and run BENCH-03 - a span across six lines is not the
   span the prediction makes, and a dropped line renumbers every line after it.
5. Mark the height. Open `ambient.png` in a viewer that reports pixel
   coordinates, find row 487, and put a thin strip of matte tape across the card
   where that row crosses it. Recapture step 3 and check the tape edge is within
   100 rows of 487; move it if it is not. Then draw a fine pencil line on the
   card at the tape edge.
6. Read the span. With the rule square to the card, read the distance between
   the **centre** of the outermost line at each end, along the marked height.
   Line centres, not edges: the lines have width, and edge-to-edge is a
   different number.
7. Take **three** readings without moving anything - reposition the rule between
   them, not the rig. Record all three and their spread.
8. Take one reading about 50 mm above the mark and one about 50 mm below,
   without moving the card. These are the squareness check, not the result.
9. Measure the six neighbour gaps along the marked height. Match the pattern
   against the table above and write down which physical line is `line-0`. If
   the pattern does not match, the reading is inconclusive - see below.
10. Score it, writing a **new** artifact. The new capture is *not* added as a
    source - `--calibrate` refuses any hand-labelled distance (the same
    inconsistency BENCH-02 warns about); it enters as the two scalars only:

    ```sh
    python3 tools/pika_depth.py --calibrate \
        captures/m4/flat-200mm captures/m4/flat-200mm-r2 \
        captures/m4/flat-300mm captures/m4/flat-300mm-r2 \
        captures/m4/flat-250mm captures/m4/flat-250mm-r2 \
        --holdout-mm 250 --max-error-mm 10 \
        --intrinsics calibration/20261121-222346/manifest.json \
        --lateral-span-mm <MEASURED_SPAN> \
        --lateral-distance-mm <MEASURED_DISTANCE> \
        --write captures/m5-lateral/depth_calibration_geometry.json
    ```

    The scoring only happens on a `--calibrate` run: reconstruction never scores
    a span. That is why this step refits the sweep rather than reading the
    existing artifact, and why the output path is new.
11. Record the exit code and the `lateral` / `lateral_scale` lines of the report
    verbatim.

### Decision, fixed before the reading

| Exit | `lateral_scale.status` | Meaning | What to do |
| --- | --- | --- | --- |
| 0 | `consistent` | span within 2% of prediction | lateral scale confirmed for that axis at that depth; the XYZ caveat is answered for this calibration |
| 3 | `inconsistent` | span outside 2% | the focal length is wrong by the reported fraction; `implied_focal` is the correction |
| 3 | - | depth did not validate | the sweep, not the span, is the problem |
| 1 | - | input refused | read the `REFUSED` line; usually a missing `--intrinsics` |
| 2 | - | nothing fitted | the captures are the problem |

A `--lateral-span-mm` that cannot be scored is a hard failure, not a warning:
the tool refuses rather than writing out a calibration with a span attached to
nothing.

**The measurement's own resolution is part of the answer.** The band is 1.77 mm
wide and a steel rule reads to about 0.5 mm, so a pass is a pass at roughly half
a percent of instrument noise plus whatever the three-reading spread shows. If
that spread exceeds 1 mm the result is **inconclusive until the spread is
explained** - rule, card squareness, or line-centre judgement - and not a pass
just because the tool exited 0.

### If it fails

- **Wide of the band, readings repeatable:** the focal length is wrong. Record
  `implied_focal` against `intrinsics_focal` and stop. Do not re-tape and
  re-read until the arithmetic has been written down.
- **Wide of the band, readings not repeatable:** the measurement, not the
  scanner. Record the spread, the line widths and whether the card was square
  (step 8), and re-run only once the cause has a name.
- **Gap pattern does not match:** the lines being measured are not the lines the
  fit traced. Check for a dropped or merged line before touching the rule again.
- **Reading taken far from the principal height:** it is recorded as a
  squareness observation, and the height-marked reading is taken again.

### Leaving the unit

Confirm with `python3 tools/pika_state.py` and record the gates, the exposure
and the mode in the results sheet. The unit goes back dark, in the mode it was
found in.

### Run log - 2026-12-04, partial, not scored

Rig: A4 card on the table at a **new** placement, rule read **200 mm** from
the unit (1 mm graduations). Captures under `captures/m5-lateral/`: the
official pair `flat-lit` (32 frames, all line-like) + `flat-control`, plus
rule-visualisation attempts (`rule-check*`) and a combined lines+fill capture
(`lines-rule-e1000`). Unit left clean: all gates 0, exposure 1000, mode
Laser Lines Scan.

What the capture answered, independently of any rule reading:

- **All 7 lines present** at the new placement; traced by the scene tool,
  rows ~0-950, no problems.
- **The gap fingerprint matched before any rule touched the rig**: observed
  neighbour pixel gaps at row 487, [89.7, 87.3, 86.4, 87.2, 89.0, 91.0] - smallest in the
  middle, largest before `line-6` - exactly the fit's predicted pattern, so
  `line-0` is the leftmost line and the identity decode held in a new pose.
- **Scale-free span**: observed outer-line pixel span at the principal row
  (487) =
  **530.7 px**, against **522-524 px predicted at any distance** (the pattern
  span barely depends on depth). Observed separations are **~1.4% wider than
  the fit predicts**, stable across rows. Within the 2% decision band, but
  the offset is systematic, not noise.
- **Triangulation of the same capture puts the card at z = 193 mm on-axis**
  (plane fit rms 0.79 mm; card flat, tilted ~5° about y and ~10° about x),
  while the rule read 200 mm to the front face. A front-face-to-camera-plane
  offset of ~7 mm would reconcile them; no measurement pins that offset yet.
  Whatever it is, the m4 anchors were taken the same way, so it is common
  mode inside the calibration - but it is now on the record as unresolved.

Why the run was **not scored**: the steel rule cannot be read through the
imaging chain at the required precision. Two independent comb estimators
contradict each other - 1 mm ticks land at 7.2-7.5 px in some bands, 10 mm
numbered marks land at 83-87 px in others; a real rule requires ratio exactly
10 and the estimates give 11.1-11.5. The card's own ~7 px texture and rule
speculars live at the same frequency as the ticks, and the rule is visible
only under fill light because the laser-only scene sits at grey 16-18. The
decision band (±0.7 mm) is finer than the reading device delivers.

**Amended completion path (replaces manual rule reading for this bench):**
the gauge must be something that **absorbs** IR, not something bright - a
2026-12-04 retry with two white tape strips 52 mm apart showed the tape is
exactly as IR-bright as the card (grey 16 both, `gauge-lit`: invisible edge,
noise-only detection). Instead draw **two vertical black marker lines**
(fine Sharpie, gone over 2-3 times so the ink saturates - carbon ink
absorbs IR), **52.0 mm edge to edge** (set with the rule: ±0.5 mm over
52 mm is under 1%, inside the band), ~100 mm long, crossing the card's
mid-height. Ink bands read as strong dark steps in ordinary laser frames
and their edges measure to well under a pixel; the laser lines visibly
terminate at the ink, which double-checks the gauge position. Then score:
measured outer-line span mm = span_px / (ink_gap_px/66.0), against the fit
prediction at the measured distance, `--lateral-span-mm/--lateral-distance-mm`
as above.

**The marker path met a confound (2026-12-04, `ink-*` captures):** a thin
vertical ink line is a flat feature on a card that sits ~10° tilted back, and
the only fill on this unit is a low side-mounted LED - the card's own shadow
can fall exactly on the ink strips, so a dark band there measures geometry,
not ink IR opacity, and is not trustworthy. The unconfounded form of the same
gauge: a **flat rigid strip ~66 mm wide pressed flush to the card face**
(its edges then live in the measured plane, no shadow question, and the
capture needs no fill at all). The outer-line span (530.7 px at row 487) is
already measured and stands regardless of which gauge finally works - only
the px/mm scale is still owed.

Device notes from the run (worth knowing, all observed on this unit):
gate 6 ('flood' preset) produces **no light at all** - gate 156 is the weak
white fill; the line laser at gate 3 is essentially invisible to the eye on
this unit (a capture showed the lines saturated at 255 while the bench eye
saw nothing), so illumination state must be checked with the sensor, not the
eye; `pika_session` restores gates on exit, so long manual steps need a
hold-then-clear helper rather than an in-session pause (see
`scratchpad/lit_hold.py`, `scratchpad/lit_off.py`, scratchpad, ephemeral).

---

## BENCH-02 - the distance sweep taken by the tool

**Status: run 2026-12-03, verdict `validated` - with one recorded departure
from the procedure that narrows what the absolute numbers mean (see run
log).**

### Purpose

`captures/m4` was assembled by hand: the distances were re-measured from frames
already on disk. `tools/pika_collect_distance.py` walks the sweep instead, asks
for each distance off the tape before it captures, and records what was asked
for beside what was measured. That is the half of milestone 4 the bench has not
done, and it is what puts an error bar on the sweep rather than leaving the
holdout error as one draw.

### Equipment

The same rig and rule as BENCH-01. The tool's own checklist is printed before
the first placement and is not optional:

- the target is a flat matte card, clamped to the rig, square to the unit;
- the rig measures from one reference plane every time, and the tape reads
  millimetres to at least half a millimetre;
- nothing else moves between placements: not the unit, not the lamp, not the
  clamp - only the target's distance.

### Procedure

1. See the placements without opening the unit:

   ```sh
   python3 tools/pika_collect_distance.py --session captures/m5-sweep --plan-only
   ```

2. See the commands each placement will run:

   ```sh
   python3 tools/pika_collect_distance.py --session captures/m5-sweep --dry-run
   ```

3. Run it, into a **new** session directory. Defaults are the placements the
   plan asks for - 150, 175, 200, 250, 300 mm, 250 held out, 10 mm tolerance
   fixed before the sweep, one repeat per placement:

   ```sh
   python3 tools/pika_collect_distance.py --session captures/m5-sweep
   ```

4. Answer each tape prompt with the reading, not the requested number. The tool
   asks again if the reading sits more than 15 mm from the placement
   (`--tape-tolerance-mm`); when it does, move the target to the placement
   rather than talking your way past the check.
5. For a repeat, do not unclamp, re-aim or re-tape anything. The gap between a
   placement and its repeat is the error bar every distance in the sweep
   inherits.
6. If the run is interrupted, start the same command again: every finished
   placement is in `<session>/collect.json` and is not captured again unless
   `--overwrite` is typed deliberately.
7. Record the exit code and the summary line for each placement.

### Decision

| Exit | Meaning |
| --- | --- |
| 0 | every placement captured and the fit came back `validated` |
| 1 | a capture or measurement failed, or the sweep was stopped partway |
| 2 | no unit to ask, or the arguments are not a sweep |
| 3 | the sweep is complete and the fit was not validated |

The fit refuses a sweep in which a line drops out at any placement: a traced
identity is a rank across the frame, so when one line goes every line after it
moves up a number. That is exactly how `flat-150mm-r2` was rejected on
2026-11-22 and it is why BENCH-03 exists. If the sweep is refused for that
reason, run BENCH-03 and come back - do not drop the placement that failed.

### What to record

Per placement: requested mm, measured mm, deviation, tracks traced,
observations, pattern mean, control mean, control correlation, and the
illumination read-back. The tool compares each run's read-back against the first
placement's, and a sweep whose runs sit at different settings is a sweep the fit
refuses.

### Run log - 2026-12-03, validated (`captures/m5-sweep`)

Operator: john. Driver: `tools/pika_collect_distance.py`, walked end to end by
the tool - every control, every lit run, and every measurement came from its
own subprocess calls, and all read-backs were identical (header and per-run
read-back record exposure 2026 = 300, gate 3 = 1, everything else 0).

**Exposure deviation, forced by the clip rule.** The first attempt at
`flat-150mm` ran at the written exposure (1000) and the tool refused it:
**4.476% of the frame at the clip** (55,005 of 1,228,800 px) against the 0.5%
cap. This is the BENCH-03 brightness change showing up in a new place: m4's
`flat-150mm` at exposure 1000 had **0** clipped pixels and its repeat 16, today
the same placement had 55,005. Probes at 150 mm (8 frames, outside the session
directory, deleted after): e700 -> 0.218%, e500 -> 0.041%, e350 -> 0.006%, all
line-like with 7 tracks. The operator set **exposure 300 deliberately** for the
whole sweep; it cleared the clip everywhere and carried every placement up to
300 mm with 7 clean tracks.

**Tape deviation, recorded against the procedure.** The procedure says to type
the reading, not the requested number. The operator keyed the requested
placement for all ten readings instead, so every `measured_mm` in `collect.json`
transcribes the request and the 15 mm drift check never had anything to catch.
What that does and does not touch:

- **Untouched (arithmetic between captures):** the repeatability bars, the
  per-line inverse-fit residuals, the correlation and clip checks, the shape of
  each line's column-vs-distance curve, and the fact that the fit was validated
  on points it had not seen.
- **Narrowed (every absolute claim):** "worst 1.2 mm off the tape" means **off
  the requested placement**. Any real offset between the rig's reference plane
  and the card face - the ~7 mm ambiguity BENCH-01 walked into and never
  resolved - rides inside that number unnoticed, and a target sitting at 148 mm
  while keyed 150 would not have been caught.

Per-placement record (all 10): **7 tracks traced, 15-16 paired observations,
closed-gate correlation 0.013-0.027, no problems, deviations 0.00 by the
keying above.** The 150 mm placement traced 7/7 in both captures: the BENCH-03
defect did not reappear in this sweep at any placement.

Fit, run through the tool and re-run afterwards onto disk
(`captures/m5-sweep/fit_report.txt`, exit 0, sha256 `cdc307ce...`):

- inverse fit per line `column = a + b/d`, per-line max residual **0.30-1.4
  columns** (the direct linear fit is 14.7-15.4 - the hyperbola is the right
  model, as ever);
- held-out 250 mm recovered **249.4-249.6 mm** from the columns: 14 of 14
  held-out points came back as distances, **worst 1.2 mm** - against m4's
  single-draw 4.52 mm;
- **repeatability: widest repeat pair 0.2 mm** (0.15 columns). m4 never had an
  error bar, so this is the first time the holdout error can be compared to the
  bench noise: 1.2 mm is six times the bench's own spread, which is what makes
  "validated" more than a pass against a generous tolerance.

Not done, and deliberately not smuggled in: no new `depth_calibration` artifact
was written from this sweep. Its absolute distances carry the keyed-tape caveat
above, and the GUI's calibration (`captures/m4/depth_calibration.json` and the
geometry file's `fitted_range_mm`) is what the distance gauge bands are derived
from; replacing it is a separate decision that should wait for a sweep whose
distances were actually read. The sweep does span 150-300 mm (m4 sat at
200-300), so a future honest-distance sweep extends the fitted range downward
for free.

---

## BENCH-03 - why a line drops at 150 mm

**Status: run 2026-12-03, verdict `finding` - the dropout did not reproduce;
see the run log. BENCH-02 has since been walked with 150 mm included and
traced 7/7 there too.**

### Purpose

`flat-150mm` traced seven lines at 150 mm; its repeat traced six and the fit
rejected it. Nothing on the bench says which of the things that could have
changed did. This experiment changes one thing at a time and records what each
change does to line presence.

### Procedure

Every cell is its own lit capture plus control, in a new directory, and every
cell is recorded whether or not it helps.

| Cell | What changes | Held fixed |
| --- | --- | --- |
| A | nothing - repeat the baseline at 150 mm | exposure 1000, `line-mode-0` |
| B | exposure only | distance, preset, card, lamp |
| C | card height by a few mm, same tape reading | exposure, preset |
| D | card angle, deliberately tilted a little | exposure, preset |
| E | room lamp blocked or not | everything else |
| F | settle time before streaming | everything else |

For each cell record: the tape reading, how many lines were traced, which
identities are present, whether the missing line is absent from the frame or
present and too faint, and the picture:

```sh
python3 tools/pika_look.py CAPTURE --control CONTROL --trace
```

### Decision

The dropout is explained when two back-to-back captures at 150 mm both trace
seven lines with one named change, and putting that one change back brings the
dropout back. Anything else is a finding to write up, not a fix.

### Run log - 2026-12-03 (`captures/bench03-dropout`)

Rig: scanner facing the target at face-to-face 150 mm (tape measure,
resolution not stated). The operator has since confirmed the target
for this run is a **wall filling the view**, and that the changes in
cells C and D were made by **moving the scanner itself** - C raised
the scanner about 10 mm, D tilted it about 10 degrees. The run log
records the answers as given. Room lamp on for A-D, off for E, back
on for F; exposure 1000 everywhere but B; `line-mode-0`, 32 frames
plus a 32-frame closed-gate control per cell. Opening and closing
audits both clean (every gate zero, exposure back to 1000, Laser
Lines Scan).

| Cell | Change | Lines traced |
| --- | --- | --- |
| A | baseline repeat | 7 of 7 |
| B | exposure 2000 | 8 - all seven, plus a faint companion tracked at column 1006 |
| C | scanner lifted ~10 mm (operator moved the unit, not the target) | 7 of 7 |
| D | scanner tilted ~10 deg backward | 7 of 7 |
| E | room lamp off | 7 of 7 |
| F | 10 s settle before streaming | 7 of 7 |

Decision, by the rule fixed above: **finding**. The baseline itself
traced seven lines, so there was no dropout in this session for any
cell to explain, and no cell needed to be named. The `flat-150mm-r2`
defect is intermittent, and none of the six changes tested here
reproduced or fixed it at this rig. BENCH-02's 150 mm placement is not
blocked by anything this matrix found - but it inherits the finding
below.

**Observation the matrix did not ask for, and it matters more than
the verdict.** Measured **per frame** (lit minus control, band max over rows 450-520,
at the twelve candidate columns 181, 269, 356, 441, 527, 615, 704,
782, 867, 953, 1038, 1126), the truth is structural:

```
frame f0   [  2,   2,   2,   2,   2,   9,  21, 240, 239, 239, 240, 240]
frame f1   [239, 240, 240, 239, 240, 240, 240,   2,   2,   2,   2,   2]
```

**The projector multiplexes its fan into at least two groups and
alternates them between frames.** Today: group L is the seven lines
at columns 181-704, group R is five lines at 782-1126; each frame
shows one group at full strength and essentially nothing of the
other. The alternation is not phase-locked to capture (cell E runs
L,R,L,R,...,L,L), so any capture stream mixes phases. Both groups
run **clipped at 240** at exposure 1000.

The twelve-line figure in an earlier revision of this log was a
phase-mixing artifact of averaging frames: means over 32 frames show
all twelve at ~120 levels, which no single frame ever did. The scene
summary saw correctly all along - its per-observation count is 7-8
lines. Averaging across multiplex phases is invalid arithmetic, and
this log committed that error twice (the stretched PNG first, the
frame mean second); the per-frame measure is what the numbers here
rest on.

The m4 scenes, same per-frame measure, show **group L only** (60-100
levels, no clipping) alternating with **fully dark frames** - the R
group was not lit at all in November. Same preset, same gate reads,
same exposure. Whether the R group is a device state, a firmware
behaviour, or something else is **unresolved**, and it is the largest
open question this bench has produced: half of today's frames carry
a line set that has never been calibrated and never had an identity.

What survives from the earlier revisions, checked per frame: the
seven L lines of m4 and the seven L lines of today sit at the same
angular positions (mean spacing 86.2 against 87.2 px, offsets -10 to
-4 px drifting with pose), so the calibration's seven identities
still name the same physical lines - of group L.

The inter-line faint features are **ghosts from the projector
optics** (operator-confirmed at the bench) and an order of magnitude
weaker than a true line in the same frame: +5 to +25 at exposure
1000, +14 to +46 at exposure 2000, against 240 for a real line. The
one at column 1005 crossed the tracker's floor in cell B and was
tracked as an eighth line. They were first seen in `difference.png`,
which is min/max-stretched and whose mid-gray plateau is zero - a
visual "50 % companion" is not a 50 % companion.

The saved `scene.json` files add: cell D's tilt split the detector
into **22 candidates** (a tilted line smears in the projection) and
the tracker reported seven; cell A carries a candidate at 437 seen in
only 3 of 15 observations beside the real one at 443; cells E and F
carry 609/613/623 splits. Whether those splits are phase-mixing,
ghosts or tilt smear is not yet separated.

**The selection principle this argues for** (operator's direction,
this session): never pick lines by position heuristics. Decide per
frame; use the hardware's intrinsic information - the calibrated
angular grid of the projector, fitted to the frame's own alignment -
to say which candidates lie on the projected grid; use intensity to
separate true lines (hundreds of levels, often clipped) from ghosts
(a few tens); and group frames by multiplex phase rather than
summarising across phases.

What this does to the dropout question: a frame that catches the
multiplex between groups, or a line that dims mid-slot (the
`flat-150mm` line at ~450 runs 39-42 against 60-100 in every L frame
of m4), produces "fewer lines" as real projector behaviour, and
identity decoding is the layer that has to survive it. Any pipeline
that averages or merges without regard to phase is mixing two
different projections - including the frame-mean analyses this very
log first wrote down.

Tool state this run exposed, fixed and tested before the matrix was
run (`04e376d`, `c8f3e8a`): `bench03` crashed at start (`--min-lines`
was declared only for `bench01`), and the unit audit parsed the state
tool's stdout with a file reader, so the audit had never passed for
any subcommand against a live unit. Both had to be true for anyone to
have run this matrix before; nobody had.

---

## BENCH-04 and BENCH-05 - shaped targets

**Status: not ready. The targets do not exist yet, and that is the blocker - not
the software.**

Milestone 5's acceptance asks for a stepped target and a curved target to be
reconstructed, and for an observation to be rejected on purpose to see what the
rejection looks like. No such capture is on disk, so no offline run can stand in
for them.

Before either is captured, all four of the following have to be written down,
because after the capture they cannot be:

1. **The target's own dimensions, measured independently** - step heights and
   separations for BENCH-04, radius for BENCH-05 - with the instrument used and
   its resolution. A target whose geometry is assumed is a target that cannot
   check anything.
2. **The acceptance metric**: what deviation from the known step height counts as
   a pass, and what fraction of samples have to sit inside it. Fixed before the
   capture, the way `--max-error-mm 10` and `ACCEPT_FRACTION = 0.9` were.
3. **The rejection test**: what will be fed in to force a rejection - a saturated
   patch, an ambiguous match, a depth outside the fitted range - and what refusal
   is expected back.
4. **Separation of roles**: qualification captures go in their own directory and
   are never mixed into the calibration inputs, which are the `captures/m4`
   sweep.

Draft the section here, have it read, then run it. A shaped-target session
without those four written down produces a plausible surface and no evidence.

---

## BENCH-06 - the cable pulled mid-stream

**Status: ready to run. It needs two people: one to watch the script, one to
hold the cable.**

### Purpose

Milestone 2 claims "no path leaves a stream or emitter running", and every
case but this one has been run on the bench. Pulling the cable mid-stream with
the emitters lit has never been done for real. Two things have to come out of
it, and both are judged by the script, not by memory:

1. the session tool takes the disconnect as a **result** (`device-gone`) and
   not as a crash - milestone 2's bench run already found one case where a
   stream died as a traceback;
2. the unit **re-enumerates dark** - after the replug, every illumination gate
   reads and reads zero.

The one thing this experiment cannot see is stated up front, and the script
prints it into the record as a caveat: the audit asks the unit only after it
is back on the bus. What an emitter did in the seconds between the pull and
the replug is not measured here, and no reading in this sheet can claim it.

### Equipment

- the Pika on a port the operator can reach (`2bc5:0c0b`, currently `2-1`)
- a second pair of hands on the cable
- the script: `tools/pika_cable_pull.py` - it does the audit, the lit laser
  session, the pull window, the reconnection wait and the post-replug audit;
  the human does only the pull

### Procedure

Everything the script prints is captured by the script itself into
`pull_record.json` and `session_log.txt`; the sheet records the verdict and
the timings, not a transcription.

1. Confirm the unit is on the bus and dark: `python3 tools/pika_state.py`.
   Record the gates and the mode. If it is not clean, stop and fix that first
   - the pre-audit is the baseline this run compares against.
2. Start the run in a **new** directory:
   ```sh
   python3 tools/pika_cable_pull.py --out captures/m2-unplug/$(date +%Y%m%d-%H%M%S)
   ```
   It prints the pre-audit, then runs a lit laser session (`mixed-blue`,
   exposure 1000, 20 s of streaming by default).
3. When the script prints `>>> PULL THE CABLE NOW <<<`, the operator pulls.
   One pull, decisive, while frames are streaming. Record the wall time.
4. Replug when the script says the session has ended. Leave everything else to
   the script: it waits for the node **and** the udev ACL, then audits.
5. Record: the verdict line (`QUALIFIED` / `NOT QUALIFIED` / inconclusive),
   the session status word, the seconds to re-enumeration and to first
   openable node, the post-replug gate values and work mode, and the exit
   code (`echo $?`).
6. If the unit came back in a mode other than the one the pre-audit found,
   put it back (`python3 tools/pika_session.py --mode <pre-audit mode>`) and
   note that you did - the run itself never writes.

### Criterion (fixed here, before any pull)

The case is **qualified** when all three hold:

| # | Criterion | Where it is judged |
| --- | --- | --- |
| C1 | the session log ends with status `device-gone` and contains no `Traceback` | `classify_session_exit`, tested |
| C2 | the post-replug audit reads every gate, and every gate is 0 (unreadable counts as a failure, never as off) | `pika_state`'s rule, reused |
| C3 | the script exits 0 | `decide()`, tested |

A session that finished normally (`status: ok`) means nobody pulled during the
stream: the case did not happen, the script says `inconclusive`, and the run
is repeated - it is not a pass. A unit that re-enumerates with a gate lit is
a **finding about the device**, written up as one, and milestone 2 stays
unqualified for this case. Record the attempt either way.

---

## BENCH-07 - a shaped target in the live view (the step 5 capture)

BENCH-04 and BENCH-05 wait on fabricated targets. A 40 mm ping-pong ball
is a shaped target that exists today: a sphere whose diameter is known
independently, placeable at a taped distance. It is the cheapest way to
make the step 5 capture the tracer decision is gated on - a flat wall
cannot make that decision because both tracers agree there.

Driver: `tools/pika_shape_test.py` (capture and analyze modes).

Procedure:

1. Place the sphere so its nearest point is at a measured distance from
   the scanner housing. Record the distance, the instrument, and how the
   reference plane of the reading was chosen (housing face, lens rim).
2. Audit the unit: `tools/pika_state.py` - dark, all gates 0, exposure
   at the default or a chosen value, work mode `Laser Lines Scan`.
   Record the exposure actually used.
3. `tools/pika_shape_test.py --capture DIR --exposure N
   --calibration CAL.json` - writes `DIR/ball-control` (dark) and
   `DIR/ball-lit` (line-mode-0), then analyzes both tracers and
   reconstructs both.
4. If reconstruction refuses on a settings mismatch (calibration taken
   at a different exposure), that refusal is correct behaviour and gets
   recorded. Score the capture with a working model built at the
   matching exposure (`pika_depth.py --calibrate` over the matching
   sweep, written to scratch, not promoted into `captures/`).
5. Score, per tracer:
   - a sphere-sized cluster must exist in the cloud (else the failure
     is detector/tracer, not depth);
   - fitted radius vs half the known diameter (scale check - immune to
     the reference-plane offset);
   - fitted front pole vs the tape (absolute check - carries the
     standing offset caveat).
6. Leave the unit dark, gates 0, exposure at device default.

### Run log, 2026-12-04 - first ball, verdict: finding, not a pass

Distance 175 mm to the nearest point (operator's tape, instrument not
recorded). Unit clean, exposure 300 (chosen to match the m5 sweep, so
the working model and the capture share readback). Captures:
`captures/step5-ball/`.

| Stage | Result |
| --- | --- |
| Calibration guard | m4 model (exposure 1000) **refused** the exposure-300 capture. Correct refusal, recorded. |
| Detector | 11 lines per observation in every observation: 7 wall segments + 4 ball arcs. **The ball is lit and seen.** |
| Fan gate | one grid (pitch 89.32) fits the 7 wall lines; the 4 arcs sit off it and are filtered **from the summary's line list**. One group, so no observation was dropped: the traced image still contained the arcs. |
| Ridge detector | **the arcs die here** (measured same day, correction below): arcs' Hessian strength maxes at 4.85, the seed floor is max(RIDGE_MIN_STRENGTH, min_signal) = 5.03. 0 ridge seeds in the ball region despite 5,540 above-threshold pixels. |
| Tracers | both band and curves trace the wall only, and stop at the ball silhouette (track bottoms rows 508-515 where the ball begins). Even with seeds, `min_length` (0.25 x extent = 240 px; arcs run 100-180 px) and the +/-4 px per 2 rows follow window (slope cap ~2 px/row) would drop the arcs. |
| Reconstruction | both clouds carry only the wall: z 328-330 mm, 73 points (band) / 206 (curves). No sphere-sized cluster exists. |

What this establishes, at the layer the user operates:

- **Observed**: on this scene the pipeline never reconstructs the ball.
  The failure is upstream of depth.
- **Corrected the same day** (measured, not inferred): the first write-up
  of this log blamed the fan-phase filter for starving the tracer. That
  was wrong for this capture - with a single fan group the filter only
  prunes the summary's `lines` list, and the traced image retained the
  arcs. The stage that actually zeroed the arcs is the ridge detector:
  its seed floor (5.03) is `min_signal`, which compares a curvature
  (levels/px^2) to a light level (levels), and the arcs' curvature
  maxes at 4.85. The fan filter remains a planarity gate in principle
  (it filters the line list by grid membership), but the ball died of a
  different cause.
- **Observed**: the occlusion break at the silhouette is large. Wall
  segments end where the ball begins; the arcs restart tens of pixels
  off the wall grid. No tracer attempts to bridge or reason about such
  a break.
- **Therefore**: the tracer decision (curves vs band as production
  default) cannot be made on this capture as analyzed - both tracers
  are starved of ball data before either gets to show its difference.
  Band did trace 16-22 rows per wall track where curves kept 252-339,
  which is direction-of-travel evidence, not a shape verdict.

The consequence - the ridge detector must see wide soft stripes, the
tracer must keep short curved segments, and the silhouette break needs
a stated policy - is a software decision, not a bench measurement:
steps 8-11 in `plan.md`, with the literature each part leans on named
there.

**Replay, 2026-12-05 (same capture, no new bench time).** Re-running
`--analyze` after step 8 (scale-space ridge, `progress.md` 2026-12-05)
changes the kill chain but not the verdict. The curves tracer now
returns 9 tracks, two of them ball arcs (315 and 331 px, rows 518-824,
width 5 px, peaks 43 levels) - the arcs survive detection. The
reconstruction still refuses, for a different reason: the identity
ranker numbers the arcs and the two newly-recovered right-side wall
lines into the calibration's line list at the wall's single claimed
distance, and `pika_depth` correctly refuses line identities it has no
fit for. That refusal is step 10's job (per-track identity at each
track's own depth); the detector blocker that closed this experiment
is open no longer.

### BENCH-07 part 2 - re-run with shape scoring (step 11)

Step 10 closed the identity blocker, so the ball can now be *scored*
against its known shape, not just chased through the kill chain. The
scorer is `tools/pika_shape_test.py --analyze`; tolerances were fixed
in the tool's docstring on 2026-12-05, before any reading.

**Instruments.** The same matte 40 mm ball; tape. Optional (for the
tracer decision's full strength): a straight tube with its diameter
measured on a steel rule, stood vertical; and a box pressed against
the wall with its depth (step height) measured. All targets MATTE -
the 2026-12-05 phone-back lesson.

1. Unit audit first (BENCH-08 step 0's `--audit` line); leave it clean.
2. Put the ball at a taped distance in the 200-280 mm band (the m4
   calibration covers 180-320 mm; the m5-sweep artifact used here
   covers 120-330 mm but its distances are keyed, not tape-read).
   Tape reading is the ball's nearest point, typed as read.
3. Capture: `tools/pika_shape_test.py --capture captures/bench07-rerun
   --calibration captures/step5-ball/depth_calibration_m5curves.json
   --shape sphere --sphere-diameter-mm 40 --front-mm <TAPE>`. The
   driver takes control then lit frames itself, runs BOTH tracers over
   the same frames, reconstructs both, and prints per-tracer lines:
   points in the taped front band, fitted sphere radius vs diameter,
   inliers, front pole vs tape.
4. Gate (fixed before readings): each shape verdict needs a cluster
   (>= 30 inliers within 0.5 mm), radius within max(1.5 mm, 10% -
   lateral scale is unaudited, so this is a shape check not a
   metrology check), and pole within 10 mm of tape.
5. Tube: stand it vertical, measure its diameter on the rule, tape its
   front, `--shape cylinder --cylinder-diameter-mm <RULE> --front-mm
   <TAPE>`. Box against wall: `--shape step --step-height-mm <RULE>` -
   that gate scores the step 9 breakpoint policy AS OUTPUT: <= 2% of
   the cloud strictly between the two planes, because an interpolating
   tracer would have to fabricate points there.
6. Record the run in this section, including which tracer passed.
   That is the evidence the step 7 tracer decision (band vs curves as
   production default) waits on: a flat wall cannot make it because
   both tracers agree there.

**Diagnostic, 2026-12-05 (no new bench time; the 2026-12-04 capture,
step 10 code, m5curves artifact with intrinsics).**

- Band (`lines`) tracer: 158 points, none in the taped front band -
  the ball is still never reconstructed. Unchanged from part 1.
- Curves tracer: 787 of 1,018 points in the front band; sphere
  **R = 19.63 mm against the known 40 mm diameter** (off 0.37 mm),
  **204 inliers within 0.5 mm**, front pole 165.9 mm against the
  175 mm keyed placement (off 9.1 mm - inside the 10 mm gate, but
  remember the m5-sweep distances are keyed, not tape-read, and the
  ball sits near the artifact's range floor). Verdict on this old
  capture: **sphere ok for curves, absent for lines**.
- Method note fixed on the way: a free Kasa over the band locks onto
  a R = 50 mm attractor in the silhouette-blend tail (the pixels
  where the arc grazes into the wall behind carry intermediate
  depths). The scorer seeds on the reconstruction's own nearest apex
  - two seeds, paraboloid and pole-median, best attractor by inliers -
  which is legitimate only because the procedure claims the ball is
  the nearest thing in frame.

This diagnostic is not the part 2 verdict: it re-scores an old
capture whose placement was keyed. The verdict needs the operator
run above. Band mode's numbers are unchanged.

---

## Order to run these in

| Order | Experiment | Why it is where it is |
| --- | --- | --- |
| 1 | BENCH-01 | needs only the card that is already clamped, and it is the measurement every XYZ claim is waiting on |
| 2 | BENCH-03 | the dropout is the known defect in the sweep the next step re-takes |
| 3 | BENCH-02 | the sweep taken by the tool, with 150 mm traceable |
| 4 | BENCH-04, BENCH-05 | need targets that have to be made and measured first |
| 4a | BENCH-07 | a shaped target that exists today (a ball); the first run's finding is a fan-gate design problem, not a bench gap |
| 5 | BENCH-06 | needs two people and a decision about cable reach; independent of 1-4, and it closes milestone 2's last case |

BENCH-01 and BENCH-02 are independent of each other, but BENCH-01 first means
the sweep's artifact can be scored for lateral scale in the same session.





## BENCH-08 - what the stereo depth says at a known distance

> **Premise falsified 2026-12-04, part 1 run (see run log below).**
> The slot-to-slot "disparity" this procedure measures is the
> separation of the two projector line-sets (A/B), which *shrinks*
> with distance (426 px at 150 mm -> 287 at 200 -> 29 at 400,
> converging near 425 mm). Do not read implied baselines or stereo
> depths from this until the imager/projector window map and the
> single-vs-two-imager question are settled by the redesigned part 2
> below the run log.

The stream structure is decoded (2026-12-04, on disk, no bench needed):
the capture manifest carries per-frame imager slot tags (UVCH record
field[1] = 3340 or 3084; the November occlusion run tied slot 3340 to
the left lens), and every capture measured alternates slots frame by
frame, 16/16 in each 32-frame recording. Slot *parity* is not stable
across captures (cell A and m5-sweep start on 3084, ball-lit starts on
3340) - never label by even/odd, read the tags. `tools/pika_dualcam_test.py`
does.

What is NOT settled, and is what this bench measures now:

1. **Slot-to-lens confirmation with the current toolchain.** November's
   occlusion run predates the tools; one cover capture re-pins it.
2. **The reference plane and the depth scale.** Stereo disparity and
   fan-fit depth disagree. On existing captures the tool's best-voted
   offsets imply: cell A's wall 426.5 px -> 238 mm from the baseline
   plane (tape said 150 mm to the wall, fan fit says ~152); ball
   scene's wall 80.5 px -> 1261 mm (fan fit said ~330). One number -
   the distance from housing face to the camera baseline plane - plus
   which depth scale to trust, come out of a known-distance run.
   Until then, fusing stereo with the fan calibration (two-channel
   triangulation of shaped-target arcs) is guessing.

Driver: `tools/pika_dualcam_test.py` (capture and analyze modes).

Procedure:

1. Stand a target plane (the wall that fills the view, as in BENCH-03)
   in front of the unit. Read the distance housing-face to target with
   a tape. **Record the reading as read, the instrument, and which
   housing face the tape zero sat on** - BENCH-02's keyed-to-requested
   lesson: typing the requested number instead of the reading makes
   every absolute claim "off the requested placement".
2. Audit the unit: `tools/pika_state.py` - dark, all gates 0, exposure
   at device default, work mode `Laser Lines Scan`.
3. `tools/pika_dualcam_test.py --capture captures/bench08/stereo-NNN`
   (lit line-mode-0 recording, 32 frames, exposure default).
4. Cover ONE imager lens (the two IR windows on the housing; note
   which one you covered and over which window). Capture to
   `captures/bench08/stereo-NNN-covered`. This re-pins the November
   slot-to-lens map, it is not discovery: expect slot 3340 to go dark
   for a left-lens cover.
5. `tools/pika_dualcam_test.py --analyze captures/bench08/stereo-NNN
   captures/bench08/stereo-NNN-covered --distance-mm READING`
6. Repeat at a second distance (e.g. 300 mm read, not requested) and
   move nothing else. Repeatability is the check that the offset is a
   plane, not noise: disparity must drop roughly in proportion to 1/z
   between the two distances (426.5 px at 238 mm stereo-depth, so
   ~half at double the depth).
7. Decide:
   - the cover capture's dark slot is that lens's slot;
   - if the implied baseline sits within a few percent of the store's
     67.78 mm at the typed distance, stereo depth is trusted and the
     fan-fit's depth scale is the suspect;
   - if instead a consistent z is implied for the same tape reading at
     both distances, the difference z_stereo - tape_read is the
     reference-plane offset. Record it: it is the number BENCH-01 and
     BENCH-02 left unmeasured, and it rides in every absolute depth
     claim this project makes.
8. Leave the unit dark, gates 0, exposure at device default.

What the tool prints, and why: per recording, the slot census, one
view group per slot, each group's peak columns, then every column
offset that aligns >= 3 peaks - the strongest first - with the implied
baseline at the typed distance and the depth the store baseline would
need. A two-surface scene legitimately prints two offsets (one per
surface); on the ball fixture the arcs sat below the tool's 30-75%
row band at that pose, so center the target or the printout will show
only the wall.

Interpretation guard: the vote-alignment ranking beats shifted copies
of the true offset (pitch-shifted pairings align fewer peaks at line
width), but it is a bench aid, not the production matcher.

### Run log

**2026-12-04, part 1 - run closed FALSIFIED (its premise, not its
measurements; the measurements are the finding).**

Instruments: tape, wall filling the view (same rig as BENCH-03/m4).
Operator: john. Cover wording is operator's, viewpoint pinned in
brackets. Unit audit passed first: dark, gates 0, exposure default,
`Laser Lines Scan`.

| capture | content (raw frames) |
|---|---|
| `stereo-200` (typed 200 mm, not a reading - BENCH-02 lesson restated) | slot 3340 16/16 set A' [247,335,422,507,593,681,771]; slot 3084 16/16 B' [525,617,707,794,881,969,1058]; A'->B' +278..+287 px |
| `stereo-200-covered` (right-from-behind window, finger, unsteady) | 3340 black (max 18) 12/16; its 4 lit frames carry B' columns; 3084 lit at B' throughout |
| `stereo-400` (typed 400 mm) | A [360,451,539,627,716,806,899], B [386,480,570,659,746,834,924], ~+29 px; A/B beats across slots (period 4); adjacent cross-slot frames at 0 px offset, all 32 frames distinct (pixel MAD 0.2-1.3) |
| `stereo-400-covered-left` (left window, steady) | 3084 black **16/16**; 3340 lit **16/16, set A only** - set B absent from every frame |

Findings:
1. Two projector line-sets alternate per frame; their separation
   shrinks with distance (426 -> 287 -> 29 px at 150/200/400 mm),
   converging near ~425 mm. That is projected pattern geometry, not
   camera disparity (disparity grows toward the unit; a real baseline
   would show 150-250 px at 400 mm, measured 0).
2. Steady cover ties the left window to set B and slot 3084's light:
   3084 frames go fully black, 3340 keeps set A and never sees set B.
   Each slot's exposure is gated to one pattern phase; the lock is
   tight at 150-200 mm and loose (period-4 beat) at 400 mm.
3. One-imager-with-two-exposure-phases and two-imagers-gated-per-phase
   both fit every capture measured. The param store's IR_L/IR_R
   intrinsics + 67.78 mm extrinsic are unexplained by measurement.
4. The ~7 mm fan-fit-vs-tape gap and the depth-scale question remain
   open: the 60-900 mm "stereo vs fan" disagreement was the pattern
   separation all along.
5. Slot-to-window map so far (viewpoint pinned): right-from-behind
   -> 3340 (finger, unsteady); left -> 3084 (steady, 16/16). November's
   "left lens = 3340" was worded facing the scanner; conventions
   clashed, hardware didn't. Cover wording MUST state the viewpoint.
6. Instrument note: darkness is decided per frame by frame max
   (dark 18 vs lit 255); group means (16.0 vs 19.1) are not
   separable. Tool updated accordingly.

Part 2 design (procedure to be written before next run):
- probe `line-mode-1/2/3`: does each light one set? Then the emitter
  count and what a "slot" is follow directly;
- cover each window and score *what* disappears: a whole slot's scene
  (imager window) vs one line-set from every frame (projector
  window);
- only after the window map: per-phase known-distance runs (tape as
  READ, not requested) for the reference-plane offset.

Unit left dark, gates 0, exposure default, `Laser Lines Scan` after
every capture (restore verified in-capture, status ok).

**Same evening, continuation of part 1 - window probe (captures
`finger-front-left`, `finger-front-middle`, plus one operator-run
half-cover in our app observed on the wall):**
- Finger 1-2 cm in front of the left window: B-phase frames fall to
  the two rightmost B lines [834,924]; set A untouched in both slot
  streams. A shadow on B's emitter path.
- Finger 1-2 cm over the middle window: all lines of both sets gone
  from all 32 frames; frames pixel-identical to the dark scene.
  Guard recorded: an unlit wall IS the dark scene (mean 16.0, max
  18), so this capture cannot by itself separate blinded camera from
  blocked projector.
- Operator, eyes + app panes: the middle window projects the blue
  lines - covering half of it visibly removes lines from the wall.
  Separately, and on the operator's correction of my paraphrase:
  covering **half of the projected lines** (in flight) removes the
  same lines at the same positions from **both** streams.

Derived window map: left carries set B's light, right set A's, middle
carries both beams. One shared viewpoint (columns agree <1 px at
150-400 mm; lines blocked in flight are missing from both streams at
the same positions). The camera's
window stays unassigned. **[WITHDRAWN minutes later by the vendor
manual entry below: the side windows are the two 3D cameras' lenses
(the stream that blacks under a side cover IS that camera), the
middle is the DOE projector's aperture, and the A/B sets are stereo
disparity of one pattern, not two light sets.]** Next designed test: an active NIR source
(TV-remote LED aimed at the front, button pressed during a capture);
the blob appears in all phases, and whichever cover clips it carries
the camera. Sub-mm imager baselines, if any, need a close-object
two-shot with sub-pixel cross-correlation - never yet measured.

**Part 2 step 1 - line-mode ladder (assistant-run, same pose, 16
buffers, exposure 1000, `captures/bench08/probe-*`):** line-mode-1 /
-2 light a diffuse glow in the 3084 / 3340 phase ONLY; line-mode-4/-5
light nothing; line-mode-6 whites out whole frames (255) in the 3084
phase only; line-mode-3 failed to session; laser1/2/3 (gates 3/152/
153) each light only the 3340 phase, diffusely. The reading drawn
from this - one imaging path, exposure-multiplexed, "the two-imager
reading dead on measurement" - is **withdrawn**: the vendor manual
(https://wiki.creality.com/en/3d-scanner/pika-series/manual, fetched
the same night) lists **DOE Projector x1, 3D Camera x2, RGB Camera**
and NIR filters that mount on the two front camera lenses. One stream
at floor while the other reads ~60 is compatible with a toed-in pair
of cameras with partly distinct fields of view. The probe numbers
stand; the inference did not. See `progress.md` for the full
correction.

**Part 2 steps 3-4, 2026-12-05 - closed on existing captures, no new
run.** The baseline/convergence question and the full disparity-field
wall-pose fit were settled from recordings already on disk
(`stereo-200`, `stereo-400`, `bench03-dropout/cellA-lit`) against a
FRESH store dump taken the same day (150 pages, decode reproduces the
November values within float32 rounding). The field fit - per line,
per row band, content-grouped, ghost-tolerant pairing, gross lag from
the content-cluster offset - leaves rms **0.75 / 0.72 / 1.29 px** at
200 / 400 / 150 mm using the store's intrinsics and extrinsics with
ZERO free camera geometry (only each wall's plane free). Fitted wall
depth: **203.0 / 402.0 / 161.5 mm** against tape 200 / 400 and typed
150. The store's baseline 67.836 mm and yaw +8.35 deg are used as-is,
not fitted. The swapped camera assignment gives rms 51-135 px, which
settles the convention once, stated from BEHIND the scanner:
**tag 3084 = store IR_L = scanner's left window = right-hand window
when facing the device; tag 3340 = IR_R.**

Two prior claims in this log are hereby corrected: (a) "the model
predicts ~42 px of disparity spread across columns at 200 mm while
the captures show ~9 px" - both numbers were measurement artifacts
(median-yaw evaluation outside the captured column range; rank
pairing through a ghost line). Measured properly, model and captures
agree at rms sub-pixel. (b) The A/B numbers are directly usable as
stereo, with the pairing rules now pinned: never rank-pair line lists
through ghosts, never take a blind global cross-correlation peak on a
dim wall (both alias by one 88 px pitch) - seed from the content-
cluster offset.

Measured caveat carried forward: at 400 mm the slot tag no longer
identifies the camera (both content sets appear under both tags,
12/4 and 4/12, against 14/2 at 200 mm and
16/0 at 150 mm - the coupling loosens steadily with distance, no
cliff). Content-based identity
works at all distances measured; tag-based only at short range.

What still needs the operator's hands (part 2, remaining):
1. Cover formality (one minute): cover the RIGHT window as seen from
   behind, expect tag 3340's stream black 16/16 by per-frame max. The
   fit already decided the convention; this is confirmation, not a
   gate.
2. The honest-distance walk (plan Milestone 12 item 6): several
   placements, tape read AS READ per camera, to fix the housing-face
   datum (the field fit puts the camera plane ~2-3 mm inside the face
   the tape touched) and only then a per-camera `depth_calibration`.

## BENCH-09 - exposure sensitivity of the depth model (NOT RUN)

**What it decides.** How far the exposure exemption may reach. On this
unit every illumination gate (3, 6, 152, 153, 156, 157, 158, 219, 221)
is boolean and no luminance register has ever been evidenced, so the
only writable light control is IR exposure 2026 (10..3000, step 10,
default 1000). The operator's ruling of 2026-12-05 - the scene's light
tracks that slider, and a calibration must not lock the operator to
the exposure it was fitted at - has been implemented: `reconstruct`
now exempts 2026 from the settings comparison (presets and emitter
gates still separate experiments), so a scene at any exposure scores
against a calibration fitted at any other. What this sweep measures
is what that exemption costs: the depth model's error against a
calibration when the scene's exposure is not the fitted one. The
exemption is an implemented decision, not an assumption of immunity.

**Driver.** `tools/pika_exposure_test.py` does not exist yet - writing
it is the first work item of this step, per the standing rule. It
drives `pika_state.py` (audit), `pika_capture.py --lit <preset>
--exposure E` per cell, and `pika_depth.py` for the fit and scoring,
and writes one results sheet in the template format.

**Gate, fixed before any reading is taken.** Fit one calibration from
the exposure-1000 captures only. Score every capture taken at another
exposure against it (holdout-style, distances AS READ). The sweep
passes iff every cross-exposure capture's worst error is no worse
than the m4 holdout gate, **10 mm**. Pass: the exemption is honest
across the whole slider and the live loop may choose exposure
automatically. Fail: the exemption stands only where the sweep
showed it honest - the live loop pins exposure, or narrows the
automatic band to the exposures that passed, and wider coverage means
calibrate-per-exposure (which the tools already do). Either way the
numbers go into the calibration's provenance.

**Procedure.**
1. Unit audit (`pika_state.py`): state clean, every emitter gate 0,
   mode `Laser Lines Scan`, exposure at the device default 1000.
2. Mount the flat target (the wall rig, as in BENCH-03) at N >= 3
   taped placements spanning 150-300 mm. Type each distance AS READ,
   never as requested (BENCH-02's rule).
3. For each exposure E in {300, 1000, 2000} (fixed in advance, not
   chosen from what looks good): write E, let the emitters settle,
   capture one run per placement. `pika_capture.py` carries the
   exposure in the illumination read-back; check it landed.
4. Restore exposure 1000 and clear the gates. Confirm with the audit.
5. Score as above; fill the sheet; the verdict line is one of
   `exposure-honest-full-range`, `exposure-honest-banded` (say the
   band) or `exposure-pinned`.

## BENCH-10 - the honest-distance walk: per-camera, full-fan, tape-read (NOT RUN)

**What it decides.** Whether the calibration can name what the scenes
actually trace. Three refusals, one cause:

- Every shaped-scene live session since 2026-12-05 refused on
  identity - 138 windows in `live-2026-12-04-182316` alone - because
  the scenes trace physical lines 7 and up and the m4/m5 artifacts
  name lines 0-6 only. The m5-sweep flat captures trace exactly 7
  tracks at every distance 150-300 mm: the calibration never saw
  line 7, so it can never name it.
- The 2026-12-05 BENCH-07 re-run (ball at ~180 mm) decoded two
  surfaces and matched 7 of 8 tracks; the eighth (cols ~905-927, arc
  617) is a genuine line 7 brought into the field by the ball's
  nearness. It refused correctly, and it is the last thing standing
  between that fixture and a scored ball.
- m4's per-camera fit left IR_L with two distances (no holdout
  possible): a coverage gap, not a code gap.

It also carries BENCH-02's unresolved caveat: distances typed AS READ,
never as requested. That is what makes the written artifact honest,
and it is why this walk - unlike BENCH-02 - does write a calibration.

**Related finding (2026-12-05, no new bench time).** Re-running the
old step5-ball capture's multi-surface decode showed round residuals
of 66.6 and 42.9 px - far above the per-point 20 px tolerance, which
a per-point check permits but no honest naming does. The track near
mid 877 was named "line-6 at 350 mm"; by the line/depth alias formula
that image position is where physical line 7 sits at ~350 mm. The
old capture's "matched 11/11" is partly an alias naming. Fitting line
7 is expected to make that track match by its real name and the
round residuals collapse; if they do not, the walk failed its line
coverage gate.

**Driver.** Both halves exist:
`tools/pika_collect_distance.py` walks the placements, asks for the
tape reading per placement (stops and re-asks when it sits further
than 15 mm from the requested placement - a misread guard, not a
requested-value enforcement; the reading, not the request, is what
the recording carries), captures lit + closed-gate control, and
labels repeats `-r2`. `tools/pika_depth.py --calibrate <recordings>
--per-camera` fits one model per IR camera - grouping by the
metadata tag, never by fan grid (grids fold onto each other at some
distances; `summaries_by_camera` records the caveat) - takes
per-camera intrinsics from `resources/pika_stereo_store.json`, and
writes one artifact routing both cameras.

**Line coverage, measured 2026-12-05 mid-walk (this rule amended
that same night).** The DOE fan is wider than the seven strong
lines, on the flat wall and at every swept distance: the raw frames
(uint8 - an earlier "1000+ level" reading was a u16 misread and is
withdrawn) carry a second set beyond the strong seven, at 20-46
levels where the strong seven sit at 69-188: 793/879/966/1052/1139
at 150 mm, 792/878/966/1054 at 200 mm, 740/827/915/1004 at 250 mm.
That second set is the other camera's view of the fan (BENCH-03
cellA: 782-1126), and it drifts across the frame edge with
distance. So the traced-identity count is NOT equal across
placements, and the collect tool's count gate refused flat-250mm on
exactly that. The gate's premise - "the fit will refuse the sweep" -
measured false the same evening: `pika_depth.py --calibrate
--per-camera` took the 7-vs-8 sweep and named both cameras' lines
through position-based identity decoding. The tool now states the
count at the placement (an aiming slip looks the same from the
frame, and retaking one run is cheaper than redoing the sweep) and
keeps it; the fit's holdout is the gate. Record the counts per
placement in the sheet anyway.

What that means for naming line 7: at 250 mm the left grid's eighth
slot (~910) carries no strong line, but 915 carries 28.6 levels in
one stream - a dim line 7 or the other set's line, not yet
distinguished. The ball scene's unnamed track (cols 905-927) sits
exactly there. Whether the artifact names it by its own identity or
the decode aliases it is answered by the artifact's `refused_lines`,
not by guessing.

**Gate, fixed before readings.**
1. Per-camera holdout (250 mm held out) recovered within **10 mm**
   worst, each camera scored separately - the m4 gate, now paid per
   camera instead of blended.
2. The artifact names what its cameras' scenes trace, and
   `refused_lines` is empty or names only lines the raw frames show
   nothing at. A shaped scene that still traces an unnamed line gets
   that line named in `refused_lines` - the honest statement, not a
   silent alias.
3. The fitted range spans at least 150-350 mm, so the shaped scenes'
   ~330 mm walls are inside it rather than range-slack aliases.
4. Distance coverage per camera: at least three fit distances plus
   the holdout. The walk needs >= 4 distinct tape distances;
   150/200/250/300/350 with 250 held out leaves four.

**Procedure.**
1. Unit audit (`pika_state.py`): state clean, every emitter gate 0,
   mode `Laser Lines Scan`, exposure at the device default 1000.
2. Clear the scene: flat matte wall filling the view, the ball and
   any object out of frame, scanner roughly square to the wall.
   This is a calibration walk - no shaped target in any capture.
3. Run the walk at the exposure the shaped test will use (300), so
   tonight's fit and tonight's ball share one exposure and BENCH-09
   measures nothing that rides into this verdict:

   ```
   tools/pika_collect_distance.py --session captures/bench10-walk \
       --distances 150 200 250 300 350 --repeats 1 \
       --holdout-mm 250 --exposure 300
   ```

   For each placement: place, clamp, read the tape, type what the
   tape says (BENCH-02's rule - if the tool re-asks, re-read the
   tape, do not re-type the request). Add 400 if the tape reaches
   and the fan stays fully in frame.
4. After each capture, note the lines-traced count from the tool's
   readout. A count that changes with distance is expected - the
   other camera's set drifting at the frame edge - and the tool
   says so and goes on; a count that changed because the aim went
   off is the one the operator can see and retake at the rig.
5. Restore exposure 1000, gates to 0, confirm with the audit.
6. Fit the artifact, per camera, curves tracer (what live uses):

   ```
   tools/pika_depth.py --calibrate captures/bench10-walk/flat-* \
       --per-camera --tracer curves --min-signal 12 \
       --holdout-mm 250 \
       --write captures/bench10-walk/depth_calibration_bench10_percam.json
   ```

   `--min-signal 12` is pinned, not tuned: the auto threshold
   resolved to 17.4 / 10.5 / 3.5 levels at 150 / 200 / 250 mm,
   which is one reason the identity count moved with distance.
   12 sits between the measured phantom (the 6.4-level off-grid
   ridge that made the eighth track at 250 mm) and the measured
   real lines: strong seven 69-188, outer set 20-46.

   Record per-camera holdout rms, the line count named per camera,
   and the fitted range in the sheet.
7. Verdict line: `walk validated` (all four gates) or the failed
   gate(s) named. A validated artifact goes to
   `captures/README.md` with hashes.
8. Then, and only then, the BENCH-07 part 2 re-run against this
   artifact (`--calibration
   captures/bench10-walk/depth_calibration_bench10_percam.json`) at a
   taped ball distance. If the artifact named the line the ball
   scene traces at cols 905-927, the fixture should decode 8/8 and
   score; if that line stands in `refused_lines`, the walk has
   measured the honest limit of what the flat wall can name, and
   the remaining gap is the two-channel gate's (Milestone 12 item
   7), not another sweep's.

**What this walk pays for, in refusals already counted:** 138
line-7+ shaped-scene windows, 23/55 out-of-range live windows, the
BENCH-07-rerun eighth track, and IR_L's missing holdout. What it
cannot pay for: aliases of lines the flat wall never shows (gated by
rule 2), and the lateral scale, which remains unaudited.

### BENCH-10 run log (2026-12-05 night, one operator session)

State: exposure 300 throughout, flat wall, no ball. Distances as
typed from the tape at each placement; every typed reading equalled
the requested placement to 0.0 mm, so the BENCH-02 keyed-input
caveat cannot be excluded from disk - between-capture claims
(holdout rms, plane rms, repeatability) are immune to it, absolute
depth claims are not.

Ten captures: flat-{150,200,250,300,350}mm and -r2 repeats, all
status done. The collect tool's own fit step (pika_scene.py --fit,
the legacy single-camera fitter) refused on line-count mismatch;
that refusal is NOT this walk's gate - step 6's per-camera fit is,
and it ran.

Fit (step 6, as written): `--per-camera --tracer curves
--min-signal 12 --holdout-mm 250`. Both cameras fitted on
150/200/300/350 (8 captures x 2 cameras), scored on both 250 mm
repeats.

| gate | reading | verdict |
|---|---|---|
| 1. per-camera holdout <= 10 mm | IR_L 2.30 / 2.59 mm rms; IR_R 2.32 / 2.62 mm | pass |
| 2. refused_lines empty | both cameras: [] | pass |
| 3. fitted range spans 150-350 | 150.0-350.0 fitted, 110.0-390.0 answering | pass |
| 4. >= 3 fit distances + holdout per camera | 4 + both 250 repeats, each camera | pass |

Wall honesty inside the holdout: plane rms 0.52-0.53 mm, tilt under
1 deg, per-line median error -1.9 to -2.9 mm (depths read ~2-3 mm
SHORT of tape at 250 mm on both cameras and both repeats - a
consistent bias, recorded, inside the gate).

Line counts: each camera's fit names 7 lines. Line 7 was NEVER
traced by a flat wall at 150-350 mm with the pinned threshold - the
outer-set ridges (20-46 levels) are the other camera's grid and do
not join either fit's own grid. That was the walk's open question,
and the answer is: the flat wall names seven per camera, full stop.

Named demo on the old (keyed-distance, no-tape) ball capture, NOT a
metrology verdict: `captures/bench07-rerun` through the artifact:
traced 8, matched 8 by position, status reconstructed, 311 points
at 260-297 mm, 269 wall samples honestly rejected at ~427 mm
(beyond the 390 mm answering ceiling), zero problems. The refusal
that motivated the walk is gone; the line-7 blocker resolved not by
naming line 7 but by the multi-surface decode naming two tracks one
identity at two depths. The keyed "180 mm" ball sits at ~275 mm in
every calibration tried (the old m5curves fit said 284) - that
placement number is untrustworthy and the fresh taped run settles
it.

VERDICT: **walk validated** (all four gates). Artifact:
`captures/bench10-walk/depth_calibration_bench10_percam.json`.
Unresolved and carried: the ~2-3 mm short bias at 250 mm holdout
(the reference plane question, unchanged); whether the 260-297 mm
band on the old ball capture is the ball face or an alias - only
the fresh taped BENCH-07 part 2 can say.

## BENCH-11 - the strafe pass: does a routed scene stay on its own camera? (NOT RUN)

**What it decides.** Whether the bit-aware camera selection in the engine
(`reconstruct_scene(camera_bit=...)`, landed with the mapping pin) removes the
last live symptom of the rich-cloud selector: a scene routed to exposure bit 0
answered as `IR_R` because that half happened to trace more points. The flip was
observed five times in `debug_logs/live-2026-12-06-225719` - `(0, IR_R) x 5`
against `(0, IR_L) x 71`. The engine now pins a routed bit to its own camera, and
this run is the live confirmation that the flip is gone. The fix is pinned by
unit tests and a bench-capture end-to-end test (`progress.md` twenty-fifth
section), but those replay stored frames; "the strafe no longer flips" is a claim
about the live window, and it has to be made there.

**What a pass settles, and what it does not.** A pass settles that on this scene,
at this distance, with this calibration, every routed reconstruction is answered
by the camera its bit names. A pass does **not** settle the fallback display
policy - what the window should show when bit 0 traces nothing. The debug log
carries the *chosen* camera per job, not each bit's outcome, so a fallback is
invisible in it; that question is watched on the window, not counted from the log
(see "The fallback question"). And a pass is one scene at one distance: the rule
is distance-independent and pinned elsewhere, but this run covers what it covers.

**Why a live run and not an offline capture.** The flip is a property of the live
job sequence - the selector sees one period at a time and picks per job - so it
can only be observed where those jobs are produced. The offline replay tools
reconstruct a stored recording with a fixed bit; they cannot show a selector
alternating across a strafe. The debug log (`gui_python/pika_debug_log.py`) is
what makes the live sequence countable: one `result` line per reconstruction,
each carrying `camera_bit` (the routing request) and `camera` (the half the
engine answered with).

### Equipment

- The Pika on the bus (`2bc5:0c0b`), in the IR line mode the live view runs,
  streaming.
- A flat matte card. The bucket scene works too, but its surface-hopping depth
  states (`progress.md` twenty-second section) make the reconstruction noisier
  and the pairs harder to read; the card is the cleaner first scene.
- The bench rig, or a hand and a taped distance: the strafe is a slow lateral
  sweep of the scanner, target held in view.
- The window: `.venv/bin/python gui_python/app.py` from the repo root
  (`DISPLAY=:0` where the scanner is attached).

### Preconditions

Record each before capturing. Any "no" stops the run.

| # | Check | How |
| --- | --- | --- |
| P1 | Unit on the bus, IR line mode, streaming | `python3 tools/pika_state.py`; the window's IR panes show live frames |
| P2 | Live calibration is the per-camera fit | the camera panel names `calibrations/pika_per_camera_bench10.json`, status `validated` |
| P3 | That calibration carries both cameras | `IR_L` and `IR_R` - a single-view calibration has no `cameras`, and the log's `camera` would be null for every job, so the run could not answer C1 |
| P4 | Target inside the fit's range, distance recorded | the bench10 per-camera fit answers 150-350 mm; place the card inside that and record the tape reading the window runs with |
| P5 | Nothing else has moved since the calibration | the clamp and the unit's feet |

P2/P3 are the ones that decide whether the run can answer anything: with a
single-camera calibration the engine never enters the bit-aware branch, and the
log's `camera` is null throughout.

### Procedure

1. Audit the unit (`python3 tools/pika_state.py`); note the mode, gates and
   exposure. This run leaves the unit in that state, not dark.
2. Set the target at the taped distance, square to the unit.
3. Launch the window. Connect the Pika; the live calibration is offered
   automatically - confirm it is the per-camera one (P2/P3).
4. Switch on **Pika live** in the camera panel. This starts a debug-log session
   (`debug_logs/live-<stamp>/`); note the stamp, or find the directory afterwards
   as the newest under `debug_logs/`.
5. Wait for the cloud to appear and settle ("gathering periods…" to a cloud).
6. Sweep the scanner slowly and smoothly laterally - left and right,
   perpendicular to the viewing direction - keeping the card in view, for about
   30 seconds. The lateral motion is the point: it is what shifts the two
   cameras' line sets against each other and gave the selector its chances to
   flip. Do not also change distance or tilt; one motion at a time.
7. Keep strafing until the cloud has been up for ~30 s (the prior run logged 94
   results in that span). While you sweep, watch the cloud and note whether its
   viewpoint ever jumps sideways mid-strafe (the fallback question).
8. Switch live off (the last cloud is kept as a model; nothing else is needed).
9. Record the session directory and the tape distance.

### The analysis

The pair table is the whole measurement. From the repo root:

```sh
.venv/bin/python -c "
import json, collections
pairs, status = collections.Counter(), collections.Counter()
for line in open('debug_logs/<session>/log.jsonl'):
    d = json.loads(line)
    if d.get('event') == 'result':
        pairs[(d.get('camera_bit'), d.get('camera'))] += 1
        status[d.get('status')] += 1
print('pairs:')
for k, v in sorted(pairs.items(), key=lambda kv: str(kv[0])):
    print('   bit=%-4s camera=%-6s x%d' % (k[0], k[1], v))
print('status:', dict(status))
print('bit0 answered IR_R  (the flip):', pairs.get((0, 'IR_R'), 0))
print('bit1 answered IR_L  (inverse):', pairs.get((1, 'IR_L'), 0))
"
```

On the pre-fix strafe run this prints `(0, IR_L) x 71`, `(0, IR_R) x 5`,
`(1, IR_R) x 18`. The fix must drive the `(0, IR_R)` line to zero.

### Decision, fixed before the run

The run **confirms the fix** iff, in the session's `log.jsonl`:

| # | Criterion | Value |
| --- | --- | --- |
| C1 | `(camera_bit=0, camera="IR_R")` pairs | **0** |
| C2 | `(camera_bit=1, camera="IR_L")` pairs | **0** |
| C3 | routed jobs (`camera_bit` 0 or 1) vs merged (`None`) | routed is a clear majority; a merged-dominated run is **inconclusive**, not a pass |

Record, without gating on them: the full pair table, the status distribution
(`preview`/`refused`/`no-points`), and the point-count range. A `refused` job
whose frames the log kept (`frames-NN-*/`) is replayable with `tools/pika_depth.py`
against the per-camera calibration if a refusal needs a name.

C1 and C2 are the same rule seen from both bits: a routed bit is answered by its
own camera and never by the other. C3 exists because the fix only engages on
routed jobs - a run in which the stream never level-orders its periods sends
`camera_bit=None` throughout, the selector runs on the merged difference, and
there is no flip to find. That is a finding about the stream's tagging, not a
pass of the fix.

### The fallback question, kept separate

Whether a bit-0 scene that traces nothing should fall back to `IR_R` or hold the
last good view is **not** answerable from this log: `log_result` records the
preview the window chose, so a fallback to bit 1 appears as an ordinary
`(1, IR_R)` job, indistinguishable from a routed one. Settle it by watching the
window during the strafe (does the cloud's viewpoint jump when one camera drops
out?), or by adding per-bit observability to the log first. Do not read a clean
C1/C2 as an answer to it.

### If it fails

- **A `(0, IR_R)` (or `(1, IR_L)`) job remains:** the bit-aware branch did not
  engage for that job, or the selector still moves a routed scene. Replay the
  job's kept recording against the per-camera calibration and read which camera
  the engine reports; a recording that reconstructs the *other* camera is the
  selector, one that refuses is the scene.
- **Mostly `camera_bit=None`:** the stream is not level-ordering its periods
  (`camera_bits` stays `None` in `app.py`), so nothing was routed. That is a
  finding about period tagging; the fix is untested by this run, and the run is
  inconclusive rather than failed.
- **`camera` null throughout:** the calibration in use carries no cameras - the
  run used the wrong file. Re-check P2/P3 and re-run.

### Leaving the unit

The scanner stays **in infrared mode and streaming** - the standing hardware
rule, and the opposite of the offline benches' dark leave. Confirm the mode and
gates with `python3 tools/pika_state.py` and record them in the sheet. The unit
drops off USB and re-enumerates after the session; the code that reopens it must
wait and retry, not fail once.

## BENCH-12 - the stationary boundary capture: when the right-most line jumps, is it holding the same pixels? (NOT RUN)

**What this decides.** The residual jitter on a genuinely stationary scene —
"the right-most bottom line is moving even though the scanner is held completely
still" — was traced in `debug_logs/live-2026-12-07-004255` to fragment
re-assignment. A fragment sitting near a line boundary lands on one adjacent
line in some jobs and the other in others, and because each point's depth is
read from the *matched* line's fit, the hand-off is a depth jump: across 89
results, line-5's depth spread is 81.4 mm and line-6's is 25.8 mm, while
line-0 and line-1 hold within 1.9 mm. The matcher is stateless —
`match_tracks_to_lines` / `match_tracks_multi_surface` re-derive the whole
assignment from the current frame's tracks every job and keep no memory of the
previous job's lines (`engine_rust/src/pika_reconstruct.rs`). So the open
question is not *whether* the boundary re-assigns — the log proves it does — but
*what makes one job's assignment differ from the last*: either the boundary
fragment's own pixels move (tracer jitter, scene or illumination drift), or the
pixels hold and the global assignment shifts under them (matcher sensitivity to
small changes in *other* tracks). The two have different fixes — temporal
hysteresis versus tightening the tracer or stabilising the scene — so this bench
exists to tell them apart before either is attempted.

**Why this run must keep frames.** The debug log keeps frames only for warned or
refused results, by design. A stationary scene produces clean *previews*, which
log one line and discard their periods, so an ordinary run reproduces only the
log-only evidence of `004255` and cannot answer the pixel question. This bench is
run with `ALL3DSCAN_DEBUGFRAMES=1`, which makes `LiveDebugLog` keep frames for
clean previews too; the toggle was added for exactly this and is pinned by
`test_a_clean_result_keeps_frames_when_preview_frames_are_asked_for` and
`test_the_debugframes_environment_variable_turns_preview_frames_on`. It is off by
default, so ordinary runs are unaffected.

**What a pass decides, and what it does not.** It decides the driver of the
re-assignment hop on this scene, at this distance, with this calibration. It does
not decide the fix: a "pixels hold" result points at temporal hysteresis, a
"pixels move" result points at the tracer or the scene, and either way the fix is
a separate change gated on its own evidence. It does not generalise either: the
bucket's depth discontinuity is what makes the boundary ambiguous, and a flat
card (BENCH-11's target) has no boundary fragment to flip, so a card run here is
inconclusive, not a pass.

### Equipment

- The Pika on the bus (`2bc5:0c0b`), IR line mode, streaming.
- The bucket scene — the one that jitters. Not the flat card.
- A fixed stand or bench rig: neither the scanner nor the target may move during
  the run. Any drift is a confound, and it gets noted.
- The window, launched with the toggle:
  `ALL3DSCAN_DEBUGFRAMES=1 .venv/bin/python gui_python/app.py` from the repo root
  (`DISPLAY=:0` where the scanner is attached). The env var is the only
  difference from an ordinary live run.

### Preconditions

Record each before the capture. A "no" stops the run.

| # | Check | How |
| --- | --- | --- |
| P1 | Unit on the bus, IR line mode, streaming | `python3 tools/pika_state.py`; the IR pane shows live frames |
| P2 | Live calibration is the per-camera fit | Camera panel shows `calibrations/pika_per_camera_bench10.json`, status `validated` |
| P3 | Target and scanner fixed for the whole run | Both clamped; no hands on either during the run |
| P4 | The right-most bottom line is in view and jittering | Watch the symptom live before starting; a run with no hop decides nothing |

### Procedure

1. Audit the unit (`python3 tools/pika_state.py`); note the mode, gates and
   exposure. This run leaves the unit in that state, not dark.
2. Fix the scanner and the bucket so neither can move during the run.
3. Launch the window with the toggle:
   `ALL3DSCAN_DEBUGFRAMES=1 .venv/bin/python gui_python/app.py`.
4. Connect to the Pika; confirm the calibration is bench10 (P2).
5. Start **Pika live**. Let the cloud appear and settle.
6. Hold completely still for about 60 seconds — the `004255` run logged 89
   results in that span. Touch nothing. Watch the right-most bottom line and note
   roughly when it jumps; the `seconds` field on each result ties to the wall
   clock, so a rough note is enough.
7. Stop live. Note the session directory (the newest under `debug_logs/`) and
   confirm `frames-NN-*` directories exist — with the toggle on, most results
   should have one. If there are none, the toggle did not take and the run cannot
   answer the question.

### The analysis

Two measurements, in this order. The first needs only `log.jsonl`; the second
uses the kept frames.

**1. The hop, from the log.** Dump every result's fragments sorted by column and
watch the right-most ones. From the repo root:

```sh
.venv/bin/python -c "
import json
for i, line in enumerate(open('debug_logs/<session>/log.jsonl')):
    d = json.loads(line)
    if d.get('event') != 'result':
        continue
    frags = sorted(
        (f['column_min'], ln['identity'], f['depth_mm'], f['n'],
         f['column_min'], f['column_max'], f['row_min'], f['row_max'],
         f['track_id'])
        for ln in (d.get('lines') or []) for f in (ln.get('fragments') or []))
    print('rec%02d t=%s traced=%s' % (i, d.get('seconds'), d.get('traced')))
    for _c, ident, dep, n, c0, c1, r0, r1, tid in frags:
        print('    %-8s tid=%-3s %6.1fmm n=%-4d c%4.0f-%-4.0f r%4.0f-%-4.0f'
              % (ident, tid, dep, n, c0, c1, r0, r1))
" | less
```

Find a boundary fragment — one whose column range stays put (within a few px)
across a stretch of results — and the results where its line identity changes. In
`004255` that is the fragment at c676-724: line-5 at 223.8 mm for rec00-05, then
line-4 at 347 mm for rec06-07. Note whether its column/row extent moved when it
flipped. This is suggestive but not decisive: the extent is measured over the
fragment's *reconstructed points*, and a re-assignment to a different line's
extent gate can trim them, so an extent change is not by itself proof the pixels
moved.

**2. The pixels, from the frames.** Reconstruct two consecutive kept recordings
that straddle the hop and compare the boundary fragment's tracked pixel set.
`row`/`column` on a point are the track's raw image coordinates, so:

```sh
.venv/bin/python tools/pika_depth.py \
    --calibration calibrations/pika_per_camera_bench10.json --json \
    debug_logs/<session>/frames-<before>-* > /tmp/before.json
.venv/bin/python tools/pika_depth.py \
    --calibration calibrations/pika_per_camera_bench10.json --json \
    debug_logs/<session>/frames-<after>-*  > /tmp/after.json
```

then compare the boundary fragment's points between the two, by column range
(`track_id` is renumbered per recording, so the column window from measurement 1
is the join key):

```sh
.venv/bin/python -c "
import json
c0, c1 = 676, 724   # the boundary fragment's column range, from measurement 1
def pts(path):
    return sorted((round(p['row'], 1), round(p['column'], 1))
                  for p in json.load(open(path))['points']
                  if c0 <= p['column'] <= c1)
b, a = pts('/tmp/before.json'), pts('/tmp/after.json')
print('before %d pts, after %d pts, shared %d'
      % (len(b), len(a), len(set(b) & set(a))))
"
```

If most of the smaller set's (row, column) positions appear in both, the fragment
held its pixels and the hop is pure re-assignment. If they sit on different
positions, the tracer moved. Two caveats, both honest:

- **Device settings.** The offline reconstruction refuses a scene whose device
  read-back disagrees with the calibration's signature (`settings_match` in
  `tools/pika_scene.py`: same preset and equal values on every property both
  report). A refused re-trace still prints JSON, but with an empty `points` and a
  `problems` entry — the comparison then shows `0 pts`, and measurement 2 cannot
  run. If that happens, note it and fall back to measurement 1; the calibration's
  `settings_signature` may be stripped for the comparison, since the question is
  about pixels, not settings.
- **Gating.** The `points` a re-trace prints are the *in-range* reconstructed
  ones, so a fragment that changed lines may keep a different subset. That does
  not spoil the test: points that coincide at the same positions prove the track
  held, and a systematic shift proves it moved; only the count is affected.

### Decision, fixed before the run

The run **names the driver** iff the log shows at least one boundary-fragment
flip and measurement 2 separates the two cases:

| # | Criterion | Value |
| --- | --- | --- |
| C1 | A boundary fragment flips in the log (its line identity changes while it stays in view) | ≥ 1; a run with none is **inconclusive**, not a pass |
| C2 | The boundary fragment's tracked (row, column) set, before vs. after the flip | **Holds** (most positions shared) ⇒ re-assignment / matcher-driven; **Moves** (positions systematically shift, > ~2 px) ⇒ tracer / scene-driven |
| C3 | Measurement 1's extent change agrees with C2 | A disagreement resolves in C2's favour — the log extent is post-gate |

C2 is the whole point: it is the one number that tells temporal hysteresis from
tracer tightening. Record, without gating on them: the full fragment dump, the
per-line depth-spread table, and whether the flips are discrete states (a
fragment sits on one line for several results) or jitter (it alternates).

### If it fails or is inconclusive

- **No flip in the log (C1 unmet):** the scene did not exercise the boundary
  during the run. Re-check P4 and re-run; a flat card will not produce a flip.
- **The re-trace refuses on device settings:** see the caveat; measurement 1 alone
  can still separate a stable-extent flip (re-assignment) from a moving-extent
  flip (pixels), less firmly.
- **Pixels move (C2 = Moves):** the tracer is not holding the boundary. The fix
  is upstream of the matcher — tracer prominence or min-signal at the boundary, or
  scene stability — and this bench has named it.
- **Pixels hold (C2 = Holds):** the matcher re-assigns a stable fragment because
  the global assignment shifts. The fix is temporal hysteresis (prefer the
  previous job's line within tolerance) or refusing boundary-straddling fragments
  — and this bench has named it.

### Leaving the unit

The scanner stays **in infrared mode and streaming** — the standing hardware rule.
Confirm the mode and gates with `python3 tools/pika_state.py` and record them. The
unit drops off USB and re-enumerates after the session; the code that reopens it
must wait and retry, not fail once.
