//! Scratch: run line_stereo on averaged frames from captures OTHER than the
//! rotation set (02/09/10), to check the fragment stage generalizes. The
//! means are built with scratchpad/make_avgs.py (exposure_slot = camera tag,
//! verified byte-exact against scratchpad/live_avgs/recNN_*.bin).
//!
//! Env: GEN_DIR (default /tmp), GEN_NAMES (comma-separated prefixes of
//! `<name>_{0,1}.bin`). Run: `cargo test --test scratch_generalize -- --nocapture`.
use all3dscan_engine::pika_line_stereo::{LineStereoConfig, line_stereo};
use all3dscan_engine::pika_stereo::PikaStereo;
use all3dscan_engine::pika_tracer::Gray;

fn load(dir: &str, name: &str, slot: usize) -> Gray {
    let path = format!("{dir}/{name}_{slot}.bin");
    let bytes = std::fs::read(&path).unwrap_or_else(|e| panic!("{path}: {e}"));
    Gray::new(960, 1280, bytes.iter().map(|&b| b as f64).collect())
}

#[test]
fn scratch_generalize() {
    let dir = std::env::var("GEN_DIR").unwrap_or_else(|_| "/tmp".into());
    let names: Vec<String> = std::env::var("GEN_NAMES")
        .unwrap_or_else(|_| {
            "gen_12_05_145150,gen_12_04_193839,gen_12_05_011924,gen_12_04_165104".into()
        })
        .split(',')
        .map(|s| s.trim().to_string())
        .collect();
    let rig = PikaStereo::from_resource();
    for name in names {
        let left = load(&dir, &name, 0);
        let right = load(&dir, &name, 1);
        let mut config = LineStereoConfig::default();
        config.trace_min_signal = 20.0;
        config.debug_dump = true;
        // Header first: the debug dump prints during line_stereo, so this
        // keeps each capture's DBG lines inside its own section.
        println!("== {name}:");
        let result = line_stereo(&left, &right, &rig, &config);
        println!("== {name}: cov {:.2}", result.coverage);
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