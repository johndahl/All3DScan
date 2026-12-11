// Scratch probe: why do the last two short top fragments of rec 09
// (cam-A cols 580-629 and 1014-1023) stay untracked?
// Reports, per window: raw pixel stats, ridge counts/strengths at several
// amplitude floors, whether any traced curve touches the window, and the
// same ridge stats on cam B so the matching side can be judged too.
use all3dscan_engine::pika_tracer::{
    Gray, RIDGE_MAX_OFFSET, RIDGE_MIN_STRENGTH, RIDGE_SIGMA, RIDGE_SIGMA_LADDER,
    RIDGE_SUPPRESS_RADIUS, TraceOptions, trace_curves_opts,
};

fn load_mean(path: &str) -> Gray {
    let raw = std::fs::read(path).expect("read mean");
    let values: Vec<f64> = raw.iter().map(|&b| b as f64).collect();
    Gray::new(960, 1280, values)
}

fn ridge_stats(image: &Gray, c0: i64, c1: i64, amp_floor: Option<f64>) -> (usize, f64, f64) {
    let pts = all3dscan_engine::pika_tracer::ridge_points(
        image,
        RIDGE_MIN_STRENGTH,
        RIDGE_SIGMA,
        RIDGE_MAX_OFFSET,
        RIDGE_SUPPRESS_RADIUS,
        amp_floor,
        None,
        &RIDGE_SIGMA_LADDER,
    );
    let win: Vec<f64> = pts
        .iter()
        .filter(|p| p.row < 500.0 && (c0..=c1).contains(&(p.col as i64)))
        .map(|p| p.strength)
        .collect();
    if win.is_empty() {
        return (0, f64::NAN, f64::NAN);
    }
    let mut s = win;
    s.sort_by(|a, b| a.total_cmp(b));
    (s.len(), s[s.len() - 1], s[s.len() / 2])
}

fn window_stats(image: &Gray, c0: usize, c1: usize) -> (f64, f64, f64) {
    let mut vals: Vec<f64> = Vec::new();
    for row in 0..500 {
        for col in c0..=c1 {
            vals.push(image.values[row * 1280 + col]);
        }
    }
    vals.sort_by(|a, b| a.total_cmp(b));
    let max = vals[vals.len() - 1];
    let p99 = vals[(vals.len() as f64 * 0.99) as usize];
    let med = vals[vals.len() / 2];
    (max, p99, med)
}

fn curves_touching(
    tracks: &[all3dscan_engine::pika_tracer::CurveTrack],
    c0: i64,
    c1: i64,
) -> Vec<String> {
    tracks
        .iter()
        .filter(|t| {
            t.points
                .iter()
                .any(|p| p.0 < 500.0 && (c0..=c1).contains(&(p.1 as i64)))
        })
        .map(|t| {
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
fn scratch_last_two() {
    let dir = std::path::Path::new(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../scratchpad/live_avgs"
    ));
    let a = load_mean(&dir.join("rec09_0.bin").display().to_string());
    let b = load_mean(&dir.join("rec09_1.bin").display().to_string());

    for (name, c0, c1) in [("sliver1", 575, 635), ("sliver2", 1008, 1030)] {
        let (max, p99, med) = window_stats(&a, c0, c1);
        let (n20, s20max, s20med) = ridge_stats(&a, c0 as i64, c1 as i64, Some(20.0));
        let (n12, s12max, s12med) = ridge_stats(&a, c0 as i64, c1 as i64, Some(12.0));
        let (n0, s0max, s0med) = ridge_stats(&a, c0 as i64, c1 as i64, None);
        let (bmax, bp99, bmed) = window_stats(&b, c0, c1);
        let (bn20, bs20, _) = ridge_stats(&b, c0 as i64, c1 as i64, Some(20.0));
        let (bn0, bs0, _) = ridge_stats(&b, c0 as i64, c1 as i64, None);
        let tracks = trace_curves_opts(&a, 20.0, None, None, &TraceOptions::default()).0;
        let touch = curves_touching(&tracks, c0 as i64, c1 as i64);
        println!(
            "{name} cols {c0}-{c1}: A raw max {max:.0} p99 {p99:.0} med {med:.0} | \
             A ridges f20 {n20} (max {s20max:.2} med {s20med:.2}) f12 {n12} (max {s12max:.2}) none {n0} (max {s0max:.2}) | \
             B raw max {bmax:.0} p99 {bp99:.0} med {bmed:.0} | B ridges f20 {bn20} (max {bs20:.2}) none {bn0} (max {bs0:.2}) | \
             A curves touching: {}",
            if touch.is_empty() {
                "none".to_string()
            } else {
                touch.join(" | ")
            }
        );
    }

    // row-split: what does the detector see ABOVE the traced entry point?
    for (name, c0, c1, rmax) in [
        ("sliver1 top", 575, 635, 370.0),
        ("sliver2 top", 1008, 1030, 370.0),
    ] {
        let mut mx: f64 = 0.0;
        let mut vals: Vec<f64> = Vec::new();
        for row in 0..370 {
            for col in c0..=c1 {
                let v = a.values[row * 1280 + col];
                vals.push(v);
                mx = mx.max(v);
            }
        }
        vals.sort_by(|x, y| x.total_cmp(y));
        let p99 = vals[(vals.len() as f64 * 0.99) as usize];
        let pts = all3dscan_engine::pika_tracer::ridge_points(
            &a,
            RIDGE_MIN_STRENGTH,
            RIDGE_SIGMA,
            RIDGE_MAX_OFFSET,
            RIDGE_SUPPRESS_RADIUS,
            None,
            None,
            &RIDGE_SIGMA_LADDER,
        );
        let n = pts
            .iter()
            .filter(|p| p.row < rmax && (c0 as i64..=c1 as i64).contains(&(p.col as i64)))
            .count();
        println!("{name} rows<370: raw max {mx:.0} p99 {p99:.0} ; ridges(no amp floor) {n}");
    }

    // reference: a tracked top fragment (cols 482-560) with the same stats
    let (max, p99, med) = window_stats(&a, 482, 560);
    let (n20, s20max, s20med) = ridge_stats(&a, 482, 560, Some(20.0));
    let (n0, s0max, _) = ridge_stats(&a, 482, 560, None);
    println!(
        "tracked ref cols 482-560: A raw max {max:.0} p99 {p99:.0} med {med:.0} | ridges f20 {n20} (max {s20max:.2} med {s20med:.2}) none {n0} (max {s0max:.2})"
    );
}
