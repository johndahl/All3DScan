//! Scratch 2: what does the tracer return for a drawn line?
use all3dscan_engine::pika_stereo::PikaStereo;
use all3dscan_engine::pika_tracer::{Gray, trace_curves};

#[test]
fn scratch_trace_drawn_line() {
    let rig = PikaStereo::from_resource();
    // One horizontal 3D line at z=200, y=0: project it densely.
    let mut left = Gray::new(960, 1280, vec![0.0; 960 * 1280]);
    let mut right = Gray::new(960, 1280, vec![0.0; 960 * 1280]);
    let half_w = 0.55 * 200.0 * 640.0 / rig.left.fx;
    let mut truth_l = Vec::new();
    let mut truth_r = Vec::new();
    for step in 0..=240 {
        let x = -half_w + 2.0 * half_w * step as f64 / 240.0;
        let ((ul, vl), (ur, vr)) = rig.project_point([x, 0.0, 200.0]).unwrap();
        truth_l.push((ul, vl));
        truth_r.push((ur, vr));
        for dy in -3..=3 {
            for dx in -3..=3 {
                let d2 = (dx * dx + dy * dy) as f64;
                let a = 2500.0 * (-0.5 * d2 / 1.69).exp();
                let li = ((vl.round() as isize + dy) as usize) * 1280
                    + (ul.round() as isize + dx) as usize;
                let ri = ((vr.round() as isize + dy) as usize) * 1280
                    + (ur.round() as isize + dx) as usize;
                left.values[li] += a;
                right.values[ri] += a;
            }
        }
    }
    let (tracks_l, axis_l) = trace_curves(&left, 400.0, None, Some(24.0));
    let (tracks_r, axis_r) = trace_curves(&right, 400.0, None, Some(24.0));
    println!(
        "axis L={axis_l} R={axis_r}; tracks {} {}",
        tracks_l.len(),
        tracks_r.len()
    );
    if let Some(t) = tracks_l.first() {
        println!(
            "L track samples={} arc={:.1} mid={:.2}",
            t.points.len(),
            t.arc,
            t.mid
        );
        println!("first samples: {:?}", &t.points[..3.min(t.points.len())]);
        println!("true first:    {:?}", &truth_l[..3]);
        // compare a middle sample
        let mid = t.points.len() / 2;
        println!(
            "L sample[{}]={:?} truth[{}]={:?}",
            mid, t.points[mid], mid, truth_l[mid]
        );
    }
    if let Some(t) = tracks_r.first() {
        let mid = t.points.len() / 2;
        println!(
            "R sample[{}]={:?} truth[{}]={:?}",
            mid, t.points[mid], mid, truth_r[mid]
        );
    }

    // Full matcher on this scene.
    use all3dscan_engine::pika_line_stereo::{LineStereoConfig, line_stereo};
    let result = line_stereo(&left, &right, &rig, &LineStereoConfig::default());
    println!("per_track: {:?}", result.per_track);
    for m in result.matches.iter().step_by(60) {
        println!(
            "match L{:?} R{:?} z={:.2} gap={:.4}",
            m.left_pixel, m.right_pixel, m.point[2], m.gap_mm
        );
    }
    // Sanity: what does the rig say about the FIRST traced left sample
    // and its true right partner?
    let t = tracks_l.first().unwrap();
    let lp = (t.points[0].0, t.points[0].1); // horizontal: (col, row)
    let (xn, yn) = rig.left.ray(lp.0, lp.1);
    println!("first L sample {:?} ray ({xn:.4},{yn:.4})", lp);
    // true right pixel of that 3D point:
    let s = 200.0;
    let p3 = [s * xn, s * yn, s];
    if let Some(((_, _), (ur2, vr2))) = rig.project_point(p3) {
        println!("true right pixel of first L sample: ({ur2:.2},{vr2:.2})");
    }
}
