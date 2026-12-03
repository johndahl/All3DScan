# Pika bench results - template

Copy this file to `docs/results/<YYYY-MM-DD>-<experiment>.md` before going to the
bench, and fill it in as the readings are taken. Do not fill it in afterwards
from memory, and do not write readings into
`docs/PIKA_BENCH_PROTOCOL.md`.

Two rules the whole sheet exists to enforce:

- **Raw readings and calculated values are in different tables.** A number that
  has been averaged, corrected or nudged next to one that has not is a number
  nobody can audit.
- **Every attempt is recorded**, including the ones thrown out. A blank row with
  a reason is evidence; a deleted row is a reading that never happened.

---

## 1. Session

| Field | Value |
| --- | --- |
| Date | |
| Operator | |
| Experiment | BENCH-__ |
| Protocol section read in full before starting | yes / no |
| Session directory (new) | `captures/________` |
| Notes taken during, or after | during |

## 2. Unit audit before anything is driven

`python3 tools/pika_state.py` - paste the output, do not summarise it.

```text

```

| Field | Value |
| --- | --- |
| Device seen | |
| Mode found | |
| Every gate at 0 | yes / no |
| Exposure found | |
| Corrected before the run, and how | |

## 3. Instrument register

What was used to measure, and what it can resolve. The tolerance in the tool is
only meaningful against this.

| # | Instrument | What it measured | Resolution | Calibration / condition |
| --- | --- | --- | --- | --- |
| 1 | | | | |
| 2 | | | | |

## 4. Rig and geometry

| Field | Value |
| --- | --- |
| Reference plane the distances are read from | |
| Target (material, size, matte?) | |
| Target square to the unit, how judged | |
| Unit fixed to | |
| Target fixed to | |
| Room lighting | |
| Anything moved during the session | |

## 5. Raw readings

As read off the instrument. No averaging, no corrections, no rounding to the
expected value.

| # | What was measured | Reading | Units | Instrument # | Where on the target | Attempt kept? | Reason if discarded |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | | | | | | | |
| 2 | | | | | | | |
| 3 | | | | | | | |

## 6. Calculated values

Every one of these states what it was calculated from, by reference to the raw
rows above.

| Quantity | Value | Calculated from | Tool or arithmetic that produced it |
| --- | --- | --- | --- |
| | | | |

## 7. Commands run, and what they returned

Paste the command and its exit code. Report lines go in verbatim - a paraphrase
of a tool's own words is a second claim about the same measurement.

```sh

```

Exit code: ____

```text

```

## 8. Artifacts written

| Path | New or existing | Hash or size |
| --- | --- | --- |
| | new | |

Nothing already on disk was overwritten: yes / no.

## 9. Decision

| Field | Value |
| --- | --- |
| Criterion, as written before the readings | |
| Result | pass / fail / inconclusive |
| Which part of the criterion was met | |
| Which part was not | |
| Instrument resolution vs the margin | |
| What this does and does not settle | |

## 10. Unit state left behind

`python3 tools/pika_state.py` at the end, pasted, not summarised.

```text

```

| Field | Value |
| --- | --- |
| Mode left in | |
| Gates | |
| Exposure | |
| Matches the state found in section 2 | yes / no |

## 11. What was learned that the protocol did not predict

Anything that surprised, in the words that would be useful to whoever runs this
next. This section is not optional after a pass: a pass where the protocol was
wrong is still a protocol that needs fixing.

```text

```

---

# Experiment sheets

Fill in the sheet for the experiment being run, on top of sections 1-11 above.

## BENCH-01 - lateral scale

### Distance, as read from the rig's reference plane

| Reading | Value (mm) | Instrument # |
| --- | --- | --- |
| Card distance, as read | | |
| Deviation from the nominal placement | | - |

The span is scored at the **as-read** distance, not the nominal one.

### Height mark

| Field | Value |
| --- | --- |
| Capture used to place the mark | |
| Row the mark ended up at | |
| Distance from the principal row (487.49), in rows | |
| Within 100 rows | yes / no |
| Predicted span at that row, from the protocol's table (mm) | |

### Span readings, line centre to line centre, at the marked height

| # | Reading (mm) | Instrument # | How the line centres were judged |
| --- | --- | --- | --- |
| 1 | | | |
| 2 | | | |
| 3 | | | |

Spread (max minus min): ____ mm. If this exceeds 1 mm the run is inconclusive
until the spread is explained, whatever the tool exits.

### Squareness check

| Reading | Height relative to the mark | Span (mm) |
| --- | --- | --- |
| 1 | about 50 mm above | |
| 2 | at the mark | |
| 3 | about 50 mm below | |

### Gap pattern, used to name the lines

| Gap | Predicted (mm) | Measured (mm) |
| --- | --- | --- |
| line-0^line-1 | 14.847 | |
| line-1^line-2 | 14.552 | |
| line-2^line-3 | 14.439 | |
| line-3^line-4 | 14.493 | |
| line-4^line-5 | 14.758 | |
| line-5^line-6 | 15.210 | |

Pattern matches the prediction: yes / no. Which physical line is `line-0`: ____

### Scoring

| Field | Value |
| --- | --- |
| `--lateral-span-mm` passed | |
| `--lateral-distance-mm` passed | |
| Predicted span reported by the tool (mm) | |
| Measured span (mm) | |
| Error (mm) | |
| Error fraction | |
| Status | consistent / inconsistent |
| `intrinsics_focal` | |
| `implied_focal` | |
| Exit code | |

## BENCH-02 - sweep taken by the tool

Session directory: `captures/________`  Exit code: ____

| Placement | Requested (mm) | Tape reading (mm) | Deviation (mm) | Tracks | Observations | Pattern mean | Control mean | Control correlation | Status |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| | | | | | | | | | |
| | | | | | | | | | |

Illumination read-back identical across the sweep: yes / no.
Fit status: validated / not validated. Worst holdout error: ____ mm against
____ mm tolerance.

## BENCH-03 - the 150 mm dropout

| Cell | What changed | Tape (mm) | Lines traced | Identities present | Missing line absent or faint | Picture | Kept? |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A | baseline repeat | | | | | | |
| B | exposure | | | | | | |
| C | card height | | | | | | |
| D | card angle | | | | | | |
| E | room lamp | | | | | | |
| F | settle time | | | | | | |

Cause named: ____________ Reverted and the dropout returned: yes / no.

## BENCH-04 / BENCH-05 - shaped targets

Nothing goes in this sheet until the four pre-registration items in the protocol
are written down. Until then, this is what has to be filled in first:

| Item | Value | Instrument # |
| --- | --- | --- |
| Target dimensions, measured independently | | |
| Acceptance metric: deviation allowed (mm) | | - |
| Acceptance metric: fraction of samples inside | | - |
| Rejection test fed in, and expected refusal | | - |
| Directory kept separate from calibration inputs | | - |


---

## BENCH-06 - the cable pulled mid-stream

The script records its own evidence; this sheet records the verdict, the
timings and the things only the operator knows. Paste nothing from memory.

### Attempt log (one row per attempt, including the ones thrown out)

| # | Wall time | Pulled during stream? (y/n/late/never) | Session status | Traceback? | Verdict line | Exit code | Kept? |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | | | | | | | |

### Timings (from `pull_record.json`)

| Field | Value |
| --- | --- |
| Session length before it ended (s) | |
| Seconds until the unit was back on the bus | |
| Seconds until the node was openable (udev included) | |

### Unit state after the replug (from the post-audit in the same file)

| Gate | Value | Readable |
| --- | --- | --- |
| 3 | | |
| 6 | | |
| 152 | | |
| 153 | | |
| 156 | | |
| 157 | | |
| 158 | | |
| 219 | | |
| 221 | | |

| Field | Value |
| --- | --- |
| Work mode after replug | |
| Work mode before (pre-audit) | |
| Mode put back by hand? (command, if so) | |

### Criterion check (fixed in the protocol before the pull)

| # | Criterion | Held? | Evidence |
| --- | --- | --- | --- |
| C1 | session ended `device-gone`, no Traceback | | `session_log.txt` line |
| C2 | every gate read, every gate 0 | | post-audit table above |
| C3 | script exited 0 | | attempt log |

### What only the human can record

| Observation | Note |
| --- | --- |
| Anything about the pull itself (port, cable, how it came out) | |
| Any behaviour the script did not predict | |

The caveat the script prints and this sheet repeats: the audit speaks to the
unit only after it re-enumerated. Nothing here measured what the emitters did
between the pull and the replug.
