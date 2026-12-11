"""Turn a recorded Pika capture into something the app can show.

This is deliberately a preview, not a scanner backend. It reads a recording
that `tools/pika_capture.py` wrote, runs the offline reconstruction from
`tools/pika_depth.py`, and hands the window the arrays it needs: a sparse
point cloud, a difference image, and a traced-line overlay. The warning is
part of the result, not decoration: the lateral scale has not been qualified
on the bench, so XYZ is provisional even when the depth fit validates.
"""

from __future__ import annotations

import json
import sys
from collections import deque
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import pika_depth  # noqa: E402
import pika_look  # noqa: E402
import pika_replay  # noqa: E402
import pika_scene  # noqa: E402

CALIBRATION_NAME = "depth_calibration.json"
PREVIEW_WARNING = "Experimental Pika preview — metric scale unverified."

#: How far above a placement the calibration search climbs. A sweep keeps its
#: calibration beside the placements it was fitted on — one level up on the
#: bench, two if the session is filed under a date — and one further up belongs
#: to a different session. Climbing to the filesystem root is how a stray
#: `depth_calibration.json` left in `/tmp` ends up reconstructing a target at a
#: distance it was never standing at.
CALIBRATION_SEARCH_LEVELS = 3

# The lines are sparse, so colour is the only way to tell one traced line
# from another in the viewport. These are bright enough to stay visible over
# the viewport's blue base colour when the user turns "Color" on.
LINE_PALETTE = (
    (255, 90, 90), (90, 220, 120), (90, 150, 255), (255, 210, 90),
    (220, 120, 255), (90, 230, 230), (255, 150, 60), (180, 255, 120),
)



def find_calibration(directory: str | Path) -> Path | None:
    """The nearest `depth_calibration.json` above a recording, within the bound.

    A sweep usually keeps one calibration beside the placements, not inside
    each placement, so searching upward is what makes opening a capture a
    one-click action instead of a hunt for the right file.
    """
    start = Path(directory).resolve()
    for candidate in (start, *list(start.parents)[:CALIBRATION_SEARCH_LEVELS]):
        path = candidate / CALIBRATION_NAME
        if path.is_file():
            return path
    return None


def _colors_by_identity(points: list[dict]) -> np.ndarray:
    colors = np.zeros((len(points), 3), np.uint8)
    chosen: dict[str, tuple[int, int, int]] = {}
    for row, point in enumerate(points):
        identity = str(point.get("identity", ""))
        if identity not in chosen:
            chosen[identity] = LINE_PALETTE[len(chosen) % len(LINE_PALETTE)]
        colors[row] = chosen[identity]
    return colors


def _normals(points: list[dict], fit: dict | None) -> np.ndarray:
    if fit and fit.get("normal"):
        normal = np.asarray(fit["normal"], dtype=np.float32)
    else:
        normal = np.array([0.0, 0.0, -1.0], dtype=np.float32)
    length = float(np.linalg.norm(normal))
    if length <= 1e-9:
        normal = np.array([0.0, 0.0, -1.0], dtype=np.float32)
    else:
        normal = normal / length
    return np.tile(normal, (len(points), 1)).astype(np.float32)


def cloud_from_points(points: list[dict]) -> tuple | None:
    """The viewport's (points, colors, normals, plane_fit), or None.

    No XYZ means no cloud. Inventing a focal length to turn pixel positions
    into millimetres is exactly the mistake this preview is supposed to make
    visible, not hide.
    """
    if not points or any("x_mm" not in point for point in points):
        return None
    xyz = np.array([[point["x_mm"], point["y_mm"], point["z_mm"]]
                    for point in points], dtype=np.float32)
    fit = pika_depth.plane_fit(points)
    return xyz, _colors_by_identity(points), _normals(points, fit), fit



def _overlay_from_summary(directory: str | Path, summary: dict) -> tuple:
    """A traced-line RGB overlay and the unstretched difference mean."""
    recording = pika_replay.load_recording(str(directory))
    pairs, _width, _height = pika_look.buffers(recording)
    if not pairs:
        raise ValueError("the recording has no lit/ambient observation to show")
    mean = np.mean([lit - ambient for ambient, lit in pairs], axis=0)
    image, low, high, flat = pika_look.stretch_array(mean)
    rgb = pika_look.paint_tracks(
        image, summary.get("tracks") or [], summary.get("line_axis") or "vertical")
    return rgb, image, {
        "observations": len(pairs),
        "window": [low, high],
        "flat": flat,
    }


def _warning(calibration: dict | None, problems: list[str], have_cloud: bool,
             matching: dict | None = None) -> str:
    """What the window says over this preview while it is on screen.

    A cloud that was built carries the scale caveat whatever else went wrong
    with the run. A cloud that was not built carries the reason it was not: a
    warning about the scale of nothing is not a warning anyone can act on.

    `matching`, when a cloud was built, says how the traced lines were matched
    to the calibration: by position (robust to a line dropping out and shifting
    the ranks after it) or by rank (the tracer's left-to-right numbering, sound
    only while the same set of lines is visible). It is the difference between a
    cloud that survived a curved or partly-occluded object and one that only
    worked because every line happened to be there.
    """
    if not have_cloud:
        return "Nothing reconstructed: " + ("; ".join(problems) or "no reason given")
    warning = PREVIEW_WARNING
    if matching:
        fitted = matching.get("fitted")
        matched = matching.get("matched")
        traced = matching.get("traced")
        if matching.get("by_position"):
            warning += f" Matched {matched} of {fitted} lines by position."
        else:
            warning += f" Matched {traced} of {fitted} lines by rank."
        # Fix 2: tracks position matching could not place are kept out
        # of the cloud but reported, so a partial cloud says what it lost
        # instead of the whole scene being refused.
        dropped = matching.get("dropped")
        if dropped:
            dropped_ids = ", ".join(matching.get("dropped_ids") or [])
            warning += (f" Dropped {dropped} tracked line"
                        f"{'' if dropped == 1 else 's'}"
                        f" ({dropped_ids or 'unknown'}): position matching"
                        " could not place them on the calibration.")
    if calibration:
        status = calibration.get("status") or "unknown"
        if status != "validated":
            warning += f" Calibration status: {status}."
        caveat = (calibration.get("intrinsics") or {}).get("caveat")
        if caveat:
            warning += f" {caveat}"
    if problems:
        warning += " " + "; ".join(problems)
    return warning


def preview_for_directory(directory: str | Path,
                          calibration_path: str | Path | None = None) -> dict:
    """Build the preview data for one recorded Pika capture.

    Nothing here raises for a directory that simply is not a capture, or for a
    capture that cannot be reconstructed: each of those is a thing the window
    has to say out loud and go on after, so it comes back in `status` and
    `problems` instead of as an exception the caller has to guess at.
    """
    directory = Path(directory)
    calibration_path = (Path(calibration_path) if calibration_path is not None
                        else find_calibration(directory))
    problems: list[str] = []
    summary = None
    try:
        summary = pika_depth.summaries_for([str(directory)])[0]
    except (OSError, ValueError, pika_replay.RecordingError) as exc:
        problems.append(f"{directory}: {exc}")

    calibration = None
    if calibration_path is None:
        problems.append(f"no {CALIBRATION_NAME} found beside this recording")
    else:
        try:
            calibration = pika_depth.load_calibration(calibration_path)
        except (OSError, ValueError) as exc:
            problems.append(str(exc))

    result = None
    cloud = None
    if summary is not None and calibration is not None:
        result = pika_depth.reconstruct(summary, calibration,
                                        distance_mm=summary.get("distance_mm"))
        problems.extend(result.get("problems") or [])
        cloud = cloud_from_points(result.get("points") or [])

    overlay = difference = None
    overlay_info = None
    if summary is not None:
        try:
            overlay, difference, overlay_info = _overlay_from_summary(directory, summary)
        except (OSError, ValueError, pika_replay.RecordingError) as exc:
            problems.append(str(exc))

    if summary is None:
        status = "not-a-capture"
    else:
        status = "preview" if cloud else (result or {}).get("status") or "no-preview"
    points = result.get("points") if result else []
    properties = {
        "Model name": directory.name,
        "Scanner": "Pika recording (offline preview)",
        "Rendering state": "Raw",
        "Rendering frames": str((summary or {}).get("observations", "—")),
        "Points": (f"{len(cloud[0]):,} reconstructed" if cloud
                   else f"0 reconstructed ({len(points or []):,} depth-only)"),
        "Scan settings": (
            # The calibration's whole path, not just its name: the search
            # climbs, and which session's calibration was used is the first
            # thing to check when the distances look wrong.
            f"calibration {calibration_path or 'none'} · "
            f"status {calibration.get('status') if calibration else 'missing'} · "
            f"axis {(summary or {}).get('line_axis') or 'unknown'}"
        ),
    }
    return {
        "status": status,
        "directory": str(directory),
        "calibration_path": str(calibration_path) if calibration_path else None,
        "summary": summary,
        "calibration": calibration,
        "result": result,
        "cloud": cloud,
        "overlay": overlay,
        "difference": difference,
        "overlay_info": overlay_info,
        "problems": problems,
        "warning": _warning(calibration, problems,
                            cloud is not None and len(cloud[0]) > 0,
                            (result or {}).get("matching")),
        "properties": properties,
    }


def gauge_bands(calibration: dict | None) -> tuple | None:
    """Distance-gauge bands from a Pika calibration: (edges, scale, note).

    The calibration is the only statement this rig has about what distance
    it works at, and it makes two: `fitted_range_mm` - the distances its
    placements actually stood at - and `supported_range_mm` - how far past
    them the fit is trusted. The gauge's best band is the fitted range;
    its neighbour reaches to the supported limit. The gauge's one weakness
    is its shape: it has one band below Excellent, so the supported-but
    unfitted stretch below the fitted low end reads as too-near there even
    though the calibration trusts it; the note says so and the marker and
    histogram still state the numbers.

    What this does *not* establish is the scanner's own usable range: the
    calibration's ranges describe the fit, and no bench sweep has yet said
    where the lines stop being good (BENCH-02 is that measurement and it
    is pending). The note says so, and goes on the gauge's tooltip.
    """
    if not calibration:
        return None
    fitted = calibration.get("fitted_range_mm")
    supported = calibration.get("supported_range_mm")
    if (not fitted or not supported
            or len(fitted) != 2 or len(supported) != 2):
        return None
    (fit_low, fit_high), (support_low, support_high) = fitted, supported
    if not (support_low <= fit_low <= fit_high <= support_high):
        return None
    pad = max(40.0, 0.1 * (support_high - support_low))
    edges = (int(fit_low), int(fit_high), int(support_high), int(support_high))
    scale = (int(support_low - pad), int(support_high + pad))
    note = ("Bands are the calibration's ranges, not a bench sweep of the "
            "scanner. Excellent is where its placements stood (%d-%d mm) and "
            "good reaches to where its fit stops being trusted (%d mm). The "
            "fit is trusted down to %d mm as well, though the gauge's shape "
            "calls that stretch too-near. The scanner's own usable range is "
            "unmeasured (BENCH-02 pending)."
            % (fit_low, fit_high, support_high, support_low))
    return edges, scale, note


def distance_sample(preview: dict) -> tuple | None:
    """The gauge's numbers for one preview: (all depths mm, centre mm or None).

    The POP 4 gauge is fed a depth image and reads the middle fifth of it
    (`center_distance_mm`). A line scan has no grid, so the same two
    statistics come off the points instead: every point's depth for the
    histogram, and the median depth of the points whose pixels fall in the
    middle fifth of the frame for the marker - the middle of the view,
    stated on the frame the calibration says the images have.
    """
    points = (preview.get("result") or {}).get("points") or []
    depths = [point["depth_mm"] for point in points
              if point.get("depth_mm") is not None]
    if not depths:
        return None
    centre = None
    intrinsics = (preview.get("calibration") or {}).get("intrinsics") or {}
    width, height = intrinsics.get("width"), intrinsics.get("height")
    if width and height:
        middle = [point["depth_mm"] for point in points
                  if point.get("depth_mm") is not None
                  and 2 * height // 5 <= point.get("row", -1) <= 3 * height // 5
                  and 2 * width // 5 <= point.get("column", -1)
                  <= 3 * width // 5 + 1]
        centre = float(np.median(middle)) if middle else None
    return np.asarray(depths, dtype=float), centre


def preview_for_periods(periods, calibration_path, *, illumination=None,
                        distance_mm=None, label="live", tracer="lines",
                        camera_bit=None):
    """Reconstruct a live stream of lit/ambient periods into a cloud.

    This is the live counterpart of `preview_for_directory`. `periods` is an
    iterable of (ambient, lit) frame pairs - the two buffers of a Pika period
    the engine already separates, held in memory rather than read back off
    disk. The reconstruction itself runs in the engine, whole and in one
    crossing: `all3dscan_engine.pika_reconstruct` takes the raw periods and
    the calibration and returns the points, with the tracing, the threshold,
    the identity decode and the triangulation all inside it (the pipeline is
    straight - CLAUDE.md, 2026-12-03). The engine call runs detached from
    the interpreter, so the capture thread is not stalled while it works.
    This function assembles the arguments and maps the answer back into the
    shape the window draws; `tools/pika_scene.py` and `tools/pika_depth.py`
    are the prototypes the engine is pinned against, and they still run for
    the offline preview.

    `illumination` is the device's current settings, as a summary reports
    them. `reconstruct` refuses a scene whose settings differ from the
    calibration's, so passing them through is what makes that refusal happen
    for a live stream too, rather than reconstructing geometry the calibration
    was never fitted for. A live stream whose settings are not the
    calibration's comes back with no cloud and the reason in `problems`.

    `camera_bit` routes the periods' differences to one IR camera's view -
    1 keeps where the second buffer is brighter than the first, 0 the
    sign-flipped other way - the same routing the offline tools do per
    camera (`pika_depth.summaries_by_camera`, `pika_scene.analyze`). None
    keeps the merged difference, where both cameras' line sets ride in one
    scene. The preview carries the bit it ran with as `camera_bit`.
    """
    import all3dscan_engine as engine  # compiled; imported on use like the tools

    lit_frames, ambient_frames = [], []
    width = height = None
    for ambient, lit in periods:
        lit = np.asarray(lit, dtype=np.uint8)
        ambient = np.asarray(ambient, dtype=np.uint8)
        if lit.shape != ambient.shape:
            raise ValueError("a period has a lit frame of %s over an ambient "
                             "frame of %s" % (lit.shape, ambient.shape))
        if width is None:
            height, width = lit.shape
        elif lit.shape != (height, width):
            raise ValueError("a period is %dx%d, not the %dx%d the others are"
                             % (lit.shape[1], lit.shape[0], width, height))
        lit_frames.append(lit)
        ambient_frames.append(ambient)

    problems = []
    calibration = None
    if calibration_path is None:
        problems.append("no %s given" % CALIBRATION_NAME)
    else:
        try:
            calibration = pika_depth.load_calibration(calibration_path)
        except (OSError, ValueError) as exc:
            problems.append(str(exc))

    result = None
    status = "no-periods" if not lit_frames else "no-preview"
    if not lit_frames:
        problems.append("no lit/ambient periods to reconstruct")
    elif calibration is not None:
        # The scene's settings signature, built exactly as the prototype
        # builds it, so the engine's settings gate sees what pika_depth's
        # would have seen. No illumination at all is no signature, not an
        # empty one.
        signature = None
        if illumination:
            signature = json.dumps(
                {"preset": illumination.get("preset"),
                 "as_read_back": illumination.get("as_read_back") or {}},
                sort_keys=True)
        try:
            result = engine.pika_reconstruct(
                lit_frames, ambient_frames, str(calibration_path),
                tracer=tracer, distance_mm=distance_mm, source=label,
                settings_signature=signature, camera_bit=camera_bit)
            problems.extend(result.get("problems") or [])
        except (OSError, ValueError) as exc:
            problems.append(str(exc))

    summary = {"observations": len(lit_frames)} if lit_frames else None
    cloud = cloud_from_points(result.get("points") or []) if result else None
    if result is not None:
        status = "preview" if cloud else (result.get("status") or "no-preview")

    preview = {
        "status": status,
        "label": label,
        "camera_bit": camera_bit,
        "calibration_path": str(calibration_path) if calibration_path else None,
        "summary": summary,
        "calibration": calibration,
        "result": result,
        "cloud": cloud,
        "problems": problems,
        "warning": _warning(calibration, problems,
                            cloud is not None and len(cloud[0]) > 0,
                            (result or {}).get("matching")),
    }
    # The distance gauge's numbers ride with the preview rather than being
    # recomputed on the GUI thread: they come off the points this result
    # already holds, and the worker is already holding them.
    sample = distance_sample(preview)
    preview["gauge_distances"] = sample[0] if sample else None
    preview["gauge_centre_mm"] = sample[1] if sample else None
    preview["gauge_bands"] = gauge_bands(calibration)
    return preview


def _stereo_views(recording):
    """Average a recording's frames into one view per IR camera.

    The two IR cameras share the one "De" stream, interleaved frame by
    frame and tagged in the metadata (3084 / 3340). Each buffer joins the
    camera its modal camera tag names, and every frame of that camera is
    averaged into one noise-reduced view. The tag *names* the group; it
    does not decide which camera is left and which is right - that is
    settled by content in `preview_for_stereo_directory`, because the tag
    tracks the actual camera only imperfectly at bench distances.

    Returns `(views, counts)`: `views` maps each camera tag to its
    averaged u8 frame, `counts` how many frames went into each.
    """
    negotiated = recording["negotiated"]
    width = negotiated.get("width")
    height = negotiated.get("height")
    if not width or not height:
        raise ValueError("the recording does not say what size its frames are")
    if recording["compressed"]:
        raise ValueError(
            "%s is a compressed format: stereo averaging needs whole "
            "uncompressed frames" % recording["fourcc"])
    sums, counts = {}, {}
    for entry in recording["entries"]:
        tag = pika_replay.camera_tag_of(entry)
        if tag is None:
            continue
        frame = np.frombuffer(
            pika_replay.buffer_of(recording, entry),
            dtype=np.uint8).reshape(height, width)
        if tag not in sums:
            sums[tag] = np.zeros((height, width), dtype=np.float64)
            counts[tag] = 0
        sums[tag] += frame
        counts[tag] += 1
    views = {tag: (total / counts[tag]).astype(np.uint8)
             for tag, total in sums.items() if counts[tag]}
    return views, counts


def preview_for_stereo_directory(directory, *, min_signal=60.0,
                                 min_coverage=0.25, track_dedup_px=None):
    """Build the preview data for a two-camera (line-stereo) recording.

    Stereo is a separate route from the fan preview above: the fan
    triangulates one camera's traced lines against a calibration curve,
    while stereo matches each camera's lines against the other's across
    the rig's ~68 mm baseline. Both trace the same DOE lines; they differ
    in how a line's depth is found.

    The frames are grouped into one view per camera by metadata tag
    (`_stereo_views`), then matched by `all3dscan_engine.pika_line_stereo`
    - the whole stereo phase (trace both, match across the epipolar
    geometry, triangulate) runs in one engine call, the pipeline is
    straight (CLAUDE.md, 2026-12-03).

    Which view is "left" and which is "right" is decided by content, not
    by the tag: both orderings are run and the one whose lines actually
    land on the other camera's epipolar curves (the higher coverage) is
    kept. A recording that is not a stereo pair - two views of one camera,
    like the m4 flat-field runs - comes back saying so through its low
    coverage rather than being papered over. `min_coverage` is the
    pre-registered 25% gate of M13.2, reused here as the "weak stereo"
    line so the app and the bench plan agree on what counts.
    """
    import all3dscan_engine as engine

    directory = Path(directory)
    problems: list[str] = []
    result = None
    cloud = None
    counts: dict = {}
    try:
        recording = pika_replay.load_recording(str(directory))
        views, counts = _stereo_views(recording)
    except (OSError, ValueError, pika_replay.RecordingError) as exc:
        problems.append("%s: %s" % (directory.name, exc))
        views = {}

    if len(views) != 2:
        problems.append(
            "expected two IR camera views, found %d - this does not look "
            "like a two-camera stereo recording" % len(views))
    else:
        (tag_a, view_a), (tag_b, view_b) = sorted(views.items())
        best = None
        # `track_dedup_px` is forwarded only when the caller set it, so the
        # engine's own default (10 px) is what an untouched knob uses.
        stereo_kwargs = {}
        if track_dedup_px is not None:
            stereo_kwargs["track_dedup_px"] = track_dedup_px
        if min_signal is None:
            # Auto floor: the recording's own scene picks it (pika_floor,
            # measured 2026-12-09). The ladder runs both orderings at every
            # candidate, so its winner is already the result; `first` says
            # which view the ladder kept as left, for the weak-stereo note.
            import pika_floor
            min_signal, res, first = pika_floor.choose_floor(
                lambda left, right, floor: engine.pika_line_stereo(
                    left, right, min_signal=floor, **stereo_kwargs),
                view_a, view_b, problems)
            if res is not None:
                best = (res, tag_a if first else tag_b,
                        tag_b if first else tag_a)
        else:
            stereo_kwargs["min_signal"] = min_signal
            for left_tag, left, right_tag, right in (
                    (tag_a, view_a, tag_b, view_b),
                    (tag_b, view_b, tag_a, view_a)):
                try:
                    res = engine.pika_line_stereo(left, right, **stereo_kwargs)
                except (OSError, ValueError) as exc:
                    problems.append("line stereo with camera %d as left failed: %s"
                                    % (left_tag, exc))
                    continue
                # Content decides the ordering: the pairing whose lines land
                # on the other camera's epipolar curves matches more of them.
                if best is None or res["coverage"] > best[0]["coverage"]:
                    best = (res, left_tag, right_tag)
        if best is not None:
            result, left_tag, _right_tag = best
            result["stereo_floor"] = float(min_signal)
            if result["coverage"] < min_coverage:
                problems.append(
                    "weak stereo: only %.0f%% of lines matched (camera %d used "
                    "as left) - the two views may be one camera"
                    % (100 * result["coverage"], left_tag))
            # A per-line identity so the viewport colours each traced line
            # apart, exactly as the fan preview does.
            points = []
            for point in result["points"]:
                point = dict(point)
                point["identity"] = "line-%d" % point.get("track_id", 0)
                points.append(point)
            result["points"] = points
            cloud = cloud_from_points(points)

    n_points = len(cloud[0]) if cloud is not None else 0
    if cloud is not None and n_points > 0:
        median = result.get("median_depth_mm")
        depth_note = ("median depth %.0f mm, " % median) if median is not None else ""
        warning = ("Line-stereo preview: %s%.0f%% of traced lines matched across "
                   "the rig baseline." % (depth_note, 100 * result["coverage"]))
    else:
        warning = "Nothing reconstructed."
    if problems:
        warning += " " + "; ".join(problems)

    depth_str = ("%.0f mm" % result["median_depth_mm"]
                 if result and result.get("median_depth_mm") is not None else "\u2014")
    frame_note = (" + ".join(str(counts[t]) for t in sorted(counts))
                  if counts else "\u2014")
    properties = {
        "Model name": directory.name,
        "Scanner": "Pika recording (line stereo)",
        "Rendering state": "Raw",
        "Rendering frames": frame_note,
        "Points": (f"{n_points:,} reconstructed" if n_points
                   else "0 reconstructed (%d depth-only)"
                   % len((result or {}).get("points") or [])),
        "Scan settings": ("embedded stereo rig \u00b7 coverage %.0f%% \u00b7 median "
                          "depth %s" % (100 * result["coverage"], depth_str)
                          if result else "\u2014"),
    }
    preview = {
        "status": "preview" if n_points > 0 else "no-preview",
        "directory": str(directory),
        "calibration_path": None,
        "summary": None,
        "calibration": None,
        "result": result,
        "cloud": cloud,
        "overlay": None,
        "difference": None,
        "overlay_info": None,
        "problems": problems,
        "warning": warning,
        "properties": properties,
    }
    # The gauge rides with the preview, as in the live path. Stereo has no
    # fan calibration, so the centre marker has no frame to read; the depth
    # histogram still comes off the points.
    sample = distance_sample(preview)
    preview["gauge_distances"] = sample[0] if sample else None
    preview["gauge_centre_mm"] = sample[1] if sample else None
    preview["gauge_bands"] = None
    return preview


class StereoTemporalGate:
    """Holds live line-stereo lines to their recent depths.

    The matcher commits each traced fan line to one depth per job. On a scene
    with a depth edge - a line that straddles the box's front wall and the
    desk behind it - which surface it commits to can flip between jobs: the
    line's image column stays put while its depth jumps tens of millimetres.
    That is a matcher artefact, not scene motion; the rig and the scene are
    static between jobs a fraction of a second apart.

    The gate holds the matcher to that: a line whose column has not moved
    (within `max_column_px`) should not have moved in depth either. Each
    physical line is tracked by its image *column* - the engine's `track_id`
    churns job to job, the fan's columns do not - and a short window of the
    line's recent *accepted* depths is its reference. A reading that jumps
    more than `max_jump_mm` from that median is withheld from the job: none of
    its points reach the cloud, and it is reported so the log can show the
    gate acting.

    A line's first `window` observations are accepted unconditionally (there
    is no history to judge against yet), which is also why a dip inside that
    startup transient passes through. The reference is a median, so a stray
    reading among the window's history cannot drag it.

    This is a stopgap, measured against the 2026-12-09 flip log: on that
    sequence it suppresses 93.5% of the desk-layer artefact while dropping
    0.0% of the box-layer (correct) readings, and the defaults sit in the
    middle of a wide plateau (eps_d 8-15 mm, eps_col 10-15 px, window 3-5 all
    behaved identically). It suppresses the flip; it does not reconstruct
    both surfaces of a straddling line - that is the edge-aware matcher's job.

    State is per live session: the owner calls `reset()` when a session
    starts. The live worker owns one gate and only touches it from its own
    thread (the job slot and the reset slot), so there is no locking here.
    """

    def __init__(self, max_jump_mm: float = 10.0,
                 max_column_px: float = 15.0, window: int = 5) -> None:
        self.max_jump_mm = float(max_jump_mm)
        self.max_column_px = float(max_column_px)
        self.window = int(window)
        self.reset()

    def reset(self) -> None:
        """Forgets every tracked line, so the next session starts fresh."""
        # One entry per physical line: the last accepted column and the
        # recent accepted depths. Lines are found by column proximity, not by
        # a key, so a plain list is the whole state.
        self._lines: list = []

    @staticmethod
    def _mean(values):
        values = list(values)
        if not values:
            return None
        return sum(values) / len(values)

    def _judge(self, col: float, depth: float):
        """Decide one line reading. Returns the reference depth it was held
        at (a jump to be dropped), or None to keep it. Keeps the state current
        for the accepted readings."""
        best, best_d = None, self.max_column_px
        for line in self._lines:
            d = abs(line["col"] - col)
            if d <= best_d:
                best, best_d = line, d
        if best is None:
            # A column no tracked line is near: a new line, seeded and kept.
            self._lines.append(
                {"col": col, "depths": deque([depth], maxlen=self.window)})
            return None
        depths = best["depths"]
        if len(depths) < self.window:
            # Seeding: no reference yet, accept and build the history.
            depths.append(depth)
            best["col"] = col
            return None
        ref = float(np.median(depths))
        if abs(depth - ref) > self.max_jump_mm:
            return ref  # depth moved while the column held: withhold it
        depths.append(depth)
        best["col"] = col
        return None

    def filter(self, points: list):
        """Split `points` into (kept, dropped) by the temporal rule.

        Points are grouped into lines by their identity (the preview sets one
        per engine track) and each line is judged as a whole: its mean column
        is matched to a tracked line, its mean depth compared to that line's
        reference. A dropped line contributes none of its points. `dropped`
        describes each withheld line for the log. A point with no identity or
        no column/depth cannot be placed on a line and is kept rather than
        guessed at, by the module's defensive rule.
        """
        groups: dict = {}
        for point in points:
            groups.setdefault(point.get("identity"), []).append(point)
        drop_idents = set()
        dropped = []
        for ident, pts in groups.items():
            if ident is None:
                continue  # no line identity: cannot judge, keep
            col = self._mean(p.get("column") for p in pts
                             if p.get("column") is not None)
            depth = self._mean(p.get("depth_mm") for p in pts
                               if p.get("depth_mm") is not None)
            if col is None or depth is None:
                continue  # cannot judge, keep
            held = self._judge(col, depth)
            if held is not None:
                drop_idents.add(ident)
                dropped.append({
                    "identity": ident,
                    "column": round(col, 1),
                    "depth_mm": round(depth, 1),
                    "held_mm": round(held, 1),
                    "n": len(pts),
                })
        kept = [p for p in points if p.get("identity") not in drop_idents]
        return kept, dropped


def average_periods(periods):
    """Average each side of every period into one noise-reduced u8 view.

    The live stereo path's view builder, split out of
    `preview_for_stereo_periods` (2026-12-09) so the worker can read the
    scene's statistics off the very views the matcher will see: float64
    sums, back to u8, as `_stereo_views` does for a recording. Returns
    `(view_a, view_b, counts)`; `counts` is 0 - and the views None - when
    there were no periods. Raises ValueError on a shape mismatch, as the
    old inline loop did.
    """
    sums = None
    counts = 0
    for first, second in periods:
        first = np.asarray(first, dtype=np.uint8)
        second = np.asarray(second, dtype=np.uint8)
        if first.shape != second.shape:
            raise ValueError("a period has frames of %s and %s"
                             % (first.shape, second.shape))
        if sums is None:
            sums = [np.zeros(first.shape, dtype=np.float64),
                    np.zeros(first.shape, dtype=np.float64)]
        elif first.shape != sums[0].shape:
            raise ValueError("a period is %dx%d, not the %dx%d the others are"
                             % (first.shape[1], first.shape[0],
                                sums[0].shape[1], sums[0].shape[0]))
        sums[0] += first
        sums[1] += second
        counts += 1
    if counts == 0:
        return None, None, 0
    return ((sums[0] / counts).astype(np.uint8),
            (sums[1] / counts).astype(np.uint8), counts)


def preview_for_stereo_periods(periods, *, min_signal=60.0,
                               min_coverage=0.25, temporal_gate=None,
                               track_dedup_px=None):
    """Reconstruct a live stream of two-camera periods into a stereo cloud.

    The live counterpart of `preview_for_stereo_directory`. `periods` is an
    iterable of (slot0, slot1) frame pairs - the two buffers of a Pika
    period the window keeps in exposure-slot order (the `_pika_recon_pair`
    rule: larger slot second), each side one IR camera's exposure. The slot
    is the device's field-4 bit, the exact camera identifier; the noisy
    field-1 tag never enters here. Every slot0 frame is averaged into one
    camera's view and every slot1 frame into the other's, and the pair is
    matched by `all3dscan_engine.pika_line_stereo` - the whole stereo phase
    in one engine call, the pipeline is straight (CLAUDE.md, 2026-12-03).

    Which view is "left" and which is "right" is decided by content, not by
    slot: both orderings are run and the one whose lines actually land on
    the other camera's epipolar curves (the higher coverage) is kept - the
    same rule as `preview_for_stereo_directory`, so a mis-identified pair
    cannot masquerade as a result. `min_coverage` is M13.2's pre-registered
    25% gate, reused here as the "weak stereo" line.

    `temporal_gate` is an optional `StereoTemporalGate` (stateful across the
    session's jobs) applied to the matched lines before the cloud, median,
    gauge and point count are read off them: a line whose depth jumped while
    its column held is withheld, so the flip a straddling line makes between
    jobs never reaches the screen. None (the default) gates nothing.

    `min_signal` is the ridge-strength floor; None means Auto, and the
    scene picks its own floor from a small ladder around its 99th
    percentile (`pika_floor`, measured 2026-12-09 - a constant floor is
    wrong on every scene measured). The floor the job actually ran with
    rides back in `result["stereo_floor"]` for the log.

    `track_dedup_px` is the trace-dedup distance handed to the matcher: two
    left tracks closer than this are one fan line traced twice, and the
    longer trace wins. None (the default) lets the engine use its own 10 px;
    the app passes the panel knob's value.
    """
    import all3dscan_engine as engine  # compiled; imported on use like above

    problems: list[str] = []
    result = None
    cloud = None
    temporal_dropped: list = []

    view_a, view_b, counts = average_periods(periods)

    if counts == 0:
        problems.append("no periods to average - the stream has not delivered "
                        "a usable pair yet")
    else:
        best = None
        # `track_dedup_px` is forwarded only when the caller set it, so the
        # engine's own default (10 px) is what an untouched knob uses.
        stereo_kwargs = {}
        if track_dedup_px is not None:
            stereo_kwargs["track_dedup_px"] = track_dedup_px
        if min_signal is None:
            # Auto floor: the ladder runs both orderings at every candidate,
            # so its winner is already the result - no second pass.
            import pika_floor
            min_signal, best, _first = pika_floor.choose_floor(
                lambda left, right, floor: engine.pika_line_stereo(
                    left, right, min_signal=floor, **stereo_kwargs),
                view_a, view_b, problems)
            if best is None:
                problems.append("the auto floor found no usable matcher run")
        else:
            stereo_kwargs["min_signal"] = min_signal
            for left, right in ((view_a, view_b), (view_b, view_a)):
                try:
                    res = engine.pika_line_stereo(left, right, **stereo_kwargs)
                except (OSError, ValueError) as exc:
                    problems.append("line stereo failed with this ordering: %s"
                                    % exc)
                    continue
                # Content decides the ordering: the pairing whose lines land
                # on the other camera's epipolar curves matches more of them.
                if best is None or res["coverage"] > best["coverage"]:
                    best = res
        if best is not None:
            result = best
            result["stereo_floor"] = float(min_signal)
            if result["coverage"] < min_coverage:
                problems.append(
                    "weak stereo: only %.0f%% of lines matched - the two views "
                    "may be one camera, or the scene may be outside the rig's "
                    "working range" % (100 * result["coverage"]))
            # A per-line identity so the viewport colours each traced line
            # apart, exactly as the fan preview does.
            points = []
            for point in result["points"]:
                point = dict(point)
                point["identity"] = "line-%d" % point.get("track_id", 0)
                points.append(point)
            # Hold the lines to their recent depths before anything downstream
            # reads them, so the cloud, the median, the gauge and the count all
            # describe the gated set rather than the matcher's raw one.
            if temporal_gate is not None and points:
                points, temporal_dropped = temporal_gate.filter(points)
                if temporal_dropped:
                    result["temporal_dropped"] = temporal_dropped
                    depths = [p["depth_mm"] for p in points
                              if p.get("depth_mm") is not None]
                    if depths:
                        result["median_depth_mm"] = float(np.median(depths))
            result["points"] = points
            cloud = cloud_from_points(points)

    n_points = len(cloud[0]) if cloud is not None else 0
    if cloud is not None and n_points > 0:
        median = result.get("median_depth_mm")
        depth_note = ("median depth %.0f mm, " % median) if median is not None else ""
        warning = ("Live line-stereo: %s%.0f%% of traced lines matched across "
                   "the rig baseline." % (depth_note, 100 * result["coverage"]))
    else:
        warning = "Nothing reconstructed."
    if problems:
        warning += " " + "; ".join(problems)
    if temporal_dropped:
        warning += (" temporal gate withheld %d line(s) whose depth jumped "
                    "while their column held" % len(temporal_dropped))

    depth_str = ("%.0f mm" % result["median_depth_mm"]
                 if result and result.get("median_depth_mm") is not None else "\u2014")
    properties = {
        "Model name": "Live line stereo",
        "Scanner": "Pika live (line stereo)",
        "Rendering state": "Raw",
        "Rendering frames": ("%d periods averaged per camera" % counts
                             if counts else "\u2014"),
        "Points": (f"{n_points:,} reconstructed" if n_points
                   else "0 reconstructed"),
        "Scan settings": ("embedded stereo rig \u00b7 coverage %.0f%% \u00b7 median "
                          "depth %s" % (100 * result["coverage"], depth_str)
                          if result else "\u2014"),
    }
    preview = {
        "status": "preview" if n_points > 0 else "no-preview",
        "directory": None,
        "calibration_path": None,
        # The window counts periods off summary.observations; for stereo the
        # honest number is the periods averaged into the two views.
        "summary": {"observations": counts} if counts else None,
        "calibration": None,
        "result": result,
        "cloud": cloud,
        "overlay": None,
        "difference": None,
        "overlay_info": None,
        "problems": problems,
        "warning": warning,
        "properties": properties,
    }
    # The gauge rides with the preview, as in the offline stereo route: the
    # depth histogram off the points, no centre marker (there is no fan
    # calibration frame to read the middle of the view against).
    sample = distance_sample(preview)
    preview["gauge_distances"] = sample[0] if sample else None
    preview["gauge_centre_mm"] = sample[1] if sample else None
    preview["gauge_bands"] = None
    return preview
