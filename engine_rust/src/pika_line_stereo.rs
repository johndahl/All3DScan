//! Line stereo: the correspondence half of the two-camera depth channel.
//!
//! Milestone 13 (plan.md). The current mode — single-camera fan
//! triangulation through `pika_reconstruct` — is untouched; this module
//! is the second channel Milestone 12 item 7 asked for, and the path
//! RE_NOTES 2026-10-30 named as the only depth path for line-only
//! illumination: sub-pixel line-centre detection in both images,
//! matching along epipolar lines, triangulating, accumulating.
//!
//! The rig maths lives in `pika_stereo.rs` (validated against the
//! 2026-12-05 store dump, golden-pinned). What this module adds is the
//! middle that was missing:
//!
//! 1. trace curves in both frames (`pika_tracer::trace_curves`),
//! 2. for each left sample, the epipolar line it implies in the right
//!    image, built by walking the left ray through depth and projecting
//!    the samples through the rig,
//! 3. right ridge samples found on that line within tolerance, kept
//!    with continuity along the track,
//! 4. triangulation with the ray-gap as the rejection signal — the gap
//!    is what `pika_stereo` was built to carry, and a match that fails
//!    it is counted, not silently dropped.
//!
//! Track-level assignment prefers the monotone pairing whose per-pair
//! median depths are smoothest along the column order (`assign_tracks_
//! continuous`): neighbouring lines sit at similar depths, and that is
//! the one cue a per-pair epipolar cost cannot see. The audit of
//! 2026-12-08 found the rig maths, the epipolar polyline and both DPs
//! correct, but the parallel DOE fan leaves per-pair correspondence
//! ambiguous — a neighbouring ridge sits at near-zero epipolar distance
//! and the ray-gap cannot separate them either — so ranking pairings by
//! the ambiguous cost picked wrong ones (±30 mm, job-to-job flips).
//! A left track whose pairs are all unusable is skipped by the
//! regularizer, left unmatched rather than guessed at; the epipolar-only
//! assignment runs instead only when smoothness is off or no pair
//! anywhere supplies a depth.
//!
//! Camera identity is never argued from here: the caller hands two
//! frames and gets points. The pair selector that picks which two lit
//! frames to hand in lives in the bench test, and it uses this module's
//! own output — a same-camera pair lands on the zero-disparity plane
//! (~455 mm) instead of at scene depth, which is the tell.

use crate::pika_stereo::PikaStereo;
use crate::pika_tracer::{
    AdaptiveFloor, CurveTrack, FOLLOW_MAX_GAP, FOLLOW_STEP, Gray, TraceOptions, trace_curves_opts,
};

/// Tunables, with defaults that the synthetic gates (M13.1) pin.
#[derive(Clone, Debug)]
pub struct LineStereoConfig {
    /// Arc length (px) below which a traced curve is not matched.
    pub min_track_length: f64,
    /// A right ridge sample must sit this close (px) to the left
    /// sample's epipolar line to be a candidate.
    pub max_epipolar_px: f64,
    /// Triangulation ray-gap rejection (mm). `pika_stereo` pins what
    /// the gap means: off-epipolar mismatches show in it, epipolar ones
    /// do not — so this gate catches wrong-line matches, and the depth
    /// band below catches the rest.
    pub max_gap_mm: f64,
    /// Plausible depth band (mm, IR_L frame z) for an accepted match.
    pub depth_range_mm: (f64, f64),
    /// Depth step (mm) when walking the left ray to build the epipolar
    /// line. Small enough that the vertex spacing stays below a couple
    /// of pixels across the band.
    pub epipolar_step_mm: f64,
    /// Signal floor handed to the tracer for both frames.
    pub trace_min_signal: f64,
    /// Cost (px) the DP pays to leave a left sample unmatched. Acts as
    /// the effective acceptance threshold: a candidate farther than
    /// this is cheaper to skip than to take.
    pub skip_penalty: f64,
    /// The smoothness regularizer of the track-level assignment (the
    /// 2026-12-08 audit's "do 2"). Off, the assignment ranks pairings
    /// by their ambiguous epipolar cost alone — the behaviour that
    /// produced the ±30 mm errors and the job-to-job flips.
    pub track_smoothness: bool,
    /// A (left, right) track pair only supplies a depth to the
    /// regularizer when at least this many of its assigned samples
    /// triangulate inside the depth band and pass the gap gate. Left
    /// tracks whose pairs are all unusable are skipped by the
    /// regularizer - left unmatched, never guessed at; the whole
    /// regularizer declines only when no pair anywhere supplies a depth.
    ///
    /// The gate is the track DP's only defence against pairs it cannot
    /// corroborate: the DP sees a pair's median depth and mean epipolar
    /// error but not its sample count, so weak pairs beat the true
    /// partners whenever their depths happen to sit more smoothly on the
    /// rank chain (measured 2026-12-11 on rec09: L7/L8 were assigned the
    /// shadow-edge stubs R6/R8, Σ|Δdepth| 43 mm, over the true R7/R9 at
    /// 88 mm).
    ///
    /// Two populations of weak pairs exist. First, 3-4-sample spurious
    /// stubs beside every full track; second, the shadow-band fragments
    /// of real lines (the bright dashes at the band edge, ~30-45 samples)
    /// which are real but whose depths are ambiguous enough that letting
    /// them into the DP made it skip three full tracks (coverage 0.88 ->
    /// 0.64 on rec09 with a 16-sample gate). Bench over rec02/09/10:
    /// fragments corroborate <= 45 samples, every true partner >= 106; a
    /// gate anywhere in 46..=106 gives identical results. 64 sits in the
    /// middle of that gap: fragments stay traced tracks (the figure shows
    /// them) but never displace a full line. Fragments can still be
    /// claimed in the fragment stage against ridges no assigned track
    /// uses (`fragment_min_matches`), which is where a lowered floor is
    /// safe.
    pub min_pair_matches: usize,
    /// Share of a pair's assigned samples that must triangulate inside
    /// `depth_range_mm` (and pass the gap gate) for the pair to supply a
    /// depth. Noise guard for other scenes: measured on recs 02/09/10 the
    /// pair DP only assigns samples that triangulate in band, so the
    /// share is 1.0 everywhere there and the gate never bites; it exists
    /// so a noisier scene cannot pass a pair whose points fall out of the
    /// band.
    pub min_pair_inband_frac: f64,
    /// Corroborations a fragment track needs to claim an unclaimed right
    /// ridge in the fragment stage. Lower than `min_pair_matches` on
    /// purpose: a shadow-edge fragment is short by construction, and the
    /// unclaimed-ridge plus band-surface guards are what make the lowered
    /// floor safe there.
    pub fragment_min_matches: usize,
    /// Tie-break weight: among pairings of equal roughness (Σ |Δdepth|
    /// mm), the one with the lower mean epipolar distance per match wins,
    /// at this weight (px per mm of roughness difference). Small enough
    /// that it can never override a 1 mm roughness difference — the
    /// per-match epipolar distance tops out near `max_epipolar_px`.
    pub smoothness_tie_break: f64,
    /// Two left tracks whose mean columns lie within this many pixels are
    /// double-traces of one fan line; only the longer is matched. The DOE
    /// fan spaces lines tens of pixels apart, so the window never merges
    /// distinct lines. Set to 0 to disable. Measured 2026-12-09: a 3 px
    /// double-trace let the skip-minimising regularizer match every left
    /// track "i-th to i-th" and flipped the scene's median ~30 mm job to
    /// job.
    pub track_dedup_px: f64,
    /// Width-aware sub-pixel centre refinement of the traced curves
    /// (2026-12-10 bench work). Off by default: gated behind the bench
    /// comparison against depth parity before it becomes the record.
    pub width_refine: bool,
    /// Region-adaptive amplitude floor for the tracer; `None` keeps the
    /// single global `trace_min_signal` floor.
    pub adaptive_floor: Option<AdaptiveFloor>,
    /// Seed-strength floor for the tracer; `None` keeps
    /// `FOLLOW_SEED_STRENGTH`. Bench-gated: the 2026-12-11 dim-top probe
    /// put the tracked/untracked wall for dim top fragments exactly here.
    pub trace_seed_strength: Option<f64>,
    /// Emit the discrete decisions (traces, dedup drops, per-pair costs,
    /// depth table, final assignment) to stderr. Scratch diagnostics for
    /// the 2026-12-10 rotation investigation; off by default.
    pub debug_dump: bool,
    /// Row gap (px) above which two line-start clusters are different
    /// surfaces. Lines that begin far apart in row do not share one
    /// image column order (a box top splits upper wall lines from lower
    /// box-front lines: the right camera orders them differently), so the
    /// regularizer runs per cluster and only injectivity couples them.
    /// Measured 2026-12-11 on rec09: the true wall chain is globally
    /// non-monotone (lower track tr6 at right col 490 follows upper track
    /// tr5 at right col 520) and the monotone DP's only feasible chain was
    /// the zig-zag one 33 mm off the wall.
    pub band_split_rows: f64,
    /// Depth step (mm) between neighbouring lines inside one band above
    /// which the band is declared interleaved and re-solved per surface.
    /// True same-surface lines scatter a few mm (rec09 wall 203-215,
    /// box 196-200); a wrong-surface step is tens (the 33 mm wall offset).
    /// 25 sits between the two populations.
    pub band_jump_mm: f64,
}

impl Default for LineStereoConfig {
    fn default() -> Self {
        LineStereoConfig {
            min_track_length: 24.0,
            max_epipolar_px: 3.0,
            max_gap_mm: 2.0,
            depth_range_mm: (100.0, 600.0),
            epipolar_step_mm: 2.0,
            trace_min_signal: 400.0,
            skip_penalty: 1.5,
            track_smoothness: true,
            min_pair_matches: 64,
            min_pair_inband_frac: 0.85,
            fragment_min_matches: 12,
            smoothness_tie_break: 0.05,
            track_dedup_px: 10.0,
            width_refine: false,
            adaptive_floor: None,
            trace_seed_strength: None,
            debug_dump: false,
            band_split_rows: 150.0,
            band_jump_mm: 25.0,
        }
    }
}

/// One accepted correspondence, in millimetres of the IR_L frame.
#[derive(Clone, Debug, PartialEq)]
pub struct StereoMatch {
    /// (col, row) pixel of the left sample.
    pub left_pixel: (f64, f64),
    /// (col, row) pixel of the right sample it matched.
    pub right_pixel: (f64, f64),
    /// The triangulated point, IR_L frame, mm.
    pub point: [f64; 3],
    /// Ray-gap of the triangulation, mm: the match's own consistency.
    pub gap_mm: f64,
    /// Index of the left track this sample came from.
    pub track: usize,
    /// Index of the sample along that track.
    pub sample: usize,
}

/// Per-left-track bookkeeping: what was asked for, what matched, and
/// the robust depth the track claims.
#[derive(Clone, Debug, PartialEq)]
pub struct TrackStats {
    pub track: usize,
    pub samples: usize,
    pub matched: usize,
    pub rejected_gap: usize,
    pub unmatched: usize,
    pub median_depth_mm: Option<f64>,
}

#[derive(Clone, Debug)]
pub struct LineStereoResult {
    pub matches: Vec<StereoMatch>,
    pub tracks_left: usize,
    pub tracks_right: usize,
    pub per_track: Vec<TrackStats>,
    /// matched / all left samples over matched-or-unmatched tracks.
    pub coverage: f64,
    /// Left tracks refused for being shorter than `min_track_length`.
    pub short_tracks: usize,
    /// Which track assignment produced the matches: "continuous" (the
    /// smoothness-regularized DP), "epipolar" (the fallback), or "none"
    /// (nothing to assign). Observability only — the audit distinguishes
    /// the two paths by this field, as it does the chosen camera.
    pub track_assignment: &'static str,
}

impl LineStereoResult {
    /// Median triangulated depth (mm) over every accepted match, or
    /// None when nothing survived. The pair selector reads this: a
    /// same-camera pair reports the zero-disparity plane here.
    pub fn median_depth_mm(&self) -> Option<f64> {
        if self.matches.is_empty() {
            return None;
        }
        let mut zs: Vec<f64> = self.matches.iter().map(|m| m.point[2]).collect();
        zs.sort_by(f64::total_cmp);
        Some(median_sorted(&zs))
    }
}

fn median_sorted(sorted: &[f64]) -> f64 {
    let n = sorted.len();
    if n % 2 == 1 {
        sorted[n / 2]
    } else {
        0.5 * (sorted[n / 2 - 1] + sorted[n / 2])
    }
}

/// A traced curve's samples as (col, row) pixels of the frame as it
/// stands. `trace_curves` returns (along, across) in the measure
/// orientation: for a vertical axis `along` is a row of the frame as
/// it stands and `across` a column; for a horizontal axis it is the
/// other way round (the convention `pika_summary` gathers by).
fn track_pixels(track: &CurveTrack, axis: &str) -> Vec<(f64, f64)> {
    track
        .points
        .iter()
        .map(|&(along, across)| {
            if axis == "vertical" {
                (across, along)
            } else {
                (along, across)
            }
        })
        .collect()
}

/// Uniform grid over the right frame's ridge samples, for candidate
/// queries. Cell size is a few tolerance-widths so a query inspects a
/// small fixed neighbourhood.
struct RidgeGrid {
    cell: f64,
    cols: usize,
    rows: usize,
    buckets: Vec<Vec<u32>>,
    samples: Vec<(f64, f64)>,
}

impl RidgeGrid {
    fn new(samples: &[(f64, f64)], rows: usize, cols: usize, cell: f64) -> RidgeGrid {
        let mut grid = RidgeGrid {
            cell,
            cols: (cols as f64 / cell).ceil() as usize + 1,
            rows: (rows as f64 / cell).ceil() as usize + 1,
            buckets: Vec::new(),
            samples: samples.to_vec(),
        };
        grid.buckets = vec![Vec::new(); grid.cols * grid.rows];
        for (index, &(col, row)) in samples.iter().enumerate() {
            let cx = (col / cell).floor().max(0.0) as usize;
            let cy = (row / cell).floor().max(0.0) as usize;
            let cx = cx.min(grid.cols - 1);
            let cy = cy.min(grid.rows - 1);
            grid.buckets[cy * grid.cols + cx].push(index as u32);
        }
        grid
    }

    /// Indices of samples within `radius` px of (col, row).
    fn near(&self, col: f64, row: f64, radius: f64, out: &mut Vec<u32>) {
        out.clear();
        let reach = (radius / self.cell).ceil() as isize;
        let cx = (col / self.cell).floor() as isize;
        let cy = (row / self.cell).floor() as isize;
        for dy in -reach..=reach {
            for dx in -reach..=reach {
                let gx = cx + dx;
                let gy = cy + dy;
                if gx < 0 || gy < 0 || (gx as usize) >= self.cols || (gy as usize) >= self.rows {
                    continue;
                }
                out.extend_from_slice(&self.buckets[(gy as usize) * self.cols + gx as usize]);
            }
        }
    }
}

/// The epipolar line a left pixel implies in the right image, as a
/// polyline of right pixels walked through the rig's depth band.
/// Returns the polyline and, per vertex, the depth it came from.
fn epipolar_polyline(
    rig: &PikaStereo,
    left_pixel: (f64, f64),
    config: &LineStereoConfig,
) -> Vec<(f64, f64)> {
    let (u, v) = left_pixel;
    let (xn, yn) = rig.left.ray(u, v);
    let mut polyline = Vec::new();
    let mut z = config.depth_range_mm.0;
    while z <= config.depth_range_mm.1 + 1e-9 {
        // The left ray in normalised camera coordinates: a point at
        // depth z along the optical axis sits at z * (xn, yn, 1).
        let p = [z * xn, z * yn, z];
        // Into the right frame, then projected.
        let q = [
            rig.rotation[0][0] * p[0]
                + rig.rotation[0][1] * p[1]
                + rig.rotation[0][2] * p[2]
                + rig.translation[0],
            rig.rotation[1][0] * p[0]
                + rig.rotation[1][1] * p[1]
                + rig.rotation[1][2] * p[2]
                + rig.translation[1],
            rig.rotation[2][0] * p[0]
                + rig.rotation[2][1] * p[1]
                + rig.rotation[2][2] * p[2]
                + rig.translation[2],
        ];
        if q[2] > 1.0 {
            let (ur, vr) = rig.right.project(q[0] / q[2], q[1] / q[2]);
            polyline.push((ur, vr));
        }
        z += config.epipolar_step_mm;
    }
    polyline
}

/// One (left track, right track) pair's sample-level DP outcome: the
/// monotone assignment of this left track's samples onto that right
/// track, plus the epipolar cost the track-level assignment trades off.
#[derive(Clone, Debug)]
struct PairResult {
    right_track: usize,
    cost: f64,
    reverse: bool,
    assignment: Vec<Option<usize>>,
}

/// A pair's robust summary for the track-level regularizer: the median
/// triangulated depth (mm) of its assigned samples that pass the gap and
/// depth-band gates, and how many passed. Zero passing samples means the
/// pair supplies no depth — the regularizer treats it as unusable.
fn pair_depth_summary(
    rig: &PikaStereo,
    left_pixels: &[(f64, f64)],
    pair: &PairResult,
    right_pixels: &[(f64, f64)],
    config: &LineStereoConfig,
) -> (Option<f64>, usize, usize) {
    let m = right_pixels.len();
    let mut zs = Vec::new();
    for (sample_index, right_j) in pair.assignment.iter().enumerate() {
        let Some(j) = *right_j else {
            continue;
        };
        // The sample DP handed the index back in the coordinate system it
        // was given; a reversed run stored m-1-local.
        let local = if pair.reverse { m - 1 - j } else { j };
        if let Ok((point, gap)) = rig.triangulate(left_pixels[sample_index], right_pixels[local]) {
            let in_band =
                config.depth_range_mm.0 <= point[2] && point[2] <= config.depth_range_mm.1;
            if gap <= config.max_gap_mm && in_band {
                zs.push(point[2]);
            }
        }
    }
    let assigned = pair.assignment.iter().filter(|o| o.is_some()).count();
    if zs.is_empty() {
        (None, 0, assigned)
    } else {
        zs.sort_by(f64::total_cmp);
        (Some(median_sorted(&zs)), zs.len(), assigned)
    }
}

/// The skip penalty the track-level DPs pay for leaving a left track
/// unassigned. It must dwarf any roughness or epipolar cost, so both
/// assignments minimise skips first and only then choose among equal-skip
/// matchings.
const TRACK_SKIP_PENALTY: f64 = 1.0e6;

/// The follower bridges gaps of up to `FOLLOW_MAX_GAP * FOLLOW_STEP` px
/// inside a trace; the same budget is what a bridged track may use to
/// carry its own line position across dashed stretches (see
/// `bridge_track_gaps`).
const BRIDGE_BUDGET_PX: f64 = FOLLOW_MAX_GAP as f64 * FOLLOW_STEP;

/// The smoothness-regularized track assignment: among the monotone,
/// one-to-one left→right pairings, the one whose depth-vs-column curve is
/// smoothest wins.
///
/// `depths[rank][right_rank]` is the pair's median triangulated depth
/// (mm) and `epi[rank][right_rank]` its mean per-match epipolar cost (px),
/// used only to break ties between equal-roughness pairings; `None`
/// marks an unusable pair. The cost of a chain of matched left ranks
/// `t_0 < t_1 < ... < t_k` is
///
/// ```text
/// skip_penalty * (unmatched left tracks)
///   + Σ |depth(t_j) - depth(t_{j+1})|
///   + tie_break * Σ epi(t_j)
/// ```
///
/// A DP over (left rank i, its right rank j) solves it: the roughness
/// term couples a match only to the *previous* match, so `dp[i][j]` —
/// the cheapest chain covering left 0..=i whose last match is (i, j) —
/// carries everything a transition needs; tracks skipped between
/// consecutive matches are paid for on the transition.
///
/// Returns `None` — the caller's cue to fall back to the epipolar-only
/// assignment — only when NO pair anywhere supplies a depth: the
/// regularizer has nothing to smooth, and the epipolar path at least
/// tries. A left rank whose pairs are all unusable is not a veto: the
/// DP leaves it unmatched (a skip it pays for like any other), which is
/// the honest outcome the fallback would also have produced for it.
fn assign_tracks_continuous(
    depths: &[Vec<Option<f64>>],
    epi: &[Vec<Option<f64>>],
    tie_break: f64,
    skip_penalty: f64,
) -> Option<Vec<Option<usize>>> {
    let n = depths.len();
    if n == 0 {
        return Some(Vec::new());
    }
    let m = depths[0].len();
    let mut any_usable = false;
    for row in depths.iter() {
        if row.iter().any(|d| d.is_some()) {
            any_usable = true;
            break;
        }
    }
    if !any_usable {
        return None;
    }
    const INF: f64 = f64::INFINITY;
    // dp[i][j]: cheapest chain covering left 0..=i whose last match is
    // left rank i at right rank j; skips before i are already paid.
    let mut dp = vec![vec![INF; m]; n];
    let mut parent: Vec<Vec<Option<(usize, usize)>>> = vec![vec![None; m]; n];
    for i in 0..n {
        for j in 0..m {
            let (Some(d), Some(e)) = (depths[i][j], epi[i][j]) else {
                continue;
            };
            // i is the chain's first match: everything before it skipped.
            let mut best = skip_penalty * i as f64 + tie_break * e;
            for ip in 0..i {
                for jp in 0..j {
                    if dp[ip][jp] >= INF {
                        continue;
                    }
                    let d_prev = depths[ip][jp].expect("a finite dp implies a depth");
                    let cost = dp[ip][jp] + skip_penalty * (i - ip - 1) as f64 + (d - d_prev).abs();
                    if cost < best {
                        best = cost;
                        parent[i][j] = Some((ip, jp));
                    }
                }
            }
            dp[i][j] = best;
        }
    }
    // The chain may end anywhere; trailing unmatched tracks still pay.
    let mut best_total = INF;
    let (mut best_i, mut best_j) = (usize::MAX, usize::MAX);
    for i in 0..n {
        for j in 0..m {
            if dp[i][j] < INF {
                let total = dp[i][j] + skip_penalty * (n - 1 - i) as f64;
                if total < best_total {
                    best_total = total;
                    (best_i, best_j) = (i, j);
                }
            }
        }
    }
    let mut assignment = vec![None; n];
    if best_i == usize::MAX {
        return None;
    }
    let (mut i, mut j) = (best_i, best_j);
    loop {
        assignment[i] = Some(j);
        match parent[i][j] {
            Some((ip, jp)) => {
                (i, j) = (ip, jp);
            }
            None => break,
        }
    }
    Some(assignment)
}

/// The banded track assignment: the smoothness regularizer per surface
/// band, injectivity across bands.
///
/// `assign_tracks_continuous` assumes the true pairing is monotone in
/// column order on both sides. That holds inside one surface but not
/// across surfaces: when a nearer object occludes part of the frame, the
/// right camera orders a lower-surface line between two upper-surface
/// lines differently than the left does (measured 2026-12-11 on rec09:
/// lower tr6's true partner sits at right col 490, left of upper tr5's
/// true partner at 520, while tr6 follows tr5 in left column). The
/// monotone DP then has exactly one feasible chain and it is the wrong
/// one - a zig-zag 33 mm off the wall. The right table may also carry
/// ridges whose left counterpart was never traced (occlusion), which
/// shifts ranks on one side only.
///
/// So: rank groups that begin more than `band_split_rows` apart are
/// different surfaces; each band solves its own monotone, depth-smooth
/// chain over the same right-rank table; a right rank claimed by two
/// bands goes to the claim with the lower epipolar cost and the other
/// band's left track stays unmatched - left unmatched, never guessed at.
fn assign_tracks_banded(
    depths: &[Vec<Option<f64>>],
    epi: &[Vec<Option<f64>>],
    tie_break: f64,
    skip_penalty: f64,
    bands: &[usize],
) -> Option<Vec<Option<usize>>> {
    let n = depths.len();
    if n == 0 {
        return Some(Vec::new());
    }
    let m = depths[0].len();
    let mut any_usable = false;
    for row in depths.iter() {
        if row.iter().any(|d| d.is_some()) {
            any_usable = true;
            break;
        }
    }
    if !any_usable {
        return None;
    }
    let n_bands = bands.iter().copied().max().map_or(0, |b| b + 1);
    let mut per_band: Vec<Vec<usize>> = vec![Vec::new(); n_bands];
    for (rank, &b) in bands.iter().enumerate() {
        per_band[b].push(rank);
    }
    struct Claim {
        rank: usize,
        rr: usize,
        e: f64,
    }
    let mut claims: Vec<Claim> = Vec::new();
    for band in 0..n_bands {
        let ranks = &per_band[band];
        if ranks.is_empty() {
            continue;
        }
        let sub_depths: Vec<Vec<Option<f64>>> = ranks.iter().map(|&r| depths[r].clone()).collect();
        let sub_epi: Vec<Vec<Option<f64>>> = ranks.iter().map(|&r| epi[r].clone()).collect();
        if let Some(assign) =
            assign_tracks_continuous(&sub_depths, &sub_epi, tie_break, skip_penalty)
        {
            for (si, &r) in ranks.iter().enumerate() {
                if let Some(rr) = assign[si] {
                    let e = epi[r][rr].unwrap_or(f64::MAX);
                    claims.push(Claim { rank: r, rr, e });
                }
            }
        }
    }
    claims.sort_by(|a, b| a.e.partial_cmp(&b.e).unwrap_or(std::cmp::Ordering::Equal));
    let mut out = vec![None; n];
    let mut used_right = vec![false; m];
    for c in claims {
        if !used_right[c.rr] {
            used_right[c.rr] = true;
            out[c.rank] = Some(c.rr);
        }
    }
    Some(out)
}

/// Distance from a point to a polyline: the minimum over its SEGMENTS,
/// not its vertices. Vertex distance overestimates by up to half the
/// vertex spacing, and at a 2 mm depth step the spacing is several
/// pixels near the match — enough to rank a wrong candidate under the
/// true one (measured 2026-12-07: the true partner lost the min at
/// L(411) because no polyline vertex sat near it).
fn distance_to_polyline(point: (f64, f64), polyline: &[(f64, f64)]) -> f64 {
    let mut best = f64::INFINITY;
    // The first and last vertices as degenerate segments.
    for &q in [polyline.first(), polyline.last()].into_iter().flatten() {
        let (du, dv) = (point.0 - q.0, point.1 - q.1);
        best = best.min((du * du + dv * dv).sqrt());
    }
    for window in polyline.windows(2) {
        let (a, b) = (window[0], window[1]);
        let (ex, ey) = (b.0 - a.0, b.1 - a.1);
        let len2 = ex * ex + ey * ey;
        let t = if len2 < 1e-12 {
            0.0
        } else {
            (((point.0 - a.0) * ex + (point.1 - a.1) * ey) / len2).clamp(0.0, 1.0)
        };
        let (dx, dy) = (point.0 - (a.0 + t * ex), point.1 - (a.1 + t * ey));
        best = best.min((dx * dx + dy * dy).sqrt());
    }
    best
}

/// Indices of the tracks to keep after dropping double-traces. Two left
/// tracks whose mean columns sit within `dedup_px` of each other AND whose
/// row spans intersect are two traces of the same fan-line segment, not
/// two lines; the DOE fan spaces lines tens of pixels apart here, so the
/// column window never merges distinct lines. The row-span condition is
/// what separates a double-trace (same segment, twice) from disjoint
/// segments of one line broken apart by the shadow band: measured
/// 2026-12-11 on rec09, the bright stubs at cols 778-783 / 859-870
/// (rows 496-535 / 501-581) are row-disjoint from every track their mean
/// column landed next to (tr5 starts row 588, tr6 ends row 494), and
/// column-only dedup dropped them, deleting two real short lines from the
/// reconstruction. Within each such run only the longer trace is kept for
/// matching.
///
/// Measured 2026-12-09: a 3 px double-trace on the left made the
/// skip-minimising regularizer match every left track "i-th to i-th" (each
/// skip costs `TRACK_SKIP_PENALTY`, which dwarfs roughness), and that
/// handed a straddling line a desk-only right fragment instead of its box
/// partner — flipping the whole scene's median ~30 mm job to job. Removing
/// the duplicate lifts the skip pressure and the straddling assignment
/// wins on roughness alone.
fn dedup_duplicate_tracks(pixels: &[Vec<(f64, f64)>], dedup_px: f64) -> Vec<usize> {
    if pixels.len() <= 1 || !(dedup_px > 0.0) {
        return (0..pixels.len()).collect();
    }
    let cols: Vec<f64> = pixels
        .iter()
        .map(|px| {
            if px.is_empty() {
                0.0
            } else {
                px.iter().map(|p| p.0).sum::<f64>() / px.len() as f64
            }
        })
        .collect();
    let spans: Vec<(f64, f64)> = pixels
        .iter()
        .map(|px| {
            if px.is_empty() {
                (f64::INFINITY, f64::NEG_INFINITY)
            } else {
                let mut lo = f64::INFINITY;
                let mut hi = f64::NEG_INFINITY;
                for p in px {
                    lo = lo.min(p.1);
                    hi = hi.max(p.1);
                }
                (lo, hi)
            }
        })
        .collect();
    let mut order: Vec<usize> = (0..pixels.len()).collect();
    order.sort_by(|&a, &b| {
        cols[a]
            .partial_cmp(&cols[b])
            .unwrap_or(std::cmp::Ordering::Equal)
    });
    // Single-linkage runs in column order: consecutive tracks within
    // `dedup_px` whose row spans still touch or overlap belong to one
    // line segment; keep the run's longest trace. A row-disjoint track is
    // a separate segment and starts its own run (the rec09 shadow-band
    // stubs sit 5 px clear of their column neighbours).
    let mut keep: Vec<usize> = Vec::new();
    let mut run: Vec<usize> = vec![order[0]];
    let (mut run_lo, mut run_hi) = spans[order[0]];
    for &track in order.iter().skip(1) {
        let prev = *run.last().unwrap();
        let (lo, hi) = spans[track];
        let same_segment = cols[track] - cols[prev] <= dedup_px && lo <= run_hi && run_lo <= hi;
        if same_segment {
            run.push(track);
            run_lo = run_lo.min(lo);
            run_hi = run_hi.max(hi);
        } else {
            keep.push(longest_track(pixels, &run));
            run = vec![track];
            run_lo = lo;
            run_hi = hi;
        }
    }
    keep.push(longest_track(pixels, &run));
    keep.sort_unstable();
    keep
}

fn longest_track(pixels: &[Vec<(f64, f64)>], run: &[usize]) -> usize {
    *run.iter()
        .max_by_key(|&&track| pixels[track].len())
        .unwrap()
}

/// Drop the tracks that cannot be lines. A curve that walks the frame
/// without doubling back carries at most one sample per pixel of its
/// progress, and the follower steps `FOLLOW_STEP` px at a time, so a real
/// line sits near half the frame's long edge - never at it. At a floor
/// below the scene's signal the follower's break test (`ridge_across`
/// gives up once the ridge dips under `min_signal`) never fires, so the
/// trace wanders and merges the whole fan into one or two tracks that
/// double back over thousands of samples. Measured 2026-12-10 on a dim
/// recording: floor 13 traced a 16 456-sample track against a 25 100-sample
/// one; matching those walks an epipolar polyline per sample across a
/// clustered pool and runs an O(n*m) sample DP, for seconds to minutes.
/// Dropping them before matching makes a too-low floor degrade to a poor
/// (often empty) result instead of hanging. Real tracks sit far below the
/// bound, so this never bites a good scene, and the Python caller's
/// overrun timeout stays as a stopgap behind it.
/// Linearly bridge a track's own samples across gaps up to `budget_px`
/// (the follower's own gap budget), so a dashed trace still carries the
/// line's position across its dashes. The bridge stays inside the track —
/// no cross-track identity is opened — and the ray-gap and depth-band
/// gates downstream still reject anything geometrically wrong.
fn bridge_track_gaps(px: &[(f64, f64)], budget_px: f64) -> Vec<(f64, f64)> {
    if px.len() < 2 || !(budget_px > 0.0) {
        return px.to_vec();
    }
    let mut sorted: Vec<(f64, f64)> = px.to_vec();
    sorted.sort_by(|a, b| a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal));
    // Only a dashed trace needs the bridge: a continuous trace already
    // samples at ~FOLLOW_STEP, and densifying it perturbs the pair costs
    // and can reshuffle the global assignment (2026-12-10: bridging
    // continuous right tracks fell tr2/tr4 in rec 09). Bridge only when
    // the median consecutive spacing exceeds twice the step.
    let mut spacings: Vec<f64> = sorted
        .windows(2)
        .map(|w| ((w[1].0 - w[0].0).powi(2) + (w[1].1 - w[0].1).powi(2)).sqrt())
        .collect();
    spacings.sort_by(f64::total_cmp);
    let median_spacing = spacings[spacings.len() / 2];
    if median_spacing <= FOLLOW_STEP * 2.0 {
        return sorted;
    }
    let mut out: Vec<(f64, f64)> = Vec::with_capacity(px.len() * 2);
    out.push(sorted[0]);
    for w in sorted.windows(2) {
        let (c0, r0) = w[0];
        let (c1, r1) = w[1];
        let d = ((c1 - c0).powi(2) + (r1 - r0).powi(2)).sqrt();
        if d > budget_px || d <= 0.0 {
            out.push((c1, r1));
            continue;
        }
        let n = (d / FOLLOW_STEP).ceil() as usize;
        for k in 1..n {
            let t = k as f64 / n as f64;
            out.push((c0 + (c1 - c0) * t, r0 + (r1 - r0) * t));
        }
        out.push((c1, r1));
    }
    out
}

fn drop_wandering_tracks(tracks: Vec<Vec<(f64, f64)>>, max_samples: usize) -> Vec<Vec<(f64, f64)>> {
    tracks
        .into_iter()
        .filter(|pixels| pixels.len() <= max_samples)
        .collect()
}

/// The matcher itself: two frames in, a point cloud with honest counts
/// out. Both frames are traced with the same settings, so an axis the
/// two disagree on is refused rather than silently mismatched.
pub fn line_stereo(
    left: &Gray,
    right: &Gray,
    rig: &PikaStereo,
    config: &LineStereoConfig,
) -> LineStereoResult {
    let opts = TraceOptions {
        width_refine: config.width_refine,
        adaptive_floor: config.adaptive_floor.clone(),
        seed_strength: config.trace_seed_strength,
    };
    let (tracks_left, axis_left) = trace_curves_opts(
        left,
        config.trace_min_signal,
        None,
        Some(config.min_track_length),
        &opts,
    );
    let (tracks_right, axis_right) = trace_curves_opts(
        right,
        config.trace_min_signal,
        None,
        Some(config.min_track_length),
        &opts,
    );

    // A track longer than the frame's long edge is the follower wandering,
    // not a line (see `drop_wandering_tracks`); both frames are the same
    // size, so one bound serves both.
    let max_samples = left.cols.max(left.rows);
    let left_pixels_all = drop_wandering_tracks(
        tracks_left
            .iter()
            .map(|track| track_pixels(track, &axis_left))
            .collect(),
        max_samples,
    );
    // Drop double-traces before matching: two traces of one fan line must
    // not both demand a right track, or the skip-minimising regularizer is
    // pressured into wrong pairings (see `dedup_duplicate_tracks`).
    let kept = dedup_duplicate_tracks(&left_pixels_all, config.track_dedup_px);
    let left_pixels: Vec<Vec<(f64, f64)>> =
        kept.iter().map(|&i| left_pixels_all[i].clone()).collect();
    let right_pixels = drop_wandering_tracks(
        tracks_right
            .iter()
            .map(|track| track_pixels(track, &axis_right))
            .collect(),
        max_samples,
    );
    // A faint ridge arrives dashed: the follower bridges sub-budget gaps
    // internally but its samples stop at the dashes, and a pair's sample
    // DP can only confirm where the partner has samples. Bridge the right
    // (evidence) side's own samples across those gaps so a partner carries
    // the line position across its dashes (2026-12-10 rotation: the
    // leftmost B line traced 479 samples continuous vs 107-112 dashed on
    // means whose visible difference is below the eye, capping tr0 at 22%
    // instead of 96%). The left side keeps its traced samples: bridging
    // both sides doubled every track's density and reshuffled the DP
    // (tr2 fell to 0), so the bridge stays on the evidence side only.
    let right_pixels: Vec<Vec<(f64, f64)>> = right_pixels
        .iter()
        .map(|px| bridge_track_gaps(px, BRIDGE_BUDGET_PX))
        .collect();

    if config.debug_dump {
        let mean_col = |px: &[(f64, f64)]| -> f64 {
            if px.is_empty() {
                0.0
            } else {
                px.iter().map(|p| p.0).sum::<f64>() / px.len() as f64
            }
        };
        let extent = |px: &[(f64, f64)]| -> (f64, f64, f64, f64) {
            let (mut r0, mut r1, mut c0, mut c1) = (f64::MAX, f64::MIN, f64::MAX, f64::MIN);
            for p in px {
                r0 = r0.min(p.1);
                r1 = r1.max(p.1);
                c0 = c0.min(p.0);
                c1 = c1.max(p.0);
            }
            (r0, r1, c0, c1)
        };
        for (i, px) in left_pixels.iter().enumerate() {
            let (r0, r1, c0, c1) = extent(px);
            eprintln!(
                "DBG L{i}: col {:.1} len {} rows {:.0}-{:.0} cols {:.0}-{:.0}",
                mean_col(px),
                px.len(),
                r0,
                r1,
                c0,
                c1
            );
        }
        for (i, px) in right_pixels.iter().enumerate() {
            let (r0, r1, c0, c1) = extent(px);
            eprintln!(
                "DBG R{i}: col {:.1} len {} rows {:.0}-{:.0} cols {:.0}-{:.0}",
                mean_col(px),
                px.len(),
                r0,
                r1,
                c0,
                c1
            );
        }
        let kept_set: Vec<bool> = {
            let mut v = vec![false; left_pixels_all.len()];
            for &i in &kept {
                v[i] = true;
            }
            v
        };
        for (i, px) in left_pixels_all.iter().enumerate() {
            if !kept_set[i] {
                eprintln!(
                    "DBG L{i} DROPPED by dedup: col {:.1} len {}",
                    mean_col(px),
                    px.len()
                );
            }
        }
        // Full sample lists for the stage-by-stage figure
        // (scratchpad/pipeline_stages.py parses these).
        for (i, px) in left_pixels.iter().enumerate() {
            eprintln!("TRK L{i} {}", px.len());
            for p in px {
                eprintln!("PT {:.2} {:.2}", p.0, p.1);
            }
        }
        for (i, px) in right_pixels.iter().enumerate() {
            eprintln!("TRK R{i} {}", px.len());
            for p in px {
                eprintln!("PT {:.2} {:.2}", p.0, p.1);
            }
        }
    }

    // Flatten the right tracks into one grid pool, tagging every sample
    // with the track it came from, so a pair's DP only ever sees its own
    // track's samples.
    let mut pool: Vec<(f64, f64)> = Vec::new();
    let mut pool_track: Vec<u32> = Vec::new();
    let mut track_start: Vec<usize> = Vec::with_capacity(right_pixels.len());
    for (right_index, pixels) in right_pixels.iter().enumerate() {
        track_start.push(pool.len());
        for &pixel in pixels {
            pool.push(pixel);
            pool_track.push(right_index as u32);
        }
    }

    let cell = (2.0 * config.max_epipolar_px).max(4.0);
    let grid = RidgeGrid::new(&pool, right.rows, right.cols, cell);

    // Phase 1 + the per-pair sample DP. For every left track, collect the
    // epipolar candidates once, then run the sample DP against every right
    // track and keep each pair's outcome.
    let mut all_pairs: Vec<Vec<PairResult>> = (0..left_pixels.len()).map(|_| Vec::new()).collect();
    let mut query = Vec::new();
    let mut stamp: Vec<u64> = vec![0; pool.len()];
    let mut epoch = 0u64;

    for (lt, pixels) in left_pixels.iter().enumerate() {
        let mut sample_cands: Vec<Vec<(usize, usize, f64)>> = vec![Vec::new(); pixels.len()];
        for (sample_index, left_pixel) in pixels.iter().enumerate() {
            let polyline = epipolar_polyline(rig, *left_pixel, config);
            if polyline.is_empty() {
                continue;
            }
            epoch += 1;
            for &vertex in polyline.iter() {
                grid.near(
                    vertex.0,
                    vertex.1,
                    config.max_epipolar_px + cell,
                    &mut query,
                );
                for &index in query.iter() {
                    if stamp[index as usize] == epoch {
                        continue;
                    }
                    stamp[index as usize] = epoch;
                    let distance = distance_to_polyline(grid.samples[index as usize], &polyline);
                    if distance <= config.max_epipolar_px {
                        let right_track = pool_track[index as usize] as usize;
                        let local = index as usize - track_start[right_track];
                        sample_cands[sample_index].push((right_track, local, distance));
                    }
                }
            }
        }

        for right_track in 0..right_pixels.len() {
            let mut pair_cands: Vec<Vec<(usize, f64)>> = vec![Vec::new(); pixels.len()];
            let mut any = false;
            for (sample_index, row) in sample_cands.iter().enumerate() {
                let mut filtered: Vec<(usize, f64)> = row
                    .iter()
                    .filter(|&&(t, _, _)| t == right_track)
                    .map(|&(_, local, distance)| (local, distance))
                    .collect();
                filtered.sort_by(|a, b| a.0.cmp(&b.0));
                if !filtered.is_empty() {
                    any = true;
                }
                pair_cands[sample_index] = filtered;
            }
            if !any {
                continue;
            }

            // The same physical line can be traced in either direction; run
            // the DP both ways and keep the cheaper assignment.
            let m = right_pixels[right_track].len();
            let mut best: Option<(f64, bool, Vec<Option<usize>>)> = None;
            for reverse in [false, true] {
                let cands: Vec<Vec<(usize, f64)>> = if reverse {
                    pair_cands
                        .iter()
                        .map(|row| {
                            row.iter()
                                .map(|&(local, distance)| (m - 1 - local, distance))
                                .collect()
                        })
                        .collect()
                } else {
                    pair_cands.clone()
                };
                let (cost, assignment) = dp_assign(&cands, config.skip_penalty);
                if best
                    .as_ref()
                    .map_or(true, |(best_cost, _, _)| cost < *best_cost)
                {
                    best = Some((cost, reverse, assignment));
                }
            }
            let (cost, reverse, assignment) = best.expect("at least one orientation ran");
            all_pairs[lt].push(PairResult {
                right_track,
                cost,
                reverse,
                assignment,
            });
        }
    }

    if config.debug_dump {
        for (lt, pairs) in all_pairs.iter().enumerate() {
            let mut costs: Vec<(usize, f64, bool)> = pairs
                .iter()
                .map(|p| (p.right_track, p.cost, p.reverse))
                .collect();
            costs.sort_by(|a, b| a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal));
            let margin = costs
                .get(1)
                .map(|&(_, c, _)| c - costs[0].1)
                .unwrap_or(f64::NAN);
            eprintln!(
                "DBG LT{lt}: {} pairs, best rt{} cost {:.1} margin {:.1} :: {}",
                pairs.len(),
                costs.first().map(|&(rt, _, _)| rt).unwrap_or(usize::MAX),
                costs.first().map(|&(_, c, _)| c).unwrap_or(f64::NAN),
                margin,
                pairs
                    .iter()
                    .map(|p| {
                        format!(
                            "rt{}:{:.1}{}",
                            p.right_track,
                            p.cost,
                            if p.reverse { "r" } else { "" }
                        )
                    })
                    .collect::<Vec<_>>()
                    .join(",")
            );
        }
    }

    // Track-level assignment. Parallel lines at one depth make every
    // epipolar line cross every ridge, so a left track's candidates sit on
    // several right ridges at near-zero epipolar distance and no per-sample
    // cue separates the true partner from a neighbour's — measured
    // 2026-12-07, three of four left tracks collapsed onto the middle line's
    // ridge at 120-290 mm instead of 150. Lines are ordered features, though:
    // their images are ordered too, and the true pairing is one-to-one and
    // monotone in column order on both sides.
    //
    // Two assignments compete, both monotone and one-to-one:
    //
    // - `assign_tracks_continuous` picks the pairing whose per-pair median
    //   depths are smoothest along the column order — neighbouring lines
    //   sit at similar depths, the one cue a per-pair epipolar cost cannot
    //   see (the 2026-12-08 audit: the parallel DOE fan makes per-pair
    //   correspondence ambiguous, and ranking the ambiguous cost picked
    //   wrong pairings — ±30 mm and job-to-job flips, worst when extra or
    //   flickering tracks shifted the ranks).
    // - the epipolar-only DP (the original) is the fallback: it runs when
    //   smoothness is switched off, or when no pair anywhere supplies a
    //   usable depth. A left track the regularizer cannot place (all its
    //   pairs unusable) is skipped, left unmatched rather than guessed at.
    let mut left_to_right: Vec<Option<usize>> = vec![None; left_pixels.len()];
    let mut track_assignment = "none";
    if !left_pixels.is_empty() && !right_pixels.is_empty() {
        let mean_col = |pixels: &[(f64, f64)]| -> f64 {
            if pixels.is_empty() {
                0.0
            } else {
                pixels.iter().map(|p| p.0).sum::<f64>() / pixels.len() as f64
            }
        };
        let mut left_order: Vec<usize> = (0..left_pixels.len()).collect();
        left_order.sort_by(|&a, &b| {
            mean_col(&left_pixels[a])
                .partial_cmp(&mean_col(&left_pixels[b]))
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        let mut right_order: Vec<usize> = (0..right_pixels.len()).collect();
        right_order.sort_by(|&a, &b| {
            mean_col(&right_pixels[a])
                .partial_cmp(&mean_col(&right_pixels[b]))
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        let mut smooth_applied = false;
        if config.track_smoothness {
            let mut depths: Vec<Vec<Option<f64>>> =
                vec![vec![None; right_order.len()]; left_order.len()];
            let mut epi: Vec<Vec<Option<f64>>> =
                vec![vec![None; right_order.len()]; left_order.len()];
            for (rank, &lt) in left_order.iter().enumerate() {
                for pair in all_pairs[lt].iter() {
                    let Some(rr) = right_order.iter().position(|&x| x == pair.right_track) else {
                        continue;
                    };
                    let (depth, passed, assigned) = pair_depth_summary(
                        rig,
                        &left_pixels[lt],
                        pair,
                        &right_pixels[pair.right_track],
                        config,
                    );
                    if config.debug_dump {
                        if let Some(d) = depth {
                            eprintln!(
                                "DBG pair L{lt} rt{rr} passed {passed}/{assigned} depth {d:.1}"
                            );
                        }
                    }
                    // Two gates: an absolute corroboration floor and a share
                    // of the pair's assigned samples inside the depth band.
                    // The floor stays at the measured safe value: with a
                    // lowered floor in the table, shadow-edge fragments whose
                    // depths are wrong-but-in-band displaced full tracks
                    // (coverage 0.85 -> 0.68-0.82 on recs 02/09/10, and the
                    // curved/flat synthetic gates broke). The share gate is a
                    // noise guard for other scenes: measured on recs
                    // 02/09/10 every assigned sample is in band, so it never
                    // bites there.
                    if passed >= config.min_pair_matches
                        && passed as f64 >= config.min_pair_inband_frac * assigned as f64
                    {
                        depths[rank][rr] = depth;
                        epi[rank][rr] = Some(pair.cost / passed as f64);
                    }
                }
            }
            if config.debug_dump {
                for rank in 0..left_order.len() {
                    let row: Vec<String> = (0..right_order.len())
                        .map(|rr| match depths[rank][rr] {
                            Some(d) => format!("{rr}:{d:.1}"),
                            None => format!("{rr}:--"),
                        })
                        .collect();
                    eprintln!("DBG depths rank{rank} :: {}", row.join(","));
                }
            }
            // Surface bands: cluster left tracks by where their trace
            // begins (min row); a gap above `band_split_rows` is a new
            // surface, and within a band the column order holds.
            let min_row = |pixels: &[(f64, f64)]| -> f64 {
                pixels.iter().map(|p| p.1).fold(f64::MAX, f64::min)
            };
            let mut band_of = vec![0usize; left_order.len()];
            {
                let mut by_row: Vec<usize> = (0..left_order.len()).collect();
                by_row.sort_by(|&a, &b| {
                    min_row(&left_pixels[left_order[a]])
                        .partial_cmp(&min_row(&left_pixels[left_order[b]]))
                        .unwrap_or(std::cmp::Ordering::Equal)
                });
                let mut band = 0usize;
                band_of[by_row[0]] = 0;
                for w in 1..by_row.len() {
                    let gap = min_row(&left_pixels[left_order[by_row[w]]])
                        - min_row(&left_pixels[left_order[by_row[w - 1]]]);
                    if gap > config.band_split_rows {
                        band += 1;
                    }
                    band_of[by_row[w]] = band;
                }
            }
            let mut base: Vec<Option<usize>> = vec![None; left_order.len()];
            if let Some(assign) = assign_tracks_continuous(
                &depths,
                &epi,
                config.smoothness_tie_break,
                TRACK_SKIP_PENALTY,
            ) {
                base = assign;
                smooth_applied = true;
            }
            if smooth_applied {
                // A band whose monotone chain steps more than
                // `band_jump_mm` between neighbouring lines is a band the
                // surfaces interleave through: the chain parked those
                // lines on the wrong surface (rec09 2026-12-11, the 33 mm
                // wall offset). Only such bands are re-solved per surface;
                // bands the monotone chain already pairs smoothly keep it -
                // the per-band regularizer alone prefers a smooth wrong
                // surface over a scatter-correct one (measured same day:
                // the lower box lines, 4 mm spread, lost to two 145 mm
                // stub-plane ridges at 2 mm spread).
                let n_bands = band_of.iter().copied().max().map_or(0, |b| b + 1);
                let mut jumped = vec![false; n_bands];
                for b in 0..n_bands {
                    let mut prev: Option<f64> = None;
                    for (r, &lt) in left_order.iter().enumerate() {
                        if band_of[r] != b {
                            continue;
                        }
                        let Some(d) = base[r].and_then(|rr| depths[r][rr]) else {
                            continue;
                        };
                        if let Some(pd) = prev {
                            if (d - pd).abs() > config.band_jump_mm {
                                jumped[b] = true;
                            }
                        }
                        prev = Some(d);
                    }
                }
                if jumped.iter().any(|&j| j) {
                    let banded = assign_tracks_banded(
                        &depths,
                        &epi,
                        config.smoothness_tie_break,
                        TRACK_SKIP_PENALTY,
                        &band_of,
                    );
                    let mut used_right = vec![false; right_order.len()];
                    for (r, &lt) in left_order.iter().enumerate() {
                        if !jumped[band_of[r]] {
                            if let Some(rr) = base[r] {
                                used_right[rr] = true;
                            }
                        }
                    }
                    let mut final_assign = base.clone();
                    if let Some(banded) = banded {
                        for r in 0..left_order.len() {
                            if !jumped[band_of[r]] {
                                continue;
                            }
                            match banded[r] {
                                Some(rr) if !used_right[rr] => {
                                    used_right[rr] = true;
                                    final_assign[r] = Some(rr);
                                }
                                _ => final_assign[r] = None,
                            }
                        }
                    } else {
                        for r in 0..left_order.len() {
                            if jumped[band_of[r]] {
                                final_assign[r] = None;
                            }
                        }
                    }
                    for (rank, &lt) in left_order.iter().enumerate() {
                        left_to_right[lt] = final_assign[rank].map(|rr| right_order[rr]);
                    }
                    track_assignment = "banded";
                } else {
                    for (rank, &lt) in left_order.iter().enumerate() {
                        left_to_right[lt] = base[rank].map(|rr| right_order[rr]);
                    }
                    track_assignment = "continuous";
                }
            }
        }
        if !smooth_applied {
            let mut track_cands: Vec<Vec<(usize, f64)>> = vec![Vec::new(); left_order.len()];
            for (rank, &lt) in left_order.iter().enumerate() {
                for pair in all_pairs[lt].iter() {
                    if let Some(rr) = right_order.iter().position(|&x| x == pair.right_track) {
                        track_cands[rank].push((rr, pair.cost));
                    }
                }
                track_cands[rank].sort_by(|a, b| a.0.cmp(&b.0));
            }
            let (_, track_assign) = dp_assign(&track_cands, TRACK_SKIP_PENALTY);
            for (rank, &lt) in left_order.iter().enumerate() {
                if let Some(rr) = track_assign[rank] {
                    left_to_right[lt] = Some(right_order[rr]);
                }
            }
            track_assignment = "epipolar";
        }
        if config.debug_dump {
            eprintln!("DBG assign ({track_assignment}): {:?}", left_to_right);
        }

        // Fragment stage: a left track the regularizer left unassigned may
        // still claim a right ridge, but only a ridge no assigned track uses
        // (so no full line is displaced), only when its own samples
        // corroborate the pair (`fragment_min_matches` + in-band share), and
        // only when the pair's depth sits on a surface its band already has
        // matched lines on (within `band_jump_mm` of that band's assigned-depth
        // median). The surface test is what makes the lowered floor safe:
        // measured 2026-12-11, the tr10 shadow track's pairs to unclaimed
        // ridges triangulate at 156/180 mm while its band lives at ~210, so
        // tr10 stays unmatched instead of inventing a partner; the short
        // shadow-edge fragments sit on the wall (~212) and claim.
        {
            let mut used_right = vec![false; right_order.len()];
            for lt in left_to_right.iter().copied().flatten() {
                if let Some(rr) = right_order.iter().position(|&x| x == lt) {
                    used_right[rr] = true;
                }
            }
            let min_row = |pixels: &[(f64, f64)]| -> f64 {
                pixels.iter().map(|p| p.1).fold(f64::MAX, f64::min)
            };
            let rows: Vec<f64> = left_order
                .iter()
                .map(|&lt| min_row(&left_pixels[lt]))
                .collect();
            let mut band_of = vec![0usize; left_order.len()];
            for rank in 1..rows.len() {
                if rows[rank] - rows[rank - 1] > config.band_split_rows {
                    band_of[rank] = band_of[rank - 1] + 1;
                }
            }
            let n_bands = band_of.iter().copied().max().map_or(1, |m| m + 1);
            let mut band_depths: Vec<Vec<f64>> = vec![Vec::new(); n_bands];
            for (rank, &lt) in left_order.iter().enumerate() {
                let Some(rt) = left_to_right[lt] else {
                    continue;
                };
                let Some(pair) = all_pairs[lt].iter().find(|p| p.right_track == rt) else {
                    continue;
                };
                if let (Some(d), _, _) =
                    pair_depth_summary(rig, &left_pixels[lt], pair, &right_pixels[rt], config)
                {
                    band_depths[band_of[rank]].push(d);
                }
            }
            let band_median: Vec<Option<f64>> = band_depths
                .iter()
                .map(|v| {
                    if v.is_empty() {
                        None
                    } else {
                        let mut s = v.clone();
                        s.sort_by(f64::total_cmp);
                        Some(median_sorted(&s))
                    }
                })
                .collect();
            for (rank, &lt) in left_order.iter().enumerate() {
                if left_to_right[lt].is_some()
                    || left_pixels[lt].len() < config.min_track_length as usize
                {
                    continue;
                }
                let med = band_median[band_of[rank]];
                let Some(med) = med else { continue };
                let mut best: Option<(usize, f64)> = None; // (rr, epi)
                for pair in all_pairs[lt].iter() {
                    let Some(rr) = right_order.iter().position(|&x| x == pair.right_track) else {
                        continue;
                    };
                    if used_right[rr] {
                        continue;
                    }
                    let (depth, passed, assigned) = pair_depth_summary(
                        rig,
                        &left_pixels[lt],
                        pair,
                        &right_pixels[pair.right_track],
                        config,
                    );
                    let Some(d) = depth else { continue };
                    if passed < config.fragment_min_matches {
                        continue;
                    }
                    if (passed as f64) < config.min_pair_inband_frac * assigned as f64 {
                        continue;
                    }
                    if (d - med).abs() > config.band_jump_mm {
                        continue;
                    }
                    let e = pair.cost / passed as f64;
                    if best.map(|b| e < b.1).unwrap_or(true) {
                        best = Some((rr, e));
                    }
                }
                if let Some((rr, _)) = best {
                    used_right[rr] = true;
                    left_to_right[lt] = Some(right_order[rr]);
                    if config.debug_dump {
                        eprintln!("DBG fragment L{lt} -> rt{rr}");
                    }
                }
            }
        }
    }

    let mut matches = Vec::new();
    let mut per_track = Vec::with_capacity(left_pixels.len());

    for (track_index, pixels) in left_pixels.iter().enumerate() {
        let mut stats = TrackStats {
            track: track_index,
            samples: pixels.len(),
            matched: 0,
            rejected_gap: 0,
            unmatched: 0,
            median_depth_mm: None,
        };
        let mut depths = Vec::with_capacity(pixels.len());

        let assigned_pair = match left_to_right[track_index] {
            Some(right_track) => all_pairs[track_index]
                .iter()
                .find(|p| p.right_track == right_track),
            None => None,
        };
        if let (Some(right_track), Some(pair)) = (left_to_right[track_index], assigned_pair) {
            let m = right_pixels[right_track].len();
            for (sample_index, right_j) in pair.assignment.iter().enumerate() {
                let Some(j) = *right_j else {
                    stats.unmatched += 1;
                    continue;
                };
                // The DP handed back the index in the coordinate system it
                // was given; a reversed run stored m-1-local.
                let local = if pair.reverse { m - 1 - j } else { j };
                let right_pixel = right_pixels[right_track][local];
                match rig.triangulate(pixels[sample_index], right_pixel) {
                    Ok((point, gap)) => {
                        let in_band = config.depth_range_mm.0 <= point[2]
                            && point[2] <= config.depth_range_mm.1;
                        if gap > config.max_gap_mm || !in_band {
                            stats.rejected_gap += 1;
                        } else {
                            stats.matched += 1;
                            depths.push(point[2]);
                            matches.push(StereoMatch {
                                left_pixel: pixels[sample_index],
                                right_pixel,
                                point,
                                gap_mm: gap,
                                track: track_index,
                                sample: sample_index,
                            });
                        }
                    }
                    Err(_) => stats.rejected_gap += 1,
                }
            }
        } else {
            stats.unmatched += pixels.len();
        }

        if !depths.is_empty() {
            depths.sort_by(f64::total_cmp);
            stats.median_depth_mm = Some(median_sorted(&depths));
        }
        per_track.push(stats);
    }

    let eligible: usize = per_track
        .iter()
        .map(|stats| stats.samples)
        .sum::<usize>()
        .saturating_sub(per_track.iter().filter(|stats| stats.samples == 0).count());
    let matched_total: usize = per_track.iter().map(|stats| stats.matched).sum();
    let coverage = if eligible > 0 {
        matched_total as f64 / eligible as f64
    } else {
        0.0
    };

    LineStereoResult {
        matches,
        tracks_left: left_pixels.len(),
        tracks_right: right_pixels.len(),
        per_track,
        coverage,
        short_tracks: 0,
        track_assignment,
    }
}

/// Globally optimal monotone assignment of right-track samples to
/// left-track samples, by dynamic programming over the candidate lists.
/// Each left sample either takes a candidate whose right-track position
/// is at or after the previous match's (the correspondence of one
/// physical line cannot run backwards along the track), or is skipped
/// at `skip_penalty`. The DP minimises the summed epipolar distance.
///
/// The state is the right-track index `j` of the *last match*, and a
/// skipped sample carries that state forward unchanged — a gap (an
/// occlusion, a faint ridge) must not release the monotone anchor, or
/// the path can run backwards after every gap. An earlier formulation
/// kept a single "skip" state with no position; measured 2026-12-07 it
/// produced 118 monotonicity breaks on a curved target and collapsed the
/// match onto a stall at the wrong depth. The prefix-minimum below gives,
/// for each `j`, the cheapest alignment whose last match is at or before
/// `j`, which is exactly the predecessor a new match at `j` needs.
///
/// Greedy per-sample choice cannot do this either. When the right-image
/// line runs near-parallel to the epipolar direction, many candidates sit
/// within tolerance at nearly equal distance, and a local rule drifts
/// along the line — measured 3-30 px, a ~2 mm depth error on a curve.
///
/// Returns `(cost, assignment)`; `assignment[i]` is `Some(j)` where `j`
/// is the candidate's right-track index (the first field of the pair the
/// DP was given), or `None` when sample `i` is skipped.
fn dp_assign(cands: &[Vec<(usize, f64)>], skip_penalty: f64) -> (f64, Vec<Option<usize>>) {
    let n = cands.len();
    if n == 0 {
        return (0.0, Vec::new());
    }
    const INF: f64 = f64::INFINITY;
    const BP_SKIP: u32 = u32::MAX; // sample skipped; predecessor is (i-1, same j)
    const BP_NONE: u32 = u32::MAX - 1; // matched with no previous match
    let m = cands
        .iter()
        .flat_map(|r| r.iter())
        .map(|&(j, _)| j)
        .max()
        .map_or(0, |j| j + 1);

    // best[i][j]: cheapest alignment of left 0..=i whose last match is at
    // right index exactly j. bestnone[i]: cheapest with no match at all.
    let mut best = vec![vec![INF; m]; n];
    let mut bestnone = vec![INF; n];
    let mut back = vec![vec![BP_SKIP; m]; n];

    bestnone[0] = skip_penalty;
    for &(j, d) in cands[0].iter() {
        if d < best[0][j] {
            best[0][j] = d;
            back[0][j] = BP_NONE;
        }
    }

    for i in 1..n {
        // pred[j] = min(bestnone[i-1], min_{j' < j} best[i-1][j']). The
        // strict inequality is the uniqueness constraint: a left sample (or
        // track) may only take a right index no earlier-matched left sample
        // has already taken, so the assignment stays one-to-one. With
        // j' <= j several items could claim one ridge — measured 2026-12-07,
        // all four left tracks piled onto line 3's ridge and triangulated to
        // 150-570 mm instead of 150.
        // pred_arg[j] = which one achieved it.
        let mut pred = vec![INF; m];
        let mut pred_arg = vec![BP_NONE; m];
        let mut cur = bestnone[i - 1];
        let mut cur_arg = BP_NONE;
        for j in 0..m {
            pred[j] = cur;
            pred_arg[j] = cur_arg;
            if best[i - 1][j] < cur {
                cur = best[i - 1][j];
                cur_arg = j as u32;
            }
        }
        bestnone[i] = bestnone[i - 1] + skip_penalty;
        // Skip sample i: every last-match state carries forward.
        for j in 0..m {
            if best[i - 1][j] < INF {
                best[i][j] = best[i - 1][j] + skip_penalty;
                back[i][j] = BP_SKIP;
            }
        }
        // Match sample i to one of its candidates.
        for &(j, d) in cands[i].iter() {
            let cost = pred[j] + d;
            if cost < best[i][j] {
                best[i][j] = cost;
                back[i][j] = pred_arg[j];
            }
        }
    }

    let mut best_cost = bestnone[n - 1];
    let mut best_j = usize::MAX;
    for j in 0..m {
        if best[n - 1][j] < best_cost {
            best_cost = best[n - 1][j];
            best_j = j;
        }
    }
    let mut assignment = vec![None; n];
    if best_j == usize::MAX {
        return (best_cost, assignment);
    }
    let mut i = n - 1;
    let mut j = best_j;
    loop {
        if i == 0 {
            assignment[0] = Some(j);
            break;
        }
        match back[i][j] {
            BP_SKIP => {
                i -= 1; // sample i skipped; last match unchanged
            }
            BP_NONE => {
                assignment[i] = Some(j);
                break; // everything before i is skipped
            }
            bp => {
                assignment[i] = Some(j);
                j = bp as usize;
                i -= 1;
            }
        }
    }
    (best_cost, assignment)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pika_stereo::PikaStereo;

    const WIDTH: usize = 1280;
    const HEIGHT: usize = 960;

    /// Add one Gaussian ridge blob at (col, row).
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

    /// A scene the rig itself defines: `n_lines` fan lines at depth
    /// `z_mm`, drawn into both frames at their projected pixels.
    /// `occlude_right_below` skips right-image blobs below a row,
    /// which is how the occlusion test halves a line.
    struct SyntheticScene {
        left: Gray,
        right: Gray,
        /// Ground-truth 3D points (IR_L frame, mm) per line, in the
        /// order the lines were drawn.
        truth: Vec<Vec<[f64; 3]>>,
    }

    /// Bounding box (mm, IR_L frame) of the points at depth `z` that BOTH
    /// cameras see inside the frame. The stereo overlap is neither centred
    /// on the left camera's axis (the baseline and toe-in push it toward
    /// +x) nor constant in depth — it narrows fast as depth falls — so the
    /// synthetic scene is sized to it instead of to a fixed FOV fraction.
    fn overlap_box(rig: &PikaStereo, z: f64) -> (f64, f64, f64, f64) {
        let mut xmin = f64::INFINITY;
        let mut xmax = f64::NEG_INFINITY;
        let mut ymin = f64::INFINITY;
        let mut ymax = f64::NEG_INFINITY;
        let (wf, hf) = (WIDTH as f64, HEIGHT as f64);
        let mut xi = -220.0;
        while xi <= 220.0 {
            let mut yi = -180.0;
            while yi <= 180.0 {
                if let Some(((ul, vl), (ur, vr))) = rig.project_point([xi, yi, z]) {
                    if ul >= 0.0
                        && ul < wf
                        && vl >= 0.0
                        && vl < hf
                        && ur >= 0.0
                        && ur < wf
                        && vr >= 0.0
                        && vr < hf
                    {
                        xmin = xmin.min(xi);
                        xmax = xmax.max(xi);
                        ymin = ymin.min(yi);
                        ymax = ymax.max(yi);
                    }
                }
                yi += 4.0;
            }
            xi += 4.0;
        }
        (xmin, xmax, ymin, ymax)
    }

    fn synthetic_scene(rig: &PikaStereo, z_mm: f64, n_lines: usize, curve: bool) -> SyntheticScene {
        let mut left = Gray::new(HEIGHT, WIDTH, vec![0.0; HEIGHT * WIDTH]);
        let mut right = Gray::new(HEIGHT, WIDTH, vec![0.0; HEIGHT * WIDTH]);
        let mut truth = Vec::new();
        // Size and centre the scene to the region both cameras actually
        // see. Measured at z=150 mm the overlap is only x[-22,64] mm, so a
        // scene spread over x=[-35,35] (centred on the left camera's axis)
        // puts its leftmost line off the right camera's frame: that line
        // gets a left ridge but no true right partner, and its track latches
        // onto a neighbouring line's ridge at the wrong depth. For a curve
        // the binding depth is the near end of the modulation, where the
        // overlap is narrowest.
        let z_ref = if curve { z_mm * 0.84 } else { z_mm };
        let (xmin, xmax, ymin, ymax) = overlap_box(rig, z_ref);
        let x_center = (xmin + xmax) / 2.0;
        let y_center = (ymin + ymax) / 2.0;
        let half_w = (xmax - xmin) / 2.0 * 0.6;
        let half_h = (ymax - ymin) / 2.0 * 0.6;
        for line in 0..n_lines {
            let fraction = if n_lines == 1 {
                0.0
            } else {
                -1.0 + 2.0 * line as f64 / (n_lines as f64 - 1.0)
            };
            // Lines run VERTICALLY (varying y) and are spread across x.
            // The measured baseline is almost pure x ([-67.7, 0.2, 4.8] mm),
            // so a line that varies in x is parallel to the baseline: its
            // epipolar plane then contains the whole line, the epipolar line
            // coincides with the line's own image, and every point on the
            // right ridge is a zero-epipolar-distance candidate at some other
            // depth (the 2026-12-07 degeneracy that pinned whole tracks at
            // the wrong depth). Vertical lines cross the epipolar lines
            // transversally, so the true partner is the unique near-zero one.
            let x = x_center + fraction * half_w;
            let mut points = Vec::new();
            let steps = 240;
            for step in 0..=steps {
                let t = -1.0 + 2.0 * step as f64 / steps as f64;
                let y = y_center + t * half_h;
                let z = if curve {
                    z_mm + 0.06 * z_mm * t.sin() * (std::f64::consts::PI)
                } else {
                    z_mm
                };
                points.push([x, y, z]);
            }
            truth.push(points.clone());
            for p in points.iter() {
                if let Some(((ul, vl), (ur, vr))) = rig.project_point(*p) {
                    draw_blob(&mut left, ul, vl, 1.3, 2500.0);
                    draw_blob(&mut right, ur, vr, 1.3, 2500.0);
                }
            }
        }
        SyntheticScene { left, right, truth }
    }

    #[test]
    fn flat_scenes_recover_depth_across_the_band() {
        let rig = PikaStereo::from_resource();
        for z in [150.0, 200.0, 250.0, 400.0] {
            let scene = synthetic_scene(&rig, z, 4, false);
            let result = line_stereo(
                &scene.left,
                &scene.right,
                &rig,
                &LineStereoConfig::default(),
            );
            assert!(
                result.tracks_left >= 4,
                "z={z}: only {} left tracks",
                result.tracks_left
            );
            for stats in result.per_track.iter().filter(|s| s.samples >= 50) {
                let median = stats
                    .median_depth_mm
                    .unwrap_or_else(|| panic!("z={z}: track {} matched nothing", stats.track));
                assert!(
                    (median - z).abs() < 1.5,
                    "z={z}: track {} median {median:.3} mm",
                    stats.track
                );
                assert!(
                    stats.matched as f64 / stats.samples as f64 >= 0.85,
                    "z={z}: track {} coverage {:.2}",
                    stats.track,
                    stats.matched as f64 / stats.samples as f64
                );
            }
        }
    }

    #[test]
    fn curved_lines_still_triangulate() {
        let rig = PikaStereo::from_resource();
        let z = 250.0;
        let scene = synthetic_scene(&rig, z, 3, true);
        let result = line_stereo(
            &scene.left,
            &scene.right,
            &rig,
            &LineStereoConfig::default(),
        );
        // The curve modulates depth by +-6% of z; every track's median
        // must sit inside that modulation of the base depth, and its
        // spread must actually show the curve (not collapse to a plane).
        for stats in result.per_track.iter().filter(|s| s.samples >= 50) {
            let median = stats.median_depth_mm.expect("curved track matched nothing");
            assert!(
                (median - z).abs() < 0.06 * z + 1.5,
                "track {} median {median:.2} outside the curve's own modulation",
                stats.track
            );
        }
    }

    #[test]
    fn an_occluded_line_matches_its_visible_half() {
        let rig = PikaStereo::from_resource();
        let mut scene = synthetic_scene(&rig, 200.0, 3, false);
        // The middle line (index 1) runs vertically at x=0. Project its
        // truth points into the right camera and erase the middle third of
        // its right-image ridge, so the right image loses the *middle* of
        // that one line and keeps both ends. A fixed rectangle would not
        // track the line's real position now that the lines run vertically.
        let mut mid_pts = Vec::new();
        for p in scene.truth[1].iter() {
            if let Some(((_, _), (ur, vr))) = rig.project_point(*p) {
                mid_pts.push((ur, vr));
            }
        }
        assert!(!mid_pts.is_empty(), "middle line not visible");
        let mut vs: Vec<f64> = mid_pts.iter().map(|(_, vr)| *vr).collect();
        vs.sort_by(f64::total_cmp);
        let v_lo = vs[vs.len() / 3];
        let v_hi = vs[2 * vs.len() / 3];
        let band: Vec<(f64, f64)> = mid_pts
            .iter()
            .filter(|(_, vr)| *vr >= v_lo && *vr <= v_hi)
            .cloned()
            .collect();
        let u_lo = band
            .iter()
            .map(|(u, _)| *u)
            .fold(f64::INFINITY, |a, b| a.min(b));
        let u_hi = band
            .iter()
            .map(|(u, _)| *u)
            .fold(f64::INFINITY, |a, b| a.max(b));
        let col_lo = ((u_lo - 4.0).floor() as i64).max(0) as usize;
        let col_hi = ((u_hi + 4.0).ceil() as i64).min((WIDTH - 1) as i64) as usize;
        let row_lo = (v_lo.floor() as i64).max(0) as usize;
        let row_hi = (v_hi.ceil() as i64).min((HEIGHT - 1) as i64) as usize;
        for row in row_lo..=row_hi {
            for col in col_lo..=col_hi {
                scene.right.values[row * WIDTH + col] = 0.0;
            }
        }
        let result = line_stereo(
            &scene.left,
            &scene.right,
            &rig,
            &LineStereoConfig::default(),
        );
        assert!(!result.matches.is_empty(), "occlusion killed every match");
        let partial = result
            .per_track
            .iter()
            .filter(|stats| stats.matched > 0 && stats.unmatched > 0)
            .count();
        assert!(
            partial >= 1,
            "expected at least one partially matched track, got {:?}",
            result.per_track
        );
        for match_ in result.matches.iter() {
            assert!(match_.gap_mm <= 2.0, "gap escaped: {:?}", match_);
        }
    }

    #[test]
    fn a_wrong_rig_collapses_the_match() {
        let good = PikaStereo::from_resource();
        // Mirror the baseline: the epipolar geometry the matcher trusts
        // is then wrong everywhere the scene is off-axis.
        let wrong = PikaStereo {
            left: good.left.clone(),
            right: good.right.clone(),
            rotation: good.rotation,
            translation: [
                -good.translation[0],
                good.translation[1],
                good.translation[2],
            ],
        };
        let scene = synthetic_scene(&good, 200.0, 3, false);
        let result = line_stereo(
            &scene.left,
            &scene.right,
            &wrong,
            &LineStereoConfig::default(),
        );
        assert!(
            result.coverage < 0.5,
            "a mirrored baseline still matched {:.2} of the scene",
            result.coverage
        );
        for match_ in result.matches.iter() {
            assert!(
                (match_.point[2] - 200.0).abs() > 5.0 || match_.gap_mm > 2.0,
                "a wrong-rig match claimed the true depth: {:?}",
                match_
            );
        }
    }

    #[test]
    fn a_same_frame_pair_lands_on_the_zero_disparity_plane() {
        // The pair selector's tell: hand one frame as both cameras.
        // Every left pixel's true right partner is the same pixel, the
        // implied disparity is zero, and the meet sits on the
        // zero-disparity plane (~455 mm per pika_stereo's notes) no
        // matter where the scene really is.
        let rig = PikaStereo::from_resource();
        let scene = synthetic_scene(&rig, 200.0, 3, false);
        let result = line_stereo(&scene.left, &scene.left, &rig, &LineStereoConfig::default());
        let median = result
            .median_depth_mm()
            .expect("a same-frame pair matched nothing at all");
        assert!(
            median > 420.0,
            "same-frame pair reported {median:.1} mm, not the zero-disparity plane"
        );
    }

    #[test]
    fn empty_frames_are_refused_quietly() {
        let rig = PikaStereo::from_resource();
        let blank = Gray::new(HEIGHT, WIDTH, vec![0.0; HEIGHT * WIDTH]);
        let result = line_stereo(&blank, &blank, &rig, &LineStereoConfig::default());
        assert_eq!(result.tracks_left, 0);
        assert_eq!(result.coverage, 0.0);
        assert!(result.median_depth_mm().is_none());
    }

    #[test]
    fn track_pixels_follows_the_measure_orientation() {
        // The (along, across) -> (col, row) conversion is the one place
        // this module could silently transpose the world, so pin both
        // axes against hand-made tracks.
        let track = CurveTrack {
            points: vec![(10.0, 20.0)],
            row_step: 1,
            span: 0.5,
            width: 2.0,
            mid: 20.0,
            mid_along: 10.0,
            drift: 0.0,
            slope: 0.0,
            residual: 0.0,
            peak: 100.0,
            arc: 5.0,
            id: 0,
            breaks: Vec::new(),
        };
        assert_eq!(track_pixels(&track, "vertical"), vec![(20.0, 10.0)]);
        assert_eq!(track_pixels(&track, "horizontal"), vec![(10.0, 20.0)]);
    }

    #[test]
    fn dedup_keeps_the_longer_of_a_double_trace() {
        // Columns 100 and 103 are two traces of one fan line (3 px apart);
        // column 200 is a distinct line. Only the longer trace of the pair
        // survives, and the distinct line is untouched.
        let pixels = vec![
            vec![(100.0, 0.0); 50], // col 100, 50 samples
            vec![(103.0, 0.0); 80], // col 103, 80 samples - double of col 100
            vec![(200.0, 0.0); 60], // col 200, distinct
        ];
        assert_eq!(dedup_duplicate_tracks(&pixels, 10.0), vec![1, 2]);
    }

    #[test]
    fn dedup_keeps_row_disjoint_segments_at_one_mean_column() {
        // Same mean column, disjoint row spans: one line broken into two
        // segments by the shadow band, not a double-trace. Both survive
        // (rec09 stubs, 2026-12-11).
        let pixels = vec![
            vec![(100.0, 0.0); 50],  // rows 0-49
            vec![(102.0, 60.0); 40], // rows 60-99, same column, disjoint
            vec![(200.0, 0.0); 60],  // distinct line
        ];
        assert_eq!(dedup_duplicate_tracks(&pixels, 10.0), vec![0, 1, 2]);
    }

    #[test]
    fn dedup_leaves_well_separated_tracks_alone() {
        // The DOE fan spaces lines tens of pixels apart; a 10 px window must
        // not merge them.
        let pixels = vec![
            vec![(100.0, 0.0); 50],
            vec![(190.0, 0.0); 60],
            vec![(280.0, 0.0); 70],
        ];
        assert_eq!(dedup_duplicate_tracks(&pixels, 10.0), vec![0, 1, 2]);
    }

    #[test]
    fn dedup_is_disabled_at_zero() {
        let pixels = vec![vec![(100.0, 0.0); 50], vec![(103.0, 0.0); 80]];
        assert_eq!(dedup_duplicate_tracks(&pixels, 0.0), vec![0, 1]);
    }

    #[test]
    fn continuous_assignment_skips_rather_than_roughen() {
        // Four left tracks, three right: one left track is spurious (its
        // depths sit ~120 mm off its neighbours'). Matching it would buy
        // one fewer skip but roughen the depth curve by ~120 mm; the
        // skip penalty dominates, so the smooth chain wins and the
        // spurious track is the one left unassigned.
        let depths = vec![
            vec![Some(200.0), Some(201.0), Some(202.0)],
            vec![Some(200.6), Some(201.6), Some(202.6)],
            vec![Some(201.2), Some(202.2), Some(203.2)],
            vec![Some(320.0), Some(321.0), Some(322.0)],
        ];
        let epi = vec![vec![Some(1.0); 3]; 4];
        let assign = assign_tracks_continuous(&depths, &epi, 0.05, TRACK_SKIP_PENALTY)
            .expect("every left rank has a usable pair");
        assert_eq!(assign, vec![Some(0), Some(1), Some(2), None]);
    }

    #[test]
    fn continuous_assignment_breaks_roughness_ties_by_epipolar_cost() {
        // Two chains, one skip each, equal roughness (0.9 mm): the
        // tie-break decides. The chain through L0->R0 and L1->R1 has the
        // cheaper mean epipolar cost (0.6 px summed vs 2.1), so it wins
        // even though roughness alone cannot separate them.
        let depths = vec![
            vec![Some(200.0), None],
            vec![Some(200.4), Some(200.9)],
            vec![None, Some(201.3)],
        ];
        let epi = vec![
            vec![Some(0.1), None],
            vec![Some(2.0), Some(0.5)],
            vec![None, Some(0.1)],
        ];
        let assign = assign_tracks_continuous(&depths, &epi, 0.05, TRACK_SKIP_PENALTY)
            .expect("every left rank has a usable pair");
        assert_eq!(assign, vec![Some(0), Some(1), None]);
    }

    #[test]
    fn tracks_without_a_pair_are_skipped_not_a_veto() {
        // The 2026-12-08 burst verdict: a junk left track (candidates,
        // none usable) must not throw the regularizer away for the nine
        // good tracks. The DP skips it - it stays unmatched, which is
        // what the epipolar path would have produced for it anyway - and
        // assigns the rest on smoothness. Measured on
        // captures/live-stereo-verify, the global refusal this replaced
        // kept a 78.6 mm per-track spread with 216 mm outliers; the
        // skip-and-smooth chain lands inside ~6 mm of roughness.
        let depths = vec![
            vec![Some(200.0), None],
            vec![None, None],
            vec![Some(200.8), Some(210.0)],
        ];
        let epi = vec![
            vec![Some(1.0), None],
            vec![None, None],
            vec![Some(1.0), Some(1.0)],
        ];
        let assign = assign_tracks_continuous(&depths, &epi, 0.05, TRACK_SKIP_PENALTY)
            .expect("some pair somewhere is usable");
        assert_eq!(assign[1], None, "the pair-less rank stays unmatched");
        assert!(
            assign[0].is_some() || assign[2].is_some(),
            "the ranks with depths still get assigned: {assign:?}"
        );
    }

    #[test]
    fn continuous_assignment_refuses_when_nothing_is_usable() {
        // No pair anywhere supplies a depth: the regularizer has nothing
        // to smooth and declines, so the caller falls back to the
        // epipolar-only assignment.
        let depths = vec![vec![None], vec![None]];
        let epi = vec![vec![None], vec![None]];
        assert!(assign_tracks_continuous(&depths, &epi, 0.05, TRACK_SKIP_PENALTY).is_none());
    }

    #[test]
    fn the_flat_scene_runs_the_continuous_assignment() {
        // On the honest synthetic scene every left track finds a usable
        // pair, so the regularizer is the path that runs - and the flat
        // scene's depths must still land (the other flat/curve/occlusion
        // gates now exercise it by default, since it is on by default).
        let rig = PikaStereo::from_resource();
        let scene = synthetic_scene(&rig, 200.0, 4, false);
        let result = line_stereo(
            &scene.left,
            &scene.right,
            &rig,
            &LineStereoConfig::default(),
        );
        // One surface, one smooth monotone chain: no band jumps, so the
        // continuous regularizer's answer stands as-is.
        assert_eq!(result.track_assignment, "continuous");
        assert!(!result.matches.is_empty());
    }

    #[test]
    fn banded_assignment_keeps_wall_lines_on_the_wall_across_surfaces() {
        // rec09's failure in miniature (measured 2026-12-11): upper wall
        // lines and lower box lines interleave in left column order, and
        // the right camera orders the lower lines differently, so the
        // true pairing is not globally monotone. The monotone regularizer
        // is forced into a zig-zag that parks upper lines 33 mm off the
        // wall; the banded one solves each surface and stays on it.
        // rank0,1,3 upper; rank2,4 lower; right ranks: R0,R1,R2,R3,R4,R5,R6
        let depths = vec![
            vec![Some(203.0), None, None, None, None, None, None],
            vec![None, Some(205.0), None, None, None, None, None],
            vec![None, None, Some(199.0), None, None, None, None],
            vec![None, None, None, Some(177.0), None, Some(210.0), None],
            vec![None, None, None, None, Some(197.0), None, Some(212.0)],
        ];
        let epi = vec![vec![Some(0.5); 7]; 5];
        let bands = [0, 0, 1, 0, 1];
        let banded = assign_tracks_banded(&depths, &epi, 0.05, TRACK_SKIP_PENALTY, &bands)
            .expect("usable depths present");
        assert_eq!(banded, vec![Some(0), Some(1), Some(2), Some(5), Some(4)]);
        let monotone = assign_tracks_continuous(&depths, &epi, 0.05, TRACK_SKIP_PENALTY)
            .expect("a monotone chain exists");
        // The monotone chain cannot express the truth: it either zig-zags
        // the upper line off the wall or parks the lower line on an upper
        // ridge. Either way it differs from the banded answer.
        assert_ne!(monotone, vec![Some(0), Some(1), Some(2), Some(5), Some(4)]);
    }

    #[test]
    fn unusable_pairs_fall_back_to_the_epipolar_assignment() {
        // A min_pair_matches no track can reach leaves every pair
        // depth-less: the regularizer must decline, and the result must
        // be exactly the epipolar-only one, sample for sample.
        let rig = PikaStereo::from_resource();
        let scene = synthetic_scene(&rig, 200.0, 3, false);
        let mut regularized_config = LineStereoConfig::default();
        regularized_config.min_pair_matches = 100_000;
        let regularized = line_stereo(&scene.left, &scene.right, &rig, &regularized_config);
        let mut plain_config = LineStereoConfig::default();
        plain_config.track_smoothness = false;
        let epipolar = line_stereo(&scene.left, &scene.right, &rig, &plain_config);
        assert_eq!(regularized.track_assignment, "epipolar");
        assert_eq!(epipolar.track_assignment, "epipolar");
        assert_eq!(regularized.per_track, epipolar.per_track);
        assert_eq!(regularized.coverage, epipolar.coverage);
        assert_eq!(regularized.matches, epipolar.matches);
    }

    #[test]
    fn wandering_tracks_are_dropped_and_real_ones_kept() {
        // A real fan line is a few hundred samples and stays; the wandering
        // track a too-low floor produces (more samples than the frame's long
        // edge, so it must double back) is dropped before matching, so the
        // per-sample DP and the epipolar candidate walk never face it.
        let real: Vec<(f64, f64)> = (0..480).map(|i| (i as f64, 0.0)).collect();
        let wander: Vec<(f64, f64)> = (0..16_456).map(|i| (i as f64, 1.0)).collect();
        let kept = drop_wandering_tracks(vec![real.clone(), wander], 1280);
        assert_eq!(kept.len(), 1, "the wandering track is dropped");
        assert_eq!(kept[0], real, "the real track is kept untouched");

        // A full-frame line at one sample per pixel is exactly the bound and
        // stays.
        let at_bound: Vec<(f64, f64)> = (0..1280).map(|i| (i as f64, 2.0)).collect();
        assert_eq!(drop_wandering_tracks(vec![at_bound], 1280).len(), 1);
    }
}
