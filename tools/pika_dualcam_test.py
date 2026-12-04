#!/usr/bin/env python3
"""BENCH-08: which frames carry which pattern phase, and what is real
stereo.

Decoded state (2026-12-04, corrected the same night by the vendor
manual - https://wiki.creality.com/en/3d-scanner/pika-series/manual):
the Pika carries TWO 3D (IR) cameras, ONE DOE projector and an RGB
camera. The stream alternates the two cameras' views (slot tags
3340/3084), and the A/B line-sets are ONE projected pattern seen
from the two of them. The A/B separation (426 px at 150 mm, 287 at
200, 29 at 400) is therefore stereo disparity of that pattern, with
an apparent convergence near 425 mm (toed-in pair). That reading was
cross-checked the same night (`scratchpad/stereo_store_predict.py`,
`progress.md`): projecting the store's IR_L/IR_R calib through both
cameras with yaw +8.2 deg predicts the three measured offsets to an
rms of 3.4 px (428/426, 272.5/278, 29.8/29 at 150/200/400 mm; zero
disparity near 455 mm). The store's extrinsic is therefore confirmed
to ~1 %, with the fitted-z0 caveat; which side tag is which camera is
still settled per cover run, not assumed (a side cover blacking one
stream = a hand over that camera's lens).

The "implied baseline" printout below is thus a stereo estimate in
the same currency as the store - useful as a sanity readout.

This driver decodes what it can with the cheapest decisive evidence:
cover one window and see which frames go dark and which set survives.

Modes:

  capture (hardware, one command per bench step):
    tools/pika_dualcam_test.py --capture DIR [--frames 32] [--exposure N]
      one lit line-mode-0 recording; run it once uncovered, once per
      window covered (state the viewpoint in the directory name)

  analyze (no hardware, any recordings):
    tools/pika_dualcam_test.py --analyze REC [REC ...] [--distance-mm D]
      groups frames by slot tag, reports the stream period, the column
      offset between view groups (candidate stereo disparity, see
      above), which group goes black per cover run (per-frame max,
      not group means), and - labelled as such - what baseline the
      offsets would imply if read as camera disparity at the typed
      distance

The distance is TYPED from the tape reading, not the requested placement
(BENCH-02 lesson): an absolute claim keyed to a requested number is off
that number by whatever the tape disagreed with.

See docs/PIKA_BENCH_PROTOCOL.md BENCH-08 for the physical procedure.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PYTHON = sys.executable

# The param store's IR_L->IR_R extrinsic (progress.md 2026-11 param-store
# decode): the number the implied baseline is compared against.
STORE_BASELINE_MM = 67.78
# Calibration focal length from calibration/20261121-222346/manifest.json.
DEFAULT_FPX = 1497.512

# Peak grouping default: min_gap 18 px is well under the ~87 px fan
# pitch and well over line width. The peak VALUE floor is adaptive
# (see frame_peaks), not a constant here.
PEAK_MIN_GAP = 18
VIEW_TOL = 3.0      # px: two peaks this close are the same line


def load_recording(rec_dir: str):
    """(frames, manifest) for a pika_capture.py recording."""
    with open(os.path.join(rec_dir, 'manifest.json')) as fh:
        manifest = json.load(fh)
    meta = manifest.get('frames')
    n = len(meta) if isinstance(meta, list) else meta
    neg = manifest.get('negotiated', {})
    h, w = neg.get('height'), neg.get('width')
    if not h or not w:
        raise SystemExit(f'{rec_dir}: manifest carries no negotiated '
                         f'width/height to reshape frames.raw with')
    frames = np.fromfile(os.path.join(rec_dir, 'frames.raw'), dtype=np.uint8)
    if frames.size != n * h * w:
        raise SystemExit(f'{rec_dir}: frames.raw is {frames.size} bytes, '
                         f'manifest says {n} x {h} x {w}')
    return frames.reshape(n, h, w).astype(np.float64), manifest


def frame_slots(manifest) -> list:
    """Metadata slot per frame: 3340 or 3084, the two IR imagers.

    The capture manifest already carries each frame's UVCH metadata; the
    November lens-occlusion run tagged slot 3340 = left imager, slot
    3084 = right (covering the left lens darkened slot 3340 only). A
    frame's records can hold one transition record (3596/3852 at a
    period boundary), so the slot is the modal field[1], not the first
    one. Returns [] when the manifest has no per-frame metadata.
    """
    meta = manifest.get('frames')
    if not isinstance(meta, list):
        return []
    slots = []
    for entry in meta:
        counts = {}
        for rec in (entry.get('metadata') or {}).get('records', []):
            fields = rec.get('fields') or []
            if len(fields) > 1 and fields[1] in (3340, 3084):
                counts[fields[1]] = counts.get(fields[1], 0) + 1
        slots.append(max(counts, key=counts.get) if counts else None)
    return slots


def frame_peaks(frame: np.ndarray, threshold: float | None = None,
                min_gap: int = PEAK_MIN_GAP) -> list:
    """Column centres of line peaks: local maxima of the band-mean profile.

    Mean over rows 30-75% — the band pika_scene.py summarises — so the
    peaks here and the lines the pipeline tracks are measurements of
    the same thing. A column max over ALL rows instead invites frame
    edges and out-of-band glare into the vote.

    The floor is adaptive: the profile's 88th percentile + 6. A fixed
    floor cannot serve both scenes — the BENCH-03 wall (exposure 1000)
    peaks at 40-90 while the BENCH-07 ball (exposure 300) peaks at
    22-60, and 40 silently returns no peaks on the darker capture.
    88th percentile sits above the lit-band background on both: floor
    24 on cellA, 22 on ball, each recovering the real lines with at
    most two junk peaks (which the alignment count outranks).
    """
    h = frame.shape[0]
    profile = frame[int(h * 0.30):int(h * 0.75)].mean(axis=0)
    floor = (float(np.percentile(profile, 88)) + 6.0
             if threshold is None else threshold)
    peaks = []
    for c in range(1, len(profile) - 1):
        if profile[c] > floor and profile[c] >= profile[c - 1] \
                and profile[c] > profile[c + 1]:
            peaks.append(c)
    merged = []
    for c in peaks:
        if merged and c - merged[-1] < min_gap:
            if profile[c] > profile[merged[-1]]:
                merged[-1] = c
        else:
            merged.append(c)
    return merged


def same_view(peaks_a: list, peaks_b: list, tol: float = VIEW_TOL) -> bool:
    """Same view iff every peak has a partner within tol, one to one."""
    if len(peaks_a) != len(peaks_b):
        return False
    return all(abs(a - b) <= tol for a, b in zip(peaks_a, peaks_b))


def group_views(all_peaks: list, tol: float = VIEW_TOL) -> list:
    """Group frame indices by view: [[0, 2, 4...], [1, 3, 5...], ...].

    Greedy against group representatives; strict (same count, all
    within tol) on purpose - a fuzzy match would merge the two views
    whose whole point is that they differ by hundreds of pixels. A
    frame matching nothing becomes its own group, so an unexplained
    period structure shows up instead of disappearing.
    """
    groups = []
    for i, peaks in enumerate(all_peaks):
        for g in groups:
            if same_view(all_peaks[g[0]], peaks, tol):
                g.append(i)
                break
        else:
            groups.append([i])
    return groups


def view_offsets(peaks_a: list, peaks_b: list, vote_bin: float = 3.0,
                 pair_tol: float = 6.0) -> list:
    """Every column offset that aligns >= 4 peaks of B to peaks of A.

    Votes on all pairwise differences; a vote cluster seeds at its
    first vote and absorbs votes within vote_bin of the seed (not of
    each other — a chain of near-votes must not fuse distinct
    offsets). The candidate is then re-scored by counting real
    peak-to-peak alignments at pair_tol (line width, ~6 px), because
    on a comb of evenly spaced lines an offset shifted by one pitch
    also matches — only the alignment count at true line width tells
    the shifted copies from the stereo pair. A scene with two surfaces
    (a ball at 260 mm before a wall at 1285 mm) legitimately votes
    two offsets, one per surface; candidates closer than vote_bin are
    merged (the comb fragments one true offset), the rest are all
    returned, strongest first.
    """
    if not peaks_a or not peaks_b:
        return []
    votes = sorted(b - a for a in peaks_a for b in peaks_b)
    seeds = []
    for v in votes:
        if seeds and v - seeds[-1][0] <= vote_bin:
            seeds[-1][1].append(v)
        else:
            seeds.append((v, [v]))
    out = []
    for seed, members in seeds:
        if len(members) < 3:
            continue
        off = float(np.median(members))
        aligned = sum(1 for a in peaks_a
                      if any(abs(b - a - off) <= pair_tol for b in peaks_b))
        if aligned < 3:
            continue
        spread = max(abs(b - a - off) for a in peaks_a for b in peaks_b
                     if abs(b - a - off) <= pair_tol)
        cand = {'offset_px': off, 'aligned': int(aligned),
                'spread_px': float(spread),
                'n_a': len(peaks_a), 'n_b': len(peaks_b)}
        # merge fragments of one true offset; keep a genuinely different
        # offset even at equal strength (the two-surface case)
        merged = False
        for k, kept in enumerate(out):
            if abs(kept['offset_px'] - off) <= vote_bin:
                if aligned > kept['aligned']:
                    out[k] = cand
                merged = True
                break
        if not merged:
            out.append(cand)
    out.sort(key=lambda d: -d['aligned'])
    return out


def implied_baseline_mm(offset_px: float, distance_mm: float,
                        fpx: float = DEFAULT_FPX) -> float:
    """Pinhole stereo: disparity = B * f / z, so B = disparity * z / f."""
    return offset_px * distance_mm / fpx


def parity_label(indices: list) -> str:
    """Human shorthand for a frame group's position in the stream."""
    if len(indices) > 1:
        step = indices[1] - indices[0]
        if all(b - a == step for a, b in zip(indices, indices[1:])):
            phase = 'even' if indices[0] % 2 == 0 else 'odd'
            return f'every {step} frame from {indices[0]} ({phase} start)'
    return 'frames ' + ','.join(str(i) for i in indices)


# Small cache so analyze() loads each recording once.
load_frames_cache: dict = {}


def analyze(rec_dirs: list, distance_mm: float, fpx: float) -> None:
    per_rec = []
    for rec in rec_dirs:
        frames, manifest = load_recording(rec)
        load_frames_cache[rec] = frames
        slots = frame_slots(manifest)
        peaks = [frame_peaks(f) for f in frames]
        # metadata slots outrank pattern matching: they are the vendor's
        # own tag of which imager exposed the frame. Pattern grouping is
        # the fallback for recordings without per-frame metadata.
        if any(slots):
            groups = [[i for i, s in enumerate(slots) if s == slot]
                      for slot in sorted({s for s in slots if s})]
        else:
            groups = group_views(peaks)
        means = [float(f.mean()) for f in frames]
        per_rec.append((rec, peaks, groups, means, slots))

    for rec, peaks, groups, means, slots in per_rec:
        print(f'\n=== {rec}')
        n_lit = sum(1 for m in means if m > 0.5)
        tagged = [s for s in slots if s]
        if tagged:
            from collections import Counter
            print(f'  {len(means)} frames, {n_lit} non-dark by mean level; '
                  f'metadata slots: {dict(Counter(tagged))}')
        else:
            print(f'  {len(means)} frames, {n_lit} non-dark by mean level; '
                  f'no metadata slots in manifest')
        for gi, g in enumerate(groups):
            gm = float(np.mean([means[i] for i in g]))
            # Darkness is decided per frame, not on the group mean: the
            # 2026-12-04 cover run had slot 3340 black in 12 of 16
            # frames (finger slipping) and the mean of a black scene
            # (16.0) is barely under the mean of a lit one (19.1) -
            # mean level cannot separate them, frame max can (18 vs
            # 255).
            n_dark = sum(1 for i in g
                         if load_frames_cache[rec][i].max() < 30.0)
            state = 'dark' if 2 * n_dark > len(g) else 'lit'
            gslots = sorted({s for s in (slots[i] for i in g) if s})
            rep = peaks[max(g,
                            key=lambda i: load_frames_cache[rec][i].max())]
            print(f'  view {gi}: {len(g)} frames ({n_dark} black), '
                  f'{parity_label(g)}, slot(s) {gslots or "?"}, '
                  f'{len(rep)} peaks, mean {gm:.1f} [{state}]')
            print(f'    peaks: {rep}')
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                ra = max(groups[i],
                         key=lambda k: load_frames_cache[rec][k].max())
                rb = max(groups[j],
                         key=lambda k: load_frames_cache[rec][k].max())
                offs = view_offsets(peaks[ra], peaks[rb])
                if not offs:
                    print(f'  views {i} vs {j}: no offset aligns 3+ peaks')
                    continue
                for off in offs:
                    line = (f'  views {i} vs {j}: offset '
                            f'{off["offset_px"]:+.1f} px '
                            f'(aligned {off["aligned"]}, spread '
                            f'{off["spread_px"]:.1f} px, '
                            f'{off["n_a"]}/{off["n_b"]} peaks)')
                    if distance_mm and off['offset_px']:
                        b = implied_baseline_mm(off['offset_px'],
                                                distance_mm, fpx)
                        z_store = (STORE_BASELINE_MM * fpx
                                   / off['offset_px'])
                        line += (f'\n    IF this were camera disparity: '
                                 f'at typed {distance_mm} mm it implies '
                                 f'baseline {b:.1f} mm (store '
                                 f'{STORE_BASELINE_MM} mm); the store '
                                 f'baseline needs that surface at '
                                 f'{z_store:,.0f} mm')
                    print(line)

    if len(per_rec) > 1:
        print('\n=== cover test verdict')
        for rec, peaks, groups, means, slots in per_rec[1:]:
            dark = [(gi, sum(1 for i in groups[gi]
                             if load_frames_cache[rec][i].max() < 30.0))
                    for gi in range(len(groups))
                    if sum(1 for i in groups[gi]
                           if load_frames_cache[rec][i].max() < 30.0) * 2
                    > len(groups[gi])]
            for gi, n_dark in dark:
                g = groups[gi]
                gslots = sorted({s for s in (slots[i] for i in g) if s})
                print(f'  {rec}: slot(s) {gslots or "?"} frames go black '
                      f'({n_dark}/{len(g)}) -> the covered window feeds '
                      f'that slot')
            if not dark:
                print(f'  {rec}: no slot goes black - the cover sat over '
                      f'the projector (both slots keep the scene, lose '
                      f'the lines), missed, or covered both windows')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--capture', metavar='DIR',
                    help='one lit line-mode-0 recording into DIR')
    ap.add_argument('--frames', type=int, default=32)
    ap.add_argument('--skip', type=int, default=10)
    ap.add_argument('--fps', type=int, default=30)
    ap.add_argument('--exposure', type=int, default=1000)
    ap.add_argument('--analyze', nargs='+', metavar='REC',
                    help='recordings to decode; first = uncovered reference')
    ap.add_argument('--distance-mm', type=float, default=None,
                    help='TYPED tape reading to the target plane')
    ap.add_argument('--fpx', type=float, default=DEFAULT_FPX)
    args = ap.parse_args(argv)

    if args.capture:
        cmd = [PYTHON, 'tools/pika_session.py', '--out', args.capture,
               '--lit', 'line-mode-0', '--exposure', str(args.exposure),
               '--capture', str(args.frames), '--skip', str(args.skip),
               '--fps', str(args.fps)]
        print('$ ' + ' '.join(cmd), flush=True)
        r = subprocess.run(cmd, capture_output=True, text=True)
        print(r.stdout)
        if r.returncode != 0:
            print(r.stderr)
            return 1
        return 0

    if args.analyze:
        analyze(args.analyze, args.distance_mm, args.fpx)
        return 0

    ap.print_help()
    return 2


if __name__ == '__main__':
    sys.exit(main())
