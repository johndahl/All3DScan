#!/usr/bin/env python3
"""
IR stereo depth reconstruction for the Creality Pika.

Takes two 1280x960 grayscale IR images (left and right), the factory
calibration extracted from the param store, and produces a rectified
stereo pair, a disparity map, and a metric depth/point-cloud.

The rectification follows the Bouguet algorithm (identical to OpenCV's
cv::stereoRectify and the C++ StereoRig.cpp in this repository). The
disparity is computed by block matching with left-right consistency.
Triangulation uses the rectified projection: Z = fx * B / d.

Usage (library):
    from pika_stereo import StereoCalibration, rectify_pair, compute_disparity, triangulate

Usage (CLI - reconstruct a recorded pair):
    python3 tools/pika_stereo.py --left L.raw --right R.raw --cal calibration.json --out depth.npy
"""

import argparse
import json
import math
import os
import sys

import numpy as np

# ---------------------------------------------------------------------------
# Calibration container
# ---------------------------------------------------------------------------

class StereoCalibration:
    """The factory stereo calibration for the Pika's IR pair.

    Fields mirror the param-store decode:
      - Intrinsics: fx, fy, cx, cy per camera (Brown-Conrady, 3 radial coeffs)
      - Extrinsics: R (3x3 row-major, L->R rotation), T (3-vector, mm)
      - Image size: width, height
    """

    def __init__(self, fx_l, fy_l, cx_l, cy_l, dist_l,
                 fx_r, fy_r, cx_r, cy_r, dist_r,
                 R, T, width=1280, height=960):
        self.fx_l = float(fx_l)
        self.fy_l = float(fy_l)
        self.cx_l = float(cx_l)
        self.cy_l = float(cy_l)
        self.dist_l = np.array(dist_l, dtype=np.float64)  # [k1, k2, k3]
        self.fx_r = float(fx_r)
        self.fy_r = float(fy_r)
        self.cx_r = float(cx_r)
        self.cy_r = float(cy_r)
        self.dist_r = np.array(dist_r, dtype=np.float64)  # [k1, k2, k3]
        self.R = np.array(R, dtype=np.float64).reshape(3, 3)
        self.T = np.array(T, dtype=np.float64)
        self.width = int(width)
        self.height = int(height)

    @property
    def baseline_mm(self):
        return float(np.linalg.norm(self.T))

    @classmethod
    def from_param_store(cls, cameras, extrinsics):
        """Build from pika_param_store.camera_models() and .extrinsics() output.

        cameras: list of dicts with 'name', 'fx', 'fy', 'cx', 'cy', 'distortion'
        extrinsics: list of dicts with 'rotation', 'translation', 'baseline_mm'

        Picks the IR_L and IR_R cameras (first occurrence of each) and the
        extrinsic with the largest baseline (the IR_L->IR_R pair).
        """
        ir_l = next(c for c in cameras if c['name'] == 'IR_L')
        ir_r = next(c for c in cameras if c['name'] == 'IR_R')
        # The stereo extrinsic is the one with the largest baseline.
        irir = max(extrinsics, key=lambda e: e['baseline_mm'])
        return cls(
            fx_l=ir_l['fx'], fy_l=ir_l['fy'], cx_l=ir_l['cx'], cy_l=ir_l['cy'],
            dist_l=ir_l['distortion'],
            fx_r=ir_r['fx'], fy_r=ir_r['fy'], cx_r=ir_r['cx'], cy_r=ir_r['cy'],
            dist_r=ir_r['distortion'],
            R=irir['rotation'], T=irir['translation'],
        )

    def to_dict(self):
        return {
            'fx_l': self.fx_l, 'fy_l': self.fy_l, 'cx_l': self.cx_l, 'cy_l': self.cy_l,
            'dist_l': self.dist_l.tolist(),
            'fx_r': self.fx_r, 'fy_r': self.fy_r, 'cx_r': self.cx_r, 'cy_r': self.cy_r,
            'dist_r': self.dist_r.tolist(),
            'R': self.R.flatten().tolist(), 'T': self.T.tolist(),
            'width': self.width, 'height': self.height,
            'baseline_mm': self.baseline_mm,
        }

    @classmethod
    def from_dict(cls, d):
        return cls(
            fx_l=d['fx_l'], fy_l=d['fy_l'], cx_l=d['cx_l'], cy_l=d['cy_l'],
            dist_l=d['dist_l'],
            fx_r=d['fx_r'], fy_r=d['fy_r'], cx_r=d['cx_r'], cy_r=d['cy_r'],
            dist_r=d['dist_r'],
            R=d['R'], T=d['T'],
            width=d.get('width', 1280), height=d.get('height', 960),
        )


# ---------------------------------------------------------------------------
# Rectification (Bouguet algorithm, matching StereoRig.cpp)
# ---------------------------------------------------------------------------

def _rodrigues(w):
    """Rotation vector (3,) -> 3x3 rotation matrix."""
    w = np.asarray(w, dtype=np.float64)
    theta = np.linalg.norm(w)
    if theta < 1e-15:
        return np.eye(3)
    k = w / theta
    K = np.array([[0, -k[2], k[1]],
                  [k[2], 0, -k[0]],
                  [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(theta) * K + (1 - math.cos(theta)) * (K @ K)


def _rotation_vector(R):
    """3x3 rotation matrix -> rotation vector (inverse Rodrigues)."""
    cos_th = np.clip((np.trace(R) - 1.0) / 2.0, -1.0, 1.0)
    theta = math.acos(cos_th)
    if theta < 1e-12:
        return np.zeros(3)
    s = 2.0 * math.sin(theta)
    w = np.array([(R[2, 1] - R[1, 2]) / s,
                  (R[0, 2] - R[2, 0]) / s,
                  (R[1, 0] - R[0, 1]) / s])
    return w * theta


def stereo_rectify_rotations(R, T):
    """Bouguet rectification rotations R1, R2.

    Identical to cv::stereoRectify and StereoRig.cpp::stereoRectifyRotations.
    R is the stereo rotation (L->R), T is the translation (mm).
    Returns (R1, R2) such that R1 maps left-camera rays to rectified,
    R2 maps right-camera rays to rectified, and the baseline is along x.
    """
    R = np.asarray(R, dtype=np.float64).reshape(3, 3)
    T = np.asarray(T, dtype=np.float64)

    om = _rotation_vector(R) * (-0.5)
    Rr = _rodrigues(om)
    t = Rr @ T

    # Rotate so the baseline lies along x.
    idx = 0 if abs(t[0]) > abs(t[1]) else 1
    c = t[idx]
    nt = np.linalg.norm(t)
    u = np.zeros(3)
    u[idx] = 1.0 if c > 0 else -1.0
    w = np.cross(t, u)
    nw = np.linalg.norm(w)
    if nw > 0:
        w *= math.acos(abs(c) / nt) / nw
    Rw = _rodrigues(w)

    R1 = Rw @ Rr.T
    R2 = Rw @ Rr
    return R1, R2


def build_rectify_map(K, D, Rrect, P, width, height):
    """Per-pixel source coordinates for undistort+rectify.

    K: 3x3 camera matrix (original)
    D: distortion [k1, k2, p1, p2, k3] (OpenCV order) or [k1, k2, k3] (radial only)
    Rrect: 3x3 rectification rotation for this camera
    P: 3x4 rectified projection matrix
    width, height: output image size

    Returns (map_x, map_y) float32 arrays of shape (height, width).
    """
    K = np.asarray(K, dtype=np.float64).reshape(3, 3)
    D = np.asarray(D, dtype=np.float64)
    Rrect = np.asarray(Rrect, dtype=np.float64).reshape(3, 3)
    P = np.asarray(P, dtype=np.float64).reshape(3, 4)

    fx, fy = K[0, 0], K[1, 1]
    cx, cy = K[0, 2], K[1, 2]
    pfx, pfy = P[0, 0], P[1, 1]
    pcx, pcy = P[0, 2], P[1, 2]

    # OpenCV order: [k1, k2, p1, p2, k3]; Pika uses [k1, k2, k3] (p1=p2=0)
    if len(D) >= 5:
        k1, k2, p1, p2, k3 = D[0], D[1], D[2], D[3], D[4]
    else:
        k1, k2, k3 = D[0], D[1], D[2] if len(D) > 2 else 0.0
        p1 = p2 = 0.0

    Ri = Rrect.T  # rectified ray -> camera ray

    # Vectorized: generate all (u, v) pairs
    u = np.arange(width, dtype=np.float64)
    v = np.arange(height, dtype=np.float64)
    uu, vv = np.meshgrid(u, v)

    xr = (uu - pcx) / pfx
    yr = (vv - pcy) / pfy

    X = Ri[0, 0] * xr + Ri[0, 1] * yr + Ri[0, 2]
    Y = Ri[1, 0] * xr + Ri[1, 1] * yr + Ri[1, 2]
    W = Ri[2, 0] * xr + Ri[2, 1] * yr + Ri[2, 2]

    x = X / W
    y = Y / W

    r2 = x * x + y * y
    radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2
    xd = x * radial + 2 * p1 * x * y + p2 * (r2 + 2 * x * x)
    yd = y * radial + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y

    map_x = (fx * xd + cx).astype(np.float32)
    map_y = (fy * yd + cy).astype(np.float32)
    return map_x, map_y


def rectify_pair(left, right, cal):
    """Undistort and rectify a stereo pair.

    Returns dict with:
      'left_rect', 'right_rect': uint8 rectified images
      'map_l', 'map_r': the rectification maps (for reuse)
      'P_l', 'P_r': rectified projection matrices (3x4)
      'R1', 'R2': rectification rotations
    """
    R1, R2 = stereo_rectify_rotations(cal.R, cal.T)

    # Rectified projection matrices: P1 = K_rect @ [I | 0], P2 = K_rect @ [0 0 0 | -B]
    # Use the left camera's focal for both (Bouguet convention: same focal).
    # The rectified K is the same for both cameras (average or left's).
    fx_rect = (cal.fx_l + cal.fx_r) / 2.0
    fy_rect = (cal.fy_l + cal.fy_r) / 2.0
    cx_rect = (cal.cx_l + cal.cx_r) / 2.0
    cy_rect = (cal.cy_l + cal.cy_r) / 2.0

    K_rect = np.array([[fx_rect, 0, cx_rect],
                       [0, fy_rect, cy_rect],
                       [0, 0, 1]], dtype=np.float64)

    baseline = cal.baseline_mm
    P_l = np.zeros((3, 4), dtype=np.float64)
    P_l[0, 0] = fx_rect
    P_l[1, 1] = fy_rect
    P_l[0, 2] = cx_rect
    P_l[1, 2] = cy_rect

    P_r = np.zeros((3, 4), dtype=np.float64)
    P_r[0, 0] = fx_rect
    P_r[1, 1] = fy_rect
    P_r[0, 2] = cx_rect
    P_r[1, 2] = cy_rect
    P_r[0, 3] = -fx_rect * baseline

    K_l = np.array([[cal.fx_l, 0, cal.cx_l],
                    [0, cal.fy_l, cal.cy_l],
                    [0, 0, 1]], dtype=np.float64)
    K_r = np.array([[cal.fx_r, 0, cal.cx_r],
                    [0, cal.fy_r, cal.cy_r],
                    [0, 0, 1]], dtype=np.float64)

    map_lx, map_ly = build_rectify_map(K_l, cal.dist_l, R1, P_l, cal.width, cal.height)
    map_rx, map_ry = build_rectify_map(K_r, cal.dist_r, R2, P_r, cal.width, cal.height)

    left_rect = _remap_bilinear(left, map_lx, map_ly)
    right_rect = _remap_bilinear(right, map_rx, map_ry)

    return {
        'left_rect': left_rect,
        'right_rect': right_rect,
        'map_l': (map_lx, map_ly),
        'map_r': (map_rx, map_ry),
        'P_l': P_l,
        'P_r': P_r,
        'R1': R1,
        'R2': R2,
        'K_rect': K_rect,
    }


def _remap_bilinear(image, map_x, map_y):
    """Bilinear remap without OpenCV."""
    h, w = image.shape
    out = np.zeros((h, w), dtype=np.uint8)
    # Clamp to valid range
    mx = np.clip(map_x, 0, w - 1)
    my = np.clip(map_y, 0, h - 1)
    x0 = mx.astype(np.int32)
    y0 = my.astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)
    fx = mx - x0
    fy = my - y0
    # Bilinear interpolation
    val = ((1 - fx) * (1 - fy) * image[y0, x0].astype(np.float64) +
           fx * (1 - fy) * image[y0, x1].astype(np.float64) +
           (1 - fx) * fy * image[y1, x0].astype(np.float64) +
           fx * fy * image[y1, x1].astype(np.float64))
    # Mark out-of-bounds as 0
    valid = (map_x >= 0) & (map_x < w) & (map_y >= 0) & (map_y < h)
    out[valid] = np.clip(val[valid], 0, 255).astype(np.uint8)
    return out


# ---------------------------------------------------------------------------
# Disparity computation (block matching + left-right consistency)
# ---------------------------------------------------------------------------

def compute_disparity(left_rect, right_rect, min_disparity=0, max_disparity=128,
                      window_size=9, uniqueness_ratio=15, left_right_thresh=1):
    """Block-matching disparity with left-right consistency check.

    Returns:
      disparity: float32 (height, width), NaN where invalid
      confidence: uint8 (height, width), 0=invalid, 1=low, 2=good
    """
    h, w = left_rect.shape
    half_w = window_size // 2

    # Convert to float for SAD computation
    left_f = left_rect.astype(np.float32)
    right_f = right_rect.astype(np.float32)

    # Compute SAD for each disparity
    # For efficiency, use integral-image-based SAD
    disparity_l = _block_match(left_f, right_f, min_disparity, max_disparity, half_w)
    disparity_r = _block_match(right_f, left_f, min_disparity, max_disparity, half_w)

    # Left-right consistency
    valid = np.ones((h, w), dtype=bool)
    for v in range(h):
        for u in range(w):
            d_l = disparity_l[v, u]
            if d_l < min_disparity or d_l > max_disparity:
                valid[v, u] = False
                continue
            u_r = int(u - d_l)
            if u_r < 0 or u_r >= w:
                valid[v, u] = False
                continue
            d_r = disparity_r[v, u_r]
            if abs(d_l - d_r) > left_right_thresh:
                valid[v, u] = False

    # Uniqueness: best SAD must be significantly better than second-best
    # (simplified: just use the valid mask from LR consistency)

    result = np.full((h, w), np.nan, dtype=np.float32)
    result[valid] = disparity_l[valid]

    confidence = np.zeros((h, w), dtype=np.uint8)
    confidence[valid] = 2

    return result, confidence


def _block_match(left, right, min_d, max_d, half_w):
    """Simple SAD block matching. Returns int16 disparity map.

    A pixel is marked -1 (invalid) when the best SAD is not strictly
    better than the second-best (ambiguous match, e.g. uniform regions).
    """
    h, w = left.shape
    disparity = np.full((h, w), -1, dtype=np.int16)

    # Precompute padded right image for boundary handling
    right_padded = np.pad(right, ((half_w, half_w), (half_w, half_w)),
                         mode='reflect')

    for v in range(half_w, h - half_w):
        for u in range(half_w + min_d, w - half_w):
            best_d = -1
            best_sad = float('inf')
            second_sad = float('inf')
            for d in range(min_d, max_d + 1):
                sad = 0
                for dv in range(-half_w, half_w + 1):
                    for du in range(-half_w, half_w + 1):
                        pl = left[v + dv, u + du]
                        pr = right_padded[v + dv + half_w, u + du - d + half_w]
                        sad += abs(int(pl) - int(pr))
                if sad < best_sad:
                    second_sad = best_sad
                    best_sad = sad
                    best_d = d
                elif sad < second_sad:
                    second_sad = sad
            # Uniqueness: best must be strictly better than second-best
            if best_d >= 0 and best_sad < second_sad:
                disparity[v, u] = best_d
    return disparity


# ---------------------------------------------------------------------------
# Triangulation
# ---------------------------------------------------------------------------

def triangulate(disparity, cal, rectified=None):
    """Convert disparity to depth and XYZ.

    For rectified stereo with aligned principal points:
      Z = fx * B / d
      X = (u - cx) * Z / fx
      Y = (v - cy) * Z / fy

    Returns:
      depth: float32 (height, width), mm, NaN where invalid
      xyz: float32 (height, width, 3), mm, NaN where invalid
    """
    h, w = disparity.shape
    fx_rect = (cal.fx_l + cal.fx_r) / 2.0
    cx_rect = (cal.cx_l + cal.cx_r) / 2.0
    cy_rect = (cal.cy_l + cal.cy_r) / 2.0
    baseline = cal.baseline_mm

    depth = np.full((h, w), np.nan, dtype=np.float32)
    valid = np.isfinite(disparity) & (disparity > 0)
    depth[valid] = (fx_rect * baseline / disparity[valid]).astype(np.float32)

    xyz = np.full((h, w, 3), np.nan, dtype=np.float32)
    u = np.arange(w, dtype=np.float32)
    v = np.arange(h, dtype=np.float32)
    uu, vv = np.meshgrid(u, v)

    xyz[valid, 0] = ((uu[valid] - cx_rect) * depth[valid] / fx_rect)
    xyz[valid, 1] = ((vv[valid] - cy_rect) * depth[valid] / fx_rect)
    xyz[valid, 2] = depth[valid]

    return depth, xyz


# ---------------------------------------------------------------------------
# Full pipeline
# ---------------------------------------------------------------------------

def reconstruct(left, right, cal, min_disparity=0, max_disparity=128,
                window_size=9):
    """Full stereo reconstruction pipeline.

    Args:
        left, right: uint8 (height, width) grayscale IR images
        cal: StereoCalibration instance
        min_disparity, max_disparity: search range
        window_size: block matching window

    Returns dict with:
        'left_rect', 'right_rect': rectified images
        'disparity': float32 disparity map
        'depth': float32 depth map (mm)
        'xyz': float32 (H, W, 3) point cloud (mm)
        'confidence': uint8 confidence map
        'calibration': the calibration dict used
    """
    rect = rectify_pair(left, right, cal)
    disp, conf = compute_disparity(
        rect['left_rect'], rect['right_rect'],
        min_disparity=min_disparity, max_disparity=max_disparity,
        window_size=window_size)
    depth, xyz = triangulate(disp, cal)
    return {
        'left_rect': rect['left_rect'],
        'right_rect': rect['right_rect'],
        'disparity': disp,
        'depth': depth,
        'xyz': xyz,
        'confidence': conf,
        'calibration': cal.to_dict(),
    }


# ---------------------------------------------------------------------------
# Structured light triangulation (Pika's actual depth mechanism)
# ---------------------------------------------------------------------------
#
# The Pika uses structured light: a projector (modelled as IR_R in the param
# store) projects a known pattern, and the IR camera (IR_L) sees it deformed
# by the scene. The triangulation formula is identical to stereo:
#   Z = fx * B / d
# where d is the horizontal shift of a pattern feature between the projector's
# coordinate frame and the camera's. The 67.8 mm baseline is projector-to-camera.
#
# The pattern-lit frame shows the projected pattern on the scene; the ambient
# frame shows the background without the pattern. Their difference isolates
# the pattern contribution.

def pattern_contribution(pattern_lit, ambient):
    """Isolate the projected pattern by subtracting the ambient frame.

    Both inputs are uint8 (H, W). Returns float32 in [-255, 255].
    """
    return pattern_lit.astype(np.float32) - ambient.astype(np.float32)


def disparity_range_for_depth(zmin_mm, zmax_mm, cal):
    """Compute the disparity range for a given depth range.

    Returns (min_disparity, max_disparity) as floats.
    """
    fx = (cal.fx_l + cal.fx_r) / 2.0
    B = cal.baseline_mm
    d_max = fx * B / zmin_mm  # nearest -> largest disparity
    d_min = fx * B / zmax_mm  # farthest -> smallest disparity
    return d_min, d_max


def triangulate_structured_light(disparity, cal):
    """Triangulate from a structured-light disparity map.

    Identical geometry to triangulate() but named for clarity. The disparity
    here is the pattern-feature shift between projector and camera views.

    Args:
        disparity: float32 (H, W), subpixel pattern shift (NaN where invalid)
        cal: StereoCalibration (IR_L = camera, IR_R = projector)

    Returns:
        depth: float32 (H, W), mm, NaN where invalid
        xyz: float32 (H, W, 3), mm, NaN where invalid
    """
    return triangulate(disparity, cal)


def depth_from_known_disparity(disparity, cal, zmin_mm=100.0, zmax_mm=2000.0):
    """Validate and triangulate a pre-computed disparity map.

    Clips to the valid depth range and returns depth + XYZ + validity mask.
    """
    depth, xyz = triangulate(disparity, cal)
    # Clip to valid range
    too_close = depth < zmin_mm
    too_far = depth > zmax_mm
    invalid = too_close | too_far | ~np.isfinite(depth)
    depth[invalid] = np.nan
    xyz[invalid] = np.nan
    valid = ~invalid
    return depth, xyz, valid


def calibration_from_param_store(pages):
    """Build a StereoCalibration from pika_param_store pages.

    Args:
        pages: the list of page dicts from pika_param_store.pages_from_capture()

    Returns:
        StereoCalibration instance
    """
    from pika_param_store import camera_models, extrinsics
    cams = camera_models(pages)
    exts = extrinsics(pages)
    return StereoCalibration.from_param_store(cams, exts)


# ---------------------------------------------------------------------------
# Structured light self-calibration: reference plane -> projector mapping
# ---------------------------------------------------------------------------

def pattern_reference_from_plane(capture_dir, cal, z_ref_mm, bright_thresh=50):
    """Build a camera-pixel -> projector-pixel mapping from a reference capture.

    Captures the speckle pattern projected onto a flat surface at known distance.
    For each bright speckle spot in the camera image, computes the corresponding
    projector pixel using the known camera-projector geometry.

    Args:
        capture_dir: directory with manifest.json + frames.raw (speckle mode)
        cal: StereoCalibration instance (camera-projector extrinsics)
        z_ref_mm: distance to the flat reference surface in mm
        bright_thresh: threshold for "bright" speckle pixels

    Returns:
        dict with:
            'camera_pixels': (N, 2) int - camera pixel coords of bright spots
            'projector_pixels': (N, 2) float32 - corresponding projector pixel coords
            'pattern_ref': float32 (H, W) - averaged pattern contribution image
            'n_points': int - number of matched points
    """
    import json as _json

    manifest_path = os.path.join(capture_dir, 'manifest.json')
    with open(manifest_path) as f:
        manifest = _json.load(f)
    nf = manifest['negotiated']
    fw, fh, fb = nf['width'], nf['height'], nf['frame_bytes']

    raw_path = os.path.join(capture_dir, 'frames.raw')
    raw = np.fromfile(raw_path, dtype=np.uint8)
    nframes = len(raw) // fb
    frames = raw[:nframes * fb].reshape(nframes, fb)

    # Separate ambient and pattern frames
    maxes = frames.max(axis=1)
    ambient_idx = [i for i in range(nframes) if maxes[i] < 50]
    pattern_idx = [i for i in range(nframes) if maxes[i] >= 50]

    if not ambient_idx or not pattern_idx:
        raise ValueError("Capture has no ambient/pattern frame pairs")

    # Average pattern contribution
    n_pairs = min(len(ambient_idx), len(pattern_idx))
    contribs = []
    for i in range(n_pairs):
        amb = frames[ambient_idx[i]].reshape(fh, fw).astype(np.float32)
        pat = frames[pattern_idx[i]].reshape(fh, fw).astype(np.float32)
        contribs.append(pat - amb)
    pattern_ref = np.mean(contribs, axis=0)

    # Find bright speckle spots
    bright_mask = pattern_ref > bright_thresh
    cam_v, cam_u = np.where(bright_mask)
    n_points = len(cam_u)

    if n_points == 0:
        raise ValueError("No bright speckle spots found above threshold")

    # For each bright camera pixel, compute 3D point on reference plane,
    # then project into the projector's coordinate system
    fx_l, fy_l = cal.fx_l, cal.fy_l
    cx_l, cy_l = cal.cx_l, cal.cy_l
    fx_r, fy_r = cal.fx_r, cal.fy_r
    cx_r, cy_r = cal.cx_r, cal.cy_r

    X = (cam_u - cx_l) * z_ref_mm / fx_l
    Y = (cam_v - cy_l) * z_ref_mm / fy_l
    Z = np.full(n_points, z_ref_mm, dtype=np.float64)

    # Transform to projector coordinates: P_r = R @ P_l + T
    R = cal.R
    T = cal.T
    pts_cam = np.stack([X, Y, Z], axis=1)
    pts_proj = (R @ pts_cam.T).T + T

    # Project into projector pixel coordinates
    z_proj = pts_proj[:, 2]
    valid_z = z_proj > 1.0
    u_proj = np.full(n_points, np.nan, dtype=np.float64)
    v_proj = np.full(n_points, np.nan, dtype=np.float64)
    u_proj[valid_z] = fx_r * pts_proj[valid_z, 0] / z_proj[valid_z] + cx_r
    v_proj[valid_z] = fy_r * pts_proj[valid_z, 1] / z_proj[valid_z] + cy_r

    # Filter to valid projector pixels within image bounds
    valid = valid_z & (u_proj >= 0) & (u_proj < fw) & (v_proj >= 0) & (v_proj < fh)

    return {
        'camera_pixels': np.stack([cam_u[valid], cam_v[valid]], axis=1).astype(np.int32),
        'projector_pixels': np.stack([u_proj[valid], v_proj[valid]], axis=1).astype(np.float32),
        'pattern_ref': pattern_ref,
        'n_points': int(valid.sum()),
        'z_ref_mm': z_ref_mm,
    }


def depth_from_pattern_reference(pattern_observed, reference, cal):
    """Compute depth by matching observed speckle to a reference mapping.

    For each bright spot in the observed pattern, find the nearest reference
    spot (by camera pixel proximity), get its projector coordinates, and
    triangulate using the camera-projector baseline.

    Args:
        pattern_observed: float32 (H, W) observed pattern contribution
        reference: dict from pattern_reference_from_plane()
        cal: StereoCalibration instance

    Returns:
        depth: float32 (H, W) depth map in mm (NaN where no match)
    """
    ref_cam = reference['camera_pixels']  # (N, 2) int32
    ref_proj = reference['projector_pixels']  # (N, 2) float32

    # Find bright spots in the observed pattern
    bright_mask = pattern_observed > 50
    obs_v, obs_u = np.where(bright_mask)
    n_obs = len(obs_u)

    if n_obs == 0:
        return np.full(pattern_observed.shape, np.nan, dtype=np.float32)

    depth = np.full(pattern_observed.shape, np.nan, dtype=np.float32)

    fx_l = cal.fx_l
    B = cal.baseline_mm
    fh, fw = pattern_observed.shape

    # Build a 2D lookup table: for each pixel, store the index of the
    # reference point at that pixel (or -1 if none).
    lookup = np.full((fh, fw), -1, dtype=np.int32)
    cy = ref_cam[:, 1]
    cx = ref_cam[:, 0]
    in_bounds = (cy >= 0) & (cy < fh) & (cx >= 0) & (cx < fw)
    lookup[cy[in_bounds], cx[in_bounds]] = np.where(in_bounds)[0]

    # Vectorized nearest-neighbor: check a 3x3 window around each observed
    # point. For each offset, gather the reference index and compute distance.
    best_dist_sq = np.full(n_obs, np.inf, dtype=np.float64)
    best_ref_idx = np.full(n_obs, -1, dtype=np.int32)

    for dy in range(-2, 3):
        for dx in range(-2, 3):
            src_v = obs_v + dy
            src_u = obs_u + dx
            valid = (src_v >= 0) & (src_v < fh) & (src_u >= 0) & (src_u < fw)
            if not valid.any():
                continue
            ref_idx = lookup[src_v[valid], src_u[valid]]
            has_ref = ref_idx >= 0
            if not has_ref.any():
                continue
            # Compute squared distance for this offset
            dist_sq = float(dy * dy + dx * dx)
            # Update best match where this is closer
            sel = np.where(valid)[0][has_ref]
            better = dist_sq < best_dist_sq[sel]
            update_idx = sel[better]
            best_dist_sq[update_idx] = dist_sq
            best_ref_idx[update_idx] = ref_idx[has_ref][better]

    # Triangulate all matched points at once
    matched = best_ref_idx >= 0
    if not matched.any():
        return depth

    u_obs = obs_u[matched].astype(np.float64)
    v_obs = obs_v[matched].astype(np.float64)
    ri = best_ref_idx[matched]
    up = ref_proj[ri, 0].astype(np.float64)
    disparity = u_obs - up
    z = fx_l * B / np.where(np.abs(disparity) > 0.5, disparity, np.nan)
    valid_z = (z > 50) & (z < 5000)
    depth[v_obs[valid_z].astype(int), u_obs[valid_z].astype(int)] = z[valid_z].astype(np.float32)

    return depth


# ---------------------------------------------------------------------------
# Output: depth visualization and point cloud export
# ---------------------------------------------------------------------------

def save_depth_png(depth, path, zmin=None, zmax=None):
    """Save a depth map as a 16-bit grayscale PNG (0=invalid, larger=closer).

    Args:
        depth: float32 (H, W) depth in mm, NaN where invalid
        path: output file path (.png)
        zmin, zmax: depth range to map (auto-detected if None)
    """
    from PIL import Image

    valid = np.isfinite(depth)
    if zmin is None:
        zmin = float(np.nanmin(depth)) if valid.any() else 0.0
    if zmax is None:
        zmax = float(np.nanmax(depth)) if valid.any() else 1.0

    # Map depth to 16-bit: closer = brighter
    normalized = np.zeros_like(depth, dtype=np.float64)
    if zmax > zmin:
        normalized[valid] = (zmax - depth[valid]) / (zmax - zmin)
    img_16 = (normalized * 65535).astype(np.uint16)

    img = Image.fromarray(img_16)
    img.save(path)
    return path


def save_point_cloud_ply(xyz, path, colors=None, confidence=None):
    """Export a point cloud as binary little-endian PLY.

    Args:
        xyz: float32 (H, W, 3) or (N, 3) points in mm
        path: output file path (.ply)
        colors: optional uint8 (H, W, 3) or (N, 3) RGB
        confidence: optional (H, W) or (N,) - only points with conf > 0 are written
    """
    xyz = np.asarray(xyz)
    if xyz.ndim == 3 and xyz.shape[2] == 3:
        xyz = xyz.reshape(-1, 3)

    # Filter invalid points
    valid = np.all(np.isfinite(xyz), axis=1) & (np.abs(xyz).sum(axis=1) > 0)
    if confidence is not None:
        conf = np.asarray(confidence)
        if conf.ndim == 3 and conf.shape[2] == 3:
            conf = conf.reshape(-1, 3)
        if conf.ndim == 2:
            conf = conf.reshape(-1)
        valid &= (conf > 0)

    pts = xyz[valid].astype(np.float32)
    n = len(pts)

    has_colors = colors is not None
    if has_colors:
        colors = np.asarray(colors)
        if colors.ndim == 3 and colors.shape[2] == 3:
            colors = colors.reshape(-1, 3)
        colors = colors[valid].astype(np.uint8)

    # Write binary little-endian PLY
    header = 'ply\nformat binary_little_endian 1.0\n'
    header += f'element vertex {n}\n'
    header += 'property float x\nproperty float y\nproperty float z\n'
    if has_colors:
        header += 'property uchar red\nproperty uchar green\nproperty uchar blue\n'
    header += 'end_header\n'

    with open(path, 'wb') as f:
        f.write(header.encode('ascii'))
        if has_colors:
            # Interleave xyz (float32) and rgb (uint8) per vertex
            record = np.zeros(n, dtype=np.dtype([('x', '<f4'), ('y', '<f4'), ('z', '<f4'),
                                                 ('r', 'u1'), ('g', 'u1'), ('b', 'u1')]))
            record['x'] = pts[:, 0]
            record['y'] = pts[:, 1]
            record['z'] = pts[:, 2]
            record['r'] = colors[:, 0]
            record['g'] = colors[:, 1]
            record['b'] = colors[:, 2]
            f.write(record.tobytes())
        else:
            f.write(pts.tobytes())

    return n


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('--left', help='Left IR image (raw uint8 or .npy)')
    ap.add_argument('--right', help='Right IR image (raw uint8 or .npy)')
    ap.add_argument('--cal', help='Calibration JSON (from pika_param_store)')
    ap.add_argument('--out', default='depth.npy', help='Output depth .npy')
    ap.add_argument('--width', type=int, default=1280)
    ap.add_argument('--height', type=int, default=960)
    ap.add_argument('--min-disp', type=int, default=0)
    ap.add_argument('--max-disp', type=int, default=128)
    ap.add_argument('--window', type=int, default=9)
    ap.add_argument('--export-cal', metavar='PCAPNG',
                    help='Export calibration JSON from a param-store pcapng and exit')
    ap.add_argument('--depth-npy', metavar='DEPTH',
                    help='Convert a saved depth .npy to PLY and exit')
    ap.add_argument('--ply-out', default='cloud.ply',
                    help='PLY output path (with --depth-npy or stereo)')
    ap.add_argument('--save-ply', action='store_true',
                    help='Also save PLY after stereo reconstruction')
    ap.add_argument('--pattern-analysis', metavar='CAPTURE_DIR',
                    help='Analyze speckle pattern stability in a capture and exit')
    ap.add_argument('--self-calibrate', nargs=2, metavar=('REF_DIR', 'SCENE_DIR'),
                    help='Structured-light self-calibration: reference capture + scene capture')
    ap.add_argument('--z-ref', type=float, default=300.0,
                    help='Distance to reference plane in mm (for --self-calibrate)')
    ap.add_argument('--pcapng', metavar='PCAPNG',
                    help='Param-store pcapng for calibration (for --self-calibrate)')
    args = ap.parse_args()

    # Calibration export mode
    if args.export_cal:
        from pika_param_store import pages_from_capture
        pages = pages_from_capture(args.export_cal)
        cal = calibration_from_param_store(pages)
        print(json.dumps(cal.to_dict(), indent=2))
        return

    # Depth-to-PLY mode
    if args.depth_npy:
        depth = np.load(args.depth_npy)
        if args.cal:
            with open(args.cal) as f:
                cal = StereoCalibration.from_dict(json.load(f))
            _, xyz = triangulate(depth, cal)
        else:
            h, w = depth.shape
            u, v = np.meshgrid(np.arange(w), np.arange(h))
            xyz = np.stack([u.astype(np.float32), v.astype(np.float32), depth], axis=-1)
        n = save_point_cloud_ply(xyz, args.ply_out, confidence=np.isfinite(depth))
        print(f'Wrote {n} points to {args.ply_out}')
        return

    # Pattern analysis mode
    if args.pattern_analysis:
        analyze_pattern(args.pattern_analysis)
        return

    # Self-calibration mode (structured light)
    if args.self_calibrate:
        ref_dir, scene_dir = args.self_calibrate
        # Load calibration
        if args.pcapng:
            from pika_param_store import pages_from_capture
            pages = pages_from_capture(args.pcapng)
            cal = calibration_from_param_store(pages)
        elif args.cal:
            with open(args.cal) as f:
                cal = StereoCalibration.from_dict(json.load(f))
        else:
            ap.error('--self-calibrate requires --pcapng or --cal for calibration')
        print(f'Calibration: baseline={cal.baseline_mm:.1f}mm, fx_l={cal.fx_l:.0f}')
        # Build reference from flat-surface capture
        print(f'Building reference from: {ref_dir} (z_ref={args.z_ref}mm)')
        reference = pattern_reference_from_plane(ref_dir, cal, z_ref_mm=args.z_ref)
        print(f'  {reference["n_points"]} reference points')
        # Load scene pattern
        import os as _os
        manifest_path = _os.path.join(scene_dir, 'manifest.json')
        with open(manifest_path) as f:
            manifest = json.load(f)
        nf = manifest['negotiated']
        fw, fh, fb = nf['width'], nf['height'], nf['frame_bytes']
        raw = np.fromfile(_os.path.join(scene_dir, 'frames.raw'), dtype=np.uint8)
        nframes = len(raw) // fb
        frames = raw[:nframes * fb].reshape(nframes, fb)
        maxes = frames.max(axis=1)
        ambient_idx = [i for i in range(nframes) if maxes[i] < 50]
        pattern_idx = [i for i in range(nframes) if maxes[i] >= 50]
        n_pairs = min(len(ambient_idx), len(pattern_idx))
        contribs = []
        for i in range(n_pairs):
            amb = frames[ambient_idx[i]].reshape(fh, fw).astype(np.float32)
            pat = frames[pattern_idx[i]].reshape(fh, fw).astype(np.float32)
            contribs.append(pat - amb)
        scene_pattern = np.mean(contribs, axis=0)
        # Compute depth
        print(f'Computing depth from scene: {scene_dir}')
        depth = depth_from_pattern_reference(scene_pattern, reference, cal)
        valid = ~np.isnan(depth)
        print(f'  {valid.sum()} valid depth pixels')
        if valid.sum() > 0:
            print(f'  median={np.median(depth[valid]):.1f}mm std={np.std(depth[valid]):.1f}mm')
        np.save(args.out, depth)
        print(f'Saved depth to {args.out}')
        # Also save a PNG visualization
        png_path = args.out.rsplit('.', 1)[0] + '.png'
        save_depth_png(depth, png_path)
        print(f'Saved depth visualization to {png_path}')
        if args.save_ply:
            _, xyz = triangulate(depth, cal)
            # Use scene IR intensity as grayscale color
            intensity = np.clip(scene_pattern, 0, 255).astype(np.uint8)
            rgb = np.stack([intensity, intensity, intensity], axis=-1)
            n = save_point_cloud_ply(xyz, args.ply_out, colors=rgb, confidence=valid)
            print(f'Wrote {n} points to {args.ply_out}')
        return

    # Stereo reconstruction mode (requires --left, --right, --cal)
    if not args.left or not args.right or not args.cal:
        ap.error('--left, --right, and --cal are required for stereo reconstruction')
    if args.left.endswith('.npy'):
        left = np.load(args.left)
    else:
        left = np.fromfile(args.left, dtype=np.uint8).reshape(args.height, args.width)
    if args.right.endswith('.npy'):
        right = np.load(args.right)
    else:
        right = np.fromfile(args.right, dtype=np.uint8).reshape(args.height, args.width)

    # Load calibration
    with open(args.cal) as f:
        cal_dict = json.load(f)
    cal = StereoCalibration.from_dict(cal_dict)

    print(f'Baseline: {cal.baseline_mm:.3f} mm')
    print(f'Image: {args.width}x{args.height}')
    print(f'Disparity range: [{args.min_disp}, {args.max_disp}]')

    result = reconstruct(left, right, cal,
                         min_disparity=args.min_disp, max_disparity=args.max_disp,
                         window_size=args.window)

    valid = np.isfinite(result['depth'])
    print(f'Valid pixels: {valid.sum()} / {valid.size} ({100*valid.sum()/valid.size:.1f}%)')
    if valid.any():
        print(f'Depth range: {result["depth"][valid].min():.1f} - {result["depth"][valid].max():.1f} mm')

    np.save(args.out, result['depth'])
    print(f'Saved depth to {args.out}')

    if args.save_ply:
        n = save_point_cloud_ply(result['xyz'], args.ply_out,
                                 confidence=result['confidence'])
        print(f'Wrote {n} points to {args.ply_out}')


def analyze_pattern(capture_dir):
    """Analyze speckle pattern stability and structure in a capture directory."""
    manifest_path = os.path.join(capture_dir, 'manifest.json')
    with open(manifest_path) as f:
        manifest = json.load(f)
    nf = manifest['negotiated']
    fw, fh, fb = nf['width'], nf['height'], nf['frame_bytes']

    raw_path = os.path.join(capture_dir, 'frames.raw')
    raw = np.fromfile(raw_path, dtype=np.uint8)
    nframes = len(raw) // fb
    frames = raw[:nframes * fb].reshape(nframes, fb)

    # Classify frames
    maxes = frames.max(axis=1)
    ambient_idx = [i for i in range(nframes) if maxes[i] < 50]
    pattern_idx = [i for i in range(nframes) if maxes[i] >= 50]

    print(f'Capture: {capture_dir}')
    print(f'Frames: {nframes} ({fw}x{fh}), ambient={len(ambient_idx)}, pattern={len(pattern_idx)}')

    if not ambient_idx or not pattern_idx:
        print('Cannot analyze: need both ambient and pattern frames')
        return

    # Compute pattern contributions
    n_pairs = min(len(ambient_idx), len(pattern_idx))
    contribs = []
    for i in range(n_pairs):
        amb = frames[ambient_idx[i]].reshape(fh, fw).astype(np.float32)
        pat = frames[pattern_idx[i]].reshape(fh, fw).astype(np.float32)
        contribs.append(pat - amb)

    # Stability
    all_corrs = []
    for i in range(len(contribs)):
        for j in range(i + 1, len(contribs)):
            c = np.corrcoef(contribs[i].flatten(), contribs[j].flatten())[0, 1]
            all_corrs.append(c)

    avg = np.mean(contribs, axis=0)
    bright = avg > 50

    print(f'\nPattern contribution:')
    print(f'  mean={avg.mean():.2f} max={avg.max():.1f}')
    print(f'  bright pixels (>50): {bright.sum()} / {fw*fh} ({100*bright.sum()/(fw*fh):.1f}%)')
    print(f'\nStability (pairwise correlation):')
    print(f'  min={min(all_corrs):.4f} max={max(all_corrs):.4f} mean={np.mean(all_corrs):.4f}')

    # Bright pixel overlap
    b0 = contribs[0] > 50
    b1 = contribs[1] > 50 if len(contribs) > 1 else b0
    overlap = (b0 & b1).sum() / max(b0.sum(), 1)
    print(f'  bright overlap (frames 0,1): {overlap:.3f}')

    # Autocorrelation (horizontal slice)
    mid = avg[fh // 2, :]
    ac = np.correlate(mid - mid.mean(), mid - mid.mean(), 'full')
    ac = ac[len(ac)//2:]
    ac /= ac[0]
    print(f'\nAutocorrelation (horizontal, mid-row):')
    print(f'  lag 1-5: {ac[1:6].round(3)}')
    print(f'  lag 10-15: {ac[10:16].round(3)}')
    print(f'  lag 20-25: {ac[20:26].round(3)}')

    # Classification
    if np.mean(all_corrs) > 0.99:
        print(f'\nVerdict: FIXED pattern (DOE or static mask)')
    elif np.mean(all_corrs) > 0.9:
        print(f'\nVerdict: SEMI-STABLE pattern (thermal drift?)')
    else:
        print(f'\nVerdict: DYNAMIC pattern (DLP/LCD structured light)')

    if ac[1] > 0.9 and ac[5] < 0.6:
        print(f'  Structure: random speckle (broadband, no periodicity)')
    elif np.any(ac[3:10] > 0.7):
        print(f'  Structure: periodic (phase-shift or Gray code)')


if __name__ == '__main__':
    main()
