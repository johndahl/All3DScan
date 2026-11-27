//! Metric reconstruction from traced Pika laser-line positions.
//!
//! This is the runtime counterpart of the validated offline model in
//! `tools/pika_depth.py`. It deliberately starts after tracing: a scene summary
//! carries `(along, across)` positions and this module turns those into metric
//! points. The separation matters because calibration correctness and image
//! tracing quality are different claims; replaying known summaries proves the
//! former before the latter is wired to live buffers.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

use serde_json::Value;

const RANGE_SLACK: f64 = 1.2;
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

    let traced: BTreeSet<String> = array(summary.get("tracks"))
        .filter_map(|track| {
            track
                .get("id")
                .and_then(as_finite_f64)
                .map(|id| format!("line-{}", id as i64))
        })
        .collect();
    // A scene that sees only some of the calibration's lines - a card angled or
    // partly out of frame - is accepted: the lines it sees are reconstructed and
    // the rest are absent. Only a traced line the calibration has no fit for is
    // refused. A dropped line that shifted every rank after it is caught by the
    // geometry, not here: a position read through the wrong line's fit inverts
    // outside the supported range and comes back rejected, not as a wrong point.
    let unfitted: BTreeSet<String> = traced
        .into_iter()
        .filter(|name| !calibration.lines.contains_key(name))
        .collect();
    if !unfitted.is_empty() {
        problems.push(format!("this scene traced {}, which the calibration has no fit for (it was fitted on {})", joined(&unfitted), joined(&calibration.lines.keys().cloned().collect())));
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
    for position in traced_positions(summary) {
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
        problems.push(format!("no traced position came back inside the calibration's supported range ({}); a line may have dropped out and shifted the ranks, or the target is outside the range the calibration was fitted for", reasons));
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
    fn widens_the_fitted_range_by_the_reference_slack() {
        assert_eq!(supported_range((200.0, 300.0)), (180.0, 320.0));
    }
}
