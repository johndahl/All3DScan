// Scratch diagnostic: map the 3D region both IR cameras see inside the frame,
// per depth, so the synthetic line-stereo scene can be sized to the overlap
// instead of spilling ridges off the right edge. Delete before commit.
use all3dscan_engine::pika_stereo::PikaStereo;

const W: f64 = 1280.0;
const H: f64 = 960.0;

fn both_see(rig: &PikaStereo, p: [f64; 3]) -> bool {
    if let Some(((ul, vl), (ur, vr))) = rig.project_point(p) {
        ul >= 0.0 && ul < W && vl >= 0.0 && vl < H && ur >= 0.0 && ur < W && vr >= 0.0 && vr < H
    } else {
        false
    }
}

#[test]
fn overlap_region() {
    let rig = PikaStereo::from_resource();
    for z in [150.0, 200.0, 250.0, 400.0] {
        let mut xmin = f64::INFINITY;
        let mut xmax = f64::NEG_INFINITY;
        let mut ymin = f64::INFINITY;
        let mut ymax = f64::NEG_INFINITY;
        let mut any = false;
        let mut xi = -140.0;
        while xi <= 140.0 {
            let mut yi = -120.0;
            while yi <= 120.0 {
                if both_see(&rig, [xi, yi, z]) {
                    any = true;
                    xmin = xmin.min(xi);
                    xmax = xmax.max(xi);
                    ymin = ymin.min(yi);
                    ymax = ymax.max(yi);
                }
                yi += 2.0;
            }
            xi += 2.0;
        }
        if any {
            println!(
                "z={z:>5}: overlap x[{xmin:>7.1},{xmax:>7.1}] (w={:>6.1})  y[{ymin:>7.1},{ymax:>7.1}] (h={:>6.1})",
                xmax - xmin,
                ymax - ymin
            );
        } else {
            println!("z={z:>5}: EMPTY overlap");
        }
    }
}
