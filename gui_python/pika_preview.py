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


def preview_for_periods(periods, calibration_path, *, illumination=None,
                        distance_mm=None, label="live", tracer="lines"):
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
                settings_signature=signature)
            problems.extend(result.get("problems") or [])
        except (OSError, ValueError) as exc:
            problems.append(str(exc))

    summary = {"observations": len(lit_frames)} if lit_frames else None
    cloud = cloud_from_points(result.get("points") or []) if result else None
    if result is not None:
        status = "preview" if cloud else (result.get("status") or "no-preview")

    return {
        "status": status,
        "label": label,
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
