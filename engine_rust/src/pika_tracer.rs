//! The curve tracer, mirrored in Rust from `tools/pika_scene.py`.
//!
//! This is the same algorithm the offline Python tools run: a Steger-style
//! ridge detector (dominant Hessian eigenvalue of the Gaussian-smoothed
//! image, sub-pixel Newton step along the ridge normal, thinning along the
//! normal) followed by an active follower that re-detects the ridge at every
//! step, and a merge that unifies follows which landed on the same line. It
//! replaces the band tracer's "one column per row" model, which smears a
//! line that bends toward horizontal into a plateau - measured on the
//! curved target, that is exactly where the band tracer loses lines.
//!
//! The contract, not the bit pattern, is what is mirrored: given the same
//! difference image, `trace_curves` here returns the same track shape
//! `pika_scene.trace_curves` does (samples ordered along the curve, arc
//! length, mid, drift, slope, id by mid), and a parity test in
//! `tests/test_python_tools.py` pins the two against each other on the
//! same synthetic frames. The Python tests that qualify it on bench
//! captures (`--tracer curves`, m4 triangulation at 4.70 mm worst) apply
//! to the behaviour this mirror has to reproduce.
//!
//! Every numeric convention of the numpy original is carried over
//! deliberately, because the parity test only holds if they match:
//! `np.convolve(..., 'valid')` semantics on edge-replicated data,
//! round-half-to-even for the thinning offsets (`np.rint`) and for the
//! nearest-pixel sample, stable sorts on ties, and the median as the mean
//! of the two middle values.

use rayon::prelude::*;
use std::cmp::Ordering;

/// The Gaussian width the image is smoothed with before its second
/// derivatives are read; also the reference scale every strength number
/// in this module is stated in.
pub const RIDGE_SIGMA: f64 = 1.4;
/// The sigma ladder the ridge detector evaluates, smallest first. One
/// sigma cannot answer for a whole scene: a wall line one or two pixels
/// wide answers at 1.4, but a line wrapped over a ball measures 4-7 px
/// wide in the raw difference frames (measured on captures/step5-ball,
/// against the wall's 2-3), and its curvature at 1.4 is weak no matter
/// how strong the light is. Each pixel keeps whichever rung answers
/// strongest, judged as sigma^2 x the dominant Hessian eigenvalue
/// (Lindeberg's normalization), which makes profiles of different width
/// comparable. Mirror of `RIDGE_SIGMA_LADDER` in `pika_scene.py`.
pub const RIDGE_SIGMA_LADDER: [f64; 3] = [1.4, 2.0, 2.8];
/// The scale-normalized curvature a pixel must reach to be a ridge,
/// stated at RIDGE_SIGMA. A SHAPE floor only: the light level is the
/// separate `amp_floor` gate at ridge_points, the same currency as
/// `min_signal` everywhere else. The old practice of scaling this one
/// number by the scene's light threshold conflated the two and starved
/// every blurrier ridge in the frame (the measured ball-arc kill,
/// progress.md 2026-12-04: Hessian 4.85 against a floor of 5.03 while
/// the light reached 20+ levels).
pub const RIDGE_MIN_STRENGTH: f64 = 1.0;
/// How far the Newton step may move a ridge point off its pixel at
/// RIDGE_SIGMA; the bound scales with the winning sigma, since a profile
/// smoothed to sigma is a degree wider than one at the reference. More
/// than that means the quadratic model has broken down (a corner, a
/// crossing, a clipped top) and the point is refused rather than trusted.
pub const RIDGE_MAX_OFFSET: f64 = 1.0;
/// A ridge point survives only if it is the strongest along its own normal
/// within this radius, which keeps one line from producing a stack of
/// parallel ridge points across its width.
pub const RIDGE_SUPPRESS_RADIUS: usize = 2;
/// How far the follower steps along its running direction each move.
pub const FOLLOW_STEP: f64 = 2.0;
/// Half-width, in pixels, of the across-the-line search at each step.
pub const FOLLOW_SEARCH: isize = 4;
/// Consecutive steps with no ridge found before the line is given up.
/// Step 9 policy (2026-12-05): the tolerated break is stated in line
/// widths, not frames - 12 steps of 2 px is ~24 px along the line,
/// roughly eight widths of a 3 px line. Speckle gaps are jumped;
/// silhouette occlusions (tens of px, ball and BENCH-03 cells) stay
/// beyond it BY DESIGN - extrapolating that far wanders onto
/// neighbouring structure, so those breaks must be closed by IDENTITY
/// (step 10), not by blind following. The gate widens during a gap by
/// one pixel per two missed steps to at most +4: prediction
/// uncertainty grows with the extrapolation distance, and the widened
/// gate is what a constant one refused.
pub const FOLLOW_MAX_GAP: usize = 12;
/// A seed must be at least this strong to start a follow, in ridge
/// strength at RIDGE_SIGMA (the detector reports scale-normalized
/// strength converted back to those units, so the floor means the same
/// whatever scale won). Bench-set and re-measured on 2026-12-05 when the
/// detector became scale-space: at 4.0 the ball capture's arc seeds -
/// which win at sigma 2.0-2.8 with normalized strengths around 2.5 -
/// never start a follow; at 2.5 m4-200mm traces the same 7 curves to the
/// px, m4-300mm gains three real full-height wall lines, and the ball
/// capture gains six curves in the ball region including a 169 px arc.
/// The follower itself is gated on light, so a weak seed that cannot
/// keep finding lit ridge dies within a few steps.
///
/// 2026-12-11: lowered to 1.0 after the dim-top probe on the live
/// records (scratch_dim_top.rs): the untracked top fragments of rec 09
/// carry ridge strengths up to 2.82 with a single ridge >= 2.5, while
/// the tracked top fragment medians 2.45 - the old 2.5 floor sat exactly
/// between the two populations and blocked real full-height lines.
/// At 1.0 all three missing fragments trace on rec 09 and the extra
/// curve on rec 02 is likewise a real 245-sample fragment; matches rise
/// 12-27% on all three live records with no spurious curve observed.
/// Operator waived the geometry bench for this change; the follower's
/// light gate still kills seeds that cannot keep finding lit ridge.
pub const FOLLOW_SEED_STRENGTH: f64 = 1.0;
/// The hard cap on one follow direction's steps. A real line on the
/// Pika's 1280x960 frame is at most its diagonal (1600 px) long, and the
/// follower moves FOLLOW_STEP (2 px) per step, so no real line needs more
/// than 800 steps in one direction; 1200 leaves half again as much room
/// for gap extrapolation. The cap exists for the case the break test does
/// not catch: at a floor below the scene's signal the follower never finds
/// a ridge dim enough to quit, so a noise trace wanders until this stops
/// it. Measured 2026-12-10 on a dim recording at floor 13: one view's
/// follow ran 2.61 s under the old bare 5000 and 0.22 s under 1200, with
/// every healthy floor's coverage bit-identical. Revisit if the frame or
/// FOLLOW_STEP changes.
const FOLLOW_GUARD: usize = 1200;

/// A grey image, row-major. The scene's lit-minus-ambient difference.
#[derive(Clone, Debug, PartialEq)]
pub struct Gray {
    pub rows: usize,
    pub cols: usize,
    pub values: Vec<f64>,
}

impl Gray {
    pub fn new(rows: usize, cols: usize, values: Vec<f64>) -> Gray {
        Gray { rows, cols, values }
    }

    pub fn at(&self, row: usize, col: usize) -> f64 {
        self.values[row * self.cols + col]
    }

    /// The same image seen with rows and columns swapped, which is how a
    /// pattern whose lines run left to right is put in the same orientation
    /// as one whose lines run top to bottom.
    pub fn transposed(&self) -> Gray {
        // Blocked, not the naive element walk: the naive loop writes one
        // element per cache line and was a quarter of a live job
        // (measured 2026-12-07). Each tile is loaded row by row (source
        // contiguous) into L1 and stored column by column (destination
        // contiguous), so neither side walks a cache line per element.
        // The destination is uninitialised rather than zeroed: the tile
        // loop writes every index exactly once, and vec![0.0; n] was
        // memsetting the whole buffer just to overwrite it.
        const TILE: usize = 32;
        let len = self.values.len();
        let mut storage: Vec<std::mem::MaybeUninit<f64>> = Vec::with_capacity(len);
        let mut tile = [0.0f64; TILE * TILE];
        let values: Vec<f64>;
        // SAFETY: length set to match capacity, and every element is
        // written by the tile loop below before `storage` is read or
        // handed to Gray.
        unsafe {
            storage.set_len(len);
            for r0 in (0..self.rows).step_by(TILE) {
                let rh = TILE.min(self.rows - r0);
                for c0 in (0..self.cols).step_by(TILE) {
                    let cw = TILE.min(self.cols - c0);
                    for r in 0..rh {
                        let src = (r0 + r) * self.cols + c0;
                        tile[r * TILE..r * TILE + cw].copy_from_slice(&self.values[src..src + cw]);
                    }
                    for c in 0..cw {
                        let base = (c0 + c) * self.rows + r0;
                        for r in 0..rh {
                            storage[base + r].write(tile[r * TILE + c]);
                        }
                    }
                }
            }
            // A transmute, not from_raw_parts: the storage Vec still
            // owns the buffer, and re-wrapping the pointer would let
            // both free it (measured the hard way: tcache double free).
            values = std::mem::transmute(storage);
        }
        Gray {
            rows: self.cols,
            cols: self.rows,
            values,
        }
    }
}

/// One sub-pixel ridge center: where it sits, how sharply intensity falls
/// across the line there, and the unit tangent along the line.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct RidgePoint {
    pub row: f64,
    pub col: f64,
    pub strength: f64,
    pub tx: f64,
    pub ty: f64,
}

/// A traced line, in the same shape `pika_scene.trace_curves` and
/// `trace_lines` return: samples ordered along the curve, its arc length,
/// its middle across value, and an id assigned by that middle.
#[derive(Clone, Debug, PartialEq)]
pub struct CurveTrack {
    /// (along, across) samples ordered along the curve. Also the `rows`
    /// field of the Python track dict: the same pairs.
    pub points: Vec<(f64, f64)>,
    pub row_step: usize,
    /// Arc length as a fraction of the frame's along-extent.
    pub span: f64,
    /// Median line width across itself, in pixels.
    pub width: f64,
    /// The curve's across value at its middle along.
    pub mid: f64,
    pub mid_along: f64,
    pub drift: f64,
    pub slope: f64,
    pub residual: f64,
    pub peak: f64,
    pub arc: f64,
    pub id: usize,
    /// Breakpoints inside this track: each entry is
    /// [row_a, col_a, row_b, col_b], two consecutive along-curve
    /// samples with MORE than a step-plus-search gap between them -
    /// the follower lost the line there, extrapolated, and re-found
    /// it (or the pieces were joined). Nothing between the two was
    /// measured. Empty when the follow never lost the line.
    pub breaks: Vec<[f64; 4]>,
}

/// A 1-D Gaussian and its first and second derivatives, area-normalized.
fn gaussian_derivatives(sigma: f64) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let radius = (3.0 * sigma).ceil().max(1.0) as usize;
    let n = 2 * radius + 1;
    let mut g = vec![0.0; n];
    for (k, item) in g.iter_mut().enumerate() {
        let x = k as f64 - radius as f64;
        *item = (-0.5 * (x / sigma) * (x / sigma)).exp();
    }
    let total: f64 = g.iter().sum();
    for item in g.iter_mut() {
        *item /= total;
    }
    let g1: Vec<f64> = (0..n)
        .map(|k| {
            let x = k as f64 - radius as f64;
            -(x / (sigma * sigma)) * g[k]
        })
        .collect();
    let g2: Vec<f64> = (0..n)
        .map(|k| {
            let x = k as f64 - radius as f64;
            ((x * x - sigma * sigma) / sigma.powi(4)) * g[k]
        })
        .collect();
    (g, g1, g2)
}

/// The working scalar of the convolution/eigen/NMS machinery. It runs
/// in f64 on the reference path and in f32 on the production path:
/// the images are 8-bit, and halving the memory traffic of the five
/// convolutions is the win, with an error budget (~1e-7 relative on
/// values under 256) far inside the consumer-unit parity the tracer
/// tests state (px and 0.2-strength, not ulps).
trait Scalar:
    Copy
    + PartialOrd
    + std::ops::Add<Output = Self>
    + std::ops::Sub<Output = Self>
    + std::ops::Mul<Output = Self>
    + std::ops::Neg<Output = Self>
    + std::ops::Div<Output = Self>
    + std::ops::AddAssign
{
    const ZERO: Self;
    fn from_f64(value: f64) -> Self;
    fn to_f64(self) -> f64;
    fn sqrt(self) -> Self;
    fn abs(self) -> Self;
    fn max(self, other: Self) -> Self;
    fn is_finite(self) -> bool;
}

impl Scalar for f64 {
    const ZERO: f64 = 0.0;
    fn from_f64(value: f64) -> f64 {
        value
    }
    fn to_f64(self) -> f64 {
        self
    }
    fn sqrt(self) -> f64 {
        f64::sqrt(self)
    }
    fn abs(self) -> f64 {
        f64::abs(self)
    }
    fn max(self, other: f64) -> f64 {
        f64::max(self, other)
    }
    fn is_finite(self) -> bool {
        f64::is_finite(self)
    }
}

impl Scalar for f32 {
    const ZERO: f32 = 0.0;
    fn from_f64(value: f64) -> f32 {
        value as f32
    }
    fn to_f64(self) -> f64 {
        self as f64
    }
    fn sqrt(self) -> f32 {
        f32::sqrt(self)
    }
    fn abs(self) -> f32 {
        f32::abs(self)
    }
    fn max(self, other: f32) -> f32 {
        f32::max(self, other)
    }
    fn is_finite(self) -> bool {
        f32::is_finite(self)
    }
}

/// True-convolve `data` along `axis` with a 1-D kernel, edge-replicated,
/// keeping the original shape - the same function `np.convolve(padded,
/// kernel, 'valid')` over an edge-padded array computes, kernel flip
/// included. Edge replication, not zero padding: a line that runs off the
/// frame edge is still a line there.
///
/// The summation order per output element deliberately differs from
/// numpy's: accumulate per tap over contiguous lanes instead of per
/// element over taps. That is what lets LLVM vectorize (lanes are
/// independent; no reassociation across an element's own sum), and it is
/// licensed by the language-of-record rule (progress.md, 2026-12-03):
/// parity with the Python tracer is stated in consumer units - px, not
/// ulps - and reassociation noise (~1e-14 relative on f64) cannot move a
/// reading expressed that way. The old bit-fidelity-to-numpy form cost
/// 128 ms/frame in scalar loops; this form is the CPU-side answer
/// before any GPU port.
fn convolve_axis<T: Scalar>(
    data: &[T],
    rows: usize,
    cols: usize,
    kernel: &[T],
    axis: usize,
    out: &mut Vec<T>,
) {
    let m = kernel.len();
    let radius = (m - 1) / 2;
    debug_assert!(
        !std::ptr::eq(out.as_ptr(), data.as_ptr()),
        "convolve_axis cannot write into its own input"
    );
    out.resize(rows * cols, T::ZERO);
    // np.convolve: out[i] = sum_k kernel[k] * padded[i + m - 1 - k],
    // with padded clamped to the edge. Restructured: for each tap k,
    // add kernel[k] * (a whole contiguous source line) into the output
    // line. Identical arithmetic per element up to f64 summation order.
    // The first tap *assigns* rather than accumulates: 0.0 + x is x
    // bit for bit, and a reused output buffer needs no zeroing pass.
    if axis == 0 {
        for r in 0..rows {
            let out_row = &mut out[r * cols..(r + 1) * cols];
            {
                let source = (r as isize + (m - 1) as isize - radius as isize)
                    .clamp(0, rows as isize - 1) as usize;
                let weight = kernel[0];
                let src = &data[source * cols..source * cols + cols];
                for (o, s) in out_row.iter_mut().zip(src) {
                    *o = weight * *s;
                }
            }
            for k in 1..m {
                let source = (r as isize + (m - 1 - k) as isize - radius as isize)
                    .clamp(0, rows as isize - 1) as usize;
                let weight = kernel[k];
                let src = &data[source * cols..source * cols + cols];
                for (o, s) in out_row.iter_mut().zip(src) {
                    *o += weight * *s;
                }
            }
        }
    } else if cols > 2 * radius {
        for r in 0..rows {
            let row = &data[r * cols..(r + 1) * cols];
            let out_row = &mut out[r * cols..(r + 1) * cols];
            // Interior columns read unclamped sources: one contiguous
            // shifted window per tap; the first tap seeds.
            {
                let weight = kernel[0];
                let shift = (m - 1) as isize - radius as isize;
                for c in radius..cols - radius {
                    let source = (c as isize + shift) as usize;
                    out_row[c] = weight * row[source];
                }
            }
            for k in 1..m {
                let weight = kernel[k];
                let shift = (m - 1 - k) as isize - radius as isize;
                for c in radius..cols - radius {
                    let source = (c as isize + shift) as usize;
                    out_row[c] += weight * row[source];
                }
            }
            // The `radius` columns at each edge keep the clamped form.
            for c in 0..cols {
                if c >= radius && c < cols - radius {
                    continue;
                }
                let mut sum = T::ZERO;
                for k in 0..m {
                    let source = (c as isize + (m - 1 - k) as isize - radius as isize)
                        .clamp(0, cols as isize - 1) as usize;
                    sum += kernel[k] * row[source];
                }
                out_row[c] = sum;
            }
        }
    } else {
        // Degenerately narrow frame: the clamped form everywhere.
        for r in 0..rows {
            for c in 0..cols {
                let mut sum = T::ZERO;
                for k in 0..m {
                    let source = (c as isize + (m - 1 - k) as isize - radius as isize)
                        .clamp(0, cols as isize - 1) as usize;
                    sum += kernel[k] * data[r * cols + source];
                }
                out[r * cols + c] = sum;
            }
        }
    }
}

/// The same convolution, several kernels (all the same length) fused
/// into one sweep: at each tap every output accumulates its own weight
/// times the same source line, so the loads are shared and the FLOPs
/// are unchanged. Each output's summation order is exactly what the
/// single-kernel [`convolve_axis`] produces for that kernel, so this is
/// bit-identical per output - the ridge detector's ladder needs five
/// Gaussian-derivative maps per rung and this roughly halves the sweep
/// count per rung. Same np.convolve convention as above.
fn convolve_axis_multi<T: Scalar>(
    data: &[T],
    rows: usize,
    cols: usize,
    kernels: &[&[T]],
    axis: usize,
    outs: &mut [&mut Vec<T>],
    r0: usize,
    r1: usize,
) {
    debug_assert!(!kernels.is_empty() && kernels.len() == outs.len());
    debug_assert!(r0 <= r1 && r1 <= rows);
    let m = kernels[0].len();
    for kernel in kernels {
        debug_assert_eq!(kernel.len(), m);
    }
    let radius = (m - 1) / 2;
    // Only the output rows of the range are written: the callers tile the
    // rows so the maps stay in cache. Every output row's taps are exactly
    // the whole-frame sweep's - same source rows, same clamps, same order.
    for out in outs.iter_mut() {
        out.resize((r1 - r0) * cols, T::ZERO);
    }
    if axis == 0 {
        for r in r0..r1 {
            for (out, kernel) in outs.iter_mut().zip(kernels) {
                let out_row = &mut out[(r - r0) * cols..(r - r0 + 1) * cols];
                let source = (r as isize + (m - 1) as isize - radius as isize)
                    .clamp(0, rows as isize - 1) as usize;
                let src = &data[source * cols..source * cols + cols];
                for (o, s) in out_row.iter_mut().zip(src) {
                    *o = kernel[0] * *s;
                }
            }
            for k in 1..m {
                let source = (r as isize + (m - 1 - k) as isize - radius as isize)
                    .clamp(0, rows as isize - 1) as usize;
                let src = &data[source * cols..source * cols + cols];
                for (out, kernel) in outs.iter_mut().zip(kernels) {
                    let weight = kernel[k];
                    let out_row = &mut out[(r - r0) * cols..(r - r0 + 1) * cols];
                    for (o, s) in out_row.iter_mut().zip(src) {
                        *o += weight * *s;
                    }
                }
            }
        }
    } else if cols > 2 * radius {
        for r in r0..r1 {
            let row = &data[r * cols..(r + 1) * cols];
            for (out, kernel) in outs.iter_mut().zip(kernels) {
                let out_row = &mut out[(r - r0) * cols..(r - r0 + 1) * cols];
                let shift = (m - 1) as isize - radius as isize;
                let weight = kernel[0];
                for c in radius..cols - radius {
                    out_row[c] = weight * row[(c as isize + shift) as usize];
                }
            }
            for k in 1..m {
                let shift = (m - 1 - k) as isize - radius as isize;
                for (out, kernel) in outs.iter_mut().zip(kernels) {
                    let weight = kernel[k];
                    let out_row = &mut out[(r - r0) * cols..(r - r0 + 1) * cols];
                    for c in radius..cols - radius {
                        out_row[c] += weight * row[(c as isize + shift) as usize];
                    }
                }
            }
            for (out, kernel) in outs.iter_mut().zip(kernels) {
                let out_row = &mut out[(r - r0) * cols..(r - r0 + 1) * cols];
                for c in 0..cols {
                    if c >= radius && c < cols - radius {
                        continue;
                    }
                    let mut sum = T::ZERO;
                    for k in 0..m {
                        let source = (c as isize + (m - 1 - k) as isize - radius as isize)
                            .clamp(0, cols as isize - 1)
                            as usize;
                        sum += kernel[k] * row[source];
                    }
                    out_row[c] = sum;
                }
            }
        }
    } else {
        for r in r0..r1 {
            for c in 0..cols {
                for (out, kernel) in outs.iter_mut().zip(kernels) {
                    let mut sum = T::ZERO;
                    for k in 0..m {
                        let source = (c as isize + (m - 1 - k) as isize - radius as isize)
                            .clamp(0, cols as isize - 1)
                            as usize;
                        sum += kernel[k] * data[r * cols + source];
                    }
                    out[(r - r0) * cols + c] = sum;
                }
            }
        }
    }
}

/// Separable derivative of the Gaussian-smoothed image; `row_kernel` runs
/// down axis 0, `col_kernel` across axis 1. Allocating wrapper - the hot
/// callers use [`smooth_deriv_into`] with the scratch arena.
fn smooth_deriv(
    image: &[f64],
    rows: usize,
    cols: usize,
    row_kernel: &[f64],
    col_kernel: &[f64],
) -> Vec<f64> {
    let mut tmp = Vec::new();
    let mut out = Vec::new();
    smooth_deriv_into(
        image, rows, cols, row_kernel, col_kernel, &mut tmp, &mut out,
    );
    out
}

fn smooth_deriv_into<T: Scalar>(
    image: &[T],
    rows: usize,
    cols: usize,
    row_kernel: &[T],
    col_kernel: &[T],
    tmp: &mut Vec<T>,
    out: &mut Vec<T>,
) {
    convolve_axis(image, rows, cols, row_kernel, 0, tmp);
    convolve_axis(tmp, rows, cols, col_kernel, 1, out);
}

/// The per-frame working sets of [`ridge_points`] - the current-scale
/// eigen maps plus the running best-of-ladder sets, a dozen-plus
/// 1.2M-element buffers at 1280x960 - kept between calls in a
/// thread-local arena. A live view calls this once per delivered frame;
/// reallocating and page-faulting ten fresh 9.6 MB buffers every frame
/// was costing more than the arithmetic. Nothing in the tracer calls
/// [`ridge_points`] reentrantly, so the single borrow per call is enough.
#[derive(Default)]
struct TracerScratch {
    // Row-tile-local maps: at the tile height below they live in cache
    // inside the tile that wrote them, and the column passes and the
    // Hessian read each of them there instead of streaming a whole-frame
    // map through memory and back. One arena per thread: the ladder's
    // tiles run in parallel, each in its own.
    rg: Vec<f32>,
    rg1: Vec<f32>,
    rg2: Vec<f32>,
    lxx: Vec<f32>,
    lyy: Vec<f32>,
    lxy: Vec<f32>,
    lx: Vec<f32>,
    ly: Vec<f32>,
    strength: Vec<f32>,
    nx: Vec<f32>,
    ny: Vec<f32>,
    offset: Vec<f32>,
    keep: Vec<bool>,
    cur: Vec<bool>,
    best: Vec<f32>,
    best_offset: Vec<f32>,
    best_nx: Vec<f32>,
    best_ny: Vec<f32>,
}

/// One tile's finished ladder: its element range's running best and the
/// keep flags after the finite pass. The caller assembles them in row
/// order; the tiles themselves never see each other's elements.
struct TileResult {
    best: Vec<f32>,
    best_offset: Vec<f32>,
    best_nx: Vec<f32>,
    best_ny: Vec<f32>,
    keep: Vec<bool>,
}

/// Rows per ladder tile. Three maps of `RIDGE_TILE_ROWS x cols` f32 at the
/// Pika's 1280 columns is ~245 kB, which is what the row pass writes and the
/// fused column taps read inside the same tile; the whole-frame maps this
/// replaced were nine buffers of 4.9 MB each. Measured 2026-12-07.
const RIDGE_TILE_ROWS: usize = 16;

thread_local! {
    static SCRATCH: std::cell::RefCell<TracerScratch> =
        std::cell::RefCell::new(TracerScratch::default());
}

/// Per-block amplitude floors for region-adaptive detection (2026-12-10
/// bench work): the local background (block median, robust to the thin
/// bright line crossing it) times `k`, clamped to `[lo, hi]`. A dim line
/// in a dark region is then judged against that region's own background
/// instead of a whole-frame constant, while a bright mat's texture is
/// judged against the mat. The flat `amp_floor` stays the default until
/// the bench comparison says otherwise.
pub struct FloorMap {
    block: usize,
    cols_blocks: usize,
    rows_blocks: usize,
    floors: Vec<f32>,
}

impl FloorMap {
    fn at(&self, row: usize, col: usize) -> f32 {
        let rb = (row / self.block).min(self.rows_blocks - 1);
        let cb = (col / self.block).min(self.cols_blocks - 1);
        self.floors[rb * self.cols_blocks + cb]
    }
}

/// Build the per-block floor map: `clamp(k * block_median, lo, hi)`.
pub fn build_floor_map(work: &Gray, k: f64, lo: f64, hi: f64, block: usize) -> FloorMap {
    let block = block.max(4);
    let cols_blocks = work.cols.div_ceil(block);
    let rows_blocks = work.rows.div_ceil(block);
    let mut floors = Vec::with_capacity(rows_blocks * cols_blocks);
    let mut buf: Vec<f64> = Vec::with_capacity(block * block);
    for rb in 0..rows_blocks {
        for cb in 0..cols_blocks {
            buf.clear();
            for r in (rb * block)..work.rows.min((rb + 1) * block) {
                for c in (cb * block)..work.cols.min((cb + 1) * block) {
                    buf.push(work.at(r, c));
                }
            }
            buf.sort_by(|a, b| a.total_cmp(b));
            let med = buf[buf.len() / 2];
            floors.push(((k * med).clamp(lo, hi)) as f32);
        }
    }
    FloorMap {
        block,
        cols_blocks,
        rows_blocks,
        floors,
    }
}

/// Region-adaptive amplitude floor settings, see [`FloorMap`].
#[derive(Clone, Debug)]
pub struct AdaptiveFloor {
    /// Floor = k x block-median background.
    pub k: f64,
    /// Block edge in pixels.
    pub block: usize,
    /// Absolute clamp, grey levels.
    pub lo: f64,
    /// Absolute clamp, grey levels.
    pub hi: f64,
}

/// Tracer options beyond the plain [`trace_curves`] arguments. Both
/// default off: the flat floor and the raw Hessian ridge stay the
/// behaviour of record until the bench comparison (2026-12-10) promotes
/// these.
#[derive(Clone, Debug, Default)]
pub struct TraceOptions {
    /// Width-aware sub-pixel centre refinement of traced curves, see
    /// [`refine_curve`].
    pub width_refine: bool,
    /// Region-adaptive amplitude floor; `None` keeps the flat floor.
    pub adaptive_floor: Option<AdaptiveFloor>,
    /// Seed-strength floor; `None` keeps [`FOLLOW_SEED_STRENGTH`]. The
    /// 2026-12-11 dim-top probe measured the wall between the tracked and
    /// untracked top fragments of a live record at the old 2.5 floor
    /// (untracked window: max strength 2.82, one ridge >= 2.5; tracked
    /// fragment: median 2.45); the default was lowered to 1.0 the same day
    /// and this option lets a caller restore or raise it.
    pub seed_strength: Option<f64>,
}

/// Width-aware sub-pixel centre refinement: re-centre each point on the
/// baseline-subtracted centroid of the profile across the line, over a
/// window scaled by the measured line width. The Hessian ridge locates
/// the peak of a symmetric profile; on a wide, blurred or partly
/// saturated line the peak sits off the energy centroid, and the
/// centroid is what triangulation should consume (the width-precise
/// Hessian line of work, e.g. 2024, 39 cites). Points whose peak is
/// below the floor are left alone rather than moved on noise.
fn refine_curve(
    work: &Gray,
    curve: &mut [RidgePoint],
    width: f64,
    floors: Option<&FloorMap>,
    min_signal: f64,
) {
    // The window scales with the full measured width, not half of it:
    // baseline subtraction makes the background samples cost nothing, and
    // a window wide enough to cover the far shoulder is what pulls an
    // asymmetric profile to its centroid.
    let reach = (width.ceil() as isize).clamp(3, 8);
    let mut vals = [0.0f64; 17];
    for point in curve.iter_mut() {
        let floor = match floors {
            Some(map) => {
                let r =
                    (point.row.round_ties_even() as i64).clamp(0, work.rows as i64 - 1) as usize;
                let c =
                    (point.col.round_ties_even() as i64).clamp(0, work.cols as i64 - 1) as usize;
                map.at(r, c) as f64
            }
            None => min_signal,
        };
        // Same normal convention as `normal_width`.
        let normal_row = point.tx;
        let normal_col = -point.ty;
        let mut peak = f64::NEG_INFINITY;
        for (idx, slot) in vals.iter_mut().enumerate() {
            let k = idx as isize - reach;
            *slot = sample(
                work,
                point.row + k as f64 * normal_row,
                point.col + k as f64 * normal_col,
            );
            if *slot > peak {
                peak = *slot;
            }
        }
        if peak < floor {
            continue;
        }
        // Baseline: the dimmest shoulder on either side, so a one-sided
        // scatter halo cannot drag the centroid.
        let last = 2 * reach as usize;
        let baseline = vals[0].min(vals[1]).min(vals[last]).min(vals[last - 1]);
        // Centroid on the actual (nearest-pixel) sample positions, projected
        // onto the normal: `sample` rounds, so the k-index idealization and
        // the sampled grid disagree by up to half a pixel, and on a profile
        // whose energy sits asymmetrically that disagreement is the whole
        // signal.
        let (mut total, mut along) = (0.0, 0.0);
        for (idx, &v) in vals[..last + 1].iter().enumerate() {
            let k = idx as isize - reach;
            let w = (v - baseline).max(0.0);
            total += w;
            let sr = (point.row + k as f64 * normal_row).round_ties_even();
            let sc = (point.col + k as f64 * normal_col).round_ties_even();
            along += w * ((sr - point.row) * normal_row + (sc - point.col) * normal_col);
        }
        if total <= 0.0 {
            continue;
        }
        let offset = (along / total).clamp(-reach as f64, reach as f64);
        point.row += offset * normal_row;
        point.col += offset * normal_col;
    }
}

/// Sub-pixel centers of bright ridges, with their local direction: the
/// dominant eigenvalue of the Gaussian-Hessian tells how sharply
/// intensity falls across the line, its eigenvector gives the normal,
/// and the Newton step along that normal locates the center. The Hessian
/// is evaluated at every ladder sigma and each pixel keeps the scale
/// answering strongest on scale-normalized strength (sigma^2 x
/// eigenvalue); `min_strength` is the curvature floor stated at `sigma`
/// (the reference), `amp_floor` a separate light-level floor on the raw
/// pixel. When `floors` is `Some` it replaces `amp_floor`: every pixel
/// is gated against its block's adaptive floor instead (the gate is on
/// the raw pixel, which no scale changes, so applying it at the ladder
/// merge is equivalent to applying it per scale). Reported strengths are
/// converted back to reference-sigma units. Identical conventions to
/// `pika_scene.ridge_points`, including the refusal of steps past
/// `max_offset` (scaled by the winning sigma) and the thinning along the
/// normal.
#[allow(clippy::too_many_arguments)]
pub fn ridge_points(
    image: &Gray,
    min_strength: f64,
    sigma: f64,
    max_offset: f64,
    suppress_radius: usize,
    amp_floor: Option<f64>,
    floors: Option<&FloorMap>,
    ladder: &[f64],
) -> Vec<RidgePoint> {
    let (rows, cols) = (image.rows, image.cols);
    if rows < 3 || cols < 3 {
        return Vec::new();
    }
    let floor_norm = min_strength * sigma * sigma;
    // With a floor map the per-element gate replaces the flat one: the
    // Hessian loop sees no amplitude floor and the ladder merge applies
    // the map.
    let amp = if floors.is_some() {
        f32::NEG_INFINITY
    } else {
        amp_floor.unwrap_or(f64::NEG_INFINITY) as f32
    };
    let n = rows * cols;
    let mut src = vec![0.0f32; n];
    for (to, from) in src.iter_mut().zip(image.values.iter()) {
        *to = *from as f32;
    }
    // Row tiles across cores, scales inside a tile: the ladder merge for
    // one element is a strict > against that element's own running best,
    // and the row pass reads the source through its clamped halo, so a
    // tile's result depends only on its own rows and the tiles never
    // interact. Each thread's maps live in its own thread-local arena at
    // tile height: the whole-frame maps the pre-fusion version streamed
    // through memory never exist, and the loops inside a tile are the
    // plain whole-frame loops', which the compiler vectorizes.
    let mut best = vec![f32::NEG_INFINITY; n];
    let mut best_offset = vec![0.0f32; n];
    let mut best_nx = vec![0.0f32; n];
    let mut best_ny = vec![0.0f32; n];
    let mut keep = vec![false; n];
    let tile = RIDGE_TILE_ROWS.min(rows);
    let tiles: Vec<usize> = (0..rows).step_by(tile).collect();
    let results: Vec<TileResult> = tiles
        .par_iter()
        .map(|&r0| {
            let r1 = (r0 + tile).min(rows);
            let tn = (r1 - r0) * cols;
            SCRATCH.with(|cell| {
                let sc = &mut *cell.borrow_mut();
                sc.rg.resize(tn, 0.0);
                sc.rg1.resize(tn, 0.0);
                sc.rg2.resize(tn, 0.0);
                sc.lxx.resize(tn, 0.0);
                sc.lx.resize(tn, 0.0);
                sc.lxy.resize(tn, 0.0);
                sc.ly.resize(tn, 0.0);
                sc.lyy.resize(tn, 0.0);
                sc.strength.resize(tn, 0.0);
                sc.nx.resize(tn, 0.0);
                sc.ny.resize(tn, 0.0);
                sc.offset.resize(tn, 0.0);
                sc.cur.resize(tn, false);
                sc.best.resize(tn, f32::NEG_INFINITY);
                // resize only fills *new* elements; the arena persists
                // between frames and between tiles, and the merge compares
                // against `best`, so it is re-poisoned here.
                sc.best.iter_mut().for_each(|v| *v = f32::NEG_INFINITY);
                sc.best_offset.resize(tn, 0.0);
                sc.best_nx.resize(tn, 0.0);
                sc.best_ny.resize(tn, 0.0);
                sc.keep.resize(tn, false);
                let TracerScratch {
                    rg,
                    rg1,
                    rg2,
                    lxx,
                    lx,
                    lxy,
                    ly,
                    lyy,
                    strength,
                    nx,
                    ny,
                    offset,
                    cur,
                    best,
                    best_offset,
                    best_nx,
                    best_ny,
                    keep,
                } = sc;
                let src_tile = &src[r0 * cols..r1 * cols];
                for &scale in ladder {
                    let (g, g1, g2) = gaussian_derivatives(scale);
                    let g: Vec<f32> = g.iter().map(|v| *v as f32).collect();
                    let g1: Vec<f32> = g1.iter().map(|v| *v as f32).collect();
                    let g2: Vec<f32> = g2.iter().map(|v| *v as f32).collect();
                    // The row pass for this tile's rows: g, g1 and g2 of
                    // the source in one sweep; the column passes finish
                    // the five derivative maps off them; the Hessian and
                    // the merge run per element, in the plain path's order.
                    convolve_axis_multi(
                        &src,
                        rows,
                        cols,
                        &[&g, &g1, &g2],
                        0,
                        &mut [rg, rg1, rg2],
                        r0,
                        r1,
                    );
                    convolve_axis_multi(
                        rg,
                        r1 - r0,
                        cols,
                        &[&g2, &g1],
                        1,
                        &mut [lxx, lx],
                        0,
                        r1 - r0,
                    );
                    convolve_axis_multi(
                        rg1,
                        r1 - r0,
                        cols,
                        &[&g1, &g],
                        1,
                        &mut [lxy, ly],
                        0,
                        r1 - r0,
                    );
                    convolve_axis_multi(rg2, r1 - r0, cols, &[&g], 1, &mut [lyy], 0, r1 - r0);
                    eigen_and_flags(
                        tn,
                        floor_norm as f32,
                        (max_offset * scale / sigma) as f32,
                        (scale * scale) as f32,
                        amp,
                        src_tile,
                        lxx,
                        lyy,
                        lxy,
                        lx,
                        ly,
                        strength,
                        nx,
                        ny,
                        offset,
                        cur,
                    );
                    // The ladder runs small sigma first and the merge is a
                    // strict >, so a tie keeps the narrower scale - as in
                    // the Python.
                    for i in 0..tn {
                        if !cur[i] || strength[i] <= best[i] {
                            continue;
                        }
                        if let Some(map) = floors {
                            let row = r0 + i / cols;
                            let col = i % cols;
                            if !(src_tile[i] >= map.at(row, col)) {
                                continue;
                            }
                        }
                        best[i] = strength[i];
                        best_offset[i] = offset[i];
                        best_nx[i] = nx[i];
                        best_ny[i] = ny[i];
                        keep[i] = true;
                    }
                }
                // A pixel that failed every rung keeps best = -inf (the
                // arena initializer) and must not keep a stale true.
                for i in 0..tn {
                    keep[i] = best[i].is_finite();
                }
                TileResult {
                    best: best.clone(),
                    best_offset: best_offset.clone(),
                    best_nx: best_nx.clone(),
                    best_ny: best_ny.clone(),
                    keep: keep.clone(),
                }
            })
        })
        .collect();
    let mut at = 0;
    for res in &results {
        let tn = res.best.len();
        best[at..at + tn].copy_from_slice(&res.best);
        best_offset[at..at + tn].copy_from_slice(&res.best_offset);
        best_nx[at..at + tn].copy_from_slice(&res.best_nx);
        best_ny[at..at + tn].copy_from_slice(&res.best_ny);
        keep[at..at + tn].copy_from_slice(&res.keep);
        at += tn;
    }
    // Thinning runs on the best-of-ladder strengths (normalized
    // units, -inf where nothing won) along the winning scale's
    // normal - which is what lets points that won at different
    // scales still thin correctly across one wide line.
    suppress(
        rows,
        cols,
        suppress_radius,
        &mut keep,
        &best_nx,
        &best_ny,
        &best,
    );

    let mut points = Vec::new();
    for r in 0..rows {
        for c in 0..cols {
            let i = r * cols + c;
            if !keep[i] {
                continue;
            }
            let shift = best_offset[i];
            points.push(RidgePoint {
                row: (r as f32 + shift * best_ny[i]) as f64,
                col: (c as f32 + shift * best_nx[i]) as f64,
                // converted back to reference-sigma units
                strength: (best[i] / (sigma * sigma) as f32) as f64,
                tx: -(best_ny[i] as f64),
                ty: best_nx[i] as f64,
            });
        }
    }
    points
}

/// Per-pixel Gaussian-Hessian eigen decomposition, Newton offsets and
/// the per-scale keep flags. A plain function over slices on purpose:
/// references carry noalias to LLVM, which the fused loop needs to
/// vectorize; reads back through the arena struct's fields do not, and
/// cost ~4 ms/frame.
/// The Hessian at one element range: same expressions, same order, one
/// element at a time over the maps. The tiled ladder calls it per tile;
/// the whole-frame reference in the tests calls it once over the frame.
#[allow(clippy::too_many_arguments)]
fn eigen_and_flags<T: Scalar>(
    n: usize,
    floor_norm: T,
    offset_bound: T,
    scale_sq: T,
    amp_floor: T,
    src: &[T],
    lxx: &[T],
    lyy: &[T],
    lxy: &[T],
    lx: &[T],
    ly: &[T],
    strength: &mut [T],
    nx: &mut [T],
    ny: &mut [T],
    offset: &mut [T],
    keep: &mut [bool],
) {
    let four = T::from_f64(4.0);
    let half = T::from_f64(0.5);
    let tiny = T::from_f64(1e-9);
    for i in 0..n {
        let trace = lxx[i] + lyy[i];
        let det = lxx[i] * lyy[i] - lxy[i] * lxy[i];
        let disc = (trace * trace - four * det).max(T::ZERO).sqrt();
        let lam_hi = half * (trace + disc);
        let lam_lo = half * (trace - disc);
        let dominant = if lam_hi.abs() >= lam_lo.abs() {
            lam_hi
        } else {
            lam_lo
        };

        // Eigenvector of the dominant eigenvalue, from whichever of the two
        // rows of (H - lam*I) has the larger norm, so a near-degenerate
        // Hessian does not divide a zero vector by itself.
        let (a_x, a_y) = (lxy[i], dominant - lxx[i]);
        let (b_x, b_y) = (dominant - lyy[i], lxy[i]);
        let a_norm = (a_x * a_x + a_y * a_y).sqrt();
        let b_norm = (b_x * b_x + b_y * b_y).sqrt();
        let (x, y) = if a_norm >= b_norm {
            (a_x, a_y)
        } else {
            (b_x, b_y)
        };
        let norm = a_norm.max(b_norm).max(tiny);
        nx[i] = x / norm;
        ny[i] = y / norm;

        // Newton step to the ridge center along the normal.
        let directional = nx[i] * lx[i] + ny[i] * ly[i];
        offset[i] = -directional / dominant;
        // Scale-normalized strength: comparable across the ladder.
        strength[i] = -dominant * scale_sq;
        keep[i] = strength[i] >= floor_norm
            && offset[i].is_finite()
            && offset[i].abs() <= offset_bound
            && src[i] >= amp_floor;
    }
}

/// Non-maximum suppression along the normal, in place in `keep`.
fn suppress<T: Scalar>(
    rows: usize,
    cols: usize,
    suppress_radius: usize,
    keep: &mut [bool],
    nx: &[T],
    ny: &[T],
    strength: &[T],
) {
    for step in 1..=suppress_radius {
        for sign in [-1.0, 1.0] {
            for r in 0..rows {
                for c in 0..cols {
                    let i = r * cols + c;
                    if !keep[i] {
                        continue;
                    }
                    let near = ((r as f64) + sign * step as f64 * ny[i].to_f64()).round_ties_even();
                    let ncol = ((c as f64) + sign * step as f64 * nx[i].to_f64()).round_ties_even();
                    let inside =
                        near >= 0.0 && near < rows as f64 && ncol >= 0.0 && ncol < cols as f64;
                    if inside {
                        let neighbour = strength[near as usize * cols + ncol as usize];
                        if strength[i] < neighbour {
                            keep[i] = false;
                        }
                    }
                }
            }
        }
    }
}

/// The value of `work` at a sub-pixel (row, col): the nearest pixel, 0.0
/// off the frame.
fn sample(work: &Gray, row: f64, col: f64) -> f64 {
    let row = row.round_ties_even();
    let col = col.round_ties_even();
    if row < 0.0 || row >= work.rows as f64 || col < 0.0 || col >= work.cols as f64 {
        return 0.0;
    }
    work.at(row as usize, col as usize)
}

/// How thick the line is across itself at a ridge point, measured along
/// the line's own normal.
fn normal_width(work: &Gray, point: &RidgePoint, min_signal: f64) -> f64 {
    let peak = sample(work, point.row, point.col);
    let half = (min_signal + 1.0).max(peak / 2.0);
    let normal_col = -point.ty;
    let normal_row = point.tx;
    let mut reach = 1.0;
    for sign in [-1.0, 1.0] {
        for step in 1..=6i32 {
            let value = sample(
                work,
                point.row + sign * step as f64 * normal_row,
                point.col + sign * step as f64 * normal_col,
            );
            if value < half {
                break;
            }
            reach += 1.0;
        }
    }
    reach
}

/// The ridge centre across a line near (at_row, at_col), or None: sample
/// intensity along the line's normal over +/- `search` pixels, take the
/// peak, refine it sub-pixel by a centroid of the top of that profile.
fn ridge_across(
    work: &Gray,
    at_row: f64,
    at_col: f64,
    normal_row: f64,
    normal_col: f64,
    search: isize,
    min_signal: f64,
    floors: Option<&FloorMap>,
) -> Option<(f64, f64, f64)> {
    // The peak gate and the centroid baseline both use the local floor:
    // in a dark region that is the region's own adaptive floor, not the
    // whole-frame constant.
    let floor = match floors {
        Some(map) => {
            let r = (at_row.round_ties_even() as i64).clamp(0, work.rows as i64 - 1) as usize;
            let c = (at_col.round_ties_even() as i64).clamp(0, work.cols as i64 - 1) as usize;
            map.at(r, c) as f64
        }
        None => min_signal,
    };
    let mut best_k: isize = 0;
    let mut best_val = -1.0;
    for k in -search..=search {
        let value = sample(
            work,
            at_row + k as f64 * normal_row,
            at_col + k as f64 * normal_col,
        );
        if value > best_val {
            best_val = value;
            best_k = k;
        }
    }
    if best_val < floor {
        return None;
    }
    let low = (-search).max(best_k - 1);
    let high = search.min(best_k + 1);
    let (mut total, mut weighted) = (0.0, 0.0);
    for k in low..=high {
        let value = sample(
            work,
            at_row + k as f64 * normal_row,
            at_col + k as f64 * normal_col,
        );
        let weight = (value - floor).max(0.0);
        total += weight;
        weighted += weight * k as f64;
    }
    let centre = if total <= 0.0 {
        best_k as f64
    } else {
        weighted / total
    };
    Some((
        at_row + centre * normal_row,
        at_col + centre * normal_col,
        best_val,
    ))
}

fn sq_distance(a: &RidgePoint, row: f64, col: f64) -> f64 {
    (a.row - row) * (a.row - row) + (a.col - col) * (a.col - col)
}

/// Two curves are the same line when they share a spot and run the same
/// way there.
fn curve_overlap(first: &[RidgePoint], second: &[RidgePoint], reach: f64) -> bool {
    for a in first {
        for b in second {
            if sq_distance(a, b.row, b.col) > reach {
                continue;
            }
            if (a.tx * b.tx + a.ty * b.ty).abs() >= 0.5 {
                return true;
            }
        }
    }
    false
}

/// The union of two curves' points, thinned and ordered along the line.
fn join_curves(first: &[RidgePoint], second: &[RidgePoint], reach: f64) -> Vec<RidgePoint> {
    let mut points = first.to_vec();
    points.extend_from_slice(second);
    // Order along the line: project onto the axis between the two most
    // distant points, which is the line's own direction for the
    // near-straight segments a follow produces.
    let mut far: (RidgePoint, RidgePoint) = (points[0], points[0]);
    let mut far_dist = -1.0;
    for a in &points {
        for b in &points {
            let dist = sq_distance(a, b.row, b.col);
            if dist > far_dist {
                far_dist = dist;
                far = (*a, *b);
            }
        }
    }
    let (start, end) = far;
    let axis_row = end.row - start.row;
    let axis_col = end.col - start.col;
    let norm = {
        let n = (axis_row * axis_row + axis_col * axis_col).sqrt();
        if n == 0.0 { 1.0 } else { n }
    };
    let (axis_row, axis_col) = (axis_row / norm, axis_col / norm);
    // Stable sort, as Python's is: ties keep the incoming order.
    points.sort_by(|a, b| {
        ((a.row - start.row) * axis_row + (a.col - start.col) * axis_col)
            .partial_cmp(&((b.row - start.row) * axis_row + (b.col - start.col) * axis_col))
            .unwrap_or(Ordering::Equal)
    });
    let mut thinned: Vec<RidgePoint> = Vec::new();
    for point in points {
        if let Some(last) = thinned.last_mut() {
            if sq_distance(&point, last.row, last.col) <= reach {
                // Keep the stronger of two points sitting on top of each other.
                if point.strength > last.strength {
                    *last = point;
                }
                continue;
            }
        }
        thinned.push(point);
    }
    thinned
}

/// Unify follows that landed on the same line into one curve each. Off-
/// centre seeds each spawn a follow of the same line, so one line comes
/// back as several overlapping curves; this is what turns fifteen
/// overlapping follows into the handful of lines they really are.
fn merge_overlapping(curves: &[Vec<RidgePoint>], reach: f64) -> Vec<Vec<RidgePoint>> {
    let mut groups: Vec<Vec<RidgePoint>> = curves.to_vec();
    loop {
        let mut merged = false;
        'outer: for i in 0..groups.len() {
            for j in (i + 1)..groups.len() {
                if curve_overlap(&groups[i], &groups[j], reach) {
                    let joined = join_curves(&groups[i].clone(), &groups[j], reach);
                    groups[i] = joined;
                    // Vec::remove, not swap_remove: Python's pop(j) keeps
                    // the remaining groups in order, and the group order
                    // decides which pair merges first on the next pass.
                    groups.remove(j);
                    merged = true;
                    break 'outer;
                }
            }
        }
        if !merged {
            return groups;
        }
    }
}

/// Trace each line by following it, re-detecting the ridge at every step:
/// seed from the strong ridge points and walk each line both ways. A few
/// empty steps are tolerated so a speckle gap is jumped rather than ending
/// the line, and the direction is re-aimed at every detected point so a
/// bend is tracked.
pub fn follow_curves(
    work: &Gray,
    min_signal: f64,
    sigma: f64,
    seeds: Option<Vec<RidgePoint>>,
    step: f64,
    search: isize,
    max_gap: usize,
    seed_strength: f64,
    floors: Option<&FloorMap>,
) -> Vec<Vec<RidgePoint>> {
    let mut seeds = seeds.unwrap_or_else(|| {
        ridge_points(
            work,
            RIDGE_MIN_STRENGTH,
            sigma,
            RIDGE_MAX_OFFSET,
            RIDGE_SUPPRESS_RADIUS,
            if floors.is_some() {
                None
            } else {
                Some(min_signal)
            },
            floors,
            &RIDGE_SIGMA_LADDER,
        )
    });
    seeds.retain(|seed| seed.strength >= seed_strength);
    // Stable descending sort by strength: ties keep the detector's order,
    // as Python's stable sort does.
    seeds.sort_by(|a, b| {
        b.strength
            .partial_cmp(&a.strength)
            .unwrap_or(Ordering::Equal)
    });

    // A seed this close to an already-followed point is on that line and
    // does not need its own follow. The radius is the search half-width
    // plus a step, which absorbs seeds sitting a little off the followed
    // centreline without reaching a neighbouring line.
    let reach = (search as f64 + step) * (search as f64 + step);
    let mut curves: Vec<Vec<RidgePoint>> = Vec::new();
    let mut followed: Vec<RidgePoint> = Vec::new();

    let follow = |seeds: &[RidgePoint], index: usize, sign: f64| -> Vec<RidgePoint> {
        let seed = seeds[index];
        let mut points = vec![seed];
        let (mut row, mut col) = (seed.row, seed.col);
        // Note the swap: the line's tangent is (tx, ty), so walking along
        // the line moves by (ty, tx) in (row, col) order.
        let mut dir_row = sign * seed.ty;
        let mut dir_col = sign * seed.tx;
        let norm = {
            let n = (dir_row * dir_row + dir_col * dir_col).sqrt();
            if n == 0.0 { 1.0 } else { n }
        };
        dir_row /= norm;
        dir_col /= norm;
        let mut misses = 0usize;
        let mut guard = 0usize;
        while misses <= max_gap && guard < FOLLOW_GUARD {
            guard += 1;
            let ahead_row = row + dir_row * step;
            let ahead_col = col + dir_col * step;
            // During extrapolation the gate widens with the
            // prediction's accumulated uncertainty (step 9); while
            // tracking, it stays at its stated half-width.
            let widen = (misses / 2).min(4) as isize;
            let found = ridge_across(
                work,
                ahead_row,
                ahead_col,
                -dir_col,
                dir_row,
                search + widen,
                min_signal,
                floors,
            );
            match found {
                None => {
                    misses += 1;
                    row = ahead_row;
                    col = ahead_col;
                }
                Some((new_row, new_col, level)) => {
                    let (step_row, step_col) = (new_row - row, new_col - col);
                    let step_norm = {
                        let n = (step_row * step_row + step_col * step_col).sqrt();
                        if n == 0.0 { 1.0 } else { n }
                    };
                    dir_row = 0.6 * dir_row + 0.4 * step_row / step_norm;
                    dir_col = 0.6 * dir_col + 0.4 * step_col / step_norm;
                    let dir_norm = {
                        let n = (dir_row * dir_row + dir_col * dir_col).sqrt();
                        if n == 0.0 { 1.0 } else { n }
                    };
                    dir_row /= dir_norm;
                    dir_col /= dir_norm;
                    row = new_row;
                    col = new_col;
                    misses = 0;
                    points.push(RidgePoint {
                        row,
                        col,
                        strength: level,
                        tx: dir_col,
                        ty: dir_row,
                    });
                }
            }
        }
        points
    };

    for index in 0..seeds.len() {
        let seed = seeds[index];
        if followed
            .iter()
            .any(|point| sq_distance(&seed, point.row, point.col) <= reach)
        {
            continue;
        }
        let forward = follow(&seeds, index, 1.0);
        let backward = follow(&seeds, index, -1.0);
        let mut curve: Vec<RidgePoint> = backward.into_iter().rev().collect();
        curve.extend(forward.into_iter().skip(1));
        if curve.len() >= 2 {
            followed.extend(curve.iter().copied());
            curves.push(curve);
        }
    }
    merge_overlapping(&curves, reach)
}

/// Least-squares slope and its largest residual, as `pika_scene._fit`.
fn straightness(samples: &[(f64, f64)]) -> (f64, f64) {
    if samples.len() < 2 {
        return (0.0, 0.0);
    }
    if !samples.iter().all(|(x, y)| x.is_finite() && y.is_finite()) {
        return (0.0, 0.0);
    }
    let n = samples.len() as f64;
    let mean_x: f64 = samples.iter().map(|s| s.0).sum::<f64>() / n;
    let mean_y: f64 = samples.iter().map(|s| s.1).sum::<f64>() / n;
    let denominator: f64 = samples.iter().map(|s| (s.0 - mean_x).powi(2)).sum();
    if denominator == 0.0 {
        return (0.0, 0.0);
    }
    let slope: f64 = samples
        .iter()
        .map(|s| (s.0 - mean_x) * (s.1 - mean_y))
        .sum::<f64>()
        / denominator;
    let intercept = mean_y - slope * mean_x;
    let residual = samples
        .iter()
        .map(|s| (s.1 - (slope * s.0 + intercept)).abs())
        .fold(0.0, f64::max);
    (slope, residual)
}

/// The value of a piecewise-linear (along, across) series at `at`, clamped
/// outside the ends: a track's own points say where it was seen, and
/// beyond them it was not.
fn interpolate(pairs: &[(f64, f64)], at: f64) -> f64 {
    if pairs.is_empty() {
        return f64::NAN;
    }
    if at <= pairs[0].0 {
        return pairs[0].1;
    }
    if at >= pairs[pairs.len() - 1].0 {
        return pairs[pairs.len() - 1].1;
    }
    for ((x0, y0), (x1, y1)) in pairs.iter().zip(pairs.iter().skip(1)) {
        if x0 <= &at && &at <= x1 {
            if x1 == x0 {
                return *y1;
            }
            return y0 + (y1 - y0) * (at - x0) / (x1 - x0);
        }
    }
    pairs[pairs.len() - 1].1
}

/// The median, as numpy's: the mean of the two middle values for an even
/// count.
fn median(mut values: Vec<f64>) -> f64 {
    values.sort_by(|a, b| a.total_cmp(b));
    let n = values.len();
    if n == 0 {
        return f64::NAN;
    }
    if n % 2 == 1 {
        values[n / 2]
    } else {
        (values[n / 2 - 1] + values[n / 2]) / 2.0
    }
}

/// How many columns clear the threshold in each row.
pub fn row_profile(pattern: &Gray, min_signal: f64) -> Vec<f64> {
    (0..pattern.rows)
        .map(|r| {
            (0..pattern.cols)
                .filter(|&c| pattern.at(r, c) > min_signal)
                .count() as f64
        })
        .collect()
}

/// How many rows clear the threshold in each column: `row_profile` of the
/// transposed pattern, computed in place. The transpose existed only to be
/// profiled, and at 25% of a 16-period job it was the job's single largest
/// cost (perf, 2026-12-07). Same counts, same order - rows ascending within
/// a column, as the transposed sweep read them.
pub fn column_profile(pattern: &Gray, min_signal: f64) -> Vec<f64> {
    // Row-major with per-column counters: the column-at-a-time traversal
    // reads the frame strided and missed cache on every pixel (measured
    // 2026-12-07: it more than doubled a 16-period job).
    let mut counts = vec![0f64; pattern.cols];
    for row in 0..pattern.rows {
        let values = &pattern.values[row * pattern.cols..(row + 1) * pattern.cols];
        for (column, value) in values.iter().enumerate() {
            if *value > min_signal {
                counts[column] += 1.0;
            }
        }
    }
    counts
}

/// Which way the pattern's lines run: "horizontal" or "vertical", by
/// which profile has structure, not which has more peaks.
pub fn line_axis(pattern: &Gray, min_signal: f64, margin: f64) -> String {
    let contrast = |profile: &mut Vec<f64>| -> f64 {
        let max = profile.iter().fold(f64::NEG_INFINITY, |a, &b| a.max(b));
        // The +1 is the floor a sparse pattern needs: seven vertical lines
        // leave most columns empty, so the median is 0 and a bare ratio is
        // infinity.
        max / (median(profile.clone()) + 1.0)
    };
    let rows = row_profile(pattern, min_signal);
    let columns = column_profile(pattern, min_signal);
    let (mut rows, mut columns) = (rows, columns);
    if contrast(&mut columns) > contrast(&mut rows) * margin {
        "vertical".to_string()
    } else {
        "horizontal".to_string()
    }
}

/// The ridge-and-follow counterpart of the band tracer, returning tracks
/// in `trace_lines`' form: a curve is kept when its arc length reaches
/// `min_length` (default: eight of the curve's own median line
/// widths, floor 8 px - see the step 9 note in the body), and
/// `points` are the followed samples ordered along the curve - the
/// (along, across) sample list a triangulation consumes.
///
/// Mirrors `pika_scene.trace_curves`, including its defaults.
pub fn trace_curves(
    values: &Gray,
    min_signal: f64,
    axis: Option<&str>,
    min_length: Option<f64>,
) -> (Vec<CurveTrack>, String) {
    trace_curves_opts(
        values,
        min_signal,
        axis,
        min_length,
        &TraceOptions::default(),
    )
}

/// [`trace_curves`] with [`TraceOptions`]: the region-adaptive floor and
/// the width-aware centre refinement, both off by default.
pub fn trace_curves_opts(
    values: &Gray,
    min_signal: f64,
    axis: Option<&str>,
    min_length: Option<f64>,
    opts: &TraceOptions,
) -> (Vec<CurveTrack>, String) {
    let min_length_param = min_length;
    let axis = axis
        .map(|a| a.to_string())
        .unwrap_or_else(|| line_axis(values, min_signal, 1.5));
    // As in `trace_lines`: a vertical-axis frame is used in place, the
    // horizontal case transposes once into a local.
    let work_owned;
    let work: &Gray = if axis == "vertical" {
        values
    } else {
        work_owned = values.transposed();
        &work_owned
    };
    let extent = work.rows;
    let floor = RIDGE_MIN_STRENGTH;
    let floor_map = opts
        .adaptive_floor
        .as_ref()
        .map(|af| build_floor_map(&work, af.k, af.lo, af.hi, af.block));
    let points = ridge_points(
        &work,
        floor,
        RIDGE_SIGMA,
        RIDGE_MAX_OFFSET,
        RIDGE_SUPPRESS_RADIUS,
        if floor_map.is_some() {
            None
        } else {
            Some(min_signal)
        },
        floor_map.as_ref(),
        &RIDGE_SIGMA_LADDER,
    );
    let mut curves = follow_curves(
        &work,
        min_signal,
        RIDGE_SIGMA,
        Some(points),
        FOLLOW_STEP,
        FOLLOW_SEARCH,
        FOLLOW_MAX_GAP,
        opts.seed_strength.unwrap_or(FOLLOW_SEED_STRENGTH),
        floor_map.as_ref(),
    );
    if opts.width_refine {
        for curve in curves.iter_mut() {
            let width = median(
                curve
                    .iter()
                    .map(|point| normal_width(&work, point, min_signal))
                    .collect(),
            );
            refine_curve(&work, curve, width, floor_map.as_ref(), min_signal);
        }
    }
    let min_length = min_length.unwrap_or(0.0);
    let use_width_rule = min_length_param.is_none();

    let mut tracks: Vec<CurveTrack> = Vec::new();
    for curve in curves {
        let arc: f64 = curve
            .iter()
            .zip(curve.iter().skip(1))
            .map(|(a, b)| ((b.row - a.row).powi(2) + (b.col - a.col).powi(2)).sqrt())
            .sum();
        let width = median(
            curve
                .iter()
                .map(|point| normal_width(&work, point, min_signal))
                .collect(),
        );
        // Step 9: a segment's minimum length is stated in ITS OWN line
        // widths (>= 8), because "how long a run supports an honest
        // centre" scales with the line, not the frame; 8 px absolute
        // keeps single-seed speckle out. The old quarter-of-the-frame
        // rule deleted every ball arc (progress.md, 2026-12-04) while
        // admitting 240 px of noise on a big frame.
        let floor_length = if use_width_rule {
            (8.0 * width).max(8.0)
        } else {
            min_length
        };
        if arc < floor_length {
            continue;
        }
        let mut samples: Vec<(f64, f64)> = curve.iter().map(|p| (p.row, p.col)).collect();
        samples.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)));
        let alongs: Vec<f64> = samples.iter().map(|s| s.0).collect();
        let acrosses: Vec<f64> = samples.iter().map(|s| s.1).collect();
        let min_along = alongs.iter().fold(f64::INFINITY, |a, &b| a.min(b));
        let max_along = alongs.iter().fold(f64::NEG_INFINITY, |a, &b| a.max(b));
        let mid_along = (min_along + max_along) / 2.0;
        let peak = samples
            .iter()
            .map(|(along, across)| sample(&work, *along, *across))
            .fold(f64::NEG_INFINITY, f64::max);
        // Breakpoints, read off the SAMPLE spacing rather than a flag
        // on the points: a normal follow step can move at most
        // `step + search` (the ahead position plus the across search
        // half-width), so consecutive samples further apart than that
        // bound bracket a stretch nothing was measured on. This
        // survives curve merging, which reorders and joins points.
        let reach_bound = FOLLOW_STEP + FOLLOW_SEARCH as f64 + 0.01;
        let breaks: Vec<[f64; 4]> = samples
            .windows(2)
            .filter(|w| {
                ((w[1].0 - w[0].0).powi(2) + (w[1].1 - w[0].1).powi(2)).sqrt() > reach_bound
            })
            .map(|w| [w[0].0, w[0].1, w[1].0, w[1].1])
            .collect();
        let (slope, residual) = straightness(&samples);
        let across_min = acrosses.iter().fold(f64::INFINITY, |a, &b| a.min(b));
        let across_max = acrosses.iter().fold(f64::NEG_INFINITY, |a, &b| a.max(b));
        tracks.push(CurveTrack {
            points: samples.clone(),
            row_step: TRACE_ROW_STEP.max(1),
            span: arc / extent as f64,
            width,
            mid: interpolate(&samples, mid_along),
            mid_along,
            drift: across_max - across_min,
            slope,
            residual,
            peak: if peak == f64::NEG_INFINITY { 0.0 } else { peak },
            arc,
            id: 0,
            breaks,
        });
    }
    tracks.sort_by(|a, b| a.mid.total_cmp(&b.mid));
    for (number, track) in tracks.iter_mut().enumerate() {
        track.id = number;
    }
    (tracks, axis)
}

/// `trace_lines`' row_step default, shared with the Python tools.
pub const TRACE_ROW_STEP: usize = 4;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_blocked_transpose_is_the_transpose() {
        // The tile rewrite must not change one element: against the index
        // mapping itself, on shapes that straddle tile edges both ways.
        let mut state = 0x9E37_79B9_7F4A_7C15u64;
        let mut next = move || {
            state = state
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            (state >> 33) as f64
        };
        for (rows, cols) in [(1, 1), (1, 97), (97, 1), (33, 33), (96, 1280), (65, 63)] {
            let values: Vec<f64> = (0..rows * cols).map(|_| next()).collect();
            let image = Gray::new(rows, cols, values.clone());
            let out = image.transposed();
            assert_eq!((out.rows, out.cols), (cols, rows));
            for r in 0..rows {
                for c in 0..cols {
                    assert_eq!(
                        out.values[c * rows + r],
                        values[r * cols + c],
                        "at {rows}x{cols} {r},{c}"
                    );
                }
            }
        }
    }

    #[test]
    fn the_column_profile_is_the_transposed_row_profile() {
        // line_axis profiles both axes; the column profile replaced the
        // transpose that existed only to be profiled (25% of a 16-period
        // job, perf 2026-12-07), so it has to return the transposed
        // sweep's counts exactly - thresholds that empty everything and
        // everything, shapes one pixel wide both ways.
        let mut state = 0xD1B5_4A32_D192_ED03u64;
        let mut next = move || {
            state = state
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            (state >> 33) as f64
        };
        for (rows, cols) in [(1, 1), (1, 97), (97, 1), (33, 33), (96, 1280)] {
            let values: Vec<f64> = (0..rows * cols).map(|_| next() * 4.0).collect();
            let image = Gray::new(rows, cols, values);
            for &min in &[0.0, 1.0, 2.0, 100.0] {
                assert_eq!(
                    column_profile(&image, min),
                    row_profile(&image.transposed(), min),
                    "at {rows}x{cols} min {min}"
                );
            }
        }
    }

    /// The pre-fusion ladder: whole-frame derivative maps, a per-scale
    /// Hessian sweep and a separate merge. The naive reference the tiled
    /// fused pass in [`ridge_points`] is pinned against - same expressions,
    /// same order, one element at a time over full-frame maps.
    #[allow(clippy::too_many_arguments)]
    fn reference_ridge_points(
        image: &Gray,
        min_strength: f64,
        sigma: f64,
        max_offset: f64,
        suppress_radius: usize,
        amp_floor: Option<f64>,
        ladder: &[f64],
    ) -> Vec<RidgePoint> {
        let (rows, cols) = (image.rows, image.cols);
        if rows < 3 || cols < 3 {
            return Vec::new();
        }
        let n = rows * cols;
        let src: Vec<f32> = image.values.iter().map(|v| *v as f32).collect();
        let mut best = vec![f32::NEG_INFINITY; n];
        let mut best_offset = vec![0.0f32; n];
        let mut best_nx = vec![0.0f32; n];
        let mut best_ny = vec![0.0f32; n];
        let mut keep = vec![false; n];
        let amp = amp_floor.unwrap_or(f64::NEG_INFINITY) as f32;
        for &scale in ladder {
            let (g, g1, g2) = gaussian_derivatives(scale);
            let g: Vec<f32> = g.iter().map(|v| *v as f32).collect();
            let g1: Vec<f32> = g1.iter().map(|v| *v as f32).collect();
            let g2: Vec<f32> = g2.iter().map(|v| *v as f32).collect();
            let mut rg = Vec::new();
            let mut rg1 = Vec::new();
            let mut rg2 = Vec::new();
            convolve_axis_multi(
                &src,
                rows,
                cols,
                &[&g, &g1, &g2],
                0,
                &mut [&mut rg, &mut rg1, &mut rg2],
                0,
                rows,
            );
            let mut lxx = Vec::new();
            let mut lx = Vec::new();
            let mut lxy = Vec::new();
            let mut ly = Vec::new();
            let mut lyy = Vec::new();
            convolve_axis_multi(
                &rg,
                rows,
                cols,
                &[&g2, &g1],
                1,
                &mut [&mut lxx, &mut lx],
                0,
                rows,
            );
            convolve_axis_multi(
                &rg1,
                rows,
                cols,
                &[&g1, &g],
                1,
                &mut [&mut lxy, &mut ly],
                0,
                rows,
            );
            convolve_axis_multi(&rg2, rows, cols, &[&g], 1, &mut [&mut lyy], 0, rows);
            let mut strength = vec![0.0f32; n];
            let mut nx = vec![0.0f32; n];
            let mut ny = vec![0.0f32; n];
            let mut offset = vec![0.0f32; n];
            let mut cur = vec![false; n];
            eigen_and_flags(
                n,
                (min_strength * sigma * sigma) as f32,
                (max_offset * scale / sigma) as f32,
                (scale * scale) as f32,
                amp,
                &src,
                &lxx,
                &lyy,
                &lxy,
                &lx,
                &ly,
                &mut strength,
                &mut nx,
                &mut ny,
                &mut offset,
                &mut cur,
            );
            for i in 0..n {
                if cur[i] && strength[i] > best[i] {
                    best[i] = strength[i];
                    best_offset[i] = offset[i];
                    best_nx[i] = nx[i];
                    best_ny[i] = ny[i];
                    keep[i] = true;
                }
            }
        }
        for i in 0..n {
            keep[i] = best[i].is_finite();
        }
        suppress(
            rows,
            cols,
            suppress_radius,
            &mut keep,
            &best_nx,
            &best_ny,
            &best,
        );
        let mut points = Vec::new();
        for r in 0..rows {
            for c in 0..cols {
                let i = r * cols + c;
                if !keep[i] {
                    continue;
                }
                let shift = best_offset[i];
                points.push(RidgePoint {
                    row: (r as f32 + shift * best_ny[i]) as f64,
                    col: (c as f32 + shift * best_nx[i]) as f64,
                    strength: (best[i] / (sigma * sigma) as f32) as f64,
                    tx: -(best_ny[i] as f64),
                    ty: best_nx[i] as f64,
                });
            }
        }
        points
    }

    #[test]
    fn the_fused_ladder_is_the_wholesale_ladder() {
        // The tiled fused pass must not change one reported point: against
        // the whole-frame reference on shapes that straddle tile edges both
        // ways, the degenerate frames the clamps guard, and ladders that
        // win at different scales.
        let (line, _) = curve_image(|r| 48.0, 64, 96, 200.0, 1.5);
        let (bend, _) = curve_image(|r| 48.0 + 20.0 * (r / 7.0).sin(), 64, 96, 200.0, 1.5);
        let mut state = 0xD1B5_4A32_E192_ED03u64;
        let noise_values: Vec<f64> = (0..48 * 64)
            .map(|_| {
                state = state
                    .wrapping_mul(6364136223846793005)
                    .wrapping_add(1442695040888963407);
                (state >> 40) as f64 / 16_777_216.0 * 255.0
            })
            .collect();
        let noise = Gray::new(48, 64, noise_values);
        let flat = Gray::new(32, 32, vec![128.0; 32 * 32]);
        let mut spot = Gray::new(5, 5, vec![0.0; 25]);
        for r in 0..5 {
            spot.values[r * 5 + 2] = 255.0;
        }
        let strip = Gray::new(33, 64, vec![0.0; 33 * 64]);
        let mut strip = strip;
        for r in 0..33 {
            strip.values[r * 64 + 31] = 220.0;
        }
        let cases = [
            ("line", line),
            ("bend", bend),
            ("noise", noise),
            ("flat", flat),
            ("spot", spot),
            ("strip", strip),
            ("one-row", Gray::new(1, 16, vec![9.0; 16])),
            ("one-col", Gray::new(16, 1, vec![9.0; 16])),
        ];
        for (name, image) in cases {
            for ladder in [&RIDGE_SIGMA_LADDER[..], &[1.2][..], &[0.8, 2.4, 4.0][..]] {
                let got = ridge_points(&image, 1.0, 2.0, 1.0, 2, Some(1.0), None, ladder);
                let want = reference_ridge_points(&image, 1.0, 2.0, 1.0, 2, Some(1.0), ladder);
                assert_eq!(got, want, "{name} at ladder {ladder:?}");
            }
        }
    }

    /// The Python test fixture mirrored: a bright curve at column
    /// `center(row)` drawn with a soft profile, with the true column per
    /// row returned alongside.
    fn curve_image(
        center: impl Fn(f64) -> f64,
        height: usize,
        width: usize,
        amplitude: f64,
        sigma: f64,
    ) -> (Gray, Vec<f64>) {
        let mut values = vec![0.0; height * width];
        let centers: Vec<f64> = (0..height as u32).map(|r| center(r as f64)).collect();
        for (row, &col) in centers.iter().enumerate() {
            if !col.is_finite() {
                continue;
            }
            let low = (0i64).max(col as i64 - 4) as usize;
            let high = (width as i64).min(col as i64 + 5) as usize;
            for column in low..high {
                values[row * width + column] +=
                    amplitude * (-0.5 * ((column as f64 - col) / sigma).powi(2)).exp();
            }
        }
        (Gray::new(height, width, values), centers)
    }

    #[test]
    fn ridge_localizes_a_straight_line_whichever_way_it_runs() {
        for slope in [0.1, 1.0, 0.0] {
            let (image, _centers) = curve_image(|row| 40.0 + slope * row, 60, 80, 40.0, 1.6);
            let points = ridge_points(
                &image,
                RIDGE_MIN_STRENGTH,
                RIDGE_SIGMA,
                RIDGE_MAX_OFFSET,
                RIDGE_SUPPRESS_RADIUS,
                None,
                None,
                &RIDGE_SIGMA_LADDER,
            );
            assert!(points.len() > 40, "slope {slope}: {} points", points.len());
            let error: f64 = points
                .iter()
                .map(|p| (p.col - (40.0 + slope * p.row)).abs())
                .sum::<f64>()
                / points.len() as f64;
            assert!(error < 0.5, "slope {slope}: mean error {error}");
        }
    }

    /// Step 9: a silhouette-sized break (12 rows, beyond the old
    /// three-step tolerance but inside the width-scaled one) is CROSSED
    /// by extrapolation, recorded as a break, and NOTHING is emitted
    /// inside the gap. The two sides must come back as one track -
    /// one identity - not two.
    #[test]
    fn follow_crosses_an_occlusion_break_and_records_it() {
        let (height, width) = (60usize, 80usize);
        let mut values = vec![0.0; height * width];
        for row in 0..height {
            if row >= 28 && row <= 39 {
                continue; // the occlusion: 12 rows of nothing
            }
            for column in 36..45 {
                values[row * width + column] +=
                    40.0 * (-0.5 * ((column as f64 - 40.0) / 1.6).powi(2)).exp();
            }
        }
        let (tracks, _axis) = trace_curves(
            &Gray::new(height, width, values),
            1.0,
            Some("vertical"),
            None,
        );
        assert_eq!(
            tracks.len(),
            1,
            "{} tracks, expected one across the break",
            tracks.len()
        );
        let track = &tracks[0];
        eprintln!("points: {:?}", track.points);
        eprintln!("breaks: {:?}", track.breaks);
        assert_eq!(track.breaks.len(), 1, "breaks: {:?}", track.breaks);
        let [row_a, _ca, row_b, _cb] = track.breaks[0];
        assert!(
            row_a < 28.0 && row_b > 39.0,
            "break {:?} should span the occlusion",
            track.breaks[0]
        );
        // No measured point sits inside the gap.
        assert!(track.points.iter().all(|&(r, _)| r < 28.0 || r > 39.0));
        // Both sides are on the track.
        assert!(track.points.iter().any(|&(r, _)| r < 10.0));
        assert!(track.points.iter().any(|&(r, _)| r > 50.0));
    }

    /// Step 9: a segment's survival is stated in its own line widths.
    /// The same 40 px run survives as a narrow line and is dropped as
    /// a wide soft smear - a wide blob at that length does not support
    /// an honest centre, a narrow line does.
    #[test]
    fn segment_minimum_length_is_measured_in_line_widths() {
        for (sigma, keep_expected) in [(1.0, true), (4.0, false)] {
            let (height, width) = (60usize, 80usize);
            let mut values = vec![0.0; height * width];
            // The narrow line runs long enough to clear its (small)
            // width floor; the wide blob is short against its (large)
            // one. Same pixels, different honest reach.
            let row_end = if keep_expected { 40 } else { 24 };
            for row in 10..row_end {
                for column in 30..51 {
                    values[row * width + column] +=
                        60.0 * (-0.5 * ((column as f64 - 40.0) / sigma).powi(2)).exp();
                }
            }
            let (tracks, _axis) = trace_curves(
                &Gray::new(height, width, values),
                1.0,
                Some("vertical"),
                None,
            );
            if keep_expected {
                assert_eq!(tracks.len(), 1, "sigma {} dropped", sigma);
                assert!(tracks[0].width < 4.0);
                assert!(tracks[0].arc >= 8.0 * tracks[0].width - 0.01);
                assert!(tracks[0].breaks.is_empty());
            } else {
                assert!(
                    tracks.is_empty(),
                    "sigma {} kept at arc {:.1}, width {:.1}",
                    sigma,
                    tracks[0].arc,
                    tracks[0].width
                );
            }
        }
    }

    #[test]
    fn trace_curves_follows_a_line_through_a_bend() {
        // A quarter circle: vertical at the top, horizontal at the bottom.
        // The band tracer's model cannot represent the second half; a
        // followed ridge can.
        let (height, width) = (60usize, 80usize);
        let mut values = vec![0.0; height * width];
        let mut truth: Vec<(f64, f64)> = Vec::new();
        for index in 0..400 {
            let theta = index as f64 / 399.0 * std::f64::consts::FRAC_PI_2;
            let row = 8.0 + 44.0 * theta.sin();
            let col = 8.0 + 44.0 * theta.cos();
            truth.push((row, col));
            for r in (0isize).max(row as isize - 3) as usize
                ..(height as isize).min(row as isize + 4) as usize
            {
                for c in (0isize).max(col as isize - 3) as usize
                    ..(width as isize).min(col as isize + 4) as usize
                {
                    values[r * width + c] += 40.0
                        * (-0.5
                            * (((r as f64 - row).powi(2) + (c as f64 - col).powi(2))
                                / 1.6f64.powi(2)))
                        .exp();
                }
            }
        }
        let (tracks, axis) = trace_curves(
            &Gray::new(height, width, values),
            1.0,
            Some("vertical"),
            None,
        );
        assert_eq!(axis, "vertical");
        assert_eq!(tracks.len(), 1, "{} tracks", tracks.len());
        let track = &tracks[0];
        let mut hits = 0;
        let step = truth.len() / 8;
        let mut sampled = 0;
        for &(row, col) in truth.iter().step_by(step.max(1)) {
            sampled += 1;
            let nearest = track
                .points
                .iter()
                .map(|s| ((s.0 - row).powi(2) + (s.1 - col).powi(2)).sqrt())
                .fold(f64::INFINITY, f64::min);
            if nearest <= 3.0 {
                hits += 1;
            }
        }
        let coverage = hits as f64 / sampled as f64;
        assert!(coverage >= 0.9, "coverage {coverage}");
        // The ids and mid are the contract the calibration consumer reads.
        assert_eq!(track.id, 0);
        assert!(track.arc > 60.0);
    }

    #[test]
    fn two_follows_of_one_line_merge_into_one_track() {
        // Two parallel bright strokes 3 px apart: a line with two seeds on
        // it, which must come back as one line, not two.
        let (height, width) = (60usize, 80usize);
        let mut values = vec![0.0; height * width];
        for row in 5..55 {
            for col in [38usize, 39, 40, 41, 42] {
                values[row * width + col] = 40.0;
            }
        }
        let (tracks, _axis) = trace_curves(
            &Gray::new(height, width, values),
            1.0,
            Some("vertical"),
            None,
        );
        assert_eq!(tracks.len(), 1, "{} tracks", tracks.len());
        assert!((tracks[0].mid - 40.0).abs() < 2.0);
    }

    #[test]
    fn ids_follow_mid_order() {
        let (height, width) = (60usize, 80usize);
        let mut values = vec![0.0; height * width];
        for row in 5..55 {
            for col in [15usize, 16, 17] {
                values[row * width + col] = 60.0;
            }
            for col in [60usize, 61, 62] {
                values[row * width + col] = 40.0;
            }
        }
        let (tracks, _axis) = trace_curves(
            &Gray::new(height, width, values),
            1.0,
            Some("vertical"),
            None,
        );
        assert_eq!(tracks.len(), 2, "{} tracks", tracks.len());
        assert_eq!(tracks[0].id, 0);
        assert_eq!(tracks[1].id, 1);
        assert!(tracks[0].mid < tracks[1].mid);
    }

    /// Milestone 11e's CPU-side measurement, kept runnable on purpose:
    /// where the Rust tracer spends a frame's time on real bench data.
    /// Run with
    /// `cargo test --release --lib pika_tracer -- --ignored --nocapture`.
    /// It skips (not fails) when the captures are not on disk - they
    /// are bench data, not in git.
    #[test]
    #[ignore = "needs saved bench captures; prints stage timings"]
    fn stage_timings_on_a_saved_m4_frame() {
        use std::time::Instant;
        let directory =
            std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../captures/m4/flat-250mm");
        let recording = match crate::pika_replay::load_recording(&directory) {
            Ok(recording) => recording,
            Err(reason) => {
                eprintln!("skipped: {reason}");
                return;
            }
        };
        let width = recording.negotiated["width"].as_u64().unwrap() as usize;
        let height = recording.negotiated["height"].as_u64().unwrap() as usize;
        let replayed = crate::pika_replay::observations(&recording, None, true).expect("grouping");
        let observation = replayed
            .observations
            .iter()
            .find(|o| o.lit.is_some() && o.ambient.is_some())
            .expect("no lit/ambient pair in the capture");
        let frame = |index: usize| -> Vec<f64> {
            let entry = &recording.entries[index];
            let bytes = crate::pika_replay::buffer_of(&recording, entry);
            bytes.iter().map(|value| *value as f64).collect()
        };
        let lit = frame(observation.lit.unwrap());
        let ambient = frame(observation.ambient.unwrap());
        let pattern: Vec<f64> = lit
            .iter()
            .zip(ambient.iter())
            .map(|(l, a)| if l >= a { l - a } else { 0.0 })
            .collect();
        let image = Gray::new(height, width, pattern);

        let repeat = 3;
        for _ in 0..repeat {
            let started = Instant::now();
            let axis = line_axis(&image, 1.0, 1.5);
            let axis_time = started.elapsed().as_secs_f64();
            let work = if axis == "vertical" {
                image.clone()
            } else {
                image.transposed()
            };
            let (g, g1, g2) = gaussian_derivatives(RIDGE_SIGMA);
            let started = Instant::now();
            let lxx = smooth_deriv(&work.values, work.rows, work.cols, &g, &g2);
            let lyy = smooth_deriv(&work.values, work.rows, work.cols, &g2, &g);
            let lxy = smooth_deriv(&work.values, work.rows, work.cols, &g1, &g1);
            let lx = smooth_deriv(&work.values, work.rows, work.cols, &g, &g1);
            let ly = smooth_deriv(&work.values, work.rows, work.cols, &g1, &g);
            let convolve_time = started.elapsed().as_secs_f64();
            let _ = (&lxx, &lyy, &lxy, &lx, &ly);
            let floor = RIDGE_MIN_STRENGTH;
            let started = Instant::now();
            let points = ridge_points(
                &work,
                floor,
                RIDGE_SIGMA,
                RIDGE_MAX_OFFSET,
                RIDGE_SUPPRESS_RADIUS,
                Some(1.0),
                None,
                &RIDGE_SIGMA_LADDER,
            );
            let ridge_time = started.elapsed().as_secs_f64();
            let ridge_count = points.len();
            let started = Instant::now();
            let curves = follow_curves(
                &work,
                1.0,
                RIDGE_SIGMA,
                Some(points),
                FOLLOW_STEP,
                FOLLOW_SEARCH,
                FOLLOW_MAX_GAP,
                FOLLOW_SEED_STRENGTH,
                None,
            );
            let follow_time = started.elapsed().as_secs_f64();
            let started = Instant::now();
            let (tracks, _axis) = trace_curves(&image, 1.0, None, None);
            let total_time = started.elapsed().as_secs_f64();
            eprintln!(
                "axis={} ridge_pts={} curves={} tracks={} | axis {:.1} ms, conv x5 {:.1} ms, ridge {:.1} ms, follow {:.1} ms, total {:.1} ms",
                axis,
                ridge_count,
                curves.len(),
                tracks.len(),
                axis_time * 1e3,
                convolve_time * 1e3,
                ridge_time * 1e3,
                follow_time * 1e3,
                total_time * 1e3,
            );
        }
    }

    /// A thin bright line crossing a block must not move that block's
    /// floor: the median ignores it, so the line is judged against the
    /// background it sits on.
    #[test]
    fn the_floor_map_follows_the_local_background() {
        let mut values = vec![0.0; 64 * 128];
        for r in 0..64 {
            for c in 0..128 {
                values[r * 128 + c] = if c < 64 { 8.0 } else { 100.0 };
            }
            values[r * 128 + 32] = 250.0;
        }
        let image = Gray::new(64, 128, values);
        let map = build_floor_map(&image, 1.2, 5.0, 200.0, 32);
        assert!((map.at(0, 0) as f64 - 9.6).abs() < 0.01);
        assert!((map.at(0, 96) as f64 - 120.0).abs() < 0.01);
    }

    /// The reason the map exists: a dim line on a dark background sits
    /// below any flat floor that also catches a bright mat's texture. The
    /// adaptive floor sees the line and rejects the texture; the flat
    /// floor does the opposite.
    #[test]
    fn an_adaptive_floor_finds_a_dim_line_and_rejects_bright_texture() {
        let mut values = vec![0.0; 96 * 128];
        for r in 0..96 {
            for c in 0..128 {
                let mut v = if c < 64 { 8.0 } else { 100.0 };
                if c < 64 {
                    // Weak line: peak 16, only 8 above the dark background.
                    v += 8.0 * (-0.5 * ((c as f64 - 32.0) / 1.5).powi(2)).exp();
                } else {
                    // Smooth bright texture, peaks ~108.
                    v += 4.0 * (0.9 * c as f64).sin() * (0.7 * r as f64).sin();
                }
                values[r * 128 + c] = v;
            }
        }
        let image = Gray::new(96, 128, values);
        let flat = ridge_points(
            &image,
            RIDGE_MIN_STRENGTH,
            RIDGE_SIGMA,
            RIDGE_MAX_OFFSET,
            RIDGE_SUPPRESS_RADIUS,
            Some(20.0),
            None,
            &RIDGE_SIGMA_LADDER,
        );
        assert!(
            flat.iter().all(|p| p.col > 40.0),
            "flat floor found {} points on the dim line",
            flat.iter().filter(|p| p.col <= 40.0).count()
        );
        let map = build_floor_map(&image, 1.2, 5.0, 200.0, 32);
        let adaptive = ridge_points(
            &image,
            RIDGE_MIN_STRENGTH,
            RIDGE_SIGMA,
            RIDGE_MAX_OFFSET,
            RIDGE_SUPPRESS_RADIUS,
            None,
            Some(&map),
            &RIDGE_SIGMA_LADDER,
        );
        let dim = adaptive.iter().filter(|p| p.col <= 40.0).count();
        let mat = adaptive.iter().filter(|p| p.col >= 68.0).count();
        assert!(dim > 10, "adaptive floor missed the dim line: {dim} points");
        assert_eq!(
            mat, 0,
            "adaptive floor accepted the bright mat: {mat} points"
        );
    }

    /// On a symmetric profile the Hessian center is already the centroid;
    /// refinement must not move it (nor anything else).
    #[test]
    fn width_refine_is_unbiased_on_a_symmetric_line() {
        let (image, _centers) = curve_image(|_row| 48.0, 64, 96, 200.0, 1.5);
        let points = ridge_points(
            &image,
            RIDGE_MIN_STRENGTH,
            RIDGE_SIGMA,
            RIDGE_MAX_OFFSET,
            RIDGE_SUPPRESS_RADIUS,
            Some(20.0),
            None,
            &RIDGE_SIGMA_LADDER,
        );
        assert!(points.len() > 20);
        let width = median(
            points
                .iter()
                .map(|p| normal_width(&image, p, 20.0))
                .collect(),
        );
        let mean_error = |pts: &[RidgePoint]| -> f64 {
            pts.iter().map(|p| (p.col - 48.0).abs()).sum::<f64>() / pts.len() as f64
        };
        let before = mean_error(&points);
        let mut refined = points.clone();
        refine_curve(&image, &mut refined, width, None, 20.0);
        let after = mean_error(&refined);
        assert!(
            after <= before + 0.02,
            "symmetric: before {before} after {after}"
        );
        assert!(after < 0.3);
    }

    /// Two overlapping Gaussians: the Hessian peak sits on the strong
    /// lobe, the energy centroid between them. Refinement must move the
    /// points toward the centroid, not away from it.
    #[test]
    fn width_refine_moves_an_asymmetric_profile_toward_its_centroid() {
        let mut values = vec![0.0; 64 * 96];
        for r in 0..64 {
            for c in 0..96 {
                let x = c as f64;
                values[r * 96 + c] = 200.0 * (-0.5 * ((x - 48.0) / 1.5).powi(2)).exp()
                    + 60.0 * (-0.5 * ((x - 52.0) / 1.5).powi(2)).exp();
            }
        }
        let image = Gray::new(64, 96, values);
        let row: Vec<f64> = image.values[..96].to_vec();
        let total: f64 = row.iter().sum();
        let centroid: f64 = row
            .iter()
            .enumerate()
            .map(|(c, &v)| c as f64 * v)
            .sum::<f64>()
            / total;
        let points = ridge_points(
            &image,
            RIDGE_MIN_STRENGTH,
            RIDGE_SIGMA,
            RIDGE_MAX_OFFSET,
            RIDGE_SUPPRESS_RADIUS,
            Some(20.0),
            None,
            &RIDGE_SIGMA_LADDER,
        );
        assert!(points.len() > 20);
        let width = median(
            points
                .iter()
                .map(|p| normal_width(&image, p, 20.0))
                .collect(),
        );
        let mean_error = |pts: &[RidgePoint]| -> f64 {
            pts.iter().map(|p| (p.col - centroid).abs()).sum::<f64>() / pts.len() as f64
        };
        let before = mean_error(&points);
        let mut refined = points.clone();
        refine_curve(&image, &mut refined, width, None, 20.0);
        let after = mean_error(&refined);
        assert!(
            after < before,
            "asymmetric: before {before} after {after} (centroid {centroid})"
        );
    }

    /// The options struct with defaults must reproduce `trace_curves`
    /// exactly - the upgrades are opt-in until the bench says otherwise.
    #[test]
    fn default_trace_options_reproduce_trace_curves() {
        let (image, _centers) = curve_image(|row| 48.0 + 0.3 * row, 64, 96, 200.0, 1.5);
        let plain = trace_curves(&image, 20.0, Some("vertical"), None);
        let opts = trace_curves_opts(
            &image,
            20.0,
            Some("vertical"),
            None,
            &TraceOptions::default(),
        );
        assert_eq!(plain.1, opts.1);
        assert_eq!(plain.0.len(), opts.0.len());
        for (a, b) in plain.0.iter().zip(opts.0.iter()) {
            assert_eq!(a.points, b.points);
        }
    }
}
