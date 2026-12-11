# Revopoint POP4 USB Protocol — Reverse Engineering Notes

Status: **Phase B in progress.** Device identified and enumerated
2026-07-16 with a physical POP4 connected. Key finding: the POP4 is a
**UVC/HID composite device**, not a proprietary bulk-transfer device — see
"Step 1" and "Step 3" below. This changes the implementation plan (see
bottom of this doc).

## Line stereo: the fragment stage generalizes off the rotation set (2026-12-11)

The fragment stage and the two gates were swept over ten captures beyond
rec 02/09/10 (means built from `debug_logs/*/frames-NN-*` with
`exposure_slot` as the camera tag - verified byte-exact against
`scratchpad/live_avgs/recNN_*.bin`; bench `scratch_generalize`).

**Observed - coverage tracks scene quality, not the gate.** Laser-on
captures: 0.60, 0.64, 0.70, 0.77, 0.87, 0.88, 0.95 (rotation set 0.88-0.89).
Dark captures behave as they should: one with no laser at all (frame max
19) stays at 0.00, one with only ambient streaks (max 42) at 0.20. One
capture has an asymmetric projection - box stripes reach the left camera,
cylinder stripes the right - and the engine matches only the tracks with a
right-side counterpart (0.33) instead of fabricating the rest.

**Observed - fragment claims fire where the surface test passes, and
nowhere else.** Claims on 4 captures (L1->R0; L2->R2, L7->R6, L10->R9;
L18->R3; L6->R4), each re-projecting through the factory calibration at
0.09-0.45 px with depths on their band's median (e.g. 210.3/212.2 mm in a
205-212 band; 136.4 in a 132-138 band). The 0.87 capture made no claim.

**Unresolved:** the 0.60-0.70 captures were not dissected - whether their
coverage ceiling is scene complexity, laser reach or pairing is open.

## Line stereo: fragment claims on unclaimed ridges (2026-12-11)

The two unmatched short lines in the stage figure (tr4, tr7 - shadow-edge
fragments of real lines, ~33-41 samples) stayed unmatched at every floor
until the fragment stage. Two threshold variants were measured and rejected
before the one that works:

**Observed - a lowered floor in the regularizer's table displaces full
tracks.** With `min_pair_matches` 12 in the depth table, shadow fragments
entered and the band chain preferred them: tr4->R1 said 160.9 mm while
tr1->R1 on the same ridge said 205.5 mm; tr1 and tr3 went to 0 matched,
coverage 0.85 -> 0.68-0.82 on recs 02/09/10. Their depths are wrong but
in band, so an in-band share gate cannot drop them - measured, every
assigned sample of every pair is in band (the pair DP only assigns samples
that triangulate), the share is 1.0 everywhere.

**Observed - a per-ridge "strongest pair wins" agreement gate is worse.**
Excluding any pair whose depth contradicts the strongest pair on its right
ridge (within `band_jump_mm`) dropped coverage to 0.43-0.54 and broke the
curved/flat synthetic gates: a long wrong track can carry more samples on
a ridge than its true owner (tr12's spurious pair on R5 outnumbered tr5's
genuine one), and curved scenes vary more than 25 mm per ridge legitimately.

**What works: an unclaimed-ridge fragment stage.** A left track the
regularizer left unassigned may claim a right ridge only if (a) no assigned
track uses it, (b) the pair carries >= 12 corroborated samples with >=
0.85 of them in the depth band, and (c) the pair's depth sits within
`band_jump_mm` of the median depth of the band's already-matched lines. The
surface test is what makes the lowered floor safe: a fragment's triangulation
landing off every surface in its band means the pair is a guess.

**Observed - result on recs 02/09/10.** tr4->R6 (212.3 mm) and tr7->R8
(212.2 mm) match on all three records; coverage 0.88/0.88/0.89; both new
matches re-project through the factory calibration at 0.13-0.40 px (same
residuals as the full tracks). tr10 stays unmatched on purpose: its pairs
to unclaimed ridges triangulate at 156/180 mm while its band lives at ~210,
so (c) rejects them. 230 lib tests green.

## Line stereo: the -33 mm mid-chain mispair is a pairing error, not calibration (2026-12-11)

The live rec 09 reconstruction puts tracks 5/8/10 ~33 mm closer than tracks
0/1/12 on what looks like one background wall. Two candidate explanations
were tested with **factory calibration values only** (the device's own
parameter store; no bench fit, no custom calibration) and the distinction
is now made:

**Observed — the factory calibration is exact on this scene.** Re-projecting
the matched right pixels with the store's intrinsics and extrinsics
reproduces the engine's triangulation to 0.01 mm and re-projects the wall
tracks onto their own right pixels at 0.5 px rms (tr0/tr1) and 2.4 px
(tr12). The store's second, unused model pair differs in focal length by
0.8% (~1.6 mm at 200 mm), an order of magnitude too small to matter.

**Observed — the mispaired tracks sit ~90 px off the wall plane.** For each
match, the right column where the left ray meets the tr0/tr1 wall plane is
~89-93 px away from the matched right pixel for tr5/8/10 (vs ~0 for
tr0/1). +90 px lands on the *next* right ridge group (tr5->R5's columns,
tr8->R9's, tr10->R10's): the mid-chain is off by one right ridge, i.e. a
track-assignment error, not a ray error.

**Derived — why the regularizer accepts it.** The left camera never traced
tr3's upper fragment (the box occludes it), so the right camera's upper
ridge set carries ridges whose left counterpart is untraced; the monotone
one-to-one DP can only slot tr5/8/10 onto ridges that *do* exist, and the
depth-roughness term prefers the wrong chain because that chain is smooth
among itself. The epipolar gap gate cannot see it: the rays still intersect
(a gap of 0.04-0.07 px), just at the wrong depth.

**Resolved 2026-12-11 (same day), engine-side.** The depth table showed the
true partners were present and usable all along (tr5->R5 210.7 mm, tr8->R9
212.6, tr10->R10 214.9 - the wall plane continued 203->205->...->215 through
them). What forbade them was the *global* monotone one-to-one chain: the
lower box lines interleave the upper wall lines in left column order
(tr6 follows tr5 on the left) while the right camera orders the same lines
differently (tr6's true partner R4 sits left of tr5's true partner R5), so
the true pairing is not globally monotone and the monotone DP's only
feasible chain was the zig-zag. Fix in `pika_line_stereo.rs`: cluster left
tracks into surface bands by trace start (gap > `band_split_rows`), run the
continuous regularizer globally, and re-solve only the bands whose chain
steps more than `band_jump_mm` between neighbouring lines (the jump is the
signal that surfaces interleave); a re-solved band's claims yield a right
ridge already used by a kept band, unmatched left tracks stay unmatched.
Per-band regularisation alone was tried first and rejected: on the lower
band it preferred two 145 mm stub-plane ridges (2 mm spread) over the true
box lines (4 mm spread) - smoothness alone cannot name the surface.

Verified with factory calibration only, recs 02/09/10: per-track median
depths now agree across records to <=0.4 mm (wall 203.1-203.3 / 204.8-205.5
/ 209.1 / 210.2-210.7 / 212.5-212.6 / 213.3-213.7; box 195.5-199.6), the
177-180 mm zig-zag and the 145-150 mm stub chain are gone, coverage rose
0.76 -> 0.85-0.87, and 230 lib tests pass including a miniature of the
failure (`banded_assignment_keeps_wall_lines_on_the_wall_across_surfaces`).
tr10's true right ridge is untraced on the right (occlusion shadow), so
tr10 now stays unmatched - left unmatched, never guessed at.

## Creality Pika: the projector answers, over an Orbbec protocol that is not the POP 4's (2026-11-20)

First protocol work on a second scanner. A Creality Pika (`2bc5:0c0b`) was
attached and driven from Linux. Nothing here transfers to the POP 4, and
nothing here is wired into the app yet — see "What is not built" at the end.

**Observed — the scanner.** `lsusb` reports `2bc5:0c0b` "Orbbec 3D Technology
International, Inc Creality Pika": two UVC capture functions plus their
metadata pairs, and a HID interface. sysfs lays it out as interface 0 →
`/dev/video2` (capture, `index 0`) + `/dev/video3` (metadata, `index 1`), and
interface 2 → `/dev/video4` + `/dev/video5`. Those numbers are not stable
across re-enumeration, so they are read from sysfs (`device/uevent`'s
`PRODUCT=`, `index`, and the `<busid>:<config>.<interface>` device directory).
Note sysfs writes the ids without leading zeros — `2bc5/c0b/419`, not
`2bc5/0c0b/419` — which silently breaks string matching that assumes four
digits.

**Observed — the control channel is a framed Orbbec packet, not the POP 4's
selectors.** The vendor XU (unit 4, selector 2, on the interface-0 capture
node, payload length negotiated to 64 bytes) carries:

    request  : magic 'MG' (0x4D47), sizeInHalfWords, opcode, requestId, payload
    response : magic 'BR' (0x4252), sizeInHalfWords, opcode, requestId, errorCode

Opcodes seen working: 1 GET_PROPERTY, 2 SET_PROPERTY, 5 heartbeat, 0xFE
protocol version. GET's payload is the uint32 property id; SET's is property id
+ int32 value; a GET reply carries current, max, min, default and step as five
int32s.

**Observed — the framing detail that cost the most time.** `sizeInHalfWords`
counts the **payload only**: 2 for a GET, 4 for a SET, 0 for a heartbeat.
Counting the whole frame (6 and 8) makes every request come back
`INVALID_REQUEST`. It reads like the correct thing to do, and it was the single
blocker. It is now pinned in `tests/test_python_tools.py`
(`PikaProtocolTests`) so it cannot come back — the same role
`tests/test_pop4_protocol.cpp` plays for the POP 4.

**Observed — POP 4 selectors are inert here.** Writing XU selectors 1, 2, 3, 7
and 10 (the POP 4's enable/settings/lights selectors) is accepted and changes
nothing observable. The two scanners share a UVC transport and nothing else.

**Observed — this firmware is v1: there is no "start stream" property.**
`OB_PROP_START_DEPTH_STREAM` (126) and `OB_PROP_START_IR_STREAM` (127) answer
`INVALID_REQUEST`. Activation is not a stream-start command; it is writing the
illumination properties.

**Observed — the illumination properties.** Gates (0/1): 3, 6, 152, 153, 156,
157, 158, 219, 221. Modifiers: 98, 178, 179, 192 (192 takes 0..6). IR exposure
is property 2026, reported by the device as 10..3000, step 10, default 1000.
Writing a property to the value it already holds answers `DEVICE_BUSY`, so
redundant writes must be skipped — they are not harmless.

**Observed — the work mode pins prop 192, and that is why a restore of it is
refused.** The inconsistency noted below (192 accepted in one run, refused in
the next) has a cause: prop 192 is writable only in the work mode that owns the
pattern. In `Speckle Scan` the unit holds 192 at 6 and refuses every other value
— `SET 192 = 0` answers `UNKNOWN`, `SET 192 = 1` answers `DEVICE_BUSY`, and the
value never moves — while in `Laser Lines Scan` the same writes to 0, 1, 4 and 6
all answer OK and read back what was written. The error code varies but the
refusal does not, so the code is not the signal; the work mode is. Gate 152 is
pinned the same way: `SET 152 = 1` answers `DEVICE_BUSY` in `Speckle Scan` and
reads back 0, while gate 3 and gate 158 are accepted there. No gate unlocks 192:
it was tried with 3, 6, 156, 158 and 221 held at 1 and with 152 and 219, and
every attempt was refused. Two consequences for tooling. A preset that writes 192
or 152 only works in the work mode that owns them, so a run must be in that mode
or must not expect the write to land — `mixed-blue` (192=4, 3, 152, 158) still
lights a unit in `Speckle Scan`, but through gates 3 and 158 only, with the
pattern staying at the mode's own 192=6 rather than the requested 4. And a
baseline captured in one work mode can be unrestorable in another: reading 192 as
0 while in `Laser Lines Scan`, switching to `Speckle Scan`, then restoring 0 is
refused by design. Restoring the illumination before the work mode is the order
that avoids it. What actually matters for a clean bench is whether a *gate* was
left non-zero — that is light — so the tools now report what is left off its
target and say which kind it is, rather than calling any leftover "the unit may
be lit".

**Observed — whether a preset lights depends on the device's state, so a lit
run has to verify its own light.** The same `mixed-blue` write that produced
saturated pixels (max 255) in one session produced a max of 38 in the next, and
`SET 192 = 6` was answered with an unnamed error code in one run and accepted in
the one after it. Gates read back 0 after a run that had written them 1, with no
error on the write. An ignored exposure write is not reported either: while
every gate is off, `GET 2026` answers a degenerate range (cur 0, max 1, min 0,
default 0, step 1) instead of the real 10..3000, and `SET 2026 = 2000` inside
that window answers OK without taking effect. Moving that write to after the
gates was tried and changed nothing, so the degenerate range is recorded as
observed and not as a fix. What does hold is reading the frames back:
`pika_capture.py` prints the cluster gap against the cluster noise for every
uncompressed run and says in words when the levels are one band, so a run that
did not light cannot be mistaken for one that did.

**Observed — the projector lights up, measured.** With preset `mixed-blue`
(192=4, 3=1, 152=1, 158=1) and exposure 2000, at 1280x960 GREY @ 30 fps:
mean 36.8, max 175–255, ~137 000 pixels above 50. Local pattern contrast
(std of the image minus its own 5x5 box mean — the measure that ignores
auto-exposure drift) is **5.9–6.0 lit against 0.5–1.1 dark**, a 5–10x
separation. Laser lines and a speckle grid are visible in the frame.

**Observed — settling is symmetric and it is measured from stream start, not
from the write.** Writing the gates and then streaming gives this per-frame
sequence over 30 frames: frames 0–3 still show the *previous* state (the
emitters persist ~0.15 s after being cleared), frames 4–7 dip to dark
(contrast 0.5–3.6), and from frame 8 on it is rock steady (mean 36.8–37.9,
contrast 5.9–6.0). So: skip the first ~8 frames of any capture, and expect a
similar blind window after turning the projector off. Capturing only ~12
frames straddles the dip and gives a misleading median — that mistake produced
a "the projector did not light" reading during this session which was an
artefact of the sample window, not a device fault.

**Observed — replies must be matched on requestId, not just read.** A UVC XU
transfer that fails after the request has reached the device leaves that
request's reply sitting in the device's out queue. The next `GET_CUR` reads
*that* reply and reports some other property's value, with no error at all. It
showed up as a restore pass printing `restore 158 1000 -> 0` — the 1000 being
the exposure, not gate 158 — and as the exposure silently not being restored.
Matching the reply's `requestId` against the request's and draining until they
line up fixes it; `PikaReplyMatchingTests` covers it with the ioctl layer
stubbed. This is the kind of fault that reads as a wrong property table rather
than a transport bug, so it is worth stating plainly.

**Observed — the frame rate must be negotiated.** Without an explicit
`--set-parm` the device falls back to its lowest discrete interval and the
projector does not behave as it does at 30 fps.

**Observed — which UVC function is which comes from the kernel's card string,
not from topology.** Both functions share one device, one serial and one bus
address, and the interface numbers say nothing. `VIDIOC_QUERYCAP` returns
`"Creality Pika: Creality Pika De"` and `"Creality Pika: Creality Pika RG"`;
`De` is the infrared camera, `RG` the colour one. Nothing else on the bus
distinguishes them.

**Observed — the De camera streams whole frames at every rate tried, two
buffers per frame period.** GREY 1280x960, exactly 1228800 bytes a buffer, at
30, 60 and 120 fps. Consecutive kernel timestamps alternate a ~3.1 ms gap and a
longer one, and the **pair** period equals the negotiated frame period:
3.1 + 30.2 ms at 30 fps, 3.1 + 13.5 ms at 60 fps, 3.1 + 5.2 ms at 120 fps. So
the De function delivers two full buffers per frame period at every rate —
about 240 buffers a second at 120 fps — not one. Every buffer of a test run
hashed distinct, so they are not duplicates. With the emitters off the two
buffers of a pair are indistinguishable (mean 15.96–16.11, max 17), which is why
saying what they *are* needed the projector driven — the next entry settles it.

**Observed — the two buffers of a frame period are two exposures: one
pattern-lit, one ambient.** Driven with gates 3 and 152 and modifier 192=6 at
exposure 2000, the buffer levels split into two tight clusters — 16.0 and 22.8,
a cluster gap of 6.66 against cluster noise of 0.03 — and **20 of 20 frame
periods hold exactly one buffer from each cluster**. `mixed-blue` gave the same
structure in a session where it took (levels 21.4 and 25.1, 19 of 19 periods,
brightest pixel 255). With the emitters off the same statistic finds one band
(gap 0.02 against noise 0.01) and the two buffers cannot be told apart, which is
the control that makes the lit reading mean anything: counting "one bright and
one dim per period" without the gap-to-noise comparison is worthless, because
splitting a band of pure noise at its midpoint also puts one buffer either side
of it in every pair.

The difference is spatially localized, not global. Subtracting the ambient
buffer of a pair from the lit one puts 13.5% of pixels more than 20 levels
apart, and those pixels sit in columns 192–704 of 1280 spread over the full
height — a projected band crossing the frame, not the whole scene brightening.

Two consequences for a pattern sequence. The pair has to be counted by
**timestamp gap, never by index parity**: one dropped buffer shifts every later
pairing, and dropped reads do happen. And the **order within a period is not
fixed** — one run gave dim-then-lit in 20/20 periods, another lit-then-dim in
17/19 — so a consumer classifies each buffer by brightness, not by its position
in the pair.

**Observed — the RG camera's YUYV is negotiable and unusable.** It accepts
YUYV 1280x960 and declares `sizeimage` 2457600, then delivers payloads of
44011 to 300000 bytes that are not JPEG and are not whole frames. MJPG on the
same node delivers complete 1280x960 JPEGs — SOI `ffd8ffe0` through EOI `ffd9`,
SOF0 saying 1280x960 — of 45884 to 458841 bytes. So MJPG is the default for
this camera, and the tool now reports short frames for uncompressed formats
rather than writing out truncated data silently.

**Observed — the metadata node carries 22-byte records, in bursts, not one per
frame.** Format `UVCH`; packets of 66 to 418 bytes — 3 to 19 records — differing
between buffers at a stride of exactly 22 bytes. Each record opens with a u64
clock in **nanoseconds**, and it is the *same clock as the kernel's*: a record
reading 38512717588269 sits on a buffer whose kernel timestamp reads
38512717587 µs — the same instant to the microsecond. Records arrive in bursts
of a few to about a dozen spanning 2–4 ms, gaps inside a burst of 0.03–1 ms and
gaps between bursts up to ~30 ms. The count attached to a buffer is not stable
across rates (11 at 30 fps, 4 at 60 fps, 11–12 at 120 fps) and the overall rate
is not constant either (212/s, 530/s and 231/s over three runs). So a record
count is neither a frame counter nor a pattern counter, and correlating records
to buffers by count is unsound — the record clock is the only trustworthy link,
which is why the tool stores the records verbatim with their clocks. The seven
u16s after the clock were left unnamed, which was the right call at the time: a
later entry names them, and they are not seven independent fields — six of the
seven are the bulk payload header the bulk-IN stream carries.

**Observed — restarting a capture within about a second of the last one fails
with EBUSY** on `VIDIOC_REQBUFS`, and succeeds a moment later; the kernel is
still tearing the previous stream down. Retried now, because otherwise a second
run of the tool looks broken.

**Observed — `v4l2_format`'s union is pointer-aligned, so it sits at offset 8,
not 4.** Writing the pixel format at offset 4 makes `S_FMT` appear to succeed
while returning a shifted struct (`1280x1280`, a fourcc of `\x03\x00\x00`).
`v4l2_streamparm`'s union, by contrast, is at offset 4. The two differ because
`v4l2_window` contains a pointer. Both offsets are now asserted in the tool and
pinned in `tests/test_python_tools.py` (`PikaCaptureTests`), along with every
struct size the ioctl numbers are derived from — a struct that drifts from
`<linux/videodev2.h>` otherwise shows up as an unexplained `ENOTTY`. (Related:
`VIDIOC_G_PARM`/`VIDIOC_S_PARM` are 21/22, not 22/23.)

**Derived — activation sequence.** Read every gate/modifier, zero the ones that
are on, write the chosen gate/modifier combination, keep the device alive
(heartbeat/keep-alive property 225), then stream and discard the first ~8
frames. Put everything back on exit, and put the emitters to 0 rather than to
"what was found" if a previous run died mid-session — otherwise the dirty
state becomes the baseline and the scanner stays lit.

**Inferred / unknown — say it plainly.**
- *Which gate is which emitter is not established.* The names (`laser1`,
  `ir-white`, `rgb-white`, `long-range`) are inherited from the reference
  project's `illumination.py`. Only `mixed-blue` has been measured bright here.
  The colour camera has not been used to confirm any colour, so "blue" is a
  label, not a measurement.
- *No depth.* Nothing decodes the Pika's images to metric depth, and no
  calibration has been read from it. Lighting the projector is not scanning.
- *The HID interface is unexplored* beyond the fact that it exists.
- *Firmware version and the property table beyond the ones listed are unknown.*
- Whether the 0.2 s settling is constant across units and temperatures is
  untested — one unit, one session.

**What is not built.** `tools/probe_pika_protocol.py` and
`tools/pika_capture.py` are probes, not a driver. The capture path now exists
as a tool — it negotiates a format, streams the De or RG function with its
metadata, and writes `frames.raw` plus a `manifest.json` with per-frame offsets,
kernel timestamps and the raw metadata records. What it does not do is turn
those frames into depth: there is no decoder, no calibration read from the
device, and nothing in the app calls any of it. The app still cannot scan with a
Pika: it is recognised and named, and `gui_python/scanners.py` correctly keeps
it out of `DRIVABLE`. The next milestone is the pattern sequence and a depth
decoder, not more projector work and not more capture plumbing.

### The mapping from buffers to one reconstructable observation (2026-11-21)

Milestone 3 asks for the mapping from what arrives on the wire to the unit a
reconstruction consumes, and for replay that reproduces it. `tools/pika_replay.py`
is that mapping written as code, reading back what `pika_capture.py --out`
records. Stated in order:

1. **A buffer is not the unit; a frame period is.** The De function delivers two
   whole buffers per frame period. One observation is one period.
2. **Periods are cut by kernel timestamp gap**, with the threshold at half the
   negotiated frame period — the intra-period gap measured 3.03–3.42 ms at 30 fps
   against an inter-period gap of ~30.2 ms. Never by index parity: a dropped
   buffer shifts every later pairing.
3. **A period is an observation only if it holds exactly two whole buffers.**
   Two-buffer periods become observations; one-buffer periods are rejected as
   `incomplete-period`, three-or-more as `period-buffer-count`.
4. **Each buffer of an observation is classified as the device says, not as the
   scene suggests.** The fifth u16 of every metadata record carries an exposure
   tag in its **low bit**: 1 is the pattern-lit exposure, 0 the ambient one.
   Across every infrared capture on this bench the field takes exactly two values
   one apart (50082/50083 in one run, 50338/50339 in another) and the upper
   fifteen bits are constant within a run but differ between runs, so they are
   per-run state and only the bit is the label. The bit is right wherever
   brightness can tell the two buffers apart at all — 11 of 11 periods in one lit
   run, 15 of 15 across two runs, never once in disagreement — and it still
   separates them where brightness cannot: an unlit run sits at level 15.96–15.98
   with a max of 17, where the levels say nothing, and the bit splits every
   period. A period whose two buffers carry the same bit is left unlabelled.
   Brightness is kept as the control on the tag: where both speak and pick
   different buffers the run counts the disagreement rather than picking one.
   The level test itself is a two-cluster check, not a threshold — in the run that
   pins it (`--lit laser1`, 24 buffers at 30 fps) the levels sat at 24.48–24.50
   and 29.93–29.96, a cluster gap of 5.43 against cluster noise of 0.01, and 11
   of 11 complete periods held one of each; the order was dim-then-lit 9 times
   and lit-then-dim twice, which is why neither the level nor the tag is ever
   read off position in the pair.

   **Correction (2026-12-07, progress.md fourteenth): in laser-line mode the
   low bit identifies the CAMERA, not the exposure.** The two buffers of a
   period are the two IR cameras' simultaneous views of the DOE fan (bit0 and
   bit1), not a lit exposure and an ambient one. Measured: the line set follows
   the bit with zero exceptions across 150/200/350/400 mm and both cover runs;
   same-bit frames are pixel-identical whatever the camera tag (MAD 0.19
   against 0.18 repeat noise); and on the fan captures both bits are patterned
   at equal levels (flat-200: 16.7 vs 16.7, both with seven line peaks - an
   ambient buffer would be dark and lineless). The "lit/ambient" reading was an
   artifact of `laser1`, where the two cameras' levels happened to differ
   (24.5 vs 29.96); this entry's own evidence - the bit splits every period even
   in an unlit run where lit/ambient is meaningless - is explained by the bit
   being the camera. The camera tag (field 1) is a noisy per-frame label whose
   coupling to the bit inverts between captures and varies in tightness at the
   same distance; it is not a camera key.
5. **Metadata rides with the buffers and is correlated by its record clock**, not
   by any count: 30 to 38 records landed inside each of those 11 periods.
6. **Nothing broken is repaired.** A buffer shorter than the negotiated frame
   size is rejected as `truncated-buffer`; a timestamp that runs backwards marks
   both neighbours `out-of-order-timestamp` and they are excluded from grouping
   rather than absorbed — `group_frame_pairs` tests a gap against a threshold,
   and a negative gap passes it, which would otherwise turn a two-buffer period
   into a three-buffer one.

Replayed against the recording above: **24 buffers → 11 observations, 2
rejected** — buffers 0 and 23, each the half of a period that fell outside the
capture window. That is the same split the live report gave in the same session
("24 buffers -> 13 frame periods: 1-buffer x 2, 2-buffer x 11"), which is what
makes the recording usable as a stand-in for the device: the decoder can be
developed against `frames.raw` and get the same grouping it would get live.

What the mapping does **not** yet say, and milestone 3 still has to: what the
header's two trailing u16s count. The rest of the record is named now — it is the
bulk payload header with a host clock and a counter in front of it (see the
bus-side entries below), so field 0 is that counter and field 6 the header's last
u16; field 1 is the header's length and kind byte read as one u16 (3084 and 3340
are 0x0c0c and 0x0c0d, so the two values 256 apart *are* the kind byte's low bit,
and the rarer 3596/3852 are its last-of-group pair 0x0e/0x0f); fields 2 and 3 are
the two halves of the device's microsecond clock (the low half jumps by tens of
thousands between groups and by 10–30 within a period, while the high half ticks
every 65.536 ms — about once every four groups, not once per frame period as this
entry used to guess); field 4 is the state word the exposure tag comes from; and
field 5 is the header's other u16, which took 0, 4112 and 64248 (−1288 signed)
here and 0, 4113 and 4626 on the bus. Still open: how the lit and ambient
exposures relate to the exposure property, whether the device already produces
disparity or depth before any host reconstruction, and what a controlled scene
does to the pair. Those need the unit held still and targets on the bench.

### The same period read off the wire: the bulk-IN stream frames itself (2026-11-21)

The mapping above is what `pika_capture.py` sees after the UVC layer. The other
half is what arrives on the endpoint before any of that, and it is now read
directly: `tools/re_probe/pika_bulk_stream.py` walks the bulk-IN completions of a
usbmon capture and segments them. `captures/pika-laser-startup.pcapng` holds
64.431 s of one vendor laser scan on EP `0x81` — 356,763 completions, 991,453,184
bytes declared, 975,961,728 captured.

1. **The stream carries 12-byte headers, one every other completion.** Byte 0 is
   12, the header's own length. Byte 1 is a kind, 0x0c–0x0f. Bytes 2–5 are a u32
   microsecond clock. Bytes 6–7 are a u16 state word. Bytes 8–9 and 10–11 are two
   more u16s. A completion either opens with one or continues the chunk before it.
2. **The clock cuts the stream into groups.** It is constant across one group and
   steps ~20,100 us between the groups of one exposure. A steady group is 19
   headers over 38 completions that carry bytes: 155,648 bytes declared, 228 of
   them headers, so 155,420 bytes of payload, of which 152,988 were captured. The
   header stride — the distance between consecutive headers counted over the
   completions that carry bytes — is exactly 2 in 6,172 of the 6,410 groups: one
   8192-byte chunk of payload, carried by two 4096-byte completions.
3. **Two groups make one period, and the state word says which is which.** The
   state word takes exactly two values, 50082 and 50083, 3,205 groups each — the
   same pair the fifth u16 of the metadata records takes in the run that pinned
   the exposure tag, so the low bit is that tag here too. Pairing is by clock:
   the two groups of a period sit 10–30 us apart in clock, and 3,204 periods came
   out of 6,410 groups with only two rejects, both at the edges of the capture
   window. A period is 112 completions, 76 of them carrying bytes: 311,296 bytes
   declared (456 of them headers), 306,432 of them captured — and 311,296 is
   exactly what the arrival-gap cut reports (3,207 frames of >= 2 ms silence,
   311,296 declared bytes in 2,803 of them), which is what ties the two cuts
   to one another.
4. **Arrival order is not the pairing key, and the kind byte is not the tag.**
   The two groups of a period land 2–4 ms apart, and so does the group that comes
   next after them — which belongs to the *previous* period, ~20 ms earlier in
   clock. The lit exposure lands first in 1,155 of 3,204 periods. The kind byte
   has a low bit too, and it is tempting to read it as the tag: it is not. The
   first group of every one of the 3,204 periods has kind bit 0 (0x0c/0x0e) and
   its partner has 1 (0x0d/0x0f) — but on the metadata path the same control
   comes out the other way round, the first-arriving group of all 11 periods
   carrying bit 1. So the bit splits the two groups of a period from each other
   without saying which is which, and it is not a stable order marker across
   paths; the state word marks which of them is lit — and the two disagree in
   2,312 of the 6,410 groups. Reading the kind bit as the tag would be right 64%
   of the time and wrong the rest of it.
5. **The host's URB size changes inside one capture; the device's chunking does
   not.** 235,680 completions come from 32,768-byte URBs, each completing as two
   4096-byte completions plus one that carries nothing (114,709 such zero-length
   completions), and 6,374 from 16,612-byte URBs. The empty completions are kept
   and counted — dropping them hides that the host completes more URBs than the
   device fills — but the stride is measured over the completions that carry
   bytes, or it reports the host's URB size instead of the device's chunking.
   usbmon records 4096 bytes per completion, so 64 bytes of each of the 242,054
   byte-carrying completions are missing; the declared length is kept and the
   shortfall counted, and nothing is padded out to look whole.

The framing is pinned by tests, not by this prose. `tests/fixtures/pika/
laser-bus-framing.json` is 4,000 consecutive completions carved from the middle of
that capture (kernel timestamps, submitted URB size, declared and captured
lengths, and the 12 leading bytes of every header — no pixel payload), and
`PikaBulkStreamFramingTests` in `tests/test_python_tools.py` feeds those rows back
through the same segmenters the capture run uses: 72 groups, 36 periods, the
stride, the clock-vs-arrival control, the kind-bit control, and the reject reasons
(`no-header`, `partner-clock`, `same-exposure-slot`, `incomplete-period`) are all
asserted. Regenerate it with
`python3 tools/re_probe/carve_bulk_fixture.py captures/pika-laser-startup.pcapng
tests/fixtures/pika/laser-bus-framing.json 4000 150000`.

Not decoded: what the header's two trailing u16s count. Within a group the first
cycles 4626, 4626, 0, 4113 and the second advances by one every few headers; on
the metadata path the same two fields cycle 4112, 64248, 0 and advance about one
per record. That they are the *same two fields* is settled below; that they count
something, and what, is not.

### The metadata node carries these same headers: one framing, two paths (2026-11-22)

The open question at the end of the entry above — whether the De metadata records
are these headers read at another length — is answered yes, with a clock and a
counter bolted in front. `tools/pika_capture.py` keeps every metadata record of a
recording verbatim; `tools/re_probe/carve_bulk_fixture.py --records` carves them
into `tests/fixtures/pika/laser-meta-records.json` (399 records over 24 buffers,
53 KB, no pixels), and `pika_bulk_stream.py --records` runs the **same segmenters**
over them. All 399 decode with no adaptation:

1. **Bytes 10-21 are the payload header.** Byte 10 is 12 — the header's own
   length — in all 399, and the kind byte is 0x0c/0x0d with 0x02 marking the last
   header of a group exactly as on the wire: 21 of the 24 buffers end with exactly
   one last-flagged record, 3 with none. So a buffer's record run is a run of that
   group's headers, not all of them — the metadata node does not deliver every
   header the stream carries.
2. **Bytes 0-7 are a u64 nanosecond clock on the host's time base**, reading 0 to
   3,518 µs after the kernel timestamp of the buffer it arrived with (median
   1,499 µs). The records come as a burst spanning ~3 ms inside each buffer's
   window, so the clock shares the host's epoch without being the buffer's instant.
3. **Bytes 8-9 are a u16 counter** that leads the header's last u16 by 0 or 1 in
   392 of the 399 records, and by 2 or 3 in the rest.
4. **Bytes 12-15 are the device's µs clock, and it is not the host clock plus an
   offset.** Across the 24 groups the device clock advanced 400,840 µs while the
   host clock advanced 395,649 µs — 1.3% apart. Attaching a metadata record to a
   bus group by clock therefore needs a rate as well as an epoch; a fixed offset
   drifts by 5 ms in under a second.

What that buys is the cross-check the bus framing needed. Reduced to its header
half, each record is a transfer, and the segmenters cut the 399 records into **24
exposure groups — one per buffer**, each group's records sharing one device clock
and one state word (50338/50339 here against 50082/50083 on the bus, which is why
the tag is read from the low bit and never from the word), and pair them into
**11 periods with 2 rejects**, both at the edges of the window. That is the same
11-and-2 the live replay counts from arrival gaps alone, reached from the device's
clock instead — the two halves of the mapping now agree on one recording rather
than on two.

It also settles the kind-bit control the other way round. On this path the
first-arriving group of all 11 periods carries kind bit 1, and both bits turn up
on both tags (9/9/3/3 across the 24 groups). The bit splits the two groups of a
period from each other and says nothing about which is which.

`PikaMetaRecordFramingTests` asserts the byte-10 identity, the clock
relationship, the counter lead, one group per buffer, 11 periods and 2 rejects,
the kind-bit control, the two clocks' rate difference, and that a fragment which is
not a whole record is reported rather than invented. Regenerate with
`python3 tools/re_probe/carve_bulk_fixture.py --records /tmp/pika_rec/manifest.json
tests/fixtures/pika/laser-meta-records.json`.

### One packet per buffer, every buffer tagged, and the phase is the device's (2026-11-25)

The engine had only just started reading the metadata node at all — its opener
insisted on a record width and the Pika's metadata node is a UVC payload-header
stream that reports `bytesperline == 0` with a `buffersize` of 10,240, so the
node was refused and every period went unlabelled. With the opener fixed, a run
straight off the two nodes (`/dev/video2` capture, `/dev/video3` metadata, GREY
1280x960 at 60 fps, 4 s) says how regular the pairing actually is:

1. **One metadata packet per image buffer, sequence for sequence.** 426 buffers
   and 426 packets, both numbered 0..425. The sequence is a sound ownership key
   at this rate, and the record clock is only the sanity check the associator
   takes it for.
2. **19 records in every one of the 426 packets** — the same group length the
   bus-side entry counts (a steady group is 19 headers), arriving here whole
   rather than as the partial runs the 24-buffer recording carried.
3. **No packet disagrees with itself.** All 19 records of a packet carry one
   state word, so `tags.len() == 1` is not a near-miss condition in practice:
   0 of 426 packets were refused for conflicting tags.
4. **The window is not the limit at 60 fps.** Over 8,075 records the clock sits
   0 to 5,174 µs after its buffer's kernel stamp (median 1,496, p99 3,148), and
   none fell outside the 8,333 µs window the half-period at 60 fps gives. The
   3,518 µs floor in `MIN_ASSOCIATION_WINDOW_US` is what keeps 30 fps safe, not
   60.
5. **The state word is still exactly two values** — 50082 and 50083 — and its
   low bit splits **210 of 210** two-buffer periods into two different
   exposures. Cutting those periods by arrival gap gave 210 groups of two, 2 of
   one and 1 of four, over the same 426 buffers.
6. **The phase wanders, and that is the device.** The first buffer of a period
   carries slot 0 or slot 1 with no persistence: the slot changes 108 times over
   those 210 periods. This is the same thing the bus-side entry measured — the
   lit exposure lands first in 1,155 of 3,204 periods — now seen after the UVC
   layer instead of before it, and it is why nothing downstream may assume a
   stable first slot. `gui_python/tests/test_pika_hardware.py` used to assert
   that the phase could only move when a buffer was dropped; that premise is
   false, and the test now asserts the opposite face of the same fact — that
   both slots appear as a period's first buffer, which is what a label read off
   arrival order instead of off the device could not produce.

Field 4 is confirmed as the tag and field 1 is confirmed as not one: at 60 fps
field 1 alternates 3340/3084 (0x0c0d/0x0c0c, the kind byte) in lockstep with
buffer parity, which makes it look like the better discriminator over a short
run and is exactly the kind bit the entry above shows says nothing about which
exposure is which.

### Reading the calibration back (2026-11-21): the paging that works is a big enough control IN, not the offset field

`tools/pika_calibration.py` reads the factory calibration off the device. It is
read-only: the only opcodes it puts on the bus are 3, 17, 18, 26, 27, 28, 29,
30, 31, and the test suite asserts that no write opcode (2, 4, 19) appears in
any calibration request. Three things had to be settled before the bytes meant
anything.

**Padding is not content.** Every reply carries `sizeInHalfWords` at word 3.
The content is `sizeInHalfWords*2 - 2` bytes — the two header words — and
everything after that inside the URB is padding the device does not count. On
this unit the negotiated transfer is 64 bytes, so the 28-byte 4026 property
comes back with 34 bytes of padding behind it. Taking the whole transfer
appends bytes the device never declared, and a structure decoded from it grows
members that look plausible.

**A structure read is a three-step session, not one GET.**

| step | opcode | args | reply after the 4-word header |
| --- | --- | --- | --- |
| INIT_STRUCTURE_DATA | 29 | `prop:u32, 0:u32` | `cmdVer:u16, dataSize:u32` |
| READ_STRUCTURE_DATA | 30 | `prop:u32, offset:u32, size:u32` | `dataSize:u32`, then the bytes |
| FINISH_STRUCTURE_DATA | 31 | `prop:u32` | nothing |

The legacy single-shot `get_structure_data` (opcode 3, `prop:u32`) still
answers on this firmware and is kept as a fallback for when INIT is refused.
INIT opening a session means FINISH has to run even when the reply is too
short to use or a READ dies mid-property; leaving a session open hands state to
whatever touches the scanner next.

**Paging is per-property, and the offset field is not what pages it.** Measured
on the bench unit (interface 2, `xulength=64`, so our reader asks for 54 bytes
per READ — the middle column is the reader as it stood before the selector fix
below):

| property | INIT declares | what our reader got | what the app got |
| --- | --- | --- | --- |
| 4026 `OB_RAW_DATA_DEPTH_CALIB_PARAM` | 28 B | whole, one page | whole, one page |
| 4034 `OB_RAW_DATA_DEPTH_ALG_MODE_LIST` | 156 B | whole, three pages of 54 + 54 + 48, offset honoured | whole, **one** page |
| 4027 `OB_RAW_DATA_ALIGN_CALIB_PARAM` | 152 B | 54 B only — the offset is read but ignored, and every READ returns the bytes already served at offset 0 | whole, **one** page |

The middle column is what `tools/pika_calibration.py` recorded on 2026-11-21 and
what the earlier version of these notes called a device bug. It is not one. The
right-hand column is what the Creality app did in the same captures, and across
both 120 s captures it never once sent a `READ_STRUCTURE_DATA` with a nonzero
offset: every READ asks for the property's whole declared size
(`4024:22, 4026:28, 4027:152, 4034:156, 4035:224`), and the answer arrives on a
**1024-byte control IN**, not the 64-byte one our transport uses. The two paths
differ in two fields and nothing else:

| | our `XuTransport` | the app |
| --- | --- | --- |
| `bmRequestType` | `0xa1` | `0xa1` |
| `bRequest` | `0x81` | `0x81` |
| `wValue` | `0x0200` (selector 2) | **`0x0300` (selector 3)** |
| `wIndex` | `0x0400` (unit 4, if 0) | `0x0400` (unit 4, if 0) |
| `wLength` | 64 | **1024** |

The XU node therefore exposes a second selector on the same unit that answers
with the whole structure: the reply frame is `RBM` (`52 42 4d`) rather than the
`GM` the request carries, and the 4027 answer opens `64 30 bb 44` = 1497.5122,
the depth `fx`, with all 152 bytes following it in the same transfer. The device
answers all 152 bytes of 4027 in one page when it is asked that way.

**The descriptor says selector 3 is a real control, not an undocumented trick.**
The `VC_EXTENSION_UNIT` for unit 4 in the same capture is 26 bytes:

```
1a 24 06 04 a15157a5 c5f3 5e4a 8d5a6854b8fa2716 03 01 02 01 07 00
```

`bNumControls = 3`, `bNrInPins = 1` (source id 2, the processing unit),
`bControlSize = 1`, `bmControls = 0x07` — bits 0, 1 and 2 set, so selectors 1, 2
and 3 are all implemented on that GUID. `tools/probe_pika_protocol.py` hardcodes
`XU_SELECTOR = 2`, and `get_len()` therefore reports the length of *selector 2's*
control (64). `GET_LEN` on the others answers 512 for selector 1 and 1024 for
selector 3 (measured 2026-11-21, `pika_xu_selector_probe.py`).

That reframes the whole 54-byte paging story: it is not a device limit and not a
kernel limit, it is the wrong control being opened. `uvcvideo` registers XU
controls from `bmControls`, so selector 3 is reachable through the same
`UVCIOC_CTRL_QUERY` path the tool already uses — it was a constant and a
`GET_LEN` change, not a move to libusb.

**Confirmed on the bench unit 2026-11-21, through this repo's own ioctl.**
`tools/re_probe/pika_xu_selector_probe.py` asks `GET_LEN` on each selector of
unit 4 and then reads 4027 with the reply taken on each one in turn:

| reply taken on | `GET_LEN` | 4027 bytes back |
| --- | --- | --- |
| selector 1 | 512 | **152 — whole** |
| selector 2 | 64 | 54 |
| selector 3 | 1024 | **152 — whole** |
| selectors 4-6 | `no such control` | — |

Requests still go out on selector 2 in every row; only the reply path changes,
and the answer is truncated to whichever control it is read from. Selectors 4-6
failing outright matches `bmControls = 0x07`. The 152 bytes read this way are
byte-identical to the 152 in the capture fixture, so the capture and the live
device agree by two independent routes.

So the thing that was unreachable was a limit of our own read path, and the
"offset is ignored" behaviour is what happens when a READ asks for more than the
transfer can carry: the device serves the front of the structure and stops. Two
consequences, both checked against the fixture
`tests/fixtures/pika/laser-structure-reads.pcapng` and now against the device:

- The 98 bytes the earlier notes recorded as unreachable — the DE→RGB rotation,
  translation and both distortion vectors — are readable, and they decode: the
  rotation is orthonormal to 2.6e-8 (`det = 1.0000000057`), and the translation
  is (−19.3226, 0.1099, −1.6649) mm, 19.39 mm in all.
- Paging by offset is not the mechanism, so do not build a reader around it. The
  mechanism is a control IN big enough for the whole structure.
  `tools/pika_calibration.py` now calls `XuTransport.use_wide_reply()` before it
  pages: it takes the narrowest control that fits the declared size, which on
  this unit is selector 1 at 512 bytes. 4027 comes back 152/152 in one READ and
  4034 comes back 156/156 in one READ where it used to take three. `MAX_CHUNK =
  54` is now only the fallback granularity for a unit with no wide control, and
  the old "GET_CUR above 64 answers ENOBUFS" note is a statement about selector
  2 alone — asking a 512 or 1024 byte control answers fine.

Fabricating 152 bytes out of a 54-byte reply is still exactly the wrong thing to
do, and the reader still refuses to: with the reply stuck on a narrow control it
records `complete=False` with the 54 reachable bytes and says so. That guard
stays; what changed is that the bytes turn out to be reachable by asking
differently.

**Layouts, and what this unit reports** (the bytes below are from the captures,
decoded by `tools/re_probe/pika_fixture_extract.py` into
`tests/fixtures/pika/manifest.json`; `tools/pika_calibration.py` decodes the same
layouts off the live device and gets the identical values for 4026, 4027 and
4034 — `test_the_captured_structure_and_the_live_bytes_decode_identically` fails
if they ever diverge. These are the values off one unit, not a spec):

- **4026 — `OBDepthCalibrationParam`, 28 B**: `depthMode:u32`, then
  `baseline, z0, focalPix, unit, dispOffset:f32`, then `invalidDisp:i32`.
  This unit: depthMode 1, baseline −67.9075 mm, z0 0.0, focalPix 1497.5122 px,
  unit 1.0, dispOffset 250.0, invalidDisp 0. Two warnings ship with it and
  neither is cosmetic: `z0 == 0` means the SDK's disparity→depth equation
  (`zpd = z0`, G2AlgParamManager) gets no absolute scale from this field, and
  the negative baseline's sign convention is not established.
- **4027 — `OBCameraParam_Internal_V0`, 152 B, all of it**: each camera block is
  `fx, fy, cx, cy:f32` then `width, height:u16` — 20 B — depth first, then rgb,
  then distortion (8 f32 each) and the transform (rot 9 f32, trans 3 f32).
  Depth fx = fy = 1497.5122, cx = 518.15686, cy = 487.48758, 1280×960; rgb
  fx = 1485.0537, fy = 1485.6195, cx = 639.39404, cy = 479.35278, 1280×960.
  Depth distortion is all eight zeros; rgb is
  (0.123681, −0.815437, 1.021677, 0, 0, 0, 0.000175, −0.000112) — k1, k2, k3
  with p1/p2 unused, which is the shape a rational model takes, and the decoder
  accepts it without warning. The transform is the rotation above with
  trans (−19.3226, 0.1099, −1.6649) mm. Two things corroborate the offsets:
  depth `fx` is exactly 4026's `focalPix`, and the depth intrinsic is for
  1280×960, which is the `De` capture format the frames arrive in. A third
  corroborates the transform's position: a 19.4 mm DE→RGB baseline is the right
  order of magnitude for this body, and a rotation that close to identity says
  the two cameras are nearly parallel, which is what a structured-light unit
  this size would have to be.
- **4034 — 3 × `OBDepthWorkMode_Internal`, 52 B each**: `checksum:u8[16]`,
  `name:char[32]`, `optionCode:u32`. This unit: "Laser Lines Scan",
  "Speckle Scan", "Factory Calibration" — all optionCode 6.
- **4024 — `OB_RAW_DATA_D2C_ALIGN_SUPPORT_PROFILE_LIST`, 22 B**: read back
  whole; its layout is not evidenced by these bytes.

Decoded output is cross-checked before it is trusted: non-finite floats, an
implausible image size, distortion coefficients no distortion model would use,
a rotation that is not orthonormal, a structure shorter than its layout and a
record list that is not a whole number of records are all reported as warnings
rather than passed along as numbers. Two of those warnings came back with the
real bytes and are findings, not noise: `z0 == 0` and a negative baseline.
Each property is read twice by default and the hashes compared — a repeat that
comes back empty is reported as uncomparable, not as agreement.

**What that leaves open.** The 98 bytes are no longer missing, so the question
is no longer where they hide — the adjacent ids really are refused
(4036 `IMU_CALIB_PARAM`, 4037 `DE_IR_RECTIFY_PARAMS`, 4041
`DEVICE_EXTENSION_INFORMATION`, 4045–4047 `DUAL_CAMERA_PARAMS_0..2`, 4049
`OPENNI_DEPTH_PROCESSOR_PARAM`, all `INVALID_REQUEST` on both the INIT (29) and
the single-shot (3) route, probed read-only on 2026-11-21). The 152-byte read is
now a capability of our driver, not just a reading of the app's traffic:
`tools/pika_calibration.py` asks for it the way the app does and gets all 152
bytes back off the live unit.

What is still open is scope, not access. Re-reading each property twice in one
run gives byte-identical content, and the live values equal the ones carved out
of the app's traffic for 4026, 4027 and 4034 — that is what "factory-fixed" has
to mean before a decoder relies on it. Whether any of it holds across units is
untested: one unit, one session.

**The evidence is in the repository now.** `tools/re_probe/pika_fixture_extract.py
--set` carves the control transfers these claims rest on out of the gigabyte
captures into `tests/fixtures/pika/` — five pcapng files totalling 515 kB, still
readable by `pcapng_usb_extract.py` unchanged, with a `manifest.json` holding
each one's sha256 and the facts read back out of the written file rather than
copied from its source. `tests/test_python_tools.py`
(`PikaFixtureEvidenceTests`) asserts the mode-write checksums, the opcode-25
page map, the 4026 values and both its warnings, and that 4027 answers 152 bytes
in one page when asked with a 1024-byte control IN. Without those, every number
above could only be checked on the machine that captured it.

### The descriptor tree is in the same capture, and it is not the book's layout (2026-11-21)

`tools/re_probe/pcapng_usb_extract.py` now decodes the `GET_DESCRIPTOR`
traffic a usbmon capture already contains (`--descriptors`) and folds the HP
traffic into a property table (`--protocol`), so the shape of the device and
the shape of its traffic come out of one file instead of two. What the Pika's
tree says, read off `/tmp/pika-laser-startup.pcapng` (device 9, `2bc5:0c0b`,
bcd_device 0x0419, class 239.2.1 - a MIAC composite):

- **Two UVC streaming groups, not one.** The config is 763 bytes and 5
  interfaces, with two IADs - IF0+2 and IF2+2, both class 14.3.0. IF0 and IF2
  are the control interfaces (14.1.0), IF1 and IF3 the streaming ones. IF1
  advertises Y8 and MJPEG on endpoint 0x81, IF3 advertises YUY2, NV21 and
  MJPEG on endpoint 0x82; every frame descriptor is 1280x960, 13 intervals up
  to 120 fps on IF1 and 8 intervals up to 60 fps on IF3. IF4 is the HID
  channel (0x83 in, 0x01 out, interrupt, maxpacket 256). Which group carries
  the depth stream is not something the descriptors settle; they only say the
  scanner exposes two.
- **The frame descriptors are a vendor layout.** The book's `VS_FRAME` fixed
  part is 23 bytes: `bDefaultFrameInterval` as a u8 at 21, interval count at
  22. The Pika's are 26: the default interval is a u32 at 21 and the count is
  the byte at 25. Read with the book's offsets a 13-interval descriptor becomes
  three intervals plus a bit rate, and the rates printed are plausible - the
  bad kind of wrong. The decoder tries both readings and keeps the one whose
  count reproduces `bLength`, so a book-shaped capture still decodes.
- **The unit the traffic names is the extension unit on IF0.** Every HP frame
  goes to `wIndex 0x0400` - unit 4 - and unit 4 is the 26-byte 0x24/0x06
  descriptor, GUID `a15157a5-c5f3-5e4a-8d5a-6854b8fa2716` in byte order: the
  UVC Processing Unit GUID prefix with a vendor tail. The 0x24/0x0d entries in
  the streaming interfaces are 6-byte stubs with no GUID, so they are not the
  channel the traffic is on.
- **Requests and replies do not share a selector.** Requests are `SET_CUR`
  (0x21) with `wValue` high byte 2 - 369 of them in this capture. The answers
  come back on `GET_CUR` (0x81) under selectors 1, 2 and 3, the large
  structure pages on 3. Pairing a request with a reply from the same
  transaction, or filtering replies by selector, produces a table with no
  answers and no error saying so. The join is the u16 request id.
- **An opcode the probe tool does not name.** 162 requests carry opcode 25,
  every one answered on selector 3 - 768 bytes each except six that answer
  512. It is not in `tools/probe_pika_protocol.py`'s list (1, 2, 3, 5, 17, 18,
  19, 26, 27, 29, 30, 31, 0xFE), and it is not the 6 `READ_RAW_DATA` (18) that
  carry frame data. What it reads is settled further down, in *Opcode 25 reads
  a device-side parameter store* (2026-11-21).
- **Refusals the table makes visible:** `get 240` answers 0x0001 and
  `set 151` / `set 152` answer 0x0003, while other writes to the same
  properties in the same session succeed.

The scalar half agrees with what the app is seen doing on the bench: 2026
reports range 1000,3000,10,1000,10 and is walked 1500 -> 3000 during laser
start-up, 161 is walked down 20 -> 3, property 3 is toggled 0,1,0,1. Property
5's five range fields are float32 bit patterns rather than int32 (1195593728 is
50000.0f); the table prints them raw and says they are raw, because deciding
which properties are floats is a guess the capture does not settle.


### Opcode 25 reads a device-side parameter store, and the two start-ups are not one session (2026-11-21)

`tools/re_probe/pcapng_usb_extract.py` gained three views: `--timeline` (every
control transaction in order, HP frames decoded on the line, data endpoints
underneath on the same clock), `--streams` (when each data endpoint really
carried bytes, and every silence longer than half a second) and
`--compare OTHER.pcapng` (two sessions' transaction signatures diffed). Run
against `/tmp/pika-laser-startup.pcapng` and `/tmp/pika-speckle-startup.pcapng`
- both bus 2, device 9, `2bc5:0c0b`, 120 s, captured 2026-11-21 - they settle
what opcode 25 carries, and they show the two start-ups are not the same
session doing the same thing.

**Opcode 25 is `address:u32, sizeInHalfWords:u16`, and the reply is exactly
`sizeInHalfWords*2` bytes.** It carries no property id, which is why the
property table never showed it - and why reading its first word as one invents
151 properties that are really byte addresses. In the laser session the 162
requests touch 151 distinct pages in three contiguous runs: `0x400`-`0xc400`
(65 pages), `0x14000`-`0x18000` (22), `0x1e000`-`0x2a000` (64). They are 768
bytes each except six of 512, and the three runs cover 114,688 bytes with no
gap. 111 of the 162 reads come back all zero; 51 carry content, over 50
distinct addresses, and those 50 payloads are all different.

**The region is a parameter store, not an opaque blob.** ASCII names sit at
fixed page offsets: `spot_mode` at +76 in pages `0x400` and `0x1e000`,
`LAS_L_SCAN_CE` at +76 in `0x8400` and `0x14000`, `rclose_mode` at +453 in
`0x2200` and +605 in `0x20d00`, `Brown` at `0x400`+200, `0xd00`+74, `0x1300`+716
and `0x2200`+578, `COLOR` at `0x1300`+694, `XIR_R` at `0x2b00`+429, and `3.0.23`
and `B2608221623` at `0x400`+129 and +138. The names are fragments - the byte
before `rclose_mode` is not printable - and between them the bytes are float32
tables: page `0x700` is 766 non-zero bytes that read as a dense float32 array.
Two ranges carry the same names at the same offsets with different bytes, so
they are two instances of one record layout rather than a mirror: sliding one
range onto the other by `0x1dc00` makes only 13 of the 43 comparable pages
identical.

**It is not the calibration the structure reads already give.** No opcode-25
page appears verbatim inside the pages fetched for 4024, 4026, 4027 and 4035 by
opcodes 29/30/31, so this is a second window onto the device, not a copy of what
the structure reads return. What the region physically is - flash, RAM, a
parameter block - a passive capture cannot say. What *is* decoded now is the
framing around each record (below) and, past it, the payload itself: the bytes
are plain little-endian float32, not encoded, and they carry Brown-Conrady
camera models for `IR_L`, `IR_R` and `COLOR` plus two extrinsics per
`LAS_L_SCAN_CE` record - the IR_L->IR_R stereo baseline (67.8 mm) and the
IR->RGB vector 4027 also reports. `tools/pika_param_store.py`'s `camera_models()`
and `extrinsics()` read them out. What is *not* done is turning any of it into a
depth equation.

**The store is six records in the captured session, and their framing is located.** `tools/pika_param_store.py`
joins the answered pages into one address space and reads a header wherever a
u32 in `0x46447000`-`0x46447fff` (its third and fourth bytes are `DF`) is
followed 48 bytes later by a second magic in `0x46446000`-`0x46446fff`, with
`+0x18`-`+0x2b` zero and a total length that is a whole number of the inner
length past a 60-byte header. Six qualify. No page of float32 tables produces a
seventh - `DF` pairs are common in those payloads, which is why all four checks
are needed and why the count is stated as six rather than "at least six".

| address | magic | total | inner | × | name at +0x4c | 16 bytes at +0x3c |
| --- | --- | --- | --- | --- | --- | --- |
| `0x400` | `46447312` | 16176 | 8058 | 2 | `spot_mode` | `f799a35a…e2e6b6cc` |
| `0x8400` | `46447311` | 484 | 424 | 1 | `LAS_L_SCAN_CE` | `ccb405ac…fa1b14499` |
| `0xa400` | `46447314` | 5180 | 5120 | 1 | — | `bc68a6b9…79871442` |
| `0x14000` | `46447311` | 484 | 424 | 1 | `LAS_L_SCAN_CE` | `ccb405ac…fa1b14499` |
| `0x16000` | `46447314` | 5180 | 5120 | 1 | — | `68309db9…12d31142` |
| `0x1e000` | `46447317` | 24160 | 12050 | 2 | `spot_mode` | `f799a35a…e2e6b6cc` |

The offsets are measured across all six and are named here by position, because
the device's names for them are not known: magic at `+0`, a u32 at `+0x08` equal
to the record's total length, a u32 at `+0x0c` holding an address, `2` at
`+0x10`, a u32 at `+0x14`, zeros at `+0x18`-`+0x2b`, the second magic at `+0x30`,
`1` or `2` at `+0x34`, a u32 at `+0x38`, 16 bytes at `+0x3c`, the ASCII name at
`+0x4c`. The header is 60 bytes and `total = 60 + n x inner` exactly, for all
six - which is what makes `+0x08` and `+0x38` lengths rather than two numbers
that happen to divide.

Four of the six hold their own address at `+0x0c`. `0x8400` holds `0x14000` and
`0xa400` holds `0x16000`; each of those pairs shares a name and an inner length
but not bytes - the payloads differ in 191 of their first 520 bytes and 78
respectively, and the two headers of a pair differ only at `+0x04` and `+0x14`.
So they are not copies, and "backup" would be a guess: the tool reports the
address each header names and stops there. The 16 bytes at `+0x3c` do not track
the payload either - they match between `0x400` and `0x1e000` (different
lengths, different magic) and between `0x8400` and `0x14000`, but differ between
`0xa400` and `0x16000` - so calling them a payload hash would also be wrong.

**Four of the six are on the unit; the two that name another address were only in the session.** Read
directly over the XU control on the unit now connected, all 150 pages of the
default plan are answered at exactly the length asked for - 150 requests, 150
answered, no truncation, no refusal - in 150 uniform 768-byte pages spanning the
same 171,008-byte address range as the app's 151 mixed-size pages. The live plan
covers 115,200 bytes; the captured plan covers 114,688 bytes. Comparing the two
address spaces byte for byte: `0x14000`-`0x18000` and `0x1e000`-`0x2a000` are
**identical**, and the whole difference between the capture and the live read is
500 bytes, every one of them inside `0x8400`-`0x85e3` and `0xa400`-`0xb837` - the
two records that name another address. On the idle unit those two ranges read as
zero.

That much identity across 171,008 bytes is itself the evidence that the capture
and this unit are the same device, or provisioned identically; nothing in the
capture labels the serial. Taking that as settled, the six-record inventory is a
property of the captured laser session, not of the unit at rest, and the four
that survive are byte-stable across a vendor session and a later direct read - a
stronger statement than the capture's own repeat pass made, since that only
showed the region static within 18 seconds. What writes `0x8400` and `0xa400`,
and whether they are cleared or were never there before the app ran, is not
established: the capture has them and an idle read does not, and that is the
whole of it.

**The `+0x14` u32 is a timestamp, corroborated by a name in the store.** It is
1787387059 in four records and 1794230082 in the other two, 79.2 days apart, and
both parse as plausible UTC instants: 2026-08-22 08:24:19 and 2026-11-09
13:14:42. The name `B2608221623`, at `0x400`+138, reads as 2026-08-22 16:23 -
one minute after the first of those in UTC+8, the vendor's own zone. Two
independent fields agreeing to a minute is why this is recorded as a timestamp
and not another u32; it also means the 4-records/2-records split is two write
events rather than two devices, and the `0x14000`/`0x16000` pair is the later
of them.

**One payload has a shape worth recording, and no more.** The `0x16000`
record's 5120 bytes are 128 entries of 40 bytes, of which 7 are non-zero, and
each of those 7 carries four float32 in its first 16 bytes. Across the 7, three
of the four columns are monotonic (the fourth runs 36.4561, 36.3802, 36.2414 …
35.9759, 35.8496, 35.6731) and one is not. A table with a monotonic axis is what
a correction curve looks like, and that is as far as this goes: nothing here
says which axis it is, which of the six records the device reads for a depth
calculation, or what the values get applied to. Mapping the named records to
payload ranges has to come before any calibration claim.

**The reads are one sweep, and they bracket the mode switch.** 151 of the 162
requests land in a 1.05 s burst, t+38.720 to t+39.770; the other 11 are a second
pass over the `0x14000` block at t+56.378 to t+56.442, byte-identical to the
first pass, so the region is static and not a live register window. Around them:
the work-mode write (opcode 28, property 1043, "Laser Lines Scan", checksum
`0e73d8ce4f934fd38b0e813768728dc3`) at t+55.048, answered 4 ms later, and the
first bulk bytes on endpoint 0x81 at t+55.649. The sweep ends 15 s before the
mode is switched; the re-read follows the first frames by 0.7 s.

**The speckle session issues opcode 25 zero times**, and it does not do the same
thing on the UVC side either:

| | speckle capture | laser capture |
| --- | --- | --- |
| work-mode write | op 28 prop 1043 "Speckle Scan", ck `9ed3475390ade109c9fc1b2a1c71a771`, t+7.772 | op 28 prop 1043 "Laser Lines Scan", t+55.048 |
| negotiated | IF1 fmt1 (Y8) 12 fps then 2 fps, `wMaxTransferSize` 49152; IF3 fmt3 (MJPEG) 3 fps then 2 fps, 8192, `COMMIT_AND_WAIT` at t+8.028 | IF1 fmt1 (Y8) 5 fps, 49152, `COMMIT_AND_WAIT` at t+55.376 |
| data endpoints | 0x81 763,721,280 B from t+0.003; 0x82 58,409,975 B from t+8.317; 0x83 | 0x81 975,961,728 B from t+55.649; 0x83 |
| opcode 25 | 0 | 162 |

So the second streaming group is not decoration: in the speckle session the app
commits interface 3 and 58 MB arrives on endpoint 0x82, which the captured
config descriptor ties to IF3 (IF1 to 0x81, IF4 to 0x83 and 0x01). The laser
session never touches it.

**The commit block is 26 bytes in both directions, six more than UVC 1.1's
`video_probe_and_commit_control`.** The struct is the book's 20 bytes -
`bmHint:u16, bFormatIndex, bFrameIndex:u8, dwFrameInterval:u32, wHeight:u16,
dwBytesPerFrame:u32, wBitsPerSample:u16, bInterface, bEndpoint:u8,
wMaxTransferSize:u16` - and the six bytes past it are the ones the spec
reserves. The write that puts a descriptor's own default interval back (10 fps on
IF1, 3 fps on IF3) leaves those six zero; the write the stream actually runs at
carries `12 00 00 00 01 00` on IF1 and `1c 00 00 00 01 00` on IF3. What they
mean is not established; that they are per-interface and not random is. Reading
the block with one extra byte in front of `wMaxTransferSize` - which is what the
first version of this decoder did - puts `00 c0` where 49152 belongs and shifts
every vendor byte by one.

**The mode switch blanks the bus.** In the speckle capture endpoint 0x81 stops
for 2.509 s (t+6.139 to t+8.648) and the interrupt endpoint 0x83 for 0.851 s and
then 1.953 s, straddling the "Speckle Scan" write at t+7.772 and the IF3 commit
at t+8.028. A gap only means "no bytes on the wire": for a bulk endpoint that is
a stopped stream, for an interrupt endpoint it is nothing to report - the laser
capture's 0x83 gaps are regular 5 s silences in an otherwise healthy session.

One unit, one session each. The names, the addresses and the counts are what
this unit did in these two captures; none of it is a claim about what another
Pika will do.

### The colour node streams MJPG; the format it enumerates is a promise the firmware does not keep (2026-12-09)

**Observed — the nodes.** The Pika (`2bc5:0c0b`) presents four capture nodes:
`/dev/video0,1` as "Creality Pika De" (the two IR depth buffers) and
`/dev/video2,3` as "Creality Pika RG" (the colour camera). The RG node
enumerates **YUYV 4:2:2 at 1280x960**, and its controls are the ordinary UVC
ones: brightness, contrast, saturation, sharpness, gain (1000..16000),
power line frequency, `white_balance_automatic`, and an `auto_exposure` menu
(0..3, Auto Mode by default). `white_balance_temperature` is present but
inactive. None of them were touched.

**Observed — YUYV does not stream.** `v4l2-ctl --set-fmt-video=...pixelformat=YUYV
--stream-mmap` on the RG node fails with `VIDIOC_DQBUF: failed: Invalid
argument` at 15, 30 and 60 fps, and at 640x480 the stream opens and writes
zero bytes. The same node at the same frame rates streams **MJPEG** without
complaint. The enumerated format is a promise the firmware does not keep; the
JPEG mode is the one the hardware has.

**Observed — what MJPG delivers.** 1280x960 at 15 fps (the rate `v4l2-ctl`
and the vendor app's own preset agree on), JPEG frames of 155 645 to 556 018
bytes, each with a valid SOI (`ff d8`) and EOI (`ff d9`) marker. A sample
frame decodes (Pillow, the only decoder in reach — no cv2, and libturbojpeg
is not installed) to a (960, 1280, 3) RGB array with mean channel values
[46.5, 59.9, 70.5] and 55% of pixels blue-dominant (B - R > 25) in the scene
that was on the bench. Sustained rate 13.6 fps on its own thread.

**Observed — the two streams coexist.** With the depth node streaming at its
60 fps on one thread and the colour node at 15 fps on another, both hold:
depth 60.0 fps, colour 13.5 fps (depth alone measured 52.0 fps in the same
session; an earlier 12.9 fps colour reading was an artifact of a serial
polling loop, not of the link). The SuperSpeed connection carries both at
these rates with room to spare at the default 15 fps colour rate.

**Derived — the app reads MJPG and hands the JPEG over untouched.** Since the
hardware only streams JPEG, the engine (`hw_cpp`'s `PikaColorSensor`, exposed
as `engine.PikaColorSensor`) validates the markers and copies the frame
through as bytes; decoding is the consumer's business. The app no longer keeps
the node streaming: a continuous colour capture was measured to make the
*projected* laser lines flicker (next section), so the GUI grabs **exactly one
frame when a debug-log session starts** — open the RG node, capture one JPEG,
close it — and keeps that frame for the session's `log_result`/`log_failure`
entries, which write it verbatim beside the recording as `color.jpg`. The node
is dormant the rest of the session. A unit whose RG node is held elsewhere — or
has none — simply gets no `color.jpg`: absence is "no colour", never a fault,
and never blocks the infrared path.

**Unknown.** What the `auto_exposure` and `gain` controls do to the frame in
practice was not measured; the defaults were left alone. Whether the RG node's
metadata pair (`/dev/video3`) carries anything useful was not examined.

### The colour node's continuous stream makes the projected laser flicker; one frame per session is the candidate fix (2026-12-09)

**Observed — the flicker is real and the colour node is its trigger.** The
bench unit's projected blue laser lines flickered at roughly 10 Hz, visible to
the naked eye. A/B on the bench unit: with the colour node off
(`ALL3DSCAN_PIKA_COLOR_FPS=0`) the flicker is **gone**; with it on at 5 fps —
and at the 15 fps default — the flicker is **present**, and the RG preview
flickers along with it. The rate is irrelevant (5 and 15 both flicker), the
resolution is irrelevant (1280x960 is the only mode), and the MJPG encoder, USB
bandwidth and auto-exposure were each eliminated as the cause. What is left is
that **the sensor being active at all** is the trigger: the RG node's
always-running MJPG encoder — or the sensor's power draw — is load that reaches
the laser driver.

**Inferred — two mechanisms, not yet distinguished.** Either the firmware gates
the laser against the colour sensor's activity, or the colour sensor's power
draw trips a protection cycle that dips the laser. Neither is confirmed; both
predict the same A/B result.

**Derived — the one-frame design removes the continuous load.** The earlier
design kept the RG node streaming for the whole session (the encoder running
continuously). The current design opens the node, grabs one frame when a log
session starts, and closes it: the encoder runs for a couple of hundred
milliseconds per session, not continuously. **Confirmed on the bench (2026-12-09): with this design the user saw no
flicker** — though in that run the grab's frame arrived corrupt (next section),
so the node was only open a few hundred milliseconds. The sharpest remaining
discriminator — whether merely *opening* the node without STREAMON still
flickers — has not been measured.


### Some of the colour node's frames arrive corrupt while depth streams; a one-frame grab must retry (2026-12-09)

**Observed — corrupt frames while depth streams.** With the depth node
streaming, some MJPG frames from the RG node arrive corrupt: the engine's
SOI/EOI check rejects them and `capture()` returns `None` with "the colour node
sent N bytes that are not a JPEG". Measured on the bench unit with depth active:
1 of 6 consecutive captures was corrupt (158488 bytes, not a JPEG); the other 5
were clean JPEGs of 170–375 KB. With depth *not* streaming the same grab returns
a clean frame every time (188 KB). The corruption is sporadic, not sustained —
a retry lands a clean frame.

**Derived — a single capture misses the frame often enough to matter.** The
debug log's one-frame colour grab calls `capture()` once. If that one frame is
corrupt — roughly a 1-in-6 chance while depth streams — it logs nothing. That
is why session `live-2026-12-09-191705` (7 recordings, `--sample-frames 0.5`)
has no `color.jpg`: its single grab landed on a corrupt frame.

**Fixed — retry until clean (verified).** `_grab_one_color_frame` now retries
`capture()` up to 5 times and keeps the first clean frame. Corrupt frames come
back in a fraction of a second and clean frames are the majority, so it lands
on the first or second attempt. Bench-verified with depth streaming: 3 of 3
simulated sessions got clean JPEGs (one needed 3 tries). Pinned by
`test_the_grab_retries_past_a_corrupt_colour_frame`.

**Note for the flicker.** Retrying keeps the RG node open a little longer than
a single failed grab did (up to ~1.5 s on a corrupt burst), still far short of
the continuous stream that caused the flicker. The no-flicker confirmation
above was made with the grab returning a corrupt frame — the node open only a
few hundred milliseconds — so a quick re-check that the slightly longer open
still does not flicker is worth making.


## The vendor's tracking is geometry, on the host; markers are not tracked here (2026-10-31)

Asked whether the POP 4's "built-in AI" could be retrained for tracking.

**Observed — the vendor app carries no neural network at all.** The native
libraries of RevoScan 6.0.2.4 (`artifacts/apk_revoscan_6.0.2.4/lib/*.so`)
were searched for every common inference runtime: RKNN, TFLite, ONNX,
TensorRT, ncnn, MNN. None appears. The only "segmentation" strings are
ffmpeg's VP9 internals.

**Observed — its marker tracking is classical, and runs in the app.**
`lib3DCamera.so` names `src/algo/markersPoints.cpp` (CPU and GPU versions),
`createMarkersPoints` / `createMarkersPointsGPU`, `getMarkersInfo`,
`cs::FeaturePointUtils::matchMarkers(std::vector<Point2f>&,
std::vector<Point2f>&)` and "feature point reconstruct match markers
failed". That is markers found as 2D points, matched between images and
reconstructed. Each tracking mode gets a `slam_register_<mode>_320_200.cfg`
in `assets/` (marker, feature, dark, face, body, hd). The six files are all
the same 5 lines (normal smoothing, interval scales), so the modes differ in
code, not in these files.

**Derived — All3DScan ignores the Tracking setting.** Feature, Marker and
Global marker only pick the vendor preset's distance band and the label on
the model. Every frame is aligned by geometry-only point-to-plane ICP
(`fusion_cpp/FrameFusion`). On a flat marker mat, a plane leaves in-plane
sliding and turning unconstrained, so a frame can count as "tracked" while
it slides.

**Unknown.** Which Rockchip SoC the scanner uses (USB vendor `2207`), and
whether it has an NPU. Nothing found so far runs a model on it. Putting one
there would mean writing to the scanner, which this project does not do.

**The vendor's own product page agrees.** Read 2026-10-31 at
revopoint3d.com/products/pop4-wireless-hybrid-3d-scanner:
- The spec table gives "CPU: /" (not disclosed) and "Built in Chip
  Computing: Depth Map Computing". The chip is claimed for depth, not
  tracking.
- The AI claims are "Real-time AI Segmentation" (for post-processing) and
  "AI-Powered … 3DGS Modeling … in Revo Scan 6". The page's platform table
  lists "AI Intelligent Segmentation" per host (Windows-NVIDIA,
  Windows-AMD, macOS, Android, iOS), so it is host software.
- "Tracking Methods: Feature, Marker, Global Marker, Color."
- The FAQ: "In laser line scanning mode, using markers is a must … at least
  five markers are visible within each frame."
- The multi-line laser runs at "105 fps (NVIDIA GPU), 60 fps (CPU)", so the
  line decoding is on the host too.

So blue-laser scanning needs marker tracking even in the vendor's software.
Here, marker tracking comes first.

This supersedes the "Inferred" reading of "POP4 'AI-powered' parity" below:
for tracking, at least, nothing is learned.

### Images for finding markers: switch the projector off

**Observed (2026-10-31).** Raw ten-image frames were dumped, 10 frames per
lighting, in infrared at 3000 us exposure, looking at the speaker scene:

| | images 0–3 / 5–8, local contrast | images 4 / 9 | points a frame (median, range) |
|---|---|---|---|
| projector on | 2,440–2,625 (patterned) | 3,820 / 3,296 | 2,726 (1,994–3,462) |
| projector off | 629–827 (clean) | 3,838 / 3,240 | 1,790 (1,150–2,527) |
| off, fill light on | 1,091–1,561 (clean) | 4,023 / 3,318 | 2,383 (1,644–2,875) |

With the projector off, both cameras give pattern-free images: 0–3 from the
right camera, 5–8 from the left. Images 4 and 9 keep their speckle either
way, as found on 10-14.

**Unresolved.** Depth fell with the projector off (7 of 10 frames below the
projector-on minimum). That contradicts the 10-14 measurement (9.03% vs
9.13%). The phases ran in sequence, so drift is not ruled out. An on/off/on
comparison has to settle it before marker tracking turns the projector off.

## Depth was rounded to whole millimetres before the cloud was built (2026-10-30)

**Observed.** Holding the scanner still for 32 frames and reading each
pixel's depth over time: of the pixels that had depth in every frame, **68%
returned the identical value all 32 times** and 32% flickered between
exactly two adjacent integers. The median per-pixel noise was 0.000 mm.
That is only possible if depth is quantised to 1 mm, and it is:
`Pop4DepthDecoder.cpp` stored the stereo match's float depth as
`static_cast<uint16_t>`, and `Pop4Sensor` built the point cloud from that.

**Derived.** `static_cast` truncates toward zero, so every depth was up to
1 mm nearer the camera than measured, 0.5 mm on average — a systematic
shrink of the whole scan toward the scanner — on top of ±0.5 mm of rounding
noise per point (0.29 mm RMS by 1/√12).

**Changed.** `RawFrame` carries the unrounded depth beside the whole-mm
copy; the sensor builds points from it; the whole-mm copy is rounded, not
truncated, so the TSDF and the previews lose the bias too. Measured on
fresh frames afterwards:

| | before | after |
|---|---|---|
| point depths that are whole millimetres | 100% | **0%** |
| point z minus whole-mm image, per point | +0 to +1 (mean ~+0.5) | **−0.50 to +0.50, mean +0.005** |
| per-frame surface thickness, median | 0.44–0.48 mm | **0.400 mm** |

The thickness gain is smaller than the naive 1/√12 estimate predicted
(0.37), because neighbouring pixels' truncation errors were correlated
along a surface rather than independent. The removed bias matters more than
the removed noise: it was distorting scale.

**On "4D" (averaging depth over time).** The flickering 32% averaged down
exactly as independent noise should — 0.331, 0.232, 0.165, 0.104 mm for
N = 1, 2, 4, 8 — but the frozen 68% could not be helped by any averaging,
because the sub-millimetre information was destroyed before it arrived.
With the float depth it now survives, so temporal averaging of stationary
frames is worth building; it was not before. **Not yet built.**

## Tracking gets worse as coverage gets better (2026-10-30)

**Observed, and unexplained.** Two scans of different scenes on the same
scanner, minutes apart, same settings, both infrared:

| coverage | frames placed |
|---|---|
| 35.8% | 14 of 141 — **10%** |
| 0.9% | 119 of 122 — **98%** |

More data tracked far worse. That is the opposite of what the earlier work
assumed, where poor tracking was blamed on there being too little to align.

**Inferred, untested.** `kMinOverlap` (0.30) asks what share of the *frame*
lies on the model already known. A frame bringing a lot of new surface
therefore scores low and is thrown out — exactly the frame wanted when
moving around an object — while a small frame wholly inside the model
scores high. If that is the mechanism, the gate works against its purpose.
Not measured: these were two different scenes, so it is one pair of
numbers, not a controlled comparison.

**Tried and taken out: re-seeding a lost frame from the centroids.** When a
frame would not sit on the model, it was tried again from a pose sliding
its middle onto the model's, owing nothing to the pose that had failed.
Measured A/B on one scene, 18 s each: 119 of 122 placed without it, 115 of
120 with — no difference, because tracking was not failing there. And the
unit test `a_frame_that_does_not_belong_is_left_out` went red: the same
shape half a metre away, which must be rejected, slides onto the model and
fits perfectly. Centroid re-seeding lets any similarly-shaped frame fit
anywhere, destroying the ability to reject a frame that does not belong.
Reverted; the test is why.

**What would settle the first part:** two scans of *one* scene at different
coverages — the same object, exposed to give say 5% and 30% — logging the
overlap and RMSE of every rejected frame. If rejected frames at high
coverage show low overlap but good RMSE, the gate is the cause.

## A narrower depth search finds more surface (2026-10-28)

**Observed.** The decoder searches the working distance it is given, and
narrowing that search raises the points in a frame. One scene, one exposure
(6000 us), each range held for 3 settling frames then 8 measured, with the
preset's range repeated at the end to rule out drift:

| range | 250–500 | 250–420 | 270–400 | 290–370 | 250–500 again |
|---|---|---|---|---|---|
| points a frame | 4,161 | 4,724 | 5,172 | **5,336** | 4,106 |

Widening it does the opposite, measured on the same scene the same way:

| range | 250–500 | 200–600 | 150–800 | 250–1000 | 100–1200 |
|---|---|---|---|---|---|
| points a frame | **4,428** | 4,080 | 3,533 | 2,068 | 3,138 |

**Derived.** This is a trade, not a free gain: whatever falls outside the
band is discarded. It pays when the object stands at one distance and costs
when the scene fills the whole working distance.

The Auto button now measures where the points are once the exposure is
settled, keeps the 2nd–98th percentile band with a quarter of its width as
room on each side, and writes it only when that is really narrower than the
preset's range (`ScanWorker._narrow_range`). On a real scene it chose
250–444 mm and the scan went from 95,943 points to 176,998.

**Not established:** why a narrower search yields more. The decoder is the
Qt app's CUDA stereo matcher; a smaller disparity range plausibly means fewer
wrong matches surviving its confidence test, but that has not been measured.

## Exposure is capped by the vendor's own presets (2026-10-28)

**Observed.** `resources/param_pop4.json` carries exposures of 60, 200, 800,
1400, 3000, 4600, 5100 and 5400 us. The backend already allows 6000, above
every value the vendor app uses, so there is no vendor-sourced ground for
raising it further and the cap is not the lever it looked like.

## The fused model is furrier than the frames, but its surface is not (2026-10-28)

**Observed.** Local surface thickness — the smallest principal spread of the
points within 4 mm, median over 4,000 samples — measured on real data over
the same box, so the same surface in both:

| | single frame | fused model |
|---|---|---|
| thickness | 0.44–0.48 mm | 1.18–1.20 mm |

Consistent across four independent frames: the model is 2.5–2.7x furrier
than the frames it is built from. The voxel thinning already averages each
cell, so this is pose error, roughly 1 mm a frame.

**Observed, and it rules out the obvious fix.** Pulling each point onto the
plane of its neighbours ("snapping") thins the cloud to 0.477 mm, matching a
single frame. It is still wrong: measured against the single frames, which
it cannot have influenced, the model moves **away** from them, and the real
curvature halves.

| | as fused | snapped 1x | snapped 2x |
|---|---|---|---|
| thickness | 1.177 mm | 0.844 mm | 0.477 mm |
| distance from an independent frame | **0.359 mm** | 0.524 mm | 0.629 mm |
| median bend, per metre | **106** | 65.5 | 52.2 |

So the thinning was flattening the shape, not removing noise. Not adopted.

**Derived.** The model's *surface* is already better than a single frame:
independent frames sit 0.359 mm from it, against 0.467 mm of thickness
within a frame. The furriness is the scanner's own per-point noise stacked
over many looks, and the principled place to average it is along the view
ray — which is what the TSDF reconstruction does. Meshing is the fix; moving
points is not.

## A scanner held still kept almost no views to mesh from (2026-10-28)

**Observed.** The fusion kept a depth view only when the scanner had moved
8 mm or turned 6 degrees. Held near still, a whole real scan of 142 frames
kept **three** views, and the surface built from them was 42 triangles.

`KEYFRAME_EVERY` (4) in `engine_rust/src/fusion.rs` now keeps one view every
few merged frames however still the scanner is held. On real scans of the
same scene: 3 views and 42 triangles before, 47–80 views and 8,142–30,532
triangles after.

## Flatness, and why the bow figure is not evidence (2026-10-28)

**Unresolved.** A flat surface appeared to come back bowed, first measured at
-3.861 mm per 100 mm. It does not survive repetition. Four single frames of
one unchanged scene gave, for the same fitted patch:

| | frame 1 | frame 2 | frame 3 | frame 4 |
|---|---|---|---|---|
| straight slope, mm/100 mm | -0.71 | -0.69 | -1.50 | -0.94 |
| quadratic, mm/100 mm | -3.8 | -25.1 | +56.1 | +107.5 |

The flat patches the scene offers span only about 20 mm of radius, and they
sit 65–110 mm off the optical axis, so fitting a curve in radius and reading
it at 100 mm is extrapolation by a factor of five. The spread above is that
extrapolation, not a property of the lens.

**What would settle it:** a flat surface filling the field of view, close
enough that the patch spans radius from near zero to the edge. Until then
the lens and rectification model is neither accused nor cleared. Single
frames do fit a plane to 0.52–0.62 mm RMS, so whatever the bow is, it is
small against that over the patches measured.

## Two exposure writes in a row stop the stream (2026-10-28)

**Observed.** Setting the depth exposure twice with no frames between leaves
the scanner on the USB bus and reporting no fault, but it then sends
**nothing at all**: 0 of 6 frames came back afterwards. The same two writes
with six frames between them were harmless, 6 of 6.

It surfaced as an auto-exposure sweep that always failed on its first step:
the window sends the preset's exposure as soon as it connects, and the sweep
followed immediately. What the app saw was `V4L2 frame timeout`, then
`POP4 not found while applying CS7 settings` once the scanner re-enumerated,
which made it look like a disconnection rather than a stalled stream.

`ScanWorker` now lets `EXPOSURE_GAP_FRAMES` (6) frames pass between one
exposure write and the next, wherever the write comes from — the preset, the
slider or the sweep.

**Not established:** whether the register write (`0x911`), the CS7 settings
block, or the pair of them is what stalls the sensor; only that spacing them
avoids it. `setExposure` sends both.

### Exposure is the largest lever measured on a real scene

With a 3D-printed ring on a cutting mat at about 360 mm, points in a frame
rose steadily with exposure, with no sign of a peak before the 6000 us the
backend allows:

| exposure | 1.0 ms | 2.0 ms | 3.5 ms | 5.0 ms | 6.0 ms |
|---|---|---|---|---|---|
| points a frame | 7,813 | 9,206 | 10,872 | 12,451 | **13,605** |

An earlier sweep of the same scene measured 1.42% valid depth at 500 us
against 4.67% at 6000. The preset's 3000 us is therefore well short for this
scene, and the app's Auto button sweeps and keeps the best.

**This supersedes nothing in the 2026-10-16 auto-exposure note**, which
measured a continuous climb losing to a fixed exposure; a one-shot sweep of
twelve frames per step is a different measurement and is what is shipped.

### What a scan looks like once the exposure is right

Through the window, on the same scene: **180 of 182 frames** placed on the
model by the fusion, against 51 of 136 at the default exposure, 8.2% valid
depth, and a 90k-point model that fitted a plane (0.75 mm RMS) and a
cylinder (0.70 mm RMS) and exported them to STEP.

## Driving the scanner from the new app (2026-10-27)

Measured while wiring the POP4 into the PyQt6 app (`gui_python/app.py`,
through `hw_cpp/src/Pop4Sensor.cpp`, which drives the same
`RevopointPop4Protocol` backend). Tests:
`ALL3DSCAN_POP4_TESTS=1 .venv/bin/python -m unittest gui_python/tests/test_pop4_hardware.py`,
which judges each control by what the scanner's own cameras then see.

### The pattern projector has to be switched on once frames are flowing

**Observed.** After `connect()` the backend's controls said the projector
was on, but its pattern was missing from the packed images it lights: local
contrast of image 5 was **0.040** (the value measured with the projector
explicitly off), against **0.118** with it on. Sending `0xb04 1` during
`connect()`, before streaming, did not change that. Sending it after
`startStream()` did, about **five frames** later.

`startStream()` now re-sends the projector's state right after the stream
starts, and again five frames in (one send alone did not take after a
connect that had to reset the scanner). Toggling it from the app's
"Pattern projector" button then shows in the infrared preview:
on **0.100**, off **0.040**, on again **0.118**.

**Inferred, untested:** the register write is dropped, or has no effect,
while the depth node is not streaming.

### The depth preview must come from an image the projector lights

**Observed, consistent with 2026-10-14.** The depth decoder matches images
4 and 9, which an always-on speckle emitter lights, so the user's projector
button never changes them: toggling it moved their local contrast by under
2% (0.129 against 0.128). Image 5 — the left camera's first ambient
exposure — is one of the images `0xb04` does light. The app's "Depth
camera" preview therefore shows image 5, so that switching the projector is
visible where the user is looking.

### A slow consumer needs the newest queued frame, not the next one

**Observed.** V4L2 hands back the oldest queued buffer. Reading one frame
per GUI repaint, the app ran the queue's depth behind the camera, and a
light switched in one frame only showed several frames later — long enough
that the projector test measured the *previous* state and failed.
`V4l2Capture::readFrame(timeoutMs, newest = true)` now drains to the newest
ready buffer, requeueing the older ones unread. `Pop4Sensor` asks for it;
the legacy app keeps the old every-frame behaviour.

### Fill light and blue laser, re-confirmed through the app's own controls

| Control | Measured through the window |
|---|---|
| Fill light on / off | Colour image mean **52 → 145-183 → 50** |
| Blue laser mode | Strongly blue pixels (B − R > 25) **0.07% → 65.95%** |
| Back to infrared | Reboot completes; depth returns (0.82% of pixels) |

### "Connected" must mean frames are flowing, not that arming worked

**Observed.** A session showed the status bar claiming the scanner was
connected while every capture failed with `V4L2 poll error (revents=0x18)` —
`POLLHUP | POLLERR`. The kernel log explains it: the scanner left the bus
mid-session (`usb 1-14.1: USB disconnect, device number 15`) and came back
twelve and twenty-four seconds later as device 17, **with different node
numbers** (`/dev/video4`, `/dev/video5`; `video0` and `video2` were gone).
The app held a descriptor on the dead node.

Two faults, both in the app rather than the scanner:

- `connect()` and `startStream()` can both succeed against a scanner that is
  on its way out, so "connected" never meant a frame had arrived.
  `Pop4Sensor` now waits for a first frame (three tries of two seconds)
  before reporting a connection, and fails with the scanner's own reason
  otherwise.
- Nothing ever un-set the status. `V4l2Capture` now records `deviceGone()`
  on poll hang-up/error or `ENODEV`, the protocol reports it through
  `stillConnected()`, and the window drops to the mock sensor, says
  "disconnected — waiting for it", and stops the scan.

**Recovery.** The window reconnects by itself: it looks for the scanner every
two seconds and opens it after two consecutive sightings, so a device still
re-enumerating is not grabbed too early. Tries are only spent while a scanner
is actually present, so a reboot of a minute or more costs none of them.

Verified on hardware by resetting the scanner's USB port mid-scan
(`--usb-reset`): the window reported `revents=0x18`, stopped claiming a
connection, disabled the lighting controls, cancelled the scan, reconnected
once the scanner returned, and scanned again.

**Also found by the test for this:** the in-flight flag that stops two
captures overlapping was never cleared when a capture died with the device,
so after reconnecting a scan would sit silent forever. Cleared on loss now.

### Depth yield is far below the 27.8% of 2026-10-16: the scene, not the code

**Observed.** Every session this day gave **0.4-1.1%** valid depth (300-1,800
points of 163,840 pixels) against 27.8% measured on 2026-10-16. Dumped frames
(`ALL3DSCAN_POP4_DUMP_DIR`) settle why, without needing the 2026-10-16 scene
back.

The two images the decoder matches, 4 (right) and 9 (left), both carry a
stronger pattern than their own ambient exposures, so the projector is firing
and the preview is reading the right plane:

| image | mean | local contrast | contrast / mean |
|---|---|---|---|
| 0-3 right ambient | 4,360 | 547 | 0.125 |
| **4 right speckle** | 8,617 | **2,094** | 0.243 |
| 5-8 left ambient | 4,020 | 175 | 0.043 |
| **9 left speckle** | 7,279 | **1,170** | 0.161 |

Subtracting a camera's ambient exposure from its speckle one isolates what the
projector adds: **45% (right) and 40% (left) of pixels gain more than 2,000
counts**, so the light reaches the scene. But what comes back is smooth
illumination of dark fabric, with no crisp dots — and **57% (right) / 64%
(left) of each image sits below 9% of full scale**. Decoding a dumped frame
offline gives disparities spread over almost the whole search band
(p10/p50/p90 = **19 / 78 / 153 px**), which is scattered false matches, not a
surface.

**Derived:** the scene — a dark mesh seat a couple of metres off, well past
the preset's 250-500 mm — is too dark and too far for the dot pattern to
resolve, so there is nothing to match. Sweeping the decoder's band over
150-1500 mm moved the yield by under 0.2 points, as expected when no distance
holds a matchable surface.

**Still unresolved:** no scan of a near, light-coloured object has been
measured on this build, so 27.8% has not been reproduced here. Also seen:
`V4L2 frame timeout` on the first capture of many sessions, occasional runs
where every capture timed out until the scanner was left alone for a minute,
and 1.5-7.4 frames/s against the 15 fps the Y16 modes advertise.

**In the app:** the window now shows the coverage in the status bar and, after
eight frames under 5%, says what to check (distance band, dark or shiny
surface) instead of leaving an empty viewport.

## Factory calibration read from the scanner (2026-10-13)

**This supersedes the fitted row map, the "lens bias" and the 28 mm
provisional baseline described below.** They remain only as a fallback when
no factory calibration is available.

- **File channel.** `libuvcReadFile` (RevoScan Android `lib3DCamera.so`
  @`0x72c450`) is read-only and uses XU unit 4 / interface 0. Open is
  `SET_CUR` selector 1 with 60 B `[0x01, path, NUL]`. Each read is
  `GET_CUR` selector 2 returning 60 B `[len LE32 ≤56, data]`, repeated
  until `len == 0`. Close is `SET_CUR` selector 1 with 60 zero bytes.
  `all3dscan --read-device-file <path> <out>` implements it.
  A scanner left in the post-session state answers with `LIBUSB_ERROR_IO`;
  `all3dscan --usb-reset` reboots it (~40 s).
- **Files.** `/data/camparam/`: `camparam.yaml`, `camparamLR/{P,Q}.bin`,
  `mapparam{L,R}.bin`, `Distort.bin`, `LC_RT.bin`, `Pl.bin`, `Prgb.bin`,
  `metroExtra.bin`; `/data/camparam_blue/` holds the blue-laser
  equivalents. `camparam.yaml` is OpenCV YAML: `cameraMatrixL/R`,
  `distCoeffL/R`, `steroRotation`, `steroTranslation`, `pL`, `pR`, `Q`, all
  at the sensors' native **1280×1024**.
- **Geometry (this unit).** Baseline 118.6 mm. The cameras are toed in by
  ~20°: Bouguet rectification rotates each about ±10°. Focal length is
  1489 px.
- **Our 320×512 images are the unrectified sensor images scaled x/4, y/2.**
  Non-square pixels: fx 372, fy 745 on our grid. Camparam "L" is the block
  of images **0–4**; the legacy model had the pair reversed. Validation:
  - Rectifying our images with `cv::stereoRectify` and
    `initUndistortRectifyMap`, using `K' = S·K` and `P' = S·P` with
    S = diag(¼, ½, 1), gives row-aligned pairs; the best vertical shift is
    0 on four captures.
  - The rectified flat faces are planar: 0.22–0.24 px RMS against 0.30–0.32
    with the fitted model, and the "bowl" disappears.
  - Depth is about 463 mm for the box (1 px of disparity ≈ 4.9 mm there).
  - `cv::stereoRectify` with alpha = −1 reproduces the file's `pL`/`pR`
    exactly.
- **Decoder.** It rectifies both speckle images with native maps
  (`decoder/StereoRig`, matching OpenCV to 1e-9 for R1/R2 and 2e-3 px for
  the maps). The right image is shifted by K px, chosen per depth preset,
  so that disparities stay positive: Z = fx·B / (d − K + Δcx). CPU and
  CUDA agree byte for byte. On the 400-frame recording, 351 frames track
  (was 332).
- **The app** reads `camparam.yaml` on Connect and caches it as
  `$XDG_CONFIG_HOME/All3DScan/camparam/<deviceID>.yaml`; it falls back to
  the cache, then to the approximate model. `ALL3DSCAN_CAMPARAM=<file>`
  overrides, including for `--decode-dump` and `--replay-dumps`.

## Foreground isolation was deleting most of the object (2026-10-18)

**Observed on a real 400-frame sweep** (the first recording of an actual
hand-held scan, `/tmp/scan1`). Tracking held only 213 of 400 frames and the
fused model came to 16k points. Stage counts per frame showed why:

| stage | points | |
|---|---|---|
| decoder output | ~24,000 valid depth pixels | |
| back-projected inside the 250-500 mm preset | 3,021 | |
| after the nearest-surface band | 1,614 | 53% |
| after dominant-plane removal | 1,614 | 100% — innocent |
| **after clustering** | **521** | **32%** |

The clustering kept only the single largest connected cluster. A close,
patchy object arrives as 5-8 clusters, not one, so most of it was discarded
every frame. Turning isolation off entirely gave 348 tracked and a 202k
model, which proved the filter — not the sensor — was the limit.

**Fix:** keep the other clusters too when each is a meaningful share of the
largest *and* its centroid lies within the chosen cluster's own depth extent
(+-20 mm). Result on the same recording: **213 -> 340 frames tracked, 187 ->
60 lost, 16k -> 53k model points.**

The first version of this test used `nearBandM` for "same depth", which a unit
test caught: that parameter is the whole working window, wide enough to
absorb a background sheet a hand's width behind the object. The cluster's own
extent is the right reference.

**Not the limiting factors, each measured and ruled out:** the scanning
distance preset (250-500 mm is the best of the three; 210-400 collapses to 1
tracked frame, and wider ranges are worse still, because the range steers the
stereo search band rather than merely clipping), and the dominant-plane
removal (already off by default).

## Exposure: the CS7 field is inert, 0x911 is real (2026-10-17)

**Observed — the CS7 settings block does not control the sensor.** Sweeping
its exposure field 3000 -> 200 (15x) left the left speckle image's saturated
fraction at 19.2% +- 0.1 and coverage unchanged. Whatever that block arms, it
is not exposure (its irLum field was already shown inert on 2026-10-14).

**Observed — `echo s 0x911 <us> > /dev/rk_preisp` is the exposure register.**
From the SDK's parameter-collection routine (which logs "set exposure time
failed" beside it; 0x910 is frame time). Sweeping it on hardware: saturation
19.4% -> 3.4% -> 0.9% -> 0.3%, mean level 22578 -> 8212. Values below ~700
clamp. The app's Exposure control now sends this register.

**Observed — saturation was not what limited that scene.** Coverage was best
at the *most* saturated setting (3.9% at 3000 vs 1.2% clean at 700): the
scene in front of the scanner sat at roughly the near clip (disparity ~125 ~=
230 mm with the 250-500 mm preset), so most of the object was range-clipped
whatever the exposure. Lesson repeated from the blue-laser work: measure the
limiting factor before tuning a lever.

**Measured and rejected — auto-exposure.** A hill-climb on the decoder's
valid fraction lost to a fixed exposure twice (median 2.5% vs 3.7%; after
fixing an oscillation bug, 2.8% vs 4.1%): per-frame yield noise exceeds the
exposure effect. Left behind `ALL3DSCAN_POP4_AUTOEXPOSURE=1`, default off.

## Colour texture from the scanner's own colour camera (2026-10-16)

**Observed — why meshes came out grey.** The "rgb" the decoder attached to
each frame was synthesised from the *infrared* images: it averages four
ambient sub-images and writes the same value into R, G and B. Every point and
every mesh vertex therefore carried a grey. The real 1280x1024 colour camera
was only ever used for the preview panel.

**Observed — the colour calibration is on the scanner.** Three small blobs sit
beside `camparam.yaml`, all little-endian float32, read over the XU file
channel:

| file | bytes | contents |
|---|---|---|
| `Prgb.bin` | 40 | one pad float, then the 3x3 colour camera matrix: fx = fy = 1557.547, cx = 633.888, cy = 518.032 |
| `Distort.bin` | 20 | k1 k2 p1 p2 k3 for that camera |
| `LC_RT.bin` | 48 | 3x3 rotation + 3 translation, T = (-24.033, 0.027, -2.404) mm |
| `Pl.bin` | 40 | same layout; fx 1489.284, cx 331.878, cy 510.769 |

**Derived — which frame LC_RT maps from.** `Pl.bin` is byte-identical to
`camparam.yaml`'s `pL`, the *rectified left* projection we already
back-project depth with. The vendor stores it beside `LC_RT.bin`, so the
rotation/translation take the rectified left frame to the colour camera, and
no un-rectification is needed. The principal point lands at the centre of a
1280x1024 sensor and the 24 mm baseline matches the physical spacing, which is
what makes the reading credible.

Implemented as `decoder::RgbCalibration` with the byte layout pinned in
`tests/test_stereo_rig.cpp`; the protocol reads and caches the blobs per
device at connect, decodes the MJPEG with libturbojpeg, and samples a colour
for each depth pixel. `ALL3DSCAN_POP4_COLOR=0` restores the old grey.

**Observed — the mapping is correct.** Confirmed by pointing the scanner at a
printed carton (camera mean saturation 32.8, p95 137, versus 17 for the grey
wall that made three earlier attempts useless). 28,516 depth pixels took
colour and 74.6% of them were genuinely chromatic. Every colour region lands
on its own geometry: the blue banner at the top of the box, the magenta panel
below it, the red flower and green leaves centred, the yellow flowers at the
lower right, and the text blocks legible and in place. Nothing is displaced
sideways and no background bleeds onto the object, which is the failure the
24 mm colour-camera offset would have produced had the parallax been wrong.

A flat, unsaturated scene cannot test this: the sampled image looks plausible
whether the offset is handled correctly, wrongly, or not at all. Any future
change to the colour path needs a chromatic object in view to be meaningful.

**Still open:** whether colour survives the TSDF averaging into the finished
mesh (Complete), which is a separate stage from this per-frame sampling.

## Blue laser projects but cannot scan (2026-10-16)

**Observed — the blue laser is visible but nearly useless to the depth
decoder as it stands.** Measured on hardware against an unchanged scene
(the infrared reference held at 27.8% across every run):

| mode | median valid depth, 20 frames | range |
|---|---|---|
| infrared | **27.8%** | 27.4-28.1 |
| blue laser, default exposure | 4.4% | 1.8-11.4 |
| blue laser, exposure 3000 | 3.0% | 2.2-10.5 |
| blue laser, exposure 4500 | 4.5% | 1.9-10.6 |

**Exposure is not the problem.** An earlier 3-frame-per-step sample suggested
3.7% -> 9.3% and that was sampling noise: per-frame yield in blue mode ranges
1.8-11.4% whatever the exposure, so three samples carry no signal. Twenty
frames per step show the exposures are indistinguishable. Nothing was shipped
on the strength of the small sample; the constant written for it was reverted.

**Tracking fails.** Replaying blue-laser frames through the normal pipeline
(`--replay-dumps`, blue calibration) tracked 4-19 of 45 frames across runs
versus 25 of 25 for infrared, with fused models of 61-12k points versus 123k.
The spread between identical runs is itself a finding: at ~4% coverage the
OpenMP floating-point reduction order in ICP is enough to flip the outcome,
so blue-laser tracking is not merely poor but irreproducible.

**Derived — the sub-image pair must be time-aligned.** In blue-laser mode
planes 1, 3, 6 and 8 go flat (local contrast ~150 against ~4600 in infrared)
while 0, 2, 5 and 7 carry the laser. Sweeping which pair is matched
(`ALL3DSCAN_POP4_PLANES=<left>,<right>`, diagnostic only) gives: default
(9,4) 2.93%, (7,2) 4.74%, (5,0) 3.03%, and the cross-slot pairs (7,4) and
(9,2) collapse to ~0.6%. So a pair must come from the same time slot in the
ten-image cycle, and (7,2) holds the laser better than the speckle default --
but 4.74% still does not track.

**Why, and what it would take.** The decoder is a dense speckle stereo matcher
(census + SGM): it needs texture everywhere. A line laser only illuminates
the lines, so per-frame coverage is bounded at a few percent by the pattern
itself, not by tuning. Making the blue laser scan needs a different depth
path: sub-pixel line-centre detection in both images, matching line segments
along epipolar lines, triangulating those, and accumulating across a sweep.
That is a new subsystem, not a parameter change. **Unresolved.**

## Speckle emitter search, and the laser-line off path (2026-10-16)

Toolchain: REA + Ghidra 12.1.4 are now wired up (see CLAUDE.md), so vendor
functions are read as decompiler output instead of hand-read AArch64.
Decompiled code remains "what the app sends", never "what the scanner does".

**Observed — CS7 `irLum` does not drive the speckle emitter.** Swept the CS7
settings field to 0, 255 and back to 130 while streaming
(`--pop4-cs7-test`); speckle contrast in the depth images stayed flat
(img4 local contrast 8287 / 8270 / 8270 / 8281, img9 similar). Combined with
the earlier sweeps (0xb04, 0xb01, 0xb07, 0x48d, 0xb12 — all no effect on
images 4/9), every emitter control we are willing to send is now excluded.
The speckle emitter appears firmware-driven, tied to streaming itself.
**Unresolved.** Next safe avenue: map the XU property channel
(`PROPERTY_EXT_*` names in the SDK strings) with the decompiler and see
whether any property is POP4-gated emitter control; nothing gets sent until
a gated write path is identified.

**Derived — the vendor's laser-line OFF sequence.** Ghidra decompilation of
the laser-line mode function (file offset 0x635234) shows the off path sends
the mode register (`0x3001 7`) *followed by* the group command with 0
(`0x3010 0x17 0`) — and that an optional precondition command (fetched from
another member; empty on our unit path) runs first and must succeed. Our
hardware test only ever sent the group-0 half alone, which left the laser
on. The full pair is untested on hardware; if it works it could replace the
45 s reboot when leaving blue-laser mode. The function also records the
on/off state at object offset 0x4cd and resets stream bookkeeping after the
switch.

## Lights, projector and blue-laser speckle mode (2026-10-14)

All of this was measured on a live POP4 (`--pop4-lights-test`,
`--pop4-mode-test`), not just read out of the SDK. "Effect" is the change in
local pattern contrast (std of image minus its 5x5 box mean) of the packed
sub-images; images 4 and 9 are the ones the depth decoder matches on.

| What | Command (XU4 selector 7) | Measured effect |
|---|---|---|
| Pattern projector on/off | `echo s 0xb04 1\|0 >/dev/rk_preisp` | Pattern contrast in images 0–3 / 5–8 collapses 3957 -> 517 when off; **images 4 and 9 do not change at all**. Infrared: toggling it is invisible to the colour camera (B/R 1.025 vs 1.022). On after arming. |
| Fill light on | `0xb03 1`, `0xb02 1`, `0xb12 255` | Scene brightness +10% in all IR images; colour camera blue-shifts (B/R 1.04 -> 1.30). White/blue LEDs for the texture camera. |
| Fill light off | `0xb03 0` | Returns to ambient. |
| Fill light level | `0xb12 <0..255>` | Monotonic; 60 vs 255 clearly differs. |
| Projector ("laser") level | `0x48d <0..255>` | **No measurable effect** in the default mode at any of 40/128/255. |
| IR LED rail | `0xb01 1\|0`, level `0xb07` | Accepted, **no measurable effect** on a POP4. |

Source for the command forms: `cs::Camera::ledAndLaserCtrl`
(`lib3DCamera.so` @0x630fd4) dispatches on (ledid, ctrltype): ledid 0 = IR
LED, 1 = RGB LED, 2 = laser; ctrltype 0/2 = on, 3 = off, 4 = luminance. The
0xb12 255 in the fill-light sequence is the POP_4 / POP_4_PRO branch
(@0x631884 tests camera type 0x20 / 0x21).

**The depth images are not lit by the switchable projector.** Images 4 and 9
keep their speckle whatever `0xb04` does, so depth yield is unchanged by it
(9.03% vs 9.13% valid). There is a second, always-on speckle emitter.

### The visible blue laser (2026-10-14, confirmed)

The POP4 really does have a **visible blue laser**, and it is a different
thing from speckle mode. It is the vendor's "laser line" path
(`lib3DCamera.so` @0x635234, gated to camera types that include 0x20 / 0x21):

```
echo s 0x3001 7 > /dev/rk_preisp        # laser-line mode register
echo s 0x3010 0x17 1 > /dev/rk_preisp   # "enter laser line group"
echo s 0xb04 1 > /dev/rk_preisp         # laser rail on (ledAndLaserCtrl ledid 2)
echo s 0x48d 180 > /dev/rk_preisp       # laserLuminance, from the POP4 presets
```

Measured with the scanner's own colour camera: **0.00% strongly-blue pixels
before, 24-27% during** — bright blue laser lines across the scene, plainly
visible to the eye too. The function takes an on/off flag; off also sends
`echo s 0x3010 0x17 0`, which on its own does **not** extinguish the laser.
Returning to infrared is the reboot path below.

**Why an earlier attempt looked dead:** `echo s 0x3001 7` was used on its own
as "back to infrared". That is only the first half of this sequence — it
selects laser-line mode and leaves every emitter off, so all images collapse
to noise. The missing half is the enter-laser-line-group command.

### Blue-laser speckle mode

`cs::Camera::setSpeckleMode` (@0x63725c) is gated to camera types **0x20 /
0x21 — POP_4 and POP_4_PRO only** — and sends:

```
echo s 0x3001 12 > /dev/rk_preisp     # enter speckle mode
echo s 0x48d 180 > /dev/rk_preisp     # laserLuminance from the POP4 presets
```

Measured: pattern contrast of the depth images jumps **6463 -> 10456 (+62%)**
and image 0 doubles (4006 -> 8551). Decoded depth yields **+21 to +30% more
valid points** (9.7% -> 11.9% of frame). The scanner carries a matching
second factory calibration at `/data/camparam_blue/camparam.yaml` (same
`deviceID`, calibrated 12 s after the infrared one, different focal lengths
and distortion — the two light sources have different wavelengths). The app
prefetches it at connect and caches it as `<deviceID>-blue.yaml`.

`resources/param_pop4.json` agrees: `laserLuminance` 180 appears only under
accuracy modes `speckle` and `speckle_stripe` (exposure 200–1400 us, gain
2–6), never under `surface` (exposure 3000–5400, what we use by default);
`fillLightLuminance` 128 appears only under the `marker` presets.

**Leaving speckle mode needs a reboot.** `echo s 0x3001 7` is the vendor's
*other* POP4 mode value (laser line, @0x635410); sending it leaves the
projector dead — all images drop to noise (contrast 460/300) — and re-arming
with CS10+CS7 does not revive it. Only a USB reset does. `setScanMode` back
to infrared therefore does reset + re-arm + reopen, which takes ~40 s and is
run off the UI thread. A rebooting POP4 enumerates, drops and re-enumerates
several times before settling, so the reset path retries the arm until it
sticks rather than opening once.

**The XU command channel is not ready the moment the scanner attaches.** For
the first seconds after connect (and after any re-enumeration) uvcvideo has
not finished building the chain that carries extension unit 4, and
`UVCIOC_CTRL_QUERY` answers `ENOENT` ("Extension unit 4 not found"), even
though the depth node is open and streaming. Probing the nodes directly shows
unit 4 appearing on the depth and RGB nodes a moment later (`GET_LEN` = 60).
Every command is an idempotent register write, so `sendDeviceCommands` retries
for up to 5 s instead of failing. Without that, a mode or light change clicked
right after connecting silently failed.

Not found: how to select the vendor's `surface` / `speckle_stripe` accuracy
modes as such, and what the always-on speckle emitter's controls are.
`LASER_SPECKLE_MODE` in `libcameraSdk.so` is gated to camera type 0x19
(TRACER_R1), not POP4.

## Device command channel, fringe exposures and open questions (2026-10-13)

**Corrections to the 2026-10-12 section below.** (1) Exposures 0–3 / 5–8
*do* carry fringes in normal operation. (2) Selector 7 is a general command
channel, not only a settings block.

**XU selector 7 = device shell command channel.** Static analysis of the
RevoScan 6.0.2.4 Android `lib3DCamera.so` (read-only: capstone + pyelftools,
scripts in the session notes):

- `libuvcExecuteCmd(popVersion, devh, cmd)` at `0x72cdf4` copies an ASCII
  command (≤60 bytes, NUL-padded) into a 60-byte buffer. When
  `popVersion > 9` it sends `SET_CUR` (0x21/0x01) with wValue `0x0700`
  (selector 7), wIndex `0x0400` (unit 4, interface 0), and a 1000 ms
  timeout. Older units use a vendor request (0x41/0xff, wIndex 0x0300).
  Success means all 60 bytes were transferred.
- The commands are shell lines run on the scanner's Linux (Rockchip). For
  example, `cs::Camera::setFringePattern` (`0x62f36c`) pauses the depth
  stream, sends `echo s 0xa05 <type> >/dev/rk_preisp` (or to
  `rk_preisp_1` and then `rk_preisp_2` on dual-ISP device types), then
  resumes. `<type>` is validated to 0..6. Java enum `FringePatternType`:
  STANDARD, STANDARD_WHITE_ADDED, MULTI_DEPTH, MULTI_DEPTH_WHITE_ADDED,
  MULTI_DEPTH_DOUBLE_WHITE_ADDED, 3FREQ4STEP_MULTI, 3FREQ4STEP_MULTI_DEPTH.
  Many other `echo s 0x… >/dev/rk_preisp` commands exist (laser line mode
  0x102–0x104, 0x3001, 0x48x, …); they are not used here.
- Our POP4 accepted `echo s 0xa05 1 >/dev/rk_preisp` (60 bytes). It is
  available as an opt-in experiment: `ALL3DSCAN_POP4_FRINGE=<0..6>`,
  `ALL3DSCAN_POP4_PREISP=single|dual|all`. Only the validated fringe
  command is ever sent. **Do not send other commands blindly**: the SDK
  also has firmware, remount and `setlaserCalParam` paths that could damage
  the device's state or calibration.
- Our binary projector "settings" block is also written to selector 7. How
  the firmware tells it apart from a text command is unknown.

**Fringe exposures.** From about 17 frames (~1.1 s) after streaming starts,
exposures 0–3 (right camera) and 5–8 (left camera) show one-frequency
four-step fringes: vertical stripes, period ≈5.3 px, phase steps −90°
(measured by FFT). The first capture studied had 12 frames, all inside
that warm-up, which is why the section below wrongly calls them ambient.

**The speckle and fringe images are not in the same geometry.** On a static
scene, each block's speckle image is shifted ≈−13 px (left camera) /
+12 px (right camera) horizontally from that block's fringe images, so the
fringe pair's disparity is ≈ speckle + 25 px (~60 px at 30 cm). The fringe
period is nearly constant across x in both cameras, which the bowl-shaped
speckle disparity cannot explain. So the "lens bias" applies to the speckle
pair, not to the fringe pair.

**Phase refinement has not worked yet.** Matching equal phase near the
speckle coarse disparity, in speckle geometry and in fringe-native geometry
(with the offsets above), gave residuals spread over a whole period rather
than a sharp peak. On a static scene the phase at a fixed pixel also jitters
±20° (~0.3 px) from frame to frame. Open questions: the exact fringe-pair
rectification, inter-camera exposure timing, and whether the phase is a
shared projector code. Until these are answered, depth stays speckle-only.

**Environment note.** A long-running Wine/Proton `winedevice.exe` had the
scanner's USB node open. Wine's USB layer can interfere with libusb access
and may explain some stuck-arming episodes.

## Packed frame is speckle stereo, not four-step phase (2026-10-12)

**This supersedes the frame-layout and decoding claims in the 2026-07-18,
2026-07-19 and 2026-07-21 sections below.** Those sections are kept for
history. The phase knobs (`_MAXCOST`, `_MARGIN`, `_LRCHECK`,
`_SPECKLE_SUPPORT`, `_STEREO_BAND`) are no longer used by the decoder.

Evidence: 12 raw frames dumped from a live POP4 (box ~300 mm away,
`ALL3DSCAN_POP4_DUMP_DIR`), analysed offline.

- **Layout.** The 640×2560 Y16 buffer is **ten 320×512 images** with row
  stride 320, not five 640×512 planes. Autocorrelation of the flat buffer
  peaks at a 320-sample period (0.853, with no peak at 640). Reading it as
  640-wide puts image row 2k in the "left half" and row 2k+1 in the "right
  half", which is why the old "L|R" halves matched at zero disparity.
- **Cameras.** Images 0–4 come from the right IR camera and 5–9 from the left.
- **Content.** In each group, images 0–3 (5–8) are ambient/flood exposures
  (mean ≈17/255) with **no fringe modulation**: the four-step phase computed
  from them is uniform noise. Image 4 (9) carries the projected **IR speckle**
  (mean ≈54 / 38). The layout was stable across all frames.
- **Not row-aligned.** A dense block-match field between the two speckle
  images shows the vertical offset sweeping from −10 px (left edge) to +10 px
  (right edge). The right camera is rolled and keystoned, so plain row-wise
  stereo only matches in a narrow central strip. A quadratic row map (6
  coefficients) fits it with 0.15–0.17 px residual over ~400 correspondences;
  see `tools/re_probe/pop4_rectify_fit.py`.
- **Disparity.** After alignment, the flat box face reads 33–38 px, stable
  frame to frame.
- **Horizontal lens bias.** On flat surfaces the matched disparity bows up
  toward the left/right edges: + ≈24·u² px, where u = (x−160)/160. Two
  independent planar scenes (the box face and a carton face, different poses)
  gave u² = 24.22 and 24.66. Correcting each with the *other's* coefficients
  dropped the plane-fit residual from 2.9–3.3 px to 0.37–0.39 px. This is a
  camera property (differential distortion along the baseline), not scene
  shape. Uncorrected, every flat surface comes out bowl-shaped, fusion smears
  into streaky fans, and edge pixels fall outside the preset's disparity band.
  The decoder searches the band widened by the bias range and subtracts
  `24.44·u² − 0.745·uv + 0.06·v²` (`ALL3DSCAN_POP4_DISPX` overrides; `0,0,0`
  disables). Linear terms can't be separated from surface tilt and are not
  modelled.

Decoder (`Pop4DepthDecoder`; CUDA when available, else CPU + OpenMP):

1. Left = image 9, right = image 4 (`ALL3DSCAN_POP4_SWAP_LR=1` swaps them).
2. Resample the right image onto left rows with the quadratic row map
   (`ALL3DSCAN_POP4_RECT=c0,…,c5` overrides the built-in fit).
3. [1 4 6 4 1] blur, 7×7 census, Hamming cost.
4. 4-direction semi-global aggregation (`_P1`=16, `_P2`=120).
5. Winner-take-all with a uniqueness gate (`_UNIQ`=0.05), parabolic sub-pixel
   refinement, left-right check (`_LRDIFF`=1), and a texture gate on the left
   speckle (`_TEXTURE`=1.5).
6. 3×3 median, then speckle-region removal (`_SPECKLE_REGION`=80,
   `_SPECKLE_DIFF`=1).
7. Output 320×512 depth plus grey texture taken from the left ambient images.

On the dumped frames this gives about 50k valid depth samples per frame
(31% of the image, and most of the speckle-lit box face). The textureless
floor is rejected rather than filled with noise. The old decoder produced
about 5k samples per frame, and they were noise.

**GPU path.** `Pop4StereoCuda.cu` ports steps 2–5 (alignment through
winner-take-all) and produces the same disparity as the CPU matcher. It is
built with `--fmad=false`, uses integer SGM, and puts one warp per scan line
with no block barriers. A unit test checks GPU output against CPU, and the two
real dumps were byte-identical. On an RTX 5060 (sm_120, CUDA 13.4) the GPU
match takes ~2.2 ms (SGM 1.0 ms). The full decode takes ~9 ms, against ~32 ms
CPU-only; the rest is CPU clean-up (median, speckle regions, texture).
`ALL3DSCAN_POP4_CUDA=0` forces the CPU path. `ALL3DSCAN_POP4_DEBUG=1` prints
per-stage GPU timings. A device error falls back to the CPU for the rest of
the process.

```sh
cmake -S . -B build -DCMAKE_CUDA_COMPILER=/opt/cuda/bin/nvcc   # arch defaults to native
```

Calibration is still approximate: fx comes from a 46° FOV across 320 px, and
the **provisional baseline is 28 mm**, chosen so the measured ~35 px maps to
roughly 300 mm. Verify it with a ruler and correct it with
`ALL3DSCAN_POP4_BASELINE_MM` (Z ∝ B). Each unit likely needs its own row-map
fit:

```sh
ALL3DSCAN_POP4_DUMP_DIR=/tmp/pop4 all3dscan --probe-pop4   # dumps ~30 frames
python3 tools/re_probe/pop4_rectify_fit.py /tmp/pop4       # prints ALL3DSCAN_POP4_RECT=…
all3dscan --decode-dump /tmp/pop4/pop4_640x2560_000.y16 disp.pgm  # offline check
```

Still open: factory camparam (true fx, baseline, and full rectification
including the x direction), the role of the four ambient exposures (possibly
AE or background subtraction), and the blue-laser mode.

## Native C++ milestone (2026-07-18)

All3DScan now contains a native `RevopointPop4Protocol` backend:

- opens the confirmed `2207:110c` device through libusb;
- detaches `uvcvideo` from depth VideoControl interface 0;
- sends XU unit 4 CS10 (`01 00 00 00`) and the 60-byte CS7 settings payload;
- releases the interface and reattaches `uvcvideo`;
- discovers the matching V4L2 capture node through sysfs/VID/PID and advertised
  format instead of assuming `/dev/video0`;
- captures **640×2560** packed Y16 when advertised (five stacked 640×512
  planes), with **640×512** as fallback;
- runs an approximate full-field decoder (`Pop4DepthDecoder`): four-step phase
  → row phase match → Q-based mm using FOV/baseline defaults marked
  `ApproximatePop4FullField`.

The native smoke test:

```sh
./build/all3dscan --probe-pop4
```

reports packed-plane nonzero counts and whether metric decode succeeded.
Factory `camparam.yaml` / true `depthScale` (`PROPERTY_EXT_DEPTH_SCALE=0x0918`)
are still required for absolute millimetre accuracy — the shipped path is
explicitly approximate.

For physical target calibration before factory parameters are available, the
assumed 55 mm stereo baseline can be overridden without rebuilding:

```sh
ALL3DSCAN_POP4_BASELINE_MM=55 ./build/all3dscan --probe-pop4
```

Measure a planar target at a known distance and adjust this value
proportionally (`newBaseline = oldBaseline × knownDistance / measuredDistance`).
Accepted values are 20–120 mm.

### CUDA stereo decode (optional)

When built with `ALL3DSCAN_WITH_CUDA=ON` (default if a CUDA toolkit is found),
`Pop4DepthDecoder` runs phase + disparity matching on the GPU and falls back to
CPU on failure. Force CPU with `ALL3DSCAN_POP4_CUDA=0`. Rebuild:

```sh
cmake -S . -B build -DALL3DSCAN_WITH_CUDA=ON
cmake --build build -j
```

CUDA speeds matching; it does **not** replace factory `camparam` / Q accuracy.
The status string reports `CUDA` or `CPU` in the POP4 backend name.

### Robust disparity — fixing the "green blob / slab" (2026-07-21)

Symptom: live POP4 scans ran (CUDA active, depth view plausible) but the fused
3D result was a dense green cube/blob instead of the real object (a handheld
fan).

Root cause: the four-step phase is a **single-frequency wrapped phase** (0..2π),
which is *periodic* across the field. The winner-take-all disparity search
matched wrapped phase per pixel with only a weak margin gate, so the depth
clamp (210–500 mm → disparity ≈ 42–99 px, narrower than one fringe period)
left essentially one surviving periodic candidate per pixel at a nearly
constant disparity. That back-projects to a **fronto-parallel slab**; ICP then
fuses slabs from every sweep pose into a filled cube. Foreground isolation also
kept the background plane, and no median/speckle cleanup removed wrong-fringe
matches.

Fixes (mirrored in `Pop4DepthDecoder.cpp` **decodeCpu** and
`Pop4StereoCuda.cu`, driven by shared `DecodeParams`):

- **Left↔right consistency**: match L→R and R→L, keep only mutually consistent
  disparities (`|dispL − dispR| ≤ lrMaxDiff`). Kills wrong-fringe matches.
- **Uniqueness**: additive margin **and** a ratio test against the best rival at
  a *different* fringe period.
- **3×3 disparity median** + **5×5 local-support speckle removal** before the
  disparity→depth conversion.
- **Foreground isolation**: RANSAC removal of the dominant *fronto-parallel*
  plane (`isolateForegroundObject`) before nearest-cluster selection, so the
  object relief stands out of the slab. Guarded so it never empties the cloud
  and only fires on large, near-perpendicular planes.

Source label stays `ApproximatePop4FullField` (no factory-accuracy claims).

Tuning env knobs (all optional; sensible defaults on):

```sh
ALL3DSCAN_POP4_LRCHECK=1      # left-right consistency (default on)
ALL3DSCAN_POP4_UNIQ=0.75      # best < UNIQ*rival ratio test
ALL3DSCAN_POP4_MARGIN=0.03    # additive cost margin
ALL3DSCAN_POP4_MEDIAN=1       # 3x3 disparity median
ALL3DSCAN_POP4_SPECKLE=1      # local-support speckle removal
ALL3DSCAN_POP4_SPECKLE_SUPPORT=6
ALL3DSCAN_POP4_MAXCOST=0.15   # phase-agreement gate
ALL3DSCAN_POP4_DEBUG=1        # stderr disparity/valid% histogram (every 15 frames)
```

Existing knobs (`ALL3DSCAN_POP4_CUDA`, `_SWAP_LR`, `_STEREO_BAND`,
`_BASELINE_MM`) are unchanged. If a scan is still blobby, first try
`ALL3DSCAN_POP4_DEBUG=1` to inspect disparity spread; a near-zero std means the
phase is still collapsing (raise `_UNIQ` toward 0.5, raise `_MARGIN`), while too
few valid points means over-filtering (lower `_SPECKLE_SUPPORT`, or set
`_LRCHECK=0`).

## Packed phase-stream milestone (2026-07-19)

Live captures of every advertised Y16 size corrected the earlier assumption
that `640x512` was a useful complete scan frame:

- `640x512` was partial/sparse in the tested state (nonzero data only in rows
  0-255).
- `640x1024` populated one 640x512 half in the tested state.
- `640x2560` produced five complete 640x512 temporal planes.
- Each 640x512 plane contains two 320x512 views side-by-side. The scene is
  visibly duplicated once per stereo camera.

ARM64 analysis of APK `libRPASpeckleStereo.so` confirms the matching decoder:

1. Split the first four temporal planes into left and right image vectors.
2. For each camera compute `x = I0-I2`, `y = I1-I3`, and wrapped phase
   `atan2(y,x)`; reject modulation below 3.
3. Rectify both phase maps with per-device stereo calibration.
4. Match phase along epipolar rows with subpixel refinement to obtain uint16
   disparity.
5. Map disparity through a 65,536-entry LUT derived from the OpenCV stereo
   `Q` matrix and the SDK depth scale.

The fifth temporal plane is auxiliary intensity/confidence data; its exact
role is not yet confirmed. `tools/re_probe/pop4_y16_analyze.py` implements
the confirmed splitting and four-step wrapped-phase stage. A physical fixture
produced valid phase for roughly 61% of the combined stereo pixels.

**Native status (2026-07-19):** `RevopointPop4Protocol` + `Pop4DepthDecoder`
now implement steps 1–2 and an approximate stand-in for 4–5 (FOV-based
intrinsics, ~55 mm baseline, `Z = fx·B / disparity`, clamped 210–500 mm).
Step 3 (factory rectification / `camparam`) remains open. Do not treat
approximate mm as factory-accurate until Q/`0x0918` are recovered from the
device.

APK static analysis (2026-07-19) resolved the depth-scale **property ID** to
`0x0918` (`PROPERTY_EXT_DEPTH_SCALE`) and confirmed a POP4 SDK fallback of
`0.01f` when that read fails. The XU framing that carries `0x0918` is still
unknown — see [`APK_REVOSCAN_6.0.2.4.md`](APK_REVOSCAN_6.0.2.4.md). Do not send
`0x0918` as a raw control selector.

## TSDF live-fusion Complete path (2026-07-19)

`Complete` now prefers **volumetric TSDF reconstruction** over a single Poisson
pass on the fused point cloud — this is closer to how RevoScan builds its live
model (frame-to-model tracking + volumetric integration) than accumulating a
cloud and Poisson-meshing it once.

Data flow:

1. `ScannerController` retains the full metric depth map + intrinsics of each
   metric frame (`lastMetricDepth()` / `lastIntrinsics()`), not just the
   isolated cloud.
2. `MainWindow::onMetricFrame` forwards these via
   `ScanPipeline::submitMetricFrame`.
3. The pipeline's ICP worker recovers each frame's camera→world pose (unchanged
   live path) and, subject to a motion gate (≥8 mm or ≥~3°, capped at 160
   frames), snapshots a `DepthKeyframe` `{depthMm, intrinsics, pose}`.
4. On `Complete`, if ≥4 keyframes exist, the pipeline writes raw uint16 depth
   bins + a JSON manifest to a temp dir and calls the new `tsdf` worker command.
   `mesh_worker.py::tsdf_reconstruct` integrates each frame into an Open3D
   `ScalableTSDFVolume` (`extrinsic = inv(pose)`, depth cropped to the current
   working-distance band, `depth_scale = 1000`) and extracts a watertight mesh.
   The mesh is written as **ASCII PLY** so the lightweight C++ parser can read
   it (Poisson/smooth writes are now ASCII too).
5. Any TSDF failure (no Open3D, empty volume, too few keyframes) falls back to
   the previous Poisson path; the TSDF reason is surfaced in the error string.

Caveats until factory rectification lands: keyframe poses come from approximate
metric depth, so the TSDF surface inherits the same scale uncertainty as the
decoder. Integration uses the full depth map (not the isolated cloud) cropped to
the isolation band, so background inside the band can leak in — crop after
Complete if needed.

## Registered IR-albedo texture (2026-07-19)

The live model and TSDF mesh are now **textured** instead of untextured/gray.
The four-step phase planes carry, per left-view pixel, a DC term
`A = (I0+I1+I2+I3)/4` — the surface's IR albedo under the projected pattern.
Because it comes from the *same* left camera pixels as the decoded depth, it is
inherently registered with zero depth↔RGB extrinsics:

- `Pop4DepthDecoder::decode` fills `RawFrame.rgb` (320×512×3) with this DC term
  as grayscale (mild gain `kTextureGain`). `pointcloud::fromDepthFrame` already
  maps `rgb` onto point colors, so the live cloud is shaded immediately.
- `ScanPipeline` retains the texture per `DepthKeyframe` and writes a `.rgb`
  companion per keyframe; `mesh_worker.py::tsdf_reconstruct` loads it as the
  Open3D color image so `extract_triangle_mesh` returns a colored surface
  (ASCII-PLY colors parsed back into `TriangleMesh`).

This is **grayscale IR texture**, not the POP4 RGB camera. True color from the
separate visible-light sensor is a larger follow-up: it needs (a) capturing the
RGB UVC node on Linux and (b) a depth→RGB extrinsic + intrinsics to project
depth points into the color image. Both are still open (no factory `camparam`).

## Live tracking / fusion improvements (2026-07-19)

Real-time scanning was tightened to feel closer to RevoScan's live model:

- **ICP recovery**: tight pass → wide correspondence (~50 mm) around the last
  pose → identity relocalization when the user returns to a known view.
- **Reject noisy poses**: fitness floor + RMSE gate so bad frames never corrupt
  the model; `lastPose_` is preserved across Lost frames as a prediction.
- **Denser live model**: ICP on a 5 mm cloud for speed; fuse a 2.5 mm downsample
  of the full frame into the document.
- **Coverage tint**: well-aligned frames tint newly fused voxels green (newest
  sample wins in the voxel grid) so freshly covered surface pops like RevoScan.
- **HUD**: tracking label shows fitness %, model point count, and TSDF keyframe
  count (`KF`).

Still open for live feel: async Complete with ETA, and factory calibration
for less noisy depth.

## Live shaded mesh preview (2026-07-19)

During scanning with **Live Fusion** + **Live Mesh** (default on), the Scan
viewport shows a growing **shaded triangle mesh** instead of only points:

1. Each tracked metric depth frame is converted to an organized depth mesh
   (`geometry::meshFromOrganizedDepth`, stride 2, discontinuity reject).
2. Vertices are transformed by the live ICP pose and voxel-welded into an
   accumulating preview (`mergeMeshVoxel`, ~4 mm, capped ~180k verts).
3. Updates are throttled (~8 Hz) and rendered with the existing mesh shader
   (clay when Color is off, IR texture when on).

This is a fast preview surface — Complete still runs TSDF/Poisson for the
final Model mesh. Toggle **Live Mesh** off to fall back to the point cloud.

## Model stage tabs (2026-07-19)

The Edit/Model page now mirrors Revo Scan's post-scan workspace with
`Raw / Point Clouds / Meshed / Textured` stage tabs over one viewport:

- **Raw** — fused metric cloud, color off (plain geometry).
- **Point Clouds** — fused cloud with IR-albedo color.
- **Meshed** — the TSDF/Poisson surface as a shaded clay mesh.
- **Textured** — the same surface with its per-vertex IR texture.

`PointCloudView` gained a triangle-mesh renderer (indexed draw, per-vertex
normals, camera-headlight shading) alongside the point renderer; selection
editing stays on the two cloud stages. `Complete` lands on the richest available
stage (Textured if the mesh has colors, else Meshed). Not yet matched from the
reference screen: an async "Processing… (ETA)" dialog (Complete still runs
synchronously) and a separate re-run "Fusion" action.

## POP4 “AI-powered” parity (host vs device)

Marketing for POP4 as an **AI-powered scanner** refers almost entirely to
**host-side RevoScan / Revo AI features**, not to a neural net inside the
USB depth path. The sensor still delivers structured-light / stereo phase
data; AI layers improve registration, isolation, and mesh cleanup after
(or beside) metric depth.

| Layer | Where it runs | RevoScan role | All3DScan today | Native candidate |
| --- | --- | --- | --- | --- |
| Four-step phase → disparity → depth | Device + host decoder | Core depth | `Pop4DepthDecoder` (approx mm) | Factory `camparam` / Q / `0x0918` |
| Marker-free tracking | Host | Revo AI tracking | ICP live fusion (`ScanPipeline` / `Registration`) | Learned registration / loop closure |
| Volumetric fusion | Host | Live model integration | TSDF on Complete (`mesh_worker tsdf`), Poisson fallback | Real-time incremental TSDF |
| Surface texture | Host | RGB-camera color | Registered IR-albedo grayscale (decoder DC term) | RGB UVC capture + depth→RGB extrinsic |
| Object vs background | Host | AI segmentation | Heuristic `isolateForegroundObject` | Lightweight segmentation model |
| Mesh cleanup / hole-fill | Host post | AI mesh tools | Mesh worker + Edit panel | Learned denoise / hole-fill pass |

**Implications for this project:**

1. Closing the **depth accuracy** gap (factory stereo calib + true depth
   scale) remains the priority for exportable millimetres.
2. Closing the **AI UX** gap is optional and separable: ship geometric
   equivalents first, then swap in learned models without changing USB
   arming or the packed Y16 layout.
3. Do **not** ship proprietary Revo AI model weights or `lib3DCamera.so`.
   Any learned parity must use open weights or models we train/license
   ourselves.

**Suggested order if we pursue AI parity later:**

1. Learned **segmentation** (biggest visible win vs table/background).
2. Learned **frame registration / loop closure** (less drift on flat /
   featureless objects).
3. Learned **mesh denoise / hole-fill** after Complete.

Gaussian splat / full Revo AI reconstruction stay out of scope until
metric depth and basic AI parity are solid.

## Capture-backed protocol import (2026-07-19)

Official vendor control sequences (mode, lighting, blue laser, calibration
reads, emitter-off) are **not yet confirmed by USBPcap**. Until captures land:

- Linux arming remains the empirical CS10 + CS7 sequence above.
- Metric decode, lighting UI, and blue-laser mode stay disabled / raw-preview.
- Do **not** invent selector names or off commands here.

Capture procedure and import pipeline:

- Checklist: [`USBCAP_CHECKLIST.md`](USBCAP_CHECKLIST.md)
- Windows PCAPNG → TShark JSON → `tools/re_probe/pcapng_import.py`
- Dry-run / live replay: `tools/re_probe/xu_probe.py --sequence … [--dry-run]`

Only capture-backed CS payloads and a verified projector/laser-off sequence
may be promoted into `RevopointPop4Protocol` and this notes file.

## Background reading (not POP4-specific, but relevant context)

- `frostworx/revopoint-pop2-linux-info` (GitHub): the POP2 runs an embedded
  Linux system with SSH exposed (default root password `internet`), open
  ports 22/tcp and 80/tcp. This is the POP2's *host-side control channel*
  finding, not a USB structured-light streaming protocol, and POP2's
  architecture may or may not resemble POP4's. Worth checking whether POP4
  exposes similar embedded services when first connected.
- Revopoint's official `Revopoint/3DViewer` (GitHub, GPL-3.0) is a Qt5/CMake
  app built against their proprietary "3DCamera" SDK. It doesn't include
  POP4 support and its SDK is closed-source, but its structure is a useful
  reference for how they structure Qt + camera-control apps.
- PlusToolkit `PlusLib` has a `Revopoint3DCamera` device
  (<https://pluslib.readthedocs.io/en/latest/devices/DeviceRevopointSurface.html>)
  that also runs on Linux (Ubuntu ≥18.04) **only via the closed Revopoint
  3D Camera SDK** (tested SDK 2.4.0). Not a clean-room decoder, but it
  corroborates several facts: the SDK exposes both `DEPTH` and `PCL`
  (x-y-z point cloud) frame types (depth→cloud is host/SDK-side, matching
  our `fromDepthFrame`); an example stream config uses `FrameWidth=1920`,
  `FrameRate=8` — consistent with the advertised **`1920×512`** mode
  alongside our packed `640×2560`; and the SDK-wide default `DepthRange` is
  `5 500` mm (generic default, not POP4-specific — our 210–500 clamp still
  matches POP4's working band). It also references a udev-rules repo
  (`latimagine/PlusHelpers`) worth comparing to
  `resources/70-all3dscan-scanners.rules` if permission gaps appear.
- No public reverse-engineering of POP4's USB protocol was found as of
  2026-07-11.

## Step 1: Identify the device

Once connected:
```
lsusb
lsusb -t
lsusb -v -d <vendor>:<product>   # full descriptor dump, once IDs are known
```
Record vendor ID, product ID, and all interface/endpoint descriptors here.
Update `resources/devices.json` and `resources/70-all3dscan-scanners.rules`
with the real values.

### Findings (2026-07-16)

`lsusb` wasn't installed on the dev machine; descriptors were read directly
from `/sys/bus/usb/devices/<bus-port>/` instead (works identically, no
extra packages needed).

**Device-level:**
| Field | Value |
|---|---|
| idVendor | `2207` (Fuzhou Rockchip — the SoC vendor, not Revopoint itself) |
| idProduct | `110c` |
| bcdDevice | `0601` |
| manufacturer string | `Chishine3d` (Revopoint's manufacturing entity) |
| product string | `REVO_PRODUCT` (generic, not POP4-specific in the string itself) |
| bDeviceClass/Sub/Proto | `ef/02/01` (Miscellaneous — Interface Association Descriptor, standard for composite devices) |
| bNumInterfaces | 5 |
| bMaxPower | 500 mA |
| USB version | 2.00, High Speed (480 Mbps) |
| serial | `D26545575B6S00E1B` |

**Interface layout — the device is a UVC + HID composite, not a bespoke
bulk protocol:**

| Interface | Class | Subclass | Role |
|---|---|---|---|
| 0 | `0e` (Video) | `01` (VideoControl) | Depth function control |
| 1 | `0e` (Video) | `02` (VideoStreaming) | Depth function stream |
| 2 | `0e` (Video) | `01` (VideoControl) | RGB function control |
| 3 | `0e` (Video) | `02` (VideoStreaming) | RGB function stream |
| 4 | `03` (HID) | — | Vendor control channel: 2 interrupt endpoints (`0x01` OUT, `0x83` IN), both `wMaxPacketSize=0x400`, `bInterval=4` |

All 5 interfaces bind to stock Linux drivers with **no custom kernel
module needed**: interfaces 0-3 → `uvcvideo`, interface 4 → `usbhid`.
This produced standard device nodes:

- `/dev/video0` — depth camera, capture (`REVO_PRODUCT: POP4-REVO-DepthCa`)
- `/dev/video1` — depth camera, metadata-only companion node
- `/dev/video2` — RGB camera, capture (`REVO_PRODUCT: POP4-REVO-RGBCam`)
- `/dev/video3` — RGB camera, metadata-only companion node
- `/dev/hidraw7` (index varies by system) — the HID control interface

**Depth camera (`/dev/video0`) supported formats** (`v4l2-ctl -d /dev/video0
--list-formats-ext`):
- `MJPG` 1280x1024 @ up to 30fps
- `YUYV` 1280x1024 and 640x512 @ up to 15fps
- `Y16 ` (16-bit greyscale, note trailing space in the fourcc) at four
  sizes: 640x512, 640x1024, 640x2560, 1920x512 — all @ up to 15fps

The non-square multiples in the Y16 sizes (1024=512×2, 2560=512×5,
1920=640×3) strongly suggest these are **multiple raw structured-light
pattern captures packed into one V4L2 buffer** (e.g., a Gray-code or
phase-shift pattern sequence), not pre-computed depth-in-mm. Decoding
those patterns into an actual depth map is likely where Revopoint's
proprietary logic lives — this is probably the crux of the RE effort, not
the USB transport itself.

**RGB camera (`/dev/video2`)** only advertises `MJPG` 1280x1024.

### Step 1 result

Real VID:PID (`2207:110c`) recorded in `resources/devices.json` and
`resources/99-all3dscan-scanners.rules` (also added a hidraw permission rule,
since `/dev/hidraw*` defaults to root-only and interface 4 is needed for
control).

## Phase 1 tooling (Python prototyping, `tools/re_probe/`)

Separate from the C++ app — these are throwaway probing scripts, not
production code. Install deps with `pip install -r
tools/re_probe/requirements.txt`.

- `depth_capture.py` — V4L2 capture harness for `/dev/video0` (Y16 raw
  depth). Standalone: dumps per-frame min/max/nonzero stats. Also
  importable — `nonzero_score()` is the scoring function `hid_probe.py`
  uses to detect when a HID command changes the depth stream. Verified
  working 2026-07-16 (matches the manual `v4l2-ctl` capture: baseline
  ~35/327680 nonzero pixels, projector off).
- `hid_probe.py` — blind brute-force sweep over HID opcodes on the
  control interface, scoring each candidate against `depth_capture`'s
  nonzero count and logging every `(opcode, response, score)` to
  `hid_probe_log.csv`. Unblocked 2026-07-16 once the udev rule from
  `resources/99-all3dscan-scanners.rules` was installed on the real machine.
  Ran a full 0x00-0xFF sweep twice (once with a wrong 64-byte frame,
  once corrected to the real 129-byte frame per the actual HID report
  descriptor) — **zero hits both times, zero device responses at all**.
  See "HID control channel: findings" below for why — the real control
  channel turned out to be a UVC Extension Unit, not this HID interface
  (or at least not with simple single-byte framing).
- `usbmon_parse.py` — parser for `usbmon` text captures, filtered to
  endpoints `0x01`/`0x83` (the HID interface's OUT/IN endpoints). Not yet
  used — became lower priority once the XU path (below) opened up a
  faster route to real control.
- `xu_probe.py` — GET/SET probing over the UVC Extension Unit found on
  interface 0 (see below). This is the active line of investigation as
  of 2026-07-16.
- `xu_arm_replay.py` — replay best-known arm sequence (CS10 + CS7 pop4
  payload) with optional gstreamer depth scoring (2026-07-18).
- `xu_arm_probe.py` — systematic SET candidate sweep scored by depth
  nonzero count.

## Windows-app analysis removed (2026-10-16)

Sections derived from the Revopoint Windows application were removed at the
repository owner's request. Do not add findings from that application to
this repository. Protocol facts used by the code are recorded in the
device-measured and Android-SDK sections above and below.

## HID control channel: findings (interface 4)

Ruled out as the laser/projector control path, at least for simple
framing: two full brute-force sweeps (wrong-size and correct-size, see
`tools/re_probe/hid_probe.py` above) and hand-crafted JSON-RPC attempts
all produced zero response and zero visible effect on the depth stream.
Not fully closed off — a checksum/handshake-gated framing we haven't
guessed could still be in play — but deprioritized in favor of the UVC
Extension Unit path below, which is already confirmed live.

## UVC Extension Unit (found 2026-07-16) — active investigation

The depth (interface 0) and RGB (interface 2) VideoControl interfaces
each declare a **vendor Extension Unit** in their raw class-specific
descriptors — invisible to `v4l2-ctl --list-ctrls` because `uvcvideo`
only auto-exposes XUs it recognizes by GUID, and this one isn't in its
known list. Found by reading the raw config descriptor via `pyusb`
(`intf.extra_descriptors`) since `usbmon`/debugfs weren't available in
the sandbox:

- GUID: `C2211A6D-787E-3C4A-AC06-7E434B676F9A`
- Unit ID: `4`
- Declared controls (bmControls bitmap `ff a2 a7`, bNumControls=14):
  selectors 1-8, 10, and 14 are active; 9, 11, 12, 13 are not.
- Present identically on both interface 0 (depth) and interface 2 (RGB)
  — each camera function has its own instance of this XU.

**Accessing it requires detaching the kernel's `uvcvideo` driver from
the interface first** (`usb.core.Device.detach_kernel_driver()` /
`usb.util.claim_interface()`), since libusb refuses interface-recipient
control transfers ("Resource busy") while the kernel driver holds it.
Reattach afterward (`attach_kernel_driver()`) to restore `/dev/video0`.

**Caution — sandbox-specific(?) disconnect risk**: detaching interface 0
once caused the entire composite device to drop off the bus (`/dev/video*`
and `/sys/bus/usb/devices/1-3` disappeared entirely, not just the
targeted interface). It re-enumerated on its own after a few seconds
with no action needed. Not confirmed whether this is a quirk of this
specific USB-passthrough dev sandbox or would also happen on bare metal
— be ready for it either way, and don't panic if it happens (wait ~5s,
recheck `/sys/bus/usb/devices/1-3/idVendor`, don't force a physical
replug prematurely).

**Standard UVC control requests used** (`bmRequestType`/`bRequest`/
`wValue`/`wIndex` per the UVC spec, XU addressed via
`wIndex = (unit_id << 8) | interface_number`, control selector via
`wValue = cs << 8`):

| CS | GET_LEN | GET_CUR (at rest) | Notes |
|---|---|---|---|
| 1 | 60 | all zero | unidentified — likely a structured param block |
| 2 | 60 | all zero | unidentified |
| 3 | 4 | `89130000` LE = `5001` | matches `exposure_time_absolute` reported by standard UVC camera controls — probably mirrors/reports current exposure |
| 4 | 60 | all zero | unidentified |
| 5 | 2 | `0000` | candidate enable/mode flag; **SET_CUR with a 2-byte payload timed out on the request itself; a 1-byte payload was accepted by the write call but the immediate GET_LEN readback then also timed out**, and a fresh readback moments later showed it back at `0000`. Inconsistent — possibly needs an exact-format payload the firmware validates before ACKing, or isn't writable at all from this state. |
| 6 | 60 | ASCII `"v5.3.80.20260427\|v101.8.6.0414"` | **firmware/algorithm version string** — confirmed useful read-only control |
| 7 | 60 | all zero | unidentified |
| 8 | 60 | all zero | unidentified |
| 10 | 4 | `00000000` | **SET_CUR to `01000000` succeeded and reads back correctly, confirmed clean (no disconnect) on a second try with `tools/re_probe/xu_probe.py`** — held for 6 depth frames afterward, nonzero-pixel count stayed at baseline (~35/327680). Write path definitely works; this specific value on this specific control does not visibly fire the laser. Not fully ruled out (could need a companion control set at the same time, e.g. alongside CS=5) but deprioritized. |
| 14 | 60 | all zero | unidentified |

**Next steps for this thread:**
- Retry CS=10 SET_CUR without an intervening device reset, holding the
  interface claimed across both the write and several seconds of
  `depth_capture.py` polling, to get a clean before/after comparison.
- Try CS=5 SET_CUR with a 1-byte or different-endianness payload (the
  timeout suggests the device didn't like the length or format we sent).
- Try the same GET/SET sweep against interface 2's copy of the XU
  (RGB function) — control semantics may differ per function.
- For the six 60-byte all-zero blocks (CS 1,2,4,7,8,14): try writing a
  plausible structured payload modeled on `pop4.json`'s step fields
  (gain, exposure, `crossLaserLight`, `singleLaserLight`, `irLum` — all
  small integers that would fit as e.g. a run of `int32`/`float` fields)
  rather than a single flag byte, since these are clearly not simple
  toggles.

## Session 2026-07-18 — XU dump, GET_INFO, arming hit (native Ubuntu)

Environment: project `.venv` with `pyusb` + `numpy` + `opencv-python-headless`
(+ existing `hidapi`). Depth scoring via gstreamer
`GRAY16_LE` 640×512 (no `v4l2-ctl` on host). Device live at `2207:110c`,
`/dev/video0` + `/dev/hidraw7`.

### XU dump (interface 0 = depth VC; interface 2 identical)

| CS | GET_LEN | GET_INFO | GET_CUR (rest) | Notes |
|---|---|---|---|---|
| 1 | 60 | `03` (R/W) | zeros | structured block; SET accepted, GET stays zero |
| 2 | 60 | `03` | zeros | same |
| 3 | 4 | `03` | `89130000` (=5001) | exposure mirror; MIN=`581b0000` |
| 4 | 60 | `03` | zeros | MAX first dword=`1`; **SET can disconnect whole composite** |
| 5 | 2 | `03` | `0000` | MAX=`0100` (LE enable=1); **2-byte SET times out + disconnect** |
| 6 | 60 | `01` (RO) | `v5.3.80.20260427\|v101.8.6.0414` | firmware string |
| 7 | 60 | `03` | zeros | **arm candidate** (see below); SET is fire-and-forget |
| 8 | 60 | `03` | zeros | same family as 7 |
| 10 | 4 | `03` | `00000000` | SET `01000000` sticky; alone does **not** raise depth score |
| 14 | 60 | `03` | zeros | MAX first byte `ff` |

Reproduce dump:

```sh
.venv/bin/python tools/re_probe/xu_probe.py --interface 0 --dump
.venv/bin/python tools/re_probe/xu_probe.py --interface 2 --dump
```

### Windows-app notes removed (2026-10-16)

Material derived from the Revopoint Windows application was removed at the
repository owner's request. Do not add findings from that application to
this repository.

### Arming results (depth nonzero/frame @ 640×512 Y16)

| Trial | Result |
|---|---|
| Baseline (projector off) | ~34–35 |
| CS10=`01000000` alone | sticky, score stays ~35 |
| CS5=`0100` (2-byte) | timeout + full USB drop (~few s recover) |
| CS4 flag / ASCII SET | can drop device |
| Raw HID PreISP ASCII | miss |
| **CS10=`01000000` then CS7=pop4 int32 block** | **HIT: score → ~7k–24k** |
| CS7=pop4 alone | HIT in some states, miss in others — prefer CS10-first |
| After arm, GET CS7/CS10 | often zeros / CS10 may clear; **score stays high** until USB re-enum |

pop4 60-byte payload (LE `int32` × 5 + 40 zero bytes), from
`Resources/config/calibration/stepInfo/HighResolution/pop4.json` step 0:

```
gain=1, exposure=800, irLum=130, crossLaserLight=780, singleLaserLight=706
hex: 0100000020030000820000000c030000c2020000 + 40×00
```

Replay helper:

```sh
.venv/bin/python tools/re_probe/xu_arm_replay.py --score
# equivalent manual:
.venv/bin/python tools/re_probe/xu_probe.py --interface 0 --cs 10 --set 01000000
.venv/bin/python tools/re_probe/xu_probe.py --interface 0 --cs 7 \
  --set 0100000020030000820000000c030000c202000000000000000000000000000000000000000000000000000000000000000000000000000000000000
```

Broader sweep harness (optional): `tools/re_probe/xu_arm_probe.py`.

### Caveats / next steps

- Arming is **stateful in firmware**: XU GET_CUR does not reliably reflect
  “projector on”; use depth nonzero score. Clearing may need USB re-plug /
  `authorized` sysfs toggle (needs root) — `dev.reset()` often fails with
  `Entity not found` from userspace here.
- Exact field layout inside the 60-byte CS7 block is still guessed (5× int32
  from pop4.json). Narrow which fields matter; test CS8/CS1/CS2 with same
  layout after CS10.
- Capture a real vendor USB session (`usbmon`) to confirm whether
  production uses CS7 or HID-wrapped `EXECUTE_CMD` / `WRITE_READ_HID`.
- Map `PROPERTY_EXT_*` numeric IDs via disassembly or a logged
  `type=%04X` session — strings alone are insufficient.

## Step 2: Capture USB traffic

Preferred: run the official vendor app while capturing:
- Linux native: `usbmon` + Wireshark (`sudo modprobe usbmon`, capture on
  `usbmonN` interface matching the bus the device is on).
- Windows: USBPcap + Wireshark, or a Windows VM with USB passthrough if
  capturing from the host.

Save captures to `tools/captures/*.pcapng` (gitignored by default — check
in only sanitized/annotated captures if useful for other contributors, not
raw dumps that might contain unrelated traffic).

Capture at minimum:
1. Device connect/enumeration handshake (cold plug-in through app
   recognizing the device).
2. Start of a scan (single-frame or live preview) — the init/config command
   sequence.
3. Steady-state streaming (a few seconds) — frame format/cadence.
4. Stop scan / disconnect.

## Step 3: Analyze

Questions to answer and document here as they're resolved:
- [x] Control vs bulk vs interrupt transfers used for commands vs data?
      Video data comes through the standard UVC isochronous/bulk pipes
      (handled transparently by `uvcvideo`/V4L2, no custom transport code
      needed for the pixel data itself). Commands go over the HID
      interface's interrupt endpoints (`0x01` OUT / `0x83` IN).
- [ ] Command framing: header format, opcode table, checksum/CRC if any.
      **Blocked**: `/dev/hidraw7` (this device's HID node) is root-only by
      default and the dev sandbox used for this session has no `sudo`, so
      we haven't captured a single HID report yet. Needs the udev rule in
      `resources/99-all3dscan-scanners.rules` installed on a real machine (`sudo
      cp ... && udevadm control --reload-rules && udevadm trigger`), or
      running as root once, to read/write `/dev/hidraw*`.
- [x] Frame data format (partial): captured raw `Y16` frames at 640x512
      from `/dev/video0` via `v4l2-ctl --stream-mmap` with **no scan
      triggered**. Result: only ~35/327680 pixels nonzero, at fixed
      positions, consistent across an 8-frame burst — i.e. the depth
      pipe is alive and streaming, but the laser/structured-light
      projector is almost certainly off, because nothing arms it yet.
      That arming is expected to be one of the HID commands above.
      Still open: once the projector *is* on, is Y16 raw multiplexed
      pattern data (per the odd 512×2/512×5/640×3 buffer sizes noted in
      Step 1) or something else? Requires HID access to test.
- [ ] Sensor resolution(s) — POP4 spec sheet mentions multiple modes
      (structured light vs blue laser); do they differ in frame format?
- [ ] Calibration data — is it read from the device (e.g., a "get
      calibration" command) or fixed/documented externally?
- [ ] Any required keep-alive/heartbeat commands during streaming?

Also noted (2026-07-16, same sandbox): attempting to stream `MJPG` from
the RGB camera (`/dev/video2`) via `v4l2-ctl --stream-mmap` hung
indefinitely (no frames, no error) where the depth camera's `Y16`/bulk-ish
stream worked fine. Not yet understood whether this is specific to this
sandboxed/virtualized USB environment (isochronous bandwidth is often the
first casualty of USB passthrough) or a real device quirk — retest on bare
metal before reading anything into it.

## Step 4: Implement

**This plan changes given the Step 1 finding that POP4 is a UVC/HID
composite device, not a bespoke bulk-USB device:**

- The video/depth pixel pipes do **not** need `src/usb/UsbDevice` or a
  custom `RevopointProtocol` transport at all — they're standard V4L2
  capture (`/dev/video0` depth, `/dev/video2` RGB), reachable with plain
  `open()`/`ioctl(VIDIOC_*)`/`mmap()`, or a small V4L2 wrapper. This is
  much simpler than the bulk-transfer path `IScannerProtocol` was
  designed around.
- `src/usb/UsbDevice` (libusb) is still relevant, but narrows to **just
  the HID control channel** (or it can move to `hidraw` ioctls instead of
  libusb, which is simpler for a HID interrupt endpoint) — sending
  "start scan" / "set mode" / laser on-off commands and reading status
  back.
- Once HID command framing is known (blocked above), implement
  `RevopointProtocol` as: HID commands to arm/configure the scan, V4L2
  capture for the actual depth/RGB frames, then decode the Y16 buffer
  (single depth-in-mm frame, or multiplexed raw patterns needing
  Gray-code/phase decode — TBD) into the point cloud pipeline. Still
  implements `IScannerProtocol` (`src/protocol/ScannerProtocol.h`) so
  `src/app/MainWindow.cpp` only needs `protocol::makeMockProtocol()`
  swapped for the real one, per the original design.
