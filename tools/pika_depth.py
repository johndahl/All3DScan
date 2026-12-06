#!/usr/bin/env python3
"""
Reconstruct metric depth at the pixels where the laser lines were seen.

Milestone 5, and the claim is deliberately narrow: this turns the row-by-row
line positions `pika_scene.py` already writes into a distance *at each of those
rows*, and nothing else. Seven traced lines give a couple of thousand points,
not a surface. There is no interpolation, no meshing and no smoothing here,
because a point that was never measured cannot be recovered by arithmetic -
what this tool is judged on is whether the points it does emit are right and
whether the ones it is not sure about come out as gaps.

The model, per line:

    across = A + B / distance_mm + sum_k c_k * t ** k,  t = (along - c0) / s

`along` is the coordinate a line runs along (a row, for lines running top to
bottom) and `across` is the position that carries the parallax (a column). A
laser plane is a plane, so its intersection with a fronto-parallel target moves
as 1/distance; that is the A + B/d term, and it is the same form the milestone 4
fit used on one midpoint per line. The difference is that a line is not one
point: the traced line wanders a dozen columns over the height of the frame -
the projector's optics, not the scene - and a position read at row 120 inverts
to a different distance from one read at row 700. The `t ** k` terms carry that
shape, and they are what make a per-row depth number mean anything.

Those coefficients are not the geometry; they are a laser plane's shadow on the
sensor. Put the pinhole image equations into that model and clear the depth and
it turns into one linear equation per line - `line_plane` - so a calibration
also carries, per line, the plane's normal, its distance from the camera origin
in millimetres, and the angle it makes with the viewing direction. That is what
makes the result checkable as a device rather than as seven curves: planes from
one rigid projector have to meet, and `laser_fan` reports how far the fitted
planes miss one common line. Seven curves can each fit their own pixels
perfectly - on an exact scene every per-line residual is zero whether or not
the planes meet - so the fan is the only thing in the report that can say the
projector behind them does not exist.

The order of that shape term is chosen by leave-one-capture-out cross-validation
over the captures that go *into* the fit, never over the held-out distance: two
distances cannot separate the constant from the 1/d term, so the usual
leave-one-distance-out test is not available here, and the only question the
training data can answer is whether the shape term generalises to a capture of
the same placements that the fit was not shown.

What gets refused, and why it is refused rather than warned over:

  * Runs at different device settings, or runs that do not trace the same set of
    lines. A traced identity is a rank across the frame, so when one line drops
    out, line-1 in one run is line-2 in the next, and joining them is arithmetic
    dressed up as triangulation. Same rule `pika_scene.py --fit` applies.
  * A design matrix whose condition number says two columns describe one thing.
    With two distances and a high-order shape term that is not hypothetical: at
    order 5 the shape term absorbs the 1/d term, B collapses towards zero, and
    every depth inverts to a fraction of a millimetre.
  * Per sample: a position on the wrong side of the fit's asymptote (no target
    can stand there), a depth outside the range the calibration was fitted
    across, and a row outside the run of rows that line was actually traced
    over - the shape term is an interpolation there and an extrapolation
    outside it, and an extrapolated polynomial is a curve with no measurement
    under it.

On the factory intrinsics: `--intrinsics` reads property 4027's depth_intrinsic
out of a `pika_calibration.py` manifest, checks it against the frame the
recording was taken at, and only then emits XYZ. What it does *not* do is
pretend that checks the lateral scale, and that is not a shortfall of this fit
but a property of the geometry: scaling fx and fy scales every lateral
coordinate and leaves every depth exactly as it was, so no target distance
measured along the viewing direction can test the lateral scale at all. The
plane-fit consistency check this tool reports (a flat target's points lying on
one plane to about a millimetre) is evidence the two image axes share one
pinhole model; it is not a lateral gauge either, for the same reason.

What does settle it is a lateral measurement, so the calibration now states
what that measurement would have to come back as. `lateral_prediction` says
where each fitted laser plane puts its line on a target at a given depth, in
millimetres, and `--lateral-span-mm` scores a tape read across the outer lines
of the target against it - the widest pair, because line identities are ranks
across the frame and not the order the lines land in. The predicted span goes
as 1/f, f being the focal length along the axis the lines are separated across
(fx for lines running top to bottom, fy for lines running left to right), so
the disagreement is the focal length's error directly. A calibration whose
measured span disagrees by more than LATERAL_TOLERANCE_FRACTION keeps its
depth - the depth was never in question - and loses its clean exit code.

Usage:

  python3 tools/pika_depth.py --calibrate captures/m4/flat-200mm*/scene.json \\
      captures/m4/flat-300mm*/scene.json captures/m4/flat-250mm*/scene.json \\
      --holdout-mm 250 --max-error-mm 10 \\
      --intrinsics calibration/20261121-222346/manifest.json \\
      --write captures/m4/depth_calibration.json

The held-out distance has to be among the captures given: `--holdout-mm` picks
one of them out of the fit, it does not go and look for one.

  python3 tools/pika_depth.py captures/m4/flat-250mm/scene.json \\
      --calibration captures/m4/depth_calibration.json --distance-mm 250 \\
      --out captures/m4/flat-250mm-depth

It reads captures; it never touches the device.
"""

import argparse
import json
import math
import os
import statistics
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pika_replay import load_recording, camera_tag_of as _camera_tag_of  # noqa: E402
# The private names are deliberate: "are these runs one experiment" is a
# question with one answer, and a second implementation of it in a second tool
# is how the two start disagreeing about which captures are comparable.
from pika_scene import (_settings_key, _settings_signature,  # noqa: E402
                        _usable_distance, _usable_tolerance, analyze,
                        load_recording, load_summary, observations,
                        settings_match)

CALIBRATION_NAME = 'depth_calibration.json'
POINTS_CSV = 'sparse_depth.csv'
POINTS_PLY = 'sparse_depth.ply'
REPORT_NAME = 'depth_report.json'

MODEL = ('across = A + B / distance_mm + sum_k c_k * ((along - along_centre) '
         '/ along_scale) ** k')

# Shape-term orders worth trying. Order 1 is "the line is straight in the
# image", which the bench data says it is not; past 5 the shape term starts
# eating the 1/d term (see MAX_CONDITION).
ROW_ORDERS = (1, 2, 3, 4, 5)

# Measured on the bench captures at the orders that fit: about 1.5e3, at every
# order from 1 to 5, once `along` is centred and scaled. A design matrix an
# order of magnitude worse than that is not a fit with a large error bar, it is
# two columns describing one thing, and the 1/d term is the one that loses.
MAX_CONDITION = 2.0e4

# A line with fewer samples than this is a fit through noise, and with fewer
# than order+2 samples it is an exact interpolation of them.
MIN_SAMPLES_PER_LINE = 12

# How far apart two cross-validated residuals have to be before they are
# different fits. At the orders where the shape term is already right, the next
# order's held-out residual differs from the one below it by float noise: 1e-16
# columns on an exact scene, against the 0.1 to 1 column a real trace leaves.
# Without a threshold the most complicated model wins on that noise, and the
# calibration reports an order it did not need.
ORDER_TIE_TOLERANCE_COLUMNS = 1e-6

# A fitted shape coefficient this far below the largest one in the same fit is
# the solver's own noise, not a bend in the line. It decides whether a line is
# called a plane or a curve locally like one: on an exactly straight scene the
# second-order term comes back at 1e-16 of the first, and on the bench captures
# it comes back at a few thousandths of it. Compared relatively because the
# coefficients are stated against a scaled `along` and their absolute size moves
# with the frame.
SHAPE_AFFINE_TOLERANCE = 1e-9

# How much of a held-out target has to come back inside the tolerance for the
# target to count as reconstructed. The target is one stationary plane, so its
# distance is one number and each line's median over its samples is that
# number's estimate - but a target whose distance is right with a third of its
# samples outside tolerance is a target no downstream surface could use, so the
# per-sample spread is judged too. Fixed here, before the numbers were seen.
ACCEPT_FRACTION = 0.9

# The depth a calibration is allowed to be asked for, as a multiple of the
# range it was fitted across. Extrapolating a 1/d fit past the distances it was
# measured at is how a calibration quietly returns its own asymptote.
RANGE_SLACK = 1.2

INTRINSIC_CAVEAT = ('the tape constrains the distance along the viewing '
                    'direction only: scaling fx and fy scales every lateral '
                    'coordinate and leaves every depth exactly as it was, so '
                    'no target distance measured along the viewing direction '
                    'can test the lateral scale. XYZ is provisional until a '
                    'lateral span is measured across the lines on the target '
                    'and scored with --lateral-span-mm')

# The schema string resources/pika_stereo_store.json declares; a
# `--intrinsics` path holding that schema is read as the store, not
# as a 4027 manifest.
STEREO_STORE_SCHEMA = 'pika-stereo-store-1'

# At least this many laser planes before the fan's non-concurrency means
# anything. Three planes meet in a point by construction, so the residual of
# their intersection is zero whatever the fit did; the first plane past three
# is the first one the check can fail on.
MIN_PLANES_FOR_CONCURRENCY = 4

# How far a lateral span measured on the target may sit from the span the fit
# predicts before the focal length behind the calibration is called wrong. Fixed
# here, before any span was measured: a tape across the outer lines of the bench
# card reads to about half a millimetre on a span of eighty-odd, which is well
# under a percent, so a percent-and-a-bit is what the instrument can actually
# support and anything tighter is arguing with the ruler rather than the fit.
LATERAL_TOLERANCE_FRACTION = 0.02


def _finite(*values):
    return all(value is not None and math.isfinite(value) for value in values)


def traced_positions(summary):
    """Every traced position of one scene summary, with no distance asked of it.

    Returns [(identity, along, across, source)]. This is what a reconstruction
    needs and nothing more: the depth of a position comes out of that line's fit
    and the position itself, so a scene nobody ever put a tape against is still a
    scene that can be reconstructed. The distance a scene was taped at is what a
    reconstruction is *scored* against, and it is passed in separately for that.

    `along`/`across` are the tracer's own axes, so they mean row/column for lines
    running top to bottom and column/row for lines running left to right; the
    reconstruction does not care which, the reader of the output does, and the
    axis is carried through to it.
    """
    source = str(summary.get('recording') or summary.get('source') or '?')
    out = []
    for track in summary.get('tracks') or []:
        identity = 'line-%s' % track.get('id')
        for along, across in track.get('rows') or []:
            if not _finite(float(along), float(across)):
                continue
            out.append((identity, float(along), float(across), source))
    return out


def line_samples(summary):
    """Every traced position of one scene summary, with its line and distance.

    Returns [(identity, distance_mm, along, across, source)]. This is the form a
    *fit* is built from: the distance is what the fit is a line through, so a
    summary with no `distance_mm` contributes nothing - a position with no
    distance attached to it cannot be put on that line. A reconstruction wants
    `traced_positions` instead, which asks no distance at all.
    """
    distance = _usable_distance(summary.get('distance_mm'))
    if distance is None:
        return []
    return [(identity, distance, along, across, source)
            for identity, along, across, source in traced_positions(summary)]


def identity_sets(summaries):
    """Which lines each summary traced, as {source: [identity, ...]}.

    The same check `pika_scene.py --fit` makes: a traced identity is a rank
    across the frame, so it names one physical line only while the same set of
    lines is visible.
    """
    sets = {}
    for summary in summaries:
        source = str(summary.get('recording') or summary.get('source') or '?')
        sets.setdefault(source, set()).update(
            'line-%s' % track.get('id')
            for track in summary.get('tracks') or [])
    return {source: sorted(names) for source, names in sets.items()}


def _basis(distances, alongs, order, centre, scale):
    return np.array([[1.0, 1.0 / distance]
                     + [((along - centre) / scale) ** power
                        for power in range(1, order + 1)]
                     for distance, along in zip(distances, alongs)])


def fit_line(samples, order):
    """One line's geometry, or why it could not be fitted.

    Returns (fit, problem). `fit` carries the coefficients in the order
    [A, B, c1..c_order] plus the along-centre and along-scale the shape term is
    stated against - both are needed to evaluate it again, and a calibration
    file that leaves them out is a list of numbers that mean nothing.

    The centre and scale are not cosmetics. Rows run to 959, so an unscaled
    cubic is 8.8e8 against a 1/d term of 5e-3, and the small column is the one
    that carries the distance: on the bench captures an unscaled design matrix
    sits at 3e5 to 4e10 and the order-4 fit inverts to depths under a
    millimetre. Scaled, the same fits sit at 1.5e3 and agree with each other.
    """
    if order < 1:
        return None, 'a shape term of order %d is not a shape term' % order
    distances = [sample[1] for sample in samples]
    alongs = [sample[2] for sample in samples]
    acrosses = [sample[3] for sample in samples]
    if len(samples) < MIN_SAMPLES_PER_LINE:
        return None, ('%d traced samples, under the %d a line needs to be '
                      'fitted' % (len(samples), MIN_SAMPLES_PER_LINE))
    distinct = len(set(distances))
    if distinct < 2:
        return None, ('its samples sit at %d distinct distance%s, and a line '
                      'through one distance says nothing about where the line '
                      'moves as the target moves'
                      % (distinct, '' if distinct == 1 else 's'))
    if not all(_finite(distance, along, across) for distance, along, across
               in zip(distances, alongs, acrosses)):
        return None, 'a sample is not a finite number'
    centre = float(statistics.mean(alongs))
    scale = max(1.0, max(abs(along - centre) for along in alongs))
    design = _basis(distances, alongs, order, centre, scale)
    observed = np.array(acrosses, dtype=float)
    coefficients, _residual, rank, values = np.linalg.lstsq(design, observed,
                                                            rcond=None)
    if rank < design.shape[1]:
        return None, ('the design matrix is rank %d where %d coefficients are '
                      'being asked for' % (rank, design.shape[1]))
    condition = (float(values[0] / values[-1])
                 if len(values) and values[-1] > 0.0 else float('inf'))
    if condition > MAX_CONDITION:
        return None, ('the design matrix is conditioned at %.3g, which says two '
                      'of its columns describe one thing: at this order the '
                      'shape term absorbs the 1/d term, and the distance is the '
                      'thing that goes missing' % condition)
    supports = {}
    for sample in samples:
        span = supports.setdefault(sample[4], [sample[2], sample[2]])
        span[0] = min(span[0], sample[2])
        span[1] = max(span[1], sample[2])
    # The rows every fitted capture traced. A line is traced over a different
    # row range in every capture - the top of the frame drops out at some
    # distances and not others - so outside this intersection the shape term is
    # being asked about rows it has no data for, and the shape and the 1/d term
    # trade against each other there. On the bench captures that shows up as the
    # plane through the 250 mm holdout: 0.50 mm over the rows every fitted
    # capture traced, 0.97 mm over all of them.
    support = [max(span[0] for span in supports.values()),
               min(span[1] for span in supports.values())]
    residuals = observed - design.dot(coefficients)
    return {
        'order': int(order),
        'samples': len(samples),
        'captures': len(supports),
        'distances': sorted(set(distances)),
        'along_centre': centre,
        'along_scale': scale,
        'along_min': float(min(alongs)),
        'along_max': float(max(alongs)),
        'along_support': [float(value) for value in support],
        'coefficients': [float(value) for value in coefficients],
        'residual_rms_columns': float(np.sqrt(np.mean(residuals ** 2))),
        'residual_max_columns': float(np.max(np.abs(residuals))),
        'condition': condition,
    }, None



def shape_at(fit, along):
    """Where this line sits at `along` for a target at infinite distance."""
    t = (float(along) - fit['along_centre']) / fit['along_scale']
    total = fit['coefficients'][0]
    for power, coefficient in enumerate(fit['coefficients'][2:], start=1):
        total += coefficient * t ** power
    return total


def predict_across(fit, distance, along):
    """Where the line is expected at `distance`, at `along`."""
    return fit['coefficients'][1] / float(distance) + shape_at(fit, along)


def depth_of(fit, along, across):
    """The distance one traced position inverts to, with no range gate.

    The same row-support and asymptote checks as `depth_at`, but a depth
    the calibration was never fitted near still comes back. The
    reconstruction keeps those as an estimate: a target 20 mm short of
    the calibration's floor is still 20 mm short, and a gauge that
    refuses to say so says nothing exactly when it is most needed.
    """
    if along < fit['along_min'] or along > fit['along_max']:
        return None, 'row-untraced'
    denominator = float(across) - shape_at(fit, along)
    if abs(denominator) < 1e-9:
        return None, 'at-asymptote'
    depth = fit['coefficients'][1] / denominator
    if not math.isfinite(depth) or depth <= 0.0:
        return None, 'behind-asymptote'
    return float(depth), None


def depth_at(fit, along, across, range_mm):
    """The distance one traced position inverts to, or (None, reason).

    The reasons are the gaps in the output, and each is a statement about the
    data rather than a fudge: `row-untraced` is the shape term being asked
    outside the rows it was measured over, `at-asymptote` and
    `behind-asymptote` are a position no laser plane could produce, and
    `out-of-range` is a depth the calibration was never fitted near.
    """
    depth, reason = depth_of(fit, along, across)
    if depth is None:
        return None, reason
    low, high = range_mm
    if depth < low or depth > high:
        return None, 'out-of-range'
    return depth, None


def cross_validate(samples, orders=ROW_ORDERS):
    """Leave-one-capture-out over the captures that would go into the fit.

    Returns {order: rms_columns or None}. The held-out thing is a *capture* the
    fit was not shown, at a distance the fit was fitted at: two distances cannot
    separate the constant from the 1/d term, so the leave-one-distance-out test
    milestone 4 used is not available to this model, and the only question the
    training data can answer is whether the shape term generalises to another
    placement of the same target.

    None for an order means the test could not run - with one capture per
    distance, leaving one out leaves one distance, and nothing can be fitted
    through one distance. That is reported rather than papered over: an order
    chosen without it is an order chosen on the training residual alone.
    """
    by_capture = {}
    for sample in samples:
        by_capture.setdefault(sample[4], []).append(sample)
    if len(by_capture) < 2:
        return dict((order, None) for order in orders)
    scores = {}
    for order in orders:
        errors = []
        for source in sorted(by_capture):
            held = by_capture[source]
            rest = [sample for name in sorted(by_capture) if name != source
                    for sample in by_capture[name]]
            fit, _problem = fit_line(rest, order)
            if fit is None:
                errors = None
                break
            errors.extend(predict_across(fit, sample[1], sample[2]) - sample[3]
                          for sample in held)
        scores[order] = (float(np.sqrt(np.mean(np.square(errors))))
                         if errors else None)
    return scores


def choose_order(scores):
    """The order with the best cross-validated residual, lowest on a tie.

    A tie is not two numbers printed to the same decimals: once the shape term
    is right, every order above it leaves the same residual down to float noise,
    and picking the last of those is picking a model for the noise it did not
    need. See ORDER_TIE_TOLERANCE_COLUMNS.
    """
    scored = [(value, order) for order, value in scores.items()
              if value is not None]
    if not scored:
        return min(ROW_ORDERS), False
    best = min(value for value, _order in scored)
    return (min(order for value, order in scored
                if value <= best + ORDER_TIE_TOLERANCE_COLUMNS), True)


def load_intrinsics(path):
    """The factory depth intrinsics out of a `pika_calibration.py` manifest.

    Property 4027 is the depth intrinsics blob; its `decoded` block already
    carries the pinhole parameters the reader parsed out of it, so this reads
    those rather than re-parsing the blob. The manifest's own provenance (when
    it was taken, the blob's hash) is kept, because a calibration file that
    says "fx = 657" without saying which device and which read said it cannot
    be checked later.

    Raises rather than returning None: an explicit `--intrinsics` that does not
    contain the intrinsics is a wrong path or a wrong manifest, and a
    reconstruction that quietly drops the intrinsics the user asked for would
    emit a depth map whose XYZ is silently missing.
    """
    with open(path) as handle:
        manifest = json.load(handle)
    if manifest.get('schema') == STEREO_STORE_SCHEMA:
        # The stereo store carries per-camera Brown intrinsics read
        # off the parameter pages and confirmed to sub-pixel against
        # the disparity field (Milestone 12 item 3). A `--intrinsics`
        # pointing here takes ONE camera's node - the store's left
        # camera, whose tag convention is the confirmed one - because
        # a single-camera fan calibration has one image geometry, and
        # it says so through the `camera` note below. The store's
        # cx (645-648) is 128 px away from the 4027 depth-intrinsic
        # cx (518); on a mixed-stream fan fit neither is audited
        # laterally, and the difference is stated here rather than
        # buried.
        camera = (manifest.get('ir_left') or {})
        needed = ('fx', 'fy', 'cx', 'cy')
        if not all(_finite(camera.get(key)) for key in needed):
            raise ValueError('%s: a %s schema without complete ir_left '
                             'intrinsics' % (path, STEREO_STORE_SCHEMA))
        width, height = (manifest.get('resolution') or [None, None])
        if not (width and height):
            raise ValueError('%s: no resolution to state the intrinsics '
                             'against' % path)
        return {
            key: float(camera[key]) for key in needed
        } | {
            'width': int(width), 'height': int(height),
            'source': path,
            'camera': 'ir_left',
            'taken_utc': (manifest.get('provenance') or {}).get('dumped_utc')
            if isinstance(manifest.get('provenance'), dict) else None,
            'caveat': INTRINSIC_CAVEAT + (' and taken from the stereo '
                                          'store\'s ir_left node, not a '
                                          '4027 depth-intrinsic read'),
        }
    for prop in manifest.get('properties') or []:
        if prop.get('property') != 4027:
            continue
        decoded = prop.get('decoded') or {}
        intrinsic = decoded.get('depth_intrinsic') or {}
        needed = ('fx', 'fy', 'cx', 'cy', 'width', 'height')
        if not all(_finite(intrinsic.get(key)) for key in needed):
            raise ValueError('%s: property 4027 decoded without a complete '
                             'depth_intrinsic' % path)
        return {
            key: float(intrinsic[key]) for key in needed
        } | {
            'source': path,
            'taken_utc': manifest.get('taken_utc'),
            'blob_sha256': prop.get('sha256'),
            'warnings': list(decoded.get('warnings') or []),
            'caveat': INTRINSIC_CAVEAT,
        }
    raise ValueError('%s: no property 4027 in this manifest, so there are no '
                     'depth intrinsics to read from it' % path)


def frame_size(summary):
    """The frame a scene summary was traced in, or None if it does not say.

    The frame size is what the intrinsics are stated against, so it travels with
    the summary rather than being looked up again at the point of use.
    """
    width, height = summary.get('width'), summary.get('height')
    if not width or not height:
        return None
    return int(width), int(height)


def check_intrinsics(intrinsics, width, height):
    """Why these intrinsics do not describe this frame, as a list of strings.

    The factory blob carries the frame size it was read at. Intrinsics for a
    different frame size are not the same camera: cx and cy are measured from a
    corner, so applying them to a frame of another size shifts the principal
    point by half the difference.
    """
    problems = []
    if not intrinsics:
        return ['no intrinsics: XYZ cannot be computed']
    if (int(intrinsics['width']), int(intrinsics['height'])) != (int(width),
                                                                 int(height)):
        problems.append('the intrinsics were read at %dx%d and this recording '
                        'is %dx%d' % (int(intrinsics['width']),
                                      int(intrinsics['height']),
                                      int(width), int(height)))
    for key in ('fx', 'fy'):
        if intrinsics[key] <= 0.0:
            problems.append('%s is %.6g, which is not a focal length'
                            % (key, intrinsics[key]))
    return problems


def to_xyz(intrinsics, axis, along, across, depth):
    """A reconstructed position, in millimetres in the depth camera's frame.

    The axis matters and is not cosmetic: `along` is a row for lines running
    top to bottom and a column for lines running left to right, and swapping
    fx/fy and cx/cy against it puts a 1.08 pixel-per-millimetre horizontal scale
    on the vertical axis.
    """
    row, column = (along, across) if axis == 'vertical' else (across, along)
    x = (float(column) - intrinsics['cx']) * depth / intrinsics['fx']
    y = (float(row) - intrinsics['cy']) * depth / intrinsics['fy']
    return x, y, depth


def plane_fit(points):
    """How flat a set of reconstructed points is, in millimetres.

    A flat target at a known distance is the one thing in this dataset that can
    be checked without a second instrument and without the tape: whatever the
    distance, the points of one plane have to lie on one plane. The residual of
    the best-fit plane is the internal consistency of the reconstruction - it
    says nothing about whether the plane is at 250 mm, and that is exactly why
    it is worth reporting next to the distance error: the two can fail in
    opposite directions.
    """
    if len(points) < 3:
        return None
    if any('x_mm' not in point for point in points):
        # Without the intrinsics there is no lateral coordinate, and a plane
        # through pixel positions says nothing about the scene.
        return None
    xyz = np.array([[point['x_mm'], point['y_mm'], point['z_mm']]
                    for point in points], dtype=float)
    centre = xyz.mean(axis=0)
    _singular, values, rotation = np.linalg.svd(xyz - centre, full_matrices=0)
    normal = rotation.T[:, -1]
    offsets = (xyz - centre).dot(normal)
    tilt = math.degrees(math.acos(min(1.0, abs(float(normal[2])))))
    return {
        'normal': [float(value) for value in normal],
        'tilt_from_viewing_deg': tilt,
        'z_range_mm': float(xyz[:, 2].max() - xyz[:, 2].min()),
        'offset_mm': float(centre.dot(normal)),
        'rms_mm': float(np.sqrt(np.mean(offsets ** 2))),
        'max_mm': float(np.max(np.abs(offsets))),
        'points': len(points),
    }



def shape_slope(fit, along):
    """d(across)/d(along) the fit implies at `along`, in columns per unit.

    The shape term is a polynomial in the *scaled* along coordinate, so the
    derivative carries the 1/along_scale. Differentiating the polynomial in t
    and forgetting that factor leaves a slope `along_scale` times too small,
    and the plane angle derived from it is wrong by the same amount.
    """
    total = 0.0
    t = (float(along) - fit['along_centre']) / fit['along_scale']
    for power, coefficient in enumerate(fit['coefficients'][2:], start=1):
        total += power * coefficient * t ** (power - 1)
    return total / fit['along_scale']

def _affine_shape(fit):
    """Whether a fit's shape term is straight in `along`, plane-wise.

    A fit is [A, B, c1, c2, ...]. c1 tilts the line and the plane that line
    implies is still exactly a plane; c2 and above are not. The comparison is
    against the largest coefficient in the same fit rather than against zero,
    because a scene that is exactly straight still comes back with c2 at float
    noise and calling that a bend would report an approximation where the
    geometry is exact.
    """
    coefficients = [float(value) for value in fit['coefficients']]
    if len(coefficients) <= 3:
        return True
    largest = max(abs(value) for value in coefficients)
    if not _finite(largest) or largest <= 0.0:
        return False
    return all(abs(value) <= SHAPE_AFFINE_TOLERANCE * largest
               for value in coefficients[3:])



def line_plane(fit, intrinsics, along_min=None, along_max=None, depth_mm=None,
               axis=None):
    """The laser plane one line's fit implies, in the depth camera's frame.

    The fit is `across = shape(along) + B / depth`. Put the pinhole image
    equations into it - the separation coordinate P and the along-line
    coordinate Q, with their own focal lengths and principal points - and clear
    the depth:

        f_p * P - f_q * shape'(c_q) * Q + (c_p - shape(c_q)) * Z = B

    That is a plane, and it is the thing this tool is really measuring: the
    per-line polynomial is that plane's shadow on the sensor. Stating the result
    as a plane is what makes the geometry checkable at all, because a plane has
    an angle, planes have angles *between* them, and a set of planes from one
    rigid projector has to meet.

    It is exact only when `shape` is affine in `along` - an order-1 fit or
    lower, where the line is straight in the frame. From order 2 up the shape
    term is a polynomial in `c_q + f_q*Q/Z`, which is not linear in the
    coordinates, so what this returns is the **tangent plane at the principal
    coordinate**: the plane the traced line is tangent to where it crosses the
    principal row (or column). `off_plane_mm` is then not a detail to be
    dismissed but the size of the approximation, and it is reported for that
    reason. A calibration whose traces leave their tangent planes by millimetres
    has not been given planes; it has been given curves that are locally
    plane-like.

    Reading at the principal coordinate is a convention that makes the plane
    unique and independent of the rows a line happened to be traced over. It is
    not a defence against lens distortion, and the earlier claim here that it
    was is wrong: for a radial model the displacement vanishes along the
    principal row, but the *slope* of a traced line there is still scaled by the
    distortion at that point, and only the principal point itself is untouched.
    This tool models no distortion at all, so the honest statement is that the
    plane carries whatever distortion the fit absorbed, not that it escaped it.
    """
    if not intrinsics:
        return None
    fx = float(intrinsics['fx'])
    fy = float(intrinsics['fy'])
    cx = float(intrinsics['cx'])
    cy = float(intrinsics['cy'])
    # `along` is the row for lines running top to bottom and the column for
    # lines running left to right, so which image axis carries the separation
    # and which carries the line changes with the axis. Getting this backwards
    # swaps fx for fy in the plane's angle and reports a plane that is the
    # mirror of the one the device made.
    horizontal = axis == 'horizontal'
    along_principal = cx if horizontal else cy
    across0 = shape_at(fit, along_principal)
    slope = shape_slope(fit, along_principal)
    if not _finite(across0, slope):
        return None
    if horizontal:
        raw = np.array([-fx * slope, fy, cy - across0], dtype=float)
    else:
        raw = np.array([fx, -fy * slope, cx - across0], dtype=float)
    norm = float(np.linalg.norm(raw))
    if norm <= 0.0:
        return None
    normal = raw / norm
    plane = {
        'normal': [float(value) for value in normal],
        'offset_mm': float(fit['coefficients'][1]) / norm,
        'axis': 'horizontal' if horizontal else 'vertical',
        'across_at_principal': across0,
        'slope_at_principal_columns_per_unit': slope,
        # The shape term is the polynomial part of the fit, in [A, B, c1, c2..].
        # A constant or a first-power term keeps the substitution above linear
        # and the plane is the plane; anything from c2 up is a power of
        # `c_q + f_q*Q/Z` and is not. Compared against the largest coefficient
        # in the same fit rather than against zero: a genuinely straight scene
        # still comes back with a second-order term at float noise, and calling
        # that a bend would report a tangent plane where there is a plane.
        'exact': _affine_shape(fit),
        # B is f * x0, so B / fx is where the plane crosses the frame's x axis.
        # Kept under the name the report already uses so the plane block and
        # the older one-line summary cannot drift apart.
        'offset_from_viewing_axis_mm': float(fit['coefficients'][1]) / fx,
        # The angle the plane makes with the viewing direction: a plane
        # containing the viewing axis is 0 deg, a plane perpendicular to it
        # would be 90 deg and carry no depth at all.
        'triangulation_deg': math.degrees(math.asin(min(1.0, abs(normal[2])))),
    }
    if along_min is not None and along_max is not None:
        worst = 0.0
        for step in range(65):
            along = along_min + (along_max - along_min) * step / 64.0
            worst = max(worst, abs(shape_at(fit, along) -
                                   (across0 + slope * (along - along_principal))))
        plane['off_plane_columns'] = worst
        if _finite(depth_mm) and depth_mm > 0.0:
            plane['off_plane_mm'] = worst * float(depth_mm) / fx
    return plane


def laser_fan(calibration):
    """The fitted lines as one fan of laser planes, and how well they meet.

    Every traced line is the shadow of one plane through the projector's
    aperture, so the fitted planes are not seven independent curves: they are
    one rigid fan, and they have to intersect. The residual of that
    intersection is a check on the whole model that no per-line fit can
    express - seven curves can each fit their own pixels perfectly and still
    describe a projector that does not exist.

    What the check does not do, and the report says so rather than leaving it
    to the reader: it does not test the lateral scale. Planes that meet can
    still be the wrong size - the residual is a consistency check on the fit,
    not a gauge of the focal length. Only a lateral measurement on the target
    says how big the fan is.

    A plane contains a direction exactly when its normal is perpendicular to
    it, so the direction every plane in a fan contains is the null direction of
    the stacked normals, and the rank of those normals is a statement about the
    device:

      rank 2 - all normals perpendicular to one direction. This is the fan a
        projector with a single baseline makes, and the planes meet in a line.
        The least-squares answer is the point of that line nearest the origin,
        and where along the line the apex sits is not determined at all.
      rank 3 - the planes share no direction. They meet in a point, and no
        rigid projector with one baseline and one aperture produces that.
      rank 1 - every plane parallel. Nothing to intersect.

    The rank is therefore reported rather than used to bail out: an earlier
    version of this function returned None for rank 2, which is precisely the
    case a real fan is made of.
    """
    intrinsics = calibration.get('intrinsics')
    lines = calibration.get('lines') or []
    axis = calibration.get('axis')
    if not intrinsics or len(lines) < MIN_PLANES_FOR_CONCURRENCY:
        return None
    planes = []
    for line in lines:
        # Recomputed from the intrinsics in this calibration, never read back
        # out of `line['plane']`: a cached plane was built from whatever
        # intrinsics were in force when it was written, so re-scoring against a
        # different focal length would silently score the old one and report
        # the difference as a finding.
        plane = line_plane(line, intrinsics, axis=axis)
        if plane:
            planes.append((line['identity'], plane))
    if len(planes) < MIN_PLANES_FOR_CONCURRENCY:
        return None
    normals = np.array([plane['normal'] for _identity, plane in planes],
                       dtype=float)
    offsets = np.array([plane['offset_mm'] for _identity, plane in planes],
                       dtype=float)
    apex, _residual, rank, _values = np.linalg.lstsq(normals, offsets,
                                                     rcond=None)
    if rank < 2:
        return None
    _left, singular, rotation = np.linalg.svd(normals, full_matrices=0)
    widest = float(singular[0])
    # How close the normals come to sharing one direction. Zero means they do
    # and the fan has a common line; a value near one means the least-weighted
    # direction reported below is an artefact of the fit, not an axis.
    degeneracy = float(singular[-1] / widest) if widest > 0.0 else 1.0
    offsets_from_apex = normals.dot(apex) - offsets
    free = len(planes) - rank
    sigma = (float(np.sqrt(np.sum(offsets_from_apex ** 2) / free))
             if free > 0 else 0.0)
    uncertainty = None
    if sigma > 0.0 and rank == 3:
        try:
            uncertainty = [float(value) * sigma for value in
                           np.sqrt(np.diag(np.linalg.inv(normals.T.dot(
                               normals))))]
        except np.linalg.LinAlgError:
            uncertainty = None
    dihedral = []
    for (first, a), (second, b) in zip(planes, planes[1:]):
        cosine = min(1.0, max(-1.0, abs(float(np.dot(a['normal'],
                                                    b['normal'])))))
        dihedral.append({'pair': '%s^%s' % (first, second),
                         'deg': math.degrees(math.acos(cosine))})
    return {
        'planes': len(planes),
        'rank': int(rank),
        'apex_mm': [float(value) for value in apex],
        'apex_axis': [float(value) for value in rotation[-1]],
        # Rank 2 is a fan about a line: the apex below is one point on that
        # line and where it sits along it is unconstrained. Rank 3 is a point,
        # and a point is what a projector with one baseline is not. Rank 1 -
        # every plane parallel - never reaches here; it is refused above.
        'apex_is_a_line': int(rank) == 2,
        'normals_share_a_direction': bool(degeneracy <= 1e-6),
        'normal_degeneracy': degeneracy,
        'apex_uncertainty_mm': uncertainty,
        'non_concurrency_rms_mm': sigma,
        'non_concurrency_max_mm': float(np.max(np.abs(offsets_from_apex))),
        'per_plane_mm': dict((identity, float(value))
                             for (identity, _plane), value
                             in zip(planes, offsets_from_apex)),
        'dihedral_deg': dihedral,
        'offset_spread_mm': float(offsets.max() - offsets.min()),
        'does_not_test': ('the lateral scale: planes that meet can still be '
                          'the wrong size, so this says the fit describes one '
                          'rigid fan and says nothing about how large it is'),
    }


def lateral_prediction(calibration, distance_mm=None):
    """Where the fitted laser planes put their lines on a target, in mm.

    This is the quantity a tape measure can reach. A laser plane crosses the
    height of the optical axis (the axis the lines are separated along, at its
    principal coordinate) at depth Z at

        P = (B - (c_p - shape(c_q)) * Z) / f_p

    where P is x for lines running top to bottom and y for lines running left
    to right. So the spacing between adjacent lines on the target is a number
    in millimetres the fit predicts and a ruler on the card can check. It goes
    as 1/f_p, which is exactly why the depth sweep cannot settle it and exactly
    why one lateral measurement can.
    """
    intrinsics = calibration.get('intrinsics')
    lines = calibration.get('lines') or []
    if not intrinsics or not lines:
        return None
    if distance_mm is None:
        span = calibration.get('fitted_range_mm')
        if not span:
            return None
        distance_mm = 0.5 * (span[0] + span[1])
    try:
        distance_mm = float(distance_mm)
    except (TypeError, ValueError):
        return None
    if not _finite(distance_mm) or distance_mm <= 0.0:
        return None
    # `along` is the row for vertical lines and the column for horizontal ones,
    # so the coordinate the shape term is read at and the coordinate the span
    # is measured along are a swapped pair depending on the axis.
    horizontal = calibration.get('axis') == 'horizontal'
    along_principal = float(intrinsics['cx'] if horizontal
                            else intrinsics['cy'])
    focal = float(intrinsics['fy'] if horizontal else intrinsics['fx'])
    principal = float(intrinsics['cy'] if horizontal else intrinsics['cx'])
    key = 'y_mm' if horizontal else 'x_mm'
    positions = []
    for line in lines:
        across0 = shape_at(line, along_principal)
        positions.append({
            'identity': line['identity'],
            key: (float(line['coefficients'][1]) -
                  (principal - across0) * distance_mm) / focal,
        })
    if any(not _finite(point[key]) for point in positions):
        return None
    # A tape across the card reads the widest separation between any two lines,
    # not the difference between the first and last identity: identities are
    # ranks across the frame and the lines are not guaranteed to be numbered in
    # the order they land on the target. Taking the last minus the first would
    # score a real measurement against a number that is not the one made.
    low = min(positions, key=lambda point: point[key])
    high = max(positions, key=lambda point: point[key])
    return {
        'distance_mm': distance_mm,
        'axis': key,
        'lines': positions,
        'spacing_mm': [{'pair': '%s^%s' % (first['identity'],
                                           second['identity']),
                        'mm': second[key] - first[key]}
                       for first, second in zip(positions, positions[1:])],
        'span_pair': '%s^%s' % (low['identity'], high['identity']),
        'span_mm': high[key] - low[key],
    }


def check_lateral_scale(calibration, measured_span_mm, distance_mm=None):
    """Score a lateral span measured across the lines on the target.

    The one measurement that closes the intrinsic caveat, and it needs no
    second instrument: the fit predicts how far apart the outermost traced
    lines sit on a target at a known depth, and a tape across the card says
    what they really are. Because the predicted span goes as 1/f, the
    disagreement is the focal length's error directly - a span measured 1%
    wider than predicted means the focal length behind it is 1% too large.

    What it settles is the scale along the one axis the span was measured
    across, at the one depth it was measured at. It does not settle the other
    image axis, the skew between them, or the behaviour off that depth, and the
    report says so rather than letting a passing score stand for all three.
    """
    predicted = lateral_prediction(calibration, distance_mm)
    if not predicted:
        return None
    try:
        measured = float(measured_span_mm)
    except (TypeError, ValueError):
        return None
    span = predicted['span_mm']
    if (not _finite(measured) or measured <= 0.0 or not _finite(span)
            or span <= 0.0):
        return None
    intrinsics = calibration['intrinsics']
    # The focal length the span is carried by is the one along the axis the
    # lines are separated along, which is fy for lines running left to right.
    focal_key = 'fy' if calibration.get('axis') == 'horizontal' else 'fx'
    focal = float(intrinsics[focal_key])
    error = measured - span
    fraction = abs(error) / span
    return {
        'distance_mm': predicted['distance_mm'],
        'axis': predicted['axis'],
        'predicted_span_mm': span,
        'measured_span_mm': measured,
        'error_mm': error,
        'error_fraction': fraction,
        'tolerance_fraction': LATERAL_TOLERANCE_FRACTION,
        'focal_key': focal_key,
        'intrinsics_focal': focal,
        'implied_focal': focal * span / measured,
        'status': ('consistent' if fraction <= LATERAL_TOLERANCE_FRACTION
                   else 'inconsistent'),
    }


def lateral_score_blocker(calibration, measured_span_mm, distance_mm=None):
    """Why a lateral span was given and cannot be scored, in one sentence.

    Saying "there is nothing to score it against" without saying which of the
    four reasons it was pushes the reader back into the report to work out
    whether they forgot the intrinsics, gave a nonsense distance, or handed
    over a calibration with one line in it - and the last of those is the one
    that changes what the measurement would have been worth.
    """
    if not calibration.get('intrinsics'):
        return ('this calibration has no intrinsics, so its lines have no '
                'millimetres to compare a tape against')
    if len(calibration.get('lines') or []) < 2:
        return ('this calibration has fewer than two fitted lines, so there is '
                'no span between lines to compare a tape against')
    try:
        float(measured_span_mm)
    except (TypeError, ValueError):
        return 'the span handed over is not a number'
    if distance_mm is not None:
        try:
            distance = float(distance_mm)
        except (TypeError, ValueError):
            return 'the distance the span was measured at is not a number'
        if not _finite(distance) or distance <= 0.0:
            return ('the distance the span was measured at is %r, and a target '
                    'has to be a positive finite distance in front of the '
                    'camera' % (distance_mm,))
    return ('the lines this calibration fitted all land at the same place on '
            'the target, so there is no span between them for a tape to have '
            'measured')


def supported_range(calibration):
    """The distances this calibration will answer for, in millimetres.

    The fitted distances, widened by RANGE_SLACK. Widening rather than using
    the exact endpoints is because the endpoints are where the samples are, not
    where the fit stops being the same curve, and a target a little outside the
    calibrated range gets a number that is then trusted.
    """
    distances = sorted({sample['distance_mm']
                        for sample in calibration.get('sources') or []})
    if not distances:
        return None
    low, high = distances[0], distances[-1]
    if high <= low:
        return None
    pad = (high - low) * (RANGE_SLACK - 1.0)
    return (max(1.0, low - pad), high + pad)


MATCH_TOLERANCE_FRACTION = 0.5


def _identity_index(identity):
    """The number in a 'line-N' identity, or None if it is not one."""
    try:
        return int(str(identity).rsplit('-', 1)[1])
    except (ValueError, IndexError):
        return None


def _track_representative(track):
    """One (along, across) point standing for a traced line in matching.

    The tracer carries a `mid` and a `mid_along` for exactly this; a summary
    that predates them, or a synthetic one, is read from the middle of its rows.
    """
    along = track.get('mid_along')
    across = track.get('mid')
    if along is not None and across is not None and _finite(float(along),
                                                              float(across)):
        return float(along), float(across)
    rows = track.get('rows') or []
    if rows:
        along, across = rows[len(rows) // 2]
        if _finite(float(along), float(across)):
            return float(along), float(across)
    return None


def _min_line_spacing(lines):
    """The narrowest gap between neighbouring lines' asymptotes, over the rows
    every line was fitted across. Half of it is how far a traced line may sit
    from the calibration line it is matched to before it is more likely that
    line's neighbour: the lines are evenly spaced, so a match further than half
    the gap has crossed the midpoint between two lines.
    """
    if len(lines) < 2:
        return None
    supports = [line.get('along_support') for line in lines
                if line.get('along_support')]
    if not supports:
        return None
    low = max(support[0] for support in supports)
    high = min(support[1] for support in supports)
    if not high > low:
        return None
    narrowest = None
    steps = 40
    for step in range(steps + 1):
        along = low + (high - low) * step / steps
        positions = sorted(shape_at(line, along) for line in lines)
        for index in range(len(positions) - 1):
            gap = positions[index + 1] - positions[index]
            if narrowest is None or gap < narrowest:
                narrowest = gap
    return narrowest


def _assign_tracks_to_lines(tracks, lines, distance_mm, tolerance):
    """Assign each traced line to a calibration line when the distance is known.

    With a tape distance the assignment is a small dynamic program, not a search
    over anchors: every calibration line has a predicted position at that
    distance, and the traced lines keep their left-to-right order. The DP walks
    the traced lines in that order and either skips a calibration line (it was
    not visible) or matches the next traced line to it, paying the column
    residual. A match is only allowed within `tolerance`, so a line that has
    moved up a rank cannot be quietly matched to the wrong physical line: the
    wrong line's predicted position at the known distance is more than half the
    line spacing away.

    Returns [(track, identity)] in the original track order when every traced
    line can be placed, or None when one cannot. None is not a reason to trust
    the rank; it means the geometry does not support a position assignment.
    """
    ordered = sorted(lines.values(), key=lambda line: (
        _identity_index(line['identity'])
        if _identity_index(line['identity']) is not None else 0,
        line['identity']))
    representatives = []
    for index, track in enumerate(tracks):
        if not (track.get('rows') or []):
            continue
        point = _track_representative(track)
        if point is not None:
            representatives.append((point[1], point[0], index, track))
    if not representatives or len(representatives) > len(ordered):
        return None
    representatives.sort(key=lambda item: item[0])
    count = len(representatives)
    slots = len(ordered)
    inf = float('inf')
    cost = [[inf] * (slots + 1) for _ in range(count + 1)]
    parent = [[None] * (slots + 1) for _ in range(count + 1)]
    for slot in range(slots + 1):
        cost[0][slot] = 0.0
        if slot:
            parent[0][slot] = (0, slot - 1, None)
    for row in range(1, count + 1):
        across, along, _index, _track = representatives[row - 1]
        for slot in range(1, slots + 1):
            best = cost[row][slot - 1]
            choice = (row, slot - 1, None)
            predicted = predict_across(ordered[slot - 1], distance_mm, along)
            residual = abs(across - predicted)
            if residual <= tolerance and cost[row - 1][slot - 1] + residual < best:
                best = cost[row - 1][slot - 1] + residual
                choice = (row - 1, slot - 1, slot - 1)
            cost[row][slot] = best
            parent[row][slot] = choice
    if not math.isfinite(cost[count][slots]):
        return None
    matched = {}
    row, slot = count, slots
    while row > 0:
        choice = parent[row][slot]
        if choice is None:
            return None
        previous_row, previous_slot, line_index = choice
        if line_index is not None:
            matched[representatives[row - 1][2]] = ordered[line_index]['identity']
        row, slot = previous_row, previous_slot
    if len(matched) != len(tracks):
        return None
    return [(track, matched[index])
            for index, track in enumerate(tracks) if index in matched]


def match_tracks_to_lines(tracks, lines, range_mm, distance_mm=None):
    """Assign each traced line to a calibration line by position, not by rank.

    A traced identity has been the line's rank across the frame, which names one
    physical line only while the same set of lines is visible. A curved or
    partly-occluded object drops lines, and every rank after a dropped line
    moves up, so rank-N names a different physical line and its position
    inverts through the wrong fit - which is what turns a curved scene into a
    wall of behind-asymptote refusals. This matches by position instead.

    When the scene carries a tape distance, the assignment is the dynamic
    program in `_assign_tracks_to_lines`: each calibration line has a predicted
    position at that distance, and the traced lines keep their left-to-right
    order. When no distance is known, the lines still keep their order and share
    one parallax offset (B/d), so an order-preserving walk with one global
    offset recovers the assignment; the offset is what disambiguates a uniform
    one-line shift, because a shifted assignment implies a depth outside the
    supported range.

    Returns [(track, identity_or_None)] when a position assignment exists, or
    None when none does. None is not a reason to trust the rank: the caller
    must decide whether the scene's own ranks are safe to use at all.
    """
    ordered = sorted(lines.values(), key=lambda line: (
        _identity_index(line['identity'])
        if _identity_index(line['identity']) is not None else 0,
        line['identity']))
    representatives = []
    for track in tracks:
        if not (track.get('rows') or []):
            continue
        point = _track_representative(track)
        if point is not None:
            representatives.append((point[1], point[0], track))
    if len(ordered) < 2 or not representatives:
        return None
    narrowest = _min_line_spacing(ordered)
    if not narrowest:
        return None
    tolerance = narrowest * MATCH_TOLERANCE_FRACTION
    if distance_mm is not None:
        distance = _usable_distance(distance_mm)
        if distance is not None:
            return _assign_tracks_to_lines(tracks, lines, distance, tolerance)
    representatives.sort(key=lambda item: item[0])
    best = None
    for anchor in range(len(ordered)):
        first_across, first_along, _track = representatives[0]
        # NOTE (2026-12-06): a depth-parameterised walk (line j at
        # shape_at(j) + B_j/d) was measured here: it fixed the
        # shared-offset wall round on bench07-rerun-4 (8/8 tracks) and
        # improved the flat-250 holdout, but unconditionally it changed
        # the no-tape alias rerun-1 lands on (275 -> 184, both aliases
        # of an untaped scene). It therefore runs only inside
        # _walk_one_surface for scenes that carry a tape reading; the
        # strict walk and every untaped scene stay on this historical
        # walk bit-for-bit. Diagnosis stays in progress.md.
        offset = first_across - shape_at(ordered[anchor], first_along)
        if not math.isfinite(offset) or offset == 0.0:
            continue
        index = anchor
        assignment = []
        residual = 0.0
        implied = []
        for across, along, track in representatives:
            while (index < len(ordered)
                   and shape_at(ordered[index], along) + offset < across - tolerance):
                index += 1
            if (index < len(ordered)
                    and abs(shape_at(ordered[index], along) + offset - across)
                    <= tolerance):
                assignment.append((track, ordered[index]['identity']))
                residual += abs(shape_at(ordered[index], along) + offset - across)
                implied.append(ordered[index]['coefficients'][1] / offset)
                index += 1
            else:
                assignment.append((track, None))
        if not implied:
            continue
        implied.sort()
        median = implied[len(implied) // 2]
        if not range_mm[0] <= median <= range_mm[1]:
            continue
        matched = sum(1 for _track, identity in assignment if identity is not None)
        candidate = (matched, -residual, assignment)
        if best is None or (candidate[0], candidate[1]) > (best[0], best[1]):
            best = candidate
    return best[2] if best else None


# Step 10: per-track identity at the track's own depth. One frame can
# hold two surfaces - a wall at 332 mm and the desk a ball sits on at
# 270 mm - both carrying legal instances of the SAME fan lines, and a
# point's own inversion cannot name its line: with depth free, every
# line hypothesis fits equally well, and line j at depth d sits
# exactly where line j+1 sits at the alias depth 1/d' = 1/d +
# spacing/|c1|. What separates surfaces is that the points of ONE
# surface share ONE parallax offset from their lines' grids, so the
# decode runs the order-preserving walk repeatedly, one surface per
# round, at a tolerance tighter than the half-spacing the
# single-surface walk uses. The round gate widens only ABOVE the
# supported range: the alias always lands nearer than the surface it
# aliases, so a below-the-floor median is the aliasing the range gate
# exists to stop. See match_tracks_multi_surface in
# engine_rust/src/pika_reconstruct.rs, the record.

SURFACE_MATCH_TOLERANCE_PX = 20.0
SURFACE_RANGE_SLACK = 1.25
SURFACE_RESIDUAL_TIE_PX = 5.0
MAX_SURFACE_ROUNDS = 5

# When the scene carries an operator tape reading, a round's candidates are
# separated by |median - tape| instead of by residual: the constant-depth
# surface hypothesis cannot tell a wrapped ball's arc from its own alias
# (the locus is not constant-depth, and the alias sits inside the supported
# range - bench07-rerun-4, 2026-12-06), but the tape reading says where the
# foreground object is.  The tie band is the wrap's half-spread plus the
# calibration's own error, not a fudge: two candidates within it are not
# separated by the tape either.
SURFACE_TAPE_TIE_MM = 30.0


def _walk_one_surface(tracks, ordered, tolerance, gate, prior, tape_mm=None):
    """One order-preserving walk over the still-undecoded tracks at one
    shared distance (line j at shape_at(j) + B_j/d), gated to `gate`
    depths. `prior` is the depth interval already decoded in this scene;
    it only separates candidates that the secondary score ties. `tape_mm`
    is the operator tape reading for the scene, when there is one, and
    replaces the residual as the secondary score when present."""
    representatives = []
    for index, track in enumerate(tracks):
        point = _track_representative(track)
        if point is not None:
            representatives.append((point[1], point[0], index))
    if not representatives or len(ordered) < 2:
        return None
    representatives.sort(key=lambda item: item[0])
    best = None
    for anchor in range(len(ordered)):
        first_across, first_along, _index = representatives[0]
        offset = first_across - shape_at(ordered[anchor], first_along)
        if not math.isfinite(offset) or offset == 0.0:
            continue
        # The depth-parameterised prediction (line j at shape_at(j) +
        # B_j/d) runs only for scenes that carry a tape reading: it is
        # the configuration the taped bench procedure needs
        # (bench07-rerun-4, 2026-12-06 - the shared-offset walk drops
        # the arc tracks there), and without a tape the identity of a
        # wrapped ball is under-determined anyway, so every untaped
        # control stays on the historical shared-offset walk
        # bit-for-bit (rerun-1, flat-250, the m5 fixtures).
        parameterised = tape_mm is not None and math.isfinite(tape_mm)
        distance = None
        if parameterised:
            distance = ordered[anchor]['coefficients'][1] / offset
            if not math.isfinite(distance) or distance <= 0.0:
                continue
        index = anchor
        matched = {}
        residual = 0.0
        implied = []
        for across, along, track_index in representatives:
            if parameterised:
                def pred(j, along=along, distance=distance):
                    return (shape_at(ordered[j], along)
                            + ordered[j]['coefficients'][1] / distance)
            else:
                def pred(j, along=along, offset=offset):
                    return shape_at(ordered[j], along) + offset
            while index < len(ordered) and pred(index) < across - tolerance:
                index += 1
            if index < len(ordered) and abs(pred(index) - across) <= tolerance:
                residual += abs(pred(index) - across)
                implied.append(distance if parameterised
                               else ordered[index]['coefficients'][1] / offset)
                matched[track_index] = ordered[index]['identity']
                index += 1
        if not implied:
            continue
        implied.sort()
        median = implied[len(implied) // 2]
        if not gate[0] <= median <= gate[1]:
            continue
        if tape_mm is not None and math.isfinite(tape_mm):
            secondary = abs(median - tape_mm)
            tie = SURFACE_TAPE_TIE_MM
        else:
            secondary = residual
            tie = SURFACE_RESIDUAL_TIE_PX

        def gap(candidate_median):
            if prior is None:
                return 0.0
            low, high = prior
            if candidate_median < low:
                return low - candidate_median
            if candidate_median > high:
                return candidate_median - high
            return 0.0

        candidate = (len(matched), secondary, median, matched)
        if best is None:
            best = candidate
            continue
        if candidate[0] != best[0]:
            if candidate[0] > best[0]:
                best = candidate
            continue
        if abs(candidate[1] - best[1]) > tie:
            if candidate[1] < best[1]:
                best = candidate
            continue
        if gap(candidate[2]) < gap(best[2]):
            best = candidate
    return best


def match_tracks_multi_surface(tracks, lines, range_mm, distance_mm=None,
                               tape_mm=None):
    """Match every track that can be matched, surfaces one round at a
    time. Returns a full [(track, identity)] assignment when every
    track with a representative got one identity, so a single-surface
    scene takes exactly the historical path (match_tracks_to_lines,
    unchanged).

    When some tracks placed and others could not be placed by any
    surface, returns the partial assignment - the placed tracks with
    their identity, the rest None - and the caller keeps what placed
    and reports what dropped (fix 2, operator decision 2026-12-06).
    The partial answer is only returned when at least one track
    placed. Returns None when no track placed at all, so the rank
    fallback and the refusal paths are what they were for a scene
    that cannot be placed at all.

    `tape_mm` is the operator tape reading, when the scene carries
    one: it separates rounds whose candidates the residual cannot (a
    wrapped ball and its alias), and does nothing else."""
    strict = match_tracks_to_lines(tracks, lines, range_mm, distance_mm)
    if (strict is not None
            and all(identity is not None for _track, identity in strict)):
        return strict
    if range_mm is None:
        # No depth window to gate a surface by: nothing separates one
        # offset from another, and the rounds would invent surfaces.
        return None
    ordered = sorted(lines.values(), key=lambda line: (
        _identity_index(line['identity'])
        if _identity_index(line['identity']) is not None else 0,
        line['identity']))
    narrowest = _min_line_spacing(ordered)
    if not narrowest:
        return None
    tolerance = min(SURFACE_MATCH_TOLERANCE_PX, narrowest * 0.5)
    gate = (range_mm[0], range_mm[1] * SURFACE_RANGE_SLACK)
    remaining = [track for track in tracks if _track_representative(track) is not None]
    decoded = {}
    surfaces = []
    for _round in range(MAX_SURFACE_ROUNDS):
        if not remaining:
            break
        prior = None
        if surfaces:
            prior = (min(surfaces), max(surfaces))
        round_result = _walk_one_surface(remaining, ordered, tolerance, gate,
                                         prior, tape_mm)
        if round_result is None:
            # This surface placed nothing. Keep what the earlier
            # rounds placed; the rest drops (fix 2).
            break
        matched, _residual, median, assignment = round_result
        for track_index, identity in assignment.items():
            decoded[id(remaining[track_index])] = identity
        surfaces.append(median)
        remaining = [track for track in remaining
                     if id(track) not in decoded]
    if remaining and not decoded:
        # No surface placed anything: the historical all-or-nothing
        # answer, so the rank fallback and the refusal paths stay
        # exactly what they were.
        return None
    return [(track, decoded.get(id(track)))
            for track in tracks if _track_representative(track) is not None]


def decode_line_identities(summaries):
    """Rewrite each capture's track ids onto one physical line numbering.

    A traced id is the line's rank across the frame, so a capture that loses a
    line renumbers every line after it. Pooling such captures into one fit is
    the defect the old rank guard refused to paper over. Instead of refusing,
    decode: captures that see the full set of lines are fitted provisionally by
    rank, and every other capture is matched to those provisional lines by
    position at its own known distance. The result is a list of summaries whose
    tracks carry canonical ids, ready for the ordinary fit.

    Captures that cannot be decoded are left as they came in. The caller still
    refuses a sweep whose decoded identities disagree, so an ambiguous capture
    is reported rather than silently averaged.
    """
    measured = [summary for summary in summaries
                if _usable_distance(summary.get('distance_mm')) is not None]
    if not measured:
        return list(summaries)
    traced = identity_sets(measured)
    if len({tuple(names) for names in traced.values() if names}) <= 1:
        return list(summaries)
    axes = sorted({summary.get('line_axis') or 'horizontal'
                   for summary in measured})
    signatures = sorted({_settings_signature(summary) or '?'
                         for summary in measured})
    if len(axes) > 1 or len({_settings_key(s) for s in signatures}) > 1:
        return list(summaries)
    counts = [len(summary.get('tracks') or []) for summary in measured]
    widest = max(counts)
    if widest < 2:
        return list(summaries)
    reference = [summary for summary in measured
                 if len(summary.get('tracks') or []) == widest]
    reference_sets = {tuple(sorted(track.get('id')
                                   for track in summary.get('tracks') or []))
                      for summary in reference}
    if len(reference_sets) > 1:
        # The widest captures do not agree on which lines they saw, so there is
        # no provisional line set to decode the rest against. This is the
        # genuinely ambiguous case the old rank guard refused outright.
        return list(summaries)
    provisional = []
    for summary in reference:
        tracks = sorted(summary.get('tracks') or [],
                        key=lambda track: (_track_representative(track)
                                           or (0.0, 0.0))[1])
        decoded = dict(summary)
        decoded['tracks'] = [dict(track, id=index)
                             for index, track in enumerate(tracks)]
        provisional.append(decoded)
    by_identity = {}
    for summary in provisional:
        for sample in line_samples(summary):
            by_identity.setdefault(sample[0], []).append(sample)
    lines = {}
    for identity, samples in by_identity.items():
        chosen, _cross_validated = choose_order(cross_validate(samples))
        fit, _problem = fit_line(samples, chosen)
        if fit is not None:
            fit['identity'] = identity
            lines[identity] = fit
    if len(lines) < 2:
        return list(summaries)
    limits = supported_range({
        'sources': [{'distance_mm': _usable_distance(summary.get('distance_mm'))}
                    for summary in provisional]})
    if not limits:
        return list(summaries)
    narrowest = _min_line_spacing(list(lines.values()))
    if not narrowest:
        return list(summaries)
    tolerance = narrowest * MATCH_TOLERANCE_FRACTION
    decoded = []
    for summary in summaries:
        distance = _usable_distance(summary.get('distance_mm'))
        tracks = list(summary.get('tracks') or [])
        if distance is None or not tracks:
            decoded.append(summary)
            continue
        assignment = _assign_tracks_to_lines(tracks, lines, distance, tolerance)
        if assignment is None or len(assignment) != len(tracks):
            decoded.append(summary)
            continue
        new = dict(summary)
        new['tracks'] = [dict(track, id=_identity_index(identity))
                         for track, identity in assignment]
        decoded.append(new)
    return decoded


# The device's metadata camera tag (modal UVCH field 1) per IR camera.
# LEGACY: the tag is a noisy label - it flips within a capture and inverts
# between captures at the same distance (progress.md 2026-12-07) - so it no
# longer groups the per-camera fit; summaries_by_camera groups by exposure
# bit (CAMERA_BITS) instead. Kept for the tag helper and old artifacts.
CAMERA_TAGS = {3084: 'IR_L', 3340: 'IR_R'}

# The exposure bit (UVCH field 4) per IR camera, and the store name each is
# given in the per-camera fit. Every period carries one bit1 buffer and one
# bit0 buffer, one per physical camera; the bit is exact where the tag is
# not.
#
# Pinned twice, independently:
# - Cover test (physical): covering the left lens darkened every bit0 buffer
#   (bench08 stereo-400-covered-left), so bit0 is the scanner's left window.
# - Content (2026-12-07, scratchpad/bit_camera_plane_probe.py): the shipped
#   store extrinsics must map one bit's reconstructed line points onto the
#   other bit's measured line columns. bit0=IR_L predicts them to 6.6-9.9 px
#   rms on flat-150/200 mm; the flipped assignment misses by 555-869 px rms
#   (the 68 mm baseline projected at those distances) - a ~70-90x margin,
#   four captures, no free geometry. The scanner's-own-view caveat that kept
#   this open is closed: the store's IR_L is the left window under the same
#   convention as the cover run.
CAMERA_BITS = {0: 'IR_L', 1: 'IR_R'}

PER_CAMERA_MODEL = 'per-camera line fits: one `cameras` entry per IR '\
                   'camera, each the ordinary across/A+B/d+shape(t) fit '\
                   'through that camera\'s own intrinsics'


def camera_tag_of(entry):
    """The metadata camera tag of a buffered frame, or None.

    The tag is the modal field 1 of the frame's UVCH records - 3084
    or 3340 on this device. It says which IR camera took the frame;
    at bench distances the tag tracks the frame's actual content only
    imperfectly (measured: 16/0 at 150 mm, 14/2 at 200 mm, 12/4 at
    400 mm), so a per-camera fit uses it to name a fan group, not to
    decide which camera a live scene came from - there the lines'
    positions do the deciding, against the fitted cameras.

    The implementation lives in pika_replay so the scene tool can read the
    same tag without importing this module back (pika_depth imports
    pika_scene; pika_scene must not import pika_depth).
    """
    return _camera_tag_of(entry)


def load_store_intrinsics(path):
    """The param store's per-camera pinhole intrinsics, by camera name.

    Only the pinhole part is handed out: the shape term of each
    line's fit absorbs the lens distortion along the line (the store
    distortion is stated per camera and is in `resources/pika_stereo
    _store.json` for anything that needs it in the ray sense).
    """
    with open(path) as handle:
        store = json.load(handle)
    width, height = store.get('resolution') or (1280, 960)
    intrinsics = {}
    for name, key in (('IR_L', 'ir_left'), ('IR_R', 'ir_right')):
        camera = store.get(key) or {}
        if not _finite(camera.get('fx'), camera.get('fy'), camera.get('cx'),
                       camera.get('cy')):
            continue
        intrinsics[name] = {
            'fx': float(camera['fx']), 'fy': float(camera['fy']),
            'cx': float(camera['cx']), 'cy': float(camera['cy']),
            'width': float(width), 'height': float(height),
            'source': 'param store (%s)' % path,
            'caveat': 'pinhole part of the store calibration; the line '
                      'shape term absorbs the lens distortion along the '
                      'line',
        }
    if not intrinsics:
        raise ValueError('%s carries no usable ir_left/ir_right intrinsics'
                         % path)
    return intrinsics


def summaries_by_camera(paths, control=None, min_signal=None,
                        min_prominence=None, tracer=None):
    """Per-camera scene summaries out of recording directories.

    Grouping is by the exposure bit (UVCH field 4), not by the frame's
    camera tag (field 1). The tag is a noisy label - measured across the
    bench10 walk it flips within a capture and inverts between captures at
    the same distance (progress.md 2026-12-07) - while the bit is exact:
    every period carries one bit1 buffer and one bit0 buffer, and each is
    one physical IR camera's exposure.

    The two cameras share one DOE fan but sit a baseline apart, so a
    period's signed difference `bit1 - bit0` is camera-against-camera: its
    positive half is the bit1 camera's seven lines and its negative half is
    the bit0 camera's, at different columns (bench10 walk at 200 mm: bit1
    249..776, bit0 523..1053, ~274 px apart). `analyze(camera_bit=...)`
    hands one half back as an ordinary single-camera pattern, so each camera
    is measured and traced on its own lines alone, from every period - no
    tag, no grid gate, nothing to mislabel.

    This replaces the 2026-12-06 per-tag grouping, which read the positive
    half of the difference for BOTH tags and so fit the same camera (bit1)
    twice; that docstring's "shared fan, under one pixel of parallax, the
    tag is the only camera identifier" was the misreading retracted in
    progress.md 2026-12-07. The notes report per capture how many
    observations each camera got.

    The bit-to-store-camera name mapping (CAMERA_BITS) is pinned twice:
    the cover test (covering the left lens darkened every bit0 buffer,
    bench08 stereo-400-covered-left, so bit0 is the left camera) and, from
    content, the store-extrinsics column prediction test of
    scratchpad/bit_camera_plane_probe.py (bit0=IR_L predicts the other
    camera's line columns to ~7-10 px rms; flipped, ~555-869 px). See the
    ledger section "The bit->camera mapping, pinned from content".
    """
    by_camera = {}
    notes = []
    options = {}
    if min_signal is not None:
        options['min_signal'] = min_signal
    if min_prominence is not None:
        options['min_prominence'] = min_prominence
    if tracer is not None:
        options['tracer'] = tracer
    for path in paths:
        if not os.path.isdir(path):
            raise ValueError('%s is not a recording directory: a per-camera '
                             'fit needs the frames and their exposure bits, '
                             'not a pre-baked scene.json' % path)
        recording = load_recording(path)
        found, _rejects, _grouping = observations(recording)
        labelled = [entry for entry in found if entry.get('lit') is not None]
        # The tape distance lives in the capture's own scene.json (the
        # collect tool typed it there); a re-measurement does not
        # invent it, it carries it over.
        tape = {}
        scene_path = os.path.join(path, 'scene.json')
        if os.path.exists(scene_path):
            with open(scene_path) as handle:
                recorded = json.load(handle)
            for key in ('distance_mm', 'label'):
                if recorded.get(key) is not None:
                    tape[key] = recorded[key]
        note = {'capture': str(path), 'cameras': {},
                'observations': len(labelled)}
        for camera_bit, name in sorted(CAMERA_BITS.items()):
            if not labelled:
                continue
            summary = analyze(recording, control=control,
                              camera_bit=camera_bit, **options)
            by_camera.setdefault(name, []).append(dict(summary, **tape))
            note['cameras'][name] = {'observations': len(labelled),
                                     'bit': camera_bit}
        notes.append(note)
    return by_camera, notes


def build_camera_calibration(by_camera, notes, holdout_mm=None,
                             max_error_mm=None, order=None,
                             intrinsics_by_camera=None):
    """A `cameras`-style depth calibration: one fit per IR camera.

    Each camera's summaries go through the ordinary `build_calibration`
    - same orders, same cross-validation, same holdout gate - and the
    results are collected under their camera names. The top-level
    `lines` list stays empty on purpose: a file that answers per
    camera must not also look like one blended model, or a reader
    (or an older tool) would use the blend that this file exists to
    abolish. `reconstruct` routes a scene to one camera by matching,
    exactly as the engine's `reconstruct_scene` does.
    """
    cameras = []
    problems = []
    axes = set()
    signatures = set()
    all_sources = []
    ranges = []
    supported = []
    for name in sorted(by_camera):
        cal = build_calibration(by_camera[name], holdout_mm=holdout_mm,
                                max_error_mm=max_error_mm, order=order,
                                intrinsics=(intrinsics_by_camera
                                            or {}).get(name))
        axes.add(cal.get('axis'))
        signatures.add(cal.get('settings_signature'))
        for source in cal.get('sources') or []:
            all_sources.append(dict(source, camera=name))
        if cal.get('fitted_range_mm'):
            ranges.append(cal['fitted_range_mm'])
        if cal.get('supported_range_mm'):
            supported.append(cal['supported_range_mm'])
        distances = sorted({source['distance_mm']
                            for source in cal.get('sources') or []
                            if source.get('distance_mm') is not None})
        cameras.append({'name': name,
                        'status': cal.get('status'),
                        'model': cal.get('model'),
                        'intrinsics': cal.get('intrinsics'),
                        'lines': cal.get('lines') or [],
                        'refused_lines': cal.get('refused_lines') or [],
                        'orders': cal.get('orders'),
                        'holdout': cal.get('holdout'),
                        'fan': cal.get('fan'),
                        'lateral': cal.get('lateral'),
                        'distances': distances,
                        'fitted_range_mm': cal.get('fitted_range_mm'),
                        'supported_range_mm': cal.get('supported_range_mm'),
                        'problems': cal.get('problems') or [],
                        'sources': cal.get('sources') or []})
        if cal.get('status') not in ('validated', 'scored'):
            problems.append('%s: its fit says %s' % (name, cal.get('status')))
        for problem in cal.get('problems') or []:
            problems.append('%s: %s' % (name, problem))
    calibration = {
        'tool': 'pika_depth.py',
        'model': PER_CAMERA_MODEL,
        'axis': next(iter(axes)) if len(axes) == 1 else None,
        'settings_signature': _representative_signature(signatures),
        'max_error_mm': _usable_tolerance(max_error_mm),
        'accept_fraction': ACCEPT_FRACTION,
        'intrinsics': None,
        'lines': [],
        'cameras': cameras,
        'camera_notes': notes,
        'sources': all_sources,
        'problems': problems,
    }
    if ranges:
        calibration['fitted_range_mm'] = [min(r[0] for r in ranges),
                                          max(r[1] for r in ranges)]
    if supported:
        calibration['supported_range_mm'] = [min(s[0] for s in supported),
                                             max(s[1] for s in supported)]
    fitted = [camera for camera in cameras if camera['lines']]
    if len(axes) != 1 or None in axes:
        calibration['status'] = 'refused'
        problems.append('the cameras do not agree on one line axis')
    elif not fitted:
        calibration['status'] = 'not-fitted'
    else:
        # The worst word any camera says about itself, so a file that
        # validates on one camera and fails on the other does not
        # advertise itself as validating.
        rank = ['validated', 'scored', 'no-holdout', 'not-fitted',
                'holdout-failed', 'refused']
        calibration['status'] = max((camera['status'] for camera in cameras),
                                    key=lambda status: rank.index(status)
                                    if status in rank else len(rank))
    return calibration


def reconstruct(summary, calibration, distance_mm=None, tape_mm=None,
                camera_bit=None):
    """One scene summary put through a calibration, per camera when the
    calibration knows the cameras.

    A calibration with a `cameras` list (per-camera halves of the fit,
    each through that camera's own intrinsics) is tried whole per
    camera: the scene's traced lines are matched and inverted through
    every camera's half, and the half that produces more points wins
    (ties by more matched lines, ties again in file order). The two
    cameras see the same DOE fan hundreds of pixels apart at bench
    distances, so exactly one half matches a scene's grid at all;
    near the zero-disparity distance both match and agree. The chosen
    camera's name lands in the result's `camera` key, and only a
    `cameras`-style result carries that key - a blended calibration
    reports exactly what it always did.

    `camera_bit` overrides the match, exactly as the engine's
    `reconstruct_scene` does: when the scene was routed to one camera's
    exposure bit, that bit is the exact camera key (CAMERA_BITS), so
    that camera's half is reconstructed alone and the richer-half
    selector never runs - a bit-0 scene must not flip to the IR_R half
    just because IR_R happens to trace more points. If the calibration
    does not carry the bit's camera, the selector runs unchanged rather
    than answering for a different camera.

    Without `cameras` this is the single blended model, unchanged.
    """
    cameras = calibration.get('cameras') or []
    if not cameras:
        return _reconstruct_single_camera(summary, calibration, distance_mm,
                                          tape_mm)
    # Bit-aware selection: the routed bit names the camera exactly, so
    # reconstruct that half alone instead of letting the richer-half
    # selector pick. Mirrors the engine's `reconstruct_scene`.
    name = CAMERA_BITS.get(camera_bit) if camera_bit is not None else None
    if name is not None:
        camera = next((c for c in cameras if c.get('name') == name), None)
        if camera is not None:
            result = _reconstruct_single_camera(
                summary, _camera_sub_calibration(calibration, camera),
                distance_mm, tape_mm)
            result = dict(result)
            result['camera'] = name
            return result
    best = None
    for camera in cameras:
        single = _camera_sub_calibration(calibration, camera)
        result = _reconstruct_single_camera(summary, single, distance_mm,
                                            tape_mm)
        matched = (result.get('matching') or {}).get('matched', 0)
        key = (len(result.get('points') or []), matched)
        if best is None or key > best[0]:
            best = (key, camera.get('name'), result)
    result = dict(best[2])
    result['camera'] = best[1]
    return result


def _camera_sub_calibration(calibration, camera):
    """One entry of a `cameras` list as a single-camera calibration.

    The scene-wide fields (axis, settings signature, tolerances) are
    shared - the cameras are one device taken in one run - but the
    lines, the intrinsics and the fitted distances are the camera's
    own, and the camera's own `supported_range` comes out of its own
    sources.
    """
    return {
        'tool': calibration.get('tool'),
        'model': camera.get('model') or calibration.get('model'),
        'axis': calibration.get('axis'),
        'settings_signature': calibration.get('settings_signature'),
        'max_error_mm': calibration.get('max_error_mm'),
        'accept_fraction': calibration.get('accept_fraction'),
        'intrinsics': camera.get('intrinsics') or calibration.get('intrinsics'),
        'lines': camera.get('lines') or [],
        # The camera's own fitted distances, however the artifact states
        # them: a flat `distances` list or full `sources` records. The
        # supported range is derived from these, so an empty read here
        # would silently strip the camera of any valid depth window.
        'sources': ([{'distance_mm': distance}
                     for distance in camera.get('distances') or []]
                    or [{'distance_mm': sample['distance_mm']}
                        for sample in camera.get('sources') or []
                        if isinstance(sample, dict)
                        and sample.get('distance_mm') is not None]),
    }


def _reconstruct_single_camera(summary, calibration, distance_mm=None,
                               tape_mm=None):
    """One scene summary's traced positions, put through one calibration.

    Returns {'status', 'points', 'rejected', 'counts', 'problems'}. A whole
    scene is refused, rather than reconstructed point by point, when the scene
    is not the kind of scene the calibration was fitted on: a different line
    axis means `along` and `across` are each other, different device settings
    mean the two runs are not one experiment, and a traced line that cannot be
    matched to any fitted line has no depth to give. A shifted rank is not a
    reason to refuse by itself - position matching recovers it - but a scene
    whose ranks have moved and whose positions cannot be matched is not trusted.

    `distance_mm` is the tape reading for this scene, when there is one. It is
    not used to reconstruct anything; it is what the per-point error is measured
    against. A scene with no tape reading at all - which is what a scan holds,
    and what any recording whose distance was never taped holds - still
    reconstructs: the depth of a traced position comes out of the position and
    that line's fit, and the scene's own distance is not one of the inputs. Its
    points then carry no `distance_error_mm`, which is the difference between
    "not measured" and "measured and exact".
    """
    lines = _lines_by_identity(calibration)
    problems = []
    if not lines:
        return {'status': 'not-fitted', 'points': [], 'rejected': [],
                'counts': {}, 'depth_estimates': [],
                'problems': ['the calibration has no fitted line to put a '
                             'position through']}
    axis = summary.get('line_axis') or 'horizontal'
    if axis != calibration.get('axis'):
        problems.append('this scene traces its lines along %s and the '
                        'calibration was fitted on %s, so along and across are '
                        'each other' % (axis, calibration.get('axis')))
    signature = _settings_signature(summary)
    if not settings_match(signature, calibration.get('settings_signature')):
        problems.append('this scene was taken at different device settings '
                        'than the calibration (%s against %s)'
                        % (signature or 'unreadable',
                           calibration.get('settings_signature') or 'unreadable'))
    # A traced identity is the line's rank across the frame, which names one
    # physical line only while the same set of lines is visible. A curved or
    # partly-occluded object drops lines and shifts every rank after them, so
    # rank-N names a different physical line and its position inverts through the
    # wrong fit. Match each traced line to a calibration line by position. The
    # tracer's rank is used only when the scene's own identities are exactly the
    # calibration's - the one case where rank names physical lines without
    # decoding - and never as a blanket fallback for a shifted rank.
    tracks = list(summary.get('tracks') or [])
    limits = supported_range(calibration)
    assignment = match_tracks_multi_surface(tracks, lines, limits, distance_mm,
                                            tape_mm)
    if assignment is None:
        # Partial credit for the refusal text: the single-surface
        # walk's partial assignment is what the old message named.
        assignment = match_tracks_to_lines(tracks, lines, limits, distance_mm)
    matched_by_position = (assignment is not None
                           and all(identity is not None
                                   for _track, identity in assignment))
    # Fix 2 (operator decision 2026-12-06): a scene that placed some
    # tracks and could not place the others keeps what placed and
    # reports what dropped, instead of refusing the whole scene. The
    # all-or-nothing policy is what the strafe refusal was: one
    # fragment no surface could place threw away every placed track
    # with it. A scene that placed nothing keeps its historical
    # refusal paths unchanged.
    partial = bool(assignment) and not matched_by_position and any(
        identity is not None for _track, identity in assignment)
    traced_ranks = sorted(set('line-%s' % track.get('id') for track in tracks))
    rank_used = False
    if not matched_by_position:
        if traced_ranks == sorted(lines):
            assignment = [(track, 'line-%s' % track.get('id'))
                          for track in tracks]
            rank_used = True
        elif not partial:
            assignment = [(track, None) for track in tracks]
    unfitted = sorted(set(traced_ranks) - set(lines))
    if not matched_by_position and not rank_used and not partial:
        if unfitted:
            problems.append('this scene traced %s, which the calibration has no '
                            'fit for (it was fitted on %s)'
                            % (', '.join(unfitted), ', '.join(sorted(lines))))
        elif tracks:
            problems.append('this scene traced %d laser line%s, but position '
                            'matching could not place every one of them on the '
                            'calibration (%d fitted), and its ranks (%s) are '
                            'not the calibration%s, so no line can be trusted'
                            % (len(tracks), '' if len(tracks) == 1 else 's',
                               len(lines), ', '.join(traced_ranks),
                               '' if len(lines) == 1 else "'s"))
    intrinsics = calibration.get('intrinsics')
    size = frame_size(summary)
    if intrinsics and size:
        problems.extend(check_intrinsics(intrinsics, *size))
    if problems:
        return {'status': 'refused', 'points': [], 'rejected': [],
                'counts': {}, 'problems': problems, 'depth_estimates': []}
    source = str(summary.get('recording') or summary.get('source') or '?')
    points, rejected, depth_estimates = [], [], []
    for track, identity in assignment:
        if identity is None:
            # A dropped track (fix 2): counted in the matching's
            # 'dropped', not as a rejected position - it never had a
            # depth to invert.
            continue
        fit = lines.get(identity)
        for along, across in track.get('rows') or []:
            if not _finite(float(along), float(across)):
                continue
            along, across = float(along), float(across)
            if fit is None:
                rejected.append({'identity': identity, 'along': along,
                                 'across': across, 'reason': 'unknown-line'})
                continue
            depth, reason = depth_of(fit, along, across)
            if (reason is None and limits is not None
                    and (depth < limits[0] or depth > limits[1])):
                # Outside the fitted distances: not a point, but the
                # depth was computed, and the gauge is owed the number.
                depth_estimates.append(depth)
                reason = 'out-of-range'
            if reason is not None:
                rejected.append({'identity': identity, 'along': along,
                                 'across': across, 'reason': reason})
                continue
            support = fit.get('along_support')
            point = {
                'identity': identity,
                # The tracer's fragment id, not the line's: a line can be fed
                # by several fragments landing on different surfaces, and the
                # debug log groups points by this to tell a line that moved
                # from a different fragment of the line being drawn.
                'track_id': track.get('id'),
                'along': along,
                'across': across,
                'row': along if axis == 'vertical' else across,
                'column': across if axis == 'vertical' else along,
                'depth_mm': depth,
                'within_row_support': (not support) or bool(
                    support[0] <= along <= support[1]),
                'source': source,
            }
            if intrinsics:
                x, y, z = to_xyz(intrinsics, axis, along, across, depth)
                point.update({'x_mm': x, 'y_mm': y, 'z_mm': z})
            if distance_mm is not None:
                point['distance_error_mm'] = depth - float(distance_mm)
            points.append(point)
    counts = count_rejections(rejected)
    matched = sum(1 for _track, identity in assignment if identity is not None)
    dropped_tracks = [track for track, identity in assignment
                      if identity is None]
    dropped_ids = sorted(set('line-%s' % track.get('id')
                             for track in dropped_tracks))
    matching = {'traced': len(tracks), 'fitted': len(lines), 'matched': matched,
                'by_position': matched_by_position,
                'dropped': len(dropped_tracks), 'dropped_ids': dropped_ids}
    if not points and rejected:
        reasons = ', '.join('%d %s' % (n, reason)
                            for reason, n in sorted(counts.items()))
        # The depths these refusals inverted to were computed before
        # they were gated; the operator holding a wall under the
        # calibration's floor is owed the number, not a shrug.
        estimate = ''
        if depth_estimates:
            middle = sorted(depth_estimates)[len(depth_estimates) // 2]
            estimate = ('; the middle of those positions inverts at '
                        'about %.0f mm' % middle)
        if matched_by_position:
            detail = ('the traced lines were matched to the calibration by '
                      'position (%d of %d matched), so this is not a rank that '
                      'moved: every position inverted outside the supported '
                      'range, and the target is outside the %d-%d mm the '
                      'calibration was fitted for%s'
                      % (matched, len(tracks), int(limits[0]), int(limits[1]),
                         estimate))
        elif rank_used:
            # Rank first: when the ranks name the fitted lines, the rank
            # assignment replaced the partial matcher's, so the drop
            # report does not belong in this message.
            detail = ('this scene traced the same ranks as the calibration '
                      '(%d lines), so the ranks name the fitted lines; every '
                      'position inverted outside the supported range, and '
                      'the target is outside the %d-%d mm the calibration '
                      'was fitted for%s'
                      % (len(tracks), int(limits[0]), int(limits[1]),
                         estimate))
        elif partial:
            detail = ('this scene traced %d tracks, position matching kept %d '
                      'of them and every kept position inverted outside the '
                      'supported range; %s dropped for want of a place (%s)%s'
                      % (len(tracks), matched, len(dropped_tracks),
                         ', '.join(dropped_ids) or 'none', estimate))
        else:
            detail = ('this scene traced %d laser line%s and the calibration '
                      'was fitted on %d; a line may have dropped out and '
                      'shifted the ranks, or the target is outside the range '
                      'the calibration was fitted for'
                      % (len(tracks), '' if len(tracks) == 1 else 's',
                         len(lines)))
        problems.append('no traced position came back inside the calibration\'s '
                        'supported range (%s); %s' % (reasons, detail))
    elif not points:
        if partial and not rank_used:
            problems.append('this scene traced %d tracks and position matching '
                            'kept %d of them, but no kept position came back '
                            'as a point; %s dropped for want of a place (%s)'
                            % (len(tracks), matched, len(dropped_tracks),
                               ', '.join(dropped_ids) or 'none'))
        else:
            # Nothing was traced at all — no position to put through any line's fit.
            # This is the one empty result the range message above cannot explain, so
            # say what it is: the live view must not fall back to "no reason given"
            # when there is a reason anyone could act on.
            problems.append('no laser line was traced in this scene, so there was '
                            'nothing to put through the calibration — is the '
                            'projector on, aimed at the target, and bright enough '
                            'at this exposure?')
    return {'status': 'reconstructed' if points else 'no-points',
            'points': points, 'rejected': rejected,
            'counts': counts, 'problems': problems, 'matching': matching,
            'depth_estimates': depth_estimates}



def _lines_by_identity(calibration):
    return dict((line['identity'], line)
                for line in calibration.get('lines') or [])


def count_rejections(rejected):
    """Why each position was left out of the map, counted by reason.

    The reasons are reported rather than the count alone because they mean
    different things: `row-untraced` says the tracer stopped short of the row,
    `out-of-range` says the target is not where the calibration was fitted, and
    `behind-asymptote` says the position is not one the device can produce.
    """
    counts = {}
    for entry in rejected:
        counts[entry['reason']] = counts.get(entry['reason'], 0) + 1
    return counts


def point_stats(points):
    """The depth numbers of one line's points, as far as they go."""
    depths = [point['depth_mm'] for point in points]
    if not depths:
        return None
    out = {
        'points': len(depths),
        'median_depth_mm': float(statistics.median(depths)),
        'mean_depth_mm': float(statistics.mean(depths)),
        'min_depth_mm': float(min(depths)),
        'max_depth_mm': float(max(depths)),
    }
    if len(depths) > 1:
        out['stdev_depth_mm'] = float(statistics.stdev(depths))
    errors = [point['distance_error_mm'] for point in points
              if point.get('distance_error_mm') is not None]
    if errors:
        out['median_error_mm'] = float(statistics.median(errors))
        out['mean_error_mm'] = float(statistics.mean(errors))
        out['max_abs_error_mm'] = float(max(abs(error) for error in errors))
    return out


def score_holdout(calibration, summaries, tolerance):
    """How a calibration does on captures it was never fitted on.

    One entry per held-out capture: the depth numbers per line, the plane-fit
    consistency of the whole capture, and the distance error against the tape.
    The two are reported side by side on purpose. A reconstruction can be flat
    and wrong, which is a shape that is right at a distance nobody asked for;
    it can also be centred on the tape and bumpy, which is a distance that is
    right and a surface that is not. Only the pair of them says which of the
    two the bench produced.
    """
    captures = []
    for summary in summaries:
        distance = _usable_distance(summary.get('distance_mm'))
        result = reconstruct(summary, calibration, distance_mm=distance)
        entry = {
            'capture': str(summary.get('recording') or '?'),
            'distance_mm': distance,
            'status': result['status'],
            'problems': result['problems'],
            'points': len(result['points']),
            'rejected': result['counts'],
        }
        if result['status'] == 'reconstructed':
            by_line = {}
            for point in result['points']:
                by_line.setdefault(point['identity'], []).append(point)
            entry['lines'] = [dict([('identity', identity)]
                                   + sorted(point_stats(group).items()))
                              for identity, group in sorted(by_line.items())]
            entry['plane_fit'] = plane_fit(result['points'])
            entry['plane_fit_within_row_support'] = plane_fit(
                [point for point in result['points']
                 if point.get('within_row_support')])
            errors = [abs(point['distance_error_mm'])
                      for point in result['points']
                      if point.get('distance_error_mm') is not None]
            entry['error_rms_mm'] = (float(np.sqrt(np.mean(np.square(errors))))
                                     if errors else None)
            entry['within_tolerance'] = (
                sum(1 for error in errors if error <= tolerance) / len(errors)
                if errors and tolerance is not None else None)
        captures.append(entry)
    return {'captures': captures,
            'tolerance_mm': tolerance,
            'accept_fraction': ACCEPT_FRACTION,
            'status': holdout_status(captures, tolerance)}


def holdout_status(captures, tolerance):
    """The verdict on a holdout, or why there is no verdict to give.

    'no-holdout' when nothing was held out. 'refused' when the held-out capture
    was not the kind of capture this calibration can be asked about. 'scored'
    when it was reconstructed and no tolerance was fixed to judge it against -
    a number without a threshold is not a validation, and this is the status
    milestone 4 learned not to leave the shell as a success. 'validated' only
    when every line of every held-out capture came back with its median inside
    the tolerance and at least ACCEPT_FRACTION of the accepted points did too.
    'holdout-failed' for everything else, including a holdout that produced no
    point at all: a calibration that cannot place the target has not
    reconstructed it.
    """
    if not captures:
        return 'no-holdout'
    if any(entry['status'] == 'refused' for entry in captures):
        return 'refused'
    scored = [entry for entry in captures if entry['status'] == 'reconstructed']
    if not scored:
        return 'holdout-failed'
    if tolerance is None:
        return 'scored'
    for entry in scored:
        if not entry.get('lines'):
            return 'holdout-failed'
        for line in entry['lines']:
            error = line.get('median_error_mm')
            if error is None or abs(error) > tolerance:
                return 'holdout-failed'
        fraction = entry.get('within_tolerance')
        if fraction is None or fraction < ACCEPT_FRACTION:
            return 'holdout-failed'
    return 'validated'



def split_by_distance(summaries, holdout_mm):
    """(training, holdout) captures, split on the tape distance.

    The split is on the distance and not on the capture, because the thing being
    tested is whether a calibration knows a distance it was not fitted at. Two
    repeats of one distance are not a holdout of that distance: they are a
    repeatability test, and they are what the model order is chosen on instead.
    """
    wanted = set()
    for value in holdout_mm or []:
        distance = _usable_distance(value)
        if distance is not None:
            wanted.add(distance)
    training, holdout = [], []
    for summary in summaries:
        distance = _usable_distance(summary.get('distance_mm'))
        (holdout if distance in wanted else training).append(summary)
    return training, holdout


def _representative_signature(signatures):
    """One signature to stamp a calibration with, when they are all one experiment.

    Several captures whose signatures differ only in the exempt keys (IR
    exposure - see settings_match and _settings_key) are still one
    experiment, and the calibration they produce must say which: leaving
    the stamp empty switches the settings gate off at reconstruct time
    for the whole artifact. One full signature is kept - the exemption
    is from equality, not from provenance. None when they really are
    different experiments, or when any side kept silent (an unstamped
    half is not evidence that the stamped half's settings held).
    """
    known = [signature for signature in signatures if signature]
    if len(known) != len(signatures) or not known:
        return None
    if len({_settings_key(signature) for signature in known}) == 1:
        return known[0]
    return None


def build_calibration(summaries, holdout_mm=None, max_error_mm=None,
                      order=None, intrinsics=None, lateral_span_mm=None,
                      lateral_distance_mm=None):
    """Fit the geometry of every traced line, and say what it is worth.

    Returns a calibration dict. It carries the coefficients, the along-centre
    and along-scale they are stated against, the settings signature and axis
    they are valid for, the distances they were fitted across, the provenance of
    the intrinsics if any were given, and the holdout score. A calibration file
    that leaves any of those out can still be evaluated by a reader who was in
    the room when it was written, and cannot be evaluated by anyone else.

    Captures that do not trace the same set of lines are decoded before they are
    fitted. A traced identity is a rank across the frame, so when one line drops
    out of a capture every line after it changes which physical laser line its
    number names. `decode_line_identities` matches those captures to the
    provisional lines from the full captures by position at their own known
    distance. If decoding leaves captures that still disagree, the fit is
    refused: averaging two different physical laser planes into one curve is
    exactly what the old rank guard existed to stop.
    """
    tolerance = _usable_tolerance(max_error_mm)
    summaries = decode_line_identities(summaries)
    measured = [summary for summary in summaries
                if _usable_distance(summary.get('distance_mm')) is not None]
    problems = []
    if not measured:
        problems.append('none of these captures carries a tape distance, and '
                        'a depth calibration is a line through distances')
    axes = sorted({summary.get('line_axis') or 'horizontal'
                   for summary in measured})
    if len(axes) > 1:
        problems.append('these captures trace their lines along %s, and one '
                        'calibration cannot be stated in two axes at once'
                        % ', '.join(axes))
    signatures = sorted({_settings_signature(summary) or '?'
                         for summary in measured})
    if len({_settings_key(signature) for signature in signatures}) > 1:
        problems.append('these captures were taken at different device settings '
                        '(%s), so their lines are not the same lines'
                        % ', '.join(signatures))
    if intrinsics:
        # The intrinsics are stated against a frame size, and cx/cy are measured
        # from a corner: put them on a frame of another size and the principal
        # point lands half the difference away from where it is, which is a
        # lateral scale error no later reading of the file can undo.
        for size in sorted({size for size in
                            (frame_size(summary) for summary in measured)
                            if size}):
            problems.extend(check_intrinsics(intrinsics, *size))
    training, holdout = split_by_distance(measured, holdout_mm)
    if not training:
        problems.append('every capture asked for is held out, so there is '
                        'nothing left to fit')
    traced = identity_sets(training)
    ranks = dict((source, names) for source, names in traced.items() if names)
    if ranks:
        sets = [set(names) for names in ranks.values()]
        full = max(sets, key=len)
        if any(not names.issubset(full) for names in sets):
            problems.append(
                'these captures do not trace one consistent set of lines even '
                'after position decoding (%s), and a traced identity is a rank '
                'across the frame: when one line drops out every line after it '
                'moves up a number, so the fit would be one curve through two '
                'different physical laser lines'
                % '; '.join('%s: %s' % (source, ', '.join(names))
                            for source, names in sorted(ranks.items())))
    calibration = {
        'tool': 'pika_depth.py',
        'model': MODEL,
        'axis': axes[0] if len(axes) == 1 else None,
        'settings_signature': _representative_signature(signatures),
        'max_error_mm': tolerance,
        'accept_fraction': ACCEPT_FRACTION,
        'intrinsics': intrinsics,
        'sources': [{'capture': str(summary.get('recording') or '?'),
                     'distance_mm': _usable_distance(summary.get('distance_mm')),
                     'samples': len(line_samples(summary))}
                    for summary in training],
        'lines': [],
        'refused_lines': [],
        'problems': problems,
    }
    if problems:
        calibration['status'] = 'refused'
        return calibration
    by_identity = {}
    for summary in training:
        for sample in line_samples(summary):
            by_identity.setdefault(sample[0], []).append(sample)
    orders = {}
    for identity in sorted(by_identity):
        samples = by_identity[identity]
        scores = cross_validate(samples)
        if order is not None:
            # An order the caller fixed is not an order the data chose. The
            # leave-one-capture-out numbers are still reported underneath it, so
            # a reader can see what the fixed order cost rather than being told
            # the choice was validated. `is not None` rather than truthiness:
            # order 0 - no shape term at all - is the most fixed order there is,
            # and a bare `if order:` hands the choice back to the data.
            chosen, cross_validated = order, False
        else:
            chosen, cross_validated = choose_order(scores)
        orders[identity] = {'chosen': chosen,
                            'cross_validated': cross_validated,
                            'fixed_by_option': bool(order),
                            'leave_one_capture_out_rms_columns':
                                dict((str(key), value)
                                    for key, value in sorted(scores.items()))}
        fit, problem = fit_line(samples, chosen)
        if fit is None:
            calibration['refused_lines'].append({'identity': identity,
                                                 'reason': problem})
            continue
        fit['identity'] = identity
        calibration['lines'].append(fit)
    calibration['orders'] = orders
    if not calibration['lines']:
        calibration['status'] = 'not-fitted'
        calibration['holdout'] = score_holdout(calibration, holdout, tolerance)
        return calibration
    distances = sorted({sample['distance_mm'] for sample in
                        calibration['sources']})
    calibration['fitted_range_mm'] = [distances[0], distances[-1]]
    calibration['supported_range_mm'] = list(supported_range(calibration))
    if intrinsics:
        mid_fitted = 0.5 * sum(calibration['fitted_range_mm'])
        for line in calibration['lines']:
            # What the fit says about the laser plane, if the intrinsics are
            # believed. The polynomial is the plane's shadow on the sensor and
            # `line_plane` inverts that, which is what makes the result one
            # geometric object per line instead of eight numbers per line: a
            # plane has an angle, and angles between planes are the thing a
            # rigid projector is made of.
            line['plane'] = line_plane(line, intrinsics,
                                       along_min=line['along_min'],
                                       along_max=line['along_max'],
                                       depth_mm=mid_fitted,
                                       axis=calibration['axis'])
            line['plane_offset_mm'] = ((line['plane'] or
                                        {}).get('offset_from_viewing_axis_mm'))
    # The planes as one object, and the lateral prediction they make together.
    # Both are None without intrinsics, which is the honest answer: a pixel
    # position has no angle and no millimetres.
    calibration['fan'] = laser_fan(calibration)
    calibration['lateral'] = lateral_prediction(calibration)
    calibration['holdout'] = score_holdout(calibration, holdout, tolerance)
    calibration['status'] = calibration['holdout']['status']
    if lateral_span_mm is not None:
        score = check_lateral_scale(calibration, lateral_span_mm,
                                    lateral_distance_mm)
        calibration['lateral_scale'] = score
        if score is None:
            calibration['problems'].append(
                'a lateral span was given to score and there is nothing to '
                'score it against: %s' % lateral_score_blocker(
                    calibration, lateral_span_mm, lateral_distance_mm))
        elif score['status'] == 'inconsistent':
            # The depth stays valid - depth does not depend on the focal
            # length at all - but the XYZ does, and a calibration that has
            # been told its lateral scale is wrong cannot exit as a clean pass.
            calibration['problems'].append(
                'the lateral scale is wrong: %.2f mm was measured across the '
                'lines at %.1f mm and the calibration puts them %.2f mm apart, '
                '%.1f%% off, past the %.0f%% the ruler supports. The intrinsics '
                'say %s %.1f; the measurement implies %.1f.'
                % (score['measured_span_mm'], score['distance_mm'],
                   score['predicted_span_mm'],
                   100.0 * score['error_fraction'],
                   100.0 * LATERAL_TOLERANCE_FRACTION,
                   score['focal_key'], score['intrinsics_focal'],
                   score['implied_focal']))
    return calibration


def load_calibration(path):
    """A calibration written by a previous run, or an honest failure.

    A calibration file with no lines in it is not a calibration; it is the
    record of a run that refused, and reconstructing from it would produce an
    empty map that looks like a result.
    """
    with open(path) as handle:
        calibration = json.load(handle)
    if 'lines' not in calibration:
        raise ValueError('%s: not a depth calibration written by pika_depth.py '
                         '(no "lines" in it)' % path)
    return calibration


def write_points_csv(path, points):
    """One row per reconstructed point.

    The rejected positions are not written: a CSV of a depth map is a list of
    depths, and a row that says "no depth here" is a hole every reader of it
    has to know how to skip. The reasons are in the report instead.
    """
    columns = ('identity', 'row', 'column', 'along', 'across', 'depth_mm',
               'x_mm', 'y_mm', 'z_mm', 'distance_error_mm',
               'within_row_support', 'source')
    with open(path, 'w') as handle:
        handle.write(','.join(columns) + '\n')
        for point in points:
            fields = []
            for column in columns:
                value = point.get(column)
                if value is None:
                    # No XYZ, or no tape reading to measure an error against:
                    # an empty field, not a zero that reads as a measurement.
                    fields.append('')
                elif isinstance(value, bool):
                    fields.append('1' if value else '0')
                elif isinstance(value, str):
                    fields.append(value)
                else:
                    fields.append('%.4f' % value)
            handle.write(','.join(fields) + '\n')


def write_points_ply(path, points, comments=()):
    """An ASCII PLY of the reconstructed points, in millimetres.

    ASCII rather than binary so the file can be read by eye and diffed, and
    because a few thousand points is not a file that needs to be small. The
    units go in the header: a PLY whose coordinates carry no unit is a point
    cloud that is 1000x whatever the next reader assumes.
    """
    if not points:
        raise ValueError('a PLY of no points is a file that says nothing')
    if any('x_mm' not in point for point in points):
        raise ValueError('these points have no XYZ: no intrinsics were given, '
                         'and inventing a focal length to place them laterally '
                         'is how a depth map gets a scale nobody measured')
    with open(path, 'w') as handle:
        handle.write('ply\nformat ascii 1.0\n')
        handle.write('comment units millimetres, depth camera frame\n')
        for comment in comments:
            handle.write('comment %s\n' % comment)
        handle.write('element vertex %d\n' % len(points))
        handle.write('property float x\nproperty float y\nproperty float z\n')
        handle.write('end_header\n')
        for point in points:
            handle.write('%.4f %.4f %.4f\n' % (point['x_mm'], point['y_mm'],
                                               point['z_mm']))


def calibration_exit_code(calibration):
    """The exit status a `--calibrate` run should leave behind.

    0 only for a calibration whose held-out distance came back as a distance,
    inside the tolerance fixed before the run. 1 for a run that refused its
    input, 2 for a run that fitted nothing, and 3 for everything in between:
    fitted but never judged, judged with no tolerance, or judged and failed.

    A calibration whose lateral scale was measured against the target and found
    wrong is 3 even when its depth validated: the depth is good and the XYZ is
    not, and there is no code that says both of those at once.
    """
    status = calibration.get('status')
    if status == 'validated':
        # A calibration whose lateral scale has been measured and found wrong
        # has answered the depth question and not the XYZ question, and 0 is
        # what a pipeline would read as both.
        if (calibration.get('lateral_scale') or {}).get('status') == (
                'inconsistent'):
            return 3
        return 0
    if status == 'refused':
        return 1
    if status in ('not-fitted', 'no-points'):
        return 2
    return 3


def format_calibration(calibration, log=print):
    """The calibration report: what was fitted, on what, and what it did."""
    log('depth calibration: %s' % calibration.get('status'))
    log('  model: %s' % calibration.get('model'))
    for problem in calibration.get('problems') or []:
        log('  REFUSED: %s' % problem)
    if calibration.get('axis'):
        log('  lines run along: %s (%s carries the parallax)'
            % (calibration['axis'],
               'column' if calibration['axis'] == 'vertical' else 'row'))
    if calibration.get('fitted_range_mm'):
        log('  fitted across: %.1f to %.1f mm, answering %.1f to %.1f mm'
            % tuple(calibration['fitted_range_mm']
                    + calibration['supported_range_mm']))
    log('  captures fitted on: %d' % len(calibration.get('sources') or []))
    for source in calibration.get('sources') or []:
        log('    %-52s %6.1f mm %6d samples'
            % (source['capture'], source['distance_mm'], source['samples']))
    for identity, order in sorted((calibration.get('orders') or {}).items()):
        log('  %s: shape order %d%s'
            % (identity, order['chosen'],
               '' if order['cross_validated'] else
               (' (fixed by --order)' if order.get('fixed_by_option') else
                ' (not cross-validated: no repeat to hold out)')))
        log('      leave-one-capture-out rms, columns: %s'
            % ', '.join('%s=%s' % (key, 'n/a' if value is None
                                   else '%.3f' % value)
                        for key, value in sorted(
                            order['leave_one_capture_out_rms_columns'].items())))
    for line in calibration.get('refused_lines') or []:
        log('  %s: NOT FITTED - %s' % (line['identity'], line['reason']))
    for line in calibration.get('lines') or []:
        plane = line.get('plane')
        # The offset is the tangent plane's unless the shape term is affine, and
        # the summary line has to say which of the two it is: "laser plane" over
        # a curve is the overstatement the detail line below goes out of its way
        # to avoid.
        log('  %s: order %d, %d samples at %s, residual rms %.3f columns '
            '(max %.3f), conditioned %.3g, B = %.1f%s'
            % (line['identity'], line['order'], line['samples'],
               ' '.join('%.0f' % distance for distance in line['distances']),
               line['residual_rms_columns'], line['residual_max_columns'],
               line['condition'], line['coefficients'][1],
               '' if line.get('plane_offset_mm') is None else
               ', laser %s %+.2f mm off the viewing axis'
               % ('plane' if (plane or {}).get('exact') else 'tangent plane',
                  line['plane_offset_mm'])))
        support = line.get('along_support')
        if support:
            log('      %s %d..%d, of which %d..%d every fitted capture traced'
                % ('rows' if calibration.get('axis') == 'vertical' else 'cols',
                   line['along_min'], line['along_max'],
                   support[0], support[1]))
        if plane:
            rows = ('cols' if plane.get('axis') == 'horizontal' else 'rows')
            named = ('plane' if plane.get('exact')
                     else 'tangent plane at its %s'
                     % ('principal column'
                        if plane.get('axis') == 'horizontal'
                        else 'principal row'))
            if plane.get('off_plane_mm') is None:
                leaves = 'it, unmeasured: no trace range was recorded'
            else:
                leaves = ('%.3f mm across the %s it was seen over'
                          % (plane['off_plane_mm'], rows))
            log('      laser %s: %.2f deg off the viewing direction, %.2f mm '
                'from the camera origin; the traced line leaves it by %s'
                % (named, plane['triangulation_deg'], plane['offset_mm'],
                   leaves))
    intrinsics = calibration.get('intrinsics')
    if intrinsics:
        log('  intrinsics: fx %.4f fy %.4f cx %.4f cy %.4f at %dx%d, from %s '
            '(%s)' % (intrinsics['fx'], intrinsics['fy'], intrinsics['cx'],
                      intrinsics['cy'], int(intrinsics['width']),
                      int(intrinsics['height']), intrinsics['source'],
                      intrinsics.get('taken_utc') or 'date unknown'))
        log('  caveat: %s' % intrinsics['caveat'])
        scale = calibration.get('lateral_scale')
        if scale and scale['status'] == 'consistent':
            # The caveat says XYZ is provisional until a lateral span is
            # measured. It has been measured and it agrees, so printing the
            # caveat alone would understate this calibration as badly as
            # printing it without the measurement would overstate the others.
            # What it does settle is narrower than the caveat's absence would
            # suggest, though: one span, along one image axis, at one depth.
            log('  that caveat is answered for this calibration: a lateral span '
                'was measured and agrees to %.2f%%, inside the %.0f%% the ruler '
                'supports, so the scale along %s at %.1f mm is measured rather '
                'than assumed. It is one span on one axis at one depth: it does '
                'not measure the other image axis, the skew between them, or '
                'the scale at any other depth'
                % (100.0 * scale['error_fraction'],
                   100.0 * LATERAL_TOLERANCE_FRACTION, scale['axis'],
                   scale['distance_mm']))
        elif scale and scale['status'] == 'inconsistent':
            log('  that caveat is not closed, it is confirmed: the lateral span '
                'was measured and disagrees by %.2f%%, so the lateral scale of '
                'this stream is measured and wrong, not merely unverified'
                % (100.0 * scale['error_fraction'],))
    else:
        log('  intrinsics: none - depth only, no XYZ')
    fan = calibration.get('fan')
    if fan:
        log('  the %d laser planes as one fan (normal rank %d): they meet near '
            '(%s) mm and miss one common %s by rms %.4f mm (max %.4f), against '
            'a %.2f mm spread of plane offsets'
            % (fan['planes'], fan['rank'],
               ', '.join('%.1f' % value for value in fan['apex_mm']),
               'line' if fan['apex_is_a_line'] else 'point',
               fan['non_concurrency_rms_mm'], fan['non_concurrency_max_mm'],
               fan['offset_spread_mm']))
        if fan['apex_is_a_line']:
            log('      every plane is perpendicular to one direction, which is '
                'what a projector with a single baseline makes: the fan turns '
                'about the line through (%s) mm in direction (%s), and where '
                'the apex sits along that line is not determined at all'
                % (', '.join('%.1f' % value for value in fan['apex_mm']),
                   ', '.join('%.2f' % value for value in fan['apex_axis'])))
        else:
            log('      these planes share no common direction (smallest over '
                'largest normal singular value %.3g), so they meet in a point '
                'rather than a line. One projector with one baseline does not '
                'do that, so the apex coordinate is a fit artefact to that '
                'degree and the angles below are the part that means something'
                % fan['normal_degeneracy'])
            if fan['apex_uncertainty_mm']:
                log('      the apex is weakly determined along one direction: '
                    '+/- %s mm on its coordinates, so the axis with the '
                    'largest error bar is not a measurement of anything'
                    % ', '.join('%.1f' % value
                                for value in fan['apex_uncertainty_mm']))
                log('      that +/- is a formal error bar under an independent-'
                    'residual assumption; refitting the same bench on different '
                    'distance subsets moves the apex by millimetres while the '
                    'angles below do not move at all, so the angles are the '
                    'measurement and the apex position is not')
        log('      angle between neighbouring planes, deg: %s'
            % ', '.join('%s=%.3f' % (entry['pair'], entry['deg'])
                        for entry in fan['dihedral_deg']))
        log('      that check does not test %s' % fan['does_not_test'])
    lateral = calibration.get('lateral')
    if lateral:
        log('  where the planes land on a target at %.1f mm, %s in mm: %s'
            % (lateral['distance_mm'], lateral['axis'],
               ', '.join('%s=%+.2f' % (point['identity'],
                                       point[lateral['axis']])
                         for point in lateral['lines'])))
        log('      spacing %s; %.2f mm between the widest-apart pair (%s), '
            'which is the number a tape across the target can check'
            % (', '.join('%.2f' % entry['mm']
                         for entry in lateral['spacing_mm']),
               lateral['span_mm'], lateral['span_pair']))
    scale = calibration.get('lateral_scale')
    if scale:
        log('  lateral scale, measured: %.2f mm across the lines at %.1f mm, '
            'the fit predicts %.2f mm - %s, %.2f%% off, which implies %s '
            '%.1f against the %.1f the intrinsics give'
            % (scale['measured_span_mm'], scale['distance_mm'],
               scale['predicted_span_mm'], scale['status'],
               100.0 * scale['error_fraction'], scale['focal_key'],
               scale['implied_focal'], scale['intrinsics_focal']))
    holdout = calibration.get('holdout') or {}
    for entry in holdout.get('captures') or []:
        log('  holdout %s: %6.1f mm - %s'
            % (entry['capture'], entry['distance_mm'] or 0.0, entry['status']))
        for problem in entry.get('problems') or []:
            log('    refused: %s' % problem)
        if entry.get('rejected'):
            log('    rejected: %s'
                % ', '.join('%s=%d' % item
                            for item in sorted(entry['rejected'].items())))
        for line in entry.get('lines') or []:
            log('    %s: %4d points, median %.2f mm, error %+.2f mm, spread '
                '%.2f mm' % (line['identity'], line['points'],
                             line['median_depth_mm'],
                             line.get('median_error_mm') or 0.0,
                             line.get('stdev_depth_mm') or 0.0))
        fit = entry.get('plane_fit')
        if fit:
            log('    one plane through them: rms %.3f mm, max %.3f mm; that '
                'plane is tilted %.2f deg from perpendicular to the viewing '
                'direction, so its depth varies by %.2f mm across these points '
                'and the tape measures one point of it'
                % (fit['rms_mm'], fit['max_mm'], fit['tilt_from_viewing_deg'],
                   fit['z_range_mm']))
            inside = entry.get('plane_fit_within_row_support')
            if inside and inside['points'] != fit['points']:
                log('      over the %d points on rows every fitted capture '
                    'traced: rms %.3f mm, max %.3f mm'
                    % (inside['points'], inside['rms_mm'], inside['max_mm']))
        else:
            log('    one plane through them: needs --intrinsics to give the '
                'points a lateral coordinate')
        if entry.get('within_tolerance') is not None:
            log('    within %.1f mm: %.1f%% of %d points (needs %.0f%%)'
                % (holdout.get('tolerance_mm') or 0.0,
                   100.0 * entry['within_tolerance'], entry['points'],
                   100.0 * holdout.get('accept_fraction', ACCEPT_FRACTION)))
    return calibration_exit_code(calibration)


def format_reconstruction(result, calibration, log=print):
    """What one capture came back as, and why the rest did not."""
    log('reconstruction: %s' % result['status'])
    for problem in result['problems']:
        log('  REFUSED: %s' % problem)
    points = result['points']
    if not points:
        return 2
    by_line = {}
    for point in points:
        by_line.setdefault(point['identity'], []).append(point)
    log('  %d points on %d lines' % (len(points), len(by_line)))
    for identity, group in sorted(by_line.items()):
        stats = point_stats(group)
        log('    %s: %4d points, median %.2f mm, spread %.2f mm, range %.2f '
            'to %.2f mm' % (identity, stats['points'], stats['median_depth_mm'],
                            stats.get('stdev_depth_mm') or 0.0,
                            stats['min_depth_mm'], stats['max_depth_mm']))
    for reason, count in sorted(result['counts'].items()):
        log('  left out: %d %s' % (count, reason))
    fit = plane_fit(points)
    if fit:
        log('  one plane through them: rms %.3f mm, max %.3f mm, tilted %.2f '
            'deg from perpendicular to the viewing direction'
            % (fit['rms_mm'], fit['max_mm'], fit['tilt_from_viewing_deg']))
    if not calibration.get('intrinsics'):
        log('  no XYZ: no intrinsics in the calibration')
    return 0


def summaries_for(paths, control=None, min_signal=None, min_prominence=None,
                  tracer=None):
    """Scene summaries out of scene.json files, recording directories, or both.

    A recording directory with a `scene.json` in it is read, not re-measured:
    the tracer has already decided where its lines are, and re-measuring the
    same frames here is a second chance to disagree with that decision for no
    measurement gained. A directory without one is measured here, so a capture
    taken by `pika_collect_distance.py` can be reconstructed without a separate
    `pika_scene.py` pass first.

    The thresholds are only passed on when given. `analyze` has its own defaults
    and passing None over one of them replaces the default with nothing: the
    prominence threshold in particular is a number the tracer compares against,
    and `None` there is a TypeError, not an auto.
    """
    options = {}
    if min_signal is not None:
        options['min_signal'] = min_signal
    if min_prominence is not None:
        options['min_prominence'] = min_prominence
    if tracer is not None:
        # Which tracer measured the scene is part of what a calibration
        # means: the curves tracer follows folds the band-max one
        # truncates, so a calibration fitted on one is a different
        # claim than a calibration fitted on the other. A scene.json
        # on disk already carries the decision of whichever tracer
        # measured it; this option only says what to do when the
        # frames are measured here.
        options['tracer'] = tracer
    summaries = []
    for path in paths:
        if not os.path.isdir(path):
            summaries.append(load_summary(path))
            continue
        measured = os.path.join(path, 'scene.json')
        if options or control or not os.path.exists(measured):
            summary = analyze(load_recording(path), control=control,
                              **options)
            # The tape distance lives in the capture's own scene.json
            # (the collect tool typed it there); a re-measurement -
            # a tracer choice, a control recording, a threshold -
            # does not invent it, it carries it over. Without this
            # the calibration refuses for lack of tape while the
            # positions sit right there on disk.
            if os.path.exists(measured) and summary.get('distance_mm') is None:
                with open(measured) as handle:
                    recorded = json.load(handle)
                for key in ('distance_mm', 'label'):
                    if recorded.get(key) is not None:
                        summary[key] = recorded[key]
            summaries.append(summary)
        else:
            summaries.append(load_summary(measured))
    return summaries


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='Reconstruct sparse metric depth from the traced laser '
                    'lines of a controlled Pika scene.')
    ap.add_argument('target', nargs='?',
                    help='a scene.json or recording directory to reconstruct')
    ap.add_argument('--calibrate', nargs='*', metavar='CAPTURE', default=None,
                    help='captures (scene.json or recording directory) to fit '
                         'the depth model on; their distances come from their '
                         '"distance_mm"')
    ap.add_argument('--calibration',
                    help='a depth_calibration.json to reconstruct with')
    ap.add_argument('--write', help='where to write the calibration')
    ap.add_argument('--out', help='where to write the reconstructed points')
    ap.add_argument('--holdout-mm', nargs='*', type=float, default=[],
                    help='distances to hold out of the fit and score against')
    ap.add_argument('--max-error-mm', type=float,
                    help='the tolerance the holdout is judged against; without '
                         'it the holdout is scored and not validated')
    ap.add_argument('--order', type=int,
                    help='force the shape-term order instead of choosing it by '
                         'cross-validation; a debugging escape, not a setting')
    ap.add_argument('--distance-mm', type=float,
                    help='the tape distance of the target, to score a '
                         'reconstruction against')
    ap.add_argument('--tape-mm', type=float, default=None,
                    help='the operator tape reading for the scene, when it is '
                         'the front pole of a foreground object rather than the '
                         'single surface of a flat target: separates multi-'
                         'surface rounds the residual cannot (a wrapped ball '
                         'and its alias) and does nothing else')
    ap.add_argument('--intrinsics',
                    help='a pika_calibration.py manifest to read the depth '
                         'intrinsics (property 4027) from')
    ap.add_argument('--lateral-span-mm', type=float,
                    help='the distance measured across the outermost traced '
                         'lines on the target itself, to test the lateral '
                         'scale the depth sweep cannot test on its own')
    ap.add_argument('--lateral-distance-mm', type=float,
                    help='the depth that lateral span was measured at; '
                         'defaults to the middle of the fitted range')
    ap.add_argument('--control', help='a gates-closed recording of the same '
                                      'scene, for reconstructing from a '
                                      'recording directory')
    ap.add_argument('--per-camera', action='store_true',
                    help='fit one depth model per IR camera (the two '
                         'cameras\' views of the DOE fan are separated by '
                         'fan classification and named by their metadata '
                         'tags) instead of one blended model; needs '
                         'recording directories')
    ap.add_argument('--stereo-store', default=None,
                    help='the param-store stereo JSON to take per-camera '
                         'intrinsics from (default: resources/'
                         'pika_stereo_store.json next to this tool); only '
                         'used with --per-camera')
    ap.add_argument('--min-signal', type=float)
    ap.add_argument('--min-prominence', type=float)
    ap.add_argument('--tracer', choices=('lines', 'curves'), default=None,
                    help='which tracer measures recording directories here; '
                         'a scene.json on disk already carries its own '
                         'decision. The curves tracer follows folds the '
                         'band-max one truncates, so which one fitted is '
                         'part of what the calibration means.')
    ap.add_argument('--json', action='store_true',
                    help='print the whole result as JSON instead of a report')
    args = ap.parse_args(argv)
    if args.calibrate is not None:
        return calibrate_main(args)
    if not args.target or not args.calibration:
        ap.error('reconstructing needs a target and a --calibration; '
                 'calibrating needs --calibrate')
    return reconstruct_main(args)


def calibrate_main(args):
    try:
        if args.per_camera:
            return calibrate_per_camera_main(args)
        intrinsics = (load_intrinsics(args.intrinsics)
                      if args.intrinsics else None)
        summaries = summaries_for(args.calibrate, control=args.control,
                                  min_signal=args.min_signal,
                                  min_prominence=args.min_prominence,
                                  tracer=args.tracer)
    except (OSError, ValueError) as error:
        sys.stderr.write('pika_depth.py: %s\n' % error)
        return 1
    calibration = build_calibration(summaries, holdout_mm=args.holdout_mm,
                                    max_error_mm=args.max_error_mm,
                                    order=args.order, intrinsics=intrinsics,
                                    lateral_span_mm=args.lateral_span_mm,
                                    lateral_distance_mm=(
                                        args.lateral_distance_mm))
    if args.write:
        with open(args.write, 'w') as handle:
            json.dump(calibration, handle, indent=2, sort_keys=True)
            handle.write('\n')
    if args.json:
        print(json.dumps(calibration, indent=2, sort_keys=True))
        return calibration_exit_code(calibration)
    return format_calibration(calibration)


def calibrate_per_camera_main(args):
    """--calibrate --per-camera: one fit per IR camera, one artifact.

    The captures must be recording directories (the frames and their
    camera tags, not a pre-baked scene.json): which camera a grid
    belongs to is read off the frames' metadata, and a scene.json has
    already thrown the tags away.
    """
    store = args.stereo_store or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), os.pardir,
        'resources', 'pika_stereo_store.json')
    try:
        by_camera, notes = summaries_by_camera(
            args.calibrate, control=args.control, min_signal=args.min_signal,
            min_prominence=args.min_prominence, tracer=args.tracer)
        if args.intrinsics:
            single = load_intrinsics(args.intrinsics)
            intrinsics_by_camera = dict((name, single)
                                        for name in by_camera)
        else:
            intrinsics_by_camera = load_store_intrinsics(store)
    except (OSError, ValueError) as error:
        sys.stderr.write('pika_depth.py: %s\n' % error)
        return 1
    calibration = build_camera_calibration(
        by_camera, notes, holdout_mm=args.holdout_mm,
        max_error_mm=args.max_error_mm, order=args.order,
        intrinsics_by_camera=intrinsics_by_camera)
    if args.write:
        with open(args.write, 'w') as handle:
            json.dump(calibration, handle, indent=2, sort_keys=True)
            handle.write('\n')
    if args.json:
        print(json.dumps(calibration, indent=2, sort_keys=True))
        return calibration_exit_code(calibration)
    return format_calibration(calibration)


def reconstruct_main(args):
    try:
        calibration = load_calibration(args.calibration)
        summaries = summaries_for([args.target], control=args.control,
                                  min_signal=args.min_signal,
                                  min_prominence=args.min_prominence,
                                  tracer=args.tracer)
    except (OSError, ValueError) as error:
        sys.stderr.write('pika_depth.py: %s\n' % error)
        return 1
    summary = summaries[0]
    # The tape reading is only ever a score to measure against, so a scene
    # without one - or with one that is not a number a tape could have said -
    # still reconstructs, and the error column of its report stays empty.
    distance = _usable_distance(args.distance_mm
                                if args.distance_mm is not None
                                else summary.get('distance_mm'))
    result = reconstruct(summary, calibration, distance_mm=distance,
                         tape_mm=args.tape_mm)
    if args.out:
        if not os.path.isdir(args.out):
            os.makedirs(args.out)
        report = dict(result)
        report['calibration'] = {
            'path': args.calibration,
            'status': calibration.get('status'),
            'model': calibration.get('model'),
            'fitted_range_mm': calibration.get('fitted_range_mm'),
            'intrinsics': calibration.get('intrinsics'),
        }
        with open(os.path.join(args.out, REPORT_NAME), 'w') as handle:
            json.dump(report, handle, indent=2, sort_keys=True)
            handle.write('\n')
        if result['points']:
            write_points_csv(os.path.join(args.out, POINTS_CSV),
                             result['points'])
            if calibration.get('intrinsics'):
                write_points_ply(
                    os.path.join(args.out, POINTS_PLY), result['points'],
                    comments=['calibration %s' % args.calibration,
                              'XYZ provisional: %s' % INTRINSIC_CAVEAT])
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result['points'] else 2
    return format_reconstruction(result, calibration)


if __name__ == '__main__':
    sys.exit(main())



