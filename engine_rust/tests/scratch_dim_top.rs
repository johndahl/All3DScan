// Scratch probe: why does the tracer miss the dim top fragments of rec 09?
// Runs a gate matrix (flat floor vs ambient-subtracted vs adaptive floor)
// over the recorded cam-A mean and reports, per config, how many ridge
// points and traced curves land in the top region columns that no track
// covered (cols ~760-990, rows < 500).
use all3dscan_engine::pika_tracer::{
    AdaptiveFloor, Gray, RIDGE_MAX_OFFSET, RIDGE_MIN_STRENGTH, RIDGE_SIGMA, RIDGE_SIGMA_LADDER,
    RIDGE_SUPPRESS_RADIUS, TraceOptions, trace_curves_opts,
};

fn load_mean(path: &str) -> Gray {
    let raw = std::fs::read(path).expect("read mean");
    let values: Vec<f64> = raw.iter().map(|&b| b as f64).collect();
    Gray::new(960, 1280, values)
}

/// ridge points in the missing-fragment window (top third, cols 750-990)
fn ridge_in_top(image: &Gray, amp_floor: Option<f64>, floors: Option<&FloorMapAlias>) -> usize {
    let pts = all3dscan_engine::pika_tracer::ridge_points(
        image,
        RIDGE_MIN_STRENGTH,
        RIDGE_SIGMA,
        RIDGE_MAX_OFFSET,
        RIDGE_SUPPRESS_RADIUS,
        amp_floor,
        floors.map(|f| f),
        &RIDGE_SIGMA_LADDER,
    );
    pts.iter()
        .filter(|p| p.row < 500.0 && (750..=990).contains(&(p.col as i64)))
        .count()
}
type FloorMapAlias = all3dscan_engine::pika_tracer::FloorMap;

fn curves_in_top(tracks: &[all3dscan_engine::pika_tracer::CurveTrack]) -> Vec<String> {
    tracks
        .iter()
        .filter(|t| {
            t.points
                .iter()
                .any(|p| p.0 < 100.0 && (750..=990).contains(&(p.1 as i64)))
        })
        .map(|t| {
            // vertical axis: points are (along=row, across=col)
            let cols: Vec<f64> = t.points.iter().map(|p| p.1).collect();
            let rows: Vec<f64> = t.points.iter().map(|p| p.0).collect();
            format!(
                "cols {:.0}-{:.0} rows {:.0}-{:.0} n={}",
                cols.iter().cloned().fold(f64::INFINITY, f64::min),
                cols.iter().cloned().fold(f64::NEG_INFINITY, f64::max),
                rows.iter().cloned().fold(f64::INFINITY, f64::min),
                rows.iter().cloned().fold(f64::NEG_INFINITY, f64::max),
                t.points.len()
            )
        })
        .collect()
}

#[test]
fn scratch_dim_top_gate_matrix() {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../scratchpad/live_avgs/rec09_0.bin"
    );
    let raw = load_mean(path);
    let mut med = raw.values.clone();
    med.sort_by(|a, b| a.total_cmp(b));
    let bg = med[med.len() / 2];
    let sub = Gray::new(
        960,
        1280,
        raw.values.iter().map(|v| (*v - bg).max(0.0)).collect(),
    );
    println!("background median = {bg}");

    for (name, image, ms, opts) in [
        ("raw f20", &raw, 20.0, TraceOptions::default()),
        ("raw f12", &raw, 12.0, TraceOptions::default()),
        ("sub f20", &sub, 20.0, TraceOptions::default()),
        ("sub f12", &sub, 12.0, TraceOptions::default()),
        ("sub f8", &sub, 8.0, TraceOptions::default()),
        (
            "raw adapt(1.2,64,8,200)",
            &raw,
            20.0,
            TraceOptions {
                width_refine: false,
                adaptive_floor: Some(AdaptiveFloor {
                    k: 1.2,
                    block: 64,
                    lo: 8.0,
                    hi: 200.0,
                }),
                seed_strength: None,
            },
        ),
        (
            "sub adapt(1.2,64,5,200)",
            &sub,
            12.0,
            TraceOptions {
                width_refine: false,
                adaptive_floor: Some(AdaptiveFloor {
                    k: 1.2,
                    block: 64,
                    lo: 5.0,
                    hi: 200.0,
                }),
                seed_strength: None,
            },
        ),
    ] {
        let (t, _axis) = trace_curves_opts(image, ms, None, Some(24.0), &opts);
        let top = curves_in_top(&t);
        println!(
            "{name}: {} curves, ridge-in-top n/a, curves touching top window: {}",
            t.len(),
            if top.is_empty() {
                "none".to_string()
            } else {
                top.join(" | ")
            }
        );
    }

    // strength distribution of the ridges that DO exist in the window
    let pts = all3dscan_engine::pika_tracer::ridge_points(
        &raw,
        RIDGE_MIN_STRENGTH,
        RIDGE_SIGMA,
        RIDGE_MAX_OFFSET,
        RIDGE_SUPPRESS_RADIUS,
        Some(20.0),
        None,
        &RIDGE_SIGMA_LADDER,
    );
    let win: Vec<f64> = pts
        .iter()
        .filter(|p| p.row < 500.0 && (750..=990).contains(&(p.col as i64)))
        .map(|p| p.strength)
        .collect();
    if !win.is_empty() {
        let mut s = win.clone();
        s.sort_by(|a, b| a.total_cmp(b));
        println!(
            "window ridge strengths: n={} max={:.2} p99={:.2} p90={:.2} median={:.2} >=2.5: {}",
            s.len(),
            s[s.len() - 1],
            s[(s.len() as f64 * 0.99) as usize],
            s[(s.len() as f64 * 0.90) as usize],
            s[s.len() / 2],
            s.iter().filter(|v| **v >= 2.5).count()
        );
    }
    // same for a TRACKED top fragment (cols 482-560) as a reference
    let win2: Vec<f64> = pts
        .iter()
        .filter(|p| p.row < 500.0 && (482..=560).contains(&(p.col as i64)))
        .map(|p| p.strength)
        .collect();
    if !win2.is_empty() {
        let mut s = win2.clone();
        s.sort_by(|a, b| a.total_cmp(b));
        println!(
            "tracked-top strengths: n={} max={:.2} median={:.2}",
            s.len(),
            s[s.len() - 1],
            s[s.len() / 2]
        );
    }

    // end-to-end: the full matcher with the seed knob
    let right = load_mean(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../scratchpad/live_avgs/rec09_1.bin"
    ));
    let mut medb = right.values.clone();
    medb.sort_by(|a, b| a.total_cmp(b));
    let bgb = medb[medb.len() / 2];
    let sub_b = Gray::new(
        960,
        1280,
        right.values.iter().map(|v| (*v - bgb).max(0.0)).collect(),
    );
    println!("B background median = {bgb}");
    let rig = all3dscan_engine::pika_stereo::PikaStereo::from_resource();
    for (name, image, ms, seed) in [
        ("raw f20 s2.0", &raw, 20.0, Some(2.0)),
        ("raw f20 s1.0", &raw, 20.0, Some(1.0)),
        ("sub f12 s2.0", &sub, 12.0, Some(2.0)),
        ("sub f12 s1.5", &sub, 12.0, Some(1.5)),
        ("sub f8 s2.0", &sub, 8.0, Some(2.0)),
        ("sub f8 s1.5", &sub, 8.0, Some(1.5)),
    ] {
        let res = all3dscan_engine::pika_line_stereo::line_stereo(
            image,
            if name.starts_with("sub") {
                &sub_b
            } else {
                &right
            },
            &rig,
            &{
                let mut cfg = all3dscan_engine::pika_line_stereo::LineStereoConfig::default();
                cfg.trace_min_signal = ms;
                cfg.trace_seed_strength = seed;
                cfg
            },
        );
        let (ta, _) = trace_curves_opts(
            image,
            ms,
            None,
            Some(24.0),
            &TraceOptions {
                seed_strength: seed,
                ..Default::default()
            },
        );
        let top = curves_in_top(&ta);
        println!(
            "{name}: matches {} ; A curves {} ; top-window curves {}",
            res.matches.len(),
            ta.len(),
            if top.is_empty() {
                "none".to_string()
            } else {
                top.join(" | ")
            }
        );
    }

    // bench safety: the other live records, baseline vs lowered seed
    for rec in ["rec02", "rec09", "rec10"] {
        let la = load_mean(&format!(
            "{}/{rec}_0.bin",
            std::path::Path::new(path).parent().unwrap().display()
        ));
        let lb = load_mean(&format!(
            "{}/{rec}_1.bin",
            std::path::Path::new(path).parent().unwrap().display()
        ));
        for seed in [None, Some(2.0), Some(1.5), Some(1.0)] {
            let mut cfg = all3dscan_engine::pika_line_stereo::LineStereoConfig::default();
            cfg.trace_min_signal = 20.0;
            cfg.trace_seed_strength = seed;
            let res = all3dscan_engine::pika_line_stereo::line_stereo(&la, &lb, &rig, &cfg);
            let (ta, _) = trace_curves_opts(
                &la,
                20.0,
                None,
                Some(24.0),
                &TraceOptions {
                    seed_strength: seed,
                    ..Default::default()
                },
            );
            println!(
                "{rec} seed {:?}: matches {} ; A curves {} ; cov {:.2} ; ranges {}",
                seed,
                res.matches.len(),
                ta.len(),
                res.coverage,
                ta.iter()
                    .map(|t| {
                        let c: Vec<f64> = t.points.iter().map(|p| p.1).collect();
                        let r: Vec<f64> = t.points.iter().map(|p| p.0).collect();
                        format!(
                            "[c{:.0}-{:.0} r{:.0}-{:.0} n{}]",
                            c.iter().cloned().fold(f64::INFINITY, f64::min),
                            c.iter().cloned().fold(f64::NEG_INFINITY, f64::max),
                            r.iter().cloned().fold(f64::INFINITY, f64::min),
                            r.iter().cloned().fold(f64::NEG_INFINITY, f64::max),
                            t.points.len()
                        )
                    })
                    .collect::<Vec<_>>()
                    .join(" ")
            );
        }
    }

    // ridge-level gate effect, independent of following
    println!(
        "ridge-in-top raw f20: {}",
        ridge_in_top(&raw, Some(20.0), None)
    );
    println!(
        "ridge-in-top raw f12: {}",
        ridge_in_top(&raw, Some(12.0), None)
    );
    println!(
        "ridge-in-top sub f20: {}",
        ridge_in_top(&sub, Some(20.0), None)
    );
    println!(
        "ridge-in-top sub f8: {}",
        ridge_in_top(&sub, Some(8.0), None)
    );
    println!(
        "ridge-in-top sub f4: {}",
        ridge_in_top(&sub, Some(4.0), None)
    );
    println!(
        "ridge-in-top raw strength-only(no amp): {}",
        ridge_in_top(&raw, None, None)
    );
}
