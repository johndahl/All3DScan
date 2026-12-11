//! M13.2 proof-of-concept: replay `line_stereo` over a *real* two-camera
//! stereo capture. Exploration only — prints what it finds across camera
//! order and signal floor so the real gate can be written against measured
//! behaviour.
//!
//! Why bench08/stereo-200 and not the m4 flat walls: the m4 `flat-*mm`
//! recordings are single-camera fan-calibration data — their two slot-tagged
//! frame groups are complementary (one camera lit, one dark) and the lit
//! views carry zero disparity (flat-150mm tag3084 and flat-150mm-r2 tag3340
//! both peak at columns [612, 703]). bench08/stereo-200 is the BENCH-08
//! purpose-built stereo recording: both imagers lit, ~287 px line separation
//! at a typed 200 mm — real stereo disparity.
//!
//! Camera identity is decided by content (which ordering triangulates to the
//! typed distance), never by the slot tag, per the M13 ground rules.

use all3dscan_engine::pika_line_stereo::{LineStereoConfig, line_stereo};
use all3dscan_engine::pika_replay::{buffer_of, load_recording};
use all3dscan_engine::pika_stereo::PikaStereo;
use all3dscan_engine::pika_tracer::Gray;
use std::collections::BTreeMap;
use std::path::PathBuf;

/// One noise-averaged lit view per IR camera, keyed by the metadata camera
/// tag (record field[1] in {3084, 3340}). Returns (view_3084, view_3340).
fn camera_views(dir: PathBuf) -> Option<(Gray, Gray)> {
    let recording = load_recording(&dir).ok()?;
    let width = recording.negotiated["width"].as_u64()? as usize;
    let height = recording.negotiated["height"].as_u64()? as usize;
    let n = width * height;
    let mut sum_a = vec![0f64; n];
    let mut sum_b = vec![0f64; n];
    let mut cnt_a = 0usize;
    let mut cnt_b = 0usize;
    for entry in &recording.entries {
        let meta = match entry.metadata.as_ref() {
            Some(m) => m,
            None => continue,
        };
        let mut counts: BTreeMap<u16, usize> = BTreeMap::new();
        for rec in &meta.records {
            if rec.fields.len() > 1 && (rec.fields[1] == 3084 || rec.fields[1] == 3340) {
                *counts.entry(rec.fields[1]).or_insert(0) += 1;
            }
        }
        let tag = match counts.into_iter().max_by_key(|(_, c)| *c) {
            Some((t, _)) => t,
            None => continue,
        };
        let buf = buffer_of(&recording, entry);
        if buf.len() != n {
            continue;
        }
        if tag == 3084 {
            for (s, &v) in sum_a.iter_mut().zip(buf.iter()) {
                *s += v as f64;
            }
            cnt_a += 1;
        } else {
            for (s, &v) in sum_b.iter_mut().zip(buf.iter()) {
                *s += v as f64;
            }
            cnt_b += 1;
        }
    }
    if cnt_a == 0 || cnt_b == 0 {
        return None;
    }
    for s in sum_a.iter_mut() {
        *s /= cnt_a as f64;
    }
    for s in sum_b.iter_mut() {
        *s /= cnt_b as f64;
    }
    Some((
        Gray::new(height, width, sum_a),
        Gray::new(height, width, sum_b),
    ))
}

#[test]
fn m13_poc_stereo_200() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..");
    let (view_a, view_b) = match camera_views(root.join("captures/bench08/stereo-200")) {
        Some(v) => v,
        None => {
            eprintln!("skip: bench08/stereo-200 is not on disk");
            return;
        }
    };
    let rig = PikaStereo::from_resource();

    // view_a = cam 3084, view_b = cam 3340. Sweep signal floor and both
    // orderings; the pair that lands near the typed 200 mm is the right one.
    let sweep = [
        (30.0f64, true),
        (50.0, true),
        (70.0, true),
        (90.0, true),
        (50.0, false),
        (70.0, false),
    ];
    for &(signal, a_is_left) in &sweep {
        let (left, right) = if a_is_left {
            (&view_a, &view_b)
        } else {
            (&view_b, &view_a)
        };
        let config = LineStereoConfig {
            trace_min_signal: signal,
            ..Default::default()
        };
        let result = line_stereo(left, right, &rig, &config);
        println!(
            "signal={signal:>4} 3084_is_left={a_is_left:<5}: L={} R={} coverage={:.2} median={:?}",
            result.tracks_left,
            result.tracks_right,
            result.coverage,
            result.median_depth_mm()
        );
        for track in &result.per_track {
            println!(
                "    track {:>2}: samples={:>3} matched={:>3} rej_gap={:>3} median={:?}",
                track.track,
                track.samples,
                track.matched,
                track.rejected_gap,
                track.median_depth_mm
            );
        }
    }
}

#[test]
fn m13_poc_stereo_400() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..");
    let (view_a, view_b) = match camera_views(root.join("captures/bench08/stereo-400")) {
        Some(v) => v,
        None => {
            eprintln!("skip: bench08/stereo-400 is not on disk");
            return;
        }
    };
    let rig = PikaStereo::from_resource();
    for &(signal, a_is_left) in &[(50.0f64, true), (70.0, true), (50.0, false), (70.0, false)] {
        let (left, right) = if a_is_left {
            (&view_a, &view_b)
        } else {
            (&view_b, &view_a)
        };
        let config = LineStereoConfig {
            trace_min_signal: signal,
            ..Default::default()
        };
        let result = line_stereo(left, right, &rig, &config);
        println!(
            "stereo-400 signal={signal:>4} 3084_is_left={a_is_left:<5}: L={} R={} coverage={:.2} median={:?}",
            result.tracks_left,
            result.tracks_right,
            result.coverage,
            result.median_depth_mm()
        );
    }
}
