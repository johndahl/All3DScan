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
    line_centers, measure_pattern, median_of, row_position, trace_lines, MeasuredLine,
    DEFAULT_MIN_SIGNAL, MIN_COLUMNS_PER_ROW, TRACE_AMBIGUOUS_RATIO, TRACE_MAX_JUMP,
    TRACE_MIN_SPAN, TRACE_ROW_STEP, TRACE_SEARCH,
};
use crate::pika_tracer::{line_axis, row_profile, trace_curves, CurveTrack, Gray};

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
    let mut levels = Vec::new();
    for (index, pattern) in patterns.iter().enumerate() {
        let lit = lit_frames.get(index);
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
            continue;
        }
        usable.sort_by(|a, b| a.total_cmp(b));
        levels.push(percentile_linear(&usable, 99.0));
    }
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
    along_patterns: &[Gray],
    level: Option<f64>,
    min_prominence: f64,
    min_separation: usize,
) -> Vec<SweepRow> {
    let mut swept = Vec::new();
    for multiple in PROFILE_SWEEP {
        let threshold = threshold_from_level(level, multiple);
        let profiles: Vec<Vec<f64>> = along_patterns
            .iter()
            .map(|pattern| row_profile(pattern, threshold))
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
            peaks: line_centers(&profile, MIN_COLUMNS_PER_ROW, min_prominence, min_separation)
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
            groups.entry(find(&mut parent, here)).or_default().push(here);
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
            orientation: if tallest > widest { "vertical" } else { "horizontal" }.to_string(),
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
    candidates.sort_by(|a, b| {
        a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)).then(a.2.cmp(&b.2))
    });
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
            peak_signal: track.peaks.iter().copied().fold(f64::NEG_INFINITY, f64::max),
        });
    }
    // Both implementations sort by median_row with a stable sort, so
    // equal medians keep creation order in either.
    merged.sort_by(|a, b| a.median_row.total_cmp(&b.median_row));
    (merged, counts)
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
        let variance =
            positions.iter().map(|p| (p - mean) * (p - mean)).sum::<f64>() / positions.len() as f64;
        (
            positions.len(),
            positions.iter().copied().fold(f64::NEG_INFINITY, f64::max)
                - positions.iter().copied().fold(f64::INFINITY, f64::min),
            variance.sqrt(),
        )
    } else {
        (positions.len(), 0.0, 0.0)
    };
    Repeat { observations, spread, std }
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
    /// Whatever a control run accounted for: correlation before the
    /// subtraction and pattern mean after. Empty without a control.
    pub control: ControlNote,
    pub lines: Vec<AggregatedLine>,
    pub tracks: Vec<(SummaryTrack, Repeat)>,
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
    let mut patterns: Vec<Gray> = patterns.to_vec();
    let mut control = ControlNote::default();
    if let Some(control_mean) = control_mean {
        if !patterns.is_empty() {
            let mean = mean_pattern(&patterns, height, width);
            control.correlation = correlation(&mean, control_mean);
            for pattern in patterns.iter_mut() {
                for (value, standing) in pattern.values.iter_mut().zip(&control_mean.values) {
                    *value -= standing;
                }
            }
            control.pattern_mean_after = Some(mean_of_means(&patterns));
        }
    }
    let level = signal_level(&patterns, lit_frames, saturated_at);
    let threshold = match min_signal {
        None => threshold_from_level(level, SIGNAL_OVER_P99),
        Some(given) => given,
    };
    let mean_pattern = mean_pattern(&patterns, height, width);
    // Which way the lines run, decided once for the recording and
    // applied to every observation of it: the finder profiles rows, and
    // profiled along the wrong axis the count that comes back is the
    // profile's own texture (measured at 192=0: 107 where seven run).
    let axis = line_axis(&mean_pattern, threshold, 1.5);
    let to_along = |frame: &Gray| -> Gray {
        if axis == "vertical" { frame.transposed() } else { frame.clone() }
    };
    let along_patterns: Vec<Gray> = patterns.iter().map(to_along).collect();
    let along_lit: Vec<Gray> = lit_frames.iter().map(to_along).collect();

    let measured: Vec<Vec<MeasuredLine>> = along_patterns
        .iter()
        .zip(along_lit.iter())
        .map(|(pattern, lit)| {
            measure_pattern(pattern, lit, threshold, saturated_at, min_prominence, min_separation)
        })
        .collect();
    let (lines, counts) = aggregate(&measured, LINE_MATCH_ROWS);

    // The same lines followed along their own length, on the mean over
    // observations, because what repeats is the projector: a track
    // that exists in one frame alone is a fluctuation.
    let mut tracks = Vec::new();
    if trace && !patterns.is_empty() {
        // The clip guard is the brightest lit pixel any observation
        // put at each position, not the mean: one clipped observation
        // contaminates that position's mean, and the mean is what is
        // being traced.
        let lit_guard = if lit_frames.is_empty() {
            None
        } else {
            let mut guard = lit_frames[0].clone();
            for frame in &lit_frames[1..] {
                for (guard_value, value) in guard.values.iter_mut().zip(&frame.values) {
                    if *value > *guard_value {
                        *guard_value = *value;
                    }
                }
            }
            Some(guard)
        };
        if tracer == "curves" {
            let (curves, _track_axis) =
                trace_curves(&mean_pattern, threshold, Some(&axis), None);
            for curve in curves {
                let repeat = track_repeat(
                    &patterns,
                    lit_frames,
                    &axis,
                    curve.mid_along,
                    curve.mid,
                    threshold,
                    saturated_at,
                );
                tracks.push((SummaryTrack::Curve(Box::new(curve)), repeat));
            }
        } else {
            let (bands, _track_axis) = trace_lines(
                &mean_pattern,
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
                    &patterns,
                    lit_frames,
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
    let profiles: Vec<Vec<f64>> = along_patterns
        .iter()
        .map(|pattern| row_profile(pattern, threshold))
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
    let shape = pattern_shape(&mean_pattern, threshold, width);
    let sweep = profile_sweep(&along_patterns, level, min_prominence, min_separation);

    SceneSummary {
        min_signal: threshold,
        min_signal_given: min_signal.is_some(),
        saturated_at,
        min_prominence,
        min_separation,
        pattern_mean: if patterns.is_empty() { 0.0 } else { mean_of_means(&patterns) },
        signal_level: level,
        pattern_max: if patterns.is_empty() {
            0
        } else {
            patterns
                .iter()
                .map(|p| p.values.iter().copied().fold(f64::NEG_INFINITY, f64::max).trunc() as i64)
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
        let level = signal_level(std::slice::from_ref(&pattern), std::slice::from_ref(&lit), 250.0);
        assert_eq!(level, Some(10.0), "the clip set the level");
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
        assert!(elongation < 200.0, "the diagonal read as a crack: {elongation}");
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
}
