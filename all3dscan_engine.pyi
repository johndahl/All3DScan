"""All3DScan's processing engine, built from engine_rust/ by maturin."""

from typing import TypedDict

import numpy as np
import numpy.typing as npt

__version__: str

class Frame:
    """One captured frame: its point cloud and the images it was made from."""

    @property
    def points(self) -> npt.NDArray[np.float32]:
        """(N, 3) points in millimetres, camera frame."""
    @property
    def colors(self) -> npt.NDArray[np.uint8]:
        """(N, 3) colour of each point."""
    @property
    def normals(self) -> npt.NDArray[np.float32]:
        """(N, 3) unit normal of each point, facing the camera."""
    @property
    def depth_mm(self) -> npt.NDArray[np.uint16]:
        """(height, width) depth in millimetres; 0 where there is none."""
    @property
    def ir(self) -> npt.NDArray[np.uint8]:
        """(height, width) infrared image."""
    @property
    def rgb(self) -> npt.NDArray[np.uint8]:
        """(height, width, 3) image from the colour camera, whose size may
        differ from the depth's, and which is empty until the POP 4's colour
        camera has sent one."""
    @property
    def index(self) -> int:
        """The sensor's frame count after this capture."""

class Pop4Sensor:
    """The Revopoint POP 4 over USB.

    Opening one connects to the scanner and starts it streaming, which takes
    a few seconds, longer if it has to be reset first; it raises OSError with
    the scanner's reason if it cannot. The lights are "projector" and "fill
    light"; the scan modes "infrared", "blue laser" and "speckle". Leaving
    blue laser or speckle reboots the scanner, which takes about 45 seconds.
    """

    def __init__(self) -> None:
        """Connects, starts streaming and waits for a first frame, so that a
        sensor that opens is one that really delivers."""
    def __enter__(self) -> "Pop4Sensor": ...
    def __exit__(self, *exc_info: object) -> None: ...
    def capture_frame(self, voxel_mm: float | None = None,
                      timeout_ms: int = 2000) -> Frame | None:
        """Waits up to timeout_ms for the next frame; None if none came."""
    def set_light(self, light: str, on: bool) -> None: ...
    def set_light_level(self, light: str, level: int) -> None:
        """Sets a light's level, 0 to 255."""
    def light_on(self, light: str) -> bool: ...
    def light_level(self, light: str) -> int: ...
    def set_exposure(self, microseconds: int) -> None: ...
    def set_scan_mode(self, mode: str) -> None:
        """Switches the scan mode; back to "infrared" takes about 45 seconds."""
    def set_depth_range(self, near_mm: float, far_mm: float) -> None:
        """The working distance, in millimetres, the depth decoder searches."""
    def close(self) -> None:
        """Lets the scanner go. Calls after this raise ValueError."""
    @property
    def exposure_us(self) -> int: ...
    @property
    def scan_mode(self) -> str: ...
    @property
    def valid_fraction(self) -> float:
        """The share of the newest frame's pixels that got depth."""
    @property
    def connected(self) -> bool:
        """Whether the scanner is still there; False once it has unplugged."""
    @property
    def serial(self) -> str: ...
    @property
    def backend(self) -> str:
        """Which decoder and calibration are in use."""
    @property
    def last_error(self) -> str:
        """Why the last call that failed did, such as a capture returning None."""
    @property
    def frame_index(self) -> int: ...
    @property
    def closed(self) -> bool: ...

class PikaSensor:
    """The Creality Pika over USB: its infrared depth camera, as the driver
    hands it over.

    The Pika sends two buffers per frame period. capture() waits for a period to
    complete and returns the first of its two buffers — the first one the driver
    gave up, not the brighter one. second() is the other, and difference() is
    second minus first, which is where the projected pattern is if the two
    buffers are two exposures at all.

    The order they arrive in is not which is which: over one 24-buffer run the
    dimmer of the pair came first in nine periods and second in two. The device
    labels each buffer itself — exposure_slots is that label, and it is what
    says which buffer is ambient and which pattern-lit. Without it, neither is
    called either. There is no laser decoder yet, so a Pika frame is an infrared
    image rather than a range image: no points, no depth, no colour.
    """

    def __init__(self, fps: int | None = None) -> None:
        """Opens the depth node and starts it streaming at fps (pika_default_fps
        by default), which the camera may round to the rate it really runs at.
        Raises OSError with the reason if there is no Pika to read."""
    def __enter__(self) -> "PikaSensor": ...
    def __exit__(self, *exc_info: object) -> None: ...
    def capture(self, timeout_ms: int = 1000) -> npt.NDArray[np.uint8] | None:
        """Waits up to timeout_ms for one frame period to complete and returns
        the first of its two buffers as a (height, width) uint8 array; None if
        none came, which last_error says the reason for."""
    def difference(self) -> npt.NDArray[np.int16]:
        """The newest period's second buffer minus its first, as a
        (height, width) int16 array. Where the projected pattern is, if the two
        buffers are two exposures at all — which of the two is which is only
        known when exposure_slots says so, so the sign is part of the answer. A
        (0, 0) array before the first capture."""
    def second(self) -> npt.NDArray[np.uint8]:
        """The newest period's second buffer: the one the driver handed over
        after the one capture() returned, as a (height, width) uint8 array. A
        (0, 0) array before the first capture, like difference().

        Not called the ambient or unlit buffer: exposure_slots is what says
        which of the two is which, and only when the device said so."""
    def illuminate(self, preset: str) -> None:
        """Drives the projector with a named illumination preset — the names
        are pika_illumination_presets(), and "speckle-lit" is the combination
        measured on the bench to produce the alternation in level the depth
        camera's two buffers per period show. Raises OSError when a gate did not
        take the value it
        was told, which is the difference between a lit projector and a scan
        with nothing projected in it. A modifier the unit's own work mode pins
        is not an error: it shows up in unrestored_illumination instead."""
    def dark(self) -> None:
        """Puts the emitters out: the gates to 0 first, then the modifiers and
        the exposure back to what they were found at. close() does this on the
        way down, so a scanner this engine lit does not stay lit."""
    def set_exposure(self, value: int) -> None:
        """Asks the unit to integrate at `value` — the infrared exposure, which
        the device reports as 10..3000 in steps of 10 and holds at 1000 until
        something asks otherwise.

        The alternation in level the Pika's two buffers per period show is only
        visible if the dimmer of them still has something to integrate, and the
        exposure it was measured at on the bench is not the default. A value the
        unit will not take is not an error: what it holds instead shows up in
        unrestored_illumination. dark() puts the exposure back with the light."""
    @property
    def lit(self) -> bool:
        """Whether a gate reads non-zero: the projector is emitting light."""
    @property
    def lit_gates(self) -> list[int]:
        """Which gates those are, so a light left on can be named."""
    @property
    def illumination(self) -> list[tuple[int, int]]:
        """What the illumination properties read as, as (property, value).
        Only properties this session has written or probed are in it; a sensor
        that has only captured has asked nothing of the unit and reads empty."""
    def probe_illumination(self) -> list[tuple[int, int]]:
        """Reads every illumination property off the unit and writes none of
        them, returning what it holds as (property, value) pairs.

        This is the question "what did the last program leave behind?". A
        scanner this engine lit is dark by the time close() returns; a scanner
        something else died inside is still shining, and this is how the next
        program finds out. After it, lit and lit_gates speak for the device
        rather than for this session."""
    @property
    def unrestored_illumination(self) -> list[tuple[int, int, int]]:
        """Properties the device left off target, as (property, value it holds,
        value wanted). A gate in that list is light; a modifier is the unit
        holding its own mode."""
    @property
    def illumination_refusals(self) -> list[tuple[int, str]]:
        """Writes the device refused, as (property, reason) pairs."""

    def close(self) -> None:
        """Puts the emitters out, then lets the camera go. Calls after this
        raise ValueError."""
    @property
    def levels_alternate(self) -> bool:
        """Whether the newest period's two buffers really sit at different
        exposure levels. False means the two of it cannot be told apart, so
        difference() is noise and the frame should be dropped. Says nothing
        about which of the two is which."""
    @property
    def exposure_slots(self) -> tuple[int, int] | None:
        """The device's own exposure label for the newest period's two buffers,
        in the order they arrived: 0 is ambient, 1 is pattern-lit. (0, 1) is
        therefore not the same period as (1, 0).

        None means the metadata did not give a safe answer for that period —
        missing, late, or self-contradictory — which is unknown identity, not a
        guess to be sorted out by brightness. A label is accepted only when the
        V4L2 packet that carried it names that exact buffer and its clock lies
        inside metadata_window_us."""
    @property
    def exposure_slots_validated(self) -> bool:
        """Whether exposure_slots came from that packet ownership and time
        window. False means the newest period has no safe identity — not that a
        fallback label is being shown as though it were measured."""
    @property
    def metadata_error(self) -> str:
        """What the metadata node last said against itself; empty when it has
        been reading cleanly. Read this when exposure_slots_validated is False:
        a non-empty answer says there was no metadata to label the buffers with,
        which is a different fault from the device labelling them ambiguously."""
    @property
    def metadata_window_us(self) -> int:
        """The window metadata records are accepted by, in microseconds: half
        the negotiated frame period, floored at the delay the device's own
        record burst measures at (0 to 3518 us over one measured run)."""
    @property
    def metadata_streamed(self) -> bool:
        """Whether the depth node's metadata companion opened and is streaming.

        Check this first when exposure_slots answers None for every period: it
        is the difference between the device having nothing to say about a
        buffer and this program never having asked for it."""
    @property
    def metadata_records(self) -> int:
        """How many metadata records the node has produced since this sensor
        opened. Non-zero with exposure_slots still None means the records
        arrived and did not survive association; zero with metadata_streamed
        true means the node is open and saying nothing."""
    @property
    def metadata_record_bytes(self) -> int:
        """What the metadata node says one record is, in bytes; 0 when it
        streams a format that does not describe a record width, which is what a
        UVC payload-header stream does."""
    @property
    def dropped_buffers(self) -> int:
        """Buffers the camera sent that could not be paired — one of a period
        missing — since opening."""
    @property
    def errored_buffers(self) -> int:
        """Buffers refused because the driver said they came through damaged,
        since opening. Counted apart from dropped_buffers: this is the device
        reporting a fault, that is this reader failing to keep up."""
    @property
    def sequence_gaps(self) -> int:
        """Buffers the driver's own numbering says were delivered and never
        arrived, since opening. A stream can look even by timestamp and still
        have holes in it, and this is the only way to see them. A driver that
        does not number its buffers leaves this at zero, which is not a promise
        that none are missing."""
    @property
    def missing_buffers(self) -> int:
        """The buffers the driver's numbering says are missing from the newest
        period, between the two that were paired. Non-zero means the two buffers
        of the frame being looked at are not neighbours in the stream, however
        close their timestamps are."""
    @property
    def last_buffer_flags(self) -> int:
        """The flags the driver stamped the newest buffer it handed over with,
        raw. errored_buffers is the one of these the pairing acts on:
        V4L2_BUF_FLAG_ERROR, 0x40, "buffer is ready, but the data contained
        within is corrupted". The bits beside it mean something else — 0x4 is
        DONE, 0x1 that the buffer is mapped — and the timestamp bits say how to
        read the timestamps the pairing splits periods on. A Pika on the bench
        2026-11-24 stamped every buffer 0x00012001."""
    @property
    def gap_us(self) -> int:
        """How far apart the newest period's two buffers were, microseconds."""
    @property
    def pair_threshold_us(self) -> int:
        """The gap the pairer is currently using to separate one frame period
        from the next, in microseconds. It starts at half the negotiated frame
        period and widens when the buffers themselves show that periods sit
        further apart than that."""
    @property
    def width(self) -> int: ...
    @property
    def height(self) -> int: ...
    @property
    def fps(self) -> int:
        """The rate the depth camera agreed to run at, which is not always the
        one asked for."""
    @property
    def frame_index(self) -> int: ...
    @property
    def connected(self) -> bool:
        """Whether the depth node is still there; False once it has unplugged,
        after which capture() never gives another frame."""
    @property
    def backend(self) -> str: ...
    @property
    def last_error(self) -> str:
        """Why the last call that failed did, such as a capture returning None."""
    @property
    def closed(self) -> bool: ...

class PikaColorSensor:
    """The Creality Pika's colour camera — the node the vendor calls "RG" —
    as JPEG bytes, exactly as the node delivered them.

    It is the scene the scanner is looking at, not a measurement. Measured
    2026-12-09: the node enumerates YUYV and MJPG at 1280x960, but only MJPG
    streams — YUYV dies at VIDIOC_DQBUF with EINVAL at every rate tried — so
    the frames arrive as JPEG and decoding is the caller's business: the
    window shows them through Pillow, and the debug log writes the JPEG as it
    arrived. The camera shares the rig's SuperSpeed link with the depth node,
    so callers open it best-effort beside a PikaSensor and treat its absence
    as "no colour", never as a fault: a unit whose colour node is held
    elsewhere still has its infrared stream, and this class never opens in its
    place.
    """

    def __init__(self, fps: int | None = None) -> None:
        """Opens the colour node and starts it streaming at fps
        (pika_color_default_fps by default), which the camera may round to the
        rate it really runs at. Raises OSError with the reason if there is no
        colour camera to read."""
    def __enter__(self) -> "PikaColorSensor": ...
    def __exit__(self, *exc_info: object) -> None: ...
    def capture(self, timeout_ms: int = 1000) -> bytes | None:
        """Waits up to timeout_ms for one colour frame and returns its JPEG
        bytes; None if none came, which last_error says the reason for."""
    @property
    def width(self) -> int: ...
    @property
    def height(self) -> int: ...
    @property
    def fps(self) -> int:
        """The rate the colour camera agreed to run at, which is not always
        the one asked for."""
    @property
    def frame_index(self) -> int: ...
    @property
    def connected(self) -> bool:
        """Whether the colour node is still there. False once the scanner has
        unplugged, after which capture() never gives another frame."""
    @property
    def backend(self) -> str: ...
    @property
    def last_error(self) -> str:
        """Why the last call that failed did, such as a capture returning None."""
    @property
    def closed(self) -> bool: ...
    def close(self) -> None:
        """Lets the camera go. Calls after this raise ValueError."""

class Fusion:
    """Builds one point cloud out of a scan's frames.

    Each frame is aligned onto the model built so far (point-to-plane ICP)
    and merged into it, thinned to one point per voxel, carrying its colours
    and normals across. The first frame becomes the model and fixes the axes
    the rest are placed in; a frame that cannot be placed is left out.
    """

    def __init__(self, voxel_mm: float = 1.0) -> None: ...
    def add(
        self,
        points: npt.ArrayLike,
        colors: npt.ArrayLike,
        normals: npt.ArrayLike,
        depth_mm: npt.ArrayLike | None = None,
    ) -> FrameFit:
        """Aligns an (N, 3) frame onto the model and merges it. With its
        (height, width) depth image, the view is also kept for building a
        surface later."""
    def cloud(
        self,
    ) -> tuple[npt.NDArray[np.float32], npt.NDArray[np.uint8], npt.NDArray[np.float32]]:
        """The model so far: its points in millimetres, colours and normals."""
    def surface(
        self,
        intrinsics: tuple[float, float, float, float],
        voxel_mm: float = 1.0,
        smoothing: int = 8,
    ) -> tuple[npt.NDArray[np.float32], npt.NDArray[np.float32], npt.NDArray[np.uint32]]:
        """Melts the depth views kept during the scan into one closed
        surface: vertices in millimetres, a unit normal each, and three
        indices per triangle. Empty when there is nothing to build from."""
    def clear(self) -> None:
        """Throws the model away and starts again."""
    @property
    def views(self) -> int:
        """Depth views held for building a surface."""
    @property
    def model_points(self) -> int: ...
    @property
    def frames(self) -> int: ...
    @property
    def merged(self) -> int:
        """Frames handed over, and of those, the ones that were merged."""

class FrameFit(TypedDict):
    merged: bool
    """Whether the frame was aligned well enough to be merged."""
    overlap: float
    """The share of the frame's points lying on the model's surface."""
    rmse_mm: float
    """Their RMS distance from it."""
    model_points: int

def remove_speckle(
    points: npt.ArrayLike,
    colors: npt.ArrayLike,
    normals: npt.ArrayLike,
    radius_mm: float = 3.0,
    share: float = 0.2,
) -> tuple[npt.NDArray[np.float32], npt.NDArray[np.uint8], npt.NDArray[np.float32]]:
    """Drops the points with far fewer neighbours than the cloud's typically
    have: the speckle a depth camera leaves in mid-air. Both the radius and
    the threshold tune themselves to the cloud, so one setting suits a dense
    scan and a sparse one."""

def pop4_present() -> bool:
    """Whether a POP 4 is plugged in, without opening it."""

def pika_present() -> bool:
    """Whether a Pika is plugged in, without opening it."""

def pika_default_fps() -> int:
    """The rate a Pika's depth camera is asked for when nothing was chosen. The
    camera may settle on a different one, which a PikaSensor's fps says."""

def pika_color_present() -> bool:
    """Whether a Pika's colour camera node is on the system, without opening
    it. The colour camera shares the rig with the depth one, so this asks the
    same question of the same device."""

def pika_color_default_fps() -> int:
    """The rate a Pika's colour camera is asked for when nothing was chosen.
    The camera may settle on a different one, which a PikaColorSensor's fps
    says."""

def pika_illumination_presets() -> list[str]:
    """The illumination presets a PikaSensor's illuminate() takes, by name.
    "speckle-lit" is the combination measured on the bench to produce the
    alternation in level the depth camera's two buffers per period show; the
    others are the single emitters."""

def pika_line_stereo(left: npt.NDArray[np.uint8], right: npt.NDArray[np.uint8], *,
                     min_signal: float = 60.0, max_epipolar_px: float = 3.0,
                     max_gap_mm: float = 2.0, track_dedup_px: float = 10.0,
                     depth_range_mm: tuple[float, float] | None = None,
                     width_refine: bool = False,
                     adaptive_floor: tuple[float, int, float, float] | None = None) -> dict:
    """Line stereo, whole, in one call: two IR camera views in, a point cloud
    in the left camera's frame out.

    `left` and `right` are same-shaped grayscale frames - the per-camera views
    extracted from a two-camera recording. The function traces each frame's DOE
    lines, matches them across the rig's epipolar geometry and triangulates,
    end to end in this one engine call with no Python stage in between. The rig
    calibration is the one shipped in resources/ and embedded at compile time,
    so there is nothing to pass.

    The rig is not symmetric: swapping the two cameras mis-triangulates, so the
    caller pairs them by content (which ordering actually lands lines on the
    other camera's epipolar curves), not by a metadata tag.

    A fan line double-traced as two nearby ridges is reported once: left
    tracks closer than `track_dedup_px` count as one line, and `tracks_left`
    counts the distinct fan lines, keeping the longer trace of each, so a
    split trace cannot be matched to the wrong neighbour's ridge and flip the
    job between depth layers. `track_dedup_px = 0` disables the merge.

    Returns a dict: `points` (each with `x_mm`, `y_mm`, `z_mm`, `depth_mm`,
    `column`, `row`, `track_id`, `gap_mm`), `coverage`, `tracks_left`,
    `tracks_right`, `short_tracks`, `median_depth_mm`, `track_assignment`
    (which track-level assignment ran: "continuous", "epipolar" or "none")
    and `per_track`. The
    `min_signal` floor suits real bench captures, whose peaks sit far below a
    synthetic test scene's. Raises ValueError if the two views differ in shape.

    Two tracer upgrades are opt-in (2026-12-10 bench work, both default off
    until a known-distance target says otherwise):

    `width_refine` re-centres each traced point on the baseline-subtracted
    centroid of the profile across the line, over a window scaled by the
    measured line width. On a symmetric profile the Hessian centre already is
    the centroid and nothing moves (measured depth parity <= 1.3 mm on the
    bench captures); on a wide, blurred or partly saturated line it pulls the
    point off the peak and onto the energy centroid.

    `adaptive_floor` replaces the single global `min_signal` amplitude gate
    with a per-block one: `clamp(k * block_median_background, lo, hi)`, with
    the tuple read as `(k, block_px, lo, hi)`. A dim line in a dark region is
    then judged against that region's own background instead of the whole
    frame. On the warm debug recording (floor 20) k=1.2, block=64, lo=0.3x,
    hi=2.5x the floor raised good tracks 8 -> 9 and coverage 0.68 -> 0.85 with
    depth parity mean 0.9 mm; on the brighter exposure-3000 capture the same
    settings lost tracks, so it is not a uniform win and stays off by default.
    """

def available_sensors() -> list[str]:
    """The sensors this machine can be asked for right now, by the key the
    device list uses for each: "mock" always, "pop4" when a POP 4 is on USB,
    "pika" when a Pika's depth node is. Opening one that is not here raises
    OSError saying why."""

class MockDepthSensor:
    """The mock depth camera from hw_cpp.

    capture() returns an (N, 3) float32 array of x, y, z in millimetres in the
    camera frame (x right, y down, z forward); capture_frame() also returns the
    depth, infrared and colour images. The same seed gives the same frames.
    """

    def __init__(self, width: int = 640, height: int = 480, seed: int = 0) -> None: ...
    def capture(self, voxel_mm: float | None = None) -> npt.NDArray[np.float32]:
        """Captures a frame as an (N, 3) array, optionally thinned to one point per voxel."""
    def capture_frame(self, voxel_mm: float | None = None) -> Frame:
        """Captures a frame with its images; voxel_mm thins the points as capture() does."""
    @property
    def width(self) -> int: ...
    @property
    def height(self) -> int: ...
    @property
    def intrinsics(self) -> tuple[float, float, float, float]:
        """The pinhole the frames are projected through: fx, fy, cx, cy."""
    @property
    def frame_index(self) -> int:
        """Number of frames captured so far."""

def voxel_downsample(points: npt.ArrayLike, voxel_mm: float) -> npt.NDArray[np.float32]:
    """Thins an (N, 3) array to one point per cube of edge voxel_mm (their centroid)."""

class ThinnedCloud(TypedDict):
    points: npt.NDArray[np.float32]
    colors: npt.NDArray[np.uint8]
    normals: npt.NDArray[np.float32]

def simplify_cloud(
    points: npt.ArrayLike,
    colors: npt.ArrayLike,
    normals: npt.ArrayLike,
    voxel_mm: float,
) -> ThinnedCloud:
    """Thins a cloud to one point per cube of edge voxel_mm, keeping each
    point's colour and normal with it: "points" (N, 3) float32, "colors"
    (N, 3) uint8 and "normals" (N, 3) float32, one row of each per surviving
    point. A cube's centroid takes the average colour of the points inside it
    and their summed normal, renormalised."""

def typical_spacing(points: npt.ArrayLike) -> float:
    """Roughly how far apart neighbouring points are, in millimetres, judged
    from how many of them share a 10 mm cube. A caller choosing a voxel size
    to thin to, or a distance at which two points still count as joined, works
    from this rather than from a number that only suits one scan."""

class PlaneFit(TypedDict):
    normal: npt.NDArray[np.float32]
    """(3,) unit normal, facing the sensor."""
    origin: npt.NDArray[np.float32]
    """(3,) the inliers' centroid, on the plane."""
    axes: npt.NDArray[np.float32]
    """(2, 3) unit axes in the plane, along the inliers' longest spread first."""
    extent: npt.NDArray[np.float32]
    """(2, 2) the inliers' (low, high) along each axis, from the origin."""
    inliers: npt.NDArray[np.uint32]
    """Indices of the points on the plane: the largest connected piece of them."""
    claimed: npt.NDArray[np.uint32]
    """The indices the fit takes: the inliers and the noise beside them."""
    rms_mm: float

class CylinderFit(TypedDict):
    axis: npt.NDArray[np.float32]
    """(3,) unit axis, its largest component positive."""
    base: npt.NDArray[np.float32]
    """(3,) the point on the axis level with the lowest inlier."""
    radius_mm: float
    height_mm: float
    inliers: npt.NDArray[np.uint32]
    claimed: npt.NDArray[np.uint32]
    rms_mm: float

def fit_plane(
    points: npt.ArrayLike,
    normals: npt.ArrayLike,
    candidates: npt.ArrayLike | None = None,
    *,
    threshold_mm: float = 1.5,
    iterations: int = 2000,
    min_inliers: int = 200,
    seed: int = 0,
) -> PlaneFit | None:
    """Fits the plane with the most support to (N, 3) points and unit normals
    with RANSAC, among the candidates (indices; all points by default)."""

def fit_cylinder(
    points: npt.ArrayLike,
    normals: npt.ArrayLike,
    candidates: npt.ArrayLike | None = None,
    *,
    radius_mm: tuple[float, float] = (2.0, 1000.0),
    threshold_mm: float = 1.5,
    iterations: int = 2000,
    min_inliers: int = 200,
    seed: int = 0,
) -> CylinderFit | None:
    """Fits the convex cylinder with the most support, as fit_plane() does,
    with a radius in radius_mm."""
