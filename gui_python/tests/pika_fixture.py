"""A recorded Pika capture small enough for a test to carry.

The bench recordings under `captures/` are what say these tools work on real
pixels, and they are not in the repository — so a test that wants a capture
has to build one. What is built here is a scene of known geometry: three laser
lines whose column at a given row and a given distance the test can compute
exactly. That is what makes the assertions mean anything: against a real trace
nobody knows the right answer well enough to check it against, which is why
the tools' own tests are written the same way.

Import it, do not run it:

    from pika_fixture import write_capture
    placement = write_capture(scratch)   # what the window is asked to open
"""

import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
GUI_DIR = HERE.parent
ROOT = GUI_DIR.parent
for needed in (str(GUI_DIR), str(ROOT / "tools")):
    if needed not in sys.path:
        sys.path.insert(0, needed)

import pika_preview  # noqa: E402  (it puts tools/ on the path, and imports the tools)

depth = pika_preview.pika_depth

# The scene's ground truth, and the frame it is traced in. A line's column is
# its own offset, plus a parallax term over the distance, plus a shape term in
# the row — cubic, so an order-1 or order-2 fit cannot represent it.
WIDTH, HEIGHT = 1280, 960
BASE = {0: 300.0, 1: 390.0, 2: 480.0}
PARALLAX = 40000.0
SHAPE = (0.0, 0.0, 30.0, 5.0)
ROWS = list(range(200, 761, 40))
BACKGROUND = 20
SPILL, PEAK, WING = 30, 25, 5
ILLUMINATION = {"preset": "line-mode-0", "as_read_back": {"192": 0, "3": 1}}
INTRINSICS = {
    "fx": 657.0, "fy": 657.0, "cx": WIDTH / 2.0, "cy": HEIGHT / 2.0,
    "width": float(WIDTH), "height": float(HEIGHT),
    "source": "pika_fixture",
    "caveat": "the fixture's own intrinsics: the lateral scale of this scene "
              "was never measured, so the millimetres across it are provisional",
}


def across(line: int, distance: float, row):
    """Where line `line` falls, in columns, at `distance` and `row`."""
    t = (np.asarray(row, dtype=float) - 500.0) / 400.0
    shape = sum(coefficient * t ** power
                for power, coefficient in enumerate(SHAPE))
    return BASE[line] + PARALLAX / distance + shape


def summary(label: str, distance: float, where: str = "") -> dict:
    """One scene summary, as `pika_scene.py --write` leaves it."""
    return {
        "recording": str(Path(where) / label) if where else label,
        "label": label,
        "distance_mm": distance,
        "line_axis": "vertical",
        "width": WIDTH,
        "height": HEIGHT,
        "observations": 2,
        "illumination": dict(ILLUMINATION),
        "tracks": [{"id": line,
                    "mid": float(across(line, distance, ROWS[len(ROWS) // 2])),
                    # A row index is a whole row and the column is not, which is
                    # what `pika_scene.py` writes and what `pika_look.py` draws
                    # between: it steps along the row difference as an integer.
                    "rows": [[int(row), float(across(line, distance, row))]
                             for row in ROWS]}
                   for line in sorted(BASE)],
    }


def frame(distance: float, lit: bool = True) -> np.ndarray:
    """One GREY frame: the projector's lines on a lit target, or the room without them.

    The spill matters. `pika_replay.py` decides which buffer of a period is the
    lit one by clustering the buffers' levels, and three thin lines on a dark
    target move a frame's mean by hundredths of a level — without the target
    itself being lit as well, the two buffers are one cluster, and the period
    gets no lit/ambient labels at all.
    """
    level = BACKGROUND + (SPILL if lit else 0)
    pixels = np.full((HEIGHT, WIDTH), level, np.uint8)
    if not lit:
        return pixels
    rows = np.arange(HEIGHT)
    for line in sorted(BASE):
        columns = np.round(across(line, distance, rows)).astype(int)
        for offset, wing in ((-1, WING), (0, PEAK), (1, WING)):
            hit = columns + offset
            inside = (hit >= 0) & (hit < WIDTH)
            pixels[rows[inside], hit[inside]] = min(255, level + wing)
    return pixels


def write_recording(directory: Path, distance: float, periods: int = 2) -> None:
    """The frames the placement was traced from, as `pika_capture.py --out` writes them.

    Two buffers a period, 3.1 ms apart and 30.2 ms between periods — the
    cadence a real De run arrives at, because `pika_replay.py` pairs buffers by
    that gap and by nothing else.
    """
    import pika_capture

    buffers = []
    for position in range(periods):
        base = 1_000_000 + position * 30_200
        buffers.append((frame(distance, lit=False), base))
        buffers.append((frame(distance, lit=True), base + 3100))
    frames = [(sequence, pixels.tobytes(), when)
              for sequence, (pixels, when) in enumerate(buffers)]
    entries = pika_capture._frame_records(frames, [None] * len(frames))
    with open(directory / "frames.raw", "wb") as handle:
        for pixels, _when in buffers:
            handle.write(pixels.tobytes())
    with open(directory / "manifest.json", "w") as handle:
        json.dump({
            "device": "2bc5:0c0b", "interface": 0, "role": "de",
            "negotiated": {"node": "/dev/video2", "fourcc": "GREY",
                           "width": WIDTH, "height": HEIGHT,
                           "frame_bytes": WIDTH * HEIGHT, "fps": 30,
                           "metadata_node": None, "skipped_warmup": 0,
                           "dropped_reads": 0, "short_frames": 0},
            "frames": entries,
        }, handle)


def write_capture(root, calibration: bool = True, intrinsics: bool = True,
                  recording: bool = True) -> Path:
    """A session directory: a fitted calibration and one placement of the target.

    The calibration is fitted at 200 and 300 mm and the placement is standing
    at 250 mm — a distance the fit was never shown, which is how the bench
    leaves it. Returns the placement, which is what the window is asked to
    open; the calibration sits one level above it, as it does on the bench.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    sweep = [summary(label, distance) for distance, label in
             ((200.0, "flat-200mm"), (200.0, "flat-200mm-r2"),
              (300.0, "flat-300mm"), (300.0, "flat-300mm-r2"))]
    if calibration:
        fitted = depth.build_calibration(
            sweep, intrinsics=INTRINSICS if intrinsics else None)
        with open(root / depth.CALIBRATION_NAME, "w") as handle:
            json.dump(fitted, handle)
    placement = root / "flat-250mm"
    placement.mkdir(parents=True, exist_ok=True)
    with open(placement / "scene.json", "w") as handle:
        json.dump(summary("flat-250mm", 250.0, str(root)), handle)
    if recording:
        write_recording(placement, 250.0)
    return placement

