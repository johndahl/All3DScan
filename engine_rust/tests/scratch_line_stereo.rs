//! Scratch: where does the epipolar walk actually go?
use all3dscan_engine::pika_line_stereo::*;
use all3dscan_engine::pika_stereo::PikaStereo;
use all3dscan_engine::pika_tracer::{Gray, trace_curves};

#[test]
fn scratch_epipolar_walk() {
    let rig = PikaStereo::from_resource();
    // A point straight ahead at 200 mm.
    let p = [0.0f64, 0.0, 200.0];
    let ((ul, vl), (ur, vr)) = rig.project_point(p).unwrap();
    println!("projected: left ({ul:.4}, {vl:.4}) right ({ur:.4}, {vr:.4})");

    // The ray behind the left pixel.
    let (xn, yn) = rig.left.ray(ul, vl);
    println!("ray: xn={xn:.6} yn={yn:.6}");

    // Walk it: at z=200 the walk must land on the true right pixel.
    let config = LineStereoConfig::default();
    let z = 200.0f64;
    let pt = [z * xn, z * yn, z];
    let q = [
        rig.rotation[0][0] * pt[0]
            + rig.rotation[0][1] * pt[1]
            + rig.rotation[0][2] * pt[2]
            + rig.translation[0],
        rig.rotation[1][0] * pt[0]
            + rig.rotation[1][1] * pt[1]
            + rig.rotation[1][2] * pt[2]
            + rig.translation[1],
        rig.rotation[2][0] * pt[0]
            + rig.rotation[2][1] * pt[1]
            + rig.rotation[2][2] * pt[2]
            + rig.translation[2],
    ];
    println!("q in right frame: {:?}", q);
    let (wur, wvr) = rig.right.project(q[0] / q[2], q[1] / q[2]);
    println!("walk projects to ({wur:.4}, {wvr:.4})  vs true ({ur:.4}, {vr:.4})");

    // And via the module's own polyline function (it is private, so
    // re-derive through line_stereo on a one-blob scene instead):
    let mut left = Gray::new(960, 1280, vec![0.0; 960 * 1280]);
    let mut right = Gray::new(960, 1280, vec![0.0; 960 * 1280]);
    for dy in -4..=4 {
        for dx in -4..=4 {
            let d2 = (dx * dx + dy * dy) as f64;
            let a = 2500.0 * (-0.5 * d2 / 1.69).exp();
            let li =
                ((vl.round() as isize + dy) as usize) * 1280 + (ul.round() as isize + dx) as usize;
            let ri =
                ((vr.round() as isize + dy) as usize) * 1280 + (ur.round() as isize + dx) as usize;
            left.values[li] += a;
            right.values[ri] += a;
        }
    }
    let result = line_stereo(&left, &right, &rig, &config);
    println!("single blob: {:?}", result.per_track);
    for m in result.matches.iter().take(3) {
        println!(
            "match: L{:?} R{:?} p{:?} gap{:.4}",
            m.left_pixel, m.right_pixel, m.point, m.gap_mm
        );
    }
}
