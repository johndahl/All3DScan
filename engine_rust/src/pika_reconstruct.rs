//! The reconstruction phase, whole: a scene summary plus a calibration,
//! and the 3-D points that fall out - or a refusal that says why there
//! are none.
//!
//! This is the second half of the phase `pika_summarize` opens (plan
//! step 7): periods in, summary out, points out, all inside the engine.
//! `tools/pika_depth.py`'s `reconstruct` is the prototype that settled
//! what each refusal means on the bench, and this module reproduces it
//! including the refusal texts, because those strings are what an
//! operator reads and what the tests compare.
//!
//! The decisions, as the bench taught them:
//!
//! - A whole scene is refused rather than a point at a time. A
//!   different line axis means `along` and `across` are each other;
//!   different device settings mean the two runs are not one
//!   experiment.
//! - A traced identity is the line's rank across the frame, which
//!   names one physical line only while the same set of lines is
//!   visible. A curved or partly-occluded target drops lines and
//!   shifts every later rank, and a shifted rank inverted through the
//!   wrong fit is a wall of wrong points, not a missing one. So the
//!   assignment is by position: with a tape distance, an
//!   order-preserving dynamic program over each line's predicted
//!   position; without one, the lines still keep their order and share
//!   one parallax offset (B/d), and a shifted assignment that implies
//!   a distance outside the supported range is not accepted.
//! - The tracer's own ranks are used only when the scene's set of
//!   ranks is exactly the calibration's - the one case where a rank
//!   names a physical line without decoding - and never as a blanket
//!   fallback.
use crate::pika_summary::SceneSummary;
use serde_json::Value;
use std::collections::BTreeMap;

/// How far a traced line may sit from the calibration line it is
/// matched to before it is more likely that line's neighbour. Half the
/// narrowest gap: past the midpoint between two lines, the neighbour
/// explains the position better.
pub const MATCH_TOLERANCE_FRACTION: f64 = 0.5;

/// The fitted distances, widened. Widening rather than using the exact
/// endpoints is because the endpoints are where the samples are, not
/// where the fit stops being the same curve.
pub const RANGE_SLACK: f64 = 1.2;

/// One fitted line, as the calibration JSON carries it.
#[derive(Clone, Debug)]
pub struct LineFit {
    pub identity: String,
    /// The number in `line-N`, for ordering; `None` if it is not one.
    pub identity_index: Option<i64>,
    /// [asymptote, parallax, shape terms...]: across = c1/d + shape(t).
    pub coefficients: Vec<f64>,
    pub along_centre: f64,
    pub along_scale: f64,
    pub along_min: f64,
    pub along_max: f64,
    /// The rows the shape term was measured over, when the calibration
    /// says. A summary built by an older tool may not carry it.
    pub along_support: Option<(f64, f64)>,
}

/// Where one line sits at `along` for a target at infinite distance.
pub fn shape_at(fit: &LineFit, along: f64) -> f64 {
    let t = (along - fit.along_centre) / fit.along_scale;
    let mut total = *fit.coefficients.first().unwrap_or(&0.0);
    for (power, coefficient) in fit.coefficients.iter().skip(2).enumerate() {
        total += coefficient * t.powi((power + 1) as i32);
    }
    total
}

/// Where the line is expected at `distance`, at `along`.
pub fn predict_across(fit: &LineFit, distance: f64, along: f64) -> f64 {
    fit.coefficients.get(1).copied().unwrap_or(0.0) / distance + shape_at(fit, along)
}

/// The distance one traced position inverts to, or the reason it does
/// not. The reasons are the gaps in the output, and each is a statement
/// about the data: `row-untraced` is the shape term asked outside the
/// rows it was measured over, `at-asymptote` and `behind-asymptote` are
/// a position no laser plane could produce, and `out-of-range` is a
/// depth the calibration was never fitted near.
pub fn depth_at(
    fit: &LineFit,
    along: f64,
    across: f64,
    range_mm: Option<(f64, f64)>,
) -> Result<f64, String> {
    match depth_of(fit, along, across) {
        Ok(depth) => {
            if let Some((low, high)) = range_mm {
                if depth < low || depth > high {
                    return Err("out-of-range".to_string());
                }
            }
            Ok(depth)
        }
        Err(reason) => Err(reason),
    }
}

/// The distance one traced position inverts to, with no range gate:
/// the same row-support and asymptote checks as `depth_at`, but a
/// depth the calibration was not fitted near still comes back. The
/// reconstruction keeps these as an estimate - a target 20 mm short
/// of the calibration's floor is still 20 mm short, and a gauge that
/// refuses to say so is a gauge that says nothing when it is most
/// needed.
pub fn depth_of(fit: &LineFit, along: f64, across: f64) -> Result<f64, String> {
    if along < fit.along_min || along > fit.along_max {
        return Err("row-untraced".to_string());
    }
    let denominator = across - shape_at(fit, along);
    if denominator.abs() < 1e-9 {
        return Err("at-asymptote".to_string());
    }
    let depth = fit.coefficients.get(1).copied().unwrap_or(0.0) / denominator;
    if !depth.is_finite() || depth <= 0.0 {
        return Err("behind-asymptote".to_string());
    }
    Ok(depth)
}

/// The pinhole parameters the XYZ is computed through, as the
/// calibration carries them.
#[derive(Clone, Debug)]
pub struct Intrinsics {
    pub fx: f64,
    pub fy: f64,
    pub cx: f64,
    pub cy: f64,
    pub width: f64,
    pub height: f64,
}

/// The distances a set of fitted distances will answer for, widened.
/// Shared by the whole-calibration and the per-camera ranges, which
/// are the same rule over different sample sets.
fn range_from_distances(distances: &[f64]) -> Option<(f64, f64)> {
    if distances.is_empty() {
        return None;
    }
    let low = distances[0];
    let high = *distances.last()?;
    if high <= low {
        return None;
    }
    let pad = (high - low) * (RANGE_SLACK - 1.0);
    Some((1.0f64.max(low - pad), high + pad))
}

/// One camera's half of a per-camera calibration: the lines that
/// camera's frames traced, fitted through that camera's own
/// intrinsics. The two cameras of the Pika see the same DOE fan from
/// different angles - up to hundreds of pixels of stereo disparity at
/// bench distances - so their lines cannot share one fit, and a
/// scene's summary (traced from one camera's grid) must be put
/// through the matching camera's half.
#[derive(Clone, Debug)]
pub struct CameraCal {
    pub name: String,
    pub lines: Vec<LineFit>,
    pub intrinsics: Option<Intrinsics>,
    pub distances: Vec<f64>,
}

impl CameraCal {
    /// The distances this camera's half will answer for.
    pub fn supported_range(&self) -> Option<(f64, f64)> {
        range_from_distances(&self.distances)
    }
}

/// A calibration as the JSON file carries it. `load` refuses the same
/// thing `load_calibration` refuses: a file with no `lines` is the
/// record of a run that refused, not a calibration.
#[derive(Clone, Debug)]
pub struct Calibration {
    pub axis: Option<String>,
    pub settings_signature: Option<String>,
    pub lines: Vec<LineFit>,
    pub intrinsics: Option<Intrinsics>,
    /// The distances the fit was sampled at, deduplicated and sorted.
    pub distances: Vec<f64>,
    /// The per-camera halves of a `cameras`-style calibration, empty
    /// for a single blended model. `reconstruct_scene` routes a scene
    /// to one of them; `reconstruct` (one model) ignores them.
    pub cameras: Vec<CameraCal>,
}

fn json_string(value: Option<&Value>) -> Option<String> {
    value.and_then(|v| v.as_str()).map(|s| s.to_string())
}

fn json_finite_array(value: &Value, key: &str) -> Option<Vec<f64>> {
    value
        .get(key)?
        .as_array()
        .map(|items| items.iter().filter_map(|i| i.as_f64()).collect())
}

impl Calibration {
    pub fn from_json(text: &str) -> Result<Calibration, String> {
        let document: Value = serde_json::from_str(text)
            .map_err(|error| format!("the calibration is not valid JSON: {error}"))?;
        Self::from_value(&document)
    }

    pub fn from_value(document: &Value) -> Result<Calibration, String> {
        let lines_value = match document.get("lines") {
            None => {
                return Err("not a depth calibration written by pika_depth.py \
                           (no \"lines\" in it)"
                    .to_string());
            }
            Some(lines) => lines,
        };
        let lines = parse_lines(lines_value);
        let intrinsics = document.get("intrinsics").and_then(parse_intrinsics);
        let mut distances: Vec<f64> = distances_of(document);
        // Python's `sorted({set})`: deduplicated by value, sorted.
        distances.sort_by(|a, b| a.total_cmp(b));
        distances.dedup_by(|a, b| a.to_bits() == b.to_bits());
        let mut cameras = Vec::new();
        for camera in document
            .get("cameras")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default()
        {
            let mut distances: Vec<f64> = distances_of(&camera);
            distances.sort_by(|a, b| a.total_cmp(b));
            distances.dedup_by(|a, b| a.to_bits() == b.to_bits());
            // A camera entry without usable intrinsics is a loader bug,
            // not a camera: an fx of 0 would triangulate every point to
            // zero. Refuse the whole calibration instead.
            let intrinsics = camera
                .get("intrinsics")
                .and_then(parse_intrinsics)
                .filter(|i| i.fx > 0.0 && i.fy > 0.0)
                .ok_or_else(|| {
                    format!(
                        "camera {} has no usable intrinsics",
                        json_string(camera.get("name")).unwrap_or_default()
                    )
                })?;
            cameras.push(CameraCal {
                name: json_string(camera.get("name")).unwrap_or_default(),
                lines: camera.get("lines").map(parse_lines).unwrap_or_default(),
                intrinsics: Some(intrinsics),
                distances,
            });
        }
        Ok(Calibration {
            axis: json_string(document.get("axis")),
            settings_signature: json_string(document.get("settings_signature")),
            lines,
            intrinsics,
            distances,
            cameras,
        })
    }

    /// The distances this calibration will answer for, in millimetres.
    pub fn supported_range(&self) -> Option<(f64, f64)> {
        range_from_distances(&self.distances)
    }
}

/// The `lines` array of a calibration document, blended or per
/// camera: the same line fits in the same shape either way.
fn parse_lines(lines_value: &Value) -> Vec<LineFit> {
    let mut lines = Vec::new();
    for line in lines_value.as_array().unwrap_or(&Vec::new()) {
        let identity = json_string(line.get("identity")).unwrap_or_default();
        let coefficients = json_finite_array(line, "coefficients").unwrap_or_default();
        let support = line
            .get("along_support")
            .and_then(Value::as_array)
            .and_then(|pair| {
                if pair.len() == 2 {
                    Some((pair[0].as_f64()?, pair[1].as_f64()?))
                } else {
                    None
                }
            });
        lines.push(LineFit {
            identity_index: identity_index(&identity),
            identity,
            coefficients,
            along_centre: line
                .get("along_centre")
                .and_then(Value::as_f64)
                .unwrap_or(0.0),
            along_scale: line
                .get("along_scale")
                .and_then(Value::as_f64)
                .unwrap_or(1.0),
            along_min: line
                .get("along_min")
                .and_then(Value::as_f64)
                .unwrap_or(f64::NEG_INFINITY),
            along_max: line
                .get("along_max")
                .and_then(Value::as_f64)
                .unwrap_or(f64::INFINITY),
            along_support: support,
        });
    }
    lines
}

/// The `intrinsics` object of a calibration document.
fn parse_intrinsics(i: &Value) -> Option<Intrinsics> {
    Some(Intrinsics {
        fx: i.get("fx")?.as_f64()?,
        fy: i.get("fy")?.as_f64()?,
        cx: i.get("cx")?.as_f64()?,
        cy: i.get("cy")?.as_f64()?,
        width: i.get("width")?.as_f64()?,
        height: i.get("height")?.as_f64()?,
    })
}

/// The fitted distances of a calibration document, or of one entry
/// of its `cameras` array: whatever `sources` says, unsorted.
fn distances_of(document: &Value) -> Vec<f64> {
    document
        .get("sources")
        .and_then(Value::as_array)
        .map(|sources| {
            sources
                .iter()
                .filter_map(|source| source.get("distance_mm").and_then(Value::as_f64))
                .collect()
        })
        .unwrap_or_default()
}

/// The number in a `line-N` identity, or None if it is not one.
pub fn identity_index(identity: &str) -> Option<i64> {
    identity.rsplit('-').next()?.parse().ok()
}

/// Python's `_usable_distance`: the distance a tape measure could
/// have said. Zero divides the fit by nothing, and a negative or a
/// nan turns the slope's sign over; distances are typed by hand, so
/// all three are reachable from a command line.
pub fn usable_distance(distance: f64) -> Option<f64> {
    if distance.is_finite() && distance > 0.0 {
        Some(distance)
    } else {
        None
    }
}

/// Do a scene's settings agree with a calibration's, on what both
/// report? A live read-back carries only the properties this session
/// probed, a strict subset of a recorded dump, so the two agree when
/// the preset is the same and every property both report carries the
/// same value. A property only one side reports is not a settings
/// change, it is a property the other never looked at. But one side
/// reporting properties and the other none at all leaves nothing in
/// common to confirm the same experiment - that is not a match.
pub fn settings_match(scene: Option<&str>, calibration: Option<&str>) -> bool {
    let (scene, calibration) = match (scene, calibration) {
        (None, None) => return true,
        (None, _) | (_, None) => return false,
        (Some(a), Some(b)) => (a, b),
    };
    let (Ok(scene), Ok(calibration)) = (
        serde_json::from_str::<Value>(scene),
        serde_json::from_str::<Value>(calibration),
    ) else {
        // Python's fallback for anything that is not JSON: compare raw.
        return scene == calibration;
    };
    if scene.get("preset") != calibration.get("preset") {
        return false;
    }
    let empty = serde_json::Map::new();
    let scene_read = scene
        .get("as_read_back")
        .and_then(Value::as_object)
        .unwrap_or(&empty);
    let calibration_read = calibration
        .get("as_read_back")
        .and_then(Value::as_object)
        .unwrap_or(&empty);
    let shared: Vec<&str> = scene_read
        .keys()
        .map(String::as_str)
        .filter(|key| calibration_read.contains_key(*key))
        .collect();
    if shared.is_empty() {
        return scene_read.is_empty() && calibration_read.is_empty();
    }
    shared.iter().all(|key| {
        // IR exposure (2026) is exempt from the equality: operator
        // decision 2026-12-05. The scene's light tracks the
        // exposure slider on this unit, the slider is a working
        // control (BENCH-02 fitted and validated a whole depth
        // fit at exposure 300), and locking scenes to the
        // calibration's exposure would lock out the only light
        // knob this hardware has. The exemption is from the
        // equality, not a claim of exposure immunity - BENCH-09
        // measures that. The gate still separates experiments on
        // the preset and on every emitter gate both sides report.
        *key == "2026" || scene_read.get(*key) == calibration_read.get(*key)
    })
}

/// A traced line as the reconstruction sees it: its rank, its refined
/// positions, and the middle the tracer carries for matching.
#[derive(Clone, Debug)]
pub struct TrackedLine {
    pub id: usize,
    /// The refined per-row positions, (along, across) - the prototype's
    /// `rows`, which for the curve tracer are its points.
    pub rows: Vec<(f64, f64)>,
    pub mid: f64,
    pub mid_along: f64,
}

fn tracked_lines(summary: &SceneSummary) -> Vec<TrackedLine> {
    use crate::pika_summary::SummaryTrack;
    summary
        .tracks
        .iter()
        .map(|(track, _repeat)| match track {
            SummaryTrack::Band(band) => TrackedLine {
                id: band.id,
                rows: band.rows.clone(),
                mid: band.mid,
                mid_along: band.mid_along,
            },
            SummaryTrack::Curve(curve) => TrackedLine {
                id: curve.id,
                rows: curve.points.clone(),
                mid: curve.mid,
                mid_along: curve.mid_along,
            },
        })
        .collect()
}

/// One (along, across) point standing for a traced line in matching.
/// The tracer carries a `mid` and a `mid_along` for exactly this; a
/// track without usable ones is read from the middle of its rows.
fn track_representative(track: &TrackedLine) -> Option<(f64, f64)> {
    if track.mid_along.is_finite() && track.mid.is_finite() {
        return Some((track.mid_along, track.mid));
    }
    if let Some(&(along, across)) = track.rows.get(track.rows.len() / 2) {
        if along.is_finite() && across.is_finite() {
            return Some((along, across));
        }
    }
    None
}

/// The narrowest gap between neighbouring lines' asymptotes, over the
/// rows every line was fitted across. Half of it is how far a traced
/// line may sit from the calibration line it is matched to before it
/// is more likely that line's neighbour: the lines are evenly spaced,
/// so a match further than half the gap has crossed the midpoint
/// between two lines.
pub fn min_line_spacing(lines: &[LineFit]) -> Option<f64> {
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
        let along = low + (high - low) * step as f64 / steps as f64;
        let mut positions: Vec<f64> = lines.iter().map(|line| shape_at(line, along)).collect();
        positions.sort_by(|a, b| a.total_cmp(b));
        for pair in positions.windows(2) {
            let gap = pair[1] - pair[0];
            if narrowest.map_or(true, |n| gap < n) {
                narrowest = Some(gap);
            }
        }
    }
    narrowest
}

/// The calibration lines in the order both the DP and the anchor walk
/// want: by numeric identity, ties by string.
fn ordered_lines(lines: &[LineFit]) -> Vec<&LineFit> {
    let mut ordered: Vec<&LineFit> = lines.iter().collect();
    ordered.sort_by(|a, b| {
        (a.identity_index.unwrap_or(0), &a.identity)
            .cmp(&(b.identity_index.unwrap_or(0), &b.identity))
    });
    ordered
}

/// Assign each traced line to a calibration line when the distance is
/// known: a small dynamic program, not a search over anchors. Every
/// calibration line has a predicted position at the taped distance,
/// and the traced lines keep their left-to-right order; the DP walks
/// them in that order and either skips a calibration line (it was not
/// visible) or matches the next traced line to it, paying the column
/// residual. A match outside the tolerance is not allowed at all, so
/// a line that moved up a rank cannot be quietly matched to the wrong
/// physical line.
///
/// Returns the assignment when every traced line can be placed, or
/// None when one cannot. None is not a reason to trust the rank; it
/// means the geometry does not support a position assignment.
fn assign_tracks_to_lines(
    tracks: &[TrackedLine],
    ordered: &[&LineFit],
    distance: f64,
    tolerance: f64,
) -> Option<Vec<(usize, Option<String>)>> {
    struct Representative {
        across: f64,
        along: f64,
        index: usize,
    }
    let mut representatives = Vec::new();
    for (index, track) in tracks.iter().enumerate() {
        if track.rows.is_empty() {
            continue;
        }
        if let Some((along, across)) = track_representative(track) {
            representatives.push(Representative {
                across,
                along,
                index,
            });
        }
    }
    if representatives.is_empty() || representatives.len() > ordered.len() {
        return None;
    }
    representatives.sort_by(|a, b| a.across.total_cmp(&b.across));
    let count = representatives.len();
    let slots = ordered.len();
    let inf = f64::INFINITY;
    let mut cost = vec![vec![inf; slots + 1]; count + 1];
    // parent[row][slot] = (previous row, previous slot, matched line
    // index or None). The slot-0 row is unreachable by construction;
    // Python leaves those parents None, and a backtrack that reaches
    // one fails the same way.
    let mut parent: Vec<Vec<Option<(usize, usize, Option<usize>)>>> =
        vec![vec![None; slots + 1]; count + 1];
    for slot in 0..=slots {
        cost[0][slot] = 0.0;
        if slot > 0 {
            parent[0][slot] = Some((0, slot - 1, None));
        }
    }
    for row in 1..=count {
        let representative = &representatives[row - 1];
        for slot in 1..=slots {
            let mut best = cost[row][slot - 1];
            let mut choice = Some((row, slot - 1, None));
            let predicted = predict_across(ordered[slot - 1], distance, representative.along);
            let residual = (representative.across - predicted).abs();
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
    let mut matched: BTreeMap<usize, String> = BTreeMap::new();
    let mut row = count;
    let mut slot = slots;
    while row > 0 {
        let Some((previous_row, previous_slot, line_index)) = parent[row][slot] else {
            return None;
        };
        if let Some(line_index) = line_index {
            matched.insert(
                representatives[row - 1].index,
                ordered[line_index].identity.clone(),
            );
        }
        row = previous_row;
        slot = previous_slot;
    }
    if matched.len() != tracks.len() {
        return None;
    }
    // Python returns the pairs in the caller's track order here.
    Some(
        (0..tracks.len())
            .map(|index| (index, matched.get(&index).cloned()))
            .collect(),
    )
}

/// Assign each traced line to a calibration line by position, not by
/// rank. When no distance is known the lines still keep their order
/// and share one parallax offset (B/d), so an order-preserving walk
/// with one global offset recovers the assignment; the offset is what
/// disambiguates a uniform one-line shift, because a shifted
/// assignment implies a depth outside the supported range.
///
/// Returns the assignment (some identities may be None) when a
/// position assignment exists at all, or None when none does.
pub fn match_tracks_to_lines(
    tracks: &[TrackedLine],
    lines: &[LineFit],
    range_mm: (f64, f64),
    distance_mm: Option<f64>,
) -> Option<Vec<(usize, Option<String>)>> {
    let ordered = ordered_lines(lines);
    let mut representatives = Vec::new();
    for (index, track) in tracks.iter().enumerate() {
        if track.rows.is_empty() {
            continue;
        }
        if let Some((along, across)) = track_representative(track) {
            representatives.push((across, along, index));
        }
    }
    if ordered.len() < 2 || representatives.is_empty() {
        return None;
    }
    let narrowest = min_line_spacing(lines)?;
    if narrowest == 0.0 {
        return None;
    }
    let tolerance = narrowest * MATCH_TOLERANCE_FRACTION;
    if let Some(distance) = distance_mm.and_then(|d| usable_distance(d)) {
        // Python returns the DP's answer whether or not it succeeded:
        // a known distance is a stronger claim than the anchor walk,
        // and a DP failure is not retried with a weaker method.
        return assign_tracks_to_lines(tracks, &ordered, distance, tolerance);
    }
    representatives.sort_by(|a, b| a.0.total_cmp(&b.0));
    let mut best: Option<(usize, f64, Vec<(usize, Option<String>)>)> = None;
    for anchor in 0..ordered.len() {
        let (first_across, first_along, _index) = representatives[0];
        let offset = first_across - shape_at(ordered[anchor], first_along);
        if !offset.is_finite() || offset == 0.0 {
            continue;
        }
        // Python's pairs list keeps the sorted-by-across order here,
        // not the caller's track order, and the point loop below
        // iterates pairs, not tracks. A caller that zipped pairs with
        // tracks would pair the wrong line with the wrong fit.
        let mut index = anchor;
        let mut assignment: Vec<(usize, Option<String>)> = Vec::new();
        let mut residual = 0.0;
        let mut implied: Vec<f64> = Vec::new();
        for &(across, along, track_index) in &representatives {
            while index < ordered.len()
                && shape_at(ordered[index], along) + offset < across - tolerance
            {
                index += 1;
            }
            if index < ordered.len()
                && (shape_at(ordered[index], along) + offset - across).abs() <= tolerance
            {
                residual += (shape_at(ordered[index], along) + offset - across).abs();
                implied.push(ordered[index].coefficients.get(1).copied().unwrap_or(0.0) / offset);
                assignment.push((track_index, Some(ordered[index].identity.clone())));
                index += 1;
            } else {
                assignment.push((track_index, None));
            }
        }
        if implied.is_empty() {
            continue;
        }
        implied.sort_by(|a, b| a.total_cmp(b));
        let median = implied[implied.len() / 2];
        if !(range_mm.0 <= median && median <= range_mm.1) {
            continue;
        }
        let matched = assignment.iter().filter(|(_i, id)| id.is_some()).count();
        let candidate = (matched, -residual, assignment);
        let take = match &best {
            None => true,
            Some(previous) => (candidate.0, candidate.1) > (previous.0, previous.1),
        };
        if take {
            best = Some((candidate.0, candidate.1, candidate.2));
        }
    }
    let (_matched, _residual, assignment) = best?;
    Some(assignment)
}

/// Step 10: per-track identity at the track's own depth.
///
/// One frame can hold two surfaces - a wall at 332 mm and the desk a
/// ball sits on at 270 mm - and both carry legal instances of the
/// SAME fan lines. A point's own depth cannot say which line it is:
/// with depth free every line hypothesis fits the points equally
/// well, and a track on line j at depth d sits at exactly the image
/// position of line j+1 at the alias depth 1/d' = 1/d +
/// spacing/|c1|. What separates the surfaces is that the points of
/// ONE surface share ONE parallax offset from their lines' grids, so
/// the decode runs the order-preserving walk repeatedly, one surface
/// per round, at a tolerance tighter than the half-spacing the
/// single-surface walk uses: the wall's tracks leave the desk's arcs
/// outside a tight gate and vice versa.

/// Residual a multi-surface round tolerates, in px. Smaller than the
/// half-spacing the single-surface walk uses, larger than the drift
/// measured on real bench surfaces (a desk arc drifted 17 px over
/// 290 rows; a tilted wall spread 16 px of c1/d across seven lines).
/// Surfaces closer in depth than this round together, which is the
/// honest limit of the separation.
pub const SURFACE_MATCH_TOLERANCE_PX: f64 = 20.0;

/// How far ABOVE the supported range a round's median implied depth
/// may sit and still be matched. Matching-only, and one-sided on
/// purpose: a wall at 332 mm against a range ending at 330 must
/// still be NAMED (naming it is what lets the surfaces after it
/// decode), while its points stay honestly out-of-range at the point
/// gate. The floor is NOT relaxed: the line/depth alias
/// (line j at d sits exactly where line j+1 sits at 1/d' = 1/d +
/// spacing/|c1|) always lands CLOSER than the surface it aliases, so
/// a below-the-floor median is exactly the aliasing the range gate
/// exists to stop. A nearer surface still decodes when its median
/// is inside the range proper - a ball at 165 mm against a floor of
/// 120 decodes fine - it just gets no invented slack of its own.
pub const SURFACE_RANGE_SLACK: f64 = 1.25;

/// Two candidate surfaces whose total residual differs by less than
/// this are not separated by residual - the line/depth alias is
/// geometrically near-exact - and the candidate nearer the surfaces
/// already decoded wins. Documented bias: a foreground object at
/// exactly its alias depth relative to a decoded surface cannot be
/// told from that alias by one view at all; only the two-channel
/// stereo gate (Milestone 12 item 7) can.
pub const SURFACE_RESIDUAL_TIE_PX: f64 = 5.0;

/// When the scene carries an operator tape reading, a round's candidates
/// are separated by |median - tape| instead of by residual: the
/// constant-depth surface hypothesis cannot tell a wrapped ball's arc
/// from its own alias (the locus is not constant-depth, and the alias
/// sits inside the supported range - bench07-rerun-4, 2026-12-06), but
/// the tape reading says where the foreground object is. The tie band
/// is the wrap's half-spread plus the calibration's own error.
pub const SURFACE_TAPE_TIE_MM: f64 = 30.0;

/// Surfaces one scene may be built from before the decode gives up.
/// Bench scenes so far: wall + desk + ball = 3.
pub const MAX_SURFACE_ROUNDS: usize = 5;

/// One round of the multi-surface walk: an order-preserving assignment
/// of the remaining tracks at one shared offset, and the median depth
/// that offset implies.
struct SurfaceRound {
    matched: usize,
    /// The score the round's candidates are separated by: residual,
    /// or |median - tape| when the scene carries a tape reading.
    secondary: f64,
    median: f64,
    assignment: BTreeMap<usize, String>,
}

fn surface_prior_gap(median: f64, prior: Option<(f64, f64)>) -> f64 {
    match prior {
        None => 0.0,
        Some((low, high)) => {
            if median < low {
                low - median
            } else if median > high {
                median - high
            } else {
                0.0
            }
        }
    }
}

/// One order-preserving walk over `tracks` (already restricted to the
/// still-undecoded ones) at one shared offset, gated to `gate`.
/// `prior` is the depth interval already decoded in this scene; it
/// only separates candidates whose residuals tie.
fn walk_one_surface(
    tracks: &[(usize, &TrackedLine)],
    ordered: &[&LineFit],
    tolerance: f64,
    gate: (f64, f64),
    prior: Option<(f64, f64)>,
    tape_mm: Option<f64>,
) -> Option<SurfaceRound> {
    let mut representatives: Vec<(f64, f64, usize)> = Vec::new();
    for (index, track) in tracks {
        let point = track_representative(track)?;
        representatives.push((point.1, point.0, *index));
    }
    if representatives.is_empty() || ordered.len() < 2 {
        return None;
    }
    representatives.sort_by(|a, b| a.0.total_cmp(&b.0));
    let mut best: Option<SurfaceRound> = None;
    for anchor in 0..ordered.len() {
        let (first_across, first_along, _) = representatives[0];
        // The depth-parameterised prediction (line j at shape_at(j) +
        // B_j/d) runs only for scenes that carry a tape reading: it is
        // the configuration the taped bench procedure needs
        // (bench07-rerun-4, 2026-12-06 - the shared-offset walk drops
        // the arc tracks there), and without a tape the identity of a
        // wrapped ball is under-determined anyway, so every untaped
        // control stays on the historical shared-offset walk
        // bit-for-bit (rerun-1, flat-250, the m5 fixtures).
        let offset = first_across - shape_at(ordered[anchor], first_along);
        if !offset.is_finite() || offset == 0.0 {
            continue;
        }
        let parameterised = matches!(tape_mm, Some(t) if t.is_finite());
        let distance = if parameterised {
            let d = ordered[anchor].coefficients[1] / offset;
            if !d.is_finite() || d <= 0.0 {
                continue;
            }
            d
        } else {
            0.0
        };
        let mut index = anchor;
        let mut assignment: BTreeMap<usize, String> = BTreeMap::new();
        let mut residual = 0.0f64;
        let mut implied: Vec<f64> = Vec::new();
        for (across, along, track_index) in &representatives {
            let pred = |j: usize| -> f64 {
                if parameterised {
                    shape_at(ordered[j], *along) + ordered[j].coefficients[1] / distance
                } else {
                    shape_at(ordered[j], *along) + offset
                }
            };
            while index < ordered.len() && pred(index) < *across - tolerance {
                index += 1;
            }
            if index < ordered.len() && (pred(index) - *across).abs() <= tolerance {
                residual += (pred(index) - *across).abs();
                if parameterised {
                    implied.push(distance);
                } else {
                    implied.push(ordered[index].coefficients[1] / offset);
                }
                assignment.insert(*track_index, ordered[index].identity.clone());
                index += 1;
            }
        }
        if implied.is_empty() {
            continue;
        }
        implied.sort_by(|a, b| a.total_cmp(b));
        let median = implied[implied.len() / 2];
        if !(gate.0 <= median && median <= gate.1) {
            continue;
        }
        let (secondary, tie) = match tape_mm {
            Some(t) if t.is_finite() => ((median - t).abs(), SURFACE_TAPE_TIE_MM),
            _ => (residual, SURFACE_RESIDUAL_TIE_PX),
        };
        let candidate = SurfaceRound {
            matched: assignment.len(),
            secondary,
            median,
            assignment,
        };
        let take = match &best {
            None => true,
            Some(current) => {
                if candidate.matched != current.matched {
                    candidate.matched > current.matched
                } else if (candidate.secondary - current.secondary).abs() > tie {
                    candidate.secondary < current.secondary
                } else {
                    surface_prior_gap(candidate.median, prior)
                        < surface_prior_gap(current.median, prior)
                }
            }
        };
        if take {
            best = Some(candidate);
        }
    }
    best
}

/// Match every track that can be matched, surfaces one round at a
/// time. Returns a full assignment (one identity per track) only when
/// every track got one, so a single-surface scene takes exactly the
/// historical path and every refusal and rank-fallback path is what
/// it was before.
pub fn match_tracks_multi_surface(
    tracks: &[TrackedLine],
    lines: &[LineFit],
    range_mm: (f64, f64),
    distance_mm: Option<f64>,
    tape_mm: Option<f64>,
) -> Option<Vec<(usize, Option<String>)>> {
    // One surface at the depth the scene already claims (or the plain
    // anchor walk): the whole historical path, unchanged, for every
    // scene it can place.
    if let Some(strict) = match_tracks_to_lines(tracks, lines, range_mm, distance_mm) {
        if strict.iter().all(|(_index, identity)| identity.is_some()) {
            return Some(strict);
        }
    }
    // It could not place every track: the scene holds more than one
    // surface, or something that is not a line at all. Start over
    // from no assignment and decode one surface per round. Partial
    // credit from the strict walk is deliberately not committed:
    // its half-spacing tolerance lets a nearer surface's tracks join
    // the wall's offset 30 px away and misname them.
    let ordered = ordered_lines(lines);
    let narrowest = min_line_spacing(lines)?;
    let tolerance = SURFACE_MATCH_TOLERANCE_PX.min(narrowest * 0.5);
    let gate = (range_mm.0, range_mm.1 * SURFACE_RANGE_SLACK);
    let mut remaining: Vec<(usize, &TrackedLine)> = tracks
        .iter()
        .enumerate()
        .filter(|(_index, track)| !track.rows.is_empty() && track_representative(track).is_some())
        .collect();
    let mut decoded: BTreeMap<usize, String> = BTreeMap::new();
    let mut surfaces: Vec<f64> = Vec::new();
    for _ in 0..MAX_SURFACE_ROUNDS {
        if remaining.is_empty() {
            break;
        }
        let prior = if surfaces.is_empty() {
            None
        } else {
            Some((
                surfaces.iter().cloned().fold(f64::INFINITY, f64::min),
                surfaces.iter().cloned().fold(f64::NEG_INFINITY, f64::max),
            ))
        };
        let Some(round) = walk_one_surface(&remaining, &ordered, tolerance, gate, prior, tape_mm)
        else {
            // This surface placed nothing. Keep what the earlier
            // rounds placed; the rest drops (fix 2).
            break;
        };
        for (index, identity) in &round.assignment {
            decoded.insert(*index, identity.clone());
        }
        surfaces.push(round.median);
        remaining.retain(|(index, _track)| !decoded.contains_key(index));
    }
    if !remaining.is_empty() && decoded.is_empty() {
        // No surface placed anything: the historical all-or-nothing
        // answer, so the rank fallback and the refusal paths stay
        // exactly what they were.
        return None;
    }
    Some(
        (0..tracks.len())
            .map(|index| {
                (
                    index,
                    if tracks[index].rows.is_empty() {
                        None
                    } else {
                        decoded.get(&index).cloned()
                    },
                )
            })
            .collect(),
    )
}

/// One reconstructed position, in the form the depth fit and the
/// tools read.
#[derive(Clone, Debug)]
pub struct ReconPoint {
    pub identity: String,
    /// The traced fragment (track) this point came from - the tracer's
    /// own id, unique within the scene (tracks are numbered in order of
    /// their middle). One line can be fed by several fragments landing on
    /// different surfaces, so this lets a consumer split a line's points
    /// back into the fragments that made them. The bucket's "internal
    /// motion" is lines whose fragments hop between surfaces while the
    /// single reported mean sits between them (progress.md 2026-12-07).
    pub track_id: usize,
    pub along: f64,
    pub across: f64,
    pub row: f64,
    pub column: f64,
    pub depth_mm: f64,
    pub within_row_support: bool,
    pub source: String,
    pub xyz: Option<(f64, f64, f64)>,
    pub distance_error_mm: Option<f64>,
}

#[derive(Clone, Debug)]
pub struct Rejection {
    pub identity: Option<String>,
    pub along: f64,
    pub across: f64,
    pub reason: String,
}

#[derive(Clone, Debug)]
pub struct Matching {
    pub traced: usize,
    pub fitted: usize,
    pub matched: usize,
    pub by_position: bool,
    /// Tracks position matching could not place (fix 2): kept out of
    /// the cloud, reported here so the drop is visible instead of a
    /// whole-scene refusal.
    pub dropped: usize,
    /// The traced identities that dropped, sorted and deduplicated.
    pub dropped_ids: Vec<String>,
}

/// The reconstruction of one scene. `status` is `not-fitted`,
/// `refused`, `no-points` or `reconstructed`; `matching` is present
/// except on the two refusal paths, as in the prototype.
#[derive(Clone, Debug)]
pub struct Reconstruction {
    pub status: String,
    pub points: Vec<ReconPoint>,
    pub rejected: Vec<Rejection>,
    pub counts: BTreeMap<String, usize>,
    pub problems: Vec<String>,
    pub matching: Option<Matching>,
    /// Whether the tape distance was given at all - the difference
    /// between `distance_error_mm` meaning "not measured" and meaning
    /// "measured and exact".
    pub distance_given: bool,
    /// The depths the inverter produced for samples whose only fault
    /// was the range gate - finite, positive, in front of the camera,
    /// just outside the fitted distances. These are not points (the
    /// calibration makes no promise of accuracy away from where it
    /// was fitted) but they are a distance estimate, and the operator
    /// holding a wall at 160 mm under an 180 mm floor is owed the
    /// number rather than a blank gauge.
    pub depth_estimates: Vec<f64>,
    /// For a `cameras`-style calibration: which camera's half the
    /// scene was put through. None for a blended single-model
    /// calibration, and the key is absent from the report there.
    pub camera: Option<String>,
}

/// A reconstructed position, in millimetres in the depth camera's
/// frame. The axis matters and is not cosmetic: `along` is a row for
/// lines running top to bottom and a column for lines running left to
/// right, and swapping fx/fy and cx/cy against it puts a horizontal
/// scale on the vertical axis.
pub fn to_xyz(
    intrinsics: &Intrinsics,
    axis: &str,
    along: f64,
    across: f64,
    depth: f64,
) -> (f64, f64, f64) {
    let (row, column) = if axis == "vertical" {
        (along, across)
    } else {
        (across, along)
    };
    (
        (column - intrinsics.cx) * depth / intrinsics.fx,
        (row - intrinsics.cy) * depth / intrinsics.fy,
        depth,
    )
}

/// Python's `{:.6g}`: six significant digits, switching to exponent
/// notation outside the range where the decimal point stays near the
/// number. The only place this reaches a user is a calibration whose
/// focal length is not a number, but that message gets compared in
/// tests, so it is worth getting right.
fn format_g(value: f64) -> String {
    if !value.is_finite() {
        return value.to_string();
    }
    if value == 0.0 {
        return "0".to_string();
    }
    let exponent = value.abs().log10().floor();
    if exponent >= -4.0 && exponent < 6.0 {
        let decimals = (5 - exponent as i64).max(0) as usize;
        let mut text = format!("{value:.*}", decimals);
        if text.contains('.') {
            while text.ends_with('0') {
                text.pop();
            }
            if text.ends_with('.') {
                text.pop();
            }
        }
        text
    } else {
        let expanded = format!("{value:e}");
        let (mantissa, exponent_text) = expanded.split_once('e').unwrap();
        let mut mantissa = mantissa.to_string();
        if mantissa.contains('.') {
            while mantissa.ends_with('0') {
                mantissa.pop();
            }
            if mantissa.ends_with('.') {
                mantissa.pop();
            }
        }
        let exponent: i64 = exponent_text.parse().unwrap_or(0);
        format!(
            "{mantissa}e{}{:02}",
            if exponent < 0 { '-' } else { '+' },
            exponent.abs()
        )
    }
}

/// Why these intrinsics do not describe this frame, as a list of
/// strings. Intrinsics for a different frame size are not the same
/// camera: cx and cy are measured from a corner.
pub fn check_intrinsics(intrinsics: &Intrinsics, width: usize, height: usize) -> Vec<String> {
    let mut problems = Vec::new();
    if (intrinsics.width as i64, intrinsics.height as i64) != (width as i64, height as i64) {
        problems.push(format!(
            "the intrinsics were read at {}x{} and this recording is {}x{}",
            intrinsics.width as i64, intrinsics.height as i64, width, height
        ));
    }
    for (key, value) in [("fx", intrinsics.fx), ("fy", intrinsics.fy)] {
        if value <= 0.0 {
            problems.push(format!(
                "{key} is {}, which is not a focal length",
                format_g(value)
            ));
        }
    }
    problems
}

fn plural(count: usize) -> &'static str {
    if count == 1 { "" } else { "s" }
}

/// Reconstruct one summarized scene through one calibration.
///
/// `distance_mm` is the tape reading for this scene, when there is
/// one. It is not used to reconstruct anything; it is what the
/// per-point error is measured against, and it is what lets the
/// position assignment run the dynamic program rather than the
/// anchor walk. A scene with no tape reading still reconstructs.
pub fn reconstruct(
    summary: &SceneSummary,
    calibration: &Calibration,
    distance_mm: Option<f64>,
    frame: Option<(usize, usize)>,
    source: &str,
    settings_signature: Option<&str>,
) -> Reconstruction {
    let refuse = |problems: Vec<String>| Reconstruction {
        status: "refused".to_string(),
        points: Vec::new(),
        rejected: Vec::new(),
        counts: BTreeMap::new(),
        problems,
        matching: None,
        distance_given: distance_mm.is_some(),
        depth_estimates: Vec::new(),
        camera: None,
    };
    if calibration.lines.is_empty() {
        return Reconstruction {
            status: "not-fitted".to_string(),
            points: Vec::new(),
            rejected: Vec::new(),
            counts: BTreeMap::new(),
            problems: vec![
                "the calibration has no fitted line to put a position through".to_string(),
            ],
            matching: None,
            distance_given: distance_mm.is_some(),
            depth_estimates: Vec::new(),
            camera: None,
        };
    }
    let axis = if summary.line_axis.is_empty() {
        "horizontal".to_string()
    } else {
        summary.line_axis.clone()
    };
    let mut problems = Vec::new();
    if Some(axis.as_str()) != calibration.axis.as_deref() {
        problems.push(format!(
            "this scene traces its lines along {axis} and the calibration was \
             fitted on {}, so along and across are each other",
            calibration.axis.as_deref().unwrap_or("None")
        ));
    }
    if !settings_match(
        settings_signature,
        calibration.settings_signature.as_deref(),
    ) {
        problems.push(format!(
            "this scene was taken at different device settings than the \
             calibration ({} against {})",
            settings_signature.unwrap_or("unreadable"),
            calibration
                .settings_signature
                .as_deref()
                .unwrap_or("unreadable")
        ));
    }
    let tracks = tracked_lines(summary);
    let limits = calibration.supported_range();
    // A calibration with no fitted distances cannot place anything; the
    // prototype would raise trying to unpack the range. Refusing via
    // the matching path reaches the same "no line can be trusted"
    // problem instead of crashing, which is the better failure for a
    // file the tools did not write.
    let matcher = limits.and_then(|limits| {
        match_tracks_multi_surface(&tracks, &calibration.lines, limits, distance_mm, None).or_else(
            || {
                // Partial credit for the refusal text: the single-surface
                // walk's partial assignment is what the old message named.
                match_tracks_to_lines(&tracks, &calibration.lines, limits, distance_mm)
            },
        )
    });
    // `by_position` reports what the matcher achieved, before any rank
    // fallback replaced a partial answer. Fix 2 (operator decision
    // 2026-12-06): a partial assignment is kept and its unplaced
    // tracks are reported as dropped; a matcher that placed nothing is
    // discarded exactly as before, so the rank fallback and the
    // refusal paths are unchanged for a scene that cannot be placed.
    let matched_by_position = matcher
        .as_ref()
        .is_some_and(|pairs| pairs.iter().all(|(_index, identity)| identity.is_some()));
    let partial = matcher.is_some()
        && !matched_by_position
        && matcher
            .as_ref()
            .is_some_and(|pairs| pairs.iter().any(|(_index, identity)| identity.is_some()));
    let mut traced_ranks: Vec<String> = tracks
        .iter()
        .map(|track| format!("line-{}", track.id))
        .collect();
    traced_ranks.sort();
    traced_ranks.dedup();
    let mut fitted_names: Vec<String> = calibration
        .lines
        .iter()
        .map(|l| l.identity.clone())
        .collect();
    fitted_names.sort();
    let mut rank_used = false;
    let pairs = if matched_by_position {
        matcher.clone().unwrap_or_default()
    } else if traced_ranks == fitted_names {
        // The ranks name the fitted lines after all: replace the whole
        // matching, in track order, exactly as the prototype does.
        rank_used = true;
        tracks
            .iter()
            .enumerate()
            .map(|(index, track)| (index, Some(format!("line-{}", track.id))))
            .collect()
    } else if !partial {
        (0..tracks.len()).map(|index| (index, None)).collect()
    } else {
        // Fix 2: keep the partial assignment the matcher produced.
        matcher.clone().unwrap_or_default()
    };
    let unfitted: Vec<String> = traced_ranks
        .iter()
        .filter(|rank| !fitted_names.contains(rank))
        .cloned()
        .collect();
    if !matched_by_position && !rank_used && !partial {
        if !unfitted.is_empty() {
            problems.push(format!(
                "this scene traced {}, which the calibration has no fit for \
                 (it was fitted on {})",
                unfitted.join(", "),
                fitted_names.join(", ")
            ));
        } else if !tracks.is_empty() {
            problems.push(format!(
                "this scene traced {} laser line{}, but position matching could \
                 not place every one of them on the calibration ({} fitted), and \
                 its ranks ({}) are not the calibration{}, so no line can be \
                 trusted",
                tracks.len(),
                plural(tracks.len()),
                calibration.lines.len(),
                traced_ranks.join(", "),
                if calibration.lines.len() == 1 {
                    ""
                } else {
                    "'s"
                }
            ));
        }
    }
    if let (Some(intrinsics), Some((width, height))) = (&calibration.intrinsics, frame) {
        problems.extend(check_intrinsics(intrinsics, width, height));
    }
    if !problems.is_empty() {
        return refuse(problems);
    }
    let mut points = Vec::new();
    let mut rejected = Vec::new();
    let mut depth_estimates: Vec<f64> = Vec::new();
    for (track_index, identity) in pairs.iter() {
        let track = &tracks[*track_index];
        let Some(id) = identity else {
            // A dropped track (fix 2): counted in the matching's
            // 'dropped', not as a rejected position - it never had a
            // depth to invert.
            continue;
        };
        let fit = calibration.lines.iter().find(|line| &line.identity == id);
        for &(along, across) in &track.rows {
            if !along.is_finite() || !across.is_finite() {
                continue;
            }
            let Some(fit) = fit else {
                rejected.push(Rejection {
                    identity: Some(id.clone()),
                    along,
                    across,
                    reason: "unknown-line".to_string(),
                });
                continue;
            };
            let depth = match depth_of(fit, along, across) {
                Ok(depth) => {
                    let outside = limits.is_some_and(|(low, high)| depth < low || depth > high);
                    if outside {
                        depth_estimates.push(depth);
                        rejected.push(Rejection {
                            identity: Some(id.clone()),
                            along,
                            across,
                            reason: "out-of-range".to_string(),
                        });
                        continue;
                    }
                    depth
                }
                Err(reason) => {
                    rejected.push(Rejection {
                        identity: Some(id.clone()),
                        along,
                        across,
                        reason,
                    });
                    continue;
                }
            };
            let within_row_support = match fit.along_support {
                None => true,
                Some((low, high)) => low <= along && along <= high,
            };
            let point_axis = axis == "vertical";
            let mut point = ReconPoint {
                identity: fit.identity.clone(),
                track_id: track.id,
                along,
                across,
                row: if point_axis { along } else { across },
                column: if point_axis { across } else { along },
                depth_mm: depth,
                within_row_support,
                source: source.to_string(),
                xyz: None,
                distance_error_mm: distance_mm.map(|d| depth - d),
            };
            if let Some(intrinsics) = &calibration.intrinsics {
                point.xyz = Some(to_xyz(intrinsics, &axis, along, across, depth));
            }
            points.push(point);
        }
    }
    let mut counts: BTreeMap<String, usize> = BTreeMap::new();
    for rejection in &rejected {
        *counts.entry(rejection.reason.clone()).or_default() += 1;
    }
    let estimate_text = |limits: Option<(f64, f64)>| -> String {
        if depth_estimates.is_empty() {
            return String::new();
        }
        let mut sorted = depth_estimates.clone();
        sorted.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        let middle = sorted[sorted.len() / 2];
        let _ = limits;
        format!("; the middle of those positions inverts at about {middle:.0} mm")
    };
    let matched = pairs.iter().filter(|(_index, id)| id.is_some()).count();
    // Fix 2's drop report: tracks with a representative that no surface
    // placed. Tracks without a representative were never candidates, so
    // they are not drops - the prototype's assignment leaves them out.
    let dropped_tracks: Vec<usize> = pairs
        .iter()
        .filter(|(index, id)| {
            id.is_none()
                && !tracks[*index].rows.is_empty()
                && track_representative(&tracks[*index]).is_some()
        })
        .map(|(index, _)| *index)
        .collect();
    let dropped = dropped_tracks.len();
    let mut dropped_ids: Vec<String> = dropped_tracks
        .iter()
        .map(|index| format!("line-{}", tracks[*index].id))
        .collect();
    dropped_ids.sort();
    dropped_ids.dedup();
    let dropped_ids_text = if dropped_ids.is_empty() {
        "none".to_string()
    } else {
        dropped_ids.join(", ")
    };
    let matching = Matching {
        traced: tracks.len(),
        fitted: calibration.lines.len(),
        matched,
        by_position: matched_by_position,
        dropped,
        dropped_ids,
    };
    if points.is_empty() && !rejected.is_empty() {
        let reasons = counts
            .iter()
            .map(|(reason, n)| format!("{n} {reason}"))
            .collect::<Vec<_>>()
            .join(", ");
        let detail = if matched_by_position {
            let (low, high) = limits.unwrap_or((0.0, 0.0));
            format!(
                "the traced lines were matched to the calibration by position \
                 ({matched} of {}) matched, so this is not a rank that moved: \
                 every position inverted outside the supported range, and the \
                 target is outside the {}-{} mm the calibration was fitted for{}",
                tracks.len(),
                low as i64,
                high as i64,
                estimate_text(limits)
            )
        } else if rank_used {
            // Rank first: when the ranks name the fitted lines, the rank
            // assignment replaced the partial matcher's, so the drop
            // report does not belong in this message.
            let (low, high) = limits.unwrap_or((0.0, 0.0));
            format!(
                "this scene traced the same ranks as the calibration ({} \
                 lines), so the ranks name the fitted lines; every position \
                 inverted outside the supported range, and the target is \
                 outside the {}-{} mm the calibration was fitted for{}",
                tracks.len(),
                low as i64,
                high as i64,
                estimate_text(limits)
            )
        } else if partial {
            format!(
                "this scene traced {} tracks, position matching kept {} of them \
                 and every kept position inverted outside the supported range; \
                 {} dropped for want of a place ({}){}",
                tracks.len(),
                matched,
                dropped,
                dropped_ids_text,
                estimate_text(limits)
            )
        } else {
            format!(
                "this scene traced {} laser line{} and the calibration was \
                 fitted on {}; a line may have dropped out and shifted the \
                 ranks, or the target is outside the range the calibration \
                 was fitted for",
                tracks.len(),
                plural(tracks.len()),
                calibration.lines.len()
            )
        };
        problems.push(format!(
            "no traced position came back inside the calibration's supported \
             range ({reasons}); {detail}"
        ));
    } else if points.is_empty() {
        if partial && !rank_used {
            problems.push(format!(
                "this scene traced {} tracks and position matching kept {} of \
                 them, but no kept position came back as a point; {} dropped \
                 for want of a place ({})",
                tracks.len(),
                matched,
                dropped,
                dropped_ids_text
            ));
        } else {
            problems.push(
                "no laser line was traced in this scene, so there was nothing to \
                 put through the calibration \u{2014} is the projector on, aimed at \
                 the target, and bright enough at this exposure?"
                    .to_string(),
            );
        }
    }
    Reconstruction {
        status: if points.is_empty() {
            "no-points"
        } else {
            "reconstructed"
        }
        .to_string(),
        points,
        rejected,
        counts,
        problems,
        matching: Some(matching),
        distance_given: distance_mm.is_some(),
        depth_estimates,
        camera: None,
    }
}

/// Reconstruct one summarized scene through a calibration that may
/// carry per-camera halves.
///
/// A `cameras`-style calibration holds one line-fit set per IR
/// camera, each stated through that camera's own intrinsics. Which
/// half a scene belongs to is decided by matching, not by a tag: the
/// scene's traced lines are put through every camera's half, and the
/// half that produces more points - ties by more matched lines, and
/// ties again in file order, first camera wins - is the answer. The
/// cameras see the same fan hundreds of pixels apart at bench
/// distances, so exactly one half matches a scene's grid at all; near
/// the zero-disparity distance both match and agree, which is why an
/// arbitrary tie-break there costs nothing. The chosen camera's name
/// lands in the report's `camera` key.
///
/// `camera_bit` overrides the match. When the scene was routed to one
/// camera's exposure bit (`grays_from_frames` kept that half of the
/// period difference), the bit is the exact camera key - measured two
/// independent ways, progress.md 2026-12-07 sections fourteenth and
/// twenty-fourth - so that camera's half is reconstructed alone and
/// the richer-half selector never runs. Letting the selector choose
/// instead lets a bit-0 scene flip to the IR_R half whenever IR_R
/// happens to trace more points (motion fragments, a partial scene),
/// which reads as the whole cloud leaning between cameras: the five
/// `(bit 0, IR_R)` jobs in the strafe run `live-2026-12-06-225719`.
/// If the calibration does not carry the bit's camera there is no
/// half to pin to, so the selector runs unchanged rather than
/// silently answering for a different camera.
///
/// Without a `cameras` array this is `reconstruct`, unchanged.
pub fn reconstruct_scene(
    summary: &SceneSummary,
    calibration: &Calibration,
    distance_mm: Option<f64>,
    frame: Option<(usize, usize)>,
    source: &str,
    settings_signature: Option<&str>,
    camera_bit: Option<i32>,
) -> Reconstruction {
    if calibration.cameras.is_empty() {
        return reconstruct(
            summary,
            calibration,
            distance_mm,
            frame,
            source,
            settings_signature,
        );
    }
    // Bit-aware selection: the routed bit names the camera exactly, so
    // reconstruct that half alone instead of letting the richer-half
    // selector pick. See the docstring for why.
    if let Some(name) = camera_bit.and_then(bit_camera_name) {
        if let Some(camera) = calibration.cameras.iter().find(|c| c.name == name) {
            let single = single_camera_calibration(calibration, camera);
            let mut result = reconstruct(
                summary,
                &single,
                distance_mm,
                frame,
                source,
                settings_signature,
            );
            result.camera = Some(name.to_string());
            return result;
        }
    }
    let mut best: Option<(usize, usize, String, Reconstruction)> = None;
    for camera in &calibration.cameras {
        let single = single_camera_calibration(calibration, camera);
        let result = reconstruct(
            summary,
            &single,
            distance_mm,
            frame,
            source,
            settings_signature,
        );
        let matched = result.matching.as_ref().map_or(0, |m| m.matched);
        let better = match &best {
            None => true,
            Some((points, matched_before, _, _)) => {
                result.points.len() > *points
                    || (result.points.len() == *points && matched > *matched_before)
            }
        };
        if better {
            best = Some((result.points.len(), matched, camera.name.clone(), result));
        }
    }
    let (_points, _matched, name, mut result) =
        best.expect("reconstruct_scene with a non-empty cameras list");
    result.camera = Some(name);
    result
}

/// The exposure bit (UVCH field 4) to store camera name, pinned by two
/// independent measurements (progress.md 2026-12-07 sections fourteenth
/// and twenty-fourth): the cover test - covering the left lens darkened
/// every bit0 buffer - and the store-extrinsics column-prediction test -
/// bit0=IR_L predicts the other camera's line columns to ~7-10 px while
/// the flipped assignment misses by the 68 mm baseline. Mirrors
/// `pika_depth.CAMERA_BITS`, pinned by `PikaCameraBitMappingTests`.
fn bit_camera_name(bit: i32) -> Option<&'static str> {
    match bit {
        0 => Some("IR_L"),
        1 => Some("IR_R"),
        _ => None,
    }
}

/// One entry of a `cameras` list as a single-camera calibration: the
/// scene-wide fields are shared (one device, one run), the lines,
/// intrinsics and fitted distances are the camera's own.
fn single_camera_calibration(calibration: &Calibration, camera: &CameraCal) -> Calibration {
    Calibration {
        axis: calibration.axis.clone(),
        settings_signature: calibration.settings_signature.clone(),
        lines: camera.lines.clone(),
        intrinsics: camera
            .intrinsics
            .clone()
            .or_else(|| calibration.intrinsics.clone()),
        distances: camera.distances.clone(),
        cameras: Vec::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn line(identity: &str, asymptote: f64, parallax: f64, support: (f64, f64)) -> LineFit {
        LineFit {
            identity: identity.to_string(),
            identity_index: identity_index(identity),
            coefficients: vec![asymptote, parallax, 0.0],
            along_centre: 500.0,
            along_scale: 400.0,
            along_min: 0.0,
            along_max: 999.0,
            along_support: Some(support),
        }
    }

    fn track(id: usize, mid_along: f64, mid: f64) -> TrackedLine {
        TrackedLine {
            id,
            rows: vec![(mid_along, mid), (mid_along + 10.0, mid)],
            mid,
            mid_along,
        }
    }

    #[test]
    fn depth_refusals_say_which_kind_they_are() {
        let fit = line("line-0", 100.0, 5000.0, (50.0, 900.0));
        assert_eq!(
            depth_at(&fit, 1040.0, 120.0, Some((100.0, 400.0))),
            Err("row-untraced".into())
        );
        assert_eq!(
            depth_at(&fit, 400.0, 100.0, Some((100.0, 400.0))),
            Err("at-asymptote".into())
        );
        assert_eq!(
            depth_at(&fit, 400.0, 90.0, Some((100.0, 400.0))),
            Err("behind-asymptote".into())
        );
        assert_eq!(
            depth_at(&fit, 400.0, 110.0, Some((100.0, 400.0))),
            Err("out-of-range".into())
        );
        assert_eq!(depth_at(&fit, 400.0, 110.0, Some((20.0, 600.0))), Ok(500.0));
    }

    #[test]
    fn the_position_assignment_survives_a_dropped_line() {
        // Three calibration lines at 100, 200 and 300 with the same
        // parallax. A scene that traced only the middle and last one
        // gets ranks 0 and 1 from the tracer - rank 0 must still join
        // calibration line-1, not line-0.
        let lines = vec![
            line("line-0", 100.0, 5000.0, (0.0, 999.0)),
            line("line-1", 200.0, 5000.0, (0.0, 999.0)),
            line("line-2", 300.0, 5000.0, (0.0, 999.0)),
        ];
        let distance = 250.0;
        let tracks = vec![
            track(0, 500.0, 200.0 + 5000.0 / distance),
            track(1, 500.0, 300.0 + 5000.0 / distance),
        ];
        let assignment =
            match_tracks_to_lines(&tracks, &lines, (100.0, 400.0), Some(distance)).expect("dp");
        assert_eq!(
            assignment,
            vec![
                (0, Some("line-1".to_string())),
                (1, Some("line-2".to_string()))
            ]
        );
    }

    #[test]
    fn the_anchor_walk_refuses_a_shift_that_implies_an_out_of_range_depth() {
        // No distance given: the anchor walk tries each anchor. The
        // true assignment sits inside the supported range; matching
        // every traced line one rank over would imply a depth well
        // outside it and must not be taken.
        let lines = vec![
            line("line-0", 100.0, 5000.0, (0.0, 999.0)),
            line("line-1", 200.0, 5000.0, (0.0, 999.0)),
            line("line-2", 300.0, 5000.0, (0.0, 999.0)),
        ];
        let tracks = vec![
            track(0, 500.0, 200.0 + 5000.0 / 250.0),
            track(1, 500.0, 300.0 + 5000.0 / 250.0),
        ];
        let assignment =
            match_tracks_to_lines(&tracks, &lines, (200.0, 300.0), None).expect("anchors");
        assert_eq!(
            assignment,
            vec![
                (0, Some("line-1".to_string())),
                (1, Some("line-2".to_string()))
            ]
        );
    }

    #[test]
    fn a_wall_a_desk_and_a_ball_decode_to_shared_identities() {
        // Step 10's gate, in miniature. Three fan lines; a wall at
        // 300 mm showing all three, a desk at 220 mm showing two, and
        // a ball at 210 mm showing one. The surfaces interleave by
        // column (a nearer surface's line sits LEFT of the wall line
        // it belongs to), so no single-offset assignment places them
        // all - and a point's own inversion cannot name its line at
        // all, because line j at one depth sits exactly where line
        // j+1 sits at its alias depth. Each surface shares one
        // parallax offset, and the rounds must find them.
        let calibration = Calibration {
            axis: Some("horizontal".to_string()),
            settings_signature: None,
            lines: vec![
                line("line-0", 400.0, -45000.0, (0.0, 999.0)),
                line("line-1", 600.0, -45000.0, (0.0, 999.0)),
                line("line-2", 800.0, -45000.0, (0.0, 999.0)),
            ],
            intrinsics: None,
            distances: vec![220.0, 300.0],
            cameras: Vec::new(),
        };
        // across = asymptote + c1/depth: wall 150 px of offset,
        // desk 204.5, ball 214.3. Column order: ball-0, desk-0, then
        // the wall lines with desk-1 between wall-0 and wall-1.
        let mut tracks = vec![
            track(0, 400.0, 250.0),    // wall line-0
            track(1, 400.0, 450.0),    // wall line-1
            track(2, 400.0, 650.0),    // wall line-2
            track(3, 400.0, 195.4545), // desk line-0
            track(4, 400.0, 395.4545), // desk line-1
            track(5, 400.0, 185.7143), // ball line-0
        ];
        let limits = range_from_distances(&calibration.distances).unwrap();
        let assignment =
            match_tracks_multi_surface(&tracks, &calibration.lines, limits, None, None)
                .expect("three surfaces");
        let named: BTreeMap<usize, String> = assignment
            .iter()
            .filter_map(|(index, identity)| identity.clone().map(|i| (*index, i)))
            .collect();
        assert_eq!(named[&0], "line-0");
        assert_eq!(named[&1], "line-1");
        assert_eq!(named[&2], "line-2");
        assert_eq!(named[&3], "line-0", "the desk shows line-0 again");
        assert_eq!(named[&4], "line-1", "and line-1 again");
        assert_eq!(
            named[&5], "line-0",
            "and the ball shows line-0 a third time"
        );

        // And through reconstruct: all six tracks decode, and each
        // surface's points come out at its own depth - the wall at
        // 300, the desk at 220, the ball at 210 - not one blended
        // plane.
        let summary = SceneSummary {
            min_signal: 1.0,
            min_signal_given: false,
            saturated_at: 250.0,
            min_prominence: 8.0,
            min_separation: 4,
            pattern_mean: 0.0,
            signal_level: None,
            pattern_max: 0,
            clipped_pixels: 0,
            lit_clipped_pixels: 0,
            shape: crate::pika_summary::Shape {
                blobs: 0,
                fields: None,
                note: None,
            },
            line_axis: "horizontal".to_string(),
            line_axis_note: String::new(),
            rows_with_signal: 0,
            profile_median: 0.0,
            profile_widest: 0.0,
            threshold_sweep: Vec::new(),
            lines_per_observation: Vec::new(),
            fan_phases: Vec::new(),
            fan_dominant: None,
            fan_selected: None,
            fan_unclassified: Vec::new(),
            control: crate::pika_summary::ControlNote::default(),
            lines: Vec::new(),
            tracks: tracks
                .drain(..)
                .map(|t| {
                    (
                        crate::pika_summary::SummaryTrack::Curve(Box::new(
                            crate::pika_tracer::CurveTrack {
                                points: t.rows.clone(),
                                row_step: 4,
                                span: 0.5,
                                width: 3.0,
                                mid: t.mid,
                                mid_along: t.mid_along,
                                drift: 0.0,
                                slope: 0.0,
                                residual: 0.0,
                                peak: 60.0,
                                arc: 10.0,
                                id: t.id,
                                breaks: Vec::new(),
                            },
                        )),
                        crate::pika_summary::Repeat {
                            observations: 3,
                            spread: 0.0,
                            std: 0.0,
                        },
                    )
                })
                .collect(),
        };
        let got = reconstruct(
            &summary,
            &calibration,
            None,
            Some((1280, 960)),
            "test",
            None,
        );
        assert_eq!(got.status, "reconstructed");
        assert_eq!(got.matching.as_ref().unwrap().matched, 6);
        assert!(got.matching.as_ref().unwrap().by_position);
        let depth_of = |want: &str| -> Vec<f64> {
            let mut depths: Vec<f64> = got
                .points
                .iter()
                .filter(|point| point.identity == want)
                .map(|point| point.depth_mm)
                .collect();
            depths.sort_by(|a, b| a.total_cmp(b));
            depths
        };
        // line-0 appears three times, once per surface (each track
        // carries two points).
        let line0 = depth_of("line-0");
        assert_eq!(line0.len(), 6, "three surfaces x two points");
        assert!((line0[0] - 210.0).abs() < 0.01, "ball: {}", line0[0]);
        assert!((line0[2] - 220.0).abs() < 0.01, "desk: {}", line0[2]);
        assert!((line0[4] - 300.0).abs() < 0.01, "wall: {}", line0[4]);
        let near = got
            .points
            .iter()
            .filter(|p| (p.depth_mm - 210.0).abs() < 0.5)
            .count();
        let desk = got
            .points
            .iter()
            .filter(|p| (p.depth_mm - 220.0).abs() < 0.5)
            .count();
        let wall = got
            .points
            .iter()
            .filter(|p| (p.depth_mm - 300.0).abs() < 0.5)
            .count();
        assert_eq!(wall, 3 * 2, "three wall tracks");
        assert_eq!(desk, 2 * 2, "two desk tracks");
        assert_eq!(near, 1 * 2, "one ball track");
    }

    #[test]
    fn tape_reading_separates_a_wrapped_ball_from_its_alias() {
        // bench07-rerun-4, 2026-12-06: a wrapped ball's arc and its own
        // alias tie on matched count and residual, and the tie falls to
        // the first candidate (the alias); the operator tape reading is
        // what separates them. Without a tape the walk keeps the
        // historical (wrong) choice; with the taped front pole it places
        // the ball.
        let lines = vec![
            line("line-0", 400.0, -44000.0, (0.0, 999.0)),
            line("line-1", 488.0, -46000.0, (0.0, 999.0)),
            line("line-2", 576.0, -48000.0, (0.0, 999.0)),
            line("line-3", 664.0, -50000.0, (0.0, 999.0)),
        ];
        let tracks = vec![track(0, 400.0, 337.0), track(1, 400.0, 418.4)];
        let limits = (110.0, 487.5);
        // Pin the round walk itself: on a scene the strict single-surface
        // path can also place whole, the rounds never run, so the tape
        // prior is pinned at the walk it lives in.
        let ordered = ordered_lines(&lines);
        let refs: Vec<(usize, &TrackedLine)> = tracks.iter().enumerate().collect();
        let named = |round: Option<SurfaceRound>| -> Vec<String> {
            round
                .map(|round| round.assignment.values().cloned().collect::<Vec<String>>())
                .unwrap_or_default()
        };
        let without = walk_one_surface(
            &refs,
            &ordered,
            SURFACE_MATCH_TOLERANCE_PX,
            limits,
            None,
            None,
        );
        assert_eq!(
            named(without),
            vec!["line-1".to_string(), "line-2".to_string()],
            "without a tape the alias wins on residual, as before"
        );
        let with = walk_one_surface(
            &refs,
            &ordered,
            SURFACE_MATCH_TOLERANCE_PX,
            limits,
            None,
            Some(200.0),
        );
        assert_eq!(
            named(with),
            vec!["line-2".to_string(), "line-3".to_string()],
            "with the taped front pole the ball is placed"
        );
    }

    #[test]
    fn a_single_surface_scene_never_sees_the_rounds() {
        // The rounds only run when the strict walk cannot place every
        // track. A scene it places must come back through the strict
        // path exactly - same assignment, same order - because every
        // calibration and every gate to date was fitted on it.
        let lines = vec![
            line("line-0", 400.0, -45000.0, (0.0, 999.0)),
            line("line-1", 600.0, -45000.0, (0.0, 999.0)),
            line("line-2", 800.0, -45000.0, (0.0, 999.0)),
        ];
        let tracks = vec![
            track(0, 400.0, 250.0),
            track(1, 400.0, 450.0),
            track(2, 400.0, 650.0),
        ];
        let limits = (180.0, 320.0);
        let strict = match_tracks_to_lines(&tracks, &lines, limits, None).unwrap();
        let multi = match_tracks_multi_surface(&tracks, &lines, limits, None, None).unwrap();
        assert_eq!(strict, multi);
    }

    /// One scene summary per (track id, across) pair, as the tracer
    /// would hand it over: two rows at the track's mid, nothing else.
    fn curve_track_summary(tracks: &[(usize, f64)]) -> SceneSummary {
        SceneSummary {
            min_signal: 1.0,
            min_signal_given: false,
            saturated_at: 250.0,
            min_prominence: 8.0,
            min_separation: 4,
            pattern_mean: 0.0,
            signal_level: None,
            pattern_max: 0,
            clipped_pixels: 0,
            lit_clipped_pixels: 0,
            shape: crate::pika_summary::Shape {
                blobs: 0,
                fields: None,
                note: None,
            },
            line_axis: "horizontal".to_string(),
            line_axis_note: String::new(),
            rows_with_signal: 0,
            profile_median: 0.0,
            profile_widest: 0.0,
            threshold_sweep: Vec::new(),
            lines_per_observation: Vec::new(),
            fan_phases: Vec::new(),
            fan_dominant: None,
            fan_selected: None,
            fan_unclassified: Vec::new(),
            control: crate::pika_summary::ControlNote::default(),
            lines: Vec::new(),
            tracks: tracks
                .iter()
                .map(|(id, mid)| {
                    (
                        crate::pika_summary::SummaryTrack::Curve(Box::new(
                            crate::pika_tracer::CurveTrack {
                                points: vec![(500.0, *mid), (510.0, *mid)],
                                row_step: 4,
                                span: 0.5,
                                width: 3.0,
                                mid: *mid,
                                mid_along: 500.0,
                                drift: 0.0,
                                slope: 0.0,
                                residual: 0.0,
                                peak: 60.0,
                                arc: 10.0,
                                id: *id,
                                breaks: Vec::new(),
                            },
                        )),
                        crate::pika_summary::Repeat {
                            observations: 3,
                            spread: 0.0,
                            std: 0.0,
                        },
                    )
                })
                .collect(),
        }
    }

    #[test]
    fn a_track_no_surface_can_place_is_dropped_and_reported() {
        // Fix 2 (operator decision 2026-12-06): the strafe refusal was
        // the all-or-nothing identity policy meeting the failure it was
        // written to catch - one fragment no surface could place threw
        // away every placed track with it. A scene that places some
        // tracks keeps them, drops the rest, and says how many and
        // which; a scene that places nothing is refused as before.
        let lines = vec![
            line("line-0", 100.0, 5000.0, (0.0, 999.0)),
            line("line-1", 200.0, 5000.0, (0.0, 999.0)),
        ];
        let distance = 250.0;
        let limits = (100.0, 400.0);
        // line-0 sits at across 120 and line-1 at 220 at 250 mm; the
        // third track is 80 columns from the nearest line, outside the
        // surface walk's tolerance, so no surface can place it.
        let tracks = vec![
            track(0, 500.0, 120.0),
            track(1, 500.0, 220.0),
            track(2, 500.0, 300.0),
        ];
        let assignment = match_tracks_multi_surface(&tracks, &lines, limits, Some(distance), None)
            .expect("a partial assignment");
        assert_eq!(
            assignment,
            vec![
                (0, Some("line-0".to_string())),
                (1, Some("line-1".to_string())),
                (2, None),
            ]
        );

        // The reconstruct-level contract: the two placed tracks come
        // back as points, the dropped one is counted and named, and the
        // scene is reconstructed rather than refused.
        let calibration = Calibration {
            axis: Some("horizontal".to_string()),
            settings_signature: None,
            lines,
            intrinsics: None,
            distances: vec![150.0, 250.0, 350.0],
            cameras: Vec::new(),
        };
        let summary = curve_track_summary(&[(0, 120.0), (1, 220.0), (2, 300.0)]);
        let got = reconstruct(
            &summary,
            &calibration,
            Some(distance),
            Some((1280, 960)),
            "test",
            None,
        );
        assert_eq!(got.status, "reconstructed");
        // Two placed tracks, two rows each: four points, none from the
        // dropped track.
        assert_eq!(got.points.len(), 4);
        let mut identities: Vec<&str> = got.points.iter().map(|p| p.identity.as_str()).collect();
        identities.sort();
        assert_eq!(identities, vec!["line-0", "line-0", "line-1", "line-1"]);
        let matching = got.matching.as_ref().expect("matching");
        assert_eq!(matching.matched, 2);
        assert!(!matching.by_position);
        assert_eq!(matching.dropped, 1);
        assert_eq!(matching.dropped_ids, vec!["line-2".to_string()]);
        assert!(got.problems.is_empty(), "{:?}", got.problems);

        // A scene that placed nothing is still refused all-or-nothing:
        // three stranded tracks under a two-line calibration, with
        // ranks the calibration does not carry.
        let stranded = curve_track_summary(&[(0, 500.0), (1, 600.0), (2, 700.0)]);
        let none = reconstruct(
            &stranded,
            &calibration,
            Some(distance),
            Some((1280, 960)),
            "test",
            None,
        );
        assert_eq!(none.status, "refused");
        assert!(
            none.problems.iter().any(|p| p.contains("no fit for")),
            "{:?}",
            none.problems
        );
    }

    #[test]
    fn each_point_knows_the_fragment_that_made_it() {
        // The bucket's internal motion is a line fed by several fragments
        // landing on different surfaces, so every point carries the
        // tracer's fragment id: a consumer can split a line's points back
        // into the fragments that made them, instead of reading one mean
        // that drifts as the fragment mix changes. The ids are the
        // tracer's own, not a renumbering.
        let lines = vec![
            line("line-0", 100.0, 5000.0, (0.0, 999.0)),
            line("line-1", 200.0, 5000.0, (0.0, 999.0)),
        ];
        let calibration = Calibration {
            axis: Some("horizontal".to_string()),
            settings_signature: None,
            lines,
            intrinsics: None,
            distances: vec![150.0, 250.0, 350.0],
            cameras: Vec::new(),
        };
        // Two fragments, each placed on its own line (track 0 -> line-0 at
        // across 120, track 1 -> line-1 at 220), two rows each.
        let summary = curve_track_summary(&[(0, 120.0), (1, 220.0)]);
        let got = reconstruct(
            &summary,
            &calibration,
            Some(250.0),
            Some((1280, 960)),
            "test",
            None,
        );
        assert_eq!(got.status, "reconstructed");
        assert_eq!(got.points.len(), 4);
        let mut by_fragment: Vec<(String, usize)> = got
            .points
            .iter()
            .map(|p| (p.identity.clone(), p.track_id))
            .collect();
        by_fragment.sort();
        assert_eq!(
            by_fragment,
            vec![
                ("line-0".to_string(), 0usize),
                ("line-0".to_string(), 0usize),
                ("line-1".to_string(), 1usize),
                ("line-1".to_string(), 1usize),
            ]
        );
    }

    #[test]
    fn settings_agree_on_what_both_report_and_only_on_that() {
        let full = r#"{"preset":"line-mode-0","as_read_back":{"3":1,"192":0,"2026":1000}}"#;
        let subset = r#"{"preset":"line-mode-0","as_read_back":{"3":1}}"#;
        let other = r#"{"preset":"speckle","as_read_back":{"3":1}}"#;
        let silent = r#"{"preset":"line-mode-0","as_read_back":{}}"#;
        assert!(settings_match(Some(full), Some(full)));
        assert!(
            settings_match(Some(subset), Some(full)),
            "a live subset refused"
        );
        assert!(
            !settings_match(Some(other), Some(full)),
            "a different preset matched"
        );
        assert!(
            !settings_match(Some(silent), Some(full)),
            "one side reporting nothing confirms nothing"
        );
        assert!(!settings_match(None, Some(full)));
        assert!(settings_match(None, None));
        // IR exposure (2026) is exempt from the equality (operator
        // decision 2026-12-05: it is the one light knob this unit
        // has, and BENCH-02 fitted a whole depth fit at 300): a
        // scene at another exposure is the same experiment seen
        // brighter or dimmer, not a different experiment. The
        // emitter gates still separate experiments.
        let dimmer = r#"{"preset":"line-mode-0","as_read_back":{"3":1,"192":0,"2026":300}}"#;
        assert!(
            settings_match(Some(dimmer), Some(full)),
            "a different exposure refused the calibration"
        );
        let gate_moved = r#"{"preset":"line-mode-0","as_read_back":{"3":0,"192":0,"2026":1000}}"#;
        assert!(
            !settings_match(Some(gate_moved), Some(full)),
            "a moved emitter gate matched anyway"
        );
    }

    #[test]
    fn a_shifted_rank_is_decoded_not_trusted_and_a_wrong_set_is_refused() {
        // The reconstruct-level contract: position matching recovers a
        // shifted rank; when neither position matching nor the rank
        // set can place the lines, the whole scene is refused with a
        // reason that says which happened.
        let mut calibration = Calibration {
            axis: Some("horizontal".to_string()),
            settings_signature: None,
            lines: vec![
                line("line-0", 100.0, 5000.0, (0.0, 999.0)),
                line("line-1", 200.0, 5000.0, (0.0, 999.0)),
                line("line-2", 300.0, 5000.0, (0.0, 999.0)),
            ],
            intrinsics: None,
            distances: vec![150.0, 250.0, 350.0],
            cameras: Vec::new(),
        };
        let summary = SceneSummary {
            min_signal: 1.0,
            min_signal_given: false,
            saturated_at: 250.0,
            min_prominence: 8.0,
            min_separation: 4,
            pattern_mean: 0.0,
            signal_level: None,
            pattern_max: 0,
            clipped_pixels: 0,
            lit_clipped_pixels: 0,
            shape: crate::pika_summary::Shape {
                blobs: 0,
                fields: None,
                note: None,
            },
            line_axis: "horizontal".to_string(),
            line_axis_note: String::new(),
            rows_with_signal: 0,
            profile_median: 0.0,
            profile_widest: 0.0,
            threshold_sweep: Vec::new(),
            lines_per_observation: Vec::new(),
            fan_phases: Vec::new(),
            fan_dominant: None,
            fan_selected: None,
            fan_unclassified: Vec::new(),
            control: crate::pika_summary::ControlNote::default(),
            lines: Vec::new(),
            tracks: vec![(
                crate::pika_summary::SummaryTrack::Curve(Box::new(
                    crate::pika_tracer::CurveTrack {
                        points: vec![(500.0, 200.0 + 20.0), (510.0, 200.0 + 20.0)],
                        row_step: 4,
                        span: 0.5,
                        width: 3.0,
                        mid: 200.0 + 20.0,
                        mid_along: 500.0,
                        drift: 0.0,
                        slope: 0.0,
                        residual: 0.0,
                        peak: 60.0,
                        arc: 10.0,
                        id: 0,
                        breaks: Vec::new(),
                    },
                )),
                crate::pika_summary::Repeat {
                    observations: 3,
                    spread: 0.0,
                    std: 0.0,
                },
            )],
        };
        // The traced line sits 20 columns off line-1's asymptote, which
        // at 250 mm is inside tolerance; the rank (line-0) is wrong,
        // and position matching must overrule it.
        let got = reconstruct(
            &summary,
            &calibration,
            Some(250.0),
            Some((1280, 960)),
            "test",
            None,
        );
        assert_eq!(got.status, "reconstructed");
        assert_eq!(got.points.len(), 2);
        assert_eq!(got.points[0].identity, "line-1");
        assert!(got.matching.as_ref().unwrap().by_position);

        // Now make the scene's settings unreadable against a
        // calibration that reports its own: the whole scene is
        // refused, not silently reconstructed.
        calibration.settings_signature =
            Some(r#"{"preset":"line-mode-0","as_read_back":{"3":1}}"#.to_string());
        let refused = reconstruct(
            &summary,
            &calibration,
            Some(250.0),
            Some((1280, 960)),
            "test",
            None,
        );
        assert_eq!(refused.status, "refused");
        assert!(refused.problems[0].starts_with("this scene was taken at different"));
    }

    #[test]
    fn out_of_range_positions_still_hand_the_gauge_a_distance() {
        // The refusal of an out-of-range scene used to throw away the
        // depths it had just computed. A wall held at 100 mm under a
        // 180 mm floor is still a wall at 100 mm: the estimate is not
        // a point (no accuracy promise off the fitted distances), but
        // the gauge and the refusal text are both owed the number.
        let calibration = Calibration::from_json(
            r#"{
            "axis": "horizontal",
            "lines": [{"identity": "line-0", "coefficients": [100.0, 5000.0, 0.0],
                       "along_centre": 480.0, "along_scale": 240.0,
                       "along_support": [0.0, 960.0]}],
            "sources": [{"distance_mm": 200.0}, {"distance_mm": 300.0}]
        }"#,
        )
        .expect("single-line calibration");
        // Traced on line-0's grid at 100 mm (asymptote 100 + parallax
        // 5000 / 100 = across 150), inside the line's row range and
        // in front of the calibration's 180 mm floor.
        let scene = camera_test_summary(150.0);
        let result = reconstruct(&scene, &calibration, None, Some((1280, 960)), "test", None);
        assert_eq!(result.status, "no-points");
        assert_eq!(result.counts.get("out-of-range").copied(), Some(2));
        assert_eq!(result.depth_estimates.len(), 2);
        assert!(
            result
                .depth_estimates
                .iter()
                .all(|d| (d - 100.0).abs() < 1e-6)
        );
        let text = result
            .problems
            .iter()
            .find(|problem| problem.contains("inverts at about"))
            .expect("the refusal names the estimated distance");
        assert!(text.contains("100 mm"), "{text}");
    }

    #[test]
    fn a_cameras_calibration_names_the_camera_whose_lines_match_the_scene() {
        // The two IR cameras see the DOE fan hundreds of pixels apart
        // at bench distances (measured: 287 px at 200 mm), so a scene's
        // traced positions can only sit on one camera's grid. A
        // calibration that knows both cameras must route the scene to
        // the camera whose lines match it, and say which it chose.
        let json = r#"{
            "axis": "horizontal",
            "lines": [],
            "cameras": [
                {"name": "IR_L",
                 "intrinsics": {"fx": 1498.5554, "fy": 1498.5507, "cx": 644.659,
                                "cy": 484.361, "width": 1280.0, "height": 960.0},
                 "sources": [{"distance_mm": 150.0}, {"distance_mm": 250.0},
                             {"distance_mm": 350.0}],
                 "lines": [
                    {"identity": "line-0", "coefficients": [100.0, 5000.0, 0.0],
                     "along_centre": 480.0, "along_scale": 240.0,
                     "along_support": [0.0, 960.0]},
                    {"identity": "line-1", "coefficients": [300.0, 5000.0, 0.0],
                     "along_centre": 480.0, "along_scale": 240.0,
                     "along_support": [0.0, 960.0]}]},
                {"name": "IR_R",
                 "intrinsics": {"fx": 1498.9164, "fy": 1498.6721, "cx": 648.299,
                                "cy": 491.440, "width": 1280.0, "height": 960.0},
                 "sources": [{"distance_mm": 150.0}, {"distance_mm": 250.0},
                             {"distance_mm": 350.0}],
                 "lines": [
                    {"identity": "line-0", "coefficients": [387.0, 5000.0, 0.0],
                     "along_centre": 480.0, "along_scale": 240.0,
                     "along_support": [0.0, 960.0]},
                    {"identity": "line-1", "coefficients": [587.0, 5000.0, 0.0],
                     "along_centre": 480.0, "along_scale": 240.0,
                     "along_support": [0.0, 960.0]}]}
            ],
            "sources": [{"distance_mm": 150.0}, {"distance_mm": 250.0},
                        {"distance_mm": 350.0}]
        }"#;
        let calibration = Calibration::from_json(json).expect("cameras calibration");
        assert_eq!(calibration.cameras.len(), 2);
        assert_eq!(calibration.cameras[0].name, "IR_L");
        assert_eq!(
            calibration.cameras[1].supported_range(),
            Some((110.0, 390.0))
        );
        // The scene below sits on IR_L's line-0: predicted 120 across at
        // 250 mm on IR_L's fit, 387 on IR_R's, and it is traced at 120.
        let left = camera_test_summary(120.0);
        let result = reconstruct_scene(
            &left,
            &calibration,
            Some(250.0),
            Some((1280, 960)),
            "test",
            None,
            None,
        );

        assert_eq!(result.status, "reconstructed");
        assert_eq!(result.camera.as_deref(), Some("IR_L"));
        // One traced line, two refined rows: two points, both at the
        // distance the scene was taken at.
        assert_eq!(result.points.len(), 2);
        assert!(
            result
                .points
                .iter()
                .all(|p| (p.depth_mm - 250.0).abs() < 1e-6)
        );
        // The same scene 287 px further across sits on IR_R's line-0
        // (predicted 407 at 250 mm) and on nothing IR_L claims (its
        // line-1 predicts 320, 87 px off, wider than half the 200 px
        // line gap); it must be routed to IR_R, and its XYZ must use
        // IR_R's cx.
        let right = camera_test_summary(407.0);
        let result = reconstruct_scene(
            &right,
            &calibration,
            Some(250.0),
            Some((1280, 960)),
            "test",
            None,
            None,
        );

        assert_eq!(result.status, "reconstructed");
        assert_eq!(result.camera.as_deref(), Some("IR_R"));
        let point = &result.points[0];
        // `to_xyz` maps (along, across) to (row, column) by axis; for
        // a horizontal line the along value is the column. The chosen
        // camera's cx is the one it was built with.
        let expected_x = (point.column - 648.299) * 250.0 / 1498.9164;
        assert!((point.xyz.unwrap().0 - expected_x).abs() < 1e-6);
        // A calibration with no `cameras` reports no camera name: the
        // single blended model answers exactly as it always did.
        let plain = Calibration::from_json(
            r#"{
            "axis": "horizontal",
            "lines": [
                {"identity": "line-0", "coefficients": [100.0, 5000.0, 0.0],
                 "along_centre": 480.0, "along_scale": 240.0,
                 "along_min": 0.0, "along_max": 960.0},
                {"identity": "line-1", "coefficients": [300.0, 5000.0, 0.0],
                 "along_centre": 480.0, "along_scale": 240.0,
                 "along_support": [0.0, 960.0]}],
            "sources": [{"distance_mm": 150.0}, {"distance_mm": 350.0}]
        }"#,
        )
        .expect("plain calibration");
        let result = reconstruct_scene(&left, &plain, Some(250.0), None, "test", None, None);
        assert_eq!(result.status, "reconstructed");
        assert_eq!(result.camera, None);
    }

    #[test]
    fn camera_bit_overrides_the_richer_half() {
        // The strafe run's flip, pinned (progress.md 2026-12-07, the
        // twenty-fourth section's five `(bit 0, IR_R)` jobs): a scene
        // whose tracks match IR_R's three lines and IR_L's two. With no
        // bit the richer-half selector answers IR_R; a scene routed to
        // bit 0 is the bit-0 camera's view, so it reconstructs IR_L
        // alone even though IR_R traces more points.
        let json = r#"{
            "axis": "horizontal",
            "lines": [],
            "cameras": [
                {"name": "IR_L",
                 "intrinsics": {"fx": 1498.5554, "fy": 1498.5507, "cx": 644.659,
                                "cy": 484.361, "width": 1280.0, "height": 960.0},
                 "sources": [{"distance_mm": 150.0}, {"distance_mm": 250.0},
                             {"distance_mm": 350.0}],
                 "lines": [
                    {"identity": "line-0", "coefficients": [100.0, 5000.0, 0.0],
                     "along_centre": 480.0, "along_scale": 240.0,
                     "along_support": [0.0, 960.0]},
                    {"identity": "line-1", "coefficients": [300.0, 5000.0, 0.0],
                     "along_centre": 480.0, "along_scale": 240.0,
                     "along_support": [0.0, 960.0]}]},
                {"name": "IR_R",
                 "intrinsics": {"fx": 1498.9164, "fy": 1498.6721, "cx": 648.299,
                                "cy": 491.440, "width": 1280.0, "height": 960.0},
                 "sources": [{"distance_mm": 150.0}, {"distance_mm": 250.0},
                             {"distance_mm": 350.0}],
                 "lines": [
                    {"identity": "line-0", "coefficients": [387.0, 5000.0, 0.0],
                     "along_centre": 480.0, "along_scale": 240.0,
                     "along_support": [0.0, 960.0]},
                    {"identity": "line-1", "coefficients": [587.0, 5000.0, 0.0],
                     "along_centre": 480.0, "along_scale": 240.0,
                     "along_support": [0.0, 960.0]}]}
            ],
            "sources": [{"distance_mm": 150.0}, {"distance_mm": 250.0},
                        {"distance_mm": 350.0}]
        }"#;
        let calibration = Calibration::from_json(json).expect("cameras calibration");
        // A scene on IR_R's line-0 (407 at 250 mm): IR_R reconstructs it,
        // IR_L's lines (120/320) are nowhere near, so IR_L answers nothing.
        // The richer-half selector therefore wants IR_R - the exact shape
        // of the strafe flip, where a scene the selector leaned to IR_R was
        // nonetheless the bit-0 camera's view.
        let scene = camera_test_summary(407.0);

        let rich = reconstruct_scene(
            &scene,
            &calibration,
            Some(250.0),
            Some((1280, 960)),
            "test",
            None,
            None,
        );
        assert_eq!(
            rich.camera.as_deref(),
            Some("IR_R"),
            "with no bit the richer-half selector picks IR_R"
        );
        assert!(!rich.points.is_empty());

        let left = reconstruct_scene(
            &scene,
            &calibration,
            Some(250.0),
            Some((1280, 960)),
            "test",
            None,
            Some(0),
        );
        assert_eq!(
            left.camera.as_deref(),
            Some("IR_L"),
            "bit 0 is the bit-0 camera's view even though IR_R is the only match"
        );
        assert!(
            left.points.len() < rich.points.len(),
            "bit 0 reconstructs IR_L's half, not the richer IR_R"
        );

        let right = reconstruct_scene(
            &scene,
            &calibration,
            Some(250.0),
            Some((1280, 960)),
            "test",
            None,
            Some(1),
        );
        assert_eq!(right.camera.as_deref(), Some("IR_R"));
        assert_eq!(right.points.len(), rich.points.len());
    }

    #[test]
    fn camera_bit_falls_back_when_the_calibration_lacks_that_camera() {
        // A calibration carrying only IR_L, asked for bit 1 (IR_R): there
        // is no IR_R half to pin to, so the richer-half selector answers
        // for the camera that is present rather than refusing or
        // silently claiming IR_R. Mirrors `reconstruct_scene`'s docstring.
        let json = r#"{
            "axis": "horizontal",
            "lines": [],
            "cameras": [
                {"name": "IR_L",
                 "intrinsics": {"fx": 1498.5554, "fy": 1498.5507, "cx": 644.659,
                                "cy": 484.361, "width": 1280.0, "height": 960.0},
                 "sources": [{"distance_mm": 150.0}, {"distance_mm": 250.0},
                             {"distance_mm": 350.0}],
                 "lines": [
                    {"identity": "line-0", "coefficients": [100.0, 5000.0, 0.0],
                     "along_centre": 480.0, "along_scale": 240.0,
                     "along_support": [0.0, 960.0]}]}
            ],
            "sources": [{"distance_mm": 150.0}, {"distance_mm": 250.0},
                        {"distance_mm": 350.0}]
        }"#;
        let calibration = Calibration::from_json(json).expect("one-camera calibration");
        let scene = camera_test_summary(120.0);
        let result = reconstruct_scene(
            &scene,
            &calibration,
            Some(250.0),
            Some((1280, 960)),
            "test",
            None,
            Some(1),
        );
        assert_eq!(
            result.camera.as_deref(),
            Some("IR_L"),
            "bit 1 with no IR_R half falls back to the camera present"
        );
    }

    fn camera_test_summary(across: f64) -> SceneSummary {
        let mut summary = base_summary();
        summary.tracks = vec![(
            crate::pika_summary::SummaryTrack::Curve(Box::new(crate::pika_tracer::CurveTrack {
                points: vec![(500.0, across), (510.0, across)],
                row_step: 4,
                span: 0.5,
                width: 3.0,
                mid: across,
                mid_along: 500.0,
                drift: 0.0,
                slope: 0.0,
                residual: 0.0,
                peak: 60.0,
                arc: 10.0,
                id: 0,
                breaks: Vec::new(),
            })),
            crate::pika_summary::Repeat {
                observations: 3,
                spread: 0.0,
                std: 0.0,
            },
        )];
        summary
    }

    fn base_summary() -> SceneSummary {
        SceneSummary {
            min_signal: 1.0,
            min_signal_given: false,
            saturated_at: 250.0,
            min_prominence: 8.0,
            min_separation: 4,
            pattern_mean: 0.0,
            signal_level: None,
            pattern_max: 0,
            clipped_pixels: 0,
            lit_clipped_pixels: 0,
            shape: crate::pika_summary::Shape {
                blobs: 0,
                fields: None,
                note: None,
            },
            line_axis: "horizontal".to_string(),
            line_axis_note: String::new(),
            rows_with_signal: 0,
            profile_median: 0.0,
            profile_widest: 0.0,
            threshold_sweep: Vec::new(),
            lines_per_observation: Vec::new(),
            fan_phases: Vec::new(),
            fan_dominant: None,
            fan_selected: None,
            fan_unclassified: Vec::new(),
            control: crate::pika_summary::ControlNote::default(),
            lines: Vec::new(),
            tracks: Vec::new(),
        }
    }
}
