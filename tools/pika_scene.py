#!/usr/bin/env python3
"""
Measure what a controlled Pika scene looks like to the decoder.

Milestone 3 asks for the data model of laser mode, and the part the offline work
could not answer is what the device actually reports about *where* the scene is.
The answer is in the frames, but only if the measurement is stated as a number:
a flat target at a known distance has to produce a number that moves with the
distance, or no reconstruction can be checked against anything.

What the frames hold, established by `pika_replay.py` and relied on here:

  * One observation is one frame period: a pattern-lit buffer and an ambient one,
    in either order, labelled by the device's own exposure tag.
  * The ambient buffer is the same scene at the same integration time with the
    projector dark, so `lit - ambient` is the projected pattern with the scene's
    own light removed. That is measured, not assumed: sweeping IR exposure
    (prop 2026) 200 -> 3000 moves the ambient floor 15.998 -> 17.072 and the
    pattern contribution 0.786 -> 7.191, so one integration time drives both
    buffers and the difference is a background subtraction, not a lucky pair.

What this tool does with that:

  * Subtracts ambient from lit for every observation of the recording.
  * Finds the projected lines as peaks of the row profile of that difference,
    then measures each line's row per column to sub-pixel accuracy by a 3-point
    centroid. Peaks, not contiguous bands: on a scene with depth the active rows
    run into one band hundreds of rows wide, and contiguity calls that one line.
  * Aggregates the same line across observations by per-column median, so one
    noisy period cannot set the number.
  * Follows each line along its own length and puts a sub-pixel position on
    every fourth row of it. The whole-frame row profile is what the line count
    used to come from, and on the bench it turned seven lines into 16 centers:
    a line that drifts 13-20 columns over the height of the frame occupies
    several rows of that profile, and each of them is a peak. Tracing is what
    keeps such a line one thing, and a position per row is what a triangulation
    needs - one number for the whole line is not where a line is.
  * Subtracts a closed-gate control run when one is given (`--control`). A run
    with every gate shut still subtracts to a repeating image, so part of any
    lit run's difference is that standing offset; the correlation between the
    two differences says how much.
  * Refuses saturated columns rather than centroiding them: a clipped peak has no
    centroid, and counting how many were dropped is what makes the rest believable.
    The same guard runs row by row along a traced line, where a clip is worse than
    a flat top: a profile with one side of its top flattened centroids to the side
    that still has a top, so the row returns a position that is wrong by a fraction
    of a line rather than no position at all. Each track carries the count as
    `clipped`. Measured on the recordings, what puts a clipped row in the trace is
    the exposure and not the target distance: the m4 bench set refuses none of its
    1400 traced rows per capture (0 to 229 clipped lit pixels in 1.2 million, none
    of them where a line is being read), while the over-exposed cardboard scene of
    captures/m3-target refuses 0.1% at 400 us, 8% at 1000 us and 24% at 2000 us.
  * Tags the result with the distance the target was actually placed at, so a set
    of runs becomes a dataset, and `--fit` reports how the line position moves
    with that distance - which is the resolution a depth decoder would inherit.
    `--holdout-mm` keeps one distance out of that fit and then recovers it, which
    is the only way the fit can be wrong rather than merely consistent.
  * Says what a fit is allowed to be believed for. `status` is 'validated' only
    when a held-out distance came back *inside a tolerance fixed before the run*
    (`--max-error-mm`); 'holdout-scored' when it came back and no tolerance was
    given; 'holdout-failed' when it did not come back or came back too far off;
    'fitted' when a line went through two or more distances and nothing was
    scored; 'not-fitted' when every run sits at the same distance; and 'refused'
    when the runs are not comparable at all - different axes, different device
    settings, or a traced line set that changes from run to run. It exits 0 only
    for 'validated', 2 when nothing was fitted, and 3 for everything in between,
    so a script cannot read a pile of measurements as a calibration.
  * Reports the spread between repeats of one placement in millimetres, because
    a holdout error with no error bar beside it is one draw and not a precision.

It reads a recording; it never touches the device. Capture with:

  python3 tools/pika_capture.py --lit line-mode-6 --exposure 1500 \
      --fps 30 --frames 32 --skip 10 --out captures/m3/flat-200mm

Then:

  python3 tools/pika_scene.py captures/m3/flat-200mm --distance-mm 200 \
      --control captures/m3/flat-200mm-off --write
  python3 tools/pika_scene.py --fit captures/m4/*/scene.json \
      --holdout-mm 250 --max-error-mm 10

`tools/pika_collect_distance.py` is the guided way to make the set of runs that
fit needs: it walks the bench through the placements, takes each closed-gate
control beside its lit run, checks every capture before the next one, and runs
the fit at the end.
"""

import argparse
import json
import math
import os
import statistics
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pika_replay import buffer_of, load_recording, observations  # noqa: E402

SUMMARY_NAME = 'scene.json'

# A pixel at or above this in the *lit* buffer is treated as clipped. Measured on
# the bench: at exposure 1000, 0.29% of lit pixels sit at 250 or above, rising to
# 0.93% at 3000. A clipped peak is flat on top, so its centroid sits wherever the
# clip happened to fall rather than where the line is.
SATURATED_AT = 250

# A row counts as holding a line when at least this many columns are above the
# signal threshold in it. A single hot pixel is not a line; a projected line
# crossing the frame is hundreds of columns wide.
MIN_COLUMNS_PER_ROW = 8

# How far a row-profile peak has to stand above the valley beside it to be a line
# of its own, in columns of signal. Measured on the bench scene (a cluttered desk,
# not a controlled target) the profile runs 3 to 550 columns wide with its lines
# running together into one contiguous band, so contiguity separates nothing;
# 8 columns is well above the row-to-row noise of a smooth scene and well below
# the 100+ column gaps between the lines of a real pattern.
MIN_LINE_PROMINENCE = 8

# Two peaks closer than this are the same line: a line a few rows wide gives a
# plateau, and a plateau gives more than one local maximum.
MIN_LINE_SEPARATION = 4

# How far to walk from a peak looking for its valley before giving up. A line
# whose profile never falls again is the widest thing in the frame, and walking
# the whole 960 rows for it is both slow and meaningless.
MAX_VALLEY_ROWS = 64

# The row window searched around a line center. Half the gap to the neighbouring
# center where that is narrow, so one line's centroid cannot reach into the next;
# clamped so a lone line is not searched over the whole frame either.
MIN_LINE_WINDOW = 2
MAX_LINE_WINDOW = 12

# Two line centers from different observations, or different recordings, are the
# same line when their centers are this close in rows. The pattern is fixed by
# the work mode, so what moves between periods is which columns clear the
# threshold, not where the line sits.
LINE_MATCH_ROWS = 6

# The projector's lines are an evenly-spaced angular fan, so on any target
# they land on an evenly-spaced pixel grid (BENCH-03, 2026-12-03: the
# assumption that one frame carries one fan broke - the unit *alternates* two
# seven-line fans between frames, at pitches of 87.2 and 90.7 px, and frame
# means over both phases fake a twelve-line pattern no frame ever showed).
# Selection therefore fits the grid per observation and groups observations by
# which fan they show, instead of summarising across phases.
# Relabelled 2026-12-05 on the vendor manual plus the disparity-field fit
# (progress.md): the two "fans" are the two 3D (IR) cameras' views of ONE DOE
# fan - each camera sits at its own distance and angle to the target, hence
# the slightly different pitches, and the phase gap between the grids is the
# stereo disparity folded mod pitch. Nothing about the maths changes; the
# grids already were per-camera. What must not be assumed: which camera a
# frame came from is safe to read from the slot tag only at short range
# (tag-content coupling measured 16/0 at 150, 14/2 at 200, 12/4 at 400 mm).
# How many lines must sit on a candidate grid for it to be a fan at all.
FAN_MIN_LINES = 4
# Residual, in pixels, for a center to count as sitting on the grid.
FAN_RESIDUAL_ROWS = 4.0

# Pattern signal, in levels above the ambient buffer, for a pixel to count. The
# measured pattern contribution over the whole frame runs 0.79 to 7.19 levels
# across the exposure sweep, while the per-buffer level noise is 0.02-0.03, so a
# threshold of 1 sits far above the noise and well below the signal. This is the
# floor, not the answer: see `auto_signal` for why the answer moves with scene.
#
# The floor is what a dark target lives or dies on. When the projected lines are
# the only thing brighter than the room and they are thin, they are under 1% of
# the frame, so the 99th-percentile `signal_level` falls back into the background
# and `threshold_from_level` returns this floor rather than a fraction of the
# scene. A floor of 2 then throws out a line whose peak difference is only 2
# levels - which is what a dim line on a dark target measures - and the trace
# comes back empty. 1 still sits ~30x above the measured 0.02-0.03 level noise,
# so it keeps the flood out while letting a faint line clear the bar.
DEFAULT_MIN_SIGNAL = 1.0

# The threshold as a multiple of the scene's own 99th-percentile pattern level,
# used when no --min-signal is given. Measured on captures/m3-exposure - the same
# desk at six IR exposures, 200 to 3000. The level runs 14 to 89 levels across
# that sweep (clipped pixels left out of it), and 0.5 of it puts the threshold at
# 7, 16, 28, 36, 40 and 45 levels. What that buys is a row profile that does not
# move with the exposure: 458 to 604 of 960 rows carry signal, the median row is 0
# to 11 columns of a 1280-wide frame, and the widest row is 169 to 202 columns.
# The same recordings at a fixed 2-level threshold read 688 to 960 rows carrying
# signal with a median row 20 to 393 columns wide - one desk, described as a
# different scene at every exposure.
#
# Still a starting point rather than a settled constant: the line count over
# `profile_sweep` runs 11 to 23 on that desk, so the count is not yet a property
# of it. What is missing is ground truth for how many lines the work mode
# projects, which is a question for the device, not for the recording.
SIGNAL_OVER_P99 = 0.5

# What the pattern has to look like before its peak count can be read as lines.
# This is a rejection test, not a description of the projector: nothing here
# claims to know how many lines a work mode throws, only that a piece of pattern
# which spans a quarter of the frame and is three times longer than it is wide
# could be a line, and one that is not cannot be.
#
# Measured on the bench 2026-11-22, which is why the old version of this constant
# is gone. A cardboard target 200 mm from the unit under `line-mode-6` gave 1341
# connected components above the threshold, median 4x5 pixels, median elongation
# 1.8, nearest neighbours a median 9.5 pixels apart, and the directions to those
# neighbours spread evenly over all angles. That is a speckle field, not a set of
# lines, and it is reproducible (r = 0.995 between periods), so it is real
# structure rather than noise. The row-profile peak finder called it 121 "lines"
# in every one of 16 observations, and held that across a 5x exposure sweep - a
# stable, confident number that measured nothing. A count alone, plausible or not,
# cannot tell those two scenes apart; the shape can.
MIN_BLOB_AREA = 10
MIN_LINE_SPAN_FRACTION = 0.25
MIN_LINE_ELONGATION = 3.0

# How much more structure one axis's profile has to show before the axis is
# called the one the lines run across. 1.5 keeps a speckle field - which has
# similar contrast on both axes - on the row profile it has always used, rather
# than flipping on noise.
AXIS_CONTRAST_MARGIN = 1.5

# The multiples of the scene level the row profile is measured at, reported
# alongside the chosen threshold. A line count that holds across this range is a
# property of the scene; one that runs from 19 to 3 is a property of the knob.
PROFILE_SWEEP = (0.25, 0.5, 1.0, 2.0)

# --- Following the lines along the frame ------------------------------------
# One profile over the whole frame answers "how many peaks does this profile
# have", which is not the question "how many lines does this scene have": a line
# that drifts as it runs occupies several rows of the profiled frame and comes
# back as two or three peaks. Measured on the bench at 192=0, seven frame-height
# lines returned 16 centers that way, in pairs 13-15 columns apart. The tracer
# bands the frame **along** the lines instead and joins each band's peaks to the
# open track nearest where that track's own slope says it has got to (see
# `_predict_across`), not merely where it last sat.
TRACE_BAND = 32
# How far a band's peak may sit from where the track predicts its line and still
# be called the same line. With the slope-aware prediction the steady-state match
# is tight - a straight line lands within a column or two of its prediction - so
# this only has to be wide enough to bootstrap the FIRST join, before a track has
# two points to read a slope from. A line at 45 degrees moves a whole band-width
# (32 columns) between bands, so the floor is set to cover that; it stays under
# half the 88-column spacing measured on the bench pattern, so it cannot reach a
# neighbouring line and merge two of them.
TRACE_MAX_JUMP = 32
TRACE_MIN_SPAN = 0.5
TRACE_MIN_SEPARATION = 4

# Columns searched, either side of where the track says the line is, for its
# position on one row. Comfortably under half the 88-column spacing measured on
# the bench pattern, so the window cannot reach a neighbouring line, and
# comfortably over the 1-2 px a line moves between adjacent rows.
TRACE_SEARCH = 6

# Rows between the refined positions kept in a track. The bench lines drift
# 13-20 columns over 960 rows, so a position every fourth row describes them to
# well under a column; a caller that wants every row passes row_step=1.
TRACE_ROW_STEP = 4

# A second peak this close in height to the first, inside the same search
# window, is a tie between two lines rather than a reading of either. It is
# refused rather than resolved: guessing it is how a tracker quietly turns one
# line into its neighbour halfway along a run.
TRACE_AMBIGUOUS_RATIO = 0.6

# A traced track whose peak is a small fraction of the brightest track in the
# same scene is an artifact, not a line on the pattern's grid: a frame edge, a
# stray reflection, a sensor artifact. Measured on the bench, artifacts sit at
# 0.04-0.07x of the strongest track and genuine fan lines at 0.38x and above,
# so a floor at 0.15x sits in the gap with room on both sides. Tracks below it
# are dropped in _finish_tracks, before ids are handed out, so the kept tracks
# stay contiguous and line up with the calibration's line-0..line-n.
TRACE_FAINT_FRACTION = 0.15

# --- Following the lines as curves, not as across(along) --------------------
# The band tracer above answers "where is this line on this row", which is the
# right question for a line that runs top to bottom and drifts a little. It is
# the wrong question for a line that bends toward horizontal: there the line
# occupies many columns of one row at once, so the band's row-max profile
# smears it into a plateau and `line_centers` finds no peak to follow. Measured
# on the curved target, that is exactly where the tracer loses lines - near the
# top of the dome, where the lines run almost across the frame.
#
# A ridge detector asks a question that does not depend on which way the line
# runs: at each pixel, is intensity a local maximum along some direction, and
# how strong is that maximum? That is the second derivative of the image along
# the direction it falls fastest (the dominant eigenvalue of the Hessian), and a
# bright line is where that eigenvalue is strongly negative. The eigenvector
# gives the line's normal, so the line's own direction comes free, and the
# sub-pixel center is the Newton step to where the first derivative along that
# normal crosses zero. This is Steger's curvilinear ridge, built here from
# numpy convolutions because the toolchain has numpy and nothing else.
RIDGE_SIGMA = 1.4
# The sigma ladder the ridge detector evaluates, smallest first. One sigma
# cannot answer for a whole scene: a wall line one or two pixels wide answers
# at 1.4, but a line wrapped over a ball measures 4-7 px wide in the raw
# difference frames (measured on captures/step5-ball: runs of 4-7 px against
# the wall's 2-3), and its curvature at 1.4 is then weak no matter how strong
# the light is. At each pixel the detector keeps whichever ladder scale
# answers strongest, judged on scale-normalized strength (sigma^2 x the
# dominant Hessian eigenvalue - Lindeberg's normalization, which makes the
# response of a profile comparable whichever scale matched it). A ladder
# fixed to the scene's own threshold was the measured kill: the ball arcs'
# Hessian peaks at 4.85 against a floor of 5.03 (progress.md 2026-12-04,
# BENCH-07), while their light reaches 20+ levels.
RIDGE_SIGMA_LADDER = (1.4, 2.0, 2.8)
# The scale-normalized curvature a pixel must reach to be a ridge, stated at
# RIDGE_SIGMA (the ladder normalizes to it, so a pixel passing at 1.4 under
# the old detector passes identically now; anything new arrives from a wider
# scale). This is a SHAPE floor only: the light level is a separate gate
# (`amp_floor` at ridge_points, `min_signal` at the follower), because
# curvature and amplitude are different measurements in different units and
# the old practice of scaling this one by the scene's light threshold conflated
# them and starved every blurrier ridge in the frame.
RIDGE_MIN_STRENGTH = 1.0
# How far the Newton step may move a ridge point off its pixel, at RIDGE_SIGMA;
# the bound scales with the winning sigma, since a profile smoothed to sigma is
# a degree wider than one smoothed to the reference. More than that means the
# quadratic model does not hold here - a corner, a crossing, a saturated top -
# and the point is refused rather than trusted.
RIDGE_MAX_OFFSET = 1.0
# A ridge point survives only if it is the strongest along its own normal within
# this radius, which is what keeps one line from producing a stack of parallel
# ridge points across its width.
RIDGE_SUPPRESS_RADIUS = 2

# Two ridge points are the same line, adjacent along it, when they sit this far
# apart and their tangents agree. The radius is a few pixels - a line gives a
# ridge point at (near) every pixel along its length, so consecutive points are
# one or two apart - and it stays well under the spacing between neighbouring
# lines so a chain cannot jump the gap and merge two of them.
RIDGE_LINK_RADIUS = 4.0
# How well two tangents must agree, as the cosine of the angle between them, for
# the points to be chained. 0.5 (60 degrees) follows a curve through its bend
# while refusing to link a line to one crossing it near right angles.
RIDGE_LINK_ALIGN = 0.5
# A chain shorter than this many points is a speckle fleck, not a line.
RIDGE_MIN_CHAIN = 6

# --- Following a curve by re-detecting it as we go --------------------------
# Chaining the ridge points the detector found breaks where speckle interrupts the
# ridge along a real line. Following fixes that the way the band tracer does: it
# predicts where the line goes next and looks for it there, rather than waiting
# for the detector to have happened to mark a point. From a seed it steps along
# the running direction, and at each step searches across the line (along its
# normal) for the ridge, so a gap of a few pixels is jumped and a bend is tracked
# because the direction is re-aimed at every detected point.
FOLLOW_STEP = 2.0
FOLLOW_SEARCH = 4
# Consecutive steps with no ridge found before the line is given up as
# ended. Step 9 policy (2026-12-05, mirrors the Rust record): the
# tolerated break is stated in line widths, not frames - 12 steps of
# 2 px is ~24 px along the line, about eight widths of a 3 px line.
# Speckle gaps are jumped; silhouette occlusions (tens of px) stay
# beyond it BY DESIGN - those breaks must be closed by IDENTITY
# (step 10), not by blind extrapolation. During a gap the gate widens
# one pixel per two missed steps to at most +4: prediction
# uncertainty grows with the extrapolation distance.
FOLLOW_MAX_GAP = 12
# A seed must be at least this strong to start a follow, so speckle flecks do
# not each spawn a wandering curve. Stated in ridge strength at RIDGE_SIGMA
# (the detector reports scale-normalized strength converted back to those
# units, so the floor means the same thing whatever scale won). Bench-set, and
# re-measured on 2026-12-05 when the detector became scale-space: at 4.0 the
# m4-200mm wall traces its 7 lines and the ball capture's arcs - whose seeds
# win at sigma 2.0-2.8 with normalized strengths around 2.5 (median 2.54 over
# the 2,174 seeds in the ball region) - never start a follow at all. At 2.5:
# m4-200mm traces the SAME 7 curves to the px, m4-300mm gains three real
# full-height wall lines (columns 301-335, 394-425, 485-519; it traced 3 of
# the 6 visible there before), and the ball capture gains six curves in the
# ball region including a 169 px arc. The follower itself is gated on light
# (`min_signal`), so a weak seed that cannot keep finding lit ridge still
# dies within a few steps.
FOLLOW_SEED_STRENGTH = 2.5





def pattern_difference(lit, ambient):
    """The projected pattern: lit minus ambient, signed, as int32.

    Signed on purpose. Where the difference goes negative the ambient buffer was
    brighter than the lit one, which is either noise or a real change between the
    two exposures (a moving scene, a flickering light). Clipping at zero would
    hide that, and it is the first thing to notice when a scene is not static.
    """
    return (np.asarray(lit, dtype=np.uint8).astype(np.int32)
            - np.asarray(ambient, dtype=np.uint8).astype(np.int32))


def row_profile(pattern, min_signal=DEFAULT_MIN_SIGNAL):
    """How many columns clear the threshold in each row.

    Counting columns rather than summing levels: a line that crosses the frame
    is hundreds of columns wide, and a sum would let a handful of bright pixels
    in one column look like part of it.
    """
    return (pattern > min_signal).sum(axis=1)


def line_axis(pattern, min_signal=DEFAULT_MIN_SIGNAL,
              margin=AXIS_CONTRAST_MARGIN):
    """Which way the pattern's lines run: 'horizontal' or 'vertical'.

    The line finder profiles rows, which is right for lines running left to
    right and wrong for lines running top to bottom: profiled along the wrong
    axis, seven frame-height lines give a flat profile and the count that comes
    back is the profile's own texture. Measured on the bench at 192=0, the same
    difference image profiles at 580x contrast along columns and 2x along rows.

    The axis is chosen by which profile has structure, not by which has more
    peaks - a speckle field has much the same contrast on both axes, and there
    the row profile stays the default so the count keeps the meaning it has
    always had.
    """
    def contrast(profile):
        # The +1 is the floor a sparse pattern needs: seven vertical lines leave
        # most columns empty, so the median is 0 and a bare ratio is infinity.
        return float(profile.max()) / (float(np.median(profile)) + 1.0)

    rows = contrast(row_profile(pattern, min_signal=min_signal))
    columns = contrast(row_profile(pattern.T, min_signal=min_signal))
    return 'vertical' if columns > rows * margin else 'horizontal'


def _components(mask):
    """The 8-connected pieces of a boolean mask, each as a (row, column) array.

    Written out instead of pulled from a library: numpy is the only image
    dependency this tool has, and the mask is tens of thousands of pixels, not
    millions.
    """
    parent = {}
    seen = set()

    def find(node):
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for row, column in zip(*np.nonzero(mask)):
        here = (int(row), int(column))
        seen.add(here)
        parent.setdefault(here, here)
        for step in ((0, -1), (-1, -1), (-1, 0), (-1, 1)):
            near = (here[0] + step[0], here[1] + step[1])
            if near in seen:
                left, right = find(here), find(near)
                if left != right:
                    parent[max(left, right)] = min(left, right)
    groups = {}
    for here in seen:
        groups.setdefault(find(here), []).append(here)
    return [np.asarray(group) for group in groups.values()]


def pattern_shape(pattern, threshold, width):
    """What the pattern looks like: separated lines, or a field of blobs.

    The peak count cannot tell those apart on its own, and on the bench that was
    the whole finding - a reproducible speckle field came back as 121 confident
    "lines" per observation. So the shape is measured and reported beside the
    count, and the count is only read as lines when the shape allows it.
    """
    pieces = [piece for piece in _components(pattern > threshold)
              if len(piece) >= MIN_BLOB_AREA]
    if not pieces:
        return {'blobs': 0, 'line_like': False,
                'note': 'no connected pattern above the threshold'}
    spans, heights, elongations, centres = [], [], [], []
    for piece in pieces:
        rows, columns = piece[:, 0], piece[:, 1]
        spans.append(int(columns.max() - columns.min()) + 1)
        heights.append(int(rows.max() - rows.min()) + 1)
        centre_row, centre_column = float(rows.mean()), float(columns.mean())
        centres.append((centre_row, centre_column))
        drow, dcolumn = rows - centre_row, columns - centre_column
        covariance = np.array(
            [[float((drow * drow).sum()), float((drow * dcolumn).sum())],
             [float((drow * dcolumn).sum()), float((dcolumn * dcolumn).sum())]])
        covariance /= float(len(piece))
        values, _vectors = np.linalg.eigh(covariance)
        elongations.append(float(np.sqrt(max(values[1], 1e-6)
                                         / max(values[0], 1e-6))))
    separation = None
    if len(centres) > 1:
        points = np.asarray(centres)
        gaps = np.hypot(points[:, None, 0] - points[None, :, 0],
                        points[:, None, 1] - points[None, :, 1])
        np.fill_diagonal(gaps, np.inf)
        separation = float(np.median(gaps.min(axis=1)))
    widest = float(max(spans))
    tallest = float(max(heights))
    median_elongation = float(np.median(elongations))
    # A line is long along whichever axis it runs, so the span gate has to be
    # measured against the frame dimension that goes with it. Judged only
    # against the width, a line that runs the height of the frame - which is
    # what this projector throws at 192=0: seven of them, two columns wide and
    # the full 960 rows - is two columns of a possible 1280 and gets called a
    # blob.
    frame_height = float(pattern.shape[0])
    span_fraction = max(widest / float(width), tallest / frame_height)
    return {
        'blobs': len(pieces),
        'median_area': float(np.median([len(piece) for piece in pieces])),
        'median_span': float(np.median(spans)),
        'median_height': float(np.median(heights)),
        'widest_span': widest,
        'tallest_height': tallest,
        'widest_span_fraction': float(span_fraction),
        'orientation': 'vertical' if tallest > widest else 'horizontal',
        'median_elongation': median_elongation,
        'median_neighbour_distance': separation,
        'line_like': (span_fraction >= MIN_LINE_SPAN_FRACTION
                      and median_elongation >= MIN_LINE_ELONGATION),
    }


def _valley(profile, peak, direction, min_separation):
    """How low the profile falls from `peak` before reaching higher ground.

    This is the prominence's key col: the lowest point that has to be crossed to
    get from `peak` to any point taller than it, in one direction. Walking to
    higher ground rather than stopping at the first rise is what makes the
    measure survive a wide line whose top is not flat. A line several columns
    wide gives a plateau, and the max over a band's rows leaves a wiggle a couple
    of levels deep in that plateau; stopping at the first rise reads that wiggle
    as the valley beside the peak, so the peak's prominence is measured against
    its own top and the line is thrown out for want of a valley. Measured on the
    bench: flat-150mm-r2 reported six lines where the same scene reported seven,
    the missing one a wide line at column 448 whose top dips 32.1, 29.9, 31.4.

    A shoulder on the flank of a taller line is still refused: walking toward
    that line reaches ground higher than the shoulder immediately, so the lowest
    point on the path is the shoulder's own level and its prominence is nothing.
    Where no taller ground is reached before the step limit, the minimum walked
    to is the valley - the line is the tallest thing in that direction.
    """
    highest = profile[peak]
    lowest = highest
    index = peak
    limit = len(profile) if direction > 0 else -1
    index += direction
    steps = 0
    while index != limit:
        if profile[index] > highest:
            # Reached ground taller than the peak: the saddle between them is the
            # lowest point already passed.
            break
        lowest = min(lowest, profile[index])
        index += direction
        steps += 1
        if steps >= MAX_VALLEY_ROWS:
            break
    return int(lowest)


def line_centers(profile, min_score=MIN_COLUMNS_PER_ROW,
                 min_prominence=MIN_LINE_PROMINENCE,
                 min_separation=MIN_LINE_SEPARATION):
    """Rows where the row profile peaks - one entry per projected line.

    Peaks, not contiguous bands. On a cluttered scene the active rows run
    together into one band hundreds of rows wide, and a band split by
    contiguity alone reports that as a single line: the lines only separate at
    their row-profile minima, so that is where the split is taken.

    A peak has to stand `min_prominence` columns above the deeper of the two
    valleys on either side, which is what stops the two shoulders of one wide
    line being counted as two lines.
    """
    peaks = []
    for row in range(1, len(profile) - 1):
        if profile[row] < min_score:
            continue
        if profile[row] < profile[row - 1] or profile[row] <= profile[row + 1]:
            continue
        prominence = int(profile[row]) - max(
            _valley(profile, row, -1, min_separation),
            _valley(profile, row, 1, min_separation))
        if prominence < min_prominence:
            continue
        if peaks and row - peaks[-1] < min_separation:
            if profile[row] > profile[peaks[-1]]:
                peaks[-1] = row
            continue
        peaks.append(row)
    return peaks


def centroid_rows(pattern, lit, window, min_signal=DEFAULT_MIN_SIGNAL,
                  saturated_at=SATURATED_AT):
    """Sub-pixel row of the pattern in each column inside one row window.

    Returns (columns, rows, saturated): the column indices that carry the line,
    their centroid rows, and the columns dropped because the lit pixel at the
    peak was clipped. The centroid is the 3-point parabola through the peak and
    its two row neighbours, which is worth having: the distances this tool is
    asked about move the line by fractions of a pixel.

    A column with no peak above `min_signal` inside the window is absent from
    `columns` - the line does not reach there - while a column whose peak is
    clipped is counted in `saturated`. Those are different statements about the
    scene, and conflating them would report a missing line as a rejected one.
    """
    first = max(0, window[0])
    last = min(pattern.shape[0], window[1] + 1)
    window = pattern[first:last]
    lit_window = lit[first:last]
    height = window.shape[0]
    columns, rows, saturated = [], [], []
    for column in range(pattern.shape[1]):
        peak = int(np.argmax(window[:, column]))
        value = int(window[peak, column])
        if value <= min_signal:
            continue
        if lit_window[peak, column] >= saturated_at:
            # A clipped peak is flat: the parabola through it is whatever the
            # clip left behind, not where the line is.
            saturated.append(column)
            continue
        if peak == 0 or peak == height - 1:
            # No wing to fit through: the peak is an edge of the window, so the
            # line leaves the band and this column says nothing about its row.
            continue
        left = int(window[peak - 1, column])
        right = int(window[peak + 1, column])
        denominator = left - 2 * value + right
        offset = 0.0 if denominator == 0 else 0.5 * (left - right) / denominator
        if not -1.0 <= offset <= 1.0:
            offset = 0.0
        columns.append(column)
        rows.append(first + peak + offset)
    return columns, rows, saturated


def line_window(centers, index, min_window=MIN_LINE_WINDOW,
                max_window=MAX_LINE_WINDOW):
    """The rows searched around one center: never reaching into its neighbour."""
    gap = None
    if index:
        gap = centers[index] - centers[index - 1]
    if index + 1 < len(centers):
        neighbour = centers[index + 1] - centers[index]
        gap = neighbour if gap is None else min(gap, neighbour)
    half = max_window if gap is None else max(min_window, min(max_window, gap // 2))
    return centers[index] - half, centers[index] + half


def signal_level(patterns, lit_frames=None, saturated_at=SATURATED_AT):
    """The scene's own pattern level: its 99th percentile, clipped pixels out.

    Clipped pixels are left out. A column whose lit buffer is at the clip level
    contributes a difference of 230 no matter how dim the scene is, so including
    them sets the level from the clip rather than from the scene - and a line at
    30 levels then falls below its own threshold. These are the same pixels
    `centroid_rows` already refuses to fit.
    """
    levels = []
    for index, pattern in enumerate(patterns):
        usable = pattern
        lit = lit_frames[index] if lit_frames is not None else None
        if lit is not None:
            usable = usable[lit < saturated_at]
        usable = usable[usable < saturated_at]
        if usable.size:
            levels.append(float(np.percentile(usable, 99)))
    return float(np.mean(levels)) if levels else None


def threshold_from_level(level, over_p99=SIGNAL_OVER_P99):
    """The signal threshold for a scene of that pattern level."""
    if level is None:
        return DEFAULT_MIN_SIGNAL
    return max(DEFAULT_MIN_SIGNAL, over_p99 * level)


def auto_signal(patterns, lit_frames=None, over_p99=SIGNAL_OVER_P99,
                saturated_at=SATURATED_AT):
    """The signal threshold this scene asks for, in levels above ambient.

    A fixed threshold cannot serve a scene whose illumination moves: the same
    desk at exposure 200 has 688 rows carrying signal and a median row 20 columns
    wide, and at exposure 3000 it has all 960 rows carrying signal with a median
    row 393 wide. The pattern's own 99th percentile tracks that change (15 levels
    to 215) while its median stays near zero, so the threshold is taken as a
    fraction of that level - high enough to ignore the flood, low enough to keep
    the lines that are actually projected.
    """
    return threshold_from_level(signal_level(patterns, lit_frames, saturated_at),
                                over_p99)


def profile_sweep(patterns, level, multiples=PROFILE_SWEEP,
                  min_score=MIN_COLUMNS_PER_ROW,
                  min_prominence=MIN_LINE_PROMINENCE,
                  min_separation=MIN_LINE_SEPARATION):
    """The row profile measured at each of a few thresholds.

    The threshold is the one part of this measurement the scene does not settle
    by itself, and on the bench it is the difference between nineteen peaks and
    three. So the tool reports the count at each multiple of the scene's own
    level: a count that holds across the range is a property of the scene, and a
    count that runs from nineteen to three is a property of the knob.

    Peaks here are taken on the mean of the observations' row profiles, which is
    steadier than any single period; the per-observation counts the measurement
    reports are a separate thing.
    """
    swept = []
    for multiple in multiples:
        threshold = threshold_from_level(level, multiple)
        profiles = [row_profile(pattern, min_signal=threshold)
                    for pattern in patterns]
        if not profiles:
            break
        profile = np.mean(profiles, axis=0)
        swept.append({
            'multiple': float(multiple),
            'threshold': float(threshold),
            'rows_with_signal': int((profile >= 1).sum()),
            'median_width': float(np.median(profile)),
            'widest_row': float(profile.max()),
            'peaks': len(line_centers(profile, min_score=min_score,
                                      min_prominence=min_prominence,
                                      min_separation=min_separation)),
        })
    return swept





def measure_pattern(pattern, lit, min_signal=DEFAULT_MIN_SIGNAL,
                    saturated_at=SATURATED_AT,
                    min_prominence=MIN_LINE_PROMINENCE,
                    min_separation=MIN_LINE_SEPARATION,
                    along_columns=False):
    """Every line in one already-subtracted observation.

    With `along_columns` the lines run along columns and the measurement
    profiles them there; the prototype reads them through a transposed
    view, which is free, and the Rust mirror has the same flag for the
    same measurements without the copy.
    """
    if along_columns:
        pattern = pattern.T
        lit = lit.T
    centers = line_centers(row_profile(pattern, min_signal=min_signal),
                           min_prominence=min_prominence,
                           min_separation=min_separation)
    measured = []
    for index, center in enumerate(centers):
        window = line_window(centers, index)
        # Clamped here rather than inside centroid_rows: the peak signal below is
        # read off the same window, and a center near row 0 gives a window whose
        # lower half is off the frame - an empty slice, and max() of nothing.
        window = (max(0, window[0]), min(pattern.shape[0] - 1, window[1]))
        columns, rows, saturated = centroid_rows(
            pattern, lit, window, min_signal=min_signal, saturated_at=saturated_at)
        if not rows:
            continue
        row_array = np.asarray(rows)
        measured.append({
            'center': int(center),
            'window': [int(window[0]), int(window[1])],
            'columns': int(len(columns)),
            'first_column': int(columns[0]),
            'last_column': int(columns[-1]),
            'median_row': float(np.median(row_array)),
            'min_row': float(row_array.min()),
            'max_row': float(row_array.max()),
            'profile': {int(c): float(r) for c, r in zip(columns, row_array)},
            'saturated_columns': len(saturated),
            'peak_signal': int(pattern[window[0]:window[1] + 1, :].max()),
        })
    return measured


def measure_observation(lit_buffer, ambient_buffer, width, height,
                        min_signal=DEFAULT_MIN_SIGNAL,
                        saturated_at=SATURATED_AT,
                        min_prominence=MIN_LINE_PROMINENCE,
                        min_separation=MIN_LINE_SEPARATION):
    """Every line in one observation, as (lines, pattern)."""
    lit = np.frombuffer(lit_buffer, dtype=np.uint8).reshape(height, width)
    ambient = np.frombuffer(ambient_buffer, dtype=np.uint8).reshape(height, width)
    pattern = pattern_difference(lit, ambient)
    return measure_pattern(pattern, lit, min_signal=min_signal,
                           saturated_at=saturated_at,
                           min_prominence=min_prominence,
                           min_separation=min_separation), pattern



def _thickness(row, across, min_signal):
    """How many positions around `across` the line stays above half its height.

    Measured on one row of the frame, not on a band's maximum: that maximum
    smears a drifting line over every column it passed through while crossing
    the band, and calling the smear the width would report the drift as
    thickness. The line's own centre on this row is searched for within three
    positions of where the track says it is, because it has moved a little since
    the middle of the band.
    """
    across = int(round(across))
    low = max(0, across - 3)
    window = row[low:across + 4]
    if not len(window):
        return 0
    offset = low + int(np.argmax(window))
    half = max(min_signal + 1.0, float(row[offset]) / 2.0)
    reach = 1
    for direction in (-1, 1):
        index = offset + direction
        while 0 <= index < len(row) and row[index] >= half:
            reach += 1
            index += direction
    return reach


def _row_position(row, predict, min_signal, search=TRACE_SEARCH,
                  ambiguous_ratio=TRACE_AMBIGUOUS_RATIO, lit=None,
                  saturated_at=SATURATED_AT):
    """Where the line crossing `row` sits, near `predict`.

    Returns (position, level, ambiguous, clipped). `position` is None when
    nothing in the window reaches `min_signal`; `ambiguous` says the window held
    a second peak nearly as tall as the first, which is a tie between two lines
    and not a reading of either; `clipped` says the window was refused because
    the lit pixel behind it is at the top of what the sensor can record.

    The position is a centroid, not the argmax: a line one column wide lands on
    whichever side of its true position the pixel grid happens to fall, and a
    distance fit asks about movements of a fraction of a column.

    `lit` is the same row of the *lit* frame the difference was taken from, and
    it is what makes the clip visible: a clipped peak survives the subtraction as
    a tall number rather than a flat one. A saturated pixel says "255 or more,
    unknown", so the top of the line's profile is not just coarse there, it is
    asymmetric - the side of the line that saturates stops contributing whatever
    it would have contributed had the sensor been able to see it, and the
    centroid moves towards the side that did not. The row is therefore refused
    rather than read, which is what `centroid_rows` already does per column; the
    tracer was the one place a clipped peak could still reach a fit. On the bench
    captures the guard fires on no traced row at all - the handful of clipped
    pixels in them sit off the traced lines - so it changes nothing there, and it
    is a guard rather than a fix for anything already measured.
    """
    centre = int(round(predict))
    low = max(0, centre - search)
    high = min(len(row), centre + search + 1)
    window = np.asarray(row[low:high], dtype=float)
    if not window.size:
        return None, 0.0, False, False
    peak = int(np.argmax(window))
    level = float(window[peak])
    if level < min_signal:
        return None, level, False, False
    first = max(0, peak - 2)
    last = min(window.size, peak + 3)
    if lit is not None:
        # Only the pixels the centroid is actually built from: a neighbour line
        # clipping four columns away is a rival, not a clipped reading, and the
        # rival test below is the one that names it.
        lit_window = np.asarray(lit[low + first:low + last], dtype=float)
        if lit_window.size and float(lit_window.max()) >= saturated_at:
            return None, level, False, True
    rival = window.copy()
    rival[max(0, peak - 2):peak + 3] = -np.inf
    if rival.size and float(rival.max()) >= ambiguous_ratio * level:
        return None, level, True, False
    weights = np.clip(window[first:last] - min_signal, 0.0, None)
    total = float(weights.sum())
    if total <= 0.0:
        return float(low + peak), level, False, False
    index = np.arange(first, last, dtype=float)
    return float(low + float(np.dot(weights, index)) / total), level, False, False


def _interpolate(pairs, at):
    """The value of a piecewise-linear (along, across) series at `at`.

    Clamped outside the ends rather than extrapolated: a track's own points say
    where it was seen, and beyond them it was not.
    """
    if not pairs:
        return None
    if at <= pairs[0][0]:
        return float(pairs[0][1])
    if at >= pairs[-1][0]:
        return float(pairs[-1][1])
    for (x0, y0), (x1, y1) in zip(pairs, pairs[1:]):
        if x0 <= at <= x1:
            if x1 == x0:
                return float(y1)
            return float(y0) + (float(y1) - float(y0)) * (at - x0) / float(x1 - x0)
    return float(pairs[-1][1])


def _refine_track(work, points, min_signal, band, row_step, lit=None,
                  saturated_at=SATURATED_AT):
    """Put a sub-pixel position on each row a coarse track covers.

    A band peak says where the line is somewhere inside the band, not where it
    is on any particular row: across a 32-row band a drifting line moves a
    column or two, and a fit that wants fractions of a column cannot be built
    out of that. So each row is read on its own, at a position predicted from
    the coarse track rather than from the previous row - a prediction that
    walks forward from what it just read will walk off the line and onto its
    neighbour, which is the failure this has to avoid.

    `lit`, when given, is the lit frame in the same orientation as `work`, and
    is what lets a row whose centroid pixels are clipped be refused rather than
    read: see `_row_position`.

    Returns (positions, weak, ambiguous, clipped, peak_level).
    """
    step = max(1, int(row_step))
    first = min(point[0] for point in points) - band // 2
    last = max(point[0] for point in points) + band // 2
    positions, weak, ambiguous, clipped, peak_level = [], 0, 0, 0, 0.0
    for along in range(max(0, first), min(work.shape[0], last + 1), step):
        position, level, tied, cut = _row_position(
            work[along], _interpolate(points, along), min_signal,
            lit=None if lit is None else lit[along],
            saturated_at=saturated_at)
        if position is not None:
            positions.append((int(along), position))
            peak_level = max(peak_level, level)
        elif tied:
            ambiguous += 1
        elif cut:
            clipped += 1
        else:
            weak += 1
    return positions, weak, ambiguous, clipped, peak_level


def _predict_across(track, middle):
    """Where a track's line should sit at `middle`, following its own drift.

    A line that runs at an angle moves several columns between one band and the
    next, so the position to look for is not where the line last was but where
    its slope says it has travelled to. Extrapolating from the track's last two
    band points is what lets a steeply slanted line stay one track: joining to
    the last position alone needs a jump wider than the gap between neighbouring
    lines, and the line is then lost between bands and never reaches the span
    floor - the trace comes back empty even though every band saw the line. For
    a line that runs straight down the frame the slope is near zero and this is
    just the last position, which is why the near-vertical bench captures that
    the tracer was tuned on are unaffected.
    """
    points = track['points']
    last_along, last_across = points[-1]
    if len(points) < 2:
        return float(last_across)
    prev_along, prev_across = points[-2]
    if prev_along == last_along:
        return float(last_across)
    slope = (last_across - prev_across) / (last_along - prev_along)
    return float(last_across + slope * (middle - last_along))


def trace_lines(values, min_signal=DEFAULT_MIN_SIGNAL, band=None,
                max_jump=TRACE_MAX_JUMP, min_span=TRACE_MIN_SPAN, axis=None,
                row_step=TRACE_ROW_STEP, lit=None, saturated_at=SATURATED_AT):
    """Follow each line along the frame, band by band, then row by row.

    Returns (tracks, axis). A track is {'id', 'points', 'rows', 'span', 'width',
    'mid', 'mid_along', 'drift', 'slope', 'residual', 'peak', 'weak',
    'ambiguous', 'clipped'}: 'points' are the band-level positions, 'rows' the
    refined ones, 'mid' the position at the middle of the run, 'drift' how far
    it moves along it, 'slope' that drift per row, 'residual' how far the run
    departs from straight, and 'weak', 'ambiguous' and 'clipped' how many rows
    were refused and why.

    `lit`, when given, is the lit frame the difference in `values` was taken
    from, stated in the same orientation as `values`. It is what lets a row
    whose centroid pixels are clipped be refused instead of read: a clipped
    peak survives the subtraction as a tall number, and the centroid of a
    profile with its top flattened is pulled away from the side that clipped.
    Without it the tracer cannot tell a tall peak from a clipped one.

    `band` is how far along the line one band covers. Left None it is sized off
    the frame - TRACE_BAND, or a quarter of the frame's extent along the axis the
    lines run, whichever is smaller, and never under 4. A band has to be smaller
    than the frame for the joining to have anything to join: at 32 rows on a
    12-row scene there is one band, and a track needs two points to be a track.
    The extent that matters is the one the lines run along, which is the height
    for lines running top to bottom and the width for lines running left to
    right. On the 960-row bench frame this stays the 32 rows the tracer was
    tuned at.

    The point of banding, rather than one profile over the whole frame, is that
    a drifting line stays one thing. Within a band the line positions are found
    the way the profiler finds them; between bands a position is joined to the
    open track nearest to where that track last was, if it is within max_jump.
    Two lines that cross therefore stay two lines, and one line that wanders
    stays one. A band that reports the same line twice - a wide line with a
    dip in the middle of it - does not start a second track either, because
    the second peak is within max_jump of the track already following it.
    """
    values = np.asarray(values, dtype=float)
    if axis is None:
        axis = line_axis(values, min_signal=min_signal)
    # The bands run **along** the lines, so a line that fades out over part of
    # its length simply misses those bands instead of being lost, and a line
    # that drifts is still one peak per band. For lines running top to bottom
    # that means bands of rows, which is the frame as it stands; for lines
    # running left to right it means bands of columns, which is the transpose.
    # In `work` the lines therefore always run **along** it: `along` is a row of
    # work, `across` is a position within that row, and a track is a sequence of
    # (along, across) pairs whichever way the frame is turned.
    work = values if axis == 'vertical' else values.T
    lit_work = None
    if lit is not None:
        lit_work = np.asarray(lit, dtype=float)
        lit_work = lit_work if axis == 'vertical' else lit_work.T
        if lit_work.shape != work.shape:
            raise ValueError('the lit frame is %s and the frame being traced is '
                             '%s: the clip check has to compare the same pixel '
                             'of each' % (lit_work.shape, work.shape))
    extent = work.shape[0]
    if band is None:
        # Sized off the extent the lines run along, which is a row count for
        # lines running top to bottom and a column count for the other way.
        band = max(4, min(TRACE_BAND, extent // 4))

    bands = []
    start = 0
    while start < extent:
        stop = min(extent, start + band)
        # The strongest level each position reaches anywhere inside the band, in
        # light levels rather than as a count of columns: a line that drifts
        # inside the band then still shows at its own height instead of being
        # counted away. Counting columns is what hid the bench lines here - they
        # are two or three columns wide, so a count threshold taken from the
        # frame size threw the bands between them out.
        profile = work[start:stop, :].max(axis=0)
        found = line_centers(profile, min_score=min_signal,
                             min_prominence=min_signal,
                             min_separation=TRACE_MIN_SEPARATION)
        # The peak indices are positions along the profile, which runs across
        # the band, not along it: no band offset here.
        bands.append({'middle': (start + stop - 1) // 2,
                      'positions': [int(position) for position in found]})
        start = stop

    tracks = []
    for record in bands:
        open_tracks = [track for track in tracks if track['missed'] <= 2]
        # Where each open line is expected in this band, following its own drift
        # rather than the column it last sat in: a line at an angle moves several
        # columns a band, and matching to the last column alone drops it between
        # bands (see `_predict_across`).
        predicted = [_predict_across(track, record['middle'])
                     for track in open_tracks]
        pairs = []
        for t_index, track in enumerate(open_tracks):
            for s_index, position in enumerate(record['positions']):
                distance = abs(position - predicted[t_index])
                if distance <= max_jump:
                    pairs.append((distance, t_index, s_index))
        pairs.sort()
        taken_tracks, taken_slots = set(), set()
        for _distance, t_index, s_index in pairs:
            # Nearest first, and one claim each: joining in track order lets a
            # track take a position a closer track was about to take.
            if t_index in taken_tracks or s_index in taken_slots:
                continue
            taken_tracks.add(t_index)
            taken_slots.add(s_index)
            open_tracks[t_index]['points'].append(
                (record['middle'], record['positions'][s_index]))
            open_tracks[t_index]['missed'] = 0
        for s_index, position in enumerate(record['positions']):
            if s_index in taken_slots:
                continue
            # A position within one jump of a line already being followed is
            # that line's second shoulder, not a new line. Starting a track
            # here splits one line in two, and the next band that reports only
            # one peak hands it to the nearer track - which is the fresh stub,
            # not the line that has been running for twenty bands. The old half
            # then starves, both halves fall under the span floor, and the line
            # is gone: measured on the bench, flat-150mm reported six lines and
            # its repeat seven, from the same seven, every one of them visible
            # in all sixteen frames.
            if any(abs(position - pred) <= max_jump for pred in predicted):
                continue
            tracks.append({'points': [(record['middle'], position)],
                           'missed': 0})
        for t_index, track in enumerate(open_tracks):
            if t_index not in taken_tracks:
                track['missed'] += 1

    return _finish_tracks(work, tracks, min_signal, band, min_span, row_step,
                          extent, lit_work, saturated_at), axis


def _finish_tracks(work, tracks, min_signal, band, min_span, row_step, extent,
                   lit=None, saturated_at=SATURATED_AT):
    """Throw out the stubs, refine what is left, and put a number on each.

    A track has to appear in at least min_span of the bands to be a line at
    all: one bright streak that shows in a single band is a smudge, and the
    bench frame has two such things in it (a five-column streak and a ten-column
    feature at the right edge) that are not on the pattern's grid.
    """
    needed = max(2, int(round(min_span * (extent + band - 1) // band)))
    step = max(1, int(row_step))
    kept = []
    for track in tracks:
        if len(track['points']) < needed:
            continue
        points = sorted((int(along), float(across))
                        for along, across in track['points'])
        refined, weak, ambiguous, clipped, _level = _refine_track(
            work, points, min_signal, band, step, lit, saturated_at)
        # A track whose every row was refused is not a line that moved: it is a
        # band peak with nothing holding it up, and the row-by-row reading is
        # what says so. It stays in the count with its refusals named.
        samples = refined or points
        alongs = [sample[0] for sample in samples]
        acrosses = [sample[1] for sample in samples]
        mid_along = (min(alongs) + max(alongs)) / 2.0
        levels = [float(work[along][min(len(work[along]) - 1,
                                        max(0, int(round(across))))])
                  for along, across in samples]
        slope, residual = _straightness(samples)
        kept.append({
            'points': points,
            'rows': refined,
            'row_step': step,
            'span': (max(alongs) - min(alongs) + step) / float(extent),
            'width': float(np.median([_thickness(work[along], across,
                                                 min_signal)
                                      for along, across in samples])),
            'mid': _interpolate(samples, mid_along),
            'mid_along': mid_along,
            'drift': float(max(acrosses) - min(acrosses)),
            'slope': slope,
            'residual': residual,
            'peak': max(levels) if levels else 0.0,
            'weak': int(weak),
            'ambiguous': int(ambiguous),
            'clipped': int(clipped),
        })
    # A faint track is an artifact, not a line: see TRACE_FAINT_FRACTION. It is
    # dropped here, before ids are handed out, so the kept tracks stay contiguous
    # and line up with the calibration's line-0..line-n. The strongest track always
    # survives (its ratio is 1.0), so this never empties a scene that had a track.
    if kept:
        strongest = max(track['peak'] for track in kept)
        if strongest > 0:
            floor = TRACE_FAINT_FRACTION * strongest
            kept = [track for track in kept if track['peak'] >= floor]
    kept.sort(key=lambda track: track['mid'])
    for number, track in enumerate(kept):
        # Rank, not position: the position is the very thing a distance fit
        # expects to move, so identity across runs has to come from elsewhere.
        track['id'] = number
    return kept


def _straightness(samples):
    """(slope, max residual) of a track's positions against its along-run."""
    if len(samples) < 2:
        return 0.0, 0.0
    fitted = _fit([float(sample[0]) for sample in samples],
                  [float(sample[1]) for sample in samples])
    if not fitted:
        return 0.0, 0.0
    return float(fitted['slope']), float(fitted['max_residual'])


def track_repeat(patterns, track, axis, min_signal, lit_frames=None,
                 saturated_at=SATURATED_AT):
    """How still one track's middle sits across the observations of a run.

    The number that says whether a line position is a measurement or one lucky
    frame: the same position, read again on each observation of the same scene.
    A row whose centroid pixels are clipped in that observation is not a reading
    of it, so it is left out of the spread rather than counted as agreement -
    clipped rows agree with themselves, which is the least informative kind of
    agreement there is.
    """
    positions = []
    along = int(round(track['mid_along']))
    for index, pattern in enumerate(patterns):
        # The same orientation the tracer worked in: for lines running top to
        # bottom that is the frame as it stands, and `along` is a row of it.
        work = pattern if axis == 'vertical' else pattern.T
        if along >= len(work):
            continue
        lit = None
        if lit_frames is not None and index < len(lit_frames):
            frame = np.asarray(lit_frames[index], dtype=float)
            lit = frame[along] if axis == 'vertical' else frame.T[along]
        position, _level, _tied, _cut = _row_position(
            work[along], track['mid'], min_signal, lit=lit,
            saturated_at=saturated_at)
        if position is not None:
            positions.append(position)
    return {'observations': len(positions),
            'spread': (float(max(positions) - min(positions))
                       if len(positions) > 1 else 0.0),
            'std': (statistics.pstdev(positions) if len(positions) > 1 else 0.0)}
def _gaussian_derivatives(sigma):
    """A 1-D Gaussian and its first and second derivatives, area-normalized."""
    radius = max(1, int(math.ceil(3.0 * sigma)))
    x = np.arange(-radius, radius + 1, dtype=float)
    g = np.exp(-0.5 * (x / sigma) ** 2)
    g = g / g.sum()
    g1 = -(x / (sigma * sigma)) * g
    g2 = ((x * x - sigma * sigma) / (sigma ** 4)) * g
    return g, g1, g2


def _convolve_axis(arr, kernel, axis):
    """True-convolve `arr` along `axis` with a 1-D kernel, edge-replicated.

    Edge replication, not zero padding: a line that runs off the frame edge is
    still a line there, and padding with zeros would read the edge as a fall-off
    and invent a ridge along the border.
    """
    radius = (len(kernel) - 1) // 2
    pad = [(0, 0)] * arr.ndim
    pad[axis] = (radius, radius)
    padded = np.pad(arr, pad, mode='edge')
    return np.apply_along_axis(
        lambda vector: np.convolve(vector, kernel, mode='valid'), axis, padded)


def _smooth_deriv(image, row_kernel, col_kernel):
    """Separable derivative of the Gaussian-smoothed image.

    `row_kernel` runs down axis 0 (rows), `col_kernel` across axis 1 (columns).
    Passing (g, g2) gives the second derivative along columns, (g1, g1) the mixed
    derivative, and so on.
    """
    return _convolve_axis(_convolve_axis(image, row_kernel, 0), col_kernel, 1)


def ridge_points(values, min_strength=RIDGE_MIN_STRENGTH, sigma=RIDGE_SIGMA,
                 max_offset=RIDGE_MAX_OFFSET,
                 suppress_radius=RIDGE_SUPPRESS_RADIUS,
                 amp_floor=None, ladder=None):
    """Sub-pixel centers of bright ridges, with their local direction.

    Returns a list of {'row', 'col', 'strength', 'tx', 'ty'} dicts, one per ridge
    point, where (row, col) is the sub-pixel center of the line, `strength` is
    how sharply intensity falls across it (reported in ridge-strength units at
    RIDGE_SIGMA, whatever ladder scale won), and (tx, ty) is the unit tangent
    along the line.

    This is the question the band tracer cannot ask: it does not assume the line
    runs top to bottom, so it finds a line that bends toward horizontal just as
    well as one that runs straight down the frame. At each pixel the image's
    Hessian is formed from Gaussian derivatives; its dominant eigenvector is the
    direction intensity falls fastest (the line's normal), and the eigenvalue is
    how fast - a bright line is where that eigenvalue is strongly negative. The
    center is the Newton step along the normal to where the first derivative
    crosses zero, kept only where that step is under `max_offset` pixels scaled
    by the winning sigma (a larger step means the quadratic model has broken
    down: a corner, a crossing, a clipped top). Points are thinned to one across
    the line's width by keeping only the strongest along its own normal.

    The Hessian is evaluated at every `ladder` sigma (default: RIDGE_SIGMA and
    the two wider rungs) and each pixel keeps the scale that answers strongest,
    compared as sigma^2 x |eigenvalue| so wider and narrower profiles are judged
    on equal terms. `min_strength` is the curvature floor, stated at
    RIDGE_SIGMA - it is a SHAPE gate. `amp_floor` is a separate LIGHT gate: the
    pattern level at the pixel must reach it, the same currency as `min_signal`
    elsewhere in the tool. The old single-sigma detector used one number for
    both, which starved blurrier ridges (the measured ball-arc kill, see
    RIDGE_SIGMA_LADDER); the split was set on captures/step5-ball and pinned
    against the m4 wall repeats the same day.
    """
    image = np.asarray(values, dtype=float)
    if image.ndim != 2 or min(image.shape) < 3:
        return []
    if ladder is None:
        ladder = RIDGE_SIGMA_LADDER
    floor_norm = float(min_strength) * float(sigma) ** 2
    rows_n, cols_n = image.shape
    best_norm = np.full(image.shape, -np.inf)
    best_offset = np.zeros(image.shape)
    best_nx = np.zeros(image.shape)
    best_ny = np.zeros(image.shape)
    best_sigma = np.zeros(image.shape)
    for scale in ladder:
        g, g1, g2 = _gaussian_derivatives(scale)
        lxx = _smooth_deriv(image, g, g2)
        lyy = _smooth_deriv(image, g2, g)
        lxy = _smooth_deriv(image, g1, g1)
        lx = _smooth_deriv(image, g, g1)
        ly = _smooth_deriv(image, g1, g)

        trace = lxx + lyy
        det = lxx * lyy - lxy * lxy
        disc = np.sqrt(np.maximum(trace * trace - 4.0 * det, 0.0))
        lam_hi = 0.5 * (trace + disc)
        lam_lo = 0.5 * (trace - disc)
        take_hi = np.abs(lam_hi) >= np.abs(lam_lo)
        dominant = np.where(take_hi, lam_hi, lam_lo)

        # Eigenvector of the dominant eigenvalue, from whichever of the two rows
        # of (H - lam*I) has the larger norm, so a near-degenerate Hessian does
        # not divide a zero vector by itself.
        a_x, a_y = lxy, dominant - lxx
        b_x, b_y = dominant - lyy, lxy
        a_norm = np.hypot(a_x, a_y)
        b_norm = np.hypot(b_x, b_y)
        use_a = a_norm >= b_norm
        norm_x = np.where(use_a, a_x, b_x)
        norm_y = np.where(use_a, a_y, b_y)
        norm = np.maximum(np.where(use_a, a_norm, b_norm), 1e-9)
        nx = norm_x / norm
        ny = norm_y / norm

        # Newton step to the ridge center along the normal: the first
        # derivative along the normal divided by the second (the eigenvalue).
        directional = nx * lx + ny * ly
        with np.errstate(divide='ignore', invalid='ignore'):
            offset = -directional / dominant
        # Scale-normalized strength: comparable across the ladder.
        strength = -dominant * scale * scale
        keep = ((strength >= floor_norm)
                & np.isfinite(offset)
                & (np.abs(offset) <= float(max_offset) * scale / float(sigma)))
        if amp_floor is not None:
            keep &= image >= float(amp_floor)
        better = keep & (strength > best_norm)
        best_offset[better] = offset[better]
        best_nx[better] = nx[better]
        best_ny[better] = ny[better]
        best_sigma[better] = scale
        best_norm = np.maximum(best_norm, np.where(keep, strength, -np.inf))

    rows, cols = np.mgrid[0:rows_n, 0:cols_n]
    keep = np.isfinite(best_norm)

    # Non-maximum suppression along the normal: a point is kept only if it is at
    # least as strong as its neighbours a step, two steps, ... along the normal.
    # The comparison is in normalized strength, which is why points that won at
    # different scales still thin correctly across one wide line.
    strength_full = np.where(np.isfinite(best_norm), best_norm, -np.inf)
    for step in range(1, int(suppress_radius) + 1):
        for sign in (-1, 1):
            near = np.rint(rows + sign * step * best_ny).astype(int)
            ncol = np.rint(cols + sign * step * best_nx).astype(int)
            inside = ((near >= 0) & (near < rows_n)
                      & (ncol >= 0) & (ncol < cols_n))
            neighbour = strength_full[np.clip(near, 0, rows_n - 1),
                                      np.clip(ncol, 0, cols_n - 1)]
            keep &= (strength_full >= neighbour) | (~inside)

    points = []
    for row, col in zip(*np.nonzero(keep)):
        shift = float(best_offset[row, col])
        points.append({
            'row': float(row) + shift * float(best_ny[row, col]),
            'col': float(col) + shift * float(best_nx[row, col]),
            # reported back in RIDGE_SIGMA levels, whatever scale won
            'strength': float(best_norm[row, col]) / float(sigma) ** 2,
            'tx': float(-best_ny[row, col]),
            'ty': float(best_nx[row, col]),
        })
    return points


def link_ridges(points, radius=RIDGE_LINK_RADIUS, min_align=RIDGE_LINK_ALIGN,
                min_chain=RIDGE_MIN_CHAIN):
    """Chain ridge points into curve fragments that follow each line.

    Returns a list of curves, each a list of the point dicts ordered along the
    line. A chain is grown from its strongest point outward: at each step the
    next point is the unclaimed one within `radius` that best continues the
    chain's running direction and whose own tangent agrees with it (both to
    within `min_align`, a cosine). Growing by *direction* rather than by mere
    proximity is what bridges the gaps a speckle field leaves along a real line
    - the ridge detector misses a row here and there, and a nearest-neighbour
    link would stop at each such gap - while the tangent test still refuses to
    turn a chain onto a line crossing it. Chains shorter than `min_chain` are
    dropped as speckle.

    This is the step that lets a line that bends toward horizontal stay one line:
    the chain follows the tangent, so it keeps going where the line runs across
    the frame and the row-by-row tracer would have lost it.
    """
    if len(points) < 2:
        return [list(points)] if len(points) == 1 and min_chain <= 1 else []
    rows = np.array([point['row'] for point in points], dtype=float)
    cols = np.array([point['col'] for point in points], dtype=float)
    txs = np.array([point['tx'] for point in points], dtype=float)
    tys = np.array([point['ty'] for point in points], dtype=float)
    strengths = np.array([point['strength'] for point in points], dtype=float)
    claimed = np.zeros(len(points), dtype=bool)
    curves = []

    def extend(chain, back):
        last = chain[-1] if back else chain[0]
        prev = (chain[-2] if back else chain[1]) if len(chain) >= 2 else None
        if prev is not None:
            dir_r = rows[last] - rows[prev]
            dir_c = cols[last] - cols[prev]
        else:
            dir_r, dir_c = tys[last], txs[last]
        norm = math.hypot(dir_r, dir_c) or 1.0
        dir_r /= norm
        dir_c /= norm
        distance = np.hypot(rows - rows[last], cols - cols[last])
        candidates = np.nonzero((distance <= radius) & (~claimed))[0]
        if not len(candidates):
            return False
        step_row = rows[candidates] - rows[last]
        step_col = cols[candidates] - cols[last]
        step_norm = np.maximum(np.hypot(step_row, step_col), 1e-9)
        forward = ((step_row / step_norm) * dir_r
                   + (step_col / step_norm) * dir_c)
        tangent_agree = np.abs(txs[candidates] * dir_c + tys[candidates] * dir_r)
        good = [int(c) for c, f, t in zip(candidates, forward, tangent_agree)
                if f >= min_align and t >= min_align]
        if not good:
            return False
        # The nearest candidate that continues the direction. The direction test
        # is what refuses a crossing line or a parallel neighbour; taking the
        # nearest that passes it keeps the chain from skipping the points between
        # it and a far one, which would strand them as separate stubs.
        nxt = min(good, key=lambda c: (rows[c] - rows[last]) ** 2
                  + (cols[c] - cols[last]) ** 2)
        claimed[nxt] = True
        if back:
            chain.append(nxt)
        else:
            chain.insert(0, nxt)
        return True

    # Strongest first: a real line seeds before the speckle around it, and the
    # speckle that is left over is too short to survive the chain floor.
    for seed in np.argsort(-strengths):
        seed = int(seed)
        if claimed[seed]:
            continue
        claimed[seed] = True
        chain = [seed]
        while extend(chain, back=True):
            pass
        while extend(chain, back=False):
            pass
        if len(chain) >= min_chain:
            curves.append([points[index] for index in chain])
    return curves


def _sample(work, row, col):
    """The value of `work` at a sub-pixel (row, col), nearest pixel."""
    row = int(round(row))
    col = int(round(col))
    if not (0 <= row < work.shape[0] and 0 <= col < work.shape[1]):
        return 0.0
    return float(work[row, col])


def _normal_width(work, point, min_signal):
    """How thick the line is across itself at a ridge point.

    Measured along the line's own normal, not along a row: for a line running
    across the frame a row runs *along* it and would report its whole length as
    its width. The normal is the tangent turned ninety degrees.
    """
    peak = _sample(work, point['row'], point['col'])
    half = max(min_signal + 1.0, peak / 2.0)
    normal_col = -point['ty']
    normal_row = point['tx']
    reach = 1
    for sign in (-1, 1):
        step = 1
        while step <= 6:
            value = _sample(work, point['row'] + sign * step * normal_row,
                            point['col'] + sign * step * normal_col)
            if value < half:
                break
            reach += 1
            step += 1
    return reach


def _ridge_across(work, at_row, at_col, normal_row, normal_col, search,
                  min_signal):
    """The ridge centre across a line near (at_row, at_col), or None.

    Samples intensity along the line's normal over +/- `search` pixels, takes the
    peak, and refines it to sub-pixel by a centroid of the top of that profile.
    Returns (row, col, level), or None when nothing reaches `min_signal`.
    """
    best_k = 0
    best_val = -1.0
    for k in range(-search, search + 1):
        value = _sample(work, at_row + k * normal_row,
                        at_col + k * normal_col)
        if value > best_val:
            best_val = value
            best_k = k
    if best_val < min_signal:
        return None
    low = max(-search, best_k - 1)
    high = min(search, best_k + 1)
    weights, offsets = [], []
    for k in range(low, high + 1):
        value = _sample(work, at_row + k * normal_row,
                        at_col + k * normal_col)
        weights.append(max(value - min_signal, 0.0))
        offsets.append(float(k))
    total = sum(weights)
    centre = float(best_k) if total <= 0.0 else (
        sum(w * o for w, o in zip(weights, offsets)) / total)
    return (at_row + centre * normal_row, at_col + centre * normal_col,
            best_val)


def follow_curves(work, min_signal=DEFAULT_MIN_SIGNAL, sigma=RIDGE_SIGMA,
                  seeds=None, step=FOLLOW_STEP, search=FOLLOW_SEARCH,
                  max_gap=FOLLOW_MAX_GAP, seed_strength=FOLLOW_SEED_STRENGTH):
    """Trace each line by following it, re-detecting the ridge at every step.

    Seeds from the strong ridge points and walks each line both ways: step along
    the running direction, search across the line for the ridge, re-aim the
    direction at what was found. A few empty steps are tolerated (`max_gap`) so a
    speckle gap is jumped rather than ending the line, and the direction is
    re-aimed at every detected point so a bend is tracked. Returns curves as
    lists of point dicts, like `link_ridges`.

    This is what chaining alone could not do on a real capture: the per-pixel
    detector leaves gaps along a speckled line, and a chain stops at each one.
    Following predicts the line through the gap and looks for it there, the same
    trick the band tracer uses between its bands.
    """
    if seeds is None:
        seeds = ridge_points(work, min_strength=RIDGE_MIN_STRENGTH,
                             amp_floor=float(min_signal), sigma=sigma)
    seeds = [seed for seed in seeds if seed['strength'] >= seed_strength]
    seeds.sort(key=lambda seed: -seed['strength'])
    curves = []
    followed = []
    # A seed this close to an already-followed point is on that line and does not
    # need its own follow. The radius is the search half-width plus a step, which
    # absorbs seeds sitting a little off the followed centreline without reaching
    # a neighbouring line (real lines are far more than this apart).
    reach = (search + step) ** 2

    def follow(index, sign):
        seed = seeds[index]
        points = [seed]
        row, col = seed['row'], seed['col']
        dir_row, dir_col = sign * seed['ty'], sign * seed['tx']
        norm = math.hypot(dir_row, dir_col) or 1.0
        dir_row, dir_col = dir_row / norm, dir_col / norm
        misses = 0
        guard = 0
        while misses <= max_gap and guard < 5000:
            guard += 1
            ahead_row = row + dir_row * step
            ahead_col = col + dir_col * step
            # During extrapolation the gate widens with the
            # prediction's accumulated uncertainty (step 9); while
            # tracking, it stays at its stated half-width.
            widen = min(4, misses // 2)
            found = _ridge_across(work, ahead_row, ahead_col,
                                  -dir_col, dir_row, search + widen,
                                  min_signal)
            if found is None:
                misses += 1
                row, col = ahead_row, ahead_col
                continue
            new_row, new_col, level = found
            step_row, step_col = new_row - row, new_col - col
            step_norm = math.hypot(step_row, step_col) or 1.0
            dir_row = 0.6 * dir_row + 0.4 * step_row / step_norm
            dir_col = 0.6 * dir_col + 0.4 * step_col / step_norm
            dir_norm = math.hypot(dir_row, dir_col) or 1.0
            dir_row, dir_col = dir_row / dir_norm, dir_col / dir_norm
            row, col = new_row, new_col
            misses = 0
            points.append({'row': row, 'col': col, 'strength': level,
                           'tx': dir_col, 'ty': dir_row})
        return points

    for index in range(len(seeds)):
        seed = seeds[index]
        # A seed already on a line that has been followed does not need its own
        # follow, which is what stops one line being traced twice from two seeds
        # at different points along it.
        if any((seed['row'] - point['row']) ** 2
               + (seed['col'] - point['col']) ** 2 <= reach
               for point in followed):
            continue
        forward = follow(index, 1)
        backward = follow(index, -1)
        curve = list(reversed(backward)) + forward[1:]
        if len(curve) >= 2:
            curves.append(curve)
            followed.extend(curve)
    return _merge_overlapping(curves, reach)


def _curve_overlap(first, second, reach):
    """True when two curves share a spot and run the same way there."""
    for a in first:
        for b in second:
            if (a['row'] - b['row']) ** 2 + (a['col'] - b['col']) ** 2 > reach:
                continue
            if abs(a['tx'] * b['tx'] + a['ty'] * b['ty']) >= 0.5:
                return True
    return False


def _merge_overlapping(curves, reach):
    """Unify follows that landed on the same line into one curve each.

    Off-centre seeds can each spawn a follow of the same line, so one line comes
    back as several overlapping curves. Two curves are the same line when they
    share a spot and run the same way there; the merge is the union of their
    points, thinned and ordered along the line. This is what turns fifteen
    overlapping follows into the handful of lines they really are.
    """
    groups = [list(curve) for curve in curves]
    merged = True
    while merged:
        merged = False
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                if _curve_overlap(groups[i], groups[j], reach):
                    groups[i] = _join_curves(groups[i], groups[j], reach)
                    groups.pop(j)
                    merged = True
                    break
            if merged:
                break
    return groups


def _join_curves(first, second, reach):
    """The union of two curves' points, thinned and ordered along the line."""
    points = first + second
    # Order along the line: project onto the axis between the two most distant
    # points, which is the line's own direction for the near-straight segments a
    # follow produces.
    far, far_dist = (points[0], points[0]), -1.0
    for a in points:
        for b in points:
            dist = (a['row'] - b['row']) ** 2 + (a['col'] - b['col']) ** 2
            if dist > far_dist:
                far_dist = dist
                far = (a, b)
    start, end = far
    axis_row = end['row'] - start['row']
    axis_col = end['col'] - start['col']
    norm = math.hypot(axis_row, axis_col) or 1.0
    axis_row, axis_col = axis_row / norm, axis_col / norm
    points.sort(key=lambda p: (p['row'] - start['row']) * axis_row
                + (p['col'] - start['col']) * axis_col)
    thinned = []
    for point in points:
        if thinned and ((point['row'] - thinned[-1]['row']) ** 2
                        + (point['col'] - thinned[-1]['col']) ** 2) <= reach:
            # Keep the stronger of two points sitting on top of each other.
            if point['strength'] > thinned[-1]['strength']:
                thinned[-1] = point
            continue
        thinned.append(point)
    return thinned


def trace_curves(values, min_signal=DEFAULT_MIN_SIGNAL, axis=None,
                 min_length=None, sigma=RIDGE_SIGMA, min_strength=None,
                 row_step=TRACE_ROW_STEP, follow_step=FOLLOW_STEP,
                 follow_search=FOLLOW_SEARCH, follow_gap=FOLLOW_MAX_GAP,
                 seed_strength=FOLLOW_SEED_STRENGTH):
    """Follow each line as a curve, returning tracks in `trace_lines`' form.

    The ridge-and-follow counterpart of `trace_lines`: it returns the same track
    dicts (so a caller can switch between the two and compare them) but finds
    the lines by detecting ridges and then following each one, re-detecting the
    ridge as it goes. That is what lets a line that bends toward horizontal, or
    one interrupted by speckle, survive - both are where the band tracer loses
    lines on a curved object.

    A curve is kept when its arc length reaches `min_length` - by
    default eight of the curve's own median line widths with an 8 px
    floor (step 9; an explicit `min_length` pins an absolute bound
    instead) - arc length, not the span along the frame, because a
    curve that runs across the frame has little of the latter and is
    still a line. `rows` are the followed points ordered along the
    curve, which is the (along, across) sample list a triangulation
    consumes.

    `sigma` smooths before ridge detection and `follow_step` / `follow_search` /
    `follow_gap` / `seed_strength` tune the following. On clean synthetic curves
    the defaults follow a line through any bend; on the real curved capture they
    recover more of its lines than the band tracer does (five distinct lines
    against three), which is why this is now worth A/B-ing against it.
    """
    values = np.asarray(values, dtype=float)
    if axis is None:
        axis = line_axis(values, min_signal=min_signal)
    work = values if axis == 'vertical' else values.T
    extent = work.shape[0]
    floor = (min_strength if min_strength is not None
             else RIDGE_MIN_STRENGTH)
    points = ridge_points(work, min_strength=floor, sigma=sigma,
                          amp_floor=float(min_signal))
    curves = follow_curves(work, min_signal=min_signal, sigma=sigma,
                           seeds=points, step=follow_step,
                           search=follow_search, max_gap=follow_gap,
                           seed_strength=seed_strength)

    tracks = []
    for curve in curves:
        arc = 0.0
        for first, second in zip(curve, curve[1:]):
            arc += math.hypot(second['row'] - first['row'],
                              second['col'] - first['col'])
        width = float(np.median([_normal_width(work, point, min_signal)
                                 for point in curve]))
        # Step 9: a segment's minimum length is stated in ITS OWN line
        # widths (>= 8) - "how long a run supports an honest centre"
        # scales with the line, not the frame, and 8 px absolute keeps
        # single-seed speckle out. The old quarter-of-the-frame rule
        # deleted every ball arc (progress.md, 2026-12-04) while
        # admitting 240 px of noise on a big frame. The width is
        # computed before this filter because the filter uses it, and
        # the Rust record (pika_tracer.rs) keeps the same order.
        floor_length = max(8.0 * width, 8.0) if min_length is None else min_length
        if arc < floor_length:
            continue
        samples = sorted((float(point['row']), float(point['col']))
                         for point in curve)
        # Breakpoints (step 9 policy, record: pika_tracer.rs): a
        # normal follow step can move at most `FOLLOW_STEP +
        # FOLLOW_SEARCH` - the ahead position plus the across-search
        # half-width - so consecutive samples further apart than that
        # bracket a stretch nothing was measured on: the follower lost
        # the line, extrapolated, and re-found it. Both ends are on
        # the track; nothing between them was measured. Reading them
        # off the SAMPLE spacing (not a point flag) survives curve
        # merging, which reorders and joins points.
        reach_bound = FOLLOW_STEP + FOLLOW_SEARCH + 0.01
        breaks = [[a[0], a[1], b[0], b[1]]
                  for a, b in zip(samples, samples[1:])
                  if math.hypot(b[0] - a[0], b[1] - a[1]) > reach_bound]
        alongs = [sample[0] for sample in samples]
        acrosses = [sample[1] for sample in samples]
        mid_along = (min(alongs) + max(alongs)) / 2.0
        levels = [_sample(work, along, across)
                  for along, across in samples]
        slope, residual = _straightness(samples)
        tracks.append({
            'points': samples,
            'rows': samples,
            'row_step': max(1, int(row_step)),
            'span': arc / float(extent),
            'width': width,
            'mid': _interpolate(samples, mid_along),
            'mid_along': mid_along,
            'drift': float(max(acrosses) - min(acrosses)),
            'slope': slope,
            'residual': residual,
            'peak': max(levels) if levels else 0.0,
            'weak': 0,
            'ambiguous': 0,
            'clipped': 0,
            'arc': arc,
            'breaks': breaks,
        })
    tracks.sort(key=lambda track: track['mid'])
    for number, track in enumerate(tracks):
        track['id'] = number
    return tracks, axis






def _same_line(a, b, tolerance=LINE_MATCH_ROWS):
    return abs(a - b) <= tolerance


def _assign(candidates, limit):
    """Take the closest pairs first, each line and each track used once.

    Matching a line to the nearest track in list order lets a line join a track
    that belongs to a different line - including a line of the same observation,
    whose centers are only `MIN_LINE_SEPARATION` rows apart and so sit inside
    `LINE_MATCH_ROWS` of each other. The two then pool into one number that is
    neither line's. Taking the closest pair first is what keeps two lines five
    rows apart two lines.
    """
    taken = {}
    used_tracks = set()
    for distance, line_index, track_index in sorted(candidates):
        if distance > limit:
            break
        if line_index in taken or track_index in used_tracks:
            continue
        taken[line_index] = track_index
        used_tracks.add(track_index)
    return taken


def fan_fit(centers, min_lines=FAN_MIN_LINES, residual=FAN_RESIDUAL_ROWS):
    """The best evenly-spaced grid through a set of line centers, or None.

    Every pair of neighbors proposes a pitch; the candidate that lands the
    most centers within `residual` wins, ties going to the smaller rms, and
    the winner is refined by least squares over the matched centers. Lines
    drop out of single observations (speckle, the multiplex between slots),
    so a grid missing lines still has to be recognised - what it may not do
    is claim a center that sits off the grid, which is how an optical ghost
    or a split track would otherwise join the fan.
    """
    points = sorted(centers)
    if len(points) < min_lines:
        return None
    best = None
    for index in range(len(points) - 1):
        pitch = points[index + 1] - points[index]
        if pitch < MIN_LINE_SEPARATION:
            continue
        matched = []
        for center in points:
            step = int(round((center - points[index]) / pitch))
            if abs(center - (points[index] + step * pitch)) <= residual:
                matched.append((step, center))
        # A fan's neighbors are adjacent: the matched steps must run
        # consecutively (allowing one gap for a line that dropped out of
        # this observation). Without that, any set of integer-ish centers
        # fits some fine-pitched grid - measured: a six-pixel grid through
        # seven split-and-all L-fan lines, every one within 0.8 px.
        steps = sorted({step for step, _ in matched})
        if len(steps) < min_lines or any(b - a > 2 for a, b in zip(steps, steps[1:])):
            continue
        pairs = [(step, row) for step, row in matched if step in set(steps)]
        steps = [step for step, _ in pairs]
        rows = [row for _, row in pairs]
        mean_step = sum(steps) / len(steps)
        mean_row = sum(rows) / len(rows)
        denom = sum((step - mean_step) ** 2 for step in steps) or 1.0
        slope = sum((step - mean_step) * (row - mean_row)
                    for step, row in zip(steps, rows)) / denom
        offset = mean_row - slope * mean_step
        rms = (sum((row - (offset + slope * step)) ** 2
                   for step, row in zip(steps, rows)) / len(rows)) ** 0.5
        if (best is None or len(steps) > best['lines']
                or (len(steps) == best['lines'] and rms < best['rms'])):
            best = {'spacing': slope, 'offset': offset,
                    'lines': len(steps), 'rms': rms,
                    'matched': [row for _, row in pairs]}
    return best


def on_fan(center, fit):
    """Does this center sit on the fitted grid?"""
    step = int(round((center - fit['offset']) / fit['spacing']))
    return (abs(center - (fit['offset'] + step * fit['spacing']))
            <= FAN_RESIDUAL_ROWS)


def _circular_clusters(phases, pitch, min_gap=6.0, min_members=3):
    """Split phase values (mod pitch) into clusters separated by > min_gap.

    Wrapped, so a cluster straddling the wrap stays one cluster; clusters
    smaller than `min_members` fold into their neighbors rather than become
    phases of their own.
    """
    if not phases:
        return []
    points = sorted(p % pitch for p in phases)
    cuts = []
    for index in range(len(points)):
        here = points[index]
        nxt = (points[index + 1] if index + 1 < len(points)
               else points[0] + pitch)
        if nxt - here > min_gap:
            cuts.append(index)
    if not cuts:
        return [points]
    clusters = []
    start = cuts[-1] + 1
    for cut in cuts:
        cluster = []
        index = start % len(points)
        while True:
            cluster.append(points[index] if index < len(points)
                           else points[index % len(points)] + pitch)
            if index == cut:
                break
            index = (index + 1) % len(points)
        clusters.append(cluster)
        start = cut + 1
    merged = []
    for cluster in clusters:
        if len(cluster) < min_members and merged:
            merged[-1].extend(cluster)
        else:
            merged.append(cluster)
    return merged


def _circular_mean(values, pitch):
    """Mean of wrapped values, unwrapped around the first one."""
    if not values:
        return 0.0
    base = values[0] % pitch
    spread = [base + (((v % pitch) - base + pitch * 1.5) % pitch) - pitch / 2
              for v in values]
    return sum(spread) / len(spread) % pitch


def _phase_distance(center, phase, pitch):
    difference = (center - phase) % pitch
    return min(difference, pitch - difference)


def classify_phases(measured):
    """Group observations by the fan their line centers sit on.

    The pitch of the fan comes from the median of the per-observation grid
    fits - no seven-line observation can pin it tighter, but dozens together
    come within a few tenths of a pixel. With the pitch fixed, every line
    has a phase (its position mod the pitch), and the phases separate the
    fans: one cluster means one grid, two clusters mean fans that alternate
    (BENCH-03: the two fans share a pitch to 0.3 px and differ only in
    phase; in one scene pose that phase gap is ~12 px and they are two
    grids, in another it closes and they are one grid whose halves
    alternate - the phase histogram sees both without being told). As of
    2026-12-05 the pairs of grids are read as the two IR cameras' views of
    one DOE fan (see the note by FAN_MIN_LINES); the folding and voting are
    unchanged, only what the groups are called.

    An observation belongs to the phase most of its lines vote for. The
    dominant group is the one with most observations, ties broken by total
    line signal - the fan the scene actually shows, and the one worth
    summarising.
    """
    fits = []
    fitted = []
    unclassified = []
    for index, observation in enumerate(measured):
        fit = fan_fit([line['center'] for line in observation])
        fits.append(fit)
        if fit is None:
            unclassified.append(index)
        else:
            fitted.append((index, fit))
    if not fitted:
        return {'fits': fits, 'unclassified': unclassified, 'groups': [],
                'dominant': None}
    pitch = statistics.median(fit['spacing'] for _, fit in fitted)
    clusters = _circular_clusters(
        [center for _, fit in fitted for center in fit['matched']], pitch)
    groups = [{'spacing': pitch,
               'offset': _circular_mean(cluster, pitch),
               'observations': [], 'mean_lines': 0.0}
              for cluster in clusters]
    for index, fit in fitted:
        # Each line votes for the phase nearest it, not for every phase it
        # is within tolerance of: the two BENCH-03 grids are only ~7 px
        # apart in phase, so a tolerance-based vote handed the far fan to
        # the near one (measured in cell F: 30 of 32 observations landed
        # on one grid when the pose holds two). The observation follows
        # the majority of its votes.
        tally = {group: 0 for group in range(len(groups))}
        for center in fit['matched']:
            phase = center % pitch
            nearest = min(range(len(groups)),
                          key=lambda g: _phase_distance(
                              phase, groups[g]['offset'], pitch))
            if (_phase_distance(phase, groups[nearest]['offset'], pitch)
                    <= FAN_RESIDUAL_ROWS):
                tally[nearest] += 1
        best = max(range(len(groups)), key=lambda g: tally[g])
        if (tally[best] >= FAN_MIN_LINES
                or tally[best] >= 0.6 * len(fit['matched'])):
            groups[best]['observations'].append(index)
        else:
            unclassified.append(index)
            fits[index] = None
    for group in groups:
        group['mean_lines'] = round(
            sum(len(measured[index]) for index in group['observations'])
            / len(group['observations']), 2) if group['observations'] else 0.0
    dominant = None
    if groups:
        def weight(index):
            return (len(groups[index]['observations']),
                    sum(line['peak_signal']
                        for obs in groups[index]['observations']
                        for line in measured[obs]))
        candidates = [index for index in range(len(groups))
                      if groups[index]['observations']]
        if candidates:
            dominant = max(candidates, key=weight)
    return {'fits': fits, 'unclassified': unclassified, 'groups': groups,
            'dominant': dominant}


def aggregate(lines_per_observation, match_rows=LINE_MATCH_ROWS):
    """Merge the same line across observations by per-column median.

    Lines are matched between observations by how close their row centers are,
    not by index: which lines clear the threshold depends on the scene, so a
    period that loses one line must not shift every later line's identity.
    """
    tracks = []
    counts = []
    for measured in lines_per_observation:
        candidates = [(abs(tracks[track_index]['center'] - line['center']),
                       line_index, track_index)
                      for line_index, line in enumerate(measured)
                      for track_index in range(len(tracks))]
        matched = _assign(candidates, match_rows)
        for line_index, line in enumerate(measured):
            if line_index in matched:
                track = tracks[matched[line_index]]
            else:
                tracks.append({'center': line['center'],
                               'window': list(line['window']),
                               'profiles': [], 'observations': 0,
                               'peaks': [], 'saturated': 0})
                track = tracks[-1]
            track['profiles'].append(line['profile'])
            track['observations'] += 1
            track['peaks'].append(line['peak_signal'])
            track['saturated'] += line['saturated_columns']
            track['window'] = [min(track['window'][0], line['window'][0]),
                               max(track['window'][1], line['window'][1])]
        counts.append(len(measured))
    merged = []
    for track in tracks:
        pooled = {}
        for profile in track['profiles']:
            for column, row in profile.items():
                pooled.setdefault(column, []).append(row)
        profile = {column: statistics.median(values)
                   for column, values in sorted(pooled.items())}
        rows = list(profile.values())
        if not rows:
            continue
        merged.append({
            'center': track['center'],
            'window': track['window'],
            'observations': track['observations'],
            'columns': len(profile),
            'first_column': min(profile),
            'last_column': max(profile),
            'median_row': statistics.median(rows),
            'min_row': min(rows),
            'max_row': max(rows),
            'profile': profile,
            'saturated_columns': track['saturated'],
            'peak_signal': max(track['peaks']) if track['peaks'] else 0,
        })
    merged.sort(key=lambda line: line['median_row'])
    return merged, counts


def _correlation(first, second):
    """How much of one image is a scaled copy of the other."""
    a = np.asarray(first, dtype=float)
    b = np.asarray(second, dtype=float)
    a = a - a.mean()
    b = b - b.mean()
    denominator = float(np.sqrt((a * a).sum()) * np.sqrt((b * b).sum()))
    return float((a * b).sum()) / denominator if denominator > 0 else None


def _control_difference(control, width, height):
    """The mean difference of a run whose gates were closed.

    A period's two tagged buffers are not the same instrument: a run with every
    gate shut still subtracts to a repeating image (r = 0.86 measured on the
    bench), so part of any lit run's difference is that standing offset and not
    the projector. `control` is a recording of the same scene with the gates
    closed, given as a path or already loaded; its mean difference is what gets
    taken out.

    Returns (mean, note).
    """
    loaded = control if isinstance(control, dict) else load_recording(control)
    negotiated = loaded['negotiated']
    if (negotiated.get('width'), negotiated.get('height')) != (width, height):
        raise ValueError('the control is %sx%s and this run is %sx%s: the two '
                         'have to be the same frame size to subtract'
                         % (negotiated.get('width'), negotiated.get('height'),
                            width, height))
    if loaded['compressed']:
        raise ValueError('the control is a compressed format: its difference '
                         'has to be taken on whole uncompressed frames')
    found, rejects, _summary = observations(loaded)
    labelled = [o for o in found if 'lit' in o]
    patterns = [pattern_difference(
        np.frombuffer(buffer_of(loaded, o['lit']), dtype=np.uint8)
        .reshape(height, width),
        np.frombuffer(buffer_of(loaded, o['ambient']), dtype=np.uint8)
        .reshape(height, width)) for o in labelled]
    if not patterns:
        raise ValueError('the control has no lit/ambient pair to take a '
                         'difference from, so it has nothing to subtract')
    mean = np.mean(patterns, axis=0)
    return mean, {'recording': str(loaded['directory']),
                  'observations': len(labelled), 'rejects': rejects,
                  'mean': float(mean.mean()), 'max': float(mean.max())}


def analyze(recording, min_signal=None, saturated_at=SATURATED_AT,
            min_prominence=MIN_LINE_PROMINENCE,
            min_separation=MIN_LINE_SEPARATION, control=None, trace=True,
            tracer='lines', fan_select=None, observation_select=None,
            camera_bit=None):
    """The scene measurement for one recording.

    `min_signal` None means take it from the scene (`auto_signal`): the same
    scene at different exposures needs different thresholds, and the recording
    knows what its own levels are.

    `control` is a recording of the same scene with the projector's gates
    closed. Given, its mean difference is taken out of every observation before
    anything is measured, and the correlation between the two differences is
    reported - the number that says how much of this run's difference was never
    the projector.

    `camera_bit` selects one IR camera's view out of a dual-camera period.
    None (the default) keeps the historical merged measurement: the signed
    period difference `bit1 - bit0`. On a two-camera run that difference is
    camera-against-camera, and its positive half is the bit1 camera's lines
    while its negative half is the bit0 camera's - the two cameras share the
    DOE fan but sit a baseline apart, so their line sets land at different
    columns and separate by the sign of the difference (measured on the
    bench10 walk at 200 mm: bit1's seven lines at columns 249..776, bit0's at
    523..1053, ~274 px apart, not the "under one pixel of parallax" an
    earlier note claimed - see progress.md 2026-12-07). `camera_bit=1` hands
    back the positive half with the bit1 frames; `camera_bit=0` the negative
    half (sign-flipped) with the bit0 frames. Each is then an ordinary
    single-camera pattern and goes through the same finder, tracer and fit.
    """
    negotiated = recording['negotiated']
    width, height = negotiated.get('width'), negotiated.get('height')
    if not width or not height:
        raise ValueError('the recording does not say what size its frames are')
    if recording['compressed']:
        raise ValueError(
            '%s is a compressed format: the difference has to be taken on whole '
            'uncompressed frames, or the subtraction is a subtraction of entropy'
            % recording['fourcc'])
    found, rejects, summary = observations(recording)
    # The two buffers of a period are labelled lit/ambient by level split. On a
    # dual-camera run that split is a mislabel: the two buffers are the two IR
    # cameras (bench07: tags 3084/3340 strictly interleaved), so the difference
    # is camera-against-camera and the control mean is the standing offset
    # between them. A per-tag pairing was tried and reverted (2026-12-06):
    # differencing each frame against its own tag's control mean exposes the
    # mislabeled-tag frames' other-camera content to the tracer, and the walk's
    # per-camera fit then refuses on mixed line axes. The period difference is
    # kept until the scene carries a per-frame content gate; see progress.md.
    labelled = [o for o in found if 'lit' in o]
    lit_frames, patterns = [], []
    for observation in labelled:
        lit = np.frombuffer(buffer_of(recording, observation['lit']),
                            dtype=np.uint8).reshape(height, width)
        ambient = np.frombuffer(buffer_of(recording, observation['ambient']),
                                dtype=np.uint8).reshape(height, width)
        difference = pattern_difference(lit, ambient)
        if camera_bit is None:
            lit_frames.append(lit)
            patterns.append(difference)
        elif int(camera_bit) == 1:
            # The bit1 camera's view: the part of the difference where bit1 is
            # brighter than bit0. Its own frames ride along as the lit set.
            lit_frames.append(lit)
            patterns.append(np.clip(difference, 0, None))
        else:
            # The bit0 camera's view: where bit0 is brighter than bit1, flipped
            # positive. The bit0 frames are this camera's lit set.
            lit_frames.append(ambient)
            patterns.append(np.clip(-difference, 0, None))
    control_mean = None
    control_note = None
    if control is not None:
        # The control is a recording, so it is read here; its mean is taken out
        # of the patterns inside `summarize_patterns`, where the correlation and
        # the subtraction happen on the patterns themselves.
        control_mean, control_note = _control_difference(control, width, height)
    meta = {
        # Recording-derived fields the measurement cannot know on its own. They
        # ride along into `summarize_patterns` so the summary reports them.
        'recording': str(recording['directory']),
        'fourcc': recording['fourcc'],
        'width': width, 'height': height,
        'fps': negotiated.get('fps'),
        'buffers': summary['buffers'],
        'observations': len(labelled),
        'unlabelled_observations': len(found) - len(labelled),
        'rejects': summary['rejects'],
        'cluster_gap': summary['cluster_gap'],
        'cluster_noise': summary['cluster_noise'],
        'illumination': recording['manifest'].get('illumination') or {},
    }
    return summarize_patterns(patterns, lit_frames, width, height, meta=meta,
                              min_signal=min_signal, saturated_at=saturated_at,
                              min_prominence=min_prominence,
                              min_separation=min_separation,
                              control_mean=control_mean, control_note=control_note,
                              trace=trace, tracer=tracer, fan_select=fan_select,
                              observation_select=observation_select)


def summarize_patterns(patterns, lit_frames, width, height, *, meta,
                       min_signal=None, saturated_at=SATURATED_AT,
                       min_prominence=MIN_LINE_PROMINENCE,
                       min_separation=MIN_LINE_SEPARATION,
                       control_mean=None, control_note=None, trace=True,
                       tracer='lines', fan_select=None,
                       observation_select=None):
    """The scene measurement for a set of difference patterns and their lit frames.

    The recording-format work - reading buffers, grouping them into periods,
    labelling lit against ambient - lives in `analyze`; everything from here on
    depends only on the patterns and the frames they came from, so a live stream
    that already holds lit/ambient pairs can be measured without being written to
    disk first. `meta` carries the recording-derived fields (directory, fourcc,
    observation counts) that the summary reports but this function cannot know.

    `observation_select` is a list of observation indices to keep, for
    offline work per IR camera: each frame belongs to one camera (its
    metadata tag says which), and keeping only one camera's
    observations summarizes and traces that camera's view alone - its
    mean, its fan classification, its lines and its traces all come
    from the selected frames. This is not a cosmetic filter: the two
    cameras' grids fold onto each other at some distances (measured
    on m4: one merged grid at 300 mm with mixed camera tags, tag
    agreement 0.667), so a grid is not a camera and grouping by grid
    can mix cameras. The frames not selected contribute nothing here.
    """
    if observation_select is not None:
        wanted = set(observation_select)
        patterns = [pattern for index, pattern in enumerate(patterns)
                    if index in wanted]
        lit_frames = [frame for index, frame in enumerate(lit_frames)
                      if index in wanted]
    if control_mean is not None and patterns:
        if control_note is None:
            control_note = {}
        # Correlated before anything is removed: the number worth reporting is
        # how much of this run's difference the control accounts for, and after
        # the subtraction that is zero by construction.
        control_note['correlation'] = _correlation(
            np.mean(patterns, axis=0), control_mean)
        patterns = [pattern - control_mean for pattern in patterns]
        control_note['pattern_mean_after'] = float(
            np.mean([float(pattern.mean()) for pattern in patterns]))
    level = signal_level(patterns, lit_frames, saturated_at=saturated_at)
    threshold = (threshold_from_level(level) if min_signal is None
                 else float(min_signal))
    mean_pattern = (np.mean(patterns, axis=0) if patterns
                    else np.zeros((height, width), dtype=float))
    # Which way the lines run, decided once for the recording and applied to
    # every observation of it. The finder profiles rows; on a scene whose lines
    # run top to bottom that profile is flat and the count read off it is the
    # profile's texture, not the pattern. Measured: the 192=0 scene profiles at
    # 580x along columns and 2x along rows, and profiling rows reported 107
    # lines where there are seven.
    axis = line_axis(mean_pattern, threshold)

    def along(pattern):
        """The pattern as the row-profiling finder needs to see it."""
        return pattern.T if axis == 'vertical' else pattern

    measured = [measure_pattern(along(pattern), along(lit), min_signal=threshold,
                                saturated_at=saturated_at,
                                min_prominence=min_prominence,
                                min_separation=min_separation)
                for pattern, lit in zip(patterns, lit_frames)]
    # Which fan each observation shows, before anything is merged. A frame of
    # one fan merged with a frame of another is a pattern that was never on
    # the target (BENCH-03: the unit alternates fans between frames). The
    # dominant fan - most observations, ties by signal - is what gets merged
    # and traced; candidates that sit off its grid are dropped, which is how
    # an optical ghost that cleared the signal threshold stays out.
    phases = classify_phases(measured)
    counts = [len(observation) for observation in measured]
    # `fan_select` forces which grid the scene is summarised on instead of
    # taking the dominant one. The bench harness uses it to fit each IR
    # camera's lines from that camera's frames alone (the two grids of a
    # two-camera scene are the two cameras' views of one DOE fan); the
    # live path leaves it None and keeps the dominant-grid behaviour.
    selected = None
    if fan_select is not None:
        if not 0 <= int(fan_select) < len(phases['groups']):
            raise ValueError('fan_select %r is not one of the %d grids this '
                             'scene classifies' % (fan_select,
                                                   len(phases['groups'])))
        selected = int(fan_select)
    elif len(phases['groups']) > 1 and phases['dominant'] is not None:
        selected = phases['dominant']
    if selected is not None:
        keep = phases['groups'][selected]['observations']
    else:
        keep = range(len(measured))
    fan_lines = []
    for index in keep:
        fit = phases['fits'][index]
        fan_lines.append([line for line in measured[index]
                          if fit is None or on_fan(line['center'], fit)])
    merged, _phase_counts = aggregate(fan_lines)
    # The image everything downstream traces and pictures. With one fan that
    # is the mean over observations, as it has always been. With alternating
    # fans the mean over ALL observations is a twelve-line pattern no frame
    # ever showed, so the trace follows the mean of the dominant fan only.
    if list(keep) != list(range(len(patterns))) and patterns:
        phase_pattern = np.mean([patterns[index] for index in keep], axis=0)
        phase_lit = [lit_frames[index] for index in keep]
        phase_patterns = [patterns[index] for index in keep]
    else:
        phase_pattern = mean_pattern
        phase_lit = lit_frames
        phase_patterns = patterns
    # The same lines followed along their own length, which is the only way a
    # drifting line stays one line and the only way to get a position for every
    # row rather than one number per line. Traced on the mean over observations
    # because what repeats is the projector: a track that exists in one frame
    # alone is a fluctuation, and each track's `repeat` says how still its
    # middle sits across the observations it was not traced from.
    tracks = []
    if trace and patterns:
        # The band is sized inside the tracer, off the extent the lines run
        # along. The picture and the measurement have to band the frame the same
        # way, or a line count and a traced picture disagree for reasons that are
        # about the finder rather than the scene.
        #
        # The clip guard is the brightest lit pixel any observation put at each
        # position, not the mean: one clipped observation contaminates that
        # position's mean, and the mean is what is being traced. It goes in the
        # same orientation the mean pattern goes in - the tracer turns it the
        # same way it turns the pattern.
        lit_guard = (np.max(np.stack(phase_lit), axis=0) if phase_lit
                     else None)
        if tracer == 'curves':
            # The ridge-and-follow tracer: it re-detects the line at every step,
            # so a line that bends toward horizontal or is broken by speckle
            # survives where the band tracer loses it. It returns the same track
            # dicts, so everything downstream - `repeat`, the depth fit - reads
            # it unchanged. It carries no clip guard (a followed ridge is not a
            # row centroid), so `clipped` stays 0 on its tracks.
            tracks, _track_axis = trace_curves(phase_pattern, min_signal=threshold,
                                               axis=axis)
        else:
            tracks, _track_axis = trace_lines(
                phase_pattern, min_signal=threshold, axis=axis, lit=lit_guard,
                saturated_at=saturated_at)
        for track in tracks:
            track['repeat'] = track_repeat(phase_patterns, track, axis,
                                           threshold, lit_frames=phase_lit,
                                           saturated_at=saturated_at)
    # The shape of the profile, which is what says whether this scene is a
    # set of separated lines at all. A scene whose median row spans a third of
    # the frame has no separated lines to find, and the line count below is then
    # the profile's own texture rather than the pattern.
    profiles = [row_profile(along(pattern), min_signal=threshold)
                for pattern in patterns]
    profile = (np.mean(profiles, axis=0) if profiles
               else np.zeros(height, dtype=float))
    shape = pattern_shape(mean_pattern, threshold, width)
    sweep = profile_sweep([along(pattern) for pattern in patterns], level,
                          min_prominence=min_prominence,
                          min_separation=min_separation)
    result = {
        'min_signal': threshold,
        'min_signal_given': min_signal is not None,
        'saturated_at': saturated_at,
        'min_prominence': min_prominence,
        'min_separation': min_separation,
        'pattern_mean': (float(np.mean([float(p.mean()) for p in patterns]))
                         if patterns else 0.0),
        'signal_level': level,
        'pattern_max': int(max(int(p.max()) for p in patterns)) if patterns else 0,
        'clipped_pixels': (int(sum(int((p >= 255).sum()) for p in patterns))
                           if patterns else 0),
        # The clip that matters is in the lit buffer, not in the difference. A lit
        # pixel pinned at 255 over an ambient of 16 gives a difference of 239,
        # which the difference alone reports as unclipped - while the level it
        # stands for is really "239 or more, unknown". Bench cardboard at exposure
        # 1000 had 0.167% of its lit pixels at the clip and 0 difference pixels.
        'lit_clipped_pixels': int(sum(int((lit >= saturated_at).sum())
                                      for lit in lit_frames)),
        'shape': shape,
        # Which axis the line numbers below are stated on. When the lines run
        # top to bottom the finder worked on the transposed frame, so a line's
        # `center` is a column and its profile runs down rows - the numbers are
        # right, the axis they live on is not the one the key names suggest.
        'line_axis': axis,
        'line_axis_note': ('line centers are columns and each profile runs down '
                           'rows' if axis == 'vertical'
                           else 'line centers are rows and each profile runs '
                                'across columns'),
        'rows_with_signal': int((profile >= 1).sum()),
        'profile_median': float(np.median(profile)),
        'profile_widest': float(profile.max()),
        'threshold_sweep': sweep,
        'lines_per_observation': counts,
        # The fans the observations fit, and which one was summarised. More
        # than one group means the projector alternates patterns between
        # frames; the medians below then describe one fan, not the mean of
        # all of them, and the unclassified observations were too thin to
        # place on any grid.
        'fan_phases': [{'spacing': round(group['spacing'], 2),
                        'offset': round(group['offset'], 2),
                        'rms': (round(statistics.median(
                            phases['fits'][index]['rms']
                            for index in group['observations']
                            if phases['fits'][index] is not None), 2)
                            if any(phases['fits'][index] is not None
                                   for index in group['observations'])
                            else None),
                        'observations': group['observations'],
                        'mean_lines': group['mean_lines']}
                       for group in phases['groups']],
        'fan_dominant': phases['dominant'],
        # Which grid was actually summarised: the forced one, the dominant
        # one, or None when every observation was kept (one grid, or no
        # grid classified at all). Not the lines themselves - those are
        # under `lines`; this is the index into `fan_phases`.
        'fan_selected': selected,
        'fan_unclassified': phases['unclassified'],
        # What was taken out of the pattern, and how much of the pattern the
        # control accounted for. None when no control was given: the difference
        # is then the whole difference, standing offsets included, and the
        # reader has to know that.
        'control': control_note,
        'lines': merged,
        # The lines followed along their own length and refined row by row -
        # the form a triangulation wants, a position at each row of the frame
        # rather than one number for the whole line.
        'tracks': tracks,
    }
    result.update(meta)
    return result


def tape_reading_from(text):
    """The operator's tape reading as text, typed as read, or None.

    Blank is no reading at all. Anything that is not a finite positive
    number of millimetres is not a reading a tape could have said, and is
    refused as None rather than guessed at (BENCH-02). The live window's
    tape field is the caller this was written for; any future typed input
    shares the one rule.
    """
    if text is None:
        return None
    text = str(text).strip()
    if not text:
        return None
    return _usable_distance(text)


def _usable_distance(distance):
    """The distance a tape measure could have said, or None.

    The fit divides by the distance, so a zero is a crash waiting to happen and
    a negative or a nan is a number the fit would happily turn into a slope with
    the wrong sign. Distances are typed by hand into `--distance-mm`, so both
    are reachable from the command line.
    """
    if distance is None:
        return None
    try:
        value = float(distance)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0.0:
        return None
    return value


def _same_distance(a, b):
    """Whether two run labels name one placement.

    Distances are typed by hand, so 200 and 200.0 are the same placement and an
    exact float compare must not keep them apart.
    """
    if a is None or b is None:
        return False
    return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-6)


def _settings_signature(result):
    """What the device was set to for one run, as something comparable.

    A distance fit assumes the only thing that changed between runs is where the
    target stands. Exposure and the gate writes change what the pattern looks
    like on the sensor, so runs taken at different settings are different
    experiments and pooling them is not a fit. None when the summary does not
    carry its settings - older summaries do not, and their silence is not a
    mismatch.
    """
    illumination = result.get('illumination') or {}
    read_back = illumination.get('as_read_back') or {}
    if not illumination:
        return None
    return json.dumps({'preset': illumination.get('preset'),
                       'as_read_back': read_back}, sort_keys=True)


def _settings_key(signature):
    """A settings signature with the exempt keys dropped, for comparing.

    IR exposure (2026) is exempt by the operator's 2026-12-05 decision
    (see settings_match): on this unit the scene's light tracks the
    exposure slider and the slider is a working control, so runs that
    agree on the preset and every emitter gate are one experiment at
    different brightness. The exemption is from equality only - the
    full signature stays what is recorded and reported, and BENCH-09
    measures the depth model's actual exposure sensitivity. A
    comparison that splits two such runs is a lock on the calibration's
    exposure, which is what the decision removed.
    """
    if signature is None:
        return None
    try:
        document = json.loads(signature)
    except (TypeError, ValueError):
        return signature
    read_back = document.get('as_read_back')
    if isinstance(read_back, dict):
        document = dict(document, as_read_back={
            key: value for key, value in read_back.items() if key != '2026'})
    return json.dumps(document, sort_keys=True)


def settings_match(scene, calibration):
    """Do a scene's settings agree with a calibration's, on what both report?

    A distance fit assumes the only thing that moved between runs is the target,
    so `reconstruct` refuses a scene taken at different device settings. But a
    live read-back carries only the properties this session wrote or probed, so
    it is a strict subset of the full property dump a recorded calibration
    carries. Exact equality would then refuse every live stream for a difference
    that is only how much was probed, not how the device was set.

    So the two agree when the preset is the same and every property both of them
    report carries the same value. A property only one side reports is not a
    settings change, it is a property the other side never looked at. When
    neither side reports any property there is nothing to disagree about and the
    matching preset settles it; when one side reports properties and the other
    reports none of them, there is nothing in common to confirm the same
    experiment, so it is not a match.

    One property is exempt: IR exposure (2026). Operator decision 2026-12-05:
    on this unit the light the scene carries tracks the exposure slider, and
    the slider is a working control, not a calibration seal - BENCH-02 fitted
    and validated a whole depth fit at exposure 300. Locking the scene to the
    calibration's exposure would lock the operator out of the one light knob
    this unit has. What is exempt is the equality only: the depth model's
    exposure sensitivity is a measured quantity (BENCH-09), not an assumption
    of immunity. The gate goes to 'different experiment' only on properties
    that change the pattern itself - preset and the emitter gates.
    """
    if scene is None or calibration is None:
        return scene is None and calibration is None
    try:
        scene = json.loads(scene)
        calibration = json.loads(calibration)
    except (TypeError, ValueError):
        return scene == calibration
    if scene.get('preset') != calibration.get('preset'):
        return False
    scene_read = scene.get('as_read_back') or {}
    calibration_read = calibration.get('as_read_back') or {}
    shared = scene_read.keys() & calibration_read.keys()
    if not shared:
        return not scene_read and not calibration_read
    return all(scene_read[key] == calibration_read[key]
               for key in shared if key != '2026')


def _fit(xs, ys):
    """Least squares on two or more points, with the residuals it leaves."""
    if len(xs) < 2:
        return None
    if not all(math.isfinite(x) and math.isfinite(y)
               for x, y in zip(xs, ys)):
        # A nan position would poison the slope and every distance read off it.
        return None
    mean_x = statistics.mean(xs)
    mean_y = statistics.mean(ys)
    denominator = sum((x - mean_x) ** 2 for x in xs)
    if denominator == 0:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denominator
    intercept = mean_y - slope * mean_x
    residuals = [abs(y - (slope * x + intercept)) for x, y in zip(xs, ys)]
    return {'slope': slope, 'intercept': intercept,
            'max_residual': max(residuals)}


def _sensitivity(pairs):
    """Row shift per millimetre of target distance, between each pair of runs."""
    steps = []
    for (d0, r0), (d1, r1) in zip(pairs, pairs[1:]):
        if d1 == d0:
            continue
        steps.append({'from_mm': d0, 'to_mm': d1, 'row_shift': r1 - r0,
                      'rows_per_mm': (r1 - r0) / (d1 - d0)})
    return steps


def _scene_points(result):
    """The measured line positions of one scene summary, each with an identity.

    Returns [(distance, position, identity, source)]. The position is read on
    the axis the lines run *across*: a column for lines running top to bottom, a
    row for lines running left to right. A summary's `median_row` is that
    position only for horizontal lines - for a line running the height of the
    frame it is the middle row of the line's own run, a position along it, and
    fitting that against distance would fit the length of a line.

    Identity comes from the tracer's rank order, not from the position: the
    position is the very quantity a distance fit expects to move, so two runs
    that are 40 columns apart are still the same line.
    """
    distance = _usable_distance(result.get('distance_mm'))
    if distance is None:
        return []
    axis = result.get('line_axis') or 'horizontal'
    source = result['recording']
    points = [(distance, float(track['mid']), 'line-%d' % track['id'], source)
              for track in result.get('tracks') or []]
    if points:
        return points
    return [(distance,
             float(line['center']) if axis == 'vertical'
             else float(line['median_row']),
             line['center'], source)
            for line in result.get('lines', [])]


def _holdout(fitted, held):
    """What a fit predicts at the distances it was not fitted on.

    The bench question in the only form that can be checked: fit on some
    distances, then ask what distance the held-out line position corresponds to
    and how far that is from the tape measure.
    """
    out = []
    for distance, position in held:
        predicted = fitted['slope'] / distance + fitted['intercept']
        denominator = position - fitted['intercept']
        estimated = (fitted['slope'] / denominator) if denominator else None
        if estimated is not None and (not math.isfinite(estimated)
                                      or estimated <= 0.0):
            # The position is on the wrong side of the fit's asymptote: the
            # distance it inverts to is one the target cannot stand at, so it
            # is a failed prediction, not a measurement with a large error.
            estimated = None
        out.append({'distance_mm': distance, 'measured': position,
                    'predicted': predicted,
                    'position_error': position - predicted,
                    'estimated_mm': estimated,
                    'distance_error_mm': ((estimated - distance)
                                          if estimated is not None else None)})
    return out


def _usable_tolerance(value):
    """A tolerance the fit is allowed to be judged against, or None.

    Unlike a distance, zero is a meaningful tolerance here - it says the holdout
    has to come back exactly - so the check is only that the number is a number.
    A negative one is not a tolerance at all, and a nan would let every holdout
    pass a comparison that is always false.
    """
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0.0:
        return None
    return number


def _holdout_ok(points, tolerance):
    """Whether every held-out point of one line came back as a distance.

    One point that inverts to no distance at all fails the line: the position
    sits where the target cannot stand, so that line's fit is not describing the
    bench it was measured on. With a tolerance, a point inside it still fails if
    another point of the same line is outside it.
    """
    if not points:
        return False
    for point in points:
        error = point.get('distance_error_mm')
        if error is None:
            return False
        if tolerance is not None and abs(error) > tolerance:
            return False
    return True


def _repeatability(fitted_lines):
    """How far apart repeats of one placement land, in millimetres.

    The holdout error is a single number, and whether it is small depends on the
    spread the bench already has between two placements at the same distance.
    Repeats of one placement are the only error bar this dataset can produce
    without a second instrument, so it is computed here rather than left to be
    eyeballed off the point list. The spread is put through the line's own fit,
    which is what turns a position spread into the distance spread a reader
    actually compares the holdout error against.
    """
    placements = []
    for group in fitted_lines:
        fitted = group.get('inverse_fit')
        if not fitted:
            continue
        buckets = []
        for distance, position, _source in sorted(group.get('points', [])):
            for bucket in buckets:
                if _same_distance(bucket[0], distance):
                    bucket[1].append(position)
                    break
            else:
                buckets.append((distance, [position]))
        for distance, positions in buckets:
            if len(positions) < 2:
                continue
            inverted = []
            for position in positions:
                denominator = position - fitted['intercept']
                if not denominator:
                    continue
                value = fitted['slope'] / denominator
                if math.isfinite(value) and value > 0.0:
                    inverted.append(value)
            if len(inverted) < 2:
                continue
            placements.append({'id': group['id'], 'distance_mm': distance,
                               'repeats': len(positions),
                               'position_spread': (max(positions)
                                                   - min(positions)),
                               'spread_mm': max(inverted) - min(inverted)})
    return {'placements': placements,
            'placements_measured': len(placements),
            'max_spread_mm': (max(entry['spread_mm'] for entry in placements)
                              if placements else None)}


def fit_distance(results, holdout_mm=None, max_error_mm=None):
    """How each line's position moves with the distance the target was placed at.

    Triangulation says a plane at distance d lands at a position that is linear
    in 1/d, so that is the fit tried first; the fit in d is reported alongside it
    because a scanner is only linear in 1/d over the range its geometry allows,
    and which of the two holds at the distances actually measured is the finding.

    `holdout_mm` names a distance to keep out of the fit and score against it.
    A straight line through three points says nothing about whether it is the
    right line; a fourth point it never saw does.

    Grouping the points is not the same thing as having a calibration, so the
    result says which of the two it is. `status` is 'validated' only when a
    held-out distance came back as a distance and within `max_error_mm`;
    'holdout-scored' when it came back and no tolerance was given, which reports
    the error without accepting it; 'holdout-failed' when it inverted to no
    distance or came back further off than the tolerance; 'fitted' when a line
    went through two or more different distances and nothing was scored;
    'not-fitted' when every line has one distance to its name - which is what
    the bench has until the tape measure gets used; and 'refused' when the runs
    are not comparable at all: different axes, different device settings, or a
    traced line set that is not the same set in every run.

    `max_error_mm` is the tolerance the holdout is judged against, and it has to
    be fixed before the number is seen. A fit that is told "validated" because it
    recovered 250 mm to within 40 mm has been told nothing about whether 40 mm is
    small; the tolerance is where that judgement is made, not the error.
    """
    suspect = sorted(set(
        result['recording'] for result in results
        if result.get('distance_mm') is not None
        and (result.get('shape') or {}).get('blobs')
        and not (result.get('shape') or {}).get('line_like', True)))
    # A distance the tape could not have said is not a data point: the fit
    # divides by it. Name the run rather than let the arithmetic have it.
    measured, unmeasured, unusable = [], [], []
    for result in results:
        if _usable_distance(result.get('distance_mm')) is None:
            (unmeasured if result.get('distance_mm') is None
             else unusable).append(result.get('recording'))
            continue
        measured.append(result)
    tolerance = _usable_tolerance(max_error_mm)
    base = {'not_line_like': suspect,
            'unmeasured': sorted(set(name for name in unmeasured if name)),
            'unusable_distances': sorted(set(name for name in unusable
                                             if name)),
            # Every return from here on is a fit that could not be read a
            # distance off, so the two claims start false and only the last one
            # may turn them true.
            'usable': False, 'validated': False,
            'holdout_scored': False, 'holdout_points': 0,
            'holdout_recovered': 0, 'holdout_max_error_mm': None,
            'max_error_mm': tolerance,
            'repeatability': _repeatability([]),
            'identity_unstable': False, 'identity_sets': {},
            'settings_mismatch': [],
            'holdout_mm': holdout_mm if holdout_mm is not None else None}
    points = []
    for result in measured:
        points.extend(_scene_points(result))
    if len(points) < 2:
        return dict(base, lines=[], status='no-points',
                    note='fewer than two measured points to fit')
    axes = set(result.get('line_axis') or 'horizontal' for result in measured)
    if len(axes) > 1:
        # A column and a row are not two readings of one quantity. Pooling them
        # would fit a line through unrelated numbers and print it as a slope.
        return dict(base, lines=[], axis='mixed', status='refused',
                    note='the runs disagree on which axis their lines run on '
                         '(%s), so there is nothing to fit through'
                         % ', '.join(sorted(axes)))
    axis = axes.pop()
    quantity = {'vertical': 'column', 'horizontal': 'row'}[axis]
    # A traced identity is a rank across the frame, so it names the same
    # physical line only while the same set of lines is visible. If one line
    # drops out of a run, every line after it moves up a number and line-1 here
    # is line-2 there - which a fit would join as if they were one line.
    identities = {}
    for _distance, _position, identity, source in points:
        if isinstance(identity, str):
            identities.setdefault(source, set()).add(identity)
    identity_sets = {source: sorted(names)
                     for source, names in sorted(identities.items())}
    identity_unstable = len(set(frozenset(names)
                                for names in identities.values())) > 1
    # Runs taken at different device settings are different experiments: the
    # fit assumes the only thing that moved between them is the target.
    signatures = sorted(set(signature for signature in
                            (_settings_signature(result) for result in measured)
                            if signature is not None))
    keys = sorted({_settings_key(signature) for signature in signatures})
    if len(keys) > 1:
        # This used to be a warning printed above a slope that was still
        # returned. A warning is not what stops a slope being read: the number
        # printed is an average over runs whose emitters were driven
        # differently, and nothing downstream can tell which runs went into it.
        # What counts as driven differently is what _settings_key settles:
        # the preset and the emitter gates, with exposure exempt by the
        # operator's 2026-12-05 decision (see settings_match).
        return dict(base, lines=[], axis=axis, quantity=quantity,
                    status='refused', identity_sets=identity_sets,
                    identity_unstable=identity_unstable,
                    settings_mismatch=signatures,
                    note='these runs were taken at %d different device '
                         'settings, so they are %d experiments and not one '
                         'distance sweep' % (len(keys), len(keys)))
    if identity_unstable:
        # Same reasoning: a rank is not a name, so joining line-1 to line-1
        # across runs with different visibility sets can join two different
        # physical lines and print the result as one slope. The fix is a capture
        # in which every line is visible at every distance, not a tolerance.
        distinct = sorted(set(tuple(names)
                              for names in identity_sets.values()))
        return dict(base, lines=[], axis=axis, quantity=quantity,
                    status='refused', identity_sets=identity_sets,
                    identity_unstable=True,
                    settings_mismatch=(signatures
                                       if len(keys) > 1 else []),
                    note='the runs do not trace the same set of lines (%s), so '
                         'a rank in one run is not the same line in another'
                         % '; '.join('[%s]' % ', '.join(names)
                                     for names in distinct))
    # Traced lines carry a rank identity and are grouped by it exactly. Older
    # summaries only carry a whole-frame peak, so they keep the proximity
    # grouping they have always had: its centers are integers that move by one
    # between runs, and exact matching would split one line in two. The two
    # kinds are never matched to each other: a traced line's identity is its
    # rank across the frame and an untraced peak's is a position, and the one
    # quantity a distance fit expects to move is the position.
    kinds = set(isinstance(point[2], str) for point in points)
    groups = []
    for distance, position, identity, source in points:
        for group in groups:
            if isinstance(group['id'], str) or isinstance(identity, str):
                same = group['id'] == identity
            else:
                same = _same_line(group['center'], identity)
            if same:
                group['points'].append((distance, position, source))
                break
        else:
            group = {'id': identity, 'points': [(distance, position, source)]}
            group['id' if isinstance(identity, str) else 'center'] = identity
            groups.append(group)
    fitted = []
    for group in groups:
        pairs = sorted((d, p) for d, p, _s in group['points'])
        kept_out = (holdout_mm is not None)
        held = [pair for pair in pairs
                if kept_out and _same_distance(pair[0], holdout_mm)]
        used = [pair for pair in pairs
                if not (kept_out and _same_distance(pair[0], holdout_mm))]
        entry = dict(group)
        entry['axis'] = axis
        entry['quantity'] = quantity
        entry['distances'] = [pair[0] for pair in used]
        entry['positions'] = [pair[1] for pair in used]
        if len(set(entry['distances'])) >= 2:
            entry['fit_status'] = 'fitted'
            entry['inverse_fit'] = _fit([1.0 / d for d in entry['distances']],
                                        entry['positions'])
            entry['direct_fit'] = _fit(entry['distances'], entry['positions'])
            entry['shift_per_mm'] = _sensitivity(used)
            if held and entry['inverse_fit']:
                entry['holdout'] = _holdout(entry['inverse_fit'], held)
                entry['holdout_ok'] = _holdout_ok(entry['holdout'], tolerance)
        else:
            # Two points at the same distance say nothing about where the line
            # goes as the target moves, and that is the only question here.
            entry['fit_status'] = ('all points held out' if not used
                                   else 'one distance only')
        if holdout_mm is not None and not held:
            entry['holdout_missing'] = True
        fitted.append(entry)

    def order(group):
        identity = group['id']
        if isinstance(identity, str):
            # 'line-10' sorts before 'line-2' as a string, which is not the
            # order the lines lie in across the frame.
            return float(int(identity.rsplit('-', 1)[-1]))
        return float(identity)

    fitted.sort(key=order)
    fitted_lines = [group for group in fitted if group.get('inverse_fit')]
    held_points = [point for group in fitted
                   for point in group.get('holdout', [])]
    recovered = [point for point in held_points
                 if point.get('estimated_mm') is not None]
    worst = (max(abs(point['distance_error_mm']) for point in recovered)
             if recovered else None)
    if not fitted_lines:
        status = 'not-fitted'
    elif held_points:
        # Scored is not passed. This used to call any scored holdout
        # 'validated', including the one that inverts to no distance at all -
        # the case where the measured position sits on the wrong side of the
        # fit's asymptote and no target could stand there. That is a failed
        # prediction being reported as a checked one.
        if not recovered:
            status = 'holdout-failed'
        elif tolerance is None:
            status = 'holdout-scored'
        elif worst <= tolerance:
            status = 'validated'
        else:
            status = 'holdout-failed'
    elif holdout_mm is not None:
        status = 'fitted-unvalidated'
    else:
        status = 'fitted'
    # 'usable' is whether a distance could be read off this at all, and
    # 'validated' whether a held-out distance was scored against it and came
    # back inside the tolerance fixed before the run. Both matter: a fit through
    # every distance is consistent, not correct. 'mixed_identities' says some
    # summaries carry traced lines and some only whole-frame peaks, so the two
    # kinds were kept apart rather than merged.
    return dict(base, lines=fitted, axis=axis, quantity=quantity,
                status=status,
                usable=bool(fitted_lines), validated=status == 'validated',
                holdout_scored=bool(held_points),
                holdout_points=len(held_points),
                holdout_recovered=len(recovered),
                holdout_max_error_mm=worst,
                repeatability=_repeatability(fitted_lines),
                mixed_identities=len(kinds) > 1,
                identity_unstable=identity_unstable,
                identity_sets=identity_sets,
                settings_mismatch=(signatures if len(keys) > 1 else []))


def fit_exit_code(fit):
    """The exit status a `--fit` run should leave behind.

    0 only for a validated calibration: a held-out distance came back as a
    distance, and no further from the tape than the tolerance fixed before the
    run. 2 when nothing was fitted at all - no points, one distance only, or the
    runs refused as not comparable. 3 for everything in between: a line was
    fitted, but the fit was never accepted, because no holdout was asked for, no
    run was taken at the holdout distance, the holdout inverted to no distance,
    or it came back further off than the tolerance. A dataset of one distance,
    and a fit that was scored but never judged, must not leave the shell a
    success.
    """
    status = fit.get('status')
    if status == 'validated':
        return 0
    if status in ('not-fitted', 'refused', 'no-points'):
        return 2
    return 3


def format_report(result, log=print):
    log('scene %s' % result['recording'])
    log('  %s %sx%s @ %s fps, %d buffers, %d labelled observations, %d rejected'
        % (result['fourcc'], result['width'], result['height'], result['fps'],
           result['buffers'], result['observations'], result['rejects']))
    if result.get('distance_mm') is not None:
        log('  target distance: %s mm' % result['distance_mm'])
    if result.get('label'):
        log('  label: %s' % result['label'])
    illumination = result.get('illumination') or {}
    if illumination:
        log('  driven with: %s' % json.dumps(illumination, sort_keys=True))
    control = result.get('control')
    if control:
        log('  control %s: %d closed-gate observations subtracted from every '
            'observation of this run; its difference correlated with this '
            'run\'s at %s, leaving a mean pattern of %.3f levels'
            % (control['recording'], control['observations'],
               ('r = %.3f' % control['correlation']
                if control.get('correlation') is not None else 'nothing'),
               control.get('pattern_mean_after', 0.0)))
    else:
        log('  no control run given: this difference still carries whatever the '
            'two tagged buffers of a period differ by with the projector shut')
    lit_clip = result.get('lit_clipped_pixels', 0)
    buffers = max(result['observations'], 1) * result['width'] * result['height']
    log('  pattern over the frame: mean %.3f levels, peak %d, difference pixels '
        'at the clip %d, lit pixels at the clip %d (%.3f%% of the buffers)'
        % (result['pattern_mean'], result['pattern_max'],
           result['clipped_pixels'], lit_clip, 100.0 * lit_clip / buffers))
    log('  signal threshold %.1f levels (%s)'
        % (result['min_signal'],
           'given' if result.get('min_signal_given')
           else 'scene level %.1f x %.2f' % (result.get('signal_level') or 0.0,
                                             SIGNAL_OVER_P99)))
    log('  row profile: %d of %d rows carry signal, median row %.0f columns '
        'wide, widest %.0f'
        % (result['rows_with_signal'], result['height'],
           result['profile_median'], result['profile_widest']))
    shape = result.get('shape') or {}
    if shape.get('blobs'):
        log('  pattern shape: %d connected pieces above the threshold, median '
            '%.0f px spanning %.0f x %.0f, elongation %.1f, nearest neighbours '
            '%.1f px apart, widest piece %.0f of %d columns'
            % (shape['blobs'], shape['median_area'], shape['median_span'],
               shape['median_height'], shape['median_elongation'],
               shape['median_neighbour_distance'] or 0.0,
               shape['widest_span'], result['width']))
    sweep = result.get('threshold_sweep') or []
    if sweep:
        log('  the line count at each threshold, so the reading shows how much '
            'of itself is the knob: peaks on the mean row profile')
        log('  %-8s %-11s %-7s %-15s %-9s %s'
            % ('x level', 'threshold', 'rows', 'median width', 'widest', 'peaks'))
        for point in sweep:
            log('  %-8.2f %-11.1f %-7d %-15.0f %-9.0f %d'
                % (point['multiple'], point['threshold'],
                   point['rows_with_signal'], point['median_width'],
                   point['widest_row'], point['peaks']))
    if not result['lines']:
        log('  no line detected: nothing in the frame holds a pattern band above '
            'the threshold, so this recording measures nothing')
        return
    counts = result['lines_per_observation']
    log('  peaks per observation: %s' % counts)
    fan_phases = result.get('fan_phases') or []
    if len(fan_phases) > 1:
        log('  %d fans alternate across the observations: %s. The fan with the '
            'most observations is the one summarised below; the others exist, '
            'are measured, and are not mixed into these medians.'
            % (len(fan_phases), '; '.join(
                'pitch %.1f px over %d observation(s)'
                % (phase['spacing'], len(phase['observations']))
                for phase in fan_phases)))
    if shape.get('blobs') and not shape.get('line_like'):
        swept = ', '.join('%d' % point['peaks'] for point in sweep)
        log('  WARNING: this pattern is not a set of lines, so those peaks are '
            'not lines either. The widest piece of pattern spans %.0f of %d '
            'columns and the median piece is only %.1f times as long as it is '
            'wide; a line crossing this frame would span at least %.0f columns '
            'and be at least %.0f times as long as it is wide. %d peaks per '
            'observation is the texture of a blob field. That count holding '
            'steady across the threshold sweep (%s) does not make it a '
            'measurement: nothing here ties one peak to one projected line.'
            % (shape['widest_span'], result['width'],
               shape['median_elongation'],
               MIN_LINE_SPAN_FRACTION * result['width'], MIN_LINE_ELONGATION,
               int(np.median(counts)) if counts else 0, swept or 'not measured'))
    log('  %-6s %-8s %-12s %-14s %-9s %-13s %-8s %s'
        % ('line', 'center', 'window', 'columns', 'median', 'min..max', 'sat',
           'peak'))
    for index, line in enumerate(result['lines']):
        log('  %-6d %-8d %-12s %-14s %-9.3f %-13s %-8d %d'
            % (index, line['center'], '%d-%d' % tuple(line['window']),
               '%d-%d' % (line['first_column'], line['last_column']),
               line['median_row'],
               '%.2f-%.2f' % (line['min_row'], line['max_row']),
               line['saturated_columns'], line['peak_signal']))
    widest = max(result['lines'], key=lambda line: line['columns'])
    log('  widest line %d spans %d columns and tilts %.2f rows across it'
        % (result['lines'].index(widest), widest['columns'],
           widest['max_row'] - widest['min_row']))
    tracks = result.get('tracks') or []
    if tracks:
        # The same lines read a second way, and the way the triangulation will
        # actually be built: followed along their own length, so a drifting line
        # stays one line, and positioned on each row rather than once per band.
        # `repeat` is the standard deviation of the line's middle across the
        # observations of this run - what the same scene says twice.
        log('  lines followed along their own length and refined row by row '
            '(%d tracks, position is a %s):'
            % (len(tracks), 'column' if result.get('line_axis') == 'vertical'
               else 'row'))
        log('  %-5s %-10s %-8s %-7s %-6s %-6s %-6s %-8s %-8s %s'
            % ('line', 'position', 'drift', 'covers', 'wide', 'peak', 'rows',
               'resid', 'repeat', 'refused'))
        for track in tracks:
            log('  %-5d %-10.3f %-8.2f %-7.2f %-6.1f %-6.1f %-6d %-8.2f %-8.3f '
                '%d weak, %d amb, %d clip'
                % (track['id'], track['mid'], track['drift'], track['span'],
                   track['width'], track['peak'], len(track['rows']),
                   track['residual'], track['repeat']['std'],
                   track['weak'], track['ambiguous'], track['clipped']))
        log('  the line positions across the frame: %s'
            % ', '.join('%.2f' % track['mid'] for track in tracks))
        spacings = [b['mid'] - a['mid'] for a, b in zip(tracks, tracks[1:])]
        if spacings:
            log('  spacing between them: %s' % ', '.join('%.2f' % gap
                                                         for gap in spacings))


def format_fit(fit, log=print):
    suspect = fit.get('not_line_like') or []
    if suspect:
        log('WARNING: %d of these scenes are not a set of lines: their pattern '
            'is a field of blobs (their scene.json "shape" says so). A row '
            'matched across such a scene is a match between grains of one blob '
            'field, not between projected lines, and a straight line through '
            'those is arithmetic, not triangulation:' % len(suspect))
        for source in suspect:
            log('  %s' % source)
    if fit.get('mixed_identities'):
        log('WARNING: some of these summaries carry no traced lines, so their '
            'lines are matched across runs by position and not by identity. A '
            'line that moves far enough between two distances is split in two by '
            'that, and a traced line is never matched to an untraced peak at '
            'all: measure every run with the tracer before reading a fit that '
            'mixes them.')
    if fit.get('identity_unstable'):
        log('WARNING: the traced lines are not the same set in every run. A '
            'traced identity is a rank across the frame, so when one line drops '
            'out at one distance every line after it moves up a number, and '
            'line-1 in one run is line-2 in the next. A fit that joins line-1 '
            'to line-1 may be joining two different lines.')
    if fit.get('settings_mismatch'):
        log('WARNING: these runs were taken at %d different device settings. A '
            'distance fit assumes the only thing that changed is where the '
            'target stands, and exposure and the gate writes change what the '
            'pattern looks like on the sensor:'
            % len(fit['settings_mismatch']))
        for signature in fit['settings_mismatch']:
            log('  %s' % signature)
    if not fit.get('lines'):
        log('nothing to fit: %s' % fit.get('note', 'no lines matched'))
        log(_verdict(fit))
        return
    quantity = fit.get('quantity') or 'position'
    for group in fit['lines']:
        log('%s: %d points, measured as a %s%s'
            % (group['id'], len(group['points']), quantity,
               '' if fit.get('axis') != 'mixed' else ' (the runs disagree on '
                                                     'which axis they are on)'))
        for distance, position, source in sorted(group['points']):
            log('  %8.1f mm -> %s %9.3f  (%s)'
                % (distance, quantity, position, source))
        if not group.get('inverse_fit'):
            # Points grouped is not points fitted: with one distance there is no
            # line to read a distance off, however many runs agree on it.
            log('  not fitted: %s' % group.get('fit_status', 'no fit'))
        for name in ('inverse_fit', 'direct_fit'):
            fitted = group.get(name)
            if not fitted:
                continue
            if name == 'inverse_fit':
                formula = '%s = %.4f + %.2f / d' % (quantity, fitted['intercept'],
                                                    fitted['slope'])
            else:
                formula = '%s = %.4f + %.6f * d' % (quantity, fitted['intercept'],
                                                    fitted['slope'])
            log('  %-11s %s  max residual %.3f %s'
                % (name, formula, fitted['max_residual'], quantity))
        for step in group.get('shift_per_mm', []):
            log('  %6.1f -> %6.1f mm: %+.3f %s (%+.5f %s/mm)'
                % (step['from_mm'], step['to_mm'], step['row_shift'], quantity,
                   step['rows_per_mm'], quantity))
        for point in group.get('holdout', []):
            # The number the milestone is actually judged on: a distance the fit
            # never saw, recovered from the position alone.
            log('  HELD OUT %8.1f mm: measured %s %.3f, the fit predicts %.3f '
                '(%+.3f), which inverts to %s'
                % (point['distance_mm'], quantity, point['measured'],
                   point['predicted'], point['position_error'],
                   ('%.1f mm (%+.1f off)' % (point['estimated_mm'],
                                             point['distance_error_mm'])
                    if point.get('estimated_mm') is not None
                    else 'no distance: the position is on the wrong side of '
                         'the fit')))
    repeat = fit.get('repeatability') or {}
    if repeat.get('placements'):
        # The error bar every distance number here inherits: two placements at
        # one nominal distance, put through the fit, and how far apart they land
        # in millimetres. A holdout error with nothing beside it is one draw.
        log('repeatability - repeats of one placement, through this fit:')
        for entry in repeat['placements']:
            log('  %s at %6.1f mm: %d repeats, %.3f %s apart, %.1f mm apart'
                % (entry['id'], entry['distance_mm'], entry['repeats'],
                   entry['position_spread'], quantity, entry['spread_mm']))
        log('  widest %.1f mm: a holdout error at or under that is the bench '
            'moving, not the fit being right' % repeat['max_spread_mm'])
    else:
        log('repeatability: no placement was measured twice, so no distance '
            'number here has an error bar beside it')
    if fit.get('holdout_points'):
        log('holdout: %d of %d held-out point(s) came back as a distance%s'
            % (fit['holdout_recovered'], fit['holdout_points'],
               (', worst %.1f mm off the tape' % fit['holdout_max_error_mm'])
               if fit.get('holdout_max_error_mm') is not None else ''))
    log(_verdict(fit))


_VERDICTS = {
    'validated': 'VERDICT: validated - the fit recovered a distance it was '
                 'never fitted on, within the tolerance fixed before the run. '
                 'That is the only claim here that could have been wrong and '
                 'was not.',
    'holdout-scored': 'VERDICT: holdout scored, not accepted - the fit '
                      'recovered a distance it never saw, but no '
                      '--max-error-mm was given, so nothing here says whether '
                      'that error is small. Fix the tolerance before the run, '
                      'not after the number is seen.',
    'holdout-failed': 'VERDICT: holdout failed - a held-out distance was '
                      'scored and did not come back: it inverted to no usable '
                      'distance, or it came back further from the tape than the '
                      'tolerance allows. This fit does not carry metric scale.',
    'fitted': 'VERDICT: not validated - a line was fitted, but no distance was '
              'held out of it. This says the points are consistent with one '
              'line, not that the line is right.',
    'fitted-unvalidated': 'VERDICT: not validated - a holdout distance was '
                          'asked for and no run was taken at it, so the fit '
                          'was never scored.',
    'not-fitted': 'VERDICT: not fitted - no line has two different distances to '
                  'go through. These are measurements, not a calibration.',
    'no-points': 'VERDICT: not fitted - ',
    'refused': 'VERDICT: refused - ',
}


def _verdict(fit):
    """One line saying what the fit is allowed to be believed for."""
    status = fit.get('status') or 'no-points'
    if status in ('no-points', 'refused'):
        return _VERDICTS[status] + str(fit.get('note', 'nothing to fit'))
    return _VERDICTS.get(status, 'VERDICT: %s' % status)


def load_summary(path):
    with open(path) as handle:
        return json.load(handle)


def main():
    ap = argparse.ArgumentParser(
        description='Measure the projected lines of a controlled Pika scene.')
    ap.add_argument('target', nargs='?',
                    help='a recording directory written by pika_capture.py --out')
    ap.add_argument('--distance-mm', type=float, default=None,
                    help='the measured distance the target was placed at')
    ap.add_argument('--label', default=None,
                    help='what the target was (flat, step, curved...)')
    ap.add_argument('--min-signal', type=float, default=None,
                    help='levels above ambient for a pixel to count. By default '
                         'this is taken from the scene itself: %.2f times the '
                         '99th percentile of its pattern, never below %.1f'
                         % (SIGNAL_OVER_P99, DEFAULT_MIN_SIGNAL))
    ap.add_argument('--min-prominence', type=float,
                    default=MIN_LINE_PROMINENCE,
                    help='columns of signal a row-profile peak has to stand '
                         'above the valley beside it to be a line of its own '
                         '(default %.0f)' % MIN_LINE_PROMINENCE)
    ap.add_argument('--json', action='store_true',
                    help='print the measurement as JSON instead of a report')
    ap.add_argument('--control', default=None, metavar='RECORDING',
                    help='a recording of the same scene with the projector\'s '
                         'gates closed: its mean difference is taken out of '
                         'every observation before anything is measured, and '
                         'the correlation between the two differences is '
                         'reported')
    ap.add_argument('--write', action='store_true',
                    help='also write scene.json next to the recording')
    ap.add_argument('--tracer', choices=('lines', 'curves'), default='lines',
                    help='how the lines are followed: "lines" is the band '
                         'tracer (default), "curves" is the ridge-and-follow '
                         'tracer, which keeps lines that bend toward '
                         'horizontal or are broken by speckle')
    ap.add_argument('--fit', nargs='*', default=None, metavar='SCENE_JSON',
                    help='fit line position against distance across scene.json '
                         'files instead of measuring one recording')
    ap.add_argument('--holdout-mm', type=float, default=None,
                    help='with --fit: a distance to keep out of the fit and '
                         'then recover from it - the only check that the line '
                         'through the other distances is the right one. Exits 3 '
                         'when no run was taken at that distance, so a fit that '
                         'was never scored does not look like a pass')
    ap.add_argument('--max-error-mm', type=float, default=None,
                    help='with --fit: how far the recovered holdout distance '
                         'may sit from the tape and still count as recovered. '
                         'Without it a scored holdout is reported but not '
                         'accepted and the run exits 3, so the tolerance is '
                         'fixed before the error is seen, not after it')
    args = ap.parse_args()

    if (args.max_error_mm is not None
            and _usable_tolerance(args.max_error_mm) is None):
        # A nan tolerance compares false against every error, which would let
        # every holdout pass; a negative one fails every holdout. Both are one
        # typo away, and both decide the verdict, so they are caught here.
        print('--max-error-mm %r is not a tolerance: it has to be a finite, '
              'non-negative number of millimetres' % (args.max_error_mm,))
        return 1

    if (args.holdout_mm is not None
            and _usable_distance(args.holdout_mm) is None):
        # A nan holdout matches no run, and the run would report "no run was
        # taken at that distance" about a distance that was never typed.
        print('--holdout-mm %r is not a distance: it has to be a positive, '
              'finite number of millimetres' % (args.holdout_mm,))
        return 1

    if args.distance_mm is not None and _usable_distance(args.distance_mm) is None:
        # The distance is typed by hand and the fit divides by it, so a zero, a
        # negative or a nan is caught where it is written rather than three
        # tools later, next to a slope that has already gone the wrong way.
        print('--distance-mm %r is not a distance: it has to be a positive, '
              'finite number of millimetres' % (args.distance_mm,))
        return 1

    if args.fit is not None:
        if not args.fit:
            ap.error('--fit needs at least one scene.json')
        results = []
        for path in args.fit:
            try:
                results.append(load_summary(path))
            except (OSError, ValueError) as exc:
                print('%s: %s' % (path, exc))
                return 1
        fit = fit_distance(results, holdout_mm=args.holdout_mm,
                           max_error_mm=args.max_error_mm)
        if args.json:
            print(json.dumps(fit, indent=1))
        else:
            format_fit(fit)
        return fit_exit_code(fit)

    if not args.target:
        ap.error('a recording directory is needed unless --fit is used')
    try:
        recording = load_recording(args.target)
        result = analyze(recording, min_signal=args.min_signal,
                         min_prominence=args.min_prominence,
                         control=args.control, tracer=args.tracer)
    except (OSError, ValueError) as exc:
        print('%s' % exc)
        return 1
    result['distance_mm'] = args.distance_mm
    result['label'] = args.label
    if args.write:
        with open(os.path.join(args.target, SUMMARY_NAME), 'w') as handle:
            json.dump(result, handle, indent=1)
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        format_report(result)
    return 0 if result['lines'] else 2


if __name__ == '__main__':
    sys.exit(main())
