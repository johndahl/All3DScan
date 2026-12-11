//! The band tracer: the Pika laser lines found, joined band to band, and
//! read sub-pixel per row, in Rust.
//!
//! This is the implementation of record for the tracer the live pipeline
//! will run: `tools/pika_scene.py` carries the prototype that established
//! the behaviour on the bench, and this module reproduces its *decisions*
//! - which peaks are lines, which band positions join into which track,
//! which rows are refused and why - while rebuilding the cost structure.
//! The prototype's profile is an artifact of numpy dispatch (the 11a
//! profile spent 46% of the summarize stage inside 553k per-row argmax
//! calls); the decisions themselves are a few passes over contiguous
//! rows. Under the language-of-record rule (progress.md, 2026-12-03)
//! the parity contract is what consumers read - same tracks, mid within
//! a fraction of a pixel, per-column rows within a hundredth - not the
//! prototype's intermediate representations.
//!
//! The algorithm, in the words the prototype earned on the bench:
//!
//! - Lines are found as *peaks* of a per-position profile, not as
//!   contiguous bands: on a cluttered scene the active rows run together
//!   and contiguity reports one band where seven lines run. A peak must
//!   stand `min_prominence` above the deeper of the two valleys on
//!   either side, which is what stops one wide line's two shoulders
//!   counting as two lines.
//! - Band by band, a position joins to the open track nearest *where
//!   that track's own drift says it should be*, so a slanted line stays
//!   one track and two crossing lines stay two.
//! - Each kept track is then read per row: a 3-point parabola-free
//!   weighted centroid near the predicted position, with rows refused
//!   (and the refusal counted) when the window is empty, ties with a
//!   rival peak, or sits on clipped pixels of the lit frame.
use crate::pika_tracer::{Gray, column_profile, line_axis, row_profile};

// The prototype's constants, carried because they are bench-tuned
// behaviour, not implementation detail: MIN_LINE_PROMINENCE and
// FOLLOW-style numbers were set against named bench scenes
// (flat-150mm reporting six lines instead of seven, and so on).
/// Lit pixels at or above this are clipped: "255 or more, unknown".
pub const SATURATED_AT: f64 = 250.0;
/// Default "a row carries signal" count for whole-frame line counting.
pub const MIN_COLUMNS_PER_ROW: f64 = 8.0;
/// How far a peak must stand above its deeper valley to be a line.
pub const MIN_LINE_PROMINENCE: f64 = 8.0;
/// Peaks closer than this are one line's shoulders.
pub const MIN_LINE_SEPARATION: usize = 4;
/// A valley walk stops after this many steps: the tallest thing in
/// that direction is its own valley.
pub const MAX_VALLEY_ROWS: usize = 64;
pub const MIN_LINE_WINDOW: isize = 2;
pub const MAX_LINE_WINDOW: isize = 12;
pub const DEFAULT_MIN_SIGNAL: f64 = 1.0;
/// How far along the lines one band covers.
pub const TRACE_BAND: usize = 32;
pub const TRACE_MAX_JUMP: f64 = 32.0;
pub const TRACE_MIN_SPAN: f64 = 0.5;
pub const TRACE_MIN_SEPARATION: usize = 4;
pub const TRACE_ROW_STEP: usize = 4;
/// Half-width of the per-row search around the predicted position.
pub const TRACE_SEARCH: isize = 6;
/// A second window peak this close in height to the first is a tie,
/// not a reading.
pub const TRACE_AMBIGUOUS_RATIO: f64 = 0.6;
/// A track this faint relative to the frame's brightest track is a
/// smudge, not a line. Measured on the bench: frame-edge artifacts peak
/// at 0.04-0.07x of the brightest line and genuine fan lines at >= 0.38x,
/// so 0.15 drops the artifacts with a wide margin either side. Mirrors
/// tools/pika_scene.py's TRACE_FAINT_FRACTION; the drop happens before
/// ids are handed out so the kept tracks stay contiguous.
pub const TRACE_FAINT_FRACTION: f64 = 0.15;
/// The axis decision's contrast margin (see `pika_tracer::line_axis`).
pub const AXIS_CONTRAST_MARGIN: f64 = 1.5;

/// How low the profile falls from `peak` before reaching higher ground,
/// walking toward taller values rather than stopping at the first rise:
/// a wide line whose top wiggles must not have its prominence measured
/// against its own top. Measured on the bench (flat-150mm-r2). Returns
/// the integer level the prototype's `int(lowest)` returns.
fn valley(profile: &[f64], peak: usize, direction: isize) -> f64 {
    let highest = profile[peak];
    let mut lowest = highest;
    let len = profile.len() as isize;
    let limit = if direction > 0 { len } else { -1 };
    let mut index = peak as isize + direction;
    let mut steps = 0usize;
    while index != limit {
        if profile[index as usize] > highest {
            break;
        }
        lowest = lowest.min(profile[index as usize]);
        index += direction;
        steps += 1;
        if steps >= MAX_VALLEY_ROWS {
            break;
        }
    }
    lowest.trunc()
}

/// Rows/positions where the profile peaks - one entry per projected line.
pub(crate) fn line_centers(
    profile: &[f64],
    min_score: f64,
    min_prominence: f64,
    min_separation: usize,
) -> Vec<usize> {
    let mut peaks: Vec<usize> = Vec::new();
    if profile.len() < 3 {
        return peaks;
    }
    for row in 1..profile.len() - 1 {
        if profile[row] < min_score {
            continue;
        }
        if profile[row] < profile[row - 1] || profile[row] <= profile[row + 1] {
            continue;
        }
        let prominence =
            profile[row].trunc() - valley(profile, row, -1).max(valley(profile, row, 1));
        if prominence < min_prominence {
            continue;
        }
        if let Some(&last) = peaks.last() {
            if row - last < min_separation {
                if profile[row] > profile[last] {
                    let slot = peaks.len() - 1;
                    peaks[slot] = row;
                }
                continue;
            }
        }
        peaks.push(row);
    }
    peaks
}

/// The rows searched around one center: never reaching into its neighbour.
fn line_window(centers: &[usize], index: usize) -> (isize, isize) {
    let mut gap: Option<isize> = None;
    if index > 0 {
        gap = Some(centers[index] as isize - centers[index - 1] as isize);
    }
    if index + 1 < centers.len() {
        let neighbour = centers[index + 1] as isize - centers[index] as isize;
        gap = Some(match gap {
            None => neighbour,
            Some(existing) => existing.min(neighbour),
        });
    }
    let center = centers[index] as isize;
    let half = match gap {
        None => MAX_LINE_WINDOW,
        Some(gap) => MIN_LINE_WINDOW.max(MAX_LINE_WINDOW.min(gap / 2)),
    };
    (center - half, center + half)
}

/// numpy's median: mean of the two middle values for an even count.
pub(crate) fn median_of(values: &[f64]) -> f64 {
    let mut sorted = values.to_vec();
    sorted.sort_by(|a, b| a.total_cmp(b));
    let n = sorted.len();
    if n == 0 {
        return f64::NAN;
    }
    if n % 2 == 1 {
        sorted[n / 2]
    } else {
        (sorted[n / 2 - 1] + sorted[n / 2]) / 2.0
    }
}

/// What `centroid_rows` returns: the columns that carry the line, their
/// centroid rows, and the columns dropped because the lit pixel at the
/// peak was clipped. A column with no peak above the signal is absent
/// (the line does not reach there); a clipped column is *counted* in
/// `saturated` - different statements about the scene, kept apart.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct CentroidRows {
    pub columns: Vec<usize>,
    pub rows: Vec<f64>,
    pub saturated: Vec<usize>,
}

/// Sub-pixel row of the pattern in each column inside one row window.
/// The centroid is the 3-point parabola through the peak and its two
/// row neighbours, worth having because the distances asked of this
/// tool move the line by fractions of a pixel.
///
/// Rebuilt against numpy's cost: the window argmax per column is one
/// pass down the window over contiguous rows (the prototype paid a
/// per-column `argmax` call), and only the wing reads scatter per
/// column afterwards.
pub fn centroid_rows(
    pattern: &Gray,
    lit: &Gray,
    window: (isize, isize),
    min_signal: f64,
    saturated_at: f64,
) -> CentroidRows {
    let mut out = CentroidRows::default();
    let first = window.0.max(0) as usize;
    let last = (window.1 + 1).max(0) as usize;
    let last = pattern.rows.min(last);
    if last <= first {
        return out;
    }
    let height = last - first;
    let mut best = vec![f64::NEG_INFINITY; pattern.cols];
    let mut peak_at = vec![0usize; pattern.cols];
    for row in first..last {
        let values = &pattern.values[row * pattern.cols..(row + 1) * pattern.cols];
        for (column, value) in values.iter().enumerate() {
            // `>` keeps the first maximum, which is numpy argmax's tie.
            if *value > best[column] {
                best[column] = *value;
                peak_at[column] = row - first;
            }
        }
    }
    for column in 0..pattern.cols {
        let value = best[column];
        if value <= min_signal {
            continue;
        }
        let peak = peak_at[column];
        if lit.at(first + peak, column) >= saturated_at {
            // A clipped peak is flat: the parabola through it is
            // whatever the clip left behind, not where the line is.
            out.saturated.push(column);
            continue;
        }
        if peak == 0 || peak == height - 1 {
            // No wing to fit through: the peak is a window edge, so the
            // line leaves the band and this column says nothing.
            continue;
        }
        let left = pattern.at(first + peak - 1, column);
        let right = pattern.at(first + peak + 1, column);
        let denominator = left - 2.0 * value + right;
        let mut offset = if denominator == 0.0 {
            0.0
        } else {
            0.5 * (left - right) / denominator
        };
        if !(-1.0..=1.0).contains(&offset) {
            offset = 0.0;
        }
        out.columns.push(column);
        out.rows.push(first as f64 + peak as f64 + offset);
    }
    out
}

/// Sub-pixel along-axis position in each across-axis index inside one
/// window: [`centroid_rows`] with the axes exchanged, for scenes whose
/// lines run along columns. Same order and same tie rule (a strict `>`
/// keeps the first maximum, which is numpy argmax's tie), so the
/// measurements are the transposed frame's measurements.
pub fn centroid_columns(
    pattern: &Gray,
    lit: &Gray,
    window: (isize, isize),
    min_signal: f64,
    saturated_at: f64,
) -> CentroidRows {
    let mut out = CentroidRows::default();
    let first = window.0.max(0) as usize;
    let last = (window.1 + 1).max(0) as usize;
    let last = pattern.cols.min(last);
    if last <= first {
        return out;
    }
    let height = last - first;
    let mut best = vec![f64::NEG_INFINITY; pattern.rows];
    let mut peak_at = vec![0usize; pattern.rows];
    // Row-major inside the window: each row is one contiguous slice, and
    // within a row the columns run ascending, so the first maximum per
    // row is the same one the transposed frame's argmax keeps. (The
    // column-at-a-time traversal read the frame strided and missed cache
    // on every pixel - measured 2026-12-07.)
    for row in 0..pattern.rows {
        let values = &pattern.values[row * pattern.cols..(row + 1) * pattern.cols];
        for column in first..last {
            let value = values[column];
            if value > best[row] {
                best[row] = value;
                peak_at[row] = column - first;
            }
        }
    }
    for row in 0..pattern.rows {
        let value = best[row];
        if value <= min_signal {
            continue;
        }
        let peak = peak_at[row];
        if lit.at(row, first + peak) >= saturated_at {
            // A clipped peak is flat: the parabola through it is
            // whatever the clip left behind, not where the line is.
            out.saturated.push(row);
            continue;
        }
        if peak == 0 || peak == height - 1 {
            // No wing to fit through: the peak is a window edge, so the
            // line leaves the band and this row says nothing.
            continue;
        }
        let left = pattern.at(row, first + peak - 1);
        let right = pattern.at(row, first + peak + 1);
        let denominator = left - 2.0 * value + right;
        let mut offset = if denominator == 0.0 {
            0.0
        } else {
            0.5 * (left - right) / denominator
        };
        if !(-1.0..=1.0).contains(&offset) {
            offset = 0.0;
        }
        out.columns.push(row);
        out.rows.push(first as f64 + peak as f64 + offset);
    }
    out
}

/// One line found in one observation: what the aggregation and the
/// summary read. Field-for-field the prototype's measurement dict.
#[derive(Clone, Debug, PartialEq)]
pub struct MeasuredLine {
    pub center: usize,
    pub window: (isize, isize),
    pub columns: usize,
    pub first_column: usize,
    pub last_column: usize,
    pub median_row: f64,
    pub min_row: f64,
    pub max_row: f64,
    /// (column, centroid row) for every column that carried the line.
    pub profile: Vec<(usize, f64)>,
    pub saturated_columns: usize,
    pub peak_signal: f64,
}

/// Every line in one already-subtracted observation.
pub fn measure_pattern(
    pattern: &Gray,
    lit: &Gray,
    min_signal: f64,
    saturated_at: f64,
    min_prominence: f64,
    min_separation: usize,
    along_columns: bool,
) -> Vec<MeasuredLine> {
    // `along_columns` profiles the axis the lines run along directly;
    // it replaced the caller's transpose-or-clone of every frame into
    // work orientation (32 full-frame copies a job, 13% of a
    // single-threaded job, perf 2026-12-07). The measurements are the
    // transposed frame's: same values, same order, same ties.
    let centers = line_centers(
        &(if along_columns {
            column_profile(pattern, min_signal)
        } else {
            row_profile(pattern, min_signal)
        }),
        MIN_COLUMNS_PER_ROW,
        min_prominence,
        min_separation,
    );
    let across_extent = if along_columns {
        pattern.cols
    } else {
        pattern.rows
    };
    let mut measured = Vec::new();
    for index in 0..centers.len() {
        let window = line_window(&centers, index);
        // Clamped here rather than inside the centroid: the peak signal
        // is read off the same window, and a center near 0 gives a
        // window whose lower half is off the frame.
        let window = (window.0.max(0), window.1.min(across_extent as isize - 1));
        let found = if along_columns {
            centroid_columns(pattern, lit, window, min_signal, saturated_at)
        } else {
            centroid_rows(pattern, lit, window, min_signal, saturated_at)
        };
        if found.rows.is_empty() {
            continue;
        }
        let first = window.0.max(0) as usize;
        let last = window.1.min(across_extent as isize - 1) as usize;
        let mut peak_signal = f64::NEG_INFINITY;
        if along_columns {
            for row in 0..pattern.rows {
                let values = &pattern.values[row * pattern.cols..(row + 1) * pattern.cols];
                for value in &values[first..=last] {
                    if *value > peak_signal {
                        peak_signal = *value;
                    }
                }
            }
        } else {
            for row in first..=last {
                for value in &pattern.values[row * pattern.cols..(row + 1) * pattern.cols] {
                    if *value > peak_signal {
                        peak_signal = *value;
                    }
                }
            }
        }
        measured.push(MeasuredLine {
            center: centers[index],
            window,
            columns: found.columns.len(),
            first_column: found.columns[0],
            last_column: *found.columns.last().unwrap(),
            median_row: median_of(&found.rows),
            min_row: found.rows.iter().copied().fold(f64::INFINITY, f64::min),
            max_row: found.rows.iter().copied().fold(f64::NEG_INFINITY, f64::max),
            profile: found
                .columns
                .iter()
                .zip(found.rows.iter())
                .map(|(&column, &row)| (column, row))
                .collect(),
            saturated_columns: found.saturated.len(),
            peak_signal: peak_signal.trunc(),
        });
    }
    measured
}

/// Where the line crossing `row` sits, near `predict`. Returns
/// (position, level, ambiguous, clipped): `ambiguous` says the window
/// held a second peak nearly as tall as the first - a tie between two
/// lines, not a reading of either; `clipped` says the window was
/// refused because the lit pixels behind the centroid are at the top
/// of what the sensor can record. The position is a centroid, not an
/// argmax: a distance fit asks about movements of a fraction of a
/// column.
pub(crate) fn row_position(
    row: &[f64],
    predict: f64,
    min_signal: f64,
    search: isize,
    ratio: f64,
    lit: Option<&[f64]>,
    saturated_at: f64,
) -> (Option<f64>, f64, bool, bool) {
    // Python's round() is half-to-even, and the search window this
    // centres moves a row's whole refusal class; match the mode.
    let centre = predict.round_ties_even();
    let low = (centre - search as f64).max(0.0) as usize;
    let high = (centre + search as f64 + 1.0)
        .max(0.0)
        .min(row.len() as f64) as usize;
    if high <= low {
        return (None, 0.0, false, false);
    }
    let window = &row[low..high];
    let mut peak = 0usize;
    for index in 1..window.len() {
        if window[index] > window[peak] {
            peak = index;
        }
    }
    let level = window[peak];
    if level < min_signal {
        return (None, level, false, false);
    }
    let first = peak.saturating_sub(2);
    let last = window.len().min(peak + 3);
    if let Some(lit_row) = lit {
        // Only the pixels the centroid is actually built from: a
        // neighbour line clipping further away is a rival, not a
        // clipped reading, and the rival test below is the one that
        // names it.
        let mut clipped_max = f64::NEG_INFINITY;
        for index in (low + first)..(low + last) {
            if lit_row[index] > clipped_max {
                clipped_max = lit_row[index];
            }
        }
        if clipped_max >= saturated_at {
            return (None, level, false, true);
        }
    }
    let mut rival = f64::NEG_INFINITY;
    for index in 0..window.len() {
        if index >= first && index < peak + 3 {
            continue;
        }
        if window[index] > rival {
            rival = window[index];
        }
    }
    if rival >= ratio * level {
        return (None, level, true, false);
    }
    let mut total = 0.0;
    let mut weighted = 0.0;
    for index in first..last {
        let weight = (window[index] - min_signal).max(0.0);
        total += weight;
        weighted += weight * index as f64;
    }
    if total <= 0.0 {
        return (Some((low + peak) as f64), level, false, false);
    }
    (Some(low as f64 + weighted / total), level, false, false)
}

/// How many positions around `across` the line stays above half its
/// height, measured on one row of the frame: a band's maximum smears a
/// drifting line over every column it crossed, and calling the smear
/// the width would report the drift as thickness.
fn thickness(row: &[f64], across: f64, min_signal: f64) -> f64 {
    let center = across.round_ties_even();
    let low = (center - 3.0).max(0.0) as usize;
    let high = (center + 4.0).max(0.0).min(row.len() as f64) as usize;
    if high <= low {
        return 0.0;
    }
    let mut offset = low;
    for index in low..high {
        if row[index] > row[offset] {
            offset = index;
        }
    }
    let half = (min_signal + 1.0).max(row[offset] / 2.0);
    let mut reach = 1usize;
    let mut index = offset as isize - 1;
    while index >= 0 && row[index as usize] >= half {
        reach += 1;
        index -= 1;
    }
    index = offset as isize + 1;
    while index < row.len() as isize && row[index as usize] >= half {
        reach += 1;
        index += 1;
    }
    reach as f64
}

/// The value of a piecewise-linear (along, across) series at `at`,
/// clamped outside the ends: beyond them the line was not seen.
fn interpolate(pairs: &[(f64, f64)], at: f64) -> f64 {
    if pairs.is_empty() {
        return 0.0;
    }
    if at <= pairs[0].0 {
        return pairs[0].1;
    }
    if at >= pairs[pairs.len() - 1].0 {
        return pairs[pairs.len() - 1].1;
    }
    for pair in pairs.windows(2) {
        let (x0, y0) = pair[0];
        let (x1, y1) = pair[1];
        if x0 <= at && at <= x1 {
            if x1 == x0 {
                return y1;
            }
            return y0 + (y1 - y0) * (at - x0) / (x1 - x0);
        }
    }
    pairs[pairs.len() - 1].1
}

/// (slope, max residual) of a track's positions against its along-run;
/// (0, 0) when there is nothing to fit or a position is not finite -
/// a nan would poison the slope and every distance read off it.
fn straightness(samples: &[(f64, f64)]) -> (f64, f64) {
    if samples.len() < 2 {
        return (0.0, 0.0);
    }
    if samples
        .iter()
        .any(|(x, y)| !x.is_finite() || !y.is_finite())
    {
        return (0.0, 0.0);
    }
    let n = samples.len() as f64;
    let mean_x = samples.iter().map(|(x, _)| *x).sum::<f64>() / n;
    let mean_y = samples.iter().map(|(_, y)| *y).sum::<f64>() / n;
    let denominator: f64 = samples.iter().map(|(x, _)| (x - mean_x).powi(2)).sum();
    if denominator == 0.0 {
        return (0.0, 0.0);
    }
    let slope: f64 = samples
        .iter()
        .map(|(x, y)| (x - mean_x) * (y - mean_y))
        .sum::<f64>()
        / denominator;
    let intercept = mean_y - slope * mean_x;
    let residual = samples
        .iter()
        .map(|(x, y)| (y - (slope * x + intercept)).abs())
        .fold(0.0, f64::max);
    (slope, residual)
}

/// Where a track's line should sit at `middle`, following its own
/// drift. Joining to the last position alone needs a jump wider than
/// the gap between neighbouring lines, and a slanted line is then lost
/// between bands and never reaches the span floor.
fn predict_across(points: &[(f64, f64)], middle: f64) -> f64 {
    let (last_along, last_across) = points[points.len() - 1];
    if points.len() < 2 {
        return last_across;
    }
    let (prev_along, prev_across) = points[points.len() - 2];
    if prev_along == last_along {
        return last_across;
    }
    let slope = (last_across - prev_across) / (last_along - prev_along);
    last_across + slope * (middle - last_along)
}

/// A traced line: the same fields the summary, the identity decoder and
/// the depth fit read off the prototype's track dicts.
#[derive(Clone, Debug, PartialEq)]
pub struct LineTrack {
    /// Band-level (along, across) positions, sorted along.
    pub points: Vec<(f64, f64)>,
    /// The refined per-row positions; the prototype's `rows`.
    pub rows: Vec<(f64, f64)>,
    pub row_step: usize,
    /// Run length as a fraction of the frame's along-extent.
    pub span: f64,
    /// Median line width across itself, in pixels.
    pub width: f64,
    /// The line's across value at the middle of its run.
    pub mid: f64,
    pub mid_along: f64,
    /// How far the line moves across its run.
    pub drift: f64,
    /// That drift per row.
    pub slope: f64,
    /// How far the run departs from straight.
    pub residual: f64,
    pub peak: f64,
    /// Rows refused for want of signal, for a rival peak, for clipping.
    pub weak: usize,
    pub ambiguous: usize,
    pub clipped: usize,
    /// Rank by mid, not position: the position is what a distance fit
    /// expects to move, so identity across runs comes from elsewhere.
    pub id: usize,
}

struct RawTrack {
    points: Vec<(f64, f64)>,
    missed: usize,
}

/// Follow each line along the frame, band by band, then row by row.
///
/// `band` is how far along the line one band covers; None sizes it off
/// the frame. `lit` is the lit frame the difference came from, in the
/// same orientation as `values`, and is what lets a row whose centroid
/// pixels are clipped be refused instead of read: a clipped peak
/// survives the subtraction as a tall number, and the centroid of a
/// profile with its top flattened is pulled away from the side that
/// clipped.
///
/// The point of banding is that a drifting line stays one thing and two
/// crossing lines stay two: within a band, peaks; between bands, join
/// to the open track nearest where that track's own drift predicts, and
/// a position within one jump of a followed line is that line's second
/// shoulder, not a new line.
#[allow(clippy::too_many_arguments)]
pub fn trace_lines(
    values: &Gray,
    min_signal: f64,
    band: Option<usize>,
    max_jump: f64,
    min_span: f64,
    axis: Option<&str>,
    row_step: usize,
    lit: Option<&Gray>,
    saturated_at: f64,
) -> (Vec<LineTrack>, String) {
    let axis = axis
        .map(|a| a.to_string())
        .unwrap_or_else(|| line_axis(values, min_signal, AXIS_CONTRAST_MARGIN));
    // In `work` the lines always run along it: `along` is a row of work,
    // `across` is a position within that row. A vertical-axis frame needs
    // no copy at all; the horizontal case transposes once into a local
    // that outlives the borrows below.
    let work_owned;
    let work: &Gray = if axis == "vertical" {
        values
    } else {
        work_owned = values.transposed();
        &work_owned
    };
    let lit_work_owned;
    let lit_work: Option<&Gray> = match lit {
        None => None,
        Some(frame) => {
            debug_assert_eq!(
                (frame.rows, frame.cols),
                (values.rows, values.cols),
                "the lit frame and the frame being traced must be the same shape"
            );
            if axis == "vertical" {
                Some(frame)
            } else {
                lit_work_owned = frame.transposed();
                Some(&lit_work_owned)
            }
        }
    };
    let extent = work.rows;
    let band = band.unwrap_or_else(|| TRACE_BAND.min(extent / 4).max(4));

    let mut tracks: Vec<RawTrack> = Vec::new();
    let mut start = 0usize;
    while start < extent {
        let stop = extent.min(start + band);
        // The strongest level each position reaches anywhere inside the
        // band, in light levels rather than as a count of columns: a
        // line that drifts inside the band still shows at its own
        // height. Contiguous pass down the band - what the prototype
        // paid a numpy max call per band, this pays in cache.
        let mut profile = vec![0.0; work.cols];
        for row in start..stop {
            let values_row = &work.values[row * work.cols..(row + 1) * work.cols];
            for (column, value) in values_row.iter().enumerate() {
                if *value > profile[column] {
                    profile[column] = *value;
                }
            }
        }
        let found = line_centers(&profile, min_signal, min_signal, TRACE_MIN_SEPARATION);
        let middle = ((start + stop - 1) / 2) as f64;

        let open: Vec<usize> = (0..tracks.len())
            .filter(|&index| tracks[index].missed <= 2)
            .collect();
        let predicted: Vec<f64> = open
            .iter()
            .map(|&index| predict_across(&tracks[index].points, middle))
            .collect();
        let mut pairs: Vec<(f64, usize, usize)> = Vec::new();
        for (track_slot, &track_index) in open.iter().enumerate() {
            let _ = track_index;
            for (slot, &position) in found.iter().enumerate() {
                let distance = (position as f64 - predicted[track_slot]).abs();
                if distance <= max_jump {
                    pairs.push((distance, track_slot, slot));
                }
            }
        }
        pairs.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)).then(a.2.cmp(&b.2)));
        let mut taken_tracks = vec![false; open.len()];
        let mut taken_slots = vec![false; found.len()];
        for (_, track_slot, slot) in &pairs {
            if taken_tracks[*track_slot] || taken_slots[*slot] {
                continue;
            }
            taken_tracks[*track_slot] = true;
            taken_slots[*slot] = true;
            tracks[open[*track_slot]]
                .points
                .push((middle, found[*slot] as f64));
            tracks[open[*track_slot]].missed = 0;
        }
        for (slot, &position) in found.iter().enumerate() {
            if taken_slots[slot] {
                continue;
            }
            // A position within one jump of a line already being
            // followed is that line's second shoulder. Starting a
            // track here splits one line in two - measured on the
            // bench: flat-150mm reporting six lines where its repeat
            // reported seven.
            if predicted
                .iter()
                .any(|&prediction| (position as f64 - prediction).abs() <= max_jump)
            {
                continue;
            }
            tracks.push(RawTrack {
                points: vec![(middle, position as f64)],
                missed: 0,
            });
        }
        for (track_slot, &track_index) in open.iter().enumerate() {
            if !taken_tracks[track_slot] {
                tracks[track_index].missed += 1;
            }
        }
        start = stop;
    }

    let finished = finish_tracks(
        &work,
        &tracks,
        min_signal,
        band,
        min_span,
        row_step,
        extent,
        lit_work,
        saturated_at,
    );
    (finished, axis)
}

#[allow(clippy::too_many_arguments)]
fn finish_tracks(
    work: &Gray,
    tracks: &[RawTrack],
    min_signal: f64,
    band: usize,
    min_span: f64,
    row_step: usize,
    extent: usize,
    lit: Option<&Gray>,
    saturated_at: f64,
) -> Vec<LineTrack> {
    // A track has to appear in at least min_span of the bands to be a
    // line at all: one bright streak in a single band is a smudge.
    let needed = (min_span * (((extent + band - 1) / band) as f64))
        .round()
        .max(0.0) as usize;
    let needed = needed.max(2);
    let step = row_step.max(1);
    let mut kept: Vec<LineTrack> = Vec::new();
    for track in tracks {
        if track.points.len() < needed {
            continue;
        }
        let mut points = track.points.clone();
        points.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)));
        let first = points[0].0 as isize - (band / 2) as isize;
        let last = points[points.len() - 1].0 as isize + (band / 2) as isize;
        let start = first.max(0);
        let stop = (last + 1).min(work.rows as isize);
        let mut refined: Vec<(f64, f64)> = Vec::new();
        let mut weak = 0usize;
        let mut ambiguous = 0usize;
        let mut clipped = 0usize;
        let mut along = start;
        while along < stop {
            let index = along as usize;
            let row = &work.values[index * work.cols..(index + 1) * work.cols];
            let lit_row =
                lit.map(|frame| &frame.values[index * frame.cols..(index + 1) * frame.cols]);
            let (position, _level, tied, cut) = row_position(
                row,
                interpolate(&points, along as f64),
                min_signal,
                TRACE_SEARCH,
                TRACE_AMBIGUOUS_RATIO,
                lit_row,
                saturated_at,
            );
            match position {
                Some(position) => refined.push((along as f64, position)),
                None => {
                    if tied {
                        ambiguous += 1;
                    } else if cut {
                        clipped += 1;
                    } else {
                        weak += 1;
                    }
                }
            }
            along += step as isize;
        }
        // A track whose every row was refused is not a line that moved:
        // it is a band peak with nothing holding it up. It stays in the
        // count with its refusals named.
        let samples: &[(f64, f64)] = if refined.is_empty() {
            &points
        } else {
            &refined
        };
        let min_along = samples
            .iter()
            .map(|(x, _)| *x)
            .fold(f64::INFINITY, f64::min);
        let max_along = samples
            .iter()
            .map(|(x, _)| *x)
            .fold(f64::NEG_INFINITY, f64::max);
        let mid_along = (min_along + max_along) / 2.0;
        let levels: Vec<f64> = samples
            .iter()
            .map(|(along, across)| {
                let column =
                    (across.round_ties_even() as isize).clamp(0, work.cols as isize - 1) as usize;
                work.at(*along as usize, column)
            })
            .collect();
        let widths: Vec<f64> = samples
            .iter()
            .map(|(along, across)| {
                let row =
                    &work.values[*along as usize * work.cols..(*along as usize + 1) * work.cols];
                thickness(row, *across, min_signal)
            })
            .collect();
        let (slope, residual) = straightness(samples);
        let mid = interpolate(samples, mid_along);
        let (drift_min, drift_max) = samples
            .iter()
            .fold((f64::INFINITY, f64::NEG_INFINITY), |acc, &(_, y)| {
                (acc.0.min(y), acc.1.max(y))
            });
        kept.push(LineTrack {
            points,
            rows: refined,
            row_step: step,
            span: (max_along - min_along + step as f64) / extent as f64,
            width: median_of(&widths),
            mid,
            mid_along,
            drift: drift_max - drift_min,
            slope,
            residual,
            peak: levels.iter().copied().fold(0.0, f64::max),
            weak,
            ambiguous,
            clipped,
            id: 0,
        });
    }
    // Drop the faint smudges before ids are assigned, so the kept tracks
    // stay contiguous and line up with the calibration's line-0..line-n.
    if !kept.is_empty() {
        let strongest = kept.iter().map(|track| track.peak).fold(0.0, f64::max);
        if strongest > 0.0 {
            let floor = TRACE_FAINT_FRACTION * strongest;
            kept.retain(|track| track.peak >= floor);
        }
    }
    kept.sort_by(|a, b| a.mid.total_cmp(&b.mid));
    for (number, track) in kept.iter_mut().enumerate() {
        track.id = number;
    }
    kept
}

#[cfg(test)]
mod tests {
    use super::*;

    fn synthetic(rows: usize, cols: usize) -> Gray {
        Gray::new(rows, cols, vec![0.0; rows * cols])
    }

    /// A line drawn as columns of a peaked cross-section, so its
    /// profile has a summit for the finder to find.
    fn draw_vertical_line(image: &mut Gray, column: isize, strength: f64) {
        for row in 0..image.rows {
            for offset in -1..=1isize {
                let column = column + offset;
                if column < 0 || column >= image.cols as isize {
                    continue;
                }
                let value = if offset == 0 {
                    strength
                } else {
                    strength * 0.75
                };
                image.values[row * image.cols + column as usize] = value;
            }
        }
    }

    #[test]
    fn four_straight_lines_are_four_tracks_in_mid_order() {
        let mut image = synthetic(120, 80);
        for column in [12isize, 32, 52, 72] {
            draw_vertical_line(&mut image, column, 60.0);
        }
        let (tracks, axis) = trace_lines(
            &image,
            1.0,
            None,
            32.0,
            0.5,
            Some("vertical"),
            4,
            None,
            SATURATED_AT,
        );
        assert_eq!(tracks.len(), 4, "{} tracks", tracks.len());
        assert_eq!(axis, "vertical");
        for (index, &expected) in [12.0, 32.0, 52.0, 72.0].iter().enumerate() {
            assert_eq!(tracks[index].id, index);
            assert!(
                (tracks[index].mid - expected).abs() < 0.5,
                "track {} mid {}",
                index,
                tracks[index].mid
            );
            assert!(
                tracks[index].span > 0.9,
                "track {} span {}",
                index,
                tracks[index].span
            );
        }
    }

    #[test]
    fn a_faint_track_is_dropped_and_the_ids_close_up() {
        // The frame-edge artifact case: a smudge a fraction of the
        // brightest line's height is not a line on the grid. It is
        // dropped, and the kept tracks re-rank contiguously so they
        // still line up with the calibration's line-0..line-n. The
        // smudge here peaks at 5.0 against 60.0 lines - 0.08x, under the
        // 0.15x floor - but well above min_signal, so it is traced and
        // then dropped rather than never found.
        let mut image = synthetic(120, 80);
        for column in [12isize, 32, 52] {
            draw_vertical_line(&mut image, column, 60.0);
        }
        draw_vertical_line(&mut image, 72, 5.0);
        let (tracks, _axis) = trace_lines(
            &image,
            1.0,
            None,
            32.0,
            0.5,
            Some("vertical"),
            4,
            None,
            SATURATED_AT,
        );
        assert_eq!(tracks.len(), 3, "{} tracks", tracks.len());
        for (index, &expected) in [12.0, 32.0, 52.0].iter().enumerate() {
            assert_eq!(tracks[index].id, index);
            assert!(
                (tracks[index].mid - expected).abs() < 0.5,
                "track {} mid {}",
                index,
                tracks[index].mid
            );
        }
    }

    #[test]
    fn a_slanted_line_stays_one_track() {
        // The case the drift prediction exists for: a slanted line
        // moves several columns between one band and the next, and
        // joining to the last column alone loses it between bands and
        // never reaches the span floor. (The slope is gentle and the
        // line stays off the frame edge: a profile plateau that runs
        // to the frame's own edge has no valley beside it, and the
        // peak finder - in both implementations, by design - declines
        // to call the frame edge a line.)
        let mut image = synthetic(120, 80);
        for row in 0..120isize {
            let column = 20 + row / 4;
            for offset in -1..=1isize {
                let column = column + offset;
                if column >= 0 && column < image.cols as isize {
                    let value = if offset == 0 { 60.0 } else { 45.0 };
                    image.values[row as usize * image.cols + column as usize] = value;
                }
            }
        }
        let (tracks, _axis) = trace_lines(
            &image,
            1.0,
            None,
            32.0,
            0.5,
            Some("vertical"),
            4,
            None,
            SATURATED_AT,
        );
        assert_eq!(tracks.len(), 1, "{} tracks", tracks.len());
        assert_eq!(
            tracks[0].points.len(),
            4,
            "joined bands {}",
            tracks[0].points.len()
        );
        assert!(tracks[0].span > 0.75, "span {}", tracks[0].span);
        assert!(
            (tracks[0].drift - 22.5).abs() < 6.0,
            "drift {}",
            tracks[0].drift
        );
        assert!(
            (tracks[0].slope - 0.25).abs() < 0.1,
            "slope {}",
            tracks[0].slope
        );
    }

    #[test]
    fn two_lines_that_cross_stay_two_tracks() {
        let mut image = synthetic(120, 80);
        for row in 0..120isize {
            for column in [20 + row / 3, 60 - row / 3] {
                for offset in -1..=1isize {
                    let column = column + offset;
                    if column >= 0 && column < image.cols as isize {
                        let value = if offset == 0 { 60.0 } else { 45.0 };
                        image.values[row as usize * image.cols + column as usize] = value;
                    }
                }
            }
        }
        let (tracks, _axis) = trace_lines(
            &image,
            1.0,
            None,
            32.0,
            0.5,
            Some("vertical"),
            4,
            None,
            SATURATED_AT,
        );
        assert_eq!(tracks.len(), 2, "{} tracks", tracks.len());
        for track in &tracks {
            assert!(track.span > 0.9, "span {}", track.span);
        }
    }

    #[test]
    fn centroid_rows_reads_the_parabola_and_names_the_refusals() {
        let mut pattern = synthetic(5, 4);
        // Column 0: a clean summit at row 2, asymmetric wings so the
        // parabola is not at the peak row.
        pattern.values[1 * 4] = 4.0;
        pattern.values[2 * 4] = 9.0;
        pattern.values[3 * 4] = 6.0;
        // Column 1: below the signal everywhere.
        // Column 2: a summit whose lit pixel is clipped.
        pattern.values[1 * 4 + 2] = 4.0;
        pattern.values[2 * 4 + 2] = 9.0;
        pattern.values[3 * 4 + 2] = 6.0;
        // Column 3: the summit at the window's edge: no wing to fit.
        pattern.values[0 * 4 + 3] = 9.0;
        pattern.values[1 * 4 + 3] = 6.0;
        let mut lit = synthetic(5, 4);
        for value in lit.values.iter_mut() {
            *value = 30.0;
        }
        lit.values[2 * 4 + 2] = 250.0;
        let found = centroid_rows(&pattern, &lit, (0, 4), 1.0, SATURATED_AT);
        assert_eq!(found.columns, vec![0]);
        // offset = 0.5 * (4 - 6) / (4 - 18 + 6) = 0.5 * -2 / -8 = 0.125
        assert!(
            (found.rows[0] - 2.125).abs() < 1e-12,
            "row {}",
            found.rows[0]
        );
        assert_eq!(found.saturated, vec![2]);
    }

    #[test]
    fn a_clipped_row_is_refused_and_counted_as_clipped() {
        let mut pattern = synthetic(120, 80);
        draw_vertical_line(&mut pattern, 40, 60.0);
        let mut lit = synthetic(120, 80);
        for row in 0..lit.rows {
            for column in 0..lit.cols {
                lit.values[row * lit.cols + column] = 30.0;
            }
        }
        // Clip the lit frame over the whole top third of the line.
        for row in 0..40 {
            for column in 37..44 {
                lit.values[row * lit.cols + column] = 252.0;
            }
        }
        let clean = trace_lines(
            &pattern,
            1.0,
            None,
            32.0,
            0.5,
            Some("vertical"),
            4,
            None,
            SATURATED_AT,
        );
        let guarded = trace_lines(
            &pattern,
            1.0,
            None,
            32.0,
            0.5,
            Some("vertical"),
            4,
            Some(&lit),
            SATURATED_AT,
        );
        assert_eq!(clean.0.len(), 1);
        assert_eq!(guarded.0.len(), 1);
        assert_eq!(clean.0[0].clipped, 0);
        assert!(guarded.0[0].clipped > 0, "the clip guard fired nowhere");
        // The guard removes rows, it does not invent them.
        assert!(guarded.0[0].rows.len() < clean.0[0].rows.len());
    }

    #[test]
    fn the_column_measurement_is_the_transposed_row_measurement() {
        // measure_pattern grew an axis flag so its caller no longer has
        // to transpose every frame into work orientation; the flag's
        // measurement has to be the transposed frame's, field for field,
        // on a frame whose lines run along columns.
        let (rows, cols) = (64, 96);
        let values: Vec<f64> = (0..rows * cols)
            .map(|i| {
                let c = i % cols;
                let mut v = 0.0;
                for k in 0..7 {
                    let d = (c as f64 - (8.0 + 12.0 * k as f64)).abs();
                    if d < 2.5 {
                        v = (2.5 - d) * 40.0;
                    }
                }
                v
            })
            .collect();
        let pattern = Gray::new(rows, cols, values);
        let lit = Gray::new(rows, cols, vec![200.0; rows * cols]);
        let by_column = measure_pattern(
            &pattern,
            &lit,
            1.0,
            SATURATED_AT,
            MIN_LINE_PROMINENCE,
            MIN_LINE_SEPARATION,
            true,
        );
        let pt = pattern.transposed();
        let lt = lit.transposed();
        let by_row = measure_pattern(
            &pt,
            &lt,
            1.0,
            SATURATED_AT,
            MIN_LINE_PROMINENCE,
            MIN_LINE_SEPARATION,
            false,
        );
        assert!(!by_column.is_empty(), "the vertical lines must measure");
        assert_eq!(by_column, by_row);
    }

    #[test]
    fn measure_pattern_reports_every_line_with_its_window() {
        // measure_pattern works in the orientation the row-profiling
        // finder needs: lines running across it, one row profile per
        // frame. (summarize_patterns transposes first for a vertical
        // scene; the test feeds the already-oriented geometry.)
        let mut pattern = synthetic(120, 80);
        for row in [20usize, 60] {
            for column in 10..70 {
                pattern.values[row * 80 + column] = 60.0;
            }
        }
        let lit = {
            let mut frame = synthetic(120, 80);
            for value in frame.values.iter_mut() {
                *value = 30.0;
            }
            frame
        };
        let lines = measure_pattern(
            &pattern,
            &lit,
            1.0,
            SATURATED_AT,
            MIN_LINE_PROMINENCE,
            MIN_LINE_SEPARATION,
            false,
        );
        assert_eq!(lines.len(), 2);
        assert_eq!(lines[0].center, 20);
        assert_eq!(lines[1].center, 60);
        assert_eq!(lines[0].first_column, 10);
        assert_eq!(lines[0].last_column, 69);
        assert_eq!(lines[0].columns, 60);
        assert_eq!(lines[0].peak_signal, 60.0);
        assert_eq!(lines[0].median_row, 20.0);
        assert_eq!(lines[0].profile.len(), 60);
        assert_eq!(lines[0].profile[0], (10, 20.0));
    }
}
