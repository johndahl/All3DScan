// Scratch bench: how does the pair-support gate (min_pair_matches) move
// assignment and coverage on the live records? The track DP is blind to
// how many samples a pair corroborates, so 3-4-sample shadow-edge stubs
// (rec09 R6/R8) win the smoothness contest against the true partners
// (R7/R9). Raising the gate should drop the stubs from the assignment.
use all3dscan_engine::pika_line_stereo::{LineStereoConfig, line_stereo};
use all3dscan_engine::pika_stereo::PikaStereo;
use all3dscan_engine::pika_tracer::Gray;

fn load_mean(path: &str) -> Gray {
    let raw = std::fs::read(path).expect("read mean");
    let values: Vec<f64> = raw.iter().map(|&b| b as f64).collect();
    Gray::new(960, 1280, values)
}

#[test]
fn scratch_support_gate() {
    let dir = std::path::Path::new(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../scratchpad/live_avgs"
    ));
    let rig = PikaStereo::from_resource();
    for rec in ["rec02", "rec09", "rec10"] {
        let la = load_mean(&dir.join(format!("{rec}_0.bin")).display().to_string());
        let lb = load_mean(&dir.join(format!("{rec}_1.bin")).display().to_string());
        for gate in [3usize, 8, 16, 32, 64] {
            let cfg = LineStereoConfig {
                trace_min_signal: 20.0,
                min_pair_matches: gate,
                ..Default::default()
            };
            let res = line_stereo(&la, &lb, &rig, &cfg);
            let per: Vec<String> = res
                .per_track
                .iter()
                .map(|t| format!("t{}:{}/{}", t.track, t.matched, t.samples))
                .collect();
            println!(
                "{rec} gate {gate}: matches {} cov {:.2} assign {} | {}",
                res.matches.len(),
                res.coverage,
                res.track_assignment,
                per.join(" ")
            );
        }
    }
}
