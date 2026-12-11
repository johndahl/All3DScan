//! Scratch 3: curve scene, match-by-match against truth.
use all3dscan_engine::pika_line_stereo::{LineStereoConfig, line_stereo};
use all3dscan_engine::pika_stereo::PikaStereo;
use all3dscan_engine::pika_tracer::{Gray, trace_curves};

const WIDTH: usize = 1280;
const HEIGHT: usize = 960;

fn draw_blob(frame: &mut Gray, col: f64, row: f64, sigma: f64, amplitude: f64) {
    let radius = (3.0 * sigma).ceil() as usize;
    let col_i = col.round() as isize;
    let row_i = row.round() as isize;
    for dy in -(radius as isize)..=(radius as isize) {
        for dx in -(radius as isize)..=(radius as isize) {
            let cx = col_i + dx;
            let cy = row_i + dy;
            if cx < 0 || cy < 0 || (cx as usize) >= frame.cols || (cy as usize) >= frame.rows {
                continue;
            }
            let d2 = (dx as f64 - (col - col_i as f64)).powi(2)
                + (dy as f64 - (row - row_i as f64)).powi(2);
            frame.values[cy as usize * frame.cols + cx as usize] +=
                amplitude * (-0.5 * d2 / (sigma * sigma)).exp();
        }
    }
}

#[test]
fn scratch_curve_scene() {
    let rig = PikaStereo::from_resource();
    let z_mm = 250.0f64;
    let mut left = Gray::new(HEIGHT, WIDTH, vec![0.0; HEIGHT * WIDTH]);
    let mut right = Gray::new(HEIGHT, WIDTH, vec![0.0; HEIGHT * WIDTH]);
    let half_w = 0.55 * z_mm * (WIDTH as f64 / 2.0) / rig.left.fx;
    let half_h = 0.55 * z_mm * (HEIGHT as f64 / 2.0) / rig.left.fy;
    // Per-line ground truth pixels, dense.
    let mut truth_l: Vec<Vec<(f64, f64)>> = Vec::new();
    let mut truth_r: Vec<Vec<(f64, f64)>> = Vec::new();
    let mut truth_z: Vec<Vec<f64>> = Vec::new();
    for line in 0..3 {
        let fraction = -1.0 + 2.0 * line as f64 / 2.0;
        let y = fraction * half_h;
        let mut pl = Vec::new();
        let mut pr = Vec::new();
        let mut pz = Vec::new();
        for step in 0..=240 {
            let x = -half_w + 2.0 * half_w * step as f64 / 240.0;
            let z = z_mm + 0.06 * z_mm * (x / half_w).sin();
            let ((ul, vl), (ur, vr)) = rig.project_point([x, y, z]).unwrap();
            pl.push((ul, vl));
            pr.push((ur, vr));
            pz.push(z);
            draw_blob(&mut left, ul, vl, 1.3, 2500.0);
            draw_blob(&mut right, ur, vr, 1.3, 2500.0);
        }
        truth_l.push(pl);
        truth_r.push(pr);
        truth_z.push(pz);
    }

    let result = line_stereo(&left, &right, &rig, &LineStereoConfig::default());
    println!("per_track:");
    for s in &result.per_track {
        println!("  {:?}", s);
    }
    // For track 0, compare matched z against the truth z at the same
    // left column (nearest truth sample).
    let t0 = result
        .matches
        .iter()
        .filter(|m| m.track == 0)
        .collect::<Vec<_>>();
    println!("track0 matches: {}", t0.len());
    for m in t0.iter().step_by(30) {
        let ul = m.left_pixel.0;
        let nearest = truth_l[0]
            .iter()
            .enumerate()
            .min_by(|a, b| (a.1.0 - ul).abs().partial_cmp(&(b.1.0 - ul).abs()).unwrap())
            .map(|(i, _)| i)
            .unwrap();
        println!(
            "  L{:?} R{:?} z={:.1} gap={:.3} | truth z={:.1} truth R{:?}",
            m.left_pixel,
            m.right_pixel,
            m.point[2],
            m.gap_mm,
            truth_z[0][nearest],
            truth_r[0][nearest]
        );
    }
    // How far are the traced R tracks from the drawn ones?
    let (tracks_r, axis_r) = trace_curves(&right, 400.0, None, Some(24.0));
    println!("R tracks: {} axis {}", tracks_r.len(), axis_r);
    for (ti, t) in tracks_r.iter().enumerate() {
        let mid = t.points.len() / 2;
        let p = t.points[mid];
        // nearest drawn right pixel
        let mut best: (f64, usize, (f64, f64)) = (f64::INFINITY, 0, (0.0, 0.0));
        for (li, line) in truth_r.iter().enumerate() {
            for &(u, v) in line.iter() {
                let d = ((u - p.0).powi(2) + (v - p.1).powi(2)).sqrt();
                if d < best.0 {
                    best = (d, li, (u, v));
                }
            }
        }
        println!(
            "  R track {ti} mid {:?} -> nearest drawn line {} at {:?} dist {:.2}",
            p, best.1, best.2, best.0
        );
    }
}
