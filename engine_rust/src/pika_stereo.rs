//! Two-camera stereo calibration read from the Pika's own parameter
//! store, and the triangulation it enables.
//!
//! This is the Milestone-12 artifact: the store carries Brown intrinsics
//! for both 3D (IR) cameras and the rotation+translation between them
//! (`resources/pika_stereo_store.json`). What makes them worth trusting is
//! bench confirmation, not provenance: fitting the full disparity field of
//! three captures (150/200/400 mm, dozens of line x band offsets each)
//! using the stored numbers with ZERO free geometry - only the wall plane
//! per capture - leaves rms 1.29/0.75/0.72 px, and the fitted wall depths
//! land 161.5/203.0/402.0 mm where the tape said 150/200/400 (scratchpad/
//! stereo_field_fit.py, 2026-12-05). The alternative assignment of cameras
//! to model leaves rms 135/51/5.4 px, which is how the tag-to-camera
//! convention (tag 3084 = IR_L, tag 3340 = IR_R) was established.
//!
//! The convention statement belongs here in full because two earlier
//! records of it clashed over viewpoint: the store names IR_L/IR_R from
//! the scanner's own point of view, and tag 3084 sits behind the window on
//! the scanner's left, which is the right-hand window when facing the
//! device. That agrees with the November cover test ("covering the left
//! lens, facing the scanner, darkened slot 3340").
//!
//! A known limit, measured the same day: at 400 mm the slot tag stops
//! tracking which camera an image came from (12/4 and 4/12 against 16/16
//! at 150-200 mm). Anything identifying a frame's camera by tag alone is
//! safe only at short range; identity by line content works at all three.

use serde_json::Value;

const UNDISTORT_ITERATIONS: usize = 30;

/// One IR camera's Brown model as the store carries it: radial only,
/// `f = 1 + k1 r2 + k2 r2^2 + k3 r2^3`, `u = cx + fx xn f`.
#[derive(Clone, Debug, PartialEq)]
pub struct PikaCamera {
    pub fx: f64,
    pub fy: f64,
    pub cx: f64,
    pub cy: f64,
    pub distortion: [f64; 3],
}

impl PikaCamera {
    /// Distorted pixel from a normalized camera ray (x/z, y/z).
    pub fn project(&self, xn: f64, yn: f64) -> (f64, f64) {
        let r2 = xn * xn + yn * yn;
        let f = 1.0
            + self.distortion[0] * r2
            + self.distortion[1] * r2 * r2
            + self.distortion[2] * r2 * r2 * r2;
        (self.cx + self.fx * xn * f, self.cy + self.fy * yn * f)
    }

    /// Normalized ray behind a distorted pixel, by fixed-point inversion
    /// of the radial factor. Thirty iterations reproduce the reference
    /// model's values (scratchpad golden, agreement under 1e-6 px); the
    /// distortion here is mild enough that the fixed point is stable.
    pub fn ray(&self, u: f64, v: f64) -> (f64, f64) {
        let xn0 = (u - self.cx) / self.fx;
        let yn0 = (v - self.cy) / self.fy;
        let (mut xn, mut yn) = (xn0, yn0);
        for _ in 0..UNDISTORT_ITERATIONS {
            let r2 = xn * xn + yn * yn;
            let f = 1.0
                + self.distortion[0] * r2
                + self.distortion[1] * r2 * r2
                + self.distortion[2] * r2 * r2 * r2;
            xn = xn0 / f;
            yn = yn0 / f;
        }
        (xn, yn)
    }
}

/// The store's stereo pair: both cameras plus the left-to-right mapping.
/// A point `p` in the IR_L frame appears in the IR_R frame at
/// `rotation * p + translation`, millimetres.
#[derive(Clone, Debug)]
pub struct PikaStereo {
    pub left: PikaCamera,
    pub right: PikaCamera,
    pub rotation: [[f64; 3]; 3],
    pub translation: [f64; 3],
}

fn finite_camera(value: Option<&Value>) -> Option<PikaCamera> {
    let camera = value?;
    let get = |key: &str| camera.get(key)?.as_f64().filter(|x| x.is_finite());
    let distortion: [f64; 3] = camera
        .get("distortion")?
        .as_array()?
        .iter()
        .filter_map(|k| k.as_f64().filter(|x| x.is_finite()))
        .collect::<Vec<_>>()
        .try_into()
        .ok()?;
    Some(PikaCamera {
        fx: get("fx")?,
        fy: get("fy")?,
        cx: get("cx")?,
        cy: get("cy")?,
        distortion,
    })
}

impl PikaStereo {
    /// The calibration shipped in resources/, embedded so the engine
    /// needs no path argument and cannot silently run without it.
    pub fn from_resource() -> PikaStereo {
        Self::from_json(include_str!("../../resources/pika_stereo_store.json"))
            .expect("the shipped stereo calibration must parse")
    }

    pub fn from_json(text: &str) -> Result<PikaStereo, String> {
        let document: Value = serde_json::from_str(text)
            .map_err(|error| format!("the stereo calibration is not valid JSON: {error}"))?;
        let left = finite_camera(document.get("ir_left"))
            .ok_or_else(|| "ir_left is missing or not finite".to_string())?;
        let right = finite_camera(document.get("ir_right"))
            .ok_or_else(|| "ir_right is missing or not finite".to_string())?;
        let mapping = document
            .get("left_to_right")
            .ok_or_else(|| "left_to_right is missing".to_string())?;
        let numbers = |key: &str, want: usize| -> Option<Vec<f64>> {
            let items: Vec<f64> = mapping
                .get(key)?
                .as_array()?
                .iter()
                .filter_map(|x| x.as_f64().filter(|x| x.is_finite()))
                .collect();
            (items.len() == want).then_some(items)
        };
        let rotation = numbers("rotation", 9)
            .ok_or_else(|| "left_to_right.rotation needs nine finite numbers".to_string())?;
        let translation = numbers("translation", 3)
            .ok_or_else(|| "left_to_right.translation needs three finite numbers".to_string())?;
        // The store's own dump has been read out of a live device and
        // through float32; a sanity check against a wrong-shaped file,
        // not a trust decision. 60 mm is the pair's ballpark (67.8).
        let baseline = (translation[0] * translation[0]
            + translation[1] * translation[1]
            + translation[2] * translation[2])
            .sqrt();
        if !(30.0..=120.0).contains(&baseline) {
            return Err(format!(
                "left_to_right baseline {baseline:.2} mm is outside the plausible \
                 30-120 mm for this pair"
            ));
        }
        Ok(PikaStereo {
            left,
            right,
            rotation: [
                [rotation[0], rotation[1], rotation[2]],
                [rotation[3], rotation[4], rotation[5]],
                [rotation[6], rotation[7], rotation[8]],
            ],
            translation: [translation[0], translation[1], translation[2]],
        })
    }

    fn rotate_t(&self, p: [f64; 3]) -> [f64; 3] {
        [
            self.rotation[0][0] * p[0] + self.rotation[1][0] * p[1] + self.rotation[2][0] * p[2],
            self.rotation[0][1] * p[0] + self.rotation[1][1] * p[1] + self.rotation[2][1] * p[2],
            self.rotation[0][2] * p[0] + self.rotation[1][2] * p[1] + self.rotation[2][2] * p[2],
        ]
    }

    fn rotate(&self, p: [f64; 3]) -> [f64; 3] {
        [
            self.rotation[0][0] * p[0] + self.rotation[0][1] * p[1] + self.rotation[0][2] * p[2],
            self.rotation[1][0] * p[0] + self.rotation[1][1] * p[1] + self.rotation[1][2] * p[2],
            self.rotation[2][0] * p[0] + self.rotation[2][1] * p[1] + self.rotation[2][2] * p[2],
        ]
    }

    /// Pixels of a point given in the IR_L frame, in both cameras.
    pub fn project_point(&self, p: [f64; 3]) -> Option<((f64, f64), (f64, f64))> {
        if p[2] <= 0.0 {
            return None;
        }
        let left = self.left.project(p[0] / p[2], p[1] / p[2]);
        let q = self.rotate(p);
        let q = [
            q[0] + self.translation[0],
            q[1] + self.translation[1],
            q[2] + self.translation[2],
        ];
        if q[2] <= 0.0 {
            return None;
        }
        let right = self.right.project(q[0] / q[2], q[1] / q[2]);
        Some((left, right))
    }

    /// Where the two back-projected rays pass closest, in the IR_L frame,
    /// and the distance between those two closest points (mm). The gap is
    /// the honest validity signal: a matched pair of correct pixels gives
    /// microns; a mismatched pair gives tens of millimetres. That makes
    /// this the second channel the Milestone-12 gate asks for - fan-plane
    /// triangulation and stereo must agree, and the gap says whether this
    /// one is even self-consistent.
    pub fn triangulate(
        &self,
        left: (f64, f64),
        right: (f64, f64),
    ) -> Result<([f64; 3], f64), String> {
        let (xn_l, yn_l) = self.left.ray(left.0, left.1);
        let (xn_r, yn_r) = self.right.ray(right.0, right.1);
        let mut d_left = [xn_l, yn_l, 1.0];
        let norm = (d_left[0] * d_left[0] + d_left[1] * d_left[1] + d_left[2] * d_left[2]).sqrt();
        d_left = [d_left[0] / norm, d_left[1] / norm, d_left[2] / norm];
        // the right camera's ray lives in the RIGHT frame; everything
        // else here is the left frame, so it comes through the
        // transpose. Getting the direction backwards pins every ray
        // meet near the zero-disparity plane (~455 mm) whatever the
        // true depth - the scratch model showed exactly that symptom
        // before it was fixed.
        let mut d_right = self.rotate_t([xn_r, yn_r, 1.0]);
        let norm =
            (d_right[0] * d_right[0] + d_right[1] * d_right[1] + d_right[2] * d_right[2]).sqrt();
        d_right = [d_right[0] / norm, d_right[1] / norm, d_right[2] / norm];
        // origin of the right camera, in the left frame: rotateT(-t).
        let minus_t = [
            -self.translation[0],
            -self.translation[1],
            -self.translation[2],
        ];
        let o_right = self.rotate_t(minus_t);

        // least squares for s_l, s_r in  s_l d_l = o_right + s_r d_r
        let dd = d_left[0] * d_right[0] + d_left[1] * d_right[1] + d_left[2] * d_right[2];
        let dl_o = d_left[0] * o_right[0] + d_left[1] * o_right[1] + d_left[2] * o_right[2];
        let dr_o = d_right[0] * o_right[0] + d_right[1] * o_right[1] + d_right[2] * o_right[2];
        let det = 1.0 - dd * dd;
        if det < 1e-9 {
            return Err("rays parallel; stereo cannot triangulate".to_string());
        }
        let s_left = (dl_o - dd * dr_o) / det;
        let s_right = (dd * dl_o - dr_o) / det;
        if s_left <= 0.0 || s_right <= 0.0 {
            return Err("rays meet behind a camera".to_string());
        }
        let p_left = [s_left * d_left[0], s_left * d_left[1], s_left * d_left[2]];
        let p_right = [
            o_right[0] + s_right * d_right[0],
            o_right[1] + s_right * d_right[1],
            o_right[2] + s_right * d_right[2],
        ];
        let gap = {
            let (dx, dy, dz) = (
                p_left[0] - p_right[0],
                p_left[1] - p_right[1],
                p_left[2] - p_right[2],
            );
            (dx * dx + dy * dy + dz * dz).sqrt()
        };
        Ok((
            [
                0.5 * (p_left[0] + p_right[0]),
                0.5 * (p_left[1] + p_right[1]),
                0.5 * (p_left[2] + p_right[2]),
            ],
            gap,
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The golden table below is the scratch model of the fresh store
    /// dump (scratchpad, 2026-12-05, same Brown conventions as
    /// stereo_field_fit.py); the values pin this module's maths to it.
    struct Golden {
        p: [f64; 3],
        left: (f64, f64),
        right: (f64, f64),
        gap: f64,
    }

    fn golden() -> Vec<Golden> {
        vec![
            Golden {
                p: [0.0, 0.0, 203.0],
                left: (644.6588745, 484.3614502),
                right: (369.2916148, 505.4726883),
                gap: 7.617e-05,
            },
            Golden {
                p: [30.0, -20.0, 150.0],
                left: (945.3134233, 283.9257211),
                right: (485.1915725, 304.7468127),
                gap: 8.325e-05,
            },
            Golden {
                p: [-45.0, 10.0, 400.0],
                left: (475.8836072, 521.8669460),
                right: (448.7013786, 541.4698113),
                gap: 1.263e-04,
            },
            Golden {
                p: [60.0, 40.0, 250.0],
                left: (1005.4876560, 724.9132072),
                right: (821.2211723, 752.8499266),
                gap: 7.177e-05,
            },
            Golden {
                p: [-60.0, -40.0, 455.0],
                left: (446.6714034, 352.3702221),
                right: (451.1173268, 375.0459746),
                gap: 1.860e-04,
            },
            Golden {
                p: [0.0, 0.0, 150.0],
                left: (644.6588745, 484.3614502),
                right: (197.9487054, 505.9907820),
                gap: 5.628e-05,
            },
            Golden {
                p: [0.0, 0.0, 400.0],
                left: (644.6588745, 484.3614502),
                right: (612.4352176, 504.7218725),
                gap: 1.501e-04,
            },
        ]
    }

    #[test]
    fn shipped_calibration_parses_and_carries_the_store_values() {
        let stereo = PikaStereo::from_resource();
        // values as read from the device 2026-12-05 (float32 exact)
        assert!((stereo.left.fx - 1498.555419921875).abs() < 1e-9);
        assert!((stereo.right.cx - 648.2989501953125).abs() < 1e-9);
        let baseline = stereo.translation.iter().map(|x| x * x).sum::<f64>().sqrt();
        assert!((baseline - 67.836).abs() < 1e-3, "baseline {baseline}");
    }

    #[test]
    fn projection_matches_the_reference_model() {
        let stereo = PikaStereo::from_resource();
        for g in golden() {
            let ((u_l, v_l), (u_r, v_r)) = stereo.project_point(g.p).unwrap();
            assert!((u_l - g.left.0).abs() < 1e-4, "uL {} vs {}", u_l, g.left.0);
            assert!((v_l - g.left.1).abs() < 1e-4);
            assert!((u_r - g.right.0).abs() < 1e-4, "uR {u_r} vs {}", g.right.0);
            assert!((v_r - g.right.1).abs() < 1e-4);
        }
    }

    #[test]
    fn triangulation_recovers_the_point_and_a_micron_gap() {
        let stereo = PikaStereo::from_resource();
        for g in golden() {
            let (p, gap) = stereo.triangulate(g.left, g.right).unwrap();
            for axis in 0..3 {
                assert!(
                    (p[axis] - g.p[axis]).abs() < 1e-3,
                    "axis {axis}: {} vs {}",
                    p[axis],
                    g.p[axis]
                );
            }
            assert!(gap < 5e-4, "gap {gap}");
        }
    }

    #[test]
    fn inconsistent_pixels_show_up_in_the_gap_and_consistent_ones_do_not() {
        // what the gap does and does not catch is the two-channel gate's
        // validity signal, so pin it. A row (off-epipolar) mismatch is
        // inconsistency: ten rows gives a millimetre of gap, a hundred
        // rows nearly a centimetre. A column (epipolar) mismatch is not
        // inconsistency at all - it is what disparity means: it moves
        // the meet point in depth and keeps the rays meeting.
        let stereo = PikaStereo::from_resource();
        let g = &golden()[1];
        let (p10, gap) = stereo
            .triangulate(g.left, (g.right.0, g.right.1 + 10.0))
            .unwrap();
        assert!(gap > 0.5, "a ten-row mismatch must show: {gap}");
        let (_, gap0) = stereo
            .triangulate(g.left, (g.right.0, g.right.1 + 100.0))
            .unwrap();
        assert!(gap0 > 5.0, "a hundred-row mismatch must shout: {gap0}");
        let (pdepth, gapepi) = stereo
            .triangulate(g.left, (g.right.0 + 10.0, g.right.1))
            .unwrap();
        assert!(
            gapepi < 0.05,
            "epipolar disparity must not look inconsistent: {gapepi}"
        );
        assert!(
            (pdepth[2] - p10[2]).abs() > 0.5,
            "...but it must move the depth"
        );
    }

    #[test]
    fn behind_camera_points_are_refused() {
        // pixels that put the two rays meeting behind the cameras:
        // one ray hard out to the left in each image, the pair of
        // rays that no scene point can produce
        let stereo = PikaStereo::from_resource();
        let result = stereo.triangulate((100.0, 484.0), (1180.0, 491.0));
        match result {
            Ok((p, gap)) => panic!("accepted a behind-camera meet at {p:?} gap {gap}"),
            Err(_) => {}
        }
    }

    #[test]
    fn a_wrong_baseline_is_refused_at_the_door() {
        // a file shaped like the artifact but from another device should
        // not load as this scanner's calibration
        let text = include_str!("../../resources/pika_stereo_store.json")
            .replace("-67.662704", "-6.7662704");
        assert!(PikaStereo::from_json(&text).is_err());
    }
}
