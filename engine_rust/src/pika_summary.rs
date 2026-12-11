//! The summarize phase, whole: observations of a scene in, the scene's
//! measurement out, in one call.
//!
//! This is the phase between raw lit/ambient periods and everything a
//! reconstruction reads - the scene's own signal threshold, the axis its
//! lines run on, every line of every observation merged across
//! observations, the lines followed along their own length, the shape of
//! the profile that says whether "how many lines" is a fact about the
//! scene or about the threshold. `tools/pika_scene.py`'s
//! `summarize_patterns` is the prototype that established what each of
//! those numbers means on the bench; this module is the implementation
//! of record, and it exists as ONE entry point because the pipeline
//! must stay straight (CLAUDE.md, 2026-12-03): a phase runs end to end
//! in one language, so the scene is measured by a single call in and a
//! single struct out, never by a Python loop calling Rust per stage.
//!
//! The decisions reproduced here, in the order the prototype settled
//! them on the bench:
//!
//! - The signal threshold is the scene's own: the 99th percentile of the
//!   differences, clipped pixels out, times a fixed fraction. A fixed
//!   threshold cannot serve a scene whose illumination moves (measured:
//!   the same desk at exposure 200 and 3000 differs by 20x in pattern
//!   level while its median stays near zero).
//! - The axis is decided once, on the mean pattern, by profile contrast
//!   - not by peak count, because profiled along the wrong axis a peak
//!   count reports the profile's own texture (the 192=0 scene: 107
//!   "lines" where seven run).
//! - Lines merge across observations by center closeness, closest pair
//!   first, each line and track used once - by index, a period losing
//!   one line shifts every later line's identity and two lines five
//!   rows apart pool into one number that is neither line's.
//! - The threshold the scene does not settle by itself is reported as a
//!   sweep, so a count that holds across the range is visible as one.
use crate::pika_lines::{
    DEFAULT_MIN_SIGNAL, MIN_COLUMNS_PER_ROW, MIN_LINE_SEPARATION, MeasuredLine,
    TRACE_AMBIGUOUS_RATIO, TRACE_MAX_JUMP, TRACE_MIN_SPAN, TRACE_ROW_STEP, TRACE_SEARCH,
    line_centers, measure_pattern, median_of, row_position, trace_lines,
};
use rayon::prelude::*;

use crate::pika_tracer::{CurveTrack, Gray, column_profile, line_axis, row_profile, trace_curves};

/// The threshold is this times the scene's 99th percentile. Chosen on
/// the bench: high enough to ignore the flood, low enough to keep the
/// projected lines.
pub const SIGNAL_OVER_P99: f64 = 0.5;
/// The multiples of the scene's level the threshold is reported at.
pub const PROFILE_SWEEP: [f64; 4] = [0.25, 0.5, 1.0, 2.0];
/// A connected piece below this area is not pattern, it is dust.
pub const MIN_BLOB_AREA: usize = 10;
/// How close two observations' line centers must be to be the same
/// line. Wider than MIN_LINE_SEPARATION on purpose is the danger this
/// is guarded against, which is why assignment takes closest first.
pub const LINE_MATCH_ROWS: f64 = 6.0;
/// A line's bounding span, as a fraction of the frame it runs along,
/// below which the "line" is a blob.
pub const MIN_LINE_SPAN_FRACTION: f64 = 0.25;
/// A blob's major over minor axis ratio below which the scene is a
/// field of blobs, not separated lines, however many peaks it has.
pub const MIN_LINE_ELONGATION: f64 = 3.0;

/// numpy's `np.percentile(x, q)` with the default linear method, on a
/// sorted slice.
fn percentile_linear(sorted: &[f64], q: f64) -> f64 {
    if sorted.is_empty() {
        return f64::NAN;
    }
    let rank = q / 100.0 * (sorted.len() as f64 - 1.0);
    let lower = rank.floor() as usize;
    let upper = rank.ceil() as usize;
    if lower == upper {
        sorted[lower]
    } else {
        sorted[lower] + (sorted[upper] - sorted[lower]) * (rank - lower as f64)
    }
}

/// The scene's own pattern level: its 99th percentile, clipped pixels
/// out. A column whose lit buffer is at the clip contributes a
/// difference of 230 no matter how dim the scene is, so including them
/// sets the level from the clip rather than from the scene.
pub fn signal_level(patterns: &[Gray], lit_frames: &[Gray], saturated_at: f64) -> Option<f64> {
    // One observation's level is independent of the others, so the
    // collection and selection run on every core (measured 2026-12-07:
    // this loop, with the transpose and the measure, was most of a live
    // job). The levels keep observation order and the mean sums them in
    // that order, so the number is bit-for-bit the sequential one.
    let levels: Vec<f64> = patterns
        .par_iter()
        .enumerate()
        .filter_map(|(index, pattern)| {
            let lit = lit_frames.get(index);
            // A live pattern is the difference of two 8-bit buffers, so
            // every value is an integer in [-255, 255] and the level is a
            // 511-bin histogram instead of a million floats gathered into
            // a Vec per observation (measured 2026-12-07: that Vec and
            // its selection were a third of the live job). Anything not
            // an integer in range - a control mean subtracted off, say -
            // falls through to the selection path, exact for any values.
            // The selection is by two partial selections, not a full sort:
            // the sort was over a million floats per observation and was
            // the second hottest thing in a live reconstruction (measured
            // 2026-12-07, 17% of samples across its two recursive halves).
            let mut counts = [0u64; 511];
            let mut total = 0u64;
            let mut integral = true;
            for (at, value) in pattern.values.iter().enumerate() {
                if *value >= saturated_at {
                    continue;
                }
                if lit.is_some_and(|frame| frame.values[at] >= saturated_at) {
                    continue;
                }
                if value.fract() != 0.0 || *value < -255.0 || *value > 255.0 {
                    integral = false;
                    break;
                }
                counts[(*value as i64 + 255) as usize] += 1;
                total += 1;
            }
            if integral && total > 0 {
                let rank = 99.0 / 100.0 * (total as f64 - 1.0);
                let lower = rank.floor() as u64;
                let upper = rank.ceil() as u64;
                let mut acc = 0u64;
                let mut lo = f64::NAN;
                let mut hi = f64::NAN;
                for (bin, count) in counts.iter().enumerate() {
                    if *count == 0 {
                        continue;
                    }
                    let start = acc;
                    acc += count;
                    if lo.is_nan() && start <= lower && lower < acc {
                        lo = bin as f64 - 255.0;
                    }
                    if hi.is_nan() && start <= upper && upper < acc {
                        hi = bin as f64 - 255.0;
                    }
                    if !lo.is_nan() && !hi.is_nan() {
                        break;
                    }
                }
                return Some(lo + (hi - lo) * (rank - lower as f64));
            }
            let mut usable: Vec<f64> = pattern
                .values
                .iter()
                .enumerate()
                .filter(|(at, value)| {
                    **value < saturated_at
                        && lit.map_or(true, |frame| frame.values[*at] < saturated_at)
                })
                .map(|(_, value)| *value)
                .collect();
            if usable.is_empty() {
                return None;
            }
            let rank = 99.0 / 100.0 * (usable.len() as f64 - 1.0);
            let lower = rank.floor() as usize;
            let upper = rank.ceil() as usize;
            usable.select_nth_unstable_by(lower, |a, b| a.total_cmp(b));
            let lo = usable[lower];
            let hi = if upper == lower {
                lo
            } else {
                let rest = &mut usable[lower..];
                rest.select_nth_unstable_by(upper - lower, |a, b| a.total_cmp(b));
                rest[upper - lower]
            };
            Some(lo + (hi - lo) * (rank - lower as f64))
        })
        .collect();
    if levels.is_empty() {
        return None;
    }
    Some(levels.iter().sum::<f64>() / levels.len() as f64)
}

pub fn threshold_from_level(level: Option<f64>, over_p99: f64) -> f64 {
    match level {
        None => DEFAULT_MIN_SIGNAL,
        Some(level) => DEFAULT_MIN_SIGNAL.max(over_p99 * level),
    }
}

/// One row of the threshold sweep: the profile measured at one
/// multiple of the scene's own level.
#[derive(Clone, Debug, PartialEq)]
pub struct SweepRow {
    pub multiple: f64,
    pub threshold: f64,
    pub rows_with_signal: usize,
    pub median_width: f64,
    pub widest_row: f64,
    pub peaks: usize,
}

/// The row profile at each of a few thresholds. The threshold is the
/// one part of the measurement the scene does not settle by itself, and
/// on the bench it was the difference between nineteen peaks and three;
/// a count that holds across the sweep is a property of the scene, and
/// a count that runs from nineteen to three is a property of the knob.
pub fn profile_sweep(
    patterns: &[Gray],
    along_columns: bool,
    level: Option<f64>,
    min_prominence: f64,
    min_separation: usize,
) -> Vec<SweepRow> {
    let mut swept = Vec::new();
    for multiple in PROFILE_SWEEP {
        let threshold = threshold_from_level(level, multiple);
        let profiles: Vec<Vec<f64>> = patterns
            .par_iter()
            .map(|pattern| {
                if along_columns {
                    column_profile(pattern, threshold)
                } else {
                    row_profile(pattern, threshold)
                }
            })
            .collect();
        if profiles.is_empty() {
            break;
        }
        let length = profiles[0].len();
        let mut profile = vec![0.0; length];
        for row in &profiles {
            for (total, value) in profile.iter_mut().zip(row) {
                *total += value;
            }
        }
        for total in profile.iter_mut() {
            *total /= profiles.len() as f64;
        }
        swept.push(SweepRow {
            multiple,
            threshold,
            rows_with_signal: profile.iter().filter(|&&v| v >= 1.0).count(),
            median_width: median_of(&profile),
            widest_row: profile.iter().copied().fold(f64::NEG_INFINITY, f64::max),
            peaks: line_centers(
                &profile,
                MIN_COLUMNS_PER_ROW,
                min_prominence,
                min_separation,
            )
            .len(),
        });
    }
    swept
}

/// The 8-connected pieces of `pattern > threshold`, as pixel lists.
/// The scan unions each pixel with its already-seen neighbours (left,
/// and the three above); the partition does not depend on the union
/// direction.
fn components(pattern: &Gray, threshold: f64) -> Vec<Vec<usize>> {
    let mut parent: Vec<usize> = (0..pattern.values.len()).collect();
    fn find(parent: &mut Vec<usize>, mut node: usize) -> usize {
        while parent[node] != node {
            parent[node] = parent[parent[node]];
            node = parent[node];
        }
        node
    }
    let mut seen = vec![false; pattern.values.len()];
    for row in 0..pattern.rows {
        for column in 0..pattern.cols {
            let here = row * pattern.cols + column;
            if pattern.values[here] <= threshold {
                continue;
            }
            seen[here] = true;
            let neighbours = [
                (row, column.wrapping_sub(1)),
                (row.wrapping_sub(1), column.wrapping_sub(1)),
                (row.wrapping_sub(1), column),
                (row.wrapping_sub(1), column + 1),
            ];
            for (near_row, near_column) in neighbours {
                if near_row >= pattern.rows || near_column >= pattern.cols {
                    continue;
                }
                let near = near_row * pattern.cols + near_column;
                if !seen[near] {
                    continue;
                }
                let (left, right) = (find(&mut parent, here), find(&mut parent, near));
                if left != right {
                    // Python keyed by (row, column) and attached the
                    // lexicographic larger root under the smaller; the
                    // partition is the same either way.
                    parent[left.max(right)] = left.min(right);
                }
            }
        }
    }
    let mut groups: std::collections::BTreeMap<usize, Vec<usize>> = Default::default();
    for here in 0..pattern.values.len() {
        if seen[here] {
            groups
                .entry(find(&mut parent, here))
                .or_default()
                .push(here);
        }
    }
    groups.into_values().collect()
}

/// What the pattern looks like: separated lines, or a field of blobs.
/// The peak count cannot tell those apart on its own, and on the bench
/// that was the whole finding - a reproducible speckle field came back
/// as 121 confident "lines" per observation.
#[derive(Clone, Debug, PartialEq)]
pub struct Shape {
    pub blobs: usize,
    /// Present only when there are pieces; the empty branch is the
    /// three-key dict with the note, as the prototype returns it.
    pub fields: Option<Box<ShapeFields>>,
    pub note: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct ShapeFields {
    pub median_area: f64,
    pub median_span: f64,
    pub median_height: f64,
    pub widest_span: f64,
    pub tallest_height: f64,
    pub widest_span_fraction: f64,
    pub orientation: String,
    pub median_elongation: f64,
    pub median_neighbour_distance: Option<f64>,
    pub line_like: bool,
}

pub fn pattern_shape(pattern: &Gray, threshold: f64, width: usize) -> Shape {
    let pieces: Vec<Vec<usize>> = components(pattern, threshold)
        .into_iter()
        .filter(|piece| piece.len() >= MIN_BLOB_AREA)
        .collect();
    if pieces.is_empty() {
        return Shape {
            blobs: 0,
            fields: None,
            note: Some("no connected pattern above the threshold".to_string()),
        };
    }
    let mut spans = Vec::new();
    let mut heights = Vec::new();
    let mut elongations = Vec::new();
    let mut centres = Vec::new();
    let mut areas = Vec::new();
    for piece in &pieces {
        let mut min_row = usize::MAX;
        let mut max_row = 0usize;
        let mut min_col = usize::MAX;
        let mut max_col = 0usize;
        let mut sum_row = 0f64;
        let mut sum_col = 0f64;
        for &pixel in piece {
            let row = pixel / pattern.cols;
            let column = pixel % pattern.cols;
            min_row = min_row.min(row);
            max_row = max_row.max(row);
            min_col = min_col.min(column);
            max_col = max_col.max(column);
            sum_row += row as f64;
            sum_col += column as f64;
        }
        spans.push((max_col - min_col + 1) as f64);
        heights.push((max_row - min_row + 1) as f64);
        areas.push(piece.len() as f64);
        let centre_row = sum_row / piece.len() as f64;
        let centre_col = sum_col / piece.len() as f64;
        centres.push((centre_row, centre_col));
        let (mut srr, mut src, mut scc) = (0.0, 0.0, 0.0);
        for &pixel in piece {
            let dr = (pixel / pattern.cols) as f64 - centre_row;
            let dc = (pixel % pattern.cols) as f64 - centre_col;
            srr += dr * dr;
            src += dr * dc;
            scc += dc * dc;
        }
        let n = piece.len() as f64;
        let a = srr / n;
        let b = src / n;
        let c = scc / n;
        // Eigenvalues of the symmetric [[a, b], [b, c]] in ascending
        // order, which is what numpy's eigh returns.
        let trace = a + c;
        let disc = ((a - c) * (a - c) + 4.0 * b * b).sqrt();
        let small = ((trace - disc) / 2.0).max(1e-6);
        let large = ((trace + disc) / 2.0).max(1e-6);
        elongations.push((large / small).sqrt());
    }
    let separation = if centres.len() > 1 {
        let mut nearest = Vec::new();
        for i in 0..centres.len() {
            let mut best = f64::INFINITY;
            for j in 0..centres.len() {
                if i == j {
                    continue;
                }
                let dr = centres[i].0 - centres[j].0;
                let dc = centres[i].1 - centres[j].1;
                best = best.min((dr * dr + dc * dc).sqrt());
            }
            nearest.push(best);
        }
        Some(median_of(&nearest))
    } else {
        None
    };
    let widest = spans.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let tallest = heights.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let median_elongation = median_of(&elongations);
    // A line is long along whichever axis it runs, so the span gate is
    // measured against the frame dimension that goes with it.
    let span_fraction = (widest / width as f64).max(tallest / pattern.rows as f64);
    Shape {
        blobs: pieces.len(),
        fields: Some(Box::new(ShapeFields {
            median_area: median_of(&areas),
            median_span: median_of(&spans),
            median_height: median_of(&heights),
            widest_span: widest,
            tallest_height: tallest,
            widest_span_fraction: span_fraction,
            orientation: if tallest > widest {
                "vertical"
            } else {
                "horizontal"
            }
            .to_string(),
            median_elongation,
            median_neighbour_distance: separation,
            line_like: span_fraction >= MIN_LINE_SPAN_FRACTION
                && median_elongation >= MIN_LINE_ELONGATION,
        })),
        note: None,
    }
}

/// Take the closest pairs first, each line and each track used once.
/// Matching in list order lets a line join a track that belongs to a
/// different line - two lines `MIN_LINE_SEPARATION` rows apart sit
/// inside `LINE_MATCH_ROWS` of each other, and the two then pool into
/// one number that is neither line's.
fn assign(
    mut candidates: Vec<(f64, usize, usize)>,
    limit: f64,
) -> std::collections::HashMap<usize, usize> {
    // Python sorts the (distance, line, track) tuples; total_cmp then
    // index order reproduces it.
    candidates.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)).then(a.2.cmp(&b.2)));
    let mut taken = std::collections::HashMap::new();
    let mut used_tracks: Vec<bool> = Vec::new();
    for (distance, line_index, track_index) in candidates {
        if distance > limit {
            break;
        }
        if taken.contains_key(&line_index) {
            continue;
        }
        if used_tracks.len() <= track_index {
            used_tracks.resize(track_index + 1, false);
        }
        if used_tracks[track_index] {
            continue;
        }
        taken.insert(line_index, track_index);
        used_tracks[track_index] = true;
    }
    taken
}

/// One line merged across the observations that carried it: what the
/// scene's line list reports.
#[derive(Clone, Debug, PartialEq)]
pub struct AggregatedLine {
    pub center: usize,
    pub window: (isize, isize),
    pub observations: usize,
    pub columns: usize,
    pub first_column: usize,
    pub last_column: usize,
    pub median_row: f64,
    pub min_row: f64,
    pub max_row: f64,
    pub profile: Vec<(usize, f64)>,
    pub saturated_columns: usize,
    pub peak_signal: f64,
}

/// Merge the same line across observations by per-column median,
/// matching by center closeness, not by index: which lines clear the
/// threshold depends on the scene, so a period that loses one line must
/// not shift every later line's identity.
pub fn aggregate(
    lines_per_observation: &[Vec<MeasuredLine>],
    match_rows: f64,
) -> (Vec<AggregatedLine>, Vec<usize>) {
    struct Track {
        center: usize,
        window: (isize, isize),
        profiles: Vec<std::collections::BTreeMap<usize, Vec<f64>>>,
        observations: usize,
        peaks: Vec<f64>,
        saturated: usize,
    }
    let mut tracks: Vec<Track> = Vec::new();
    let mut counts = Vec::new();
    for measured in lines_per_observation {
        let mut candidates = Vec::new();
        for (line_index, line) in measured.iter().enumerate() {
            for (track_index, track) in tracks.iter().enumerate() {
                candidates.push((
                    (track.center as f64 - line.center as f64).abs(),
                    line_index,
                    track_index,
                ));
            }
        }
        let matched = assign(candidates, match_rows);
        for (line_index, line) in measured.iter().enumerate() {
            let track_index = match matched.get(&line_index) {
                Some(track_index) => *track_index,
                None => {
                    tracks.push(Track {
                        center: line.center,
                        window: line.window,
                        profiles: Vec::new(),
                        observations: 0,
                        peaks: Vec::new(),
                        saturated: 0,
                    });
                    tracks.len() - 1
                }
            };
            let track = &mut tracks[track_index];
            let mut profile: std::collections::BTreeMap<usize, Vec<f64>> = Default::default();
            for (column, row) in &line.profile {
                profile.entry(*column).or_default().push(*row);
            }
            track.profiles.push(profile);
            track.observations += 1;
            track.peaks.push(line.peak_signal);
            track.saturated += line.saturated_columns;
            track.window = (
                track.window.0.min(line.window.0),
                track.window.1.max(line.window.1),
            );
        }
        counts.push(measured.len());
    }
    let mut merged = Vec::new();
    for track in tracks {
        let mut pooled: std::collections::BTreeMap<usize, Vec<f64>> = Default::default();
        for profile in &track.profiles {
            for (column, rows) in profile {
                pooled.entry(*column).or_default().extend(rows);
            }
        }
        let profile: Vec<(usize, f64)> = pooled
            .iter()
            .map(|(column, rows)| (*column, median_of(rows)))
            .collect();
        if profile.is_empty() {
            continue;
        }
        let rows: Vec<f64> = profile.iter().map(|(_, row)| *row).collect();
        merged.push(AggregatedLine {
            center: track.center,
            window: track.window,
            observations: track.observations,
            columns: profile.len(),
            first_column: profile[0].0,
            last_column: profile[profile.len() - 1].0,
            median_row: median_of(&rows),
            min_row: rows.iter().copied().fold(f64::INFINITY, f64::min),
            max_row: rows.iter().copied().fold(f64::NEG_INFINITY, f64::max),
            profile,
            saturated_columns: track.saturated,
            peak_signal: track
                .peaks
                .iter()
                .copied()
                .fold(f64::NEG_INFINITY, f64::max),
        });
    }
    // Both implementations sort by median_row with a stable sort, so
    // equal medians keep creation order in either.
    merged.sort_by(|a, b| a.median_row.total_cmp(&b.median_row));
    (merged, counts)
}

/// The fan selectors' smallest pitch, in the same units as the centers.
/// Below this, a "grid" is the scene's own texture, not a projector fan.
pub const FAN_MIN_LINES: usize = 4;
pub const FAN_RESIDUAL_ROWS: f64 = 4.0;

/// Python's `%` on floats: the result carries the modulus's sign, not the
/// dividend's. Rust's `%` is the IEEE remainder, so every wrapped
/// computation here needs this instead.
fn pmod(value: f64, modulus: f64) -> f64 {
    let remainder = value % modulus;
    if remainder < 0.0 {
        remainder + modulus
    } else {
        remainder
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct FanFit {
    pub spacing: f64,
    pub offset: f64,
    pub lines: usize,
    pub rms: f64,
    pub matched: Vec<f64>,
}

/// The best evenly-spaced grid through a set of line centers, or None.
///
/// Every pair of neighbors proposes a pitch; the candidate that lands the
/// most centers within `residual` wins, ties going to the smaller rms, and
/// the winner is refined by least squares over the matched centers. A
/// fan's neighbors are adjacent, so the matched steps must run
/// consecutively (one gap allowed for a line that dropped out of this
/// observation): without that, any set of integer-ish centers fits some
/// fine-pitched grid - measured on a real cell-A frame, a six-pixel grid
/// through seven split-and-all L-fan lines scored every one within 0.8 px.
pub fn fan_fit(centers: &[f64], min_lines: usize, residual: f64) -> Option<FanFit> {
    let mut points = centers.to_vec();
    points.sort_by(|a, b| a.total_cmp(b));
    if points.len() < min_lines {
        return None;
    }
    let mut best: Option<FanFit> = None;
    for index in 0..points.len() - 1 {
        let pitch = points[index + 1] - points[index];
        if pitch < MIN_LINE_SEPARATION as f64 {
            continue;
        }
        let base = points[index];
        let matched: Vec<(f64, f64)> = points
            .iter()
            .map(|&center| (((center - base) / pitch).round(), center))
            .filter(|(step, center)| (center - (base + step * pitch)).abs() <= residual)
            .collect();
        let mut steps: Vec<f64> = matched.iter().map(|(step, _)| *step).collect();
        steps.sort_by(|a, b| a.total_cmp(b));
        steps.dedup();
        if steps.len() < min_lines || steps.windows(2).any(|w| w[1] - w[0] > 2.0) {
            continue;
        }
        let n = matched.len() as f64;
        let mean_step = matched.iter().map(|(s, _)| *s).sum::<f64>() / n;
        let mean_row = matched.iter().map(|(_, r)| *r).sum::<f64>() / n;
        let mut denom: f64 = matched.iter().map(|(s, _)| (s - mean_step).powi(2)).sum();
        if denom == 0.0 {
            denom = 1.0;
        }
        let slope: f64 = matched
            .iter()
            .map(|(s, r)| (s - mean_step) * (r - mean_row))
            .sum::<f64>()
            / denom;
        let offset = mean_row - slope * mean_step;
        let rms = (matched
            .iter()
            .map(|(s, r)| (r - (offset + slope * s)).powi(2))
            .sum::<f64>()
            / n)
            .sqrt();
        let better = match &best {
            None => true,
            Some(previous) => {
                steps.len() > previous.lines
                    || (steps.len() == previous.lines && rms < previous.rms)
            }
        };
        if better {
            best = Some(FanFit {
                spacing: slope,
                offset,
                lines: steps.len(),
                rms,
                matched: matched.iter().map(|(_, r)| *r).collect(),
            });
        }
    }
    best
}

/// Does this center sit on the fitted grid?
pub fn on_fan(center: f64, fit: &FanFit) -> bool {
    let step = ((center - fit.offset) / fit.spacing).round();
    (center - (fit.offset + step * fit.spacing)).abs() <= FAN_RESIDUAL_ROWS
}

/// Split phase values (mod pitch) into clusters separated by more than
/// `min_gap`. Wrapped, so a cluster straddling the wrap stays one cluster;
/// clusters smaller than `min_members` fold into their neighbors rather
/// than become phases of their own.
fn circular_clusters(
    phases: &[f64],
    pitch: f64,
    min_gap: f64,
    min_members: usize,
) -> Vec<Vec<f64>> {
    if phases.is_empty() {
        return vec![];
    }
    let mut points: Vec<f64> = phases.iter().map(|p| pmod(*p, pitch)).collect();
    points.sort_by(|a, b| a.total_cmp(b));
    let n = points.len();
    let mut cuts: Vec<usize> = vec![];
    for index in 0..n {
        let here = points[index];
        let next = if index + 1 < n {
            points[index + 1]
        } else {
            points[0] + pitch
        };
        if next - here > min_gap {
            cuts.push(index);
        }
    }
    if cuts.is_empty() {
        return vec![points];
    }
    let mut clusters: Vec<Vec<f64>> = vec![];
    let mut start = cuts[cuts.len() - 1] + 1;
    for cut in &cuts {
        let mut cluster = vec![];
        let mut index = start % n;
        loop {
            cluster.push(points[index]);
            if index == *cut {
                break;
            }
            index = (index + 1) % n;
        }
        clusters.push(cluster);
        start = cut + 1;
    }
    let mut merged: Vec<Vec<f64>> = vec![];
    for cluster in clusters {
        if cluster.len() < min_members && !merged.is_empty() {
            merged.last_mut().unwrap().extend(cluster);
        } else {
            merged.push(cluster);
        }
    }
    merged
}

/// Mean of wrapped values, unwrapped around the first one.
fn circular_mean(values: &[f64], pitch: f64) -> f64 {
    let Some(first) = values.first() else {
        return 0.0;
    };
    let base = pmod(*first, pitch);
    let spread: Vec<f64> = values
        .iter()
        .map(|v| base + pmod(pmod(*v, pitch) - base + pitch * 1.5, pitch) - pitch / 2.0)
        .collect();
    pmod(spread.iter().sum::<f64>() / spread.len() as f64, pitch)
}

fn phase_distance(center: f64, phase: f64, pitch: f64) -> f64 {
    let difference = pmod(center - phase, pitch);
    difference.min(pitch - difference)
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct FanGroup {
    pub spacing: f64,
    pub offset: f64,
    pub observations: Vec<usize>,
    pub mean_lines: f64,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct FanAnswer {
    pub fits: Vec<Option<FanFit>>,
    pub unclassified: Vec<usize>,
    pub groups: Vec<FanGroup>,
    pub dominant: Option<usize>,
}

/// Group observations by the fan their line centers sit on.
///
/// The pitch of the fan comes from the median of the per-observation grid
/// fits - no seven-line observation can pin it tighter, but dozens
/// together come within a few tenths of a pixel. With the pitch fixed,
/// every line has a phase (its position mod the pitch), and the phases
/// separate the fans: one cluster means one grid, two clusters mean fans
/// that alternate (BENCH-03: the two fans share a pitch to 0.3 px and
/// differ only in phase; in one scene pose that phase gap is ~12 px and
/// they are two grids, in another it closes and they are one grid whose
/// halves alternate - the phase histogram sees both without being told).
/// Relabelled 2026-12-05 on the vendor manual plus the disparity-field
/// fit (progress.md): pairs of grids are the two IR cameras' views of ONE
/// DOE fan - each camera has its own distance and angle to the target,
/// hence slightly different pitches, and the phase gap is stereo disparity
/// folded mod pitch. The folding and voting are unchanged; only what the
/// groups are called.
///
/// Each line votes for the phase nearest it, not for every phase it is
/// within tolerance of: the two BENCH-03 grids are only ~7 px apart in
/// phase, so a tolerance-based vote handed the far fan to the near one
/// (measured in cell F: 30 of 32 observations landed on one grid when the
/// pose holds two). The observation follows the majority of its votes. The
/// dominant group is the one with most observations, ties by total line
/// signal - the fan the scene actually shows, and the one worth
/// summarising.
pub fn classify_phases(measured: &[Vec<MeasuredLine>]) -> FanAnswer {
    let mut fits: Vec<Option<FanFit>> = measured
        .iter()
        .map(|observation| {
            fan_fit(
                &observation
                    .iter()
                    .map(|line| line.center as f64)
                    .collect::<Vec<f64>>(),
                FAN_MIN_LINES,
                FAN_RESIDUAL_ROWS,
            )
        })
        .collect();
    let fitted: Vec<(usize, &FanFit)> = fits
        .iter()
        .enumerate()
        .filter_map(|(index, fit)| fit.as_ref().map(|fit| (index, fit)))
        .collect();
    let mut unclassified: Vec<usize> = fits
        .iter()
        .enumerate()
        .filter(|(_, fit)| fit.is_none())
        .map(|(index, _)| index)
        .collect();
    let mut nullify: Vec<usize> = vec![];
    if fitted.is_empty() {
        return FanAnswer {
            fits,
            unclassified,
            groups: vec![],
            dominant: None,
        };
    }
    let pitch = median_of(
        &fitted
            .iter()
            .map(|(_, fit)| fit.spacing)
            .collect::<Vec<f64>>(),
    );
    let centers: Vec<f64> = fitted
        .iter()
        .flat_map(|(_, fit)| fit.matched.iter().copied())
        .collect();
    let mut groups: Vec<FanGroup> = circular_clusters(&centers, pitch, 6.0, 3)
        .iter()
        .map(|cluster| FanGroup {
            spacing: pitch,
            offset: circular_mean(cluster, pitch),
            observations: vec![],
            mean_lines: 0.0,
        })
        .collect();
    for (index, fit) in &fitted {
        let mut tally = vec![0usize; groups.len()];
        for &center in &fit.matched {
            let phase = pmod(center, pitch);
            let mut nearest = 0usize;
            let mut best_distance = f64::INFINITY;
            for group in 0..groups.len() {
                let distance = phase_distance(phase, groups[group].offset, pitch);
                if distance < best_distance {
                    best_distance = distance;
                    nearest = group;
                }
            }
            if best_distance <= FAN_RESIDUAL_ROWS {
                tally[nearest] += 1;
            }
        }
        // Python's max() keeps the first maximum; max_by_key keeps the last.
        let mut best = 0usize;
        for group in 1..groups.len() {
            if tally[group] > tally[best] {
                best = group;
            }
        }
        if tally[best] >= FAN_MIN_LINES || tally[best] as f64 >= 0.6 * fit.matched.len() as f64 {
            groups[best].observations.push(*index);
        } else {
            unclassified.push(*index);
            nullify.push(*index);
        }
    }
    // The prototype drops the fit of an observation it could not place, so
    // the fan filter downstream keeps all its lines rather than filtering
    // against a grid it voted for no fan of.
    for index in nullify {
        fits[index] = None;
    }
    for group in &mut groups {
        group.mean_lines = if group.observations.is_empty() {
            0.0
        } else {
            let total: usize = group
                .observations
                .iter()
                .map(|&index| measured[index].len())
                .sum();
            ((total as f64 / group.observations.len() as f64) * 100.0).round() / 100.0
        };
    }
    let mut dominant: Option<usize> = None;
    let mut best_key: Option<(usize, f64)> = None;
    for group in 0..groups.len() {
        if groups[group].observations.is_empty() {
            continue;
        }
        let signal: f64 = groups[group]
            .observations
            .iter()
            .flat_map(|&index| measured[index].iter())
            .map(|line| line.peak_signal)
            .sum();
        let key = (groups[group].observations.len(), signal);
        let better = match best_key {
            None => true,
            Some(previous) => key.0 > previous.0 || (key.0 == previous.0 && key.1 > previous.1),
        };
        if better {
            best_key = Some(key);
            dominant = Some(group);
        }
    }
    FanAnswer {
        fits,
        unclassified,
        groups,
        dominant,
    }
}

/// How much of one image is a scaled copy of the other - reported for
/// the control run, correlated before anything is subtracted, because
/// after the subtraction that number is zero by construction.
pub fn correlation(first: &Gray, second: &Gray) -> Option<f64> {
    let mean_a = first.values.iter().sum::<f64>() / first.values.len() as f64;
    let mean_b = second.values.iter().sum::<f64>() / second.values.len() as f64;
    let (mut saa, mut sab, mut sbb) = (0.0, 0.0, 0.0);
    for (a, b) in first.values.iter().zip(&second.values) {
        let a = a - mean_a;
        let b = b - mean_b;
        saa += a * a;
        sab += a * b;
        sbb += b * b;
    }
    let denominator = saa.sqrt() * sbb.sqrt();
    if denominator > 0.0 {
        Some(sab / denominator)
    } else {
        None
    }
}

/// How still one track's middle sits across the observations of a run:
/// the number that says whether a line position is a measurement or one
/// lucky frame. A row whose centroid pixels are clipped in that
/// observation is left out of the spread rather than counted as
/// agreement - clipped rows agree with themselves, which is the least
/// informative kind of agreement there is.
#[derive(Clone, Debug, PartialEq)]
pub struct Repeat {
    pub observations: usize,
    pub spread: f64,
    pub std: f64,
}

pub fn track_repeat(
    patterns: &[Gray],
    lit_frames: &[Gray],
    axis: &str,
    mid_along: f64,
    mid: f64,
    min_signal: f64,
    saturated_at: f64,
) -> Repeat {
    // The same orientation the tracer worked in, which is the opposite
    // of the measure orientation: for lines running top to bottom
    // `along` is a row of the frame as it stands, and for lines running
    // across it is a column of the frame as it stands. Gathered rather
    // than transposed: one line per observation per track, not a fresh
    // copy of the whole frame.
    let along = mid_along.round_ties_even() as usize;
    let mut positions = Vec::new();
    for (index, pattern) in patterns.iter().enumerate() {
        let line: Vec<f64> = if axis == "vertical" {
            if along >= pattern.rows {
                continue;
            }
            pattern.values[along * pattern.cols..(along + 1) * pattern.cols].to_vec()
        } else {
            if along >= pattern.cols {
                continue;
            }
            (0..pattern.rows)
                .map(|row| pattern.values[row * pattern.cols + along])
                .collect()
        };
        let lit_line = lit_frames.get(index).and_then(|frame| {
            if axis == "vertical" {
                if along >= frame.rows {
                    return None;
                }
                Some(frame.values[along * frame.cols..(along + 1) * frame.cols].to_vec())
            } else {
                if along >= frame.cols {
                    return None;
                }
                Some(
                    (0..frame.rows)
                        .map(|row| frame.values[row * frame.cols + along])
                        .collect::<Vec<f64>>(),
                )
            }
        });
        let (position, _level, _tied, _cut) = row_position(
            &line,
            mid,
            min_signal,
            TRACE_SEARCH,
            TRACE_AMBIGUOUS_RATIO,
            lit_line.as_deref(),
            saturated_at,
        );
        if let Some(position) = position {
            positions.push(position);
        }
    }
    let (observations, spread, std) = if positions.len() > 1 {
        let mean = positions.iter().sum::<f64>() / positions.len() as f64;
        let variance = positions
            .iter()
            .map(|p| (p - mean) * (p - mean))
            .sum::<f64>()
            / positions.len() as f64;
        (
            positions.len(),
            positions.iter().copied().fold(f64::NEG_INFINITY, f64::max)
                - positions.iter().copied().fold(f64::INFINITY, f64::min),
            variance.sqrt(),
        )
    } else {
        (positions.len(), 0.0, 0.0)
    };
    Repeat {
        observations,
        spread,
        std,
    }
}

/// One tracked line of the scene, from either tracer, with its repeat
/// across the observations.
#[derive(Clone, Debug, PartialEq)]
pub enum SummaryTrack {
    Band(Box<crate::pika_lines::LineTrack>),
    Curve(Box<CurveTrack>),
}

/// The whole scene measurement. Field names are the summary's contract:
/// the depth fit, the identity decoder and the tools read these keys.
#[derive(Clone, Debug, PartialEq)]
pub struct SceneSummary {
    pub min_signal: f64,
    pub min_signal_given: bool,
    pub saturated_at: f64,
    pub min_prominence: f64,
    pub min_separation: usize,
    pub pattern_mean: f64,
    pub signal_level: Option<f64>,
    pub pattern_max: i64,
    pub clipped_pixels: usize,
    pub lit_clipped_pixels: usize,
    pub shape: Shape,
    pub line_axis: String,
    pub line_axis_note: String,
    pub rows_with_signal: usize,
    pub profile_median: f64,
    pub profile_widest: f64,
    pub threshold_sweep: Vec<SweepRow>,
    pub lines_per_observation: Vec<usize>,
    /// Which fan each observation sits on, and which one was summarised.
    /// More than one group means the projector alternates patterns
    /// between frames; the medians in `lines` then describe one fan, not
    /// the mean of all of them, and the unclassified observations were
    /// too thin to place on any grid.
    pub fan_phases: Vec<FanPhaseReport>,
    pub fan_dominant: Option<usize>,
    /// Which grid was actually summarised: the dominant one, or None
    /// when every observation was kept (one grid, or none classified).
    /// The Python prototype carries the same key; the engine has no
    /// forced selection, so this is always the dominant one or None.
    pub fan_selected: Option<usize>,
    pub fan_unclassified: Vec<usize>,
    /// Whatever a control run accounted for: correlation before the
    /// subtraction and pattern mean after. Empty without a control.
    pub control: ControlNote,
    pub lines: Vec<AggregatedLine>,
    pub tracks: Vec<(SummaryTrack, Repeat)>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct FanPhaseReport {
    pub spacing: f64,
    pub offset: f64,
    pub rms: Option<f64>,
    pub observations: Vec<usize>,
    pub mean_lines: f64,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct ControlNote {
    pub correlation: Option<f64>,
    pub pattern_mean_after: Option<f64>,
}

/// The summarize phase, whole. `patterns` are the observations'
/// differences (lit minus ambient, signed) and `lit_frames` the lit
/// buffers they came from, both in frame orientation, one per
/// observation. This is the single crossing the straight pipeline
/// makes: periods in, one scene measurement out.
pub fn summarize(
    patterns: &[Gray],
    lit_frames: &[Gray],
    width: usize,
    height: usize,
    min_signal: Option<f64>,
    saturated_at: f64,
    min_prominence: f64,
    min_separation: usize,
    trace: bool,
    tracer: &str,
    control_mean: Option<&Gray>,
) -> SceneSummary {
    assert_eq!(
        patterns.len(),
        lit_frames.len(),
        "an observation needs the lit buffer its difference came from"
    );
    // The control subtraction is the only place that mutates the
    // patterns, and the live path passes no control - so on that path
    // the slices are borrowed, not copied. The copies were a few
    // hundred megabytes of f64 per job, which on 2026-12-07 measured
    // as half of the live job's memory traffic.
    let mut control = ControlNote::default();
    let owned_patterns: Option<Vec<Gray>>;
    let patterns: &[Gray] = if let Some(mean) = control_mean {
        if patterns.is_empty() {
            owned_patterns = None;
            patterns
        } else {
            let mut owned = patterns.to_vec();
            let pattern_mean = mean_pattern(&owned, height, width);
            control.correlation = correlation(&pattern_mean, mean);
            for pattern in owned.iter_mut() {
                for (value, standing) in pattern.values.iter_mut().zip(&mean.values) {
                    *value -= standing;
                }
            }
            control.pattern_mean_after = Some(mean_of_means(&owned));
            owned_patterns = Some(owned);
            owned_patterns.as_deref().unwrap()
        }
    } else {
        owned_patterns = None;
        patterns
    };
    let level = signal_level(&patterns, lit_frames, saturated_at);
    let threshold = match min_signal {
        None => threshold_from_level(level, SIGNAL_OVER_P99),
        Some(given) => given,
    };
    let full_mean = mean_pattern(&patterns, height, width);
    // Which way the lines run, decided once for the recording and
    // applied to every observation of it: the finder profiles rows, and
    // profiled along the wrong axis the count that comes back is the
    // profile's own texture (measured at 192=0: 107 where seven run).
    let axis = line_axis(&full_mean, threshold, 1.5);
    // The measurement and the profile reports below profile the axis the
    // lines run along; passing the axis to them removed the per-frame
    // transpose-or-clone that put every frame into work orientation:
    // 32 full-frame copies a job, 13% of a single-threaded job (perf
    // 2026-12-07). The column profile counts the same values in the same
    // order, so the measurements are the transposed frame's.
    let along_columns = axis == "vertical";
    let measured: Vec<Vec<MeasuredLine>> = patterns
        .par_iter()
        .zip(lit_frames.par_iter())
        .map(|(pattern, lit)| {
            measure_pattern(
                pattern,
                lit,
                threshold,
                saturated_at,
                min_prominence,
                min_separation,
                along_columns,
            )
        })
        .collect();
    // Which fan each observation shows, before anything is merged. A
    // frame of one fan merged with a frame of another is a pattern that
    // was never on the target (BENCH-03: the unit alternates fans
    // between frames). The dominant fan - most observations, ties by
    // signal - is what gets merged and traced; candidates that sit off
    // its grid are dropped, which is how an optical ghost that cleared
    // the signal threshold stays out.
    let phases = classify_phases(&measured);
    let counts: Vec<usize> = measured
        .iter()
        .map(|observation| observation.len())
        .collect();
    let fan_selected: Option<usize> = if phases.groups.len() > 1 && phases.dominant.is_some() {
        phases.dominant
    } else {
        None
    };
    let keep: Vec<usize> = if let Some(group) = fan_selected {
        phases.groups[group].observations.clone()
    } else {
        (0..measured.len()).collect()
    };
    let selecting = keep.len() != measured.len();
    let selected: Vec<Vec<MeasuredLine>> = keep
        .iter()
        .map(|&index| {
            measured[index]
                .iter()
                .cloned()
                .filter(|line| match phases.fits[index].as_ref() {
                    None => true,
                    Some(fit) => on_fan(line.center as f64, fit),
                })
                .collect()
        })
        .collect();
    let (lines, _phase_counts) = aggregate(&selected, LINE_MATCH_ROWS);

    // The image everything downstream traces and pictures. With one
    // fan that is the mean over observations, as it has always been.
    // With alternating fans the mean over ALL observations is a
    // twelve-line pattern no frame ever showed, so the trace follows
    // the mean of the dominant fan only. (Since 2026-12-05: "alternating
    // fans" is the two IR cameras alternating frames, each showing its
    // own view of one DOE fan; averaging across them would average two
    // viewpoints of one pattern - still exactly as wrong.)
    let owned_lit: Option<Vec<Gray>>;
    let phase_patterns: Vec<Gray> = if selecting {
        keep.iter().map(|&index| patterns[index].clone()).collect()
    } else {
        patterns.to_vec()
    };
    // As above: with nothing selected out, the lit phase is the lit
    // frames themselves, borrowed.
    let phase_lit: &[Gray] = if selecting {
        owned_lit = Some(
            keep.iter()
                .map(|&index| lit_frames[index].clone())
                .collect(),
        );
        owned_lit.as_deref().unwrap()
    } else {
        owned_lit = None;
        lit_frames
    };
    let phase_pattern: Gray = if selecting {
        mean_pattern(&phase_patterns, height, width)
    } else {
        full_mean.clone()
    };

    // The same lines followed along their own length, on the mean over
    // observations, because what repeats is the projector: a track
    // that exists in one frame alone is a fluctuation.
    let mut tracks = Vec::new();
    if trace && !patterns.is_empty() {
        // The clip guard is the brightest lit pixel any observation
        // put at each position, not the mean: one clipped observation
        // contaminates that position's mean, and the mean is what is
        // being traced.
        // The clip guard - the brightest lit pixel any observation put
        // at each position, not the mean: one clipped observation
        // contaminates that position's mean, and the mean is what is
        // being traced. Built lazily: only the band tracer reads it, and
        // the live path traces curves (measured 2026-12-07: the
        // sequential scan over every lit frame sat inside the summarize
        // body of a curves job that never used it).
        let build_lit_guard = || -> Option<Gray> {
            if phase_lit.is_empty() {
                return None;
            }
            let mut guard = phase_lit[0].clone();
            // A max is exact and order-free, so the fold runs across
            // cores instead of scanning every lit frame on one.
            let folds: Vec<Gray> = phase_lit[1..]
                .par_iter()
                .fold(
                    || phase_lit[1].clone(),
                    |mut acc, frame| {
                        for (guard_value, value) in acc.values.iter_mut().zip(&frame.values) {
                            if *value > *guard_value {
                                *guard_value = *value;
                            }
                        }
                        acc
                    },
                )
                .collect();
            for fold in &folds {
                for (guard_value, value) in guard.values.iter_mut().zip(&fold.values) {
                    if *value > *guard_value {
                        *guard_value = *value;
                    }
                }
            }
            Some(guard)
        };
        if tracer == "curves" {
            let (curves, _track_axis) = trace_curves(&phase_pattern, threshold, Some(&axis), None);
            for curve in curves {
                let repeat = track_repeat(
                    &phase_patterns,
                    &phase_lit,
                    &axis,
                    curve.mid_along,
                    curve.mid,
                    threshold,
                    saturated_at,
                );
                tracks.push((SummaryTrack::Curve(Box::new(curve)), repeat));
            }
        } else {
            let lit_guard = build_lit_guard();
            let (bands, _track_axis) = trace_lines(
                &phase_pattern,
                threshold,
                None,
                TRACE_MAX_JUMP,
                TRACE_MIN_SPAN,
                Some(&axis),
                TRACE_ROW_STEP,
                lit_guard.as_ref(),
                saturated_at,
            );
            for band in bands {
                let repeat = track_repeat(
                    &phase_patterns,
                    &phase_lit,
                    &axis,
                    band.mid_along,
                    band.mid,
                    threshold,
                    saturated_at,
                );
                tracks.push((SummaryTrack::Band(Box::new(band)), repeat));
            }
        }
    }

    // The shape of the profile, which is what says whether this scene
    // is a set of separated lines at all.
    let profiles: Vec<Vec<f64>> = patterns
        .par_iter()
        .map(|pattern| {
            if along_columns {
                column_profile(pattern, threshold)
            } else {
                row_profile(pattern, threshold)
            }
        })
        .collect();
    let profile = if profiles.is_empty() {
        // The prototype's fallback is height-length even for a
        // vertical scene; reproduced rather than "fixed".
        vec![0.0; height]
    } else {
        let length = profiles[0].len();
        let mut profile = vec![0.0; length];
        for row in &profiles {
            for (total, value) in profile.iter_mut().zip(row) {
                *total += value;
            }
        }
        for total in profile.iter_mut() {
            *total /= profiles.len() as f64;
        }
        profile
    };
    let shape = pattern_shape(&full_mean, threshold, width);
    let sweep = profile_sweep(
        &patterns,
        along_columns,
        level,
        min_prominence,
        min_separation,
    );

    // The fans the observations fit, and which one was summarised. The
    // rounding is the report's: a fan pitch of 87.543 px says nothing a
    // 87.54 does not, and the bench reads these numbers off two
    // implementations.
    let fan_phases: Vec<FanPhaseReport> = phases
        .groups
        .iter()
        .map(|group| {
            let rmss: Vec<f64> = group
                .observations
                .iter()
                .filter_map(|&index| phases.fits[index].as_ref().map(|fit| fit.rms))
                .collect();
            FanPhaseReport {
                spacing: (group.spacing * 100.0).round() / 100.0,
                offset: (group.offset * 100.0).round() / 100.0,
                rms: if rmss.is_empty() {
                    None
                } else {
                    Some((median_of(&rmss) * 100.0).round() / 100.0)
                },
                observations: group.observations.clone(),
                mean_lines: group.mean_lines,
            }
        })
        .collect();

    SceneSummary {
        min_signal: threshold,
        min_signal_given: min_signal.is_some(),
        saturated_at,
        min_prominence,
        min_separation,
        pattern_mean: if patterns.is_empty() {
            0.0
        } else {
            mean_of_means(&patterns)
        },
        signal_level: level,
        pattern_max: if patterns.is_empty() {
            0
        } else {
            patterns
                .iter()
                .map(|p| {
                    p.values
                        .iter()
                        .copied()
                        .fold(f64::NEG_INFINITY, f64::max)
                        .trunc() as i64
                })
                .max()
                .unwrap_or(0)
        },
        clipped_pixels: patterns
            .iter()
            .map(|p| p.values.iter().filter(|&&v| v >= 255.0).count())
            .sum(),
        lit_clipped_pixels: lit_frames
            .iter()
            .map(|lit| lit.values.iter().filter(|&&v| v >= saturated_at).count())
            .sum(),
        shape,
        line_axis: axis.clone(),
        line_axis_note: if axis == "vertical" {
            "line centers are columns and each profile runs down rows".to_string()
        } else {
            "line centers are rows and each profile runs across columns".to_string()
        },
        rows_with_signal: profile.iter().filter(|&&v| v >= 1.0).count(),
        profile_median: median_of(&profile),
        profile_widest: profile.iter().copied().fold(f64::NEG_INFINITY, f64::max),
        threshold_sweep: sweep,
        lines_per_observation: counts,
        fan_phases,
        fan_dominant: phases.dominant,
        fan_selected,
        fan_unclassified: phases.unclassified,
        control,
        lines,
        tracks,
    }
}

fn mean_pattern(patterns: &[Gray], height: usize, width: usize) -> Gray {
    if patterns.is_empty() {
        return Gray::new(height, width, vec![0.0; height * width]);
    }
    let mut mean = patterns[0].clone();
    for pattern in &patterns[1..] {
        for (total, value) in mean.values.iter_mut().zip(&pattern.values) {
            *total += *value;
        }
    }
    for total in mean.values.iter_mut() {
        *total /= patterns.len() as f64;
    }
    mean
}

fn mean_of_means(patterns: &[Gray]) -> f64 {
    if patterns.is_empty() {
        return 0.0;
    }
    patterns
        .iter()
        .map(|pattern| pattern.values.iter().sum::<f64>() / pattern.values.len() as f64)
        .sum::<f64>()
        / patterns.len() as f64
}

#[cfg(test)]
mod tests {
    use super::*;

    fn gray(rows: usize, cols: usize, fill: f64) -> Gray {
        Gray::new(rows, cols, vec![fill; rows * cols])
    }

    #[test]
    fn the_scene_level_is_its_99th_percentile_with_clipped_out() {
        // 1..=100 as differences: numpy's p99 of 1..=100 is 99.01
        // (rank 98.01 between the 99 and the 100).
        let mut values: Vec<f64> = (1..=100).map(|v| v as f64).collect();
        values.sort_by(|a, b| a.total_cmp(b));
        assert!((percentile_linear(&values, 99.0) - 99.01).abs() < 1e-12);
        // A pattern whose only tall pixels are under a clipped lit
        // pixel must not set the level from the clip.
        let mut pattern = gray(2, 3, 10.0);
        pattern.values[0] = 230.0;
        let lit = {
            let mut frame = gray(2, 3, 10.0);
            frame.values[0] = 252.0;
            frame
        };
        let level = signal_level(
            std::slice::from_ref(&pattern),
            std::slice::from_ref(&lit),
            250.0,
        );
        assert_eq!(level, Some(10.0), "the clip set the level");
    }

    #[test]
    fn the_level_picks_its_order_statistics_exactly_as_a_sort_would() {
        // The partial selection is an optimisation over the full sort, so
        // on ties, clips and single-pixel patterns it must return the
        // same number the sorted reference percentile does.
        let mut state = 0x243F_6A88_1234_5678u64;
        let mut next = move || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            (state >> 40) as u64
        };
        for (rows, cols) in [(1, 1), (2, 3), (37, 41)] {
            let mut pattern = gray(rows, cols, 0.0);
            for value in pattern.values.iter_mut() {
                let roll = next() % 100;
                *value = if roll == 0 {
                    252.0 // clipped: filtered out of the level
                } else if roll < 30 {
                    roll as f64 // ties, deliberately
                } else if roll < 40 {
                    (roll % 7) as f64 / 2.0 // not an integer: the fallback
                } else {
                    (roll % 7) as f64
                };
            }
            let usable: Vec<f64> = pattern
                .values
                .iter()
                .copied()
                .filter(|value| *value < 250.0)
                .collect();
            let mut sorted = usable.clone();
            sorted.sort_by(|a, b| a.total_cmp(b));
            let level = signal_level(
                std::slice::from_ref(&pattern),
                &[gray(rows, cols, 0.0)],
                250.0,
            );
            let want = percentile_linear(&sorted, 99.0);
            assert!(
                (level.unwrap() - want).abs() < 1e-12,
                "{rows}x{cols}: {level:?} vs {want:?}"
            );
        }
    }

    #[test]
    fn aggregate_merges_the_same_line_and_keeps_two_lines_apart() {
        let line = |center: usize, peak: f64| MeasuredLine {
            center,
            window: (center as isize - 2, center as isize + 2),
            columns: 2,
            first_column: 0,
            last_column: 1,
            median_row: center as f64 + 0.5,
            min_row: center as f64,
            max_row: center as f64 + 1.0,
            profile: vec![(0, center as f64), (1, center as f64 + 1.0)],
            saturated_columns: 0,
            peak_signal: peak,
        };
        let observations = vec![
            vec![line(20, 60.0), line(60, 60.0)],
            vec![line(22, 50.0)], // the middle line lost: no shift
        ];
        let (merged, counts) = aggregate(&observations, LINE_MATCH_ROWS);
        assert_eq!(counts, vec![2, 1]);
        assert_eq!(merged.len(), 2);
        assert_eq!(merged[0].observations, 2);
        // The pooled per-column median of {20, 22} and {21, 23}.
        assert_eq!(merged[0].profile, vec![(0, 21.0), (1, 22.0)]);
        assert_eq!(merged[1].observations, 1);
    }

    #[test]
    fn a_line_and_a_blob_tell_themselves_apart() {
        // One line: 4 px wide, 200 rows tall, in a 256-row frame.
        let mut frame = gray(256, 128, 0.0);
        for row in 0..200 {
            for column in 10..14 {
                frame.values[row * 128 + column] = 50.0;
            }
        }
        let line_shape = pattern_shape(&frame, 5.0, 128);
        let fields = line_shape.fields.as_ref().expect("pieces expected");
        assert_eq!(line_shape.blobs, 1);
        assert_eq!(fields.orientation, "vertical");
        assert!(fields.line_like, "a frame-tall bar read as a blob");
        // The same pixels as four stacked blocks: not separated lines.
        let mut frame = gray(256, 128, 0.0);
        for block in 0..4 {
            for row in (block * 40)..(block * 40 + 20) {
                for column in 10..30 {
                    frame.values[row * 128 + column] = 50.0;
                }
            }
        }
        let blobby = pattern_shape(&frame, 5.0, 128);
        let fields = blobby.fields.as_ref().expect("pieces expected");
        assert_eq!(blobby.blobs, 4);
        assert!(!fields.line_like, "stacked blocks read as lines");
    }

    #[test]
    fn a_diagonal_line_measures_as_long_and_thin() {
        // The axis-aligned fixtures have a zero covariance cross term,
        // which is exactly the case a mis-scaled cross term hides in.
        // A 45-degree line one pixel thick must come back elongated
        // by roughly its length over its thickness, and the eigen
        // values have to be the covariance's own.
        let mut frame = gray(101, 101, 0.0);
        for row in 0..99 {
            for thickness in 0..3 {
                frame.values[row * 101 + row + thickness] = 50.0;
            }
        }
        let shape = pattern_shape(&frame, 5.0, 101);
        let fields = shape.fields.as_ref().expect("the diagonal vanished");
        assert_eq!(shape.blobs, 1);
        // Covariance of the staircase: rows and columns each have
        // variance 100^2/12, the cross term equals it, and the small
        // eigenvalue is the pixel thickness (~1/12 plus the step).
        let elongation = fields.median_elongation;
        assert!(
            elongation > 20.0,
            "the diagonal read as round: {elongation}"
        );
        assert!(
            elongation < 200.0,
            "the diagonal read as a crack: {elongation}"
        );
        assert!(fields.line_like);
    }

    #[test]
    fn the_track_repeat_ignores_clipped_reads() {
        // Three observations of the same row position: two clean, one
        // with the lit buffer clipped at the line. The clipped reading
        // is left out of the spread rather than counted as agreement.
        let mut clean = gray(3, 40, 0.0);
        for column in 17..24 {
            let height = [4.0, 10.0, 25.0, 40.0, 25.0, 10.0, 4.0];
            clean.values[1 * 40 + column] = height[column - 17];
        }
        let lit_clean = gray(3, 40, 20.0);
        let clipped = clean.clone();
        let mut lit_clipped = gray(3, 40, 20.0);
        lit_clipped.values[1 * 40 + 20] = 250.0;
        let repeat = track_repeat(
            &[clean.clone(), clean, clipped],
            &[lit_clean.clone(), lit_clean, lit_clipped],
            "vertical",
            1.0,
            20.0,
            1.0,
            250.0,
        );
        assert_eq!(repeat.observations, 2, "the clipped row was counted anyway");
        // The two clean rows are identical, so what remains is still a
        // perfect agreement - excluded, not averaged in.
        assert_eq!(repeat.spread, 0.0);
    }

    #[test]
    fn a_near_neighbor_is_not_part_of_the_fan() {
        // The real BENCH-03 cell-A frame: the fifth line's 437 is a
        // ghost beside the fourth at 443. Without consecutive grid steps
        // a pitch-6 grid through them scores better than the true
        // pitch-87 fan; the ghost must instead sit outside the fit.
        let centers = [179.0, 267.0, 355.0, 437.0, 443.0, 527.0, 616.0, 706.0];
        let fit = fan_fit(&centers, FAN_MIN_LINES, FAN_RESIDUAL_ROWS)
            .expect("the seven-line fan is not recognized");
        assert!((fit.spacing - 87.5).abs() < 0.5, "pitch {}", fit.spacing);
        assert!(fit.matched.contains(&443.0));
        assert!(!fit.matched.contains(&437.0), "the ghost joined the fan");
    }

    fn fan_lines(centers: &[f64]) -> Vec<MeasuredLine> {
        centers
            .iter()
            .map(|&center| MeasuredLine {
                center: center as usize,
                window: (0, 0),
                columns: 0,
                first_column: 0,
                last_column: 0,
                median_row: center,
                min_row: center,
                max_row: center,
                profile: Vec::new(),
                saturated_columns: 0,
                peak_signal: 100.0,
            })
            .collect()
    }

    #[test]
    fn alternating_phases_split_and_never_merge() {
        // The cell-A geometry: two grids, pitch 87.5, half a pitch apart.
        let low: Vec<f64> = (0..7).map(|k| 180.0 + 87.5 * k as f64).collect();
        let high: Vec<f64> = (0..7).map(|k| 224.0 + 87.5 * k as f64).collect();
        let measured: Vec<Vec<MeasuredLine>> = (0..32)
            .map(|frame| fan_lines(if frame % 2 == 0 { &low } else { &high }))
            .collect();
        let answer = classify_phases(&measured);
        assert_eq!(answer.groups.len(), 2, "the two phases merged");
        let mut sizes: Vec<usize> = answer.groups.iter().map(|g| g.observations.len()).collect();
        sizes.sort_unstable();
        assert_eq!(sizes, [16, 16]);
        assert!(answer.unclassified.is_empty());
        assert!(answer.dominant.is_some());
    }

    #[test]
    fn one_grid_stays_one_fan_even_across_the_frame_halves() {
        // The cell-E geometry: one grid, its left half lit in some
        // frames and its right half in others. Subsets of one grid must
        // not read as two phases.
        let left: Vec<f64> = (0..7).map(|k| 180.0 + 87.2 * k as f64).collect();
        let right: Vec<f64> = (0..7).map(|k| 180.0 + 87.2 * (k as f64 + 5.0)).collect();
        let measured: Vec<Vec<MeasuredLine>> = (0..32)
            .map(|frame| fan_lines(if frame % 2 == 0 { &left } else { &right }))
            .collect();
        let answer = classify_phases(&measured);
        assert_eq!(answer.groups.len(), 1, "one grid split into two phases");
        assert_eq!(answer.groups[0].observations.len(), 32);
    }
}
