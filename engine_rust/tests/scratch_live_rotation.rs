//! Scratch: dump the discrete decisions of line_stereo on the three live
//! means whose per-track outcomes rotated (rec 02/09/10 of
//! debug_logs/live-2026-12-10-073216). The means were dumped from Python
//! as raw u8 row-major 960x1280 to scratchpad/live_avgs/. Run with
//! `cargo test --test scratch_live_rotation -- --nocapture`.
use all3dscan_engine::pika_line_stereo::{LineStereoConfig, line_stereo};
use all3dscan_engine::pika_stereo::PikaStereo;
use all3dscan_engine::pika_tracer::Gray;

fn load(rec: &str, slot: usize) -> Gray {
    let path =
        format!("/home/john/creality_scanner_native/scratchpad/live_avgs/rec{rec}_{slot}.bin");
    let bytes = std::fs::read(&path).unwrap_or_else(|e| panic!("{path}: {e}"));
    Gray::new(960, 1280, bytes.iter().map(|&b| b as f64).collect())
}

#[test]
fn scratch_live_rotation() {
    let rig = PikaStereo::from_resource();
    for rec in ["02", "09", "10"] {
        let left = load(rec, 0);
        let right = load(rec, 1);
        let mut config = LineStereoConfig::default();
        config.trace_min_signal = 20.0;
        config.debug_dump = true;
        let result = line_stereo(&left, &right, &rig, &config);
        println!("== rec {rec}: cov {:.2}", result.coverage);
        for t in &result.per_track {
            println!("   tr{}: {}/{} matched", t.track, t.matched, t.samples);
        }
        for m in &result.matches {
            println!(
                "MATCH {} {:.2} {:.2} {:.2} {:.2} {:.2} {:.2} {:.2} {:.3}",
                m.track,
                m.left_pixel.0,
                m.left_pixel.1,
                m.right_pixel.0,
                m.right_pixel.1,
                m.point[0],
                m.point[1],
                m.point[2],
                m.gap_mm
            );
        }
    }
}
