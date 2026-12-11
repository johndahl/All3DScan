//! Metric reconstruction from traced Pika laser-line positions.
//!
//! This is the runtime counterpart of the validated offline model in
//! `tools/pika_depth.py`. It deliberately starts after tracing: a scene summary
//! carries `(along, across)` positions and this module turns those into metric
//! points. The separation matters because calibration correctness and image
//! tracing quality are different claims; replaying known summaries proves the
//! former before the latter is wired to live buffers.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs;
use std::path::Path;

use serde_json::Value;

const RANGE_SLACK: f64 = 1.2;
const MATCH_TOLERANCE_FRACTION: f64 = 0.5;
const MODEL: &str =
    "across = A + B / distance_mm + sum_k c_k * ((along - along_centre) / along_scale) ** k";

#[derive(Clone, Debug)]
pub struct LineCalibration {
    pub identity: String,
    pub coefficients: Vec<f64>,
    pub along_centre: f64,
    pub along_scale: f64,
    pub along_min: f64,
    pub along_max: f64,
    pub along_support: Option<(f64, f64)>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Intrinsics {
    pub fx: f64,
    pub fy: f64,
    pub cx: f64,
    pub cy: f64,
    pub width: u32,
    pub height: u32,
}

#[derive(Clone, Debug)]
pub struct CalibrationSource {
    pub capture: String,
    pub distance_mm: f64,
    pub samples: usize,
}

#[derive(Clone, Debug)]
pub struct PikaDepthCalibration {
    pub status: String,
    pub tool: Option<String>,
    pub model: Option<String>,
    pub problems: Vec<String>,
    pub axis: String,
    pub settings_signature: Option<String>,
    pub lines: BTreeMap<String, LineCalibration>,
    pub intrinsics: Option<Intrinsics>,
    pub sources: Vec<CalibrationSource>,
    pub fitted_range_mm: (f64, f64),
    pub supported_range_mm: (f64, f64),
}

#[derive(Clone, Debug, PartialEq)]
pub struct TracedPosition {
    pub identity: String,
    pub along: f64,
    pub across: f64,
    pub source: String,
}

#[derive(Clone, Debug, PartialEq)]
pub struct ReconstructedPoint {
    pub identity: String,
    pub along: f64,
    pub across: f64,
    pub row: f64,
    pub column: f64,
    pub depth_mm: f64,
    pub x_mm: f64,
    pub y_mm: f64,
    pub z_mm: f64,
    pub within_row_support: bool,
    pub source: String,
}

#[derive(Clone, Debug, PartialEq)]
pub struct RejectedPosition {
    pub identity: String,
    pub along: f64,
    pub across: f64,
    pub reason: String,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct ReconstructionResult {
    pub status: String,
    pub points: Vec<ReconstructedPoint>,
    pub rejected: Vec<RejectedPosition>,
    pub counts: BTreeMap<String, usize>,
    pub problems: Vec<String>,
}

pub fn load_calibration(path: impl AsRef<Path>) -> Result<PikaDepthCalibration, String> {
    let text = fs::read_to_string(path.as_ref()).map_err(|error| {
        format!(
            "{}: cannot read calibration: {error}",
            path.as_ref().display()
        )
    })?;
    parse_calibration(&text)
}

pub fn parse_calibration(text: &str) -> Result<PikaDepthCalibration, String> {
    let value: Value =
        serde_json::from_str(text).map_err(|error| format!("invalid JSON: {error}"))?;
    if value.get("lines").and_then(Value::as_array).is_none() {
        return Err("not a depth calibration written by pika_depth.py (no \"lines\" in it)".into());
    }

    let axis = required_string(&value, "axis")?;
    if axis != "vertical" && axis != "horizontal" {
        return Err(format!("unsupported line axis {axis:?}"));
    }
    let status = value
        .get("status")
        .and_then(Value::as_str)
        .unwrap_or("unvalidated")
        .to_owned();
    let tool = value.get("tool").and_then(Value::as_str).map(str::to_owned);
    if tool.as_deref() != Some("pika_depth.py") {
        return Err(format!(
            "not a depth calibration written by pika_depth.py (tool is {:?})",
            tool
        ));
    }
    let model = value
        .get("model")
        .and_then(Value::as_str)
        .map(str::to_owned);
    if model.as_deref() != Some(MODEL) {
        return Err(format!(
            "unsupported depth model {:?}; this runtime implements {:?}",
            model, MODEL
        ));
    }
    let problems = value
        .get("problems")
        .and_then(Value::as_array)
        .map(|problems| {
            problems
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect::<Vec<_>>()
        })
        .unwrap_or_else(|| vec!["calibration has no \"problems\" list".into()]);
    let settings_signature = value
        .get("settings_signature")
        .and_then(Value::as_str)
        .map(str::to_owned);

    let lines_value = value["lines"].as_array().expect("checked above");
    let mut lines = BTreeMap::new();
    for line in lines_value {
        let calibration = parse_line(line)?;
        if lines
            .insert(calibration.identity.clone(), calibration)
            .is_some()
        {
            return Err("calibration contains duplicate line identities".into());
        }
    }
    if lines.is_empty() {
        return Err("calibration contains no usable fitted lines".into());
    }

    let intrinsics = value
        .get("intrinsics")
        .and_then(Value::as_object)
        .map(parse_intrinsics)
        .transpose()?;
    let sources = value
        .get("sources")
        .and_then(Value::as_array)
        .ok_or("calibration has no \"sources\" distances")?;
    let mut distances = Vec::new();
    let mut parsed_sources = Vec::new();
    for source in sources {
        let distance = source
            .get("distance_mm")
            .and_then(as_finite_f64)
            .filter(|distance| *distance > 0.0)
            .ok_or("calibration source has a non-positive or non-finite distance_mm")?;
        distances.push(distance);
        parsed_sources.push(CalibrationSource {
            capture: source
                .get("capture")
                .and_then(Value::as_str)
                .unwrap_or("?")
                .to_owned(),
            distance_mm: distance,
            samples: source
                .get("samples")
                .and_then(as_finite_f64)
                .filter(|samples| *samples >= 0.0)
                .map(|samples| samples as usize)
                .unwrap_or(0),
        });
    }
    let fitted_range = range(&mut distances)
        .ok_or("calibration needs at least two distinct finite fitted distances")?;
    let supported_range_mm = supported_range(fitted_range);

    Ok(PikaDepthCalibration {
        status,
        tool,
        model,
        problems,
        axis,
        settings_signature,
        lines,
        intrinsics,
        sources: parsed_sources,
        fitted_range_mm: fitted_range,
        supported_range_mm,
    })
}

pub fn traced_positions(summary: &Value) -> Vec<TracedPosition> {
    let source = summary
        .get("recording")
        .or_else(|| summary.get("source"))
        .and_then(Value::as_str)
        .unwrap_or("?")
        .to_owned();
    let mut positions = Vec::new();
    for track in array(summary.get("tracks")) {
        let Some(id) = track.get("id").and_then(as_finite_f64) else {
            continue;
        };
        let identity = format!("line-{}", id as i64);
        for position in array(track.get("rows")) {
            let row = position.as_array();
            let (Some(along), Some(across)) = (
                row.map(Vec::as_slice)
                    .and_then(<[Value]>::first)
                    .and_then(as_finite_f64),
                row.as_ref().and_then(|v| v.get(1)).and_then(as_finite_f64),
            ) else {
                continue;
            };
            positions.push(TracedPosition {
                identity: identity.clone(),
                along,
                across,
                source: source.clone(),
            });
        }
    }
    positions
}

/// The number in a `line-N` identity, or None if it is not one.
fn identity_index(identity: &str) -> Option<i64> {
    identity.rsplit('-').next()?.parse::<i64>().ok()
}

/// One `(along, across)` point standing for a traced line in matching. The
/// tracer carries a `mid` and a `mid_along` for exactly this; a summary that
/// predates them, or a synthetic one, is read from the middle of its rows.
fn track_representative(track: &Value) -> Option<(f64, f64)> {
    if let (Some(along), Some(across)) = (
        track.get("mid_along").and_then(as_finite_f64),
        track.get("mid").and_then(as_finite_f64),
    ) {
        return Some((along, across));
    }
    let rows = track.get("rows").and_then(Value::as_array)?;
    let row = rows.get(rows.len() / 2)?.as_array()?;
    let along = row.get(0).and_then(as_finite_f64)?;
    let across = row.get(1).and_then(as_finite_f64)?;
    Some((along, across))
}

/// The narrowest gap between neighbouring lines' asymptotes, over the rows every
/// line was fitted across. Half of it is how far a traced line may sit from the
/// calibration line it is matched to before it is more likely that line's
/// neighbour: the lines are evenly spaced, so a match further than half the gap
/// has crossed the midpoint between two lines.
fn min_line_spacing(lines: &[&LineCalibration]) -> Option<f64> {
    if lines.len() < 2 {
        return None;
    }
    let supports: Vec<(f64, f64)> = lines.iter().filter_map(|line| line.along_support).collect();
    if supports.is_empty() {
        return None;
    }
    let low = supports
        .iter()
        .map(|s| s.0)
        .fold(f64::NEG_INFINITY, f64::max);
    let high = supports.iter().map(|s| s.1).fold(f64::INFINITY, f64::min);
    if !(high > low) {
        return None;
    }
    let mut narrowest: Option<f64> = None;
    let steps = 40;
    for step in 0..=steps {
        let along = low + (high - low) * (step as f64) / (steps as f64);
        let mut positions: Vec<f64> = lines.iter().map(|line| shape_at(line, along)).collect();
        positions.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        for index in 0..positions.len() - 1 {
            let gap = positions[index + 1] - positions[index];
            if narrowest.map_or(true, |narrow| gap < narrow) {
                narrowest = Some(gap);
            }
        }
    }
    narrowest
}

/// Where a calibration line is expected at a known distance, at `along`.
fn predict_across(line: &LineCalibration, distance_mm: f64, along: f64) -> f64 {
    let parallax = line.coefficients.get(1).copied().unwrap_or(0.0);
    parallax / distance_mm + shape_at(line, along)
}

/// Assign each traced line to a calibration line when the distance is known.
///
/// With a tape distance the assignment is a small dynamic program: every
/// calibration line has a predicted position at that distance, and the traced
/// lines keep their left-to-right order. The DP walks the traced lines in that
/// order and either skips a calibration line (it was not visible) or matches the
/// next traced line to it, paying the column residual. A match is only allowed
/// within `tolerance`, so a line that has moved up a rank cannot be quietly
/// matched to the wrong physical line.
fn assign_tracks_to_lines(
    summary: &Value,
    calibration: &PikaDepthCalibration,
    distance_mm: f64,
    tolerance: f64,
) -> Option<HashMap<i64, String>> {
    let mut ordered: Vec<&LineCalibration> = calibration.lines.values().collect();
    ordered.sort_by(|a, b| {
        let ka = identity_index(&a.identity).unwrap_or(0);
        let kb = identity_index(&b.identity).unwrap_or(0);
        ka.cmp(&kb).then_with(|| a.identity.cmp(&b.identity))
    });
    let mut representatives: Vec<(f64, f64, i64)> = Vec::new();
    for track in array(summary.get("tracks")) {
        let has_rows = track
            .get("rows")
            .and_then(Value::as_array)
            .map_or(false, |rows| !rows.is_empty());
        if !has_rows {
            continue;
        }
        let Some(id) = track.get("id").and_then(as_finite_f64) else {
            continue;
        };
        if let Some((along, across)) = track_representative(track) {
            representatives.push((across, along, id as i64));
        }
    }
    if representatives.is_empty() || representatives.len() > ordered.len() {
        return None;
    }
    representatives.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
    let count = representatives.len();
    let slots = ordered.len();
    let inf = f64::INFINITY;
    let mut cost = vec![vec![inf; slots + 1]; count + 1];
    let mut parent: Vec<Vec<Option<(usize, usize, Option<usize>)>>> =
        vec![vec![None; slots + 1]; count + 1];
    for slot in 0..=slots {
        cost[0][slot] = 0.0;
        if slot > 0 {
            parent[0][slot] = Some((0, slot - 1, None));
        }
    }
    for row in 1..=count {
        let (across, along, _) = representatives[row - 1];
        for slot in 1..=slots {
            let mut best = cost[row][slot - 1];
            let mut choice = Some((row, slot - 1, None));
            let predicted = predict_across(ordered[slot - 1], distance_mm, along);
            let residual = (across - predicted).abs();
            if residual <= tolerance && cost[row - 1][slot - 1] + residual < best {
                best = cost[row - 1][slot - 1] + residual;
                choice = Some((row - 1, slot - 1, Some(slot - 1)));
            }
            cost[row][slot] = best;
            parent[row][slot] = choice;
        }
    }
    if !cost[count][slots].is_finite() {
        return None;
    }
    let mut matched = HashMap::new();
    let mut row = count;
    let mut slot = slots;
    while row > 0 {
        let Some((previous_row, previous_slot, line_index)) = parent[row][slot] else {
            return None;
        };
        if let Some(line_index) = line_index {
            matched.insert(
                representatives[row - 1].2,
                ordered[line_index].identity.clone(),
            );
        }
        row = previous_row;
        slot = previous_slot;
    }
    if matched.len() != count {
        return None;
    }
    Some(matched)
}

/// Assign each traced line to a calibration line by position, not by rank.
///
/// A traced identity has been the line's rank across the frame, which names one
/// physical line only while the same set of lines is visible. A curved or
/// partly-occluded object drops lines, and every rank after a dropped line moves
/// up, so rank-N names a different physical line and its position inverts through
/// the wrong fit - which is what turns a curved scene into a wall of
/// behind-asymptote refusals. This matches by position instead.
///
/// When the scene carries a tape distance, the assignment is the dynamic
/// program in `assign_tracks_to_lines`: each calibration line has a predicted
/// position at that distance, and the traced lines keep their left-to-right
/// order. When no distance is known, the lines still keep their order and share
/// one parallax offset (B/d), so an order-preserving walk with one global offset
/// recovers the assignment; the offset is what disambiguates a uniform one-line
/// shift, because a shifted assignment implies a depth outside the supported
/// range.
///
/// Returns the best anchor's `[(track id, identity or None)]`, or None when no
/// position assignment exists. None is not a reason to trust the rank: the
/// caller must decide whether the scene's own ranks are safe to use at all.
fn match_tracks_to_lines(
    summary: &Value,
    calibration: &PikaDepthCalibration,
) -> Option<Vec<(i64, Option<String>)>> {
    let mut ordered: Vec<&LineCalibration> = calibration.lines.values().collect();
    ordered.sort_by(|a, b| {
        let ka = identity_index(&a.identity).unwrap_or(0);
        let kb = identity_index(&b.identity).unwrap_or(0);
        ka.cmp(&kb).then_with(|| a.identity.cmp(&b.identity))
    });
    let mut representatives: Vec<(f64, f64, i64)> = Vec::new(); // across, along, id
    for track in array(summary.get("tracks")) {
        let has_rows = track
            .get("rows")
            .and_then(Value::as_array)
            .map_or(false, |rows| !rows.is_empty());
        if !has_rows {
            continue;
        }
        let Some(id) = track.get("id").and_then(as_finite_f64) else {
            continue;
        };
        if let Some((along, across)) = track_representative(track) {
            representatives.push((across, along, id as i64));
        }
    }
    if ordered.len() < 2 || representatives.is_empty() {
        return None;
    }
    let narrowest = min_line_spacing(&ordered)?;
    if !(narrowest > 0.0) {
        return None;
    }
    let tolerance = narrowest * MATCH_TOLERANCE_FRACTION;
    if let Some(distance_mm) = summary
        .get("distance_mm")
        .and_then(as_finite_f64)
        .filter(|value| *value > 0.0)
    {
        if let Some(matched) = assign_tracks_to_lines(summary, calibration, distance_mm, tolerance)
        {
            return Some(
                matched
                    .into_iter()
                    .map(|(id, identity)| (id, Some(identity)))
                    .collect(),
            );
        }
        return None;
    }

    representatives.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
    let mut best: Option<(usize, f64, Vec<(i64, Option<String>)>)> = None;
    for anchor in 0..ordered.len() {
        let (first_across, first_along, _) = representatives[0];
        let offset = first_across - shape_at(ordered[anchor], first_along);
        if !offset.is_finite() || offset == 0.0 {
            continue;
        }
        let mut index = anchor;
        let mut assignment: Vec<(i64, Option<String>)> = Vec::new();
        let mut residual = 0.0;
        let mut implied: Vec<f64> = Vec::new();
        for &(across, along, id) in &representatives {
            while index < ordered.len()
                && shape_at(ordered[index], along) + offset < across - tolerance
            {
                index += 1;
            }
            if index < ordered.len()
                && (shape_at(ordered[index], along) + offset - across).abs() <= tolerance
            {
                assignment.push((id, Some(ordered[index].identity.clone())));
                residual += (shape_at(ordered[index], along) + offset - across).abs();
                implied.push(ordered[index].coefficients[1] / offset);
                index += 1;
            } else {
                assignment.push((id, None));
            }
        }
        if implied.is_empty() {
            continue;
        }
        implied.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let median = implied[implied.len() / 2];
        let (low, high) = calibration.supported_range_mm;
        if !(low <= median && median <= high) {
            continue;
        }
        let matched = assignment.iter().filter(|(_, id)| id.is_some()).count();
        let candidate = (matched, -residual, assignment);
        let better = match &best {
            None => true,
            Some(current) => (candidate.0, candidate.1) > (current.0, current.1),
        };
        if better {
            best = Some(candidate);
        }
    }
    best.map(|(_, _, assignment)| assignment)
}

/// `traced_positions`, but each track's positions carry the identity it was
/// matched to rather than its rank. Tracks absent from `identity_of` keep their
/// rank identity, so a fallback assignment is just an empty map.
fn traced_positions_with(
    summary: &Value,
    identity_of: &HashMap<i64, String>,
) -> Vec<TracedPosition> {
    let source = summary
        .get("recording")
        .or_else(|| summary.get("source"))
        .and_then(Value::as_str)
        .unwrap_or("?")
        .to_owned();
    let mut positions = Vec::new();
    for track in array(summary.get("tracks")) {
        let Some(id) = track.get("id").and_then(as_finite_f64) else {
            continue;
        };
        let identity = identity_of
            .get(&(id as i64))
            .cloned()
            .unwrap_or_else(|| format!("line-{}", id as i64));
        for position in array(track.get("rows")) {
            let row = position.as_array();
            let (Some(along), Some(across)) = (
                row.map(Vec::as_slice)
                    .and_then(<[Value]>::first)
                    .and_then(as_finite_f64),
                row.as_ref().and_then(|v| v.get(1)).and_then(as_finite_f64),
            ) else {
                continue;
            };
            positions.push(TracedPosition {
                identity: identity.clone(),
                along,
                across,
                source: source.clone(),
            });
        }
    }
    positions
}

pub fn reconstruct(summary: &Value, calibration: &PikaDepthCalibration) -> ReconstructionResult {
    let mut problems = Vec::new();
    let axis = summary
        .get("line_axis")
        .and_then(Value::as_str)
        .unwrap_or("horizontal");
    if axis != calibration.axis {
        problems.push(format!("this scene traces its lines along {axis} and the calibration was fitted on {}, so along and across are each other", calibration.axis));
    }

    let signature = settings_signature(summary);
    if !same_settings(signature.as_ref(), calibration.settings_signature.as_ref()) {
        problems.push(format!("this scene was taken at different device settings than the calibration ({} against {})", signature.as_deref().unwrap_or("unreadable"), calibration.settings_signature.as_deref().unwrap_or("unreadable")));
    }

    // Match each traced line to a calibration line by position, not by rank. A
    // scene that sees only some of the calibration's lines - a card angled or
    // partly out of frame, or a curved object occluding all but a few lines - is
    // accepted: the lines it sees are reconstructed and the rest are absent. The
    // tracer's rank is used only when the scene's own identities are exactly the
    // calibration's - the one case where rank names physical lines without
    // decoding - and never as a blanket fallback for a shifted rank.
    let tracks: Vec<&Value> = array(summary.get("tracks")).collect();
    let assignment = match_tracks_to_lines(summary, calibration);
    let matched_by_position = assignment.as_ref().map_or(false, |a| {
        !a.is_empty() && a.iter().all(|(_, identity)| identity.is_some())
    });
    let traced_ranks: BTreeSet<String> = tracks
        .iter()
        .filter_map(|track| track.get("id").and_then(as_finite_f64))
        .map(|id| format!("line-{}", id as i64))
        .collect();
    let rank_used = !matched_by_position
        && traced_ranks == calibration.lines.keys().cloned().collect::<BTreeSet<_>>();
    let identity_of: HashMap<i64, String> = if matched_by_position {
        assignment
            .as_ref()
            .unwrap()
            .iter()
            .filter_map(|(id, identity)| identity.clone().map(|name| (*id, name)))
            .collect()
    } else if rank_used {
        tracks
            .iter()
            .filter_map(|track| {
                track
                    .get("id")
                    .and_then(as_finite_f64)
                    .map(|id| (id as i64, format!("line-{}", id as i64)))
            })
            .collect()
    } else {
        HashMap::new()
    };
    if !matched_by_position {
        let unfitted: BTreeSet<String> = traced_ranks
            .into_iter()
            .filter(|name| !calibration.lines.contains_key(name))
            .collect();
        if !unfitted.is_empty() {
            problems.push(format!(
                "this scene traced {}, which the calibration has no fit for (it was fitted on {})",
                joined(&unfitted),
                joined(&calibration.lines.keys().cloned().collect())
            ));
        } else if !tracks.is_empty() && !rank_used {
            problems.push(format!("this scene traced {} laser line(s), but position matching could not place every one of them on the calibration ({} fitted), and its ranks are not the calibration's, so no line can be trusted", tracks.len(), calibration.lines.len()));
        }
    }

    if let Some(intrinsics) = &calibration.intrinsics {
        let width = summary
            .get("width")
            .and_then(as_finite_f64)
            .map(|v| v as u32);
        let height = summary
            .get("height")
            .and_then(as_finite_f64)
            .map(|v| v as u32);
        match (width, height) {
            (Some(width), Some(height)) => {
                problems.extend(check_intrinsics(*intrinsics, width, height))
            }
            _ => problems.push("scene summary does not state its frame size".into()),
        }
    } else {
        problems.push("this calibration has no intrinsics, so it cannot produce metric XYZ".into());
    }

    if !problems.is_empty() {
        return ReconstructionResult {
            status: "refused".into(),
            problems,
            ..Default::default()
        };
    }

    let mut points = Vec::new();
    let mut rejected = Vec::new();
    for position in traced_positions_with(summary, &identity_of) {
        let Some(line) = calibration.lines.get(&position.identity) else {
            rejected.push(RejectedPosition {
                identity: position.identity,
                along: position.along,
                across: position.across,
                reason: "unknown-line".into(),
            });
            continue;
        };
        match depth_at(
            line,
            position.along,
            position.across,
            calibration.supported_range_mm,
        ) {
            Ok(depth_mm) => {
                let row = if axis == "vertical" {
                    position.along
                } else {
                    position.across
                };
                let column = if axis == "vertical" {
                    position.across
                } else {
                    position.along
                };
                let intrinsics = calibration
                    .intrinsics
                    .expect("reconstruct refuses calibrations without intrinsics");
                let (x_mm, y_mm, z_mm) =
                    to_xyz(intrinsics, axis, position.along, position.across, depth_mm);
                points.push(ReconstructedPoint {
                    identity: position.identity,
                    along: position.along,
                    across: position.across,
                    row,
                    column,
                    depth_mm,
                    x_mm,
                    y_mm,
                    z_mm,
                    within_row_support: line
                        .along_support
                        .is_none_or(|(low, high)| low <= position.along && position.along <= high),
                    source: position.source,
                });
            }
            Err(reason) => rejected.push(RejectedPosition {
                identity: position.identity,
                along: position.along,
                across: position.across,
                reason,
            }),
        }
    }

    let counts = rejected.iter().fold(BTreeMap::new(), |mut counts, entry| {
        *counts.entry(entry.reason.clone()).or_default() += 1;
        counts
    });
    if points.is_empty() && !rejected.is_empty() {
        let reasons = counts
            .iter()
            .map(|(reason, n)| format!("{} {}", n, reason))
            .collect::<Vec<_>>()
            .join(", ");
        let detail = if matched_by_position {
            format!(
                "the traced lines were matched to the calibration by position, so this is not a rank that moved: every position inverted outside the supported range, and the target is outside the {:.0}-{:.0} mm the calibration was fitted for",
                calibration.supported_range_mm.0, calibration.supported_range_mm.1
            )
        } else if rank_used {
            format!(
                "this scene traced the same ranks as the calibration ({} lines), so the ranks name the fitted lines; every position inverted outside the supported range, and the target is outside the {:.0}-{:.0} mm the calibration was fitted for",
                tracks.len(),
                calibration.supported_range_mm.0,
                calibration.supported_range_mm.1
            )
        } else {
            format!(
                "this scene traced {} laser line(s) and the calibration was fitted on {}; a line may have dropped out and shifted the ranks, or the target is outside the range the calibration was fitted for",
                tracks.len(),
                calibration.lines.len()
            )
        };
        problems.push(format!(
            "no traced position came back inside the calibration's supported range ({}); {}",
            reasons, detail
        ));
    } else if points.is_empty() && rejected.is_empty() {
        problems.push("no laser line was traced in this scene, so there was nothing to put through the calibration — is the projector on, aimed at the target, and bright enough at this exposure?".into());
    }
    ReconstructionResult {
        status: if points.is_empty() {
            "no-points".into()
        } else {
            "reconstructed".into()
        },
        points,
        rejected,
        counts,
        problems,
    }
}

pub fn shape_at(line: &LineCalibration, along: f64) -> f64 {
    let t = (along - line.along_centre) / line.along_scale;
    let mut total = line.coefficients[0];
    for (power, coefficient) in line.coefficients.iter().skip(2).enumerate() {
        total += coefficient * t.powi(power as i32 + 1);
    }
    total
}

pub fn depth_at(
    line: &LineCalibration,
    along: f64,
    across: f64,
    range_mm: (f64, f64),
) -> Result<f64, String> {
    if along < line.along_min || along > line.along_max {
        return Err("row-untraced".into());
    }
    let denominator = across - shape_at(line, along);
    if denominator.abs() < 1e-9 {
        return Err("at-asymptote".into());
    }
    let depth = line.coefficients[1] / denominator;
    if !depth.is_finite() || depth <= 0.0 {
        return Err("behind-asymptote".into());
    }
    if depth < range_mm.0 || depth > range_mm.1 {
        return Err("out-of-range".into());
    }
    Ok(depth)
}

pub fn to_xyz(
    intrinsics: Intrinsics,
    axis: &str,
    along: f64,
    across: f64,
    depth_mm: f64,
) -> (f64, f64, f64) {
    let (row, column) = if axis == "vertical" {
        (along, across)
    } else {
        (across, along)
    };
    (
        (column - intrinsics.cx) * depth_mm / intrinsics.fx,
        (row - intrinsics.cy) * depth_mm / intrinsics.fy,
        depth_mm,
    )
}

fn parse_line(value: &Value) -> Result<LineCalibration, String> {
    let identity = required_string(value, "identity")?;
    let coefficients = value
        .get("coefficients")
        .and_then(Value::as_array)
        .ok_or_else(|| format!("{identity}: no coefficients"))?;
    let coefficients = coefficients
        .iter()
        .map(as_finite_f64)
        .collect::<Option<Vec<_>>>()
        .ok_or_else(|| format!("{identity}: non-finite coefficient"))?;
    if coefficients.len() < 2 {
        return Err(format!("{identity}: needs at least A and B coefficients"));
    }
    if coefficients[1] == 0.0 {
        return Err(format!(
            "{identity}: B coefficient is zero, so it has no depth scale"
        ));
    }
    let along_centre = required_finite(value, "along_centre")?;
    let along_scale = required_finite(value, "along_scale")?;
    if along_scale <= 0.0 {
        return Err(format!("{identity}: along_scale must be positive"));
    }
    let along_min = required_finite(value, "along_min")?;
    let along_max = required_finite(value, "along_max")?;
    if along_max < along_min {
        return Err(format!("{identity}: invalid along range"));
    }
    let along_support = match value.get("along_support").and_then(Value::as_array) {
        Some(support) => Some((
            support
                .first()
                .and_then(as_finite_f64)
                .ok_or_else(|| format!("{identity}: invalid along_support"))?,
            support
                .get(1)
                .and_then(as_finite_f64)
                .ok_or_else(|| format!("{identity}: invalid along_support"))?,
        )),
        None => None,
    };
    Ok(LineCalibration {
        identity,
        coefficients,
        along_centre,
        along_scale,
        along_min,
        along_max,
        along_support,
    })
}

fn parse_intrinsics(value: &serde_json::Map<String, Value>) -> Result<Intrinsics, String> {
    let get = |key: &str| {
        value
            .get(key)
            .and_then(as_finite_f64)
            .ok_or_else(|| format!("intrinsics.{key} is missing or non-finite"))
    };
    let intrinsics = Intrinsics {
        fx: get("fx")?,
        fy: get("fy")?,
        cx: get("cx")?,
        cy: get("cy")?,
        width: match get("width") {
            Ok(value) if value > 0.0 => Ok::<u32, String>(value as u32),
            _ => Err("intrinsics.width must be a positive finite number".into()),
        }?,
        height: match get("height") {
            Ok(value) if value > 0.0 => Ok::<u32, String>(value as u32),
            _ => Err("intrinsics.height must be a positive finite number".into()),
        }?,
    };
    if intrinsics.fx <= 0.0 || intrinsics.fy <= 0.0 {
        return Err("intrinsics contain a non-positive focal length".into());
    }
    Ok(intrinsics)
}

fn check_intrinsics(intrinsics: Intrinsics, width: u32, height: u32) -> Vec<String> {
    let mut problems = Vec::new();
    if (intrinsics.width, intrinsics.height) != (width, height) {
        problems.push(format!(
            "the intrinsics were read at {}x{} and this recording is {width}x{height}",
            intrinsics.width, intrinsics.height
        ));
    }
    for (name, value) in [("fx", intrinsics.fx), ("fy", intrinsics.fy)] {
        if value <= 0.0 {
            problems.push(format!("{name} is {value:.6}, which is not a focal length"));
        }
    }
    problems
}

fn settings_signature(summary: &Value) -> Option<String> {
    let illumination = summary.get("illumination")?.as_object()?;
    serde_json::to_string(&ordered_settings(illumination)).ok()
}

fn same_settings(left: Option<&String>, right: Option<&String>) -> bool {
    // A live read-back carries only the properties this session wrote or probed,
    // so it is a strict subset of the full property dump a recorded calibration
    // carries. Exact equality would refuse every live stream for a difference
    // that is only how much was probed, not how the device was set. The two agree
    // when the preset matches and every property both sides report agrees; a
    // property only one side reports is one the other never looked at. This
    // mirrors `pika_scene.settings_match` on the Python side.
    let (left_text, right_text) = match (left, right) {
        (Some(left), Some(right)) => (left.as_str(), right.as_str()),
        (None, None) => return true,
        _ => return false,
    };
    let (left, right) = match (
        serde_json::from_str::<Value>(left_text),
        serde_json::from_str::<Value>(right_text),
    ) {
        (Ok(left), Ok(right)) => (left, right),
        _ => return left_text == right_text,
    };
    if left.get("preset") != right.get("preset") {
        return false;
    }
    let read_back = |value: &Value| -> serde_json::Map<String, Value> {
        value
            .get("as_read_back")
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default()
    };
    let left_read = read_back(&left);
    let right_read = read_back(&right);
    let shared: Vec<&String> = left_read
        .keys()
        .filter(|key| right_read.contains_key(key.as_str()))
        .collect();
    if shared.is_empty() {
        return left_read.is_empty() && right_read.is_empty();
    }
    shared
        .iter()
        .all(|key| left_read[key.as_str()] == right_read[key.as_str()])
}

fn ordered_settings(illumination: &serde_json::Map<String, Value>) -> BTreeMap<String, Value> {
    let mut settings = BTreeMap::new();
    settings.insert(
        "preset".into(),
        illumination.get("preset").cloned().unwrap_or(Value::Null),
    );
    settings.insert(
        "as_read_back".into(),
        illumination
            .get("as_read_back")
            .cloned()
            .unwrap_or_else(|| serde_json::json!({})),
    );
    settings
}

fn supported_range(range_mm: (f64, f64)) -> (f64, f64) {
    let (low, high) = range_mm;
    let pad = (high - low) * (RANGE_SLACK - 1.0);
    let widened_low = low - pad;
    (
        if widened_low < 1.0 { 1.0 } else { widened_low },
        high + pad,
    )
}

fn range(values: &mut [f64]) -> Option<(f64, f64)> {
    values.sort_by(|a, b| a.total_cmp(b));
    let mut unique: Vec<f64> = Vec::with_capacity(values.len());
    for value in values.iter().copied() {
        if unique.last().is_none_or(|last| *last != value) {
            unique.push(value);
        }
    }
    let low = *unique.first()?;
    let high = *unique.last()?;
    (high > low).then_some((low, high))
}

fn required_string(value: &Value, key: &str) -> Result<String, String> {
    value
        .get(key)
        .and_then(Value::as_str)
        .map(str::to_owned)
        .ok_or_else(|| format!("missing string {key:?}"))
}

fn required_finite(value: &Value, key: &str) -> Result<f64, String> {
    value
        .get(key)
        .and_then(as_finite_f64)
        .ok_or_else(|| format!("missing finite number {key:?}"))
}

fn as_finite_f64(value: &Value) -> Option<f64> {
    value.as_f64().filter(|value| value.is_finite())
}

fn array(value: Option<&Value>) -> impl Iterator<Item = &Value> {
    value
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .unwrap_or_default()
        .iter()
}

fn joined(values: &BTreeSet<String>) -> String {
    if values.is_empty() {
        "nothing".into()
    } else {
        values.iter().cloned().collect::<Vec<_>>().join(", ")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn loads_the_validated_m4_calibration() {
        let calibration =
            load_calibration("../captures/m4/depth_calibration_geometry.json").unwrap();
        assert_eq!(calibration.status, "validated");
        assert_eq!(calibration.tool.as_deref(), Some("pika_depth.py"));
        assert_eq!(calibration.model.as_deref(), Some(MODEL));
        assert!(calibration.problems.is_empty());
        assert_eq!(calibration.axis, "vertical");
        assert_eq!(calibration.lines.len(), 7);
        assert_eq!(calibration.fitted_range_mm, (200.0, 300.0));
        assert_eq!(calibration.supported_range_mm, (180.0, 320.0));
        assert!(calibration.intrinsics.is_some());
    }

    #[test]
    fn refuses_a_calibration_from_another_tool() {
        let error = parse_calibration(
            r#"{"status":"validated","tool":"someone_elses_experiment.py","model":null,"problems":[],"axis":"vertical","lines":[{"identity":"line-0","coefficients":[0,1000],"along_centre":0,"along_scale":1,"along_min":0,"along_max":100}],"sources":[{"distance_mm":200}]}"#,
        )
        .unwrap_err();
        assert!(error.contains("pika_depth.py"), "{error}");
    }

    #[test]
    fn refuses_a_calibration_with_an_unsupported_model() {
        let error = parse_calibration(
            r#"{"status":"validated","tool":"pika_depth.py","model":"magic polynomial","problems":[],"axis":"vertical","lines":[{"identity":"line-0","coefficients":[0,1000],"along_centre":0,"along_scale":1,"along_min":0,"along_max":100}],"sources":[{"distance_mm":200}]}"#,
        )
        .unwrap_err();
        assert!(error.contains("unsupported depth model"), "{error}");
    }

    #[test]
    fn refuses_a_calibration_with_invalid_geometry() {
        let error = parse_calibration(
            r#"{"status":"validated","tool":"pika_depth.py","model":"across = A + B / distance_mm + sum_k c_k * ((along - along_centre) / along_scale) ** k","problems":[],"axis":"vertical","lines":[{"identity":"line-0","coefficients":[0,0],"along_centre":0,"along_scale":1,"along_min":0,"along_max":100}],"sources":[{"distance_mm":200}]}"#,
        )
        .unwrap_err();
        assert!(error.contains("no depth scale"), "{error}");
    }

    #[test]
    fn refuses_a_calibration_with_only_one_source_distance() {
        let error = parse_calibration(
            r#"{"status":"validated","tool":"pika_depth.py","model":"across = A + B / distance_mm + sum_k c_k * ((along - along_centre) / along_scale) ** k","problems":[],"axis":"vertical","lines":[{"identity":"line-0","coefficients":[0,1000],"along_centre":0,"along_scale":1,"along_min":0,"along_max":100}],"sources":[{"distance_mm":200},{"distance_mm":200}]}"#,
        )
        .unwrap_err();
        assert!(error.contains("at least two distinct"), "{error}");
    }

    #[test]
    fn refuses_a_scene_that_traced_an_unfitted_line() {
        let calibration =
            load_calibration("../captures/m4/depth_calibration_geometry.json").unwrap();
        let summary: Value = serde_json::from_str(r#"{"recording":"x","width":1280,"height":960,"line_axis":"vertical","illumination":{"preset":"line-mode-0","as_read_back":{}},"tracks":[{"id":99,"rows":[[10,100]]}]}"#).unwrap();
        let result = reconstruct(&summary, &calibration);
        assert_eq!(result.status, "refused");
        assert!(
            result
                .problems
                .iter()
                .any(|problem| problem.contains("no fit for"))
        );
    }

    #[test]
    fn accepts_a_scene_that_traced_a_subset_of_the_lines() {
        // Only two of the seven lines, both of them fitted: a card angled or
        // partly out of frame shows fewer lines, and that is a smaller cloud,
        // not a refusal. The rank guard must not fire on a subset.
        let calibration =
            load_calibration("../captures/m4/depth_calibration_geometry.json").unwrap();
        let summary: Value = serde_json::from_str(r#"{"recording":"x","width":1280,"height":960,"line_axis":"vertical","illumination":{"preset":"line-mode-0","as_read_back":{}},"tracks":[{"id":0,"rows":[[10,100]]},{"id":1,"rows":[[10,100]]}]}"#).unwrap();
        let result = reconstruct(&summary, &calibration);
        assert!(
            !result
                .problems
                .iter()
                .any(|problem| problem.contains("no fit for"))
        );
    }

    #[test]
    fn explains_a_scene_whose_positions_are_all_out_of_range() {
        // A scene that traces fitted lines but whose positions all invert
        // outside the supported range comes back with no points - and must say
        // why, not leave the live view to fall back to "no reason given". The
        // real m4 scene is loaded so the settings guard passes, then every
        // across-position is pushed far off the line.
        let calibration =
            load_calibration("../captures/m4/depth_calibration_geometry.json").unwrap();
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .join("captures/m4/flat-250mm/scene.json");
        let mut summary: Value = serde_json::from_str(&fs::read_to_string(root).unwrap()).unwrap();
        for track in summary["tracks"].as_array_mut().unwrap() {
            for row in track["rows"].as_array_mut().unwrap() {
                row[1] = Value::from(1_000_000.0);
            }
        }
        let result = reconstruct(&summary, &calibration);
        assert_eq!(result.status, "no-points");
        assert!(result.points.is_empty());
        assert!(
            result
                .problems
                .iter()
                .any(|problem| problem.contains("supported range")),
            "{:?}",
            result.problems
        );
    }

    #[test]
    fn rejects_positions_outside_the_fitted_range() {
        let line = LineCalibration {
            identity: "line-0".into(),
            coefficients: vec![0.0, 40_000.0],
            along_centre: 0.0,
            along_scale: 1.0,
            along_min: 0.0,
            along_max: 100.0,
            along_support: Some((0.0, 100.0)),
        };
        assert_eq!(depth_at(&line, 0.0, 50.0, (200.0, 900.0)), Ok(800.0));
        assert_eq!(
            depth_at(&line, 0.0, 100.0, (200.0, 300.0)),
            Err("out-of-range".into())
        );
    }

    #[test]
    fn reconstructs_a_dropped_line_that_shifted_the_ranks() {
        // A line that drops out of the trace shifts every rank after it, so the
        // tracer's rank identity names the wrong physical line and the position
        // inverts through the wrong fit. Position matching recovers the true
        // identities and the scene reconstructs instead of refusing.
        let calibration =
            load_calibration("../captures/m4/depth_calibration_geometry.json").unwrap();
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .join("captures/m4/flat-250mm/scene.json");
        let mut summary: Value = serde_json::from_str(&fs::read_to_string(root).unwrap()).unwrap();
        summary["tracks"].as_array_mut().unwrap().remove(0);
        let result = reconstruct(&summary, &calibration);
        assert_eq!(result.status, "reconstructed");
        assert!(!result.points.is_empty());
        assert!(
            !result
                .problems
                .iter()
                .any(|problem| problem.contains("no fit for"))
        );
        let identities: BTreeSet<String> = result
            .points
            .iter()
            .map(|point| point.identity.clone())
            .collect();
        let expected: BTreeSet<String> = (1..=6).map(|index| format!("line-{index}")).collect();
        assert_eq!(identities, expected);
    }

    #[test]
    fn widens_the_fitted_range_by_the_reference_slack() {
        assert_eq!(supported_range((200.0, 300.0)), (180.0, 320.0));
    }
}
