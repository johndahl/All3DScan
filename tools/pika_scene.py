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
  * Refuses saturated columns rather than centroiding them: a clipped peak has no
    centroid, and counting how many were dropped is what makes the rest believable.
  * Tags the result with the distance the target was actually placed at, so a set
    of runs becomes a dataset, and `--fit` reports how the line row moves with
    that distance - which is the resolution a depth decoder would inherit.

It reads a recording; it never touches the device. Capture with:

  python3 tools/pika_capture.py --lit line-mode-6 --exposure 1500 \
      --fps 30 --frames 32 --skip 10 --out captures/m3/flat-200mm

Then:

  python3 tools/pika_scene.py captures/m3/flat-200mm --distance-mm 200 --write
  python3 tools/pika_scene.py --fit captures/m3/*/scene.json
"""

import argparse
import json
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

# Pattern signal, in levels above the ambient buffer, for a pixel to count. The
# measured pattern contribution over the whole frame runs 0.79 to 7.19 levels
# across the exposure sweep, while the per-buffer level noise is 0.02-0.03, so a
# threshold of 2 sits far above the noise and well below the signal. This is the
# floor, not the answer: see `auto_signal` for why the answer moves with scene.
DEFAULT_MIN_SIGNAL = 2.0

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
    """How low the profile falls from `peak` before rising again, in one direction."""
    lowest = profile[peak]
    index = peak
    limit = len(profile) if direction > 0 else -1
    index += direction
    steps = 0
    while index != limit:
        if profile[index] > lowest and profile[index] > profile[index - direction]:
            # Rising again: that is the valley, wherever it was passed.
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
                    min_separation=MIN_LINE_SEPARATION):
    """Every line in one already-subtracted observation."""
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


def analyze(recording, min_signal=None, saturated_at=SATURATED_AT,
            min_prominence=MIN_LINE_PROMINENCE,
            min_separation=MIN_LINE_SEPARATION):
    """The scene measurement for one recording.

    `min_signal` None means take it from the scene (`auto_signal`): the same
    scene at different exposures needs different thresholds, and the recording
    knows what its own levels are.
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
    labelled = [o for o in found if 'lit' in o]
    lit_frames, patterns = [], []
    for observation in labelled:
        lit = np.frombuffer(buffer_of(recording, observation['lit']),
                            dtype=np.uint8).reshape(height, width)
        ambient = np.frombuffer(buffer_of(recording, observation['ambient']),
                                dtype=np.uint8).reshape(height, width)
        lit_frames.append(lit)
        patterns.append(pattern_difference(lit, ambient))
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
    merged, counts = aggregate(measured)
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
    return {
        # A string, not whatever the caller handed `load_recording`: this dict is
        # written to scene.json, and a Path is not JSON.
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
        'illumination': recording['manifest'].get('illumination') or {},
        'lines': merged,
    }


def _fit(xs, ys):
    """Least squares on two or more points, with the residuals it leaves."""
    if len(xs) < 2:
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


def fit_distance(results):
    """How each line's row moves with the distance the target was placed at.

    Triangulation says a plane at distance d lands at a row that is linear in
    1/d, so that is the fit tried first; the fit in d is reported alongside it
    because a scanner is only linear in 1/d over the range its geometry allows,
    and which of the two holds at the distances actually measured is the finding.
    """
    suspect = sorted(set(
        result['recording'] for result in results
        if result.get('distance_mm') is not None
        and (result.get('shape') or {}).get('blobs')
        and not (result.get('shape') or {}).get('line_like', True)))
    points = []
    for result in results:
        distance = result.get('distance_mm')
        if distance is None:
            continue
        for line in result.get('lines', []):
            points.append((distance, line['median_row'], line['center'],
                           result['recording']))
    if len(points) < 2:
        return {'lines': [], 'note': 'fewer than two measured points to fit',
                'not_line_like': suspect}
    groups = []
    for distance, row, center, source in points:
        for group in groups:
            if _same_line(group['center'], center):
                group['points'].append((distance, row, source))
                break
        else:
            groups.append({'center': center,
                           'points': [(distance, row, source)]})
    fitted = []
    for group in groups:
        pairs = sorted((d, r) for d, r, _s in group['points'])
        distances = [p[0] for p in pairs]
        rows = [p[1] for p in pairs]
        entry = {'center': group['center'], 'points': group['points'],
                 'distances': distances, 'rows': rows}
        if len(set(distances)) >= 2:
            entry['inverse_fit'] = _fit([1.0 / d for d in distances], rows)
            entry['direct_fit'] = _fit(distances, rows)
            entry['shift_per_mm'] = _sensitivity(pairs)
        fitted.append(entry)
    fitted.sort(key=lambda group: group['center'])
    return {'lines': fitted, 'not_line_like': suspect}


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
    if not fit.get('lines'):
        log('nothing to fit: %s' % fit.get('note', 'no lines matched'))
        return
    for index, group in enumerate(fit['lines']):
        log('line %d (center row %d): %d points'
            % (index, group['center'], len(group['points'])))
        for distance, row, source in sorted(group['points']):
            log('  %8.1f mm -> row %9.3f  (%s)' % (distance, row, source))
        for name in ('inverse_fit', 'direct_fit'):
            fitted = group.get(name)
            if not fitted:
                continue
            if name == 'inverse_fit':
                formula = 'row = %.4f + %.2f / d' % (fitted['intercept'],
                                                     fitted['slope'])
            else:
                formula = 'row = %.4f + %.6f * d' % (fitted['intercept'],
                                                     fitted['slope'])
            log('  %-11s %s  max residual %.3f rows'
                % (name, formula, fitted['max_residual']))
        for step in group.get('shift_per_mm', []):
            log('  %6.1f -> %6.1f mm: %+.3f rows (%+.5f rows/mm)'
                % (step['from_mm'], step['to_mm'], step['row_shift'],
                   step['rows_per_mm']))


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
    ap.add_argument('--write', action='store_true',
                    help='also write scene.json next to the recording')
    ap.add_argument('--fit', nargs='*', default=None, metavar='SCENE_JSON',
                    help='fit line row against distance across scene.json files '
                         'instead of measuring one recording')
    args = ap.parse_args()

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
        fit = fit_distance(results)
        if args.json:
            print(json.dumps(fit, indent=1))
        else:
            format_fit(fit)
        return 0 if fit.get('lines') else 2

    if not args.target:
        ap.error('a recording directory is needed unless --fit is used')
    try:
        recording = load_recording(args.target)
        result = analyze(recording, min_signal=args.min_signal,
                         min_prominence=args.min_prominence)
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
