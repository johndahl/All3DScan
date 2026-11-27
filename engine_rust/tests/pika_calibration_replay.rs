use all3dscan_engine::pika_calibration::{load_calibration, reconstruct};
use all3dscan_engine::pika_replay::{load_recording, observations};
use serde_json::Value;
use std::fs;
use std::path::Path;

#[test]
fn replayed_m4_scene_matches_the_python_reference() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let calibration =
        load_calibration(root.join("captures/m4/depth_calibration_geometry.json")).unwrap();
    let summary: Value = serde_json::from_str(
        &fs::read_to_string(root.join("captures/m4/flat-250mm/scene.json")).unwrap(),
    )
    .unwrap();
    let native = reconstruct(&summary, &calibration);
    assert_eq!(native.status, "reconstructed", "{:?}", native.problems);

    let output = std::process::Command::new("python3")
        .current_dir(root)
        .args(["-c", r#"import json, sys; sys.path.insert(0, 'tools'); import pika_depth; calibration = pika_depth.load_calibration('captures/m4/depth_calibration_geometry.json'); summary = json.load(open('captures/m4/flat-250mm/scene.json')); result = pika_depth.reconstruct(summary, calibration); print(json.dumps(result))"#])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let reference: Value = serde_json::from_slice(&output.stdout).unwrap();

    assert_eq!(
        native.points.len(),
        reference["points"].as_array().unwrap().len()
    );
    for (point, expected) in native
        .points
        .iter()
        .zip(reference["points"].as_array().unwrap())
    {
        for key in ["depth_mm", "x_mm", "y_mm", "z_mm"] {
            let actual = match key {
                "depth_mm" => point.depth_mm,
                "x_mm" => point.x_mm,
                "y_mm" => point.y_mm,
                _ => point.z_mm,
            };
            assert!(
                (actual - expected[key].as_f64().unwrap()).abs() < 1e-9,
                "{key}"
            );
        }
    }
}

#[test]
fn replayed_m4_buffers_match_the_python_replay_reference() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let recording = load_recording(root.join("captures/m4/flat-250mm")).unwrap();
    let native = observations(&recording, None, true).unwrap();

    let output = std::process::Command::new("python3")
        .current_dir(root)
        .args(["tools/pika_replay.py", "captures/m4/flat-250mm", "--json"])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let reference: Value = serde_json::from_slice(&output.stdout).unwrap();

    assert_eq!(native.summary.buffers, reference["summary"]["buffers"]);
    assert_eq!(
        native.summary.usable_buffers,
        reference["summary"]["usable_buffers"]
    );
    assert_eq!(
        native.summary.observations,
        reference["summary"]["observations"]
    );
    assert_eq!(native.summary.rejects, reference["summary"]["rejects"]);
    assert_eq!(
        native.summary.levels_bimodal,
        reference["summary"]["levels_bimodal"].as_bool().unwrap()
    );

    let expected_observations = reference["observations"].as_array().unwrap();
    assert_eq!(native.observations.len(), expected_observations.len());
    for (actual, expected) in native.observations.iter().zip(expected_observations) {
        assert_eq!(actual.period, expected["period"].as_u64().unwrap() as usize);
        assert_eq!(
            actual.buffers[0],
            expected["buffers"][0].as_u64().unwrap() as usize
        );
        assert_eq!(
            actual.buffers[1],
            expected["buffers"][1].as_u64().unwrap() as usize
        );
        assert_eq!(actual.gap_us, expected["gap_us"].as_u64().unwrap());
        assert_eq!(
            actual.metadata_records,
            expected["metadata_records"].as_u64().unwrap() as usize
        );
        assert_eq!(
            actual.lit.map(|value| value as u64),
            expected.get("lit").and_then(Value::as_u64)
        );
        assert_eq!(
            actual.ambient.map(|value| value as u64),
            expected.get("ambient").and_then(Value::as_u64)
        );
        assert_eq!(
            actual.lit_by.as_deref(),
            expected.get("lit_by").and_then(Value::as_str)
        );
    }
}
