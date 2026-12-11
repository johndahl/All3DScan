"""All3DScan main window, laid out like Revo Scan 6.

A ribbon of tools runs along the top. The left panel holds the camera
parameters and the live depth and colour feeds while scanning, and the models
and their properties once a scan is complete. The 3D viewport fills the
middle, with the scanning-distance gauge; the scanner, New scan / Pause /
Complete and the scan settings sit on the right.

Frames come from the sensor on a background QThread, one at a time, so the
window stays responsive. Once a scan is complete, the REA tools fit planes and
cylinders to its point cloud, on another background thread, and export them
to STEP (rea_engine.py):

    .venv/bin/python gui_python/app.py
    .venv/bin/python gui_python/app.py --smoke-test   # scan, complete, fit, export, exit
"""

import argparse
import json
import math
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path

# OpenBLAS spins one thread per core once numpy is imported, and in the
# live window those spins take time from the reconstruction worker
# (measured 2026-12-07: 36% of samples). Pinned to one thread here as well
# as in main.py, because app.py is runnable on its own; see main.py.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

# Bench diagnostics for the fullscreen flicker report, named so they read as
# what they are: ALL3DSCAN_FEED=0 stops the feed images being written, all
# else keeps going; ALL3DSCAN_MESSAGES=0 (in panels.py) does the reverse; and
# ALL3DSCAN_LIVERECON=0 stops live reconstruction jobs from being offered.
# Whichever one stops the flicker on the machine that shows it is the layer
# the fix belongs in. See the progress ledger.
_FEED_UPDATES = os.environ.get("ALL3DSCAN_FEED", "1") != "0"
_LIVE_RECON_JOBS = os.environ.get("ALL3DSCAN_LIVERECON", "1") != "0"

import numpy as np
from PyQt6.QtCore import (
    PYQT_VERSION_STR,
    QT_VERSION_STR,
    QObject,
    Qt,
    QThread,
    QTimer,
    QUrl,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import (
    QAction, QActionGroup, QDesktopServices, QIcon, QKeySequence, QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QStackedWidget,
    QToolBar,
)

import all3dscan_engine as engine
import graphics
import rea_engine as rea
import scanners
import theme
from common import (
    MARKER_SHEETS,
    APP_ICON,
    APP_ID,
    apply_theme,
    configure_opengl,
    current_theme,
    custom_colours,
    remember_custom_colours,
    remember_theme,
    theme_named,
    warn_if_platform_differs,
)
from settings_dialog import SettingsDialog
from theme_dialog import CustomThemeDialog
from panels import CameraPanel, ModelPanel, ScanModel, ScanPanel, ScanState, Viewport, tint
from pika_levels import pattern_level_delta
import pika_debug_log
from viewport3d import image_pixels
from widgets import RibbonGroup

#: The repository root, so a calibration kept beside the captures can be offered
#: to a live Pika without the user hunting for it.
_PROJECT_ROOT = Path(__file__).resolve().parents[1]

#: The calibration the live window falls back to when nothing else has been
#: chosen: the repo's validated per-camera line fit (one rigid fan per IR
#: camera), committed in `calibrations/`. It is the most validated calibration
#: in the repo, so it is the most relevant default; a calibration chosen by
#: hand or by an earlier connect always wins over it.
_DEFAULT_LIVE_CALIBRATION = (_PROJECT_ROOT / "calibrations"
                             / "pika_per_camera_bench10.json")


def for_display(cloud: tuple) -> tuple:
    """A cloud cut down to what the viewport draws, and made contiguous so
    that showing it copies nothing more."""
    step = max(math.ceil(len(cloud[0]) / Viewport.MAX_SHOWN_POINTS), 1)
    if step == 1:
        return cloud
    return tuple(np.ascontiguousarray(part[::step]) for part in cloud)


def describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


@dataclass(frozen=True, eq=False)
class PikaPreview:
    """One frame period of the Pika's depth camera, as the engine paired it:
    the two buffers the driver gave up in the order it gave them up, and what
    subtracting the first from the second came to.

    They are not called lit and unlit. `levels_differ` says only that the two
    are not the same, which is what the engine can establish from the buffers
    alone. The device can do better than that: it numbers each buffer and
    reports the exposure it used for it, and when that report arrives close
    enough to the buffer it names to be trusted, `slots` says which of the two
    the device called which. `slots_validated` is whether it said so for this
    period; when it did not, `metadata_error` says why.

    There are no points and no distances here, and that is not a simplification
    on the app's part: nothing decodes the laser lines these buffers are made
    from yet, so a Pika frame is the whole of what a Pika gives."""

    first: np.ndarray
    second: np.ndarray
    difference: np.ndarray
    gap_us: int  # how far apart the two buffers were stamped
    levels_differ: bool  # ...and whether they really differ in level
    dropped: int  # buffers the camera sent faster than we took them
    errored: int = 0  # buffers the driver said came through damaged
    missing: int = 0  # buffers the driver's numbering says are absent here
    pair_threshold_us: int = 0  # what the pairer is splitting on right now
    slots: tuple[int, int] | None = None  # the tag the device called each
    slots_validated: bool = False  # ...and that it said so for this period
    metadata_error: str = ""  # why it has not, when it has not
    metadata_window_us: int = 0  # how late a record may be and still count


class ScanWorker(QObject):
    """Owns the sensor on the thread it is moved to: captures frames, one per
    request, so that frames never pile up behind a busy window; opens and
    closes the POP 4; and runs its controls between captures, so the window
    never waits on the scanner. Its slots let nothing escape: catching
    BaseException, because a Rust panic arrives as PanicException, which is
    not an Exception, and anything raised in a slot ends the app.

    The Pika is a different animal and is handled as one. It has no laser
    decoder, so it is opened for preview only: `capture()` gives the two halves
    of a frame period rather than a decoded frame, and its illumination controls
    change what the camera is shown — they do not make a scan possible."""

    frame_ready = pyqtSignal(object, float)  # engine.Frame, seconds taken
    pika_frame_ready = pyqtSignal(object)  # PikaPreview: both halves of a period
    frame_missed = pyqtSignal(str)  # no frame came in time: why
    failed = pyqtSignal(str)
    sensor_changed = pyqtSignal(dict)  # what the sensor now in use is and how it is set
    sensor_lost = pyqtSignal(str)  # the POP 4 went away mid-session; why
    open_failed = pyqtSignal(str)
    control_done = pyqtSignal(str, str)  # the control, and why it failed or ""
    exposure_tuned = pyqtSignal(dict)  # what each exposure saw, and the one kept

    # Frames that must pass between one exposure write and the next.
    # Measured on a POP 4 (2026-10-28): two writes back to back left the
    # scanner on the bus but sent no frames at all afterwards, where the same
    # two with six frames between them were harmless.
    EXPOSURE_GAP_FRAMES = 6

    def __init__(self, sensor, open_pop4, open_pika=None) -> None:
        """sensor is what to scan with until a real scanner is opened, and None
        when there is nothing: the window waits for the scanner rather than
        offering a scan of made-up depth. open_pop4() opens a POP 4 to scan
        with; open_pika() opens a Pika to look through, which is not the same
        thing and is never used for scanning. The Pika's colour camera is not
        opened here at all: the window grabs one frame from it at the start of
        each debug-log session and lets the node go in between, because a
        continuously running colour capture was measured (2026-12-09) to make
        the projected laser lines flicker."""
        super().__init__()
        self._mock = self._sensor = sensor
        self._open_pop4 = open_pop4
        self._open_pika = open_pika
        self._pika = False  # the Pika is the sensor in use, for preview only
        self._pika_preset = "off"  # the illumination last asked for
        # The unit reports no exposure back, so the app keeps its own account of
        # what it asked for. None means nothing has been asked: the device holds
        # its own default until something does.
        self._pika_exposure: int | None = None
        self._since_exposure = 0  # frames since the last exposure write
        # The Pika stream has its own consuming thread (start_pika_stream):
        # the sensor is read at the rate it delivers, while illumination and
        # exposure writes arrive from the GUI thread. One lock, because two
        # threads inside one V4L2 capture is a race, not a speed-up.
        self._sensor_lock = threading.RLock()
        self._pika_stream_stop: threading.Event | None = None
        self._pika_stream_thread: threading.Thread | None = None

    @pyqtSlot()
    def capture(self) -> None:
        if self._sensor is None:
            self.failed.emit("there is no scanner to capture from")
            return
        if self._pika:
            self._capture_pika()
            return
        start = time.perf_counter()
        try:
            frame = self._sensor.capture_frame()
        except BaseException as exc:
            if self._gone():
                self._lost(describe(exc))
            else:
                self.failed.emit(describe(exc))
            return
        if frame is None:  # the POP 4 sent nothing in time
            if self._gone():
                self._lost(self._sensor.last_error or "the scanner disconnected")
            else:
                self.frame_missed.emit(self._sensor.last_error or "no frame came")
        else:
            self._since_exposure += 1
            self.frame_ready.emit(frame, time.perf_counter() - start)

    def _take_pika_period(self, owned: bool = False) -> tuple:
        """One frame period of the Pika's depth camera: its two buffers in the
        order the driver gave them up, and the second minus the first. Nothing
        here is decoded into points or millimetres, because nothing decodes the
        laser lines yet — which is why this is a preview and not a scan.

        Returns ("period", preview), ("miss", None) when the sensor gave
        nothing in time, or ("error", exception): what each of those means is
        the caller's choice of signal, because the request-driven path reports
        a miss as a missed frame while the stream path treats one as "try
        again" — the stream is live, a request is not."""
        if (not owned and self._pika_stream_thread is not None
                and self._pika_stream_thread.is_alive()):
            return ("error", RuntimeError(
                "the stream thread owns the sensor while it runs"))
        try:
            with self._sensor_lock:
                first = self._sensor.capture()
        except BaseException as exc:
            return ("error", exc)
        if first is None:
            return ("miss", None)
        try:
            # capture() hands over the period's first buffer; its second and
            # their difference are read off the sensor, which keeps them for the
            # newest period it paired.
            preview = PikaPreview(first=first,
                                  second=self._sensor.second(),
                                  difference=self._sensor.difference(),
                                  gap_us=self._sensor.gap_us,
                                  levels_differ=self._sensor.levels_alternate,
                                  dropped=self._sensor.dropped_buffers,
                                  errored=self._sensor.errored_buffers,
                                  missing=self._sensor.missing_buffers,
                                  pair_threshold_us=self._sensor.pair_threshold_us,
                                  slots=self._sensor.exposure_slots,
                                  slots_validated=self._sensor.exposure_slots_validated,
                                  metadata_error=self._sensor.metadata_error,
                                  metadata_window_us=self._sensor.metadata_window_us)
        except BaseException as exc:  # an engine that cannot say what it paired
            return ("error", exc)
        return ("period", preview)

    def _capture_pika(self) -> None:
        """The request-driven way to ask for one period: what a test or a
        reconnect asks for when no stream is running."""
        kind, value = self._take_pika_period()
        if kind == "error":
            if self._gone():
                self._lost(describe(value))
            else:
                self.failed.emit(describe(value))
        elif kind == "miss":
            if self._gone():
                self._lost(self._sensor.last_error or "the scanner disconnected")
            else:
                self.frame_missed.emit(self._sensor.last_error or "no frame came")
        else:
            self.pika_frame_ready.emit(value)

    @pyqtSlot()
    def start_pika_stream(self) -> None:
        """Consumes the Pika's stream at the rate the sensor delivers it.

        The window used to ask for one period every 1/PREVIEW_FPS seconds and
        let the driver drop the rest, so the live reconstruction worked from a
        window of periods spread over 1.6 s of history at a 10 Hz preview. This
        loop reads every paired period and hands each to the window; the window
        throttles what it *shows* to the preview rate and keeps all of them for
        the reconstruction, which is what makes its cloud fresh instead of old.
        Idempotent: asking again while it runs changes nothing."""
        if not self._pika or self._sensor is self._mock or self._sensor is None:
            return
        if (self._pika_stream_thread is not None
                and self._pika_stream_thread.is_alive()):
            return
        stop = threading.Event()
        self._pika_stream_stop = stop
        self._pika_stream_thread = threading.Thread(
            target=self._pika_stream_loop, args=(stop,),
            name="pika-stream", daemon=True)
        self._pika_stream_thread.start()

    @pyqtSlot()
    def stop_pika_stream(self) -> None:
        """Asks the consuming thread to finish the period it is in and leave.
        The sensor is only closed by close(), after the thread has gone."""
        if self._pika_stream_stop is not None:
            self._pika_stream_stop.set()

    def _pika_stream_loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            if self._sensor is None or self._sensor is self._mock or not self._pika:
                return
            kind, value = self._take_pika_period(owned=True)
            if kind == "error":
                if self._gone():
                    self._lost(describe(value))
                else:
                    self.failed.emit(describe(value))
                return
            if kind == "miss":
                # Nothing came in time. The stream is live, so this is not a
                # failure: try again, and only call it lost if the unit went.
                if self._gone():
                    self._lost(self._sensor.last_error or "the scanner disconnected")
                    return
                continue
            if stop.is_set():
                # Asked to leave while the period was being taken: the worker
                # may be gone by the time this buffer is in hand, and an emit
                # into a deleted object is a crash, not a frame.
                return
            try:
                self.pika_frame_ready.emit(value)
            except RuntimeError:
                # The worker has gone between the check and the emit: nothing
                # is left to receive the stream, so this is not an error.
                return

    def _gone(self) -> bool:
        """Whether the scanner in use has unplugged or re-enumerated."""
        try:
            return self._sensor is not self._mock and not self._sensor.connected
        except BaseException:
            return True

    def _lost(self, reason: str) -> None:
        self.close()  # back to the mock, so the window keeps working
        self.sensor_lost.emit(reason)

    @pyqtSlot()
    def open_pop4(self) -> None:
        try:
            pop4 = self._open_pop4()
            settings = self._settings(pop4)
        except BaseException as exc:
            self.open_failed.emit(describe(exc))
            return
        self.close()
        self._sensor = pop4
        self._since_exposure = 0
        self.sensor_changed.emit(settings)

    @pyqtSlot()
    def open_pika(self) -> None:
        """Opens a Pika's depth camera. Preview only: the engine has no laser
        decoder for its frames, so this is the app looking through the scanner,
        and the window says as much."""
        if self._open_pika is None:
            self.open_failed.emit("this build cannot open a Pika")
            return
        try:
            pika = self._open_pika()
        except BaseException as exc:
            self.open_failed.emit(describe(exc))
            return
        try:
            # What the last program left shining. The engine puts the emitters
            # out when a sensor it lit goes away, but a scanner left lit by
            # something that died inside has never been read by this one, and
            # `lit` has nothing to answer with until it is probed.
            pika.probe_illumination()
            settings = self._pika_settings(pika)
        except BaseException as exc:
            pika.close()
            self.open_failed.emit(describe(exc))
            return
        self.close()
        self._sensor = pika
        self._pika = True
        self._pika_preset = "off"  # a fresh unit has been put out, not lit
        self._pika_exposure = None
        self.sensor_changed.emit(settings)

    @pyqtSlot()
    def use_mock(self) -> None:
        if self._mock is None:
            return
        self.close()
        self._sensor = self._mock
        self.sensor_changed.emit({"kind": "mock",
                                  "intrinsics": self._mock.intrinsics})

    @pyqtSlot(str, tuple)
    def control(self, name: str, args: tuple) -> None:
        """Calls the scanner in use's method `name` with args, if a real
        scanner is in use. For the Pika these are the illumination ones, and
        they are preview controls: what they change is what the depth camera is
        shown, not what a scan would do."""
        if self._sensor is self._mock:
            return
        try:
            if name == "set_exposure" and not self._pika:
                self._write_exposure(*args)
            else:
                # The stream thread may be inside capture() on the same sensor.
                with self._sensor_lock:
                    getattr(self._sensor, name)(*args)
        except BaseException as exc:
            self.control_done.emit(name, describe(exc))
            return
        if name in ("illuminate", "dark"):
            self._pika_preset = "off" if name == "dark" else str(args[0])
        if name == "set_exposure" and self._pika:
            self._pika_exposure = int(args[0])
        self.control_done.emit(name, "")
        if self._pika:
            # The unit's own answer is the only account of what its emitters
            # are doing. A write the firmware refused looks exactly like a
            # write it took from here, so the read-back follows every one.
            with self._sensor_lock:
                settings = self._pika_settings(self._sensor)
            self.sensor_changed.emit(settings)

    def _write_exposure(self, microseconds: int) -> None:
        """Sets the exposure, after letting enough frames pass since the last
        time it changed. Two writes in a row stop the scanner sending
        anything, and it does not report the fault: the frames simply stop."""
        while self._since_exposure < self.EXPOSURE_GAP_FRAMES:
            if self._sensor.capture_frame(timeout_ms=3000) is None and self._gone():
                return
            self._since_exposure += 1
        self._sensor.set_exposure(microseconds)
        self._since_exposure = 0

    # How the working distance is narrowed onto the object once the exposure
    # is settled. The decoder searches the range it is given, and a narrower
    # search finds more: measured on a POP 4 (2026-10-28), the same scene gave
    # 4,161 points a frame over 250-500 mm, 5,172 over 270-400 and 5,336 over
    # 290-370, with the wide range repeated afterwards to rule out drift. So
    # the band the object occupies is found and kept, with room around it.
    RANGE_BAND = (2.0, 98.0)  # the depth percentiles the object is taken to fill
    RANGE_MARGIN = 0.25  # of the band's width, left on each side
    RANGE_LEAST_MM = 60.0  # ...but never a slab thinner than this
    # Exposures tried, in microseconds, within the range the backend takes.
    EXPOSURES = (1000, 2000, 3500, 5000, 6000)
    SETTLE_FRAMES = 4  # the sensor takes a few frames to follow a change
    MEASURE_FRAMES = 8  # per-frame yield is noisy, so judge on several

    @pyqtSlot(tuple)
    def tune_exposure(self, whole_range: tuple) -> None:
        """Tries each exposure and keeps the one that sees most of the
        object. Measured on a real POP 4: the points in a frame varied three
        to one across this range, so the default is often far from the best.
        Runs here, between captures, because it needs the scanner to itself."""
        if self._sensor is self._mock:
            return
        was = self._sensor.exposure_us
        tried: list[tuple[int, int]] = []
        trouble = ""
        for microseconds in self.EXPOSURES:
            # The scanner refuses a settings write for a while after it has
            # re-enumerated, which connecting makes it do. Skip that step
            # rather than lose the sweep: the rest still say which is best.
            try:
                self._write_exposure(microseconds)
                for _ in range(self.SETTLE_FRAMES):
                    self._sensor.capture_frame(timeout_ms=3000)
                    self._since_exposure += 1
                seen = []
                for _ in range(self.MEASURE_FRAMES):
                    frame = self._sensor.capture_frame(timeout_ms=3000)
                    self._since_exposure += 1
                    if frame is not None:
                        seen.append(len(frame.points))
            except BaseException as exc:
                trouble = describe(exc)
                if self._gone():
                    break
                continue
            if seen:
                tried.append((microseconds, int(np.median(seen))))
        if not tried:
            self.exposure_tuned.emit({"error": trouble or "no frames came", "tried": []})
            return
        best = max(tried, key=lambda t: t[1])[0]
        try:
            self._write_exposure(best)
        except BaseException as exc:
            self.exposure_tuned.emit({"error": describe(exc), "tried": tried})
            return
        self.exposure_tuned.emit({"exposure_us": best, "tried": tried, "trouble": trouble,
                                  "range_mm": self._narrow_range(whole_range)})

    def _narrow_range(self, whole: tuple[float, float]) -> tuple[float, float] | None:
        """Narrows the depth search onto the band the object fills.

        The decoder is told where to look, and looking over a narrower band
        finds more of the surface. That is a trade, not a free gain: whatever
        falls outside the band is lost. So the band is taken from where the
        points actually are, given room on each side, and only written when
        it is really narrower than the preset's. An object standing at one
        distance gets a tighter search; a scene spread over the whole working
        distance is left alone. None when nothing was changed."""
        near, far = whole
        seen = []
        try:
            for _ in range(self.MEASURE_FRAMES):
                frame = self._sensor.capture_frame(timeout_ms=3000)
                self._since_exposure += 1
                if frame is not None and len(frame.points):
                    seen.append(np.asarray(frame.points)[:, 2])
        except BaseException:
            return None
        if not seen:
            return None
        depths = np.concatenate(seen)
        low, high = np.percentile(depths, self.RANGE_BAND)
        room = max((high - low) * self.RANGE_MARGIN, (self.RANGE_LEAST_MM - (high - low)) / 2)
        low, high = max(near, low - room), min(far, high + room)
        if not high - low >= self.RANGE_LEAST_MM / 2:
            return None  # too thin a slab to scan in
        if high - low >= (far - near) * 0.95:
            return None  # the points fill the whole range; nothing to narrow
        try:
            self._sensor.set_depth_range(float(low), float(high))
        except BaseException:
            return None
        return float(low), float(high)

    def close(self) -> None:
        """Lets the scanner in use go, if it is a real one. Also called on the
        GUI thread once this one has stopped. Closing a Pika puts its projector
        out on the way out, which is the point of the hardware issue: a gate
        left lit stays lit, and the next program to have the unit would find
        it shining."""
        self.stop_pika_stream()
        if self._sensor is not self._mock:
            try:
                self._sensor.close()
            except BaseException as exc:
                print(f"closing the scanner failed: {describe(exc)}",
                      file=sys.stderr, flush=True)
            self._sensor = self._mock
        self._pika = False

    @staticmethod
    def _settings(pop4) -> dict:
        lights = {name: (pop4.light_on(name), pop4.light_level(name))
                  for name in ("projector", "fill light")}
        return {"kind": "pop4", "serial": pop4.serial, "backend": pop4.backend,
                "mode": pop4.scan_mode, "exposure_us": pop4.exposure_us,
                "lights": lights, "intrinsics": pop4.intrinsics,
                # Where the colour camera is, for drawing the scan over it.
                "color_calibration": getattr(pop4, "color_calibration", None)}

    def _pika_settings(self, pika) -> dict:
        """What the Pika is, and what its emitters are doing as it answered.

        `exposure` is None until the app has asked for one: the unit gives no
        exposure back, so the only honest account of it is what was written.
        Nothing here is a scan setting — there is no scan to take with this
        scanner yet, and the window says so rather than leaving it to be
        inferred."""
        read_back = [tuple(entry) for entry in pika.illumination]
        return {"kind": "pika", "backend": pika.backend,
                "presets": list(engine.pika_illumination_presets()),
                "preset": self._pika_preset,
                "exposure": self._pika_exposure,
                "lit": pika.lit,
                "lit_gates": list(pika.lit_gates),
                "illumination": read_back,
                # Whether the unit has been read at all: an unread property is
                # not a property that reads as nothing.
                "read_back": bool(read_back),
                "refusals": [tuple(entry) for entry in pika.illumination_refusals],
                "unrestored": [tuple(entry)
                               for entry in pika.unrestored_illumination],
                "fps": pika.fps, "width": pika.width, "height": pika.height,
                # The newest frame period, which is what says whether the
                # difference feed is a pattern or the two buffers cancelling
                # out — and whether anything at all arrived between them.
                "captured": pika.frame_index > 0,
                "levels_differ": pika.levels_alternate,
                "gap_us": pika.gap_us, "dropped_buffers": pika.dropped_buffers,
                "errored_buffers": pika.errored_buffers,
                "sequence_gaps": pika.sequence_gaps,
                "missing_buffers": pika.missing_buffers,
                "pair_threshold_us": pika.pair_threshold_us,
                # The device's own account of which buffer is which exposure.
                # Nothing is claimed about it here: the window says so only when
                # the engine matched both buffers of the period to their records,
                # and metadata_error is why it has not managed that.
                "slots": pika.exposure_slots,
                "slots_validated": pika.exposure_slots_validated,
                "metadata_error": pika.metadata_error,
                "metadata_window_us": pika.metadata_window_us}


@dataclass(frozen=True, eq=False)
class FitJob:
    """One fit for the REA worker: a plane or a cylinder, fitted to the free
    points of a model's cloud as they were when it was asked for."""

    kind: str  # "plane" or "cylinder"
    model: ScanModel
    candidates: np.ndarray
    tolerance_mm: float
    seed: int

    def run(self):
        fit = rea.fit_plane if self.kind == "plane" else rea.fit_cylinder
        session = self.model.session
        return fit(session.points, session.normals, self.candidates,
                   tolerance_mm=self.tolerance_mm, seed=self.seed)


class ReaWorker(QObject):
    """Runs fits on the thread it is moved to. The engine releases the GIL
    while it fits, so the window keeps responding."""

    fitted = pyqtSignal(object, object, float)  # FitJob, the primitive or None, seconds
    failed = pyqtSignal(object, str)  # FitJob, what went wrong

    @pyqtSlot(object)
    def fit(self, job: FitJob) -> None:
        start = time.perf_counter()
        try:
            found = job.run()
        except BaseException as exc:  # as in ScanWorker.capture()
            self.failed.emit(job, f"{type(exc).__name__}: {exc}")
            return
        self.fitted.emit(job, found, time.perf_counter() - start)


@dataclass(frozen=True, eq=False)
class SimplifyJob:
    """One thinning for the cloud worker: a model's cloud as it was when the
    thinning was asked for, and the cube edge to thin it to."""

    model: ScanModel
    voxel_mm: float

    def run(self):
        return engine.simplify_cloud(self.model.points, self.model.colors,
                                     self.model.normals, self.voxel_mm)


class SimplifyWorker(QObject):
    """Thins a cloud on the thread it is moved to.

    Thinning is not quick: a completed scan is several million points, and
    sorting them into cubes is what meshing and the fusion already pay to
    hold a model together. The engine releases the GIL while it works, so the
    window keeps responding and the points stay where they are until the
    answer comes back."""

    # The job, and the thinned cloud's points, colours and normals, and how
    # long it took.
    thinned = pyqtSignal(object, object, object, object, float)
    failed = pyqtSignal(object, str)  # SimplifyJob, what went wrong

    @pyqtSlot(object)
    def simplify(self, job: SimplifyJob) -> None:
        start = time.perf_counter()
        try:
            found = job.run()
        except BaseException as exc:  # as in ScanWorker.capture()
            self.failed.emit(job, f"{type(exc).__name__}: {exc}")
            return
        self.thinned.emit(job, found["points"], found["colors"], found["normals"],
                          time.perf_counter() - start)


#: The tracer the live view runs. "curves" since 2026-12-03, on the bench
#: operator's explicit instruction: the band tracer was seen failing on
#: curved surfaces and the curve tracer was seen better, and the operator
#: wants to test it on real objects before the formal tracer decision
#: (plan step 5: a known *shape*, measured) is closed. That decision is
#: still open — this is a live-view experiment under a named owner, not a
#: qualified default. `--pika-tracer lines` puts the view back on the old
#: tracer to A/B point for point; the engine runs either at about the
#: same cost.
LIVE_TRACER = "curves"


class LiveReconstructWorker(QObject):
    """Reconstructs a live stream of Pika periods on the thread it is moved to.

    Tracing the lines and putting them through a calibration is the same work
    the offline preview does, and it is not quick enough to run on the GUI
    thread while frames are arriving: it would stall the feeds. So the window
    hands a snapshot of the periods it has paired to this worker and keeps
    showing frames while it works. The reconstruction itself runs whole in
    the engine, detached from the interpreter (all3dscan_engine.
    pika_reconstruct), so unlike the numpy path it replaces the capture
    thread is not queued behind it; still one job at a time, because a
    second job would only wait behind the first anyway."""

    def __init__(self) -> None:
        super().__init__()
        # The temporal gate that holds live stereo lines to their recent
        # depths. Built lazily in reconstruct_stereo (pika_preview is
        # imported on use, like the rest of that module), so it starts as
        # None; its state spans the session's jobs and the window resets it
        # when a live session starts. Touched only from this worker's thread.
        self._temporal_gate = None
        # The session's auto stereo floor (pika_floor) and the scene p99 it
        # was picked at. None until the first auto job resolves one; cleared
        # with the temporal gate when a live session starts. Touched only
        # from this worker's thread.
        self._auto_floor = None
        self._auto_p99 = 0.0

    # The token the job was sent with, the preview dict, and how long it took.
    reconstructed = pyqtSignal(object, object, float)
    failed = pyqtSignal(object, str)  # the token, and what went wrong

    @pyqtSlot(object, object, object, object, object, object)
    def reconstruct(self, token, periods, calibration_path, illumination,
                    distance_mm, camera_bits=None) -> None:
        start = time.perf_counter()
        try:
            # Imported here, not at the top of the file: the offline analysis
            # tools are what reconstruct runs on, and the window must start and
            # stay usable without them. An ImportError is reported like any
            # other failure rather than crashing the worker thread.
            import pika_preview

            # `camera_bits` is the window's per-camera routing request: the
            # phase runs once per bit, each run the whole scene for one IR
            # camera, and the left camera's (bit 0) reconstruction is kept so
            # the cloud stays one consistent view instead of alternating.
            # The merged difference carries both cameras' line sets in one
            # scene, which is what a moving scanner's parallax splits into
            # tracks no single calibration line fits (the strafe refusal);
            # one camera at a time, each camera's lines are the seven the
            # calibration was fitted on. A batch that cannot be routed by
            # camera arrives with camera_bits None and runs merged, as
            # before. Each run is a whole phase crossing on its own (the
            # pipeline stays straight - CLAUDE.md): Python assembles
            # arguments, Rust does the difference to points.
            bits = list(camera_bits) if camera_bits else [None]
            previews = {}
            for bit in bits:
                previews[bit] = pika_preview.preview_for_periods(
                    periods, calibration_path, illumination=illumination,
                    distance_mm=distance_mm, label="live", tracer=LIVE_TRACER,
                    camera_bit=bit)

            def _traced(preview):
                cloud = preview.get("cloud")
                return len(cloud[0]) if cloud else 0

            # Keep the left camera (bit 0) when it traced the scene, rather
            # than whichever camera happened to trace more points: the two
            # cameras see the same scene from slightly different angles, and
            # picking the richer cloud per job alternates between them, which
            # reads as the whole cloud leaning left and then right. Bit 0 is
            # also the camera the video panes pin to the top pane, so the cloud
            # and the feeds agree. A bit that traced nothing falls back to the
            # richer cloud, so the camera that did see the scene still shows.
            best = previews[0] if (0 in previews and _traced(previews[0])) else None
            if best is None:
                for bit in bits:
                    candidate = previews[bit]
                    if _traced(candidate) and (best is None
                                               or _traced(candidate) > _traced(best)):
                        best = candidate
            preview = best if best is not None else previews[bits[0]]
        except BaseException as exc:  # as in ScanWorker.capture()
            self.failed.emit(token, describe(exc))
            return
        self.reconstructed.emit(token, preview, time.perf_counter() - start)

    @pyqtSlot(object, object, object, object)
    def reconstruct_stereo(self, token, periods, min_signal,
                           track_dedup_px=None) -> None:
        """One live line-stereo job: the periods' two exposure-slot views,
        averaged and matched across the rig baseline.

        Stereo needs no fan calibration - the rig is embedded in the engine
        (`PikaStereo::from_resource`) - and no per-camera routing: the pairs
        arrive slot-ordered (the window refuses a period it cannot slot-
        order), so each side of every period is already one IR camera's
        view. `min_signal` is the operator's floor knob, read once at emit
        time: weak-return scenes (painted metal, dark targets) trace
        nothing at 60 and need it lower (measured 2026-12-08). None means
        Auto - the scene picks its own floor (`pika_floor`); the choice is
        a property of the scene and the scene holds for a session, so it
        is cached here and the ladder re-run only when p99 drifts
        (pika_floor.P99_DRIFT): the first job pays for it, the rest ride
        on it. Same two
        signals as the fan job, so the window's answer path is shared. The
        session's `StereoTemporalGate` (built on first use) is applied inside,
        so a line whose depth jumps while its column holds is withheld from the
        cloud; the window resets it when a live session starts."""
        start = time.perf_counter()
        try:
            # Imported here, not at the top of the file, as in reconstruct().
            import pika_preview

            if self._temporal_gate is None:
                self._temporal_gate = pika_preview.StereoTemporalGate()
            # Auto floor: resolve the cached scene choice before the job, so
            # a stable scene costs no ladder at all. The cache is fed from
            # the floor the preview reports back - the floor the job actually
            # ran with.
            auto_p99 = None
            if min_signal is None and periods:
                import pika_floor
                _view_a, _view_b, counts = pika_preview.average_periods(periods)
                if counts:
                    auto_p99 = pika_floor.scene_p99(_view_a, _view_b)
                    if (self._auto_floor is not None
                            and abs(auto_p99 - self._auto_p99)
                            <= pika_floor.P99_DRIFT):
                        min_signal = self._auto_floor
            preview = pika_preview.preview_for_stereo_periods(
                periods, min_signal=min_signal,
                temporal_gate=self._temporal_gate,
                track_dedup_px=track_dedup_px)
            if auto_p99 is not None:
                used = (preview.get("result") or {}).get("stereo_floor")
                if used is not None:
                    self._auto_floor = float(used)
                    self._auto_p99 = auto_p99
        except BaseException as exc:  # as in ScanWorker.capture()
            self.failed.emit(token, describe(exc))
            return
        self.reconstructed.emit(token, preview, time.perf_counter() - start)

    @pyqtSlot()
    def reset_temporal(self) -> None:
        """Forget the temporal gate's tracked lines and this session's auto
        floor choice, so a new live session starts with no depth history and
        re-picks the floor for its own scene. Queued onto this worker's
        thread like the jobs, so it never races a job in flight."""
        if self._temporal_gate is not None:
            self._temporal_gate.reset()
        self._auto_floor = None
        self._auto_p99 = 0.0


class FusionWorker(QObject):
    """Builds one cloud out of a scan's frames, on the thread it is moved to.

    Fusing a frame costs far more than capturing one, so the window offers it
    whichever frame is current when this is free and drops the rest: the live
    view keeps its frame rate and the model fills in as fast as the machine
    allows, which is how a scanner tracks."""

    # The model, a thinned copy of it to draw, and how the frame sat. The
    # first two are None for a frame that would not align: the window waits
    # on this either way before offering another, so it is always sent.
    model_ready = pyqtSignal(object, object, dict)
    surface_ready = pyqtSignal(object, object)  # the surface, and the model it belongs to
    failed = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self._fusion = None

    @pyqtSlot(float)
    def start(self, voxel_mm: float) -> None:
        try:
            self._fusion = engine.Fusion(voxel_mm=voxel_mm)
        except BaseException as exc:
            self._fusion = None
            self.failed.emit(describe(exc))

    @pyqtSlot()
    def stop(self) -> None:
        self._fusion = None

    @pyqtSlot(object, tuple, float)
    @pyqtSlot(object, int, float)
    def build_cloud_surface(self, model, detail: int, trim: float) -> None:
        """Fits one surface through a cloud that has no depth views.

        A scan taken here keeps its views and build_surface() uses them,
        which is better: it knows where the scanner looked and saw nothing,
        so a hole stays a hole. A cloud opened from a file has no such
        record, only points."""
        try:
            built = engine.cloud_surface(model.points, model.normals,
                                         detail=detail, trim=trim)
        except BaseException as exc:
            self.failed.emit(describe(exc))
            self.surface_ready.emit(None, model)
            return
        triangles = built["triangles"]
        self.surface_ready.emit(
            (built["vertices"], built["normals"].reshape(-1, 3), triangles)
            if len(triangles) else None, model)

    def build_surface(self, model, intrinsics: tuple, voxel_mm: float) -> None:
        """Melts the scan's depth views into one closed surface."""
        if self._fusion is None or not intrinsics or not intrinsics[0]:
            self.surface_ready.emit(None, model)
            return
        try:
            surface = self._fusion.surface(intrinsics, voxel_mm=voxel_mm,
                                           smoothing=4 if model is None else 8)
        except BaseException as exc:
            self.failed.emit(describe(exc))
            self.surface_ready.emit(None, model)
            return
        self.surface_ready.emit(surface if len(surface[2]) else None, model)

    @pyqtSlot(object, object, object, object)
    def add(self, points, colors, normals, depth_mm) -> None:
        if self._fusion is None:
            return
        try:
            fit = self._fusion.add(points, colors, normals, depth_mm=depth_mm)
            cloud = self._fusion.cloud() if fit["merged"] else None
        except BaseException as exc:
            self.failed.emit(describe(exc))
            return
        # Thinned here rather than on the GUI thread: a model of several
        # million points costs about 100 ms to cut down, and the window would
        # stop for it. Arrays themselves pass by reference.
        display = for_display(cloud) if cloud is not None else None
        self.model_ready.emit(cloud, display, fit)


class MainWindow(QMainWindow):
    frame_requested = pyqtSignal()
    fuse_requested = pyqtSignal(object, object, object, object)  # points, colours, normals, depth
    # The model may be None: a live surface mid-scan belongs to no
    # finished scan.
    surface_requested = pyqtSignal(object, tuple, float)  # the model, intrinsics, voxel
    cloud_surface_requested = pyqtSignal(object, int, float)  # the model, detail, trim
    fusion_start_requested = pyqtSignal(float)  # the model's voxel, in mm
    fusion_stop_requested = pyqtSignal()
    tune_exposure_requested = pyqtSignal(tuple)  # the preset's working distance
    pop4_requested = pyqtSignal()
    pika_requested = pyqtSignal()
    mock_requested = pyqtSignal()
    control_requested = pyqtSignal(str, tuple)  # a scanner method and its arguments
    fit_requested = pyqtSignal(object)  # FitJob
    simplify_requested = pyqtSignal(object)  # SimplifyJob
    live_reconstruct_requested = pyqtSignal(
        object, object, object, object, object, object)  # token, periods, calibration, illumination, distance, camera_bits
    live_stereo_requested = pyqtSignal(
        object, object, object,
        object)  # token, periods (slot0, slot1 pairs), signal floor (None = auto), trace-dedup px
    #: Clears the live worker's temporal gate when a new live session starts,
    #: so depth history from a previous session cannot carry over.
    live_reset_temporal = pyqtSignal()
    #: A level difference (in camera counts) big enough to say which of a Pika
    #: period's two buffers is the darker one. Below this, the app keeps the
    #: order it last had rather than letting sensor noise swap the panes.
    PIKA_LEVEL_MARGIN = 0.25
    #: Levels above the background that count as a projected line when reading
    #: the lit/ambient decision off the difference's bright tail. Thin lines on a
    #: dark target move the mean by hundredths of a level, so the mean cannot
    #: separate the halves; the line pixels themselves, well above the floor, can.
    PIKA_PATTERN_FLOOR = 8.0
    #: Pixels sampled when judging that difference. The engine uses the same
    #: stride for its buffer-level statistics, so the preview is looking at the
    #: same kind of evidence the pairing already trusts.
    PIKA_LEVEL_SAMPLE_STEP = 97
    #: Periods in a row whose level evidence must disagree with the established
    #: alternation before the preview follows that new phase. A hand can make
    #: one period's difference look reversed without changing the stream.
    PIKA_PHASE_REASSERT_FRAMES = 3

    #: Device-labelled periods that have to agree on which exposure slot is the
    #: dimmer half before the preview calls it that. One period's difference is
    #: the scene moving; a run of them agreeing is the projector's doing.
    PIKA_SLOT_VOTE_MIN = 5

    #: The tags the device stamps on its buffers name its two 3D cameras, not
    #: two exposures: BENCH-08's steady covers blacked one stream each (the
    #: left window's lens - 3084 - and the right's - 3340, seen from behind
    #: the scanner, the bench convention. The mapping to the manual's names is
    #: recorded: tag 3084 is the store's IR_L, tag 3340 the IR_R - the store
    #: names cameras from the scanner's own point of view, so IR_L is the
    #: scanner's left window and the right-hand window when facing the device
    #: (fit evidence, `resources/pika_stereo_store.json`, progress.md
    #: 2026-12-05). When a labelled
    #: period carries exactly this pair, the panes are the two cameras: left
    #: window on top, right window below, whatever arrives in which order.
    PIKA_WINDOW_SLOTS = (3084, 3340)  # left window, right window

    #: How far back that agreement is measured over. Long enough that a hand in
    #: front of the unit cannot flip the panes; short enough that when the light
    #: genuinely moves to the other half of the period, the preview follows it
    #: inside a fifth of a second instead of having to outvote everything it has
    #: seen since the unit was opened.
    PIKA_SLOT_VOTE_WINDOW = 30

    #: Periods kept for one live reconstruction. More periods trace more of
    #: the lines, but the job, though it runs off the interpreter, is still
    #: the slowest thing in the loop — so the window is kept bounded and the
    #: next reconstruction waits for this one.
    LIVE_PERIOD_WINDOW = 16
    #: Periods that must be paired before the first reconstruction is worth
    #: starting: fewer than this rarely traces every line the calibration needs.
    LIVE_RECON_MIN_PERIODS = 4
    #: Seconds between reconstructions. The phase now runs in the engine off
    #: the GIL (~0.33 s for a full window on this machine, measured after the
    #: 2026-12-07 engine pass), so this is no longer the cost of a numpy trace
    #: holding the interpreter — it is a floor that leaves the GUI thread time
    #: to draw each result and the feeds time to paint. It was 0.8 s when the
    #: trace itself was ~0.5 s of Python holding the GIL; that reason is gone,
    #: so the floor came down twice: 0.8 → 0.4 → 0.25, each step after a
    #: measured cut in the job it follows.
    # The gap between jobs used to be a quarter second because the window of
    # periods a job saw was 1.6 s of history at a 10 Hz preview, so back-to-back
    # jobs re-ran on the same periods. With the stream thread feeding every
    # period, 16 periods are ~0.27 s of history at 60 fps and the gap only has
    # to cover the GUI's breath, not the data's.
    LIVE_RECON_GAP_S = 0.05

    #: The stereo floor `--pika` starts live line-stereo at. 0 means Auto:
    #: the scene picks its own floor (`gui_python/pika_floor.py`) - measured
    #: 2026-12-09, a constant is wrong on every scene tested (the dark-box
    #: bench wants 30, brighter scenes ~50, and no statistic predicts which).
    #: The spin accepts 0-255 for anyone who wants to pin one.
    AUTOSTART_PIKA_FLOOR = 0

    TARGET_FPS = 30
    # Between scans the cameras stay live, so the scanner can be aimed and
    # the distance gauge read before a scan is started. Slower than scanning:
    # nothing is being captured, and the frames cost the scanner work.
    PREVIEW_FPS = 10
    # Captures in a row that may bring no frame before a scan stops: each
    # waits up to two seconds, so this is about six seconds of silence.
    MAX_MISSED_FRAMES = 3
    # Below this share of pixels with depth, the scanner is not really seeing
    # the object: good infrared scanning measured 27.8% (RE_NOTES 2026-10-16),
    # and a scene too far or too dark gives under 1%.
    # Points in a frame below which the scanner is not seeing enough of
    # anything to scan. Judged on points rather than on the share of the
    # depth camera they cover: a small object rightly fills little of the
    # frame — a 60 mm ring at 360 mm measured 4.7% of it, and scanned.
    TOO_FEW_POINTS = 1_000
    # Frames in a row under it before saying so, so a glance away is ignored.
    LOW_COVERAGE_FRAMES = 8
    # After the scanner goes away mid-session it usually comes back within a
    # few seconds, so try this many times before giving up on it. Each try
    # waits for two consecutive looks that find one, about four seconds.
    MAX_RECONNECTS = 4
    # Looks in a row that must find no scanner before it counts as gone. It
    # leaves the bus and comes back on its own — connecting resets it, which
    # costs about twelve seconds of re-enumeration — so one empty look means
    # nothing. A scanner that has really gone is caught by the captures
    # failing as well, which is immediate.
    ABSENT_LOOKS = 4
    # One point per cube of this edge in the fused model, as the Qt app's
    # pipeline uses (src/processing/ScanPipeline.cpp).
    FUSION_VOXEL_MM = 1.0
    # Points of a frame offered to the fusion. It thins what it keeps to the
    # voxel above, so a denser frame only costs time — and the copy into the
    # engine holds the GIL, which the window would feel.
    FUSION_MAX_POINTS = 200_000
    # Completing a scan drops the points with far fewer neighbours within
    # this radius than the model's points typically have: the speckle a
    # depth camera leaves in mid-air. The share is measured against the
    # model itself, so a sparse scan is not stripped bare.
    SPECKLE_RADIUS_MM = 3.0
    SPECKLE_SHARE = 0.2
    # The detail the built surface holds. The reconstruction grows it when
    # the scan covers a large box, so this is a floor rather than a promise.
    SURFACE_VOXEL_MM = 1.0
    # Fitting a surface through a cloud that has no depth views behind it.
    # Each step of detail doubles the work; 8 suits a scan of an object.
    CLOUD_SURFACE_DETAIL = 8
    # That fit closes over everything, including where the scan never
    # reached, so the least-supported part is cut away again. Measured on a
    # real POP 4 scan whose points spanned 270 x 152 x 131 mm: untrimmed the
    # surface spanned 297 x 233 x 214, and at a tenth it came back to
    # 276 x 156 x 129, which is the data's own extent.
    CLOUD_SURFACE_TRIM = 0.10
    # Melting the surface while the scan runs. The reconstruction holds the
    # same lock the fusion does, so every live surface is time the fusion is
    # not merging frames: measured at 1.8 s for a finished scan's 30,532
    # triangles. Hence coarse, and seldom.
    LIVE_MESH_VOXEL_MM = 3.0
    #: The least time between one live surface and the next.
    LIVE_MESH_GAP_S = 4.0
    #: It needs enough views to melt together to be worth the frames.
    LIVE_MESH_LEAST_VIEWS = 6
    # How long the scanner's white lights stay on, and then off, while a
    # scan runs. This was 500 ms on the reasoning that the commands would
    # otherwise crowd the captures; measured on a POP 4 (2026-10-29), that
    # is not so. Flashing every 500, 250, 160, 120, 80 and 50 ms all held
    # 7.44-7.51 frames a second, against 6.56 with no flashing at all, with
    # the 500 ms run repeated at the end to rule out drift. Below about
    # 130 ms nothing more is gained: the light is only switched between
    # captures, and a capture takes that long.
    FLASH_MS = 120

    def __init__(self, sensor=None, open_pop4=None, pop4_present=None,
                 open_pika=None, open_pika_color=None, sample_hz=None,
                 autostart_pika=None) -> None:
        """The POP 4 is the scanner it can take a scan from: the window opens
        one as soon as it is on the bus, and waits for it when there is none.
        The Pika is a scanner it can look through and not scan with, and says
        so: it appears in the scanner list when it is on the bus, and picking
        it opens its infrared camera and its projector controls.

        sensor is a stand-in to scan with instead, for development and the
        tests; passing one adds it to the scanner list. open_pop4() opens a
        POP 4 and pop4_present() says if one is plugged in (engine.Pop4Sensor
        and engine.pop4_present unless given); open_pika() opens a Pika
        (engine.PikaSensor unless given), and open_pika_color() opens the
        Pika's colour camera (engine.PikaColorSensor unless given) to grab one
        frame from at the start of each debug-log session: a raise, or a None
        back, leaves the window with its infrared stream and no colour frame."""
        super().__init__()
        self.setWindowTitle("All3DScan")
        self.resize(1440, 900)
        self.setMinimumSize(1100, 680)
        self.sensor = sensor

        self.camera_panel = CameraPanel()
        self.model_panel = ModelPanel()
        self.left = QStackedWidget()
        self.left.addWidget(self.camera_panel)
        self.left.addWidget(self.model_panel)
        self.left.setMinimumWidth(260)
        self.viewport = Viewport()
        self.scan_panel = ScanPanel(mock=self.sensor is not None)
        self.scan_panel.setMinimumWidth(270)
        for side in (self.left, self.scan_panel):
            side.setObjectName("sidePanel")
            side.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        for widget in (self.left, self.viewport, self.scan_panel):
            self.splitter.addWidget(widget)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([300, 840, 300])
        self.splitter.setChildrenCollapsible(False)
        self.setCentralWidget(self.splitter)
        self._build_ribbon()
        self._build_menus()

        # Labels rather than showMessage(), which Qt draws over the bar's widgets.
        self._connection = QLabel()
        self.scan_state = QLabel(ScanState.IDLE.value)
        self._fps = QLabel("FPS: —")
        self._live_fps = QLabel("3D: —")
        self._live_fps.setToolTip(
            "Live reconstructions per second — the cloud's own cadence, not the "
            "frame feed's. The feed runs at its target rate while the engine is "
            "busy; this is the rate the 3D view actually refreshes at.")
        self._points = QLabel("Points: —")
        self._tracking = QLabel("Tracking: —")
        self._tracking.setToolTip("Frames the fusion placed on the model, of those it was given")
        self._coverage = QLabel("Coverage: —")
        self._coverage.setToolTip("The share of the depth camera's pixels that got a distance")
        self.statusBar().addWidget(self._connection)
        self.statusBar().addWidget(self.scan_state)
        for label in (self._fps, self._live_fps, self._tracking,
                      self._points, self._coverage):
            self.statusBar().addPermanentWidget(label)

        self._state = ScanState.IDLE
        self._streaming = False
        self._in_flight = False
        self._requested_at = 0.0
        # Arrivals over the window of recent arrival times, not between two
        # of them: a bunched delivery (a queued backlog after a GUI stall)
        # would otherwise put a number like 1e6 on the bar for seconds.
        self._arrival_times: deque = deque(maxlen=30)
        self._rate = 0.0
        # The cloud's own cadence, measured where clouds actually arrive: the
        # feed's FPS says how often frames come, not how often the 3D view
        # changes. The alternation line is throttled with the same eye: it is a
        # readout of the pairing state, not a per-frame measurement, and
        # repainting the left panel ten times a second for a number that moves
        # in the microseconds is churn the compositor has to recomposite.
        self._live_arrivals: deque = deque(maxlen=30)
        self._live_rate = 0.0
        self._pika_alt_key: tuple | None = None
        self._pika_alt_at = 0.0
        self._pika_feed_at = 0.0
        self.frames = 0
        self.last_frame = None
        self._scans = 0
        self._next_frame = QTimer(self)
        self._next_frame.setSingleShot(True)
        self._next_frame.timeout.connect(self._request_frame)

        self._missed = 0  # captures in a row that brought no frame
        self._low_coverage = 0  # frames in a row with almost no depth
        self._pop4 = False  # whether the POP 4 is the sensor in use
        self._pika = False  # ...and whether the Pika is, for preview only
        self._pika_shot = None  # the last frame period it sent
        self._pika_state: dict = {}  # its illumination, as it last answered
        # Which way round the Pika feeds are being shown: None until a period's
        # two buffers are far enough apart to tell, then +1 when the darker one
        # came first and -1 when it came second. This is display only; the
        # engine still keeps the pair in arrival order.
        self._pika_orientation: int | None = None
        # Whether the run has shown the brighter buffer trading arrival slots.
        # Once that pattern is established, one period whose difference looks
        # reversed is treated as scene evidence, not a new phase.
        self._pika_alternates = False
        self._pika_contradictions = 0
        # The device numbers each buffer with the exposure it used, and that
        # number is the one thing about a period that does not move: measured
        # over 210 periods on the bench unit the slot arriving first changes
        # 108 times, while a buffer's own slot never does. So the level
        # evidence is pooled per slot rather than read one period at a time,
        # and the panes follow the slot and not the arrival order.
        self._pika_slot_votes: deque[int] = deque(
            maxlen=self.PIKA_SLOT_VOTE_WINDOW)
        # Live 3D reconstruction: the periods paired since it was switched on,
        # whether a reconstruction is in flight, the token of the newest one (so
        # a result for a stream that has moved on is dropped), the calibration to
        # reconstruct with, and the last cloud kept for "stop / keep frame".
        self._live_recon_active = False
        self._live_recon_busy = False
        #: What a running live session reconstructs: line-stereo across the
        #: two cameras (True) or the fan calibration (False). The camera
        #: panel's toggle sets it; the fan path is the default and stays so.
        self._live_stereo = False
        #: `--pika`: go straight into live line-stereo once the Pika is open.
        #: `_pika_autostarted` keeps the one-time settings from re-running on
        #: the illumination read-backs `_show_pika` receives afterwards.
        self._want_pika_autostart = bool(autostart_pika)
        self._pika_autostarted = False
        self._live_periods: deque = deque(maxlen=self.LIVE_PERIOD_WINDOW)
        #: The device's (darker_tag, lit_tag) for each kept period, when the
        #: device tagged it - kept index-aligned with `_live_periods` so a
        #: warned result's frames can be written out with their camera tags
        #: intact and replayed per camera offline. None entries mean the
        #: period came unlabelled.
        self._live_period_slots: deque = deque(maxlen=self.LIVE_PERIOD_WINDOW)
        #: What went into the newest sent job (periods, slots, calibration),
        #: kept so the answer - or its failure - can be logged with the
        #: exact frames that produced it.
        self._live_sent: tuple | None = None
        #: The standing debug log for live reconstruction: one line per
        #: result in debug_logs/<session>/log.jsonl, plus the periods of
        #: every warned result as a replayable recording. See
        #: pika_debug_log.
        self._debug_log = pika_debug_log.LiveDebugLog(sample_hz=sample_hz)
        self._live_seen = 0  # periods arrived since live started, usable or not
        self._last_live_recon = 0.0
        self._live_token = 0
        self._live_calibration: Path | None = None
        self._live_cloud = None  # the last cloud the worker returned
        self._live_observations = 0
        self._live_framed = False  # has the camera been framed on a live cloud yet
        self._connecting = False  # an open is on its way to the worker
        self._reconnects = 0  # tries since the scanner was lost
        self._present_ticks = 0  # consecutive looks that found a POP 4
        self._absent_ticks = 0  # and consecutive looks that did not
        self._other_scanners: list = []  # found on the bus, but not drivable
        # The colour camera's own calibration, for the overlay. None until a
        # scanner that carries it connects.
        self._color_calibration = None
        # The Pika's colour camera's one frame for the current debug-log
        # session, grabbed at the session's start and kept for every entry the
        # session writes: the JPEG is written as it arrived - evidence of a
        # scene, not input to a replay. None until a session has grabbed one,
        # and stays None when the colour node is best-effort absent.
        self._pika_color_jpeg = None
        # The colour node's opener, the session counter that tells a grab's
        # frame from a superseded one, and the short thread the grab runs on so
        # the window never waits on the node. See _grab_session_color.
        self._open_pika_color = (open_pika_color if open_pika_color is not None
                                 else getattr(engine, "PikaColorSensor", None))
        self._color_session = 0
        self._color_grab_thread: threading.Thread | None = None
        self._scan_mode = "infrared"  # the POP 4's, as last confirmed
        self._scan_mode_asked = "infrared"
        self._thread = QThread(self)
        self._worker = ScanWorker(self.sensor, open_pop4 or engine.Pop4Sensor,
                                  open_pika or engine.PikaSensor)
        self._worker.moveToThread(self._thread)
        self._thread.finished.connect(self._worker.deleteLater)
        self.frame_requested.connect(self._worker.capture)
        self.pop4_requested.connect(self._worker.open_pop4)
        self.pika_requested.connect(self._worker.open_pika)
        self.mock_requested.connect(self._worker.use_mock)
        self.control_requested.connect(self._worker.control)
        self._worker.frame_ready.connect(self._on_frame)
        self._worker.pika_frame_ready.connect(self._on_pika_frame)
        self._worker.frame_missed.connect(self._on_frame_missed)
        self._worker.failed.connect(self._on_failed)
        self._worker.sensor_changed.connect(self._on_sensor_changed)
        self._worker.sensor_lost.connect(self._on_sensor_lost)
        self._worker.open_failed.connect(self._on_open_failed)
        self._worker.control_done.connect(self._on_control_done)
        self._worker.exposure_tuned.connect(self._on_exposure_tuned)
        self.tune_exposure_requested.connect(self._worker.tune_exposure)
        self._thread.start()

        # Live 3D runs on its own thread, apart from the capture thread: a
        # reconstruction must not hold up the next frame, and a frame must not
        # be dropped because a trace is running. One job at a time, guarded by
        # _live_recon_busy on this thread.
        self._live_thread = QThread(self)
        self._live_worker = LiveReconstructWorker()
        self._live_worker.moveToThread(self._live_thread)
        self._live_thread.finished.connect(self._live_worker.deleteLater)
        self.live_reconstruct_requested.connect(self._live_worker.reconstruct)
        self.live_stereo_requested.connect(self._live_worker.reconstruct_stereo)
        self.live_reset_temporal.connect(self._live_worker.reset_temporal)
        self._live_worker.reconstructed.connect(self._on_live_reconstructed)
        self._live_worker.failed.connect(self._on_live_recon_failed)
        self._live_thread.start()

        self._fitting = False
        self._fusing = False  # a frame is with the fusion worker
        self._meshing = False  # ...and a surface is being built
        self._simplifying = False  # ...and a cloud is being thinned
        self._last_live_mesh = 0.0  # when the last live surface was asked for
        self._tuning = False  # the scanner is busy trying exposures
        self._fused: tuple | None = None  # the model built from this scan
        self._tracked = 0  # frames the fusion placed on the model
        self._offered = 0  # frames it was given
        self._shown_model: ScanModel | None = None  # the model in the 3D view
        # The warning this put over the model on screen, so changing model
        # takes that one down and only that one. The viewport's warning label
        # is also where a scanner it cannot drive says so, and a model change
        # has no business erasing that.
        self._model_note = ""
        # The camera a scan is being taken with, for building its surface.
        self._intrinsics: tuple = tuple(getattr(self.sensor, "intrinsics", ()))
        self._rea_thread = QThread(self)
        self._rea_worker = ReaWorker()
        self._rea_worker.moveToThread(self._rea_thread)
        self._rea_thread.finished.connect(self._rea_worker.deleteLater)
        self.fit_requested.connect(self._rea_worker.fit)
        self._rea_worker.fitted.connect(self._on_fitted)
        self._rea_worker.failed.connect(self._on_fit_failed)
        self._rea_thread.start()

        # Thinning a completed scan is the other thing that costs real time
        # over millions of points, and it goes to its own thread for the same
        # reason the fits do: the window must keep drawing while it runs.
        self._simplify_thread = QThread(self)
        self._simplify_worker = SimplifyWorker()
        self._simplify_worker.moveToThread(self._simplify_thread)
        self._simplify_thread.finished.connect(self._simplify_worker.deleteLater)
        self.simplify_requested.connect(self._simplify_worker.simplify)
        self._simplify_worker.thinned.connect(self._on_simplified)
        self._simplify_worker.failed.connect(self._on_simplify_failed)
        self._simplify_thread.start()

        self._fusion_thread = QThread(self)
        self._fusion_worker = FusionWorker()
        self._fusion_worker.moveToThread(self._fusion_thread)
        self._fusion_thread.finished.connect(self._fusion_worker.deleteLater)
        self.fuse_requested.connect(self._fusion_worker.add)
        self.fusion_start_requested.connect(self._fusion_worker.start)
        self.fusion_stop_requested.connect(self._fusion_worker.stop)
        self._fusion_worker.model_ready.connect(self._on_model_ready)
        self._fusion_worker.surface_ready.connect(self._on_surface_ready)
        self.surface_requested.connect(self._fusion_worker.build_surface)
        self.cloud_surface_requested.connect(self._fusion_worker.build_cloud_surface)
        self._fusion_worker.failed.connect(self._on_fusion_failed)
        self._fusion_thread.start()
        QApplication.instance().aboutToQuit.connect(self._stop_worker)

        models = self.model_panel
        models.model_changed.connect(self._on_model_changed)
        models.primitive_changed.connect(lambda _primitive: self._show_fits())
        models.remove_requested.connect(self._remove_primitive)

        panel = self.scan_panel
        panel.state_changed.connect(self._on_scan_state)
        panel.completed.connect(self._on_completed)
        panel.cancelled.connect(self._on_cancelled)
        panel.preset_changed.connect(self._on_preset)
        panel.device_changed.connect(self._on_device)
        panel.mode_changed.connect(self._on_mode_picked)
        camera = self.camera_panel
        camera.light_toggled.connect(self._on_light_toggled)
        camera.light_level_changed.connect(
            lambda light, level: self._control("set_light_level", light, level))
        camera.exposure_changed.connect(lambda us: self._control("set_exposure", us))
        camera.auto_exposure_requested.connect(self._tune_exposure)
        # The Pika's own controls. They drive its projector and its depth
        # camera's integration, and nothing else: there is no scan to set up.
        camera.pika_preset_changed.connect(self._on_pika_preset)
        camera.pika_dark_requested.connect(self._on_pika_dark)
        camera.pika_exposure_changed.connect(self._on_pika_exposure)
        camera.pika_difference.toggled.connect(self._on_pika_difference)
        camera.pika_calibration_requested.connect(self._on_pika_calibration)
        camera.pika_live_toggled.connect(self._on_pika_live_toggled)
        camera.pika_live_stereo_toggled.connect(self._on_live_stereo_toggled)
        self._on_preset(panel.preset)
        self._show_connection(False)

        # The POP 4 can be picked while one is plugged in; look now and then.
        self._pop4_present = pop4_present or engine.pop4_present
        self._presence = QTimer(self)
        self._presence.timeout.connect(self._check_pop4_present)
        self._presence.start(2000)

        # The white lights flash while scanning rather than staying on.
        self._flash_on = False
        self._flash = QTimer(self)
        self._flash.timeout.connect(self._flash_lights)
        # Nothing to scan with until a scanner is opened, so no scan may
        # start. After the flash timer: this reaches _on_scan_state, which
        # asks whether the lights should be flashing.
        panel.set_ready(self.sensor is not None)
        self._check_pop4_present()

        self.space_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        self.space_shortcut.activated.connect(panel.toggle)
        self.escape_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self.escape_shortcut.activated.connect(panel.cancel)

    def _build_ribbon(self) -> None:
        ribbon = QToolBar("Ribbon")
        ribbon.setObjectName("ribbon")
        ribbon.setMovable(False)
        ribbon.setFloatable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, ribbon)

        def action(text: str, icon: str, tip: str, enabled: bool = True,
                   checkable: bool = False) -> QAction:
            item = QAction(QIcon.fromTheme(icon), text, self)
            item.setToolTip(tip)
            item.setEnabled(enabled)
            item.setCheckable(checkable)
            return item

        self.feature_scan = action("Feature scan", "camera-photo",
                                   "Track the object by its own shape", checkable=True)
        self.marker_scan = action("Marker scan", "crosshairs",
                                  "Track stick-on markers", checkable=True)
        scan_type = QActionGroup(self)
        scan_type.addAction(self.feature_scan)
        scan_type.addAction(self.marker_scan)
        self.feature_scan.triggered.connect(lambda: self.scan_panel.set_tracking("feature"))
        self.marker_scan.triggered.connect(lambda: self.scan_panel.set_tracking("marker"))

        later = "Not available yet"
        self.fusion_action = action(
            "Fusion", "draw-polygon",
            "Build one model from the scan's frames, aligning each onto the last.\n"
            "Off, the view shows only the newest frame.", checkable=True)
        self.fusion_action.setChecked(True)
        self.isolate_action = action(
            "Isolation", "edit-delete",
            "Keep the object and drop the room: the surface it stands on, and "
            "everything not joined to it.\nPress again to put it back.", enabled=False)
        self.isolate_action.triggered.connect(self.isolate_object)
        self.simplify_action = action(
            "Simplify", "transform-scale",
            "Keep one point per cube instead of one per pixel: the shape stays, "
            "the points and the work come down.\nPress again to put the points back.",
            enabled=False)
        self.simplify_action.triggered.connect(self.simplify_model)
        point_cloud = [
            self.fusion_action,
            self.isolate_action,
            action("Overlap", "edit-select-all", later, enabled=False),
            action("Smooth", "smooth", later, enabled=False),
            self.simplify_action,
        ]
        self.mesh_action = action(
            "Mesh", "draw-cuboid",
            "Melt the scan's depth views into one closed surface", enabled=False)
        self.mesh_action.triggered.connect(self.build_surface)
        self._mesh_tip = self.mesh_action.toolTip()
        self.live_mesh_action = action(
            "Live mesh", "view-refresh",
            "Melt the surface as the scan runs, roughly, so what has been covered "
            "can be seen while there is still time to go back over it.\n"
            "Coarser than the surface built at the end, and it costs frames.",
            checkable=True)
        self.live_mesh_action.toggled.connect(self._on_live_mesh)
        mesh = [
            self.mesh_action,
            self.live_mesh_action,
            action("Fill holes", "fill-color", later, enabled=False),
            action("Smooth", "draw-brush", later, enabled=False),
            action("Simplify", "zoom-select", later, enabled=False),
        ]
        self.fit_plane_action = action("Fit plane", "draw-line",
                                       "Fit a plane to the model's free points", enabled=False)
        self.fit_cylinder_action = action("Fit cylinder", "draw-circle",
                                          "Fit a cylinder to the model's free points",
                                          enabled=False)
        self.export_step_action = action("Export STEP", "document-export",
                                         "Save the fitted primitives as exact CAD geometry",
                                         enabled=False)
        self.fit_plane_action.triggered.connect(lambda: self.fit("plane"))
        self.fit_cylinder_action.triggered.connect(lambda: self.fit("cylinder"))
        self.export_step_action.triggered.connect(lambda: self.export_step())
        rea_tools = [self.fit_plane_action, self.fit_cylinder_action, self.export_step_action]
        self.export_action = action(
            "Export", "document-save",
            "Save this model as PLY, OBJ, STL, PCD or plain columns, for another tool",
            enabled=False)
        self.export_action.triggered.connect(lambda: self.save_scan())
        self.fullscreen_action = action("Fullscreen", "view-fullscreen", "Shift+M",
                                        checkable=True)
        self.fullscreen_action.setShortcut(QKeySequence("Shift+M"))
        self.fullscreen_action.toggled.connect(
            lambda on: self.showFullScreen() if on else self.showNormal())
        self.addAction(self.fullscreen_action)  # so Shift+M works anywhere in the window

        self.point_cloud_actions = point_cloud
        self.mesh_actions = mesh
        self.rea_actions = rea_tools
        self.ribbon_groups = {}
        for caption, actions in (
            ("Scan", [self.feature_scan, self.marker_scan]),
            ("Point cloud edit", point_cloud),
            ("Mesh edit", mesh),
            ("REA", rea_tools),
            ("Output", [self.export_action, self.fullscreen_action]),
        ):
            self.ribbon_groups[caption] = RibbonGroup(caption, actions)
            ribbon.addWidget(self.ribbon_groups[caption])

    def _build_menus(self) -> None:
        """The menu bar above the ribbon. It offers the ribbon's own actions,
        so the two never disagree about what is available, plus the things
        that have no button: quitting, the shortcuts and what this is."""
        panel = self.scan_panel

        def item(text: str, slot, shortcut: str = "", tip: str = "") -> QAction:
            action = QAction(text, self)
            action.triggered.connect(slot)
            if shortcut:
                action.setShortcut(QKeySequence(shortcut))
            if tip:
                action.setStatusTip(tip)
            return action

        bar = self.menuBar()
        file_menu = bar.addMenu("&File")
        # The scan controls are the panel's buttons; Space and Esc already
        # reach them, so these carry no shortcut of their own.
        self.new_scan_item = item("&New scan", panel.new_scan, tip="Space")
        self.complete_item = item("&Complete scan", panel.complete)
        self.cancel_item = item("C&ancel scan", panel.cancel, tip="Esc")
        for action in (self.new_scan_item, self.complete_item, self.cancel_item):
            file_menu.addAction(action)
        file_menu.addSeparator()
        self.open_item = item("&Open scan…", self.open_scan, "Ctrl+O",
                              tip="A scan from any scanner: PLY, OBJ, STL, PCD, ASC, XYZ, PTS")
        self.save_item = item("&Save scan as…", self.save_scan, "Ctrl+S",
                              tip="Save this model where another tool can open it")
        self.open_capture_item = item(
            "Open Pika &capture…", self.open_pika_capture,
            tip="A Pika capture recorded by tools/pika_capture.py, reconstructed "
                "by the offline tools and shown here. Experimental: the scale of "
                "what it shows has not been measured on the bench.")
        self.open_stereo_capture_item = item(
            "Open Pika line-&stereo capture…", self.open_pika_stereo_capture,
            tip="A two-camera Pika recording, reconstructed by matching each IR "
                "camera's traced lines against the other's across the rig baseline. "
                "Experimental: a separate route from the fan capture above.")
        file_menu.addAction(self.open_item)
        file_menu.addAction(self.save_item)
        file_menu.addAction(self.open_capture_item)
        file_menu.addAction(self.open_stereo_capture_item)
        self.debug_log_item = item(
            "Open Pika live &debug log\u2026", self._open_live_debug_log,
            tip="The folder where live reconstruction logs its warnings, and "
                "keeps the frames behind each warned result, for replay with "
                "the offline tools.")
        file_menu.addAction(self.debug_log_item)
        file_menu.addSeparator()
        file_menu.addAction(self.export_step_action)
        file_menu.addAction(self.export_action)
        file_menu.addSeparator()
        file_menu.addAction(item("&Quit", self.close, "Ctrl+Q"))
        file_menu.aboutToShow.connect(self._update_menus)

        edit_menu = bar.addMenu("&Edit")
        edit_menu.addAction(self.fusion_action)
        edit_menu.addSeparator()
        for action in self.point_cloud_actions:
            if action is not self.fusion_action:
                edit_menu.addAction(action)
        edit_menu.addSeparator()
        for action in self.mesh_actions:
            edit_menu.addAction(action)
        edit_menu.addSeparator()
        for action in self.rea_actions:
            # Exporting is an output, and File already offers it.
            if action is not self.export_step_action:
                edit_menu.addAction(action)

        theme_menu = bar.addMenu("&Theme")
        self.theme_actions = QActionGroup(self)
        self.theme_actions.setExclusive(True)
        for name in (*theme.THEMES, theme.CUSTOM):
            choice = QAction(f"{name}…" if name == theme.CUSTOM else name,
                             self, checkable=True)
            choice.setData(name)
            choice.setChecked(name == current_theme())
            if name == theme.CUSTOM:
                choice.setToolTip("Choose the colours yourself")
                choice.triggered.connect(lambda _checked: self.choose_custom_theme())
            else:
                choice.triggered.connect(lambda _checked, name=name: self.set_theme(name))
            self.theme_actions.addAction(choice)
            theme_menu.addAction(choice)

        # Settings before Help: it is used while scanning, where Help is
        # read once. A heading of its own rather than a menu, since it
        # opens one window.
        bar.addAction(item("&Settings…", self.show_settings, "Ctrl+,",
                           tip="How the 3D view is drawn"))

        help_menu = bar.addMenu("&Help")
        help_menu.addAction(item("&Shortcuts…", self._show_shortcuts, "F1"))
        help_menu.addAction(item("Scanning &tips…", self._show_tips))
        help_menu.addSeparator()
        help_menu.addAction(item(
            "Printable &marker sheet…", self.save_marker_sheet,
            tip="Save a sheet of tracking markers to print, for marker tracking"))

        bar.addAction(item("&About", self._show_about))

    def show_settings(self) -> None:
        """The Settings window. Apply shows a change against the scan on
        screen behind without closing, so it can be judged rather than
        guessed at."""
        dialog = SettingsDialog(graphics.current(), self, gpu=self.viewport.describe_gpu())
        dialog.applied.connect(self._use_graphics)
        dialog.exec()

    def _use_graphics(self, settings) -> None:
        """Takes the graphics settings, remembers them, and applies the ones
        that do not need the app restarted."""
        graphics.remember(settings)
        self.viewport.use_graphics(settings)
        print(f"graphics: {settings}", flush=True)

    def set_theme(self, name: str) -> None:
        """Dresses the window in a theme and remembers it for next time."""
        if name not in theme.THEMES and name != theme.CUSTOM:
            return
        self._wear_theme(theme_named(name))
        remember_theme(name)
        for action in self.theme_actions.actions():
            action.setChecked(action.data() == name)

    def choose_custom_theme(self) -> None:
        """Picks the colours of a custom theme, showing each change behind
        the dialog and putting the old theme back if it is cancelled."""
        was = current_theme()
        dialog = CustomThemeDialog(custom_colours(), self)
        dialog.changed.connect(lambda colours: self._wear_theme(theme.custom(**colours)))
        self._wear_theme(theme.custom(**dialog.colours))
        if dialog.exec():
            remember_custom_colours(dialog.colours)
            self.set_theme(theme.CUSTOM)
        else:
            self.set_theme(was)

    def _wear_theme(self, chosen: theme.Theme) -> None:
        apply_theme(QApplication.instance(), chosen)
        # The stylesheet reaches most things on its own; these two draw
        # themselves and have to be asked.
        self.viewport.view3d.update()
        self.viewport.gauge.update()

    def _update_menus(self) -> None:
        """Greys out the scan controls that would do nothing, as the panel's
        own buttons are."""
        idle = self.scan_panel.state is ScanState.IDLE
        self.new_scan_item.setEnabled(self.scan_panel.new_scan_button.isEnabled())
        self.complete_item.setEnabled(not idle)
        self.cancel_item.setEnabled(not idle)
        model = self.model_panel.current_model()
        self.save_item.setEnabled(model is not None and model.points is not None)
        self.open_item.setEnabled(idle)  # not in the middle of a scan
        self.open_capture_item.setEnabled(idle)

    def _show_shortcuts(self) -> None:
        QMessageBox.information(self, "Shortcuts", (
            "<table cellpadding=4>"
            "<tr><td><b>Space</b></td><td>Start a scan, or pause and resume it</td></tr>"
            "<tr><td><b>Esc</b></td><td>Cancel the scan</td></tr>"
            "<tr><td><b>Shift+M</b></td><td>Fullscreen</td></tr>"
            "<tr><td><b>Ctrl+Q</b></td><td>Quit</td></tr>"
            "<tr><td colspan=2>&nbsp;</td></tr>"
            "<tr><td><b>Drag</b></td><td>Turn the view</td></tr>"
            "<tr><td><b>Shift+drag</b></td><td>Move it</td></tr>"
            "<tr><td><b>Wheel</b></td><td>Zoom</td></tr>"
            "<tr><td><b>Double-click</b></td><td>Frame the cloud again</td></tr>"
            "<tr><td><b>Delete</b></td><td>Remove the chosen primitive</td></tr>"
            "</table>"))

    def _show_tips(self) -> None:
        near, far = self.scan_panel.preset.scale_mm
        QMessageBox.information(self, "Scanning tips", (
            f"<p>Keep the object {near}–{far} mm away — the band this scan setting "
            f"looks in — with the marker on the distance gauge in Excellent.</p>"
            "<p>The scanner reads a matte, light-coloured surface best. Black, shiny "
            "and see-through surfaces return little of its pattern, and mesh or hair "
            "give it nothing to match.</p>"
            "<p><b>Auto</b>, beside the depth exposure, tries a few exposures and "
            "keeps the one that sees most of the object. It is worth doing whenever "
            "the lighting or the object changes.</p>"
            "<p>Move slowly: each frame is aligned onto the last, and the Tracking "
            "count in the status bar shows how many are landing.</p>"))

    #: The sheet to offer. The scattered one: a regular grid of markers
    #: repeats itself, and marker tracking recognises a constellation by the
    #: distances within it, so a grid matches the map in many places at once.
    MARKER_SHEET = "markers_scattered.pdf"

    def save_marker_sheet(self, path: str | Path | None = None) -> Path | None:
        """Saves the printable marker sheet somewhere the person can find it.

        Marker tracking needs markers in view, and these are the ones this
        app's own tool makes: 6 mm centres in 10 mm rings, the size of
        Revopoint's own adhesive markers, so printed and stuck-on can be
        mixed."""
        sheet = MARKER_SHEETS / self.MARKER_SHEET
        if not sheet.is_file():
            print(f"the marker sheet is missing from {sheet}", file=sys.stderr, flush=True)
            QMessageBox.warning(
                self, "No marker sheet",
                f"The printable sheet should be at {sheet}, and is not there. It is "
                f"made by tools/make_marker_sheet.py.")
            return None
        if path is None:
            path, _ = QFileDialog.getSaveFileName(
                self, "Save the marker sheet", str(Path.home() / self.MARKER_SHEET),
                "PDF (*.pdf)")
            if not path:
                return None
        path = Path(path).with_suffix(".pdf")
        try:
            shutil.copyfile(sheet, path)
        except OSError as exc:
            print(f"saving the marker sheet failed: {describe(exc)}", file=sys.stderr,
                  flush=True)
            QMessageBox.warning(self, "Could not save the marker sheet", str(exc))
            return None
        print(f"marker sheet saved to {path}", flush=True)
        asked = QMessageBox.question(
            self, "Marker sheet saved",
            f"Saved to {path}.\n\nPrint it at 100% — never \"fit to page\". Scaling the "
            f"sheet scales every distance the scanner measures, and the scan comes out "
            f"the wrong size. The sheet carries a 100 mm bar: measure it after "
            f"printing.\n\nOpen it now?",
            QMessageBox.StandardButton.Open | QMessageBox.StandardButton.Close,
            QMessageBox.StandardButton.Open)
        if asked is QMessageBox.StandardButton.Open:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        return path

    def _show_about(self) -> None:
        backend = "the mock depth camera"
        if self._pop4:
            backend = self.scan_panel.device.currentText()
        QMessageBox.about(self, "About All3DScan", (
            f"<h3>All3DScan</h3>"
            f"<p>3D scanning on Linux for the Revopoint POP 4.</p>"
            f"<p>Engine {engine.__version__} · PyQt {PYQT_VERSION_STR} · "
            f"Qt {QT_VERSION_STR}<br>Scanning with {backend}.</p>"
            f"<p>A C++ sensor layer and the Qt app's depth decoder, a Rust engine "
            f"for the point clouds and the fits, and this PyQt6 window.</p>"))

    # Scanning: each frame is asked for when the last one has been shown.

    def _on_scan_state(self, state: ScanState) -> None:
        previous, self._state = self._state, state
        self.scan_state.setText(state.value)
        if state is ScanState.SCANNING:
            self._missed = 0
            if previous is ScanState.IDLE:
                self._start_scan()
            self._streaming = True
        else:
            self._streaming = False
            self._fusing = False
            self._next_frame.stop()
            if state is ScanState.PAUSED:
                self.viewport.show_toast("Paused. Press Space to resume.")
        # Live while scanning, and live between scans so the scanner can be
        # aimed. After the timer is stopped above, not before.
        self._request_frame()
        self._update_rea_tools()
        self._update_flashing()

    def _start_scan(self) -> None:
        self._fused = None
        self._fusing = False
        self._tracked = self._offered = 0
        self._tracking.setText("Tracking: —")
        if self.fusion_action.isChecked():
            self.fusion_start_requested.emit(self.FUSION_VOXEL_MM)
        else:
            self.fusion_stop_requested.emit()
        self._low_coverage = 0
        self.viewport.show_warning("")
        self.frames = 0
        self.last_frame = None
        self._shown_model = None
        self._rate = 0.0
        self._arrival_times.clear()
        self.left.setCurrentWidget(self.camera_panel)
        self.viewport.set_stage(scanning=True)
        self.viewport.set_frame_count(0)
        self.viewport.clear_cloud("Scanning…")

    def _previewing(self) -> bool:
        """Whether the cameras should be live with no scan running.

        A scanner is aimed before it is used: without this the previews sit
        at "No signal" until New scan is pressed, so there is no way to see
        what the scanner is looking at, whether the object is in range, or
        what Auto exposure did. The Pika is previewed this way and only this
        way: it has no scan to run."""
        if self._pika:
            return (self._state is ScanState.IDLE
                    and not self._connecting and not self._in_flight)
        return (self._pop4 and self._state is ScanState.IDLE
                and not self._tuning and not self._connecting)

    def _request_frame(self) -> None:
        if self._pika:
            # The stream thread consumes the Pika at the rate the sensor
            # delivers; a request here would be a second reader of the same
            # sensor, and the worker refuses one while the stream runs.
            return
        if (self._streaming or self._previewing()) and not self._in_flight:
            self._in_flight = True
            self._requested_at = time.perf_counter()
            self.frame_requested.emit()

    def _on_frame(self, frame, _seconds: float) -> None:
        self._in_flight = False
        self._missed = 0
        # The cameras and the gauge show what the scanner is looking at
        # whether or not a scan is running.
        self.camera_panel.depth_view.show_image(frame.ir)
        self.camera_panel.rgb_view.show_image(frame.rgb)
        self._draw_on_the_camera(frame)
        self.viewport.gauge.set_depths(frame.depth_mm)
        if self._state is ScanState.IDLE:
            # Aiming, not scanning: nothing here is counted or kept, and the
            # frame that was on its way when a scan ended lands here too.
            self._keep_previewing()
            return
        self.frames += 1
        self.last_frame = frame
        self.viewport.set_frame_count(self.frames)
        if self.fusion_action.isChecked():
            self._offer_to_fusion(frame)
            self._offer_live_mesh()
        if self._fused is None:
            self.viewport.show_cloud(frame.points, frame.colors, frame.normals)
        self._show_coverage(frame)
        self._note_arrival()
        if self._fused is None:  # fusing, the model's count is the useful one
            self._points.setText(f"Points: {len(frame.points):,}")
        if self._streaming:
            wait = 1.0 / self.TARGET_FPS - (time.perf_counter() - self._requested_at)
            self._next_frame.start(max(0, int(wait * 1000)))

    def _keep_previewing(self) -> None:
        """Asks for the next preview frame, if the cameras are still live.

        The Pika is the exception: its stream is consumed by the worker's
        stream thread at the sensor's own rate, started here and stopped when
        the preview stops, so what this schedules for the Pika is nothing."""
        if self._previewing():
            if self._pika:
                self._worker.start_pika_stream()
                return
            wait = 1.0 / self.PREVIEW_FPS - (time.perf_counter() - self._requested_at)
            self._next_frame.start(max(0, int(wait * 1000)))
        elif self._pika:
            self._worker.stop_pika_stream()

    @staticmethod
    def _window_rate(times: deque) -> float | None:
        """Arrivals per second over the span the recent arrival times occupy.

        The instantaneous rate between two arrivals is a lie whenever delivery
        is bunched: queued signals land after a stall as dozens of events a
        microsecond apart, and an EMA of those carries a phantom number on the
        bar for seconds. Counting arrivals over the window they actually
        occupied is honest under bursts and still reads zero for a stopped
        scanner."""
        if len(times) < 2:
            return None
        span = times[-1] - times[0]
        if span <= 0.0:
            return None
        return (len(times) - 1) / span

    def _note_arrival(self) -> None:
        """Counts the frames arriving, from either scanner, in the same place
        on the bar. A scanner that has stopped sending looks the same as one
        that never started, and the number is what says otherwise."""
        self._arrival_times.append(time.perf_counter())
        rate = self._window_rate(self._arrival_times)
        if rate is not None:
            self._rate = rate
            self._fps.setText(f"FPS: {self._rate:.0f}")

    def _grab_session_color(self) -> None:
        """One frame of the Pika's colour camera as context for this debug-log
        session, and no more. A continuous colour stream was measured
        (2026-12-09) to make the *projected* laser lines flicker - the RG node
        plus its always-running MJPG encoder is load on the unit itself, and a
        physical flicker is reaching the laser driver - so the node is opened,
        given exactly one frame, and closed again, then left dormant for the
        rest of the session. The frame is kept for every entry the session
        writes; a unit whose colour node is held elsewhere, or has none, simply
        logs without one. The grab runs on a short thread of its own, never the
        GUI's, and the depth stream is untouched throughout."""
        self._pika_color_jpeg = None
        self._color_session += 1
        session = self._color_session
        # Two spellings of "no colour", kept because both are how the flicker
        # A/B was run: ALL3DSCAN_PIKA_COLOR=0, and ALL3DSCAN_PIKA_COLOR_FPS=0 -
        # anyone reaching for an fps knob means "off" by zero. The rate no
        # longer paces a stream (there is none), but a zero still reads as off,
        # so a zero can never again masquerade as "on". Every outcome prints a
        # line, so the state is confirmed from the log rather than inferred.
        if os.environ.get("ALL3DSCAN_PIKA_COLOR", "1") == "0":
            print("colour frame: OFF (ALL3DSCAN_PIKA_COLOR switch)",
                  file=sys.stderr, flush=True)
            return
        fps_env = os.environ.get("ALL3DSCAN_PIKA_COLOR_FPS")
        if fps_env is not None:
            try:
                if int(fps_env) <= 0:
                    print("colour frame: OFF (ALL3DSCAN_PIKA_COLOR_FPS=0; the "
                          "rate no longer paces a stream, a zero still means "
                          "off)", file=sys.stderr, flush=True)
                    return
            except ValueError:
                pass
        if self._open_pika_color is None:
            return
        self._color_grab_thread = threading.Thread(
            target=self._grab_one_color_frame, args=(session,),
            name="pika-color-log", daemon=True)
        self._color_grab_thread.start()

    def _grab_one_color_frame(self, session: int) -> None:
        """Opens the colour node, takes one frame, and lets the node go - on
        the thread this runs on, never the GUI's. The frame is kept only if
        this session is still the one that asked for it: a device switch or a
        newer session moves the counter, and a frame from the old session is
        dropped rather than logged against the wrong one.

        The capture is retried a few times: with the depth stream running,
        some RG frames arrive corrupt and the engine reports them as "not a
        JPEG" (measured 2026-12-09, roughly one frame in six), so a single
        attempt would miss the session's frame often enough to matter. A
        genuinely silent node exhausts the retry budget in a couple of
        seconds on this daemon thread."""
        sensor = None
        jpeg = None
        try:
            sensor = self._open_pika_color()
            if sensor is not None:
                # Retry past corrupt frames: while the depth stream runs, some
                # RG frames arrive "not a JPEG" and capture() reports them as
                # None (measured 2026-12-09). Corrupt frames come back in a
                # fraction of a second, so this lands on the first or second
                # attempt far more often than not.
                for _ in range(5):
                    jpeg = sensor.capture(timeout_ms=1000)
                    if jpeg is not None:
                        break
        except BaseException as exc:
            print(f"the Pika's colour camera did not open for the log: "
                  f"{describe(exc)}", file=sys.stderr, flush=True)
        finally:
            if sensor is not None:
                try:
                    sensor.close()
                except BaseException as exc:
                    print(f"closing the Pika's colour camera failed: "
                          f"{describe(exc)}", file=sys.stderr, flush=True)
        if session != self._color_session:
            return  # a newer session, or a device switch, has moved on
        if jpeg is None:
            print("colour frame: none - the node gave no clean frame after "
                  "5 tries", file=sys.stderr, flush=True)
            return
        self._pika_color_jpeg = bytes(jpeg)
        print(f"colour frame: {len(jpeg)} bytes for the log",
              file=sys.stderr, flush=True)

    def _on_pika_frame(self, shot: PikaPreview) -> None:
        """One frame period of the Pika's depth camera: its two buffers in the
        order the driver gave them up, and the second minus the first.

        No points and no millimetres, and that is not the app holding something
        back: nothing decodes the laser lines these buffers are made from, which
        is why a Pika is looked through and not scanned with."""
        if not self._pika:
            # A frame in flight when the Pika was switched away from or lost:
            # its buffers belong to no feed on this window any more.
            return
        self._in_flight = False
        self._missed = 0
        self._pika_shot = shot
        self._update_pika_order(shot)
        # Whether the two buffers differ at all is what says the difference feed
        # is something the scanner did and not the sensor's own noise, so it is
        # said next to the feed rather than left to be guessed at. Which of the
        # two is which is said only when the device itself said it for this
        # period, and the reason it has not is carried along to be shown.
        period = dict(self._pika_state)
        period.update(captured=True, levels_differ=shot.levels_differ,
                      gap_us=shot.gap_us, missing_buffers=shot.missing,
                      errored_buffers=shot.errored,
                      pair_threshold_us=shot.pair_threshold_us,
                      slots=shot.slots, slots_validated=shot.slots_validated,
                      camera_tags=(shot.slots is not None
                                   and set(shot.slots)
                                   == set(self.PIKA_WINDOW_SLOTS)),
                      displayed_slots=self._pika_displayed_slots(),
                      metadata_error=shot.metadata_error,
                      metadata_window_us=shot.metadata_window_us)
        self._pika_state = period
        # The note's content is the pairing state; the gap between the two
        # stamps moves every period and is not worth a repaint for itself. Say
        # the state when it changes, and the gap at most twice a second.
        key = (period.get("levels_differ"), period.get("slots"),
               period.get("slots_validated"), period.get("displayed_slots"),
               period.get("metadata_error"), period.get("missing_buffers"),
               period.get("errored_buffers"), period.get("pair_threshold_us"),
               period.get("metadata_window_us"))
        now = time.perf_counter()
        # The feeds are shown at the preview rate, not the stream rate: a
        # human does not see more than ~20 Hz of scanner, and every shown
        # period is two 1280x960 images scaled and painted. The state key
        # escapes the throttle, so a period that changes what the panes mean
        # is shown at once however soon it follows the last.
        if (key != self._pika_alt_key
                or now - self._pika_feed_at >= 1.0 / self.PREVIEW_FPS):
            self._pika_feed_at = now
            self._show_pika_feeds()
        if key != self._pika_alt_key or now - self._pika_alt_at >= 0.5:
            self._pika_alt_key = key
            self._pika_alt_at = now
            self.camera_panel.show_pika_alternation(period)
        self._note_arrival()
        self._offer_live_reconstruct(shot)
        self._keep_previewing()

    def _show_pika_feeds(self) -> None:
        """The two feeds the Pika is showing, put in a stable order rather than
        the order the buffers happened to arrive in."""
        if not _FEED_UPDATES:  # bench diagnostic, see panels.py's note
            return
        left, right, ordering = self._pika_display_images()
        if left is None:
            return
        self.camera_panel.show_pika_feeds(left, right)
        self._apply_pika_feed_titles()

    def _pika_level_delta(self, shot: PikaPreview) -> float:
        """Which half of this period carries the line pattern, and by how much.

        Positive says the second buffer is the lit one, negative the first, and
        0 that neither half has a pattern worth calling lit. This reads the
        bright tail of the difference, not its mean: a line pattern on a dark
        target is too sparse to move a mean, which is why the engine's own level
        test reports the two buffers as the same. See `pattern_level_delta`."""
        return pattern_level_delta(shot.difference, self.PIKA_PATTERN_FLOOR,
                                   self.PIKA_LEVEL_SAMPLE_STEP)

    def _update_pika_order(self, shot: PikaPreview) -> None:
        """Records what this period says about which way round the panes go.

        A period the device labelled is settled by the device: it stamped each
        buffer with the exposure it used for it, and that number names the same
        buffer every time, wherever in the arrival order it turns up. Nothing
        about the levels has to be guessed for such a period, which is why the
        pooling below carries no hysteresis of its own.

        A period that came without the label is read off its levels instead,
        exactly as it was before the device's own numbers were available: the
        labels stopping mid-run costs the certainty about which buffer is which,
        not the preview's ability to keep the dimmer half in the same pane."""
        if shot.slots_validated and shot.slots is not None:
            self._note_slot_levels(shot)
            return
        self._update_pika_orientation(shot)

    def _note_slot_levels(self, shot: PikaPreview) -> None:
        """Pools one labelled period into which exposure slot is the dimmer.

        Which slot the projector's light lands on is not fixed — measured over
        210 periods it moves 108 times — so no single period decides this. Each
        period that shows a real level difference votes for the dimmer of its two
        slots, and a slot needs a lead worth having over the window of periods
        that are remembered before the pooled result is trusted. It is a
        fallback, not the primary ordering: a labelled period whose two slots
        differ is the Pika's two cameras and keeps the lower slot on top
        whatever these votes say, so the votes are only consulted for a period
        that stamped the same slot on both halves."""
        first, second = shot.slots
        if first == second:
            return
        delta = self._pika_level_delta(shot)
        if abs(delta) <= self.PIKA_LEVEL_MARGIN:
            return
        # The difference is the second buffer minus the first, so a positive
        # delta says the second is the brighter of the two and the first is the
        # dimmer half this period voted for.
        self._pika_slot_votes.append(first if delta > 0 else second)

    def _pika_dimmer_slot(self) -> int | None:
        """The exposure slot the remembered periods show to be the dimmer half,
        or None while the evidence is split.

        Two slots one vote each is a flat scene, not a tie to be broken: naming
        either one the light would be the window inventing the pattern the
        difference feed is supposed to be showing. The window is why a real
        change is followed rather than argued with: votes stop counting once they
        fall off the end of it."""
        if not self._pika_slot_votes:
            return None
        ranked = sorted(Counter(self._pika_slot_votes).items(),
                        key=lambda vote: (-vote[1], vote[0]))
        lead = ranked[0][1]
        runner = ranked[1][1] if len(ranked) > 1 else 0
        if lead < self.PIKA_SLOT_VOTE_MIN or lead <= runner:
            return None
        return ranked[0][0]

    def _reset_pika_order(self) -> None:
        """Forgets what the preview learned about which half of a period is
        which.

        A new light program, a new exposure or a new unit can put the light on
        the other half, and an order carried across that boundary would keep the
        panes still while the stream had changed underneath them. The device's
        own slot numbers survive that; what the levels meant by them does not."""
        self._pika_orientation = None
        self._pika_alternates = False
        self._pika_contradictions = 0
        self._pika_slot_votes.clear()

    def _update_pika_orientation(self, shot: PikaPreview) -> None:
        """Decides which arrival slot holds the darker buffer for this period.

        This is the fallback for a unit that does not label its buffers: with the
        device's own exposure numbers available the panes follow those instead and
        nothing here is consulted. Reading the order off the levels is a guess,
        so it is hedged. The bench scanner alternates the arrival slot from one
        period to the next; once the preview has seen that pattern, it expects
        the next period on the other phase, and a single period whose difference
        looks reversed is then the scene moving under the camera rather than the
        stream changing its phase."""
        candidate = 0
        delta = self._pika_level_delta(shot)
        if abs(delta) > self.PIKA_LEVEL_MARGIN:
            candidate = 1 if delta > 0 else -1

        if self._pika_orientation is None:
            if candidate:
                self._pika_orientation = candidate
                self._pika_contradictions = 0
            return

        expected = (-self._pika_orientation if self._pika_alternates
                    else self._pika_orientation)
        if candidate == 0 or candidate == expected:
            self._pika_orientation = expected
            self._pika_contradictions = 0
        elif not self._pika_alternates and candidate == -self._pika_orientation:
            # The first observed flip is what says the run alternates at all.
            self._pika_alternates = True
            self._pika_orientation = candidate
            self._pika_contradictions = 0
        else:
            self._pika_contradictions += 1
            if self._pika_contradictions >= self.PIKA_PHASE_REASSERT_FRAMES:
                # Sustained disagreement is a real phase change — a new preset,
                # a different exposure, or the unit itself putting its buffers
                # in another order. Follow it and start learning again.
                self._pika_orientation = candidate
                self._pika_alternates = False
                self._pika_contradictions = 0
            else:
                self._pika_orientation = expected

    def _pika_left_slot(self, shot: PikaPreview) -> tuple[int, str]:
        """Which of a labelled period's two device slots goes in the top pane,
        and what the panes may therefore be called.

        Two different exposure slots are the Pika's two IR cameras, not a lit
        and an unlit half of one: every period carries one buffer per camera,
        and the BENCH-08 cover test darkened every bit0 buffer when the left
        lens was covered, so bit0 - the lower slot - is the left camera. The
        lower slot takes the top pane every period, whichever half arrived
        first, and no level evidence is consulted, because "the darker half"
        is not even a question when the halves are two viewpoints of the same
        scene.

        The same slot stamped on both buffers is not a stereo pair; that keeps
        the old reasoning. The slot the device stamped a buffer with is the
        part of a period that does not move; which arrival slot it turns up in
        is the part that does, 108 times in the 210 measured periods. So the
        top pane takes a slot rather than the first buffer to arrive. Until the
        run has pooled enough level evidence to say which slot the light lands
        on, the panes are named by the device's own numbers and ordered by
        them, which is a convention about which pane holds which slot rather
        than a claim about the scene. """
        first, second = shot.slots
        if first != second:
            # Two different exposure slots are the two IR cameras of a stereo
            # pair, and the BENCH-08 cover test pinned bit0 - the lower slot -
            # to the left lens, so the lower slot is the left camera and takes
            # the top pane every period. No level evidence is consulted: two
            # lit viewpoints have no darker half, and the level between them
            # is noise that moved 108 times in 210 measured periods.
            return min(first, second), "cameras"
        # The same slot on both buffers is not a stereo pair. Fall back to the
        # pooled level vote, then to the device's own numbering.
        dimmer = self._pika_dimmer_slot()
        if dimmer is not None and dimmer in (first, second):
            return dimmer, "level"
        return min(first, second), "slot"

    def _pika_displayed_slots(self) -> tuple[int, int] | None:
        """The device's tag for each pane, top to bottom, or None for a period
        the device did not label."""
        shot = self._pika_shot
        if shot is None or not shot.slots_validated or shot.slots is None:
            return None
        first, second = shot.slots
        left, _ = self._pika_left_slot(shot)
        return left, (second if left == first else first)

    def _stable_pika_pair(self, shot: PikaPreview):
        """The period's two buffers and their difference, in the order the
        preview shows them, and what those panes may be called: "cameras" when
        the period's two exposure slots differ - the Pika's two IR cameras, the
        lower slot the left one - "level" when the darker half is known, "slot"
        when only the device's own numbering is, and "" when neither says
        anything.

        The engine keeps arrival order because that is evidence about the
        stream. The preview does not need that evidence on screen, and leaving it
        there makes the panes trade places whenever the two halves turn up the
        other way round — which on the bench unit is 108 times in 210 periods.
        This only changes what the window shows, and the difference is negated
        along with the swap so that it always reads as the right pane minus the
        left one."""
        if shot.slots_validated and shot.slots is not None:
            left_slot, ordering = self._pika_left_slot(shot)
            if left_slot != shot.slots[0]:
                return shot.second, shot.first, -shot.difference, ordering
            return shot.first, shot.second, shot.difference, ordering
        ordered = "level" if self._pika_orientation is not None else ""
        if self._pika_orientation == -1:
            return shot.second, shot.first, -shot.difference, ordered
        return shot.first, shot.second, shot.difference, ordered

    def _pika_display_images(self):
        """The two arrays for the feeds, and how they are ordered: "cameras"
        when the period's two exposure slots differ, "level" when the darker
        half is known, "slot" when the panes follow the device's own exposure
        numbers, and "" when they are in arrival order. Both halves of the
        period came with it, so switching costs the scanner nothing and needs no
        new frame."""
        if self._pika_shot is None:
            return None, None, ""
        left, right, difference, ordering = self._stable_pika_pair(self._pika_shot)
        other = difference if self.camera_panel.pika_difference.isChecked() else right
        return left, other, ordering

    def _apply_pika_feed_titles(self) -> None:
        """Titles the feeds for what is in them: the two cameras when this
        period's two exposure slots differ, the device's own exposure numbers
        when it labelled this period and the light has not been pinned to one of
        them, darker and brighter once it has, and plain arrival order when
        neither says anything."""
        ordering = "level" if self._pika_orientation is not None else ""
        slots = None
        shot = self._pika_shot
        if shot is not None and shot.slots_validated and shot.slots is not None:
            _, ordering = self._pika_left_slot(shot)
            slots = self._pika_displayed_slots()
        self.camera_panel.set_pika_feed_titles(
            self.camera_panel.pika_difference.isChecked(), ordering, slots)

    def _on_pika_preset(self, preset: str) -> None:
        """Asks the Pika's projector for one of the engine's presets. Preview
        only: what this changes is what the depth camera is shown."""
        if self._pika:
            self._pika_control("illuminate", preset)

    def _on_pika_dark(self) -> None:
        """Puts the Pika's emitters out: the gates to zero, then the modifiers
        and the exposure back to what the unit held before this app asked for
        anything. The engine does this again when the sensor goes away, in case
        this window never gets the chance."""
        if self._pika:
            self._pika_control("dark")

    def _on_pika_exposure(self, value: int) -> None:
        """How long the Pika's depth camera integrates for. The unit takes
        10..3000 in steps of 10, which is what the spin box offers; what it
        holds instead of what it was told is printed."""
        if self._pika:
            self._pika_control("set_exposure", int(value))

    def _on_pika_difference(self) -> None:
        """Switches the second feed over without asking the scanner anything:
        the period's first buffer, its second one and their difference all came
        with the same period."""
        self._show_pika_feeds()

    # --- live 3D reconstruction -------------------------------------------------

    def _discover_live_calibration(self) -> None:
        """Offers the most relevant calibration available, so a live Pika can be
        reconstructed without the user finding the file. The repo's validated
        per-camera fit (`calibrations/pika_per_camera_bench10.json`) comes
        first; the older single-view calibration kept beside the captures is
        the fallback. A calibration already chosen — by an earlier connect or
        by hand — is kept."""
        if self._live_calibration is None:
            candidate = None
            if _DEFAULT_LIVE_CALIBRATION.is_file():
                candidate = _DEFAULT_LIVE_CALIBRATION
            else:
                try:
                    import pika_preview
                    candidate = (_PROJECT_ROOT / "captures" / "m4"
                                 / pika_preview.CALIBRATION_NAME)
                except ImportError:
                    # No analysis tools on this machine: there is nothing to
                    # offer, but the window still works and the user can load
                    # one by hand.
                    candidate = None
            if candidate is not None and candidate.is_file():
                self._live_calibration = candidate
        self._show_live_calibration()

    def _show_live_calibration(self) -> None:
        """Tells the panel which calibration live 3D would use, and its status,
        so a calibration that was never validated says so before a cloud does."""
        path = self._live_calibration
        status = ""
        calibration = None
        if path is not None:
            try:
                calibration = json.loads(path.read_text())
                status = calibration.get("status", "") or ""
            except (OSError, ValueError):
                status = ""
        self.camera_panel.set_pika_calibration(str(path) if path else None, status)
        # The distance gauge's bands over a Pika have to be the calibration's
        # ranges: the POP 4 preset bands it may still be wearing say where a
        # different scanner works, which reads as a fact about this one.
        gauge = self.viewport.gauge
        bands = None
        try:
            import pika_preview
            bands = pika_preview.gauge_bands(calibration)
        except ImportError:
            bands = None
        if bands is not None:
            gauge.set_bands(bands[0], bands[1])
            gauge.setToolTip(bands[2])
        else:
            gauge.setToolTip("No Pika calibration to take ranges from: the "
                             "bands shown are POP 4 presets and say nothing "
                             "about this scanner.")

    def _on_pika_calibration(self) -> None:
        """Lets the user pick the depth_calibration.json to reconstruct with.
        The one offered automatically is beside the captures it was fitted on;
        a different target at a different distance needs its own."""
        start = str(self._live_calibration or _PROJECT_ROOT)
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a Pika depth calibration", start,
            "Depth calibration (depth_calibration.json *.json);;Any file (*)")
        if path:
            self._live_calibration = Path(path)
            self._show_live_calibration()

    def _on_pika_live_toggled(self, on: bool) -> None:
        """Starts or stops reconstructing the arriving periods. Stopping keeps
        the last cloud as an ordinary model, so what was built while it ran is
        not thrown away with the switch."""
        if not self._pika:
            self._stop_live(keep=False)
            self.camera_panel.pika_live.setChecked(False)
            return
        if on:
            if self._live_calibration is None and not self._live_stereo:
                self.camera_panel.pika_live.setChecked(False)
                self.camera_panel.show_pika_live("load a calibration first")
                return
            self._live_recon_active = True
            self._live_periods.clear()
            self._live_period_slots.clear()
            self._live_sent = None
            self._debug_log.new_session()
            # One colour frame for this session's log, grabbed on its own
            # thread: see _grab_session_color for why it is one and not a stream.
            self._grab_session_color()
            # A fresh session gets a fresh temporal gate: the depth history a
            # previous session built must not judge this one's first jobs.
            self.live_reset_temporal.emit()
            self._live_seen = 0
            self._live_recon_busy = False
            self._live_framed = False
            self._last_live_recon = 0.0
            self.camera_panel.show_pika_live("gathering periods…")
        else:
            self._stop_live(keep=True)

    def _on_live_stereo_toggled(self, on: bool) -> None:
        """Switches what a live session reconstructs: line-stereo across the
        two cameras (on) or the fan calibration (off). It takes effect on the
        next job - the periods on hand are (slot0, slot1) pairs either way,
        so nothing gathered is wasted by the switch."""
        self._live_stereo = on
        if on and self._pika:
            # Stereo needs no fan calibration, so the live button's
            # "load a calibration first" gate does not apply while it is on.
            self.camera_panel.pika_live.setEnabled(True)
        if self._live_recon_active:
            self.camera_panel.show_pika_live(
                "live reconstruction: "
                + ("line-stereo" if on else "fan calibration"))

    def _stop_live(self, keep: bool) -> None:
        """Stops accumulating and drops any result still on its way (the token
        moves, so the worker's answer is ignored). With keep, the last cloud is
        kept as a model."""
        self._live_recon_active = False
        self._live_periods.clear()
        self._live_period_slots.clear()
        self._live_sent = None
        self._live_seen = 0
        self._live_token += 1
        if keep:
            self._keep_live_frame()

    def _keep_live_frame(self) -> None:
        """Turns the last live cloud into an ordinary model, so the existing
        inspection, isolation and export work on it. It carries the preview's
        scale warning, because it is exactly as provisional as that warning."""
        if self._live_cloud is None:
            return
        import pika_preview  # as above: the offline tools, imported on use
        points, colors, normals, _fit = self._live_cloud
        name = f"Live Pika {time.strftime('%H:%M:%S')}"
        model = ScanModel(
            name,
            {"Model name": name,
             "Scanner": "Pika live reconstruction",
             "Rendering state": "Raw",
             "Rendering frames": str(self._live_observations),
             "Points": f"{len(points):,} reconstructed",
             "Scan settings": (f"calibration {self._live_calibration}"
                               if not self._live_stereo
                               else "embedded stereo rig")},
            points, colors, normals,
            warning=pika_preview.PREVIEW_WARNING)
        self.model_panel.add_model(model)

    def _live_illumination(self) -> dict:
        """The device's current settings, in the shape a summary reports them,
        so reconstruct can compare them with the calibration's and refuse a
        scene taken at different settings. The read-back is the device's own
        answer, not what this app asked for: a write it refused must not be
        passed off as one it took."""
        state = self._pika_state
        read_back = state.get("illumination") or []
        return {
            "preset": state.get("preset"),
            "as_read_back": {str(int(prop)): int(value) for prop, value in read_back},
        }

    def _pika_recon_pair(self, shot: PikaPreview):
        """The period's two buffers ordered (ambient, lit) for reconstruction,
        the device's tags for those buffers when it gave any, and - when they
        cannot be ordered - why not.

        A tagged period is ordered by its tags, by size, exactly as
        `pika_replay.observations` labels every recording the calibrations
        are fitted from: "the tag is a statement about the stream rather
        than an inference from the scene", and the larger slot tag names
        the lit buffer. Nothing about the scene's levels may override
        that. Measured on a logged live run: both halves carry the
        projector's pattern (the slots differ by exposure, not by light),
        so the pattern's delta flips sign period to period - 11 of 16
        periods disagreed with the tag - and ordering by levels or by a
        pooled darkness vote feeds the engine backwards periods.
        Backwards periods are not merely empty: the fan fit inverts into
        thousands of behind-asymptote samples, which is exactly what the
        logged run produced, while the same frames ordered by tag
        reconstruct to a coherent (if out-of-range) ~160 mm. The
        calibration was fitted under this rule; it belongs to the
        calibration, and guessing against it is guessing against it.

        An unlabelled period is the only one whose levels get a say: this
        period's own pattern delta first, then the orientation the levels
        learned, then refusal. A guessed order is a subtracted pattern.
        """
        tags = (shot.slots if (shot.slots_validated and shot.slots is not None)
                else None)
        if tags is not None and tags[0] != tags[1]:
            # Larger tag is the lit buffer, whatever arrived first and
            # whatever the levels say - the offline labeler's rule, and
            # the one every calibration was fitted under.
            if tags[1] > tags[0]:
                return (shot.first, shot.second), tags, None
            return (shot.second, shot.first), (tags[1], tags[0]), None
        delta = self._pika_level_delta(shot)
        if abs(delta) > self.PIKA_LEVEL_MARGIN:
            # delta > 0 says the second buffer carries the pattern.
            if delta > 0:
                return (shot.first, shot.second), tags, None
            return (shot.second, shot.first), None, None
        if self._pika_orientation == 1:
            return (shot.first, shot.second), None, None
        if self._pika_orientation == -1:
            return (shot.second, shot.first), None, None
        return None, None, "arrival"

    def _offer_live_reconstruct(self, shot) -> None:
        """Keeps a confidently-ordered period and, when enough have gathered
        and none is in flight, sends them to the worker.

        Only a period that can be ordered at all is kept: a tagged period
        by its tags (larger tag lit - the rule the calibrations were
        fitted under, see `_pika_recon_pair`), an unlabelled one by its
        own pattern levels or the orientation they learned. A period with
        no order at all is skipped, not reversed. One job at a time: a
        period that arrives while one runs is kept for the next, never
        queued behind it."""
        if not _LIVE_RECON_JOBS:  # bench diagnostic, see panels.py's note
            return
        if not self._live_recon_active:
            return
        if self._live_calibration is None and not self._live_stereo:
            return
        self._live_seen += 1
        pair, tags, why = self._pika_recon_pair(shot)
        if pair is None:
            self._note_live_rejected(shot, why)
            return
        if self._live_stereo and (tags is None or tags[0] == tags[1]):
            # Stereo averages each exposure slot into one camera's view, so
            # a period whose two buffers are not two different slots has no
            # camera identity to average: its order was guessed from levels,
            # and a guessed half blended into the averages is the zero-lag
            # view that matches nothing (measured on the 2026-12-07 burst:
            # tag-blended views column-lag 0 px, slot-ordered 217 px).
            self._note_live_rejected(shot, "stereo-slot")
            return
        darker, lit = pair
        self._live_periods.append((darker.copy(), lit.copy()))
        self._live_period_slots.append(tags)
        if self._live_recon_busy or len(self._live_periods) < self.LIVE_RECON_MIN_PERIODS:
            return
        now = time.perf_counter()
        if now - self._last_live_recon < self.LIVE_RECON_GAP_S:
            return
        self._last_live_recon = now
        self._live_recon_busy = True
        self._live_token += 1
        # The tape reading is read once per job, at the moment the job is
        # sent: what the log says the job ran with is what it ran with.
        tape = self.camera_panel.pika_tape_mm()
        # Per-camera routing, when the whole batch was ordered by the
        # device's own buffer tags: `_pika_recon_pair` then puts the larger
        # tag's buffer second in every period, so the difference is
        # bit1-minus-bit0 everywhere and the engine can route each camera's
        # lines on its own (see LiveReconstructWorker.reconstruct). A batch
        # with any level-ordered period keeps the merged difference: its
        # buffers' camera identities are a guess, and routing a guess is
        # worse than not routing.
        slots = list(self._live_period_slots)
        if self._live_stereo:
            # Line-stereo: no calibration and no per-camera routing. Every
            # stored period is slot-ordered (the check above), so the pairs
            # are (slot0, slot1) - the two cameras - and the worker averages
            # each side into one view to match across the rig baseline.
            # 0 on the knob is Auto: the worker picks the floor per scene
            # (pika_floor). Normalised here so 0 never reaches the engine -
            # a floor of 0 would trace everything.
            floor = self.camera_panel.pika_stereo_floor()
            sent_floor = None if floor <= 0 else floor
            dedup = self.camera_panel.pika_track_dedup()
            self._live_sent = (list(self._live_periods), slots,
                               "embedded stereo rig", tape, sent_floor, dedup,
                               self._pika_state.get("preset"))
            self.live_stereo_requested.emit(self._live_token,
                                            list(self._live_periods),
                                            sent_floor, dedup)
            return
        camera_bits = None
        if slots and all(s is not None and s[0] != s[1] for s in slots):
            camera_bits = [0, 1]
        self._live_sent = (list(self._live_periods),
                           slots,
                           str(self._live_calibration), tape, None, None,
                           self._pika_state.get("preset"))
        self.live_reconstruct_requested.emit(
            self._live_token, list(self._live_periods), str(self._live_calibration),
            self._live_illumination(), tape, camera_bits)

    def _note_live_rejected(self, shot, why_not: str) -> None:
        """Says, while still gathering, why the arriving periods are not being
        used — so a stream that will never reconstruct says so instead of sitting
        on "gathering periods…". A period is only usable once the app has settled
        which half carries the projected line pattern, which needs the projector
        putting a real pattern on one half. Only spoken while there is nothing to
        show yet, so it never overwrites a cloud or a real result. The reason is
        logged whatever is shown: "almost always warns" is only debuggable if
        the reasons are countable.
        """
        if self._live_periods:
            return
        if abs(self._pika_level_delta(shot)) <= self.PIKA_LEVEL_MARGIN:
            why = ("neither half of the frame carries a clear line pattern — is "
                   "the projector on, and bright enough at this exposure?")
        elif why_not == "slot":
            why = ("the lines are there but the app has not yet settled which "
                   "half is the lit one — give it a few more periods")
        elif why_not == "stereo-slot":
            why = ("the lines are there, but this period's two buffers are not "
                   "two different exposure slots - line-stereo averages slots, "
                   "and a guessed half would blend the two cameras together")
        else:
            why = "cannot tell the lit half from the ambient one"
        self._debug_log.log_note(why, seen=self._live_seen)
        self.camera_panel.show_pika_live(
            f"gathering periods… {len(self._live_periods)}/"
            f"{self.LIVE_RECON_MIN_PERIODS} usable of {self._live_seen} seen — {why}")

    def _on_live_reconstructed(self, token, preview, seconds: float) -> None:
        """A reconstruction came back. If it is for the stream still showing,
        it replaces the live cloud; a result for one that has moved on or
        stopped is dropped. The camera is framed on the first cloud and left
        where the user put it after, so a reconstruction does not spin the view.

        The warning, the point count and the geometry on screen all describe
        this one result. An empty result therefore takes the previous cloud
        down as well as putting the reason up: a stale cloud sitting under a
        "nothing reconstructed" warning is the contradiction that reads as a
        bug. And a cloud that did come back takes down whatever warning an
        earlier empty result left there, carrying the preview's own scale
        caveat in its place."""
        self._live_recon_busy = False
        if token != self._live_token or not self._live_recon_active:
            return
        # The cloud's cadence, from the arrivals the 3D view actually sees,
        # over the window rather than between two: same burst problem.
        self._live_arrivals.append(time.perf_counter())
        rate = self._window_rate(self._live_arrivals)
        if rate is not None:
            self._live_rate = rate
            self._live_fps.setText(f"3D: {self._live_rate:.1f}/s")
        if self._live_sent is not None:
            sent_periods, sent_slots, sent_calibration, sent_tape, \
                sent_floor, sent_dedup, sent_preset = self._live_sent
            self._debug_log.log_result(sent_periods, sent_calibration,
                                       preview, seconds, slots=sent_slots,
                                       tape=sent_tape,
                                       # The floor the job actually ran
                                       # with: Auto resolves to a number
                                       # inside the preview, and the log
                                       # should say that number, not the
                                       # knob's 0.
                                       stereo_floor=(preview.get("result")
                                                     or {}).get(
                                                         "stereo_floor",
                                                         sent_floor),
                                       stereo_dedup=sent_dedup,
                                       illumination=sent_preset,
                                       color=self._pika_color_jpeg)
        cloud = preview.get("cloud")
        if cloud is None:
            warning = preview.get("warning") or "Nothing reconstructed."
            self._live_cloud = None
            self.viewport.clear_cloud("Nothing reconstructed")
            self.viewport.show_warning(warning)
            # A refusal that inverted everywhere outside the calibrated
            # range still measured a distance: the estimates are not
            # points - the calibration promises nothing off the
            # distances it was fitted at - but a gauge sitting blank
            # while the scanner looks at a wall 20 mm short of its
            # floor is the gauge lying by silence. Feed it the depths
            # it has; the bands say in their own colour that the
            # number sits outside them.
            estimates = (preview.get("result") or {}).get("depth_estimates")
            if estimates:
                self.viewport.gauge.set_distances(
                    np.asarray(estimates, dtype=float), None)
            else:
                self.viewport.gauge.set_distances(None)
            self._points.setText("Points: 0")
            self.camera_panel.show_pika_live(warning)
            return
        points, colors, normals, _fit = cloud
        self._live_cloud = cloud
        self._live_observations = (preview.get("summary") or {}).get("observations", 0)
        self.viewport.show_cloud(points, colors, normals, frame=not self._live_framed)
        self._live_framed = True
        # A cloud replaces the warning an earlier empty result left up: the
        # banner and the points on screen have to describe the same result.
        self.viewport.show_warning(preview.get("warning") or "")
        self._points.setText(f"Points: {len(points):,}")
        # The distance gauge takes the same two statistics off this cloud
        # that it takes off a POP 4 depth image: a histogram of every
        # distance, and the middle of the view for the marker. The bands
        # come from the calibration the cloud was made with, not from the
        # POP 4 preset the gauge still shows before the first cloud lands.
        gauge = self.viewport.gauge
        bands = preview.get("gauge_bands")
        if bands is not None:
            gauge.set_bands(bands[0], bands[1])
            gauge.setToolTip(bands[2])
        gauge.set_distances(preview.get("gauge_distances"),
                            preview.get("gauge_centre_mm"))
        status = (f"{len(points):,} points from {self._live_observations} periods "
                  f"in {seconds:.2f}s")
        # A thin cloud is not the same as a complete one. When most traced
        # positions fell outside the calibrated range the patch on screen is
        # only the sliver that inverted inside it — say so, so a couple of
        # surviving lines is not mistaken for the whole wall, and the user
        # knows to move back toward the distance the calibration was fitted for.
        result = preview.get("result") or {}
        out_of_range = (result.get("counts") or {}).get("out-of-range", 0)
        if out_of_range > len(points):
            status += (f" — {out_of_range:,} positions fell outside the "
                       f"calibrated range: move the target back toward the "
                       f"distance this calibration was fitted for")
        self.camera_panel.show_pika_live(status)

    def _on_live_recon_failed(self, token, reason: str) -> None:
        """The worker could not run the reconstruction at all — a period of the
        wrong shape, a calibration it could not read. Says so and stays ready."""
        self._live_recon_busy = False
        if token != self._live_token or not self._live_recon_active:
            return
        if self._live_sent is not None:
            sent_periods, sent_slots, sent_calibration = self._live_sent[:3]
            self._debug_log.log_failure(sent_periods, sent_calibration, reason,
                                        slots=sent_slots,
                                        color=self._pika_color_jpeg)
        self.camera_panel.show_pika_live(f"reconstruction failed: {reason}")

    def _open_live_debug_log(self) -> None:
        """Opens the live reconstruction debug log folder.

        The folder exists only once something has been logged - an app that
        never reconstructed leaves no folder behind - so with nothing logged
        this says so rather than opening an empty directory. The session's
        README states what the files are and how to replay them."""
        directory = self._debug_log.session_dir
        if self._debug_log.last_error:
            self.statusBar().showMessage(
                f"debug log: {self._debug_log.last_error}", 8000)
            return
        if directory is None:
            self.statusBar().showMessage(
                "debug log: nothing logged yet - start a live "
                "reconstruction", 5000)
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    #: The most points offered to the colour overlay. It only has to cover
    #: the object on a preview-sized image; the rest is wasted work.
    AR_MAX_POINTS = 40_000

    def _draw_on_the_camera(self, frame) -> None:
        """Puts the scan's points over the colour camera's view.

        The points are projected through the scanner's own factory
        calibration, so they land on the object they were measured from.
        That is what makes the overlay worth looking at: where it sits off
        the object, the scan is off too."""
        preview = self.camera_panel.rgb_view
        if not self.camera_panel.ar_button.isChecked() or self._color_calibration is None:
            return
        # The model where there is one, so the overlay shows what has been
        # built up rather than only the newest look at it.
        cloud = self._fused[0] if self._fused is not None else frame.points
        if cloud is None or not len(cloud):
            preview.set_overlay(None, (0, 0))
            return
        step = max(len(cloud) // self.AR_MAX_POINTS, 1)
        try:
            pixels, landed = engine.project_to_color(cloud[::step], self._color_calibration)
        except (ValueError, OSError) as exc:
            print(f"the colour overlay failed: {describe(exc)}", file=sys.stderr, flush=True)
            self.camera_panel.ar_button.setChecked(False)
            return
        size = (self._color_calibration["width"], self._color_calibration["height"])
        preview.set_overlay(pixels[landed], size)

    def _without_speckle(self, cloud: tuple) -> tuple:
        """The model with the stray points taken out. A scan leaves specks
        hanging in mid-air where the depth was a bad match, and they would
        otherwise be fitted and meshed along with the object."""
        try:
            cleaned = engine.remove_speckle(*cloud, radius_mm=self.SPECKLE_RADIUS_MM,
                                            share=self.SPECKLE_SHARE)
        except BaseException as exc:
            print(f"could not remove the speckle: {describe(exc)}", file=sys.stderr,
                  flush=True)
            return cloud
        dropped = len(cloud[0]) - len(cleaned[0])
        if not len(cleaned[0]):
            print("every point looked like speckle; keeping the cloud as it was",
                  file=sys.stderr, flush=True)
            return cloud
        print(f"removed {dropped:,} stray points of {len(cloud[0]):,}", flush=True)
        if dropped:
            self.viewport.show_toast(f"Removed {dropped:,} stray points", 4000)
        return cleaned

    def _on_live_mesh(self, on: bool) -> None:
        """Turning live meshing off puts the cloud back, since the rough
        surface on screen is no longer being kept up to date."""
        if on:
            self._last_live_mesh = 0.0  # one straight away, if there is enough
            return
        self.viewport.show_surface(None, None, None)
        model = self.model_panel.current_model()
        if self._state is ScanState.IDLE and model is not None and model.surface is not None:
            self._show_surface(model)

    def _offer_live_mesh(self) -> None:
        """Melts a rough surface mid-scan, now and then.

        It shows what has been covered while there is still time to go back
        over what has not. It is not free: the reconstruction holds the same
        lock the fusion does, so each one is frames not merged. Hence a
        coarse voxel and a gap between them, and never while one is already
        being built."""
        if (not self.live_mesh_action.isChecked() or self._meshing
                or self._fusion_worker is None):
            return
        fusion = self._fusion_worker._fusion
        if fusion is None or fusion.views < self.LIVE_MESH_LEAST_VIEWS:
            return
        now = time.perf_counter()
        if now - self._last_live_mesh < self.LIVE_MESH_GAP_S:
            return
        self._last_live_mesh = now
        self._meshing = True
        # None for the model: mid-scan there is no finished scan to hang a
        # surface on, and this one is a look at progress rather than a
        # result to keep.
        self.surface_requested.emit(None, tuple(self._intrinsics),
                                    self.LIVE_MESH_VOXEL_MM)

    def _offer_to_fusion(self, frame) -> None:
        """Hands the fusion this frame, unless it is still on the last one."""
        if self._fusing or not len(frame.points):
            return
        self._fusing = True
        self._offered += 1
        step = max(math.ceil(len(frame.points) / self.FUSION_MAX_POINTS), 1)
        self.fuse_requested.emit(frame.points[::step], frame.colors[::step],
                                 frame.normals[::step], frame.depth_mm)

    def build_surface(self) -> None:
        """Builds a surface over the model and shows it.

        A scan taken here is melted out of its own depth views, which is the
        better answer where they exist: the views record where the scanner
        looked and saw nothing, so holes stay holes. A cloud opened from a
        file has no views, so one surface is fitted through its points
        instead."""
        model = self.model_panel.current_model()
        if model is None or model.points is None:
            return
        if self._meshing:
            # A live surface is being melted. Saying so beats a button that
            # looks pressed and does nothing.
            self.viewport.show_toast("Still melting the last surface — try again in "
                                     "a moment", 4000)
            return
        if model.surface is not None:  # built already; just show it again
            self._show_surface(model)
            return
        self._meshing = True
        self._update_rea_tools()
        if model.intrinsics:
            self.viewport.show_toast("Building the surface from the scan's depth views…",
                                     120_000)
            self.surface_requested.emit(model, tuple(model.intrinsics),
                                        self.SURFACE_VOXEL_MM)
        else:
            self.viewport.show_toast("Fitting a surface through the points…", 120_000)
            self.cloud_surface_requested.emit(model, self.CLOUD_SURFACE_DETAIL,
                                              self.CLOUD_SURFACE_TRIM)

    def _on_surface_ready(self, surface, model) -> None:
        self._meshing = False
        self._update_rea_tools()
        if model is None:
            # A live surface: shown while the scan runs, and kept by
            # nothing. The finished surface is built again at the end, at
            # the detail the scan deserves.
            #
            # One asked for mid-scan can arrive after the scan has ended,
            # and must not then be laid over the finished model — the rough
            # surface would stand in for the real one.
            stale = (self._state is ScanState.IDLE
                     or not self.live_mesh_action.isChecked())
            if surface is not None and len(surface[2]) and not stale:
                self.viewport.show_surface(*surface)
            return
        if surface is None:
            self.viewport.show_toast("No surface could be built from this scan", 6000)
            print("no surface could be built", file=sys.stderr, flush=True)
            return
        model.surface = surface
        print(f"{model.name}: surface of {len(surface[2]):,} triangles over "
              f"{len(surface[0]):,} vertices", flush=True)
        if self.model_panel.current_model() is model:
            self._show_surface(model)

    def _show_surface(self, model) -> None:
        vertices, normals, indices = model.surface
        self.viewport.show_surface(vertices, normals, indices)
        self.viewport.show_toast(f"{len(indices):,} triangles", 4000)

    def _on_model_ready(self, model, display, fit: dict) -> None:
        self._fusing = False
        if model is None:
            # The frame would not sit on the model. Say so, and carry on:
            # the next one may well align.
            self._tracking.setText(f"Tracking: {self._tracked}/{self._offered}")
            return
        self._tracked += 1
        self._fused = model
        self._tracking.setText(f"Tracking: {self._tracked}/{self._offered}")
        if self._state is not ScanState.IDLE:
            self.viewport.show_cloud(*display, frame=self._tracked == 1)
            self._points.setText(f"Points: {len(model[0]):,}")

    def _on_fusion_failed(self, message: str) -> None:
        self._fusing = False
        print(f"fusion failed: {message}", file=sys.stderr, flush=True)
        self.viewport.show_toast(f"Fusion failed: {message}", 6000)
        self.fusion_action.setChecked(False)

    def _show_coverage(self, frame) -> None:
        """Reports how much of the depth camera got a distance, and says so
        when the scanner is getting too little to scan with."""
        points = len(frame.points)
        self._coverage.setText(f"Coverage: {np.mean(frame.depth_mm > 0):.1%}")
        if points >= self.TOO_FEW_POINTS:
            self._low_coverage = 0
            self.viewport.show_warning("")
            return
        self._low_coverage += 1
        if self._low_coverage == self.LOW_COVERAGE_FRAMES:
            near, far = self.scan_panel.preset.scale_mm
            self.viewport.show_warning(
                f"Only {points:,} points a frame. Check that the object is {near}–{far} mm "
                f"away — the distance this scan setting looks in — and that it is not too "
                f"dark or too shiny for the scanner's pattern to show on it. A longer depth "
                f"exposure often helps."
                if self._pop4 else f"Only {points:,} points a frame.")

    def _on_frame_missed(self, reason: str) -> None:
        self._in_flight = False
        if self._state is ScanState.IDLE:
            # Only aiming: a dropped frame costs nothing, so keep looking
            # rather than giving up on the preview.
            self._keep_previewing()
            return
        self._missed += 1
        if self._missed >= self.MAX_MISSED_FRAMES:
            self._on_failed(f"no frames from the POP 4 ({reason})")
        elif self._streaming:
            self._request_frame()

    def _on_failed(self, message: str) -> None:
        self._in_flight = False
        print(f"capture failed: {message}", file=sys.stderr, flush=True)
        self.scan_panel.cancel()
        self.viewport.show_toast(f"Capture failed: {message}", 6000)

    def _on_completed(self) -> None:
        self._scans += 1
        name = f"Scan {self._scans:02d}"
        panel = self.scan_panel
        frame = self.last_frame
        fused = self._fused
        points = fused[0] if fused is not None else (frame.points if frame is not None else None)
        properties = {
            "Model name": name,
            "Scanner": panel.device.currentText(),
            "Rendering state": "Raw",
            "Rendering frames": str(self.frames),
            "Points": (f"{len(points):,} fused from {self._tracked} frames"
                       if fused is not None else
                       f"{len(points):,} in the last frame" if points is not None else "—"),
            "Scan settings": f"{panel.accuracy.currentText()} · "
                             f"{panel.tracking.currentText()} tracking · "
                             f"{panel.object_type.currentText()}",
        }
        if fused is not None:
            fused = self._fused = self._without_speckle(fused)
            points = fused[0]
            properties["Points"] = f"{len(points):,} fused from {self._tracked} frames"
        # The cloud already on screen becomes the model: the frames fused
        # together, or the last frame alone when fusion was off.
        if fused is not None:
            model = ScanModel(name, properties, *fused, intrinsics=self._intrinsics)
        elif frame is not None:
            model = ScanModel(name, properties, frame.points, frame.colors, frame.normals)
        else:
            model = ScanModel(name, properties)
        self._shown_model = model  # already on screen: no need to draw it again
        self.left.setCurrentWidget(self.model_panel)
        self.viewport.set_stage(scanning=False)
        if model.points is None:
            self.viewport.clear_cloud(f"{name}: no frames captured")
        elif fused is not None:
            # While scanning the viewport was given a cloud already thinned
            # for it; hand it the whole model now, so that what it draws is
            # a thinning of the model a fit will be measured against and the
            # two line up point for point. Before listing the model, which
            # selects it and tints its points.
            self.viewport.show_cloud(*fused)
        self.model_panel.add_model(model)
        self._clear_live_view()
        shape = points.shape if points is not None else "none"
        print(f"{name} complete: {self.frames} frames, last point cloud {shape}", flush=True)

    def _on_cancelled(self) -> None:
        self._clear_live_view()
        self.viewport.set_frame_count(0)
        self._points.setText("Points: —")
        self._coverage.setText("Coverage: —")
        self.viewport.show_toast("Scan cancelled")
        model = self.model_panel.current_model()
        if model is None:
            self.viewport.clear_cloud("The live point cloud appears here")
            return
        # Back to the models, as they were before the scan began.
        self.left.setCurrentWidget(self.model_panel)
        self.viewport.set_stage(scanning=False)
        self._on_model_changed(model)

    def _clear_live_view(self) -> None:
        self.viewport.show_warning("")
        self.camera_panel.clear_feeds()
        self.viewport.gauge.set_depths(None)
        self.viewport.gauge.set_distances(None)
        self._fps.setText("FPS: —")
        self._live_fps.setText("3D: —")
        self._live_arrivals.clear()
        self._live_rate = 0.0

    # Models and REA: fitting primitives to the selected model and exporting them.

    def _on_model_changed(self, model: ScanModel | None) -> None:
        if self._state is not ScanState.IDLE:
            return  # the live scan has the 3D view
        if model is not None and model is not self._shown_model:
            if model.points is None:
                self.viewport.clear_cloud(f"{model.name}: {model.empty_note}")
            else:
                self.viewport.show_cloud(model.points, model.colors, model.normals,
                                         frame=True)
                self._points.setText(f"Points: {len(model.points):,}")
            self._shown_model = model
        # A recorded capture carries its own warning, and it belongs to the
        # model: looking at another model takes it down. Only the text this put
        # up is taken down — the same label also carries a scanner's own
        # "I cannot drive this device", which a model change has no business
        # erasing.
        note = model.warning if model is not None else ""
        if note:
            self.viewport.show_warning(note)
        elif self.viewport.warning.text() == self._model_note:
            self.viewport.show_warning("")
        self._model_note = note
        self._show_fits()
        self._update_rea_tools()

    def _show_fits(self) -> None:
        """Tints the shown model's points by the primitives fitted to them."""
        model = self.model_panel.current_model()
        if (self._state is ScanState.IDLE and model is not None and model is self._shown_model
                and model.session is not None):
            self.viewport.set_highlight(tint(model.session, self.model_panel.current_primitive()))

    def _update_rea_tools(self) -> None:
        model = self.model_panel.current_model()
        ready = (self._state is ScanState.IDLE and not self._fitting
                 and not self._simplifying and model is not None
                 and model.session is not None)
        self.fit_plane_action.setEnabled(ready)
        self.fit_cylinder_action.setEnabled(ready)
        self.isolate_action.setEnabled(ready)
        self.isolate_action.setText("Isolation" if model is None or model.whole is None
                                    else "Undo isolation")
        # Thinning needs points rather than a fit, and works on an isolated
        # cloud just as on a whole one.
        self.simplify_action.setEnabled(ready and model is not None
                                        and model.points is not None)
        self.simplify_action.setText("Undo simplify" if model is not None
                                     and model.unthinned is not None else "Simplify")
        # Saving wants points, not a fit: a model with no primitives in it
        # is still worth keeping.
        self.export_action.setEnabled(self._state is ScanState.IDLE and model is not None
                                      and model.points is not None)
        # Meshing melts the scan's own depth views together, so it needs a
        # scan taken here. A cloud opened from a file has no views, so one
        # surface is fitted through its points instead.
        can_mesh = ready and not self._meshing and model is not None and model.points is not None
        self.mesh_action.setEnabled(can_mesh)
        self.mesh_action.setToolTip(
            self._mesh_tip if model is None or model.intrinsics else
            "Fits one surface through the points. A scan taken here is built from its "
            "own depth views instead, which keeps the holes the scanner never saw into.")
        self.export_step_action.setEnabled(ready and bool(model.session.primitives))
        self.model_panel.set_busy(self._fitting or self._simplifying)

    def fit(self, kind: str) -> None:
        """Fits a "plane" or a "cylinder" to the selected model's free points."""
        model = self.model_panel.current_model()
        if not self.fit_plane_action.isEnabled() or model is None:
            return
        session = model.session
        job = FitJob(kind, model, session.unclaimed(), self.model_panel.tolerance_mm(),
                     session.next_seed())
        self._fitting = True
        self._update_rea_tools()
        self.viewport.show_toast(f"Fitting a {kind} to {len(job.candidates):,} points…", 60_000)
        self.fit_requested.emit(job)

    def _on_fitted(self, job: FitJob, found, seconds: float) -> None:
        self._fitting = False
        if found is None:
            self.viewport.show_toast(
                f"No {job.kind} found among the {len(job.candidates):,} free points", 5000)
            print(f"no {job.kind} found in {job.model.name} ({seconds:.2f} s)", flush=True)
        else:
            primitive = job.model.session.add(found)
            if self.model_panel.current_model() is job.model:
                self.model_panel.refresh_primitives(select=primitive)
            self.viewport.show_toast(f"{primitive.name}: {primitive.summary()}, "
                                     f"{len(primitive.inliers):,} points", 5000)
            details = ", ".join(f"{key.lower()} {value}" for key, value in primitive.describe())
            print(f"{job.model.name}: {primitive.name} in {seconds:.2f} s: {details}", flush=True)
        self._update_rea_tools()

    def _on_fit_failed(self, job: FitJob, message: str) -> None:
        self._fitting = False
        print(f"fit failed: {message}", file=sys.stderr, flush=True)
        self.viewport.show_toast(f"Fitting failed: {message}", 6000)
        self._update_rea_tools()

    def _remove_primitive(self, primitive) -> None:
        model = self.model_panel.current_model()
        if model is None or self._fitting or primitive not in model.session.primitives:
            return
        model.session.remove(primitive)
        self.model_panel.refresh_primitives()
        self._update_rea_tools()
        self.viewport.show_toast(f"Removed {primitive.name}")

    def export_step(self, path: str | Path | None = None) -> Path | None:
        """Saves the selected model's primitives as a STEP file, asking where
        unless given a path. Returns the file written, or None."""
        model = self.model_panel.current_model()
        if not self.export_step_action.isEnabled() or model is None:
            return None
        if path is None:
            path, _ = QFileDialog.getSaveFileName(
                self, "Export STEP", str(Path.home() / f"{model.name}.step"),
                "STEP files (*.step *.stp)")
            if not path:
                return None
        path = Path(path)
        if path.suffix.lower() not in (".step", ".stp"):
            path = path.with_name(path.name + ".step")
        try:
            written = model.session.export_step(path)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"STEP export failed: {exc}", file=sys.stderr, flush=True)
            self.viewport.show_toast(f"Export failed: {exc}", 6000)
            return None
        count = len(model.session.primitives)
        self.viewport.show_toast(f"Exported {count} primitive{'s' * (count != 1)} to "
                                 f"{written.name}", 5000)
        print(f"{model.name}: exported {count} primitives to {written}", flush=True)
        return written

    def isolate_object(self) -> None:
        """Keeps the object and drops the room around it, or puts it back.

        A scan of something on a desk is mostly desk, with the clutter
        behind it as well: on a real POP 4 scan the object was 28% of the
        points. What is dropped is kept, so this undoes."""
        model = self.model_panel.current_model()
        if model is None or model.points is None:
            return
        if model.whole is not None:  # put it back
            model.points, model.colors, model.normals = model.whole
            model.whole = None
            model.properties["Points"] = f"{len(model.points):,} (isolation undone)"
            self._after_cloud_changed(model, "Isolation undone")
            return
        whole = (model.points, model.colors, model.normals)
        self.setCursor(Qt.CursorShape.WaitCursor)
        try:
            found = engine.isolate(model.points, model.colors, model.normals)
        except (ValueError, OSError) as exc:
            print(f"isolation failed: {describe(exc)}", file=sys.stderr, flush=True)
            self.viewport.show_toast(f"Isolation failed: {exc}", 6000)
            return
        finally:
            self.unsetCursor()
        kept = found["points"]
        if len(kept) == len(whole[0]):
            # The guards decided there was nothing safe to take out.
            self.viewport.show_toast(
                "Nothing to isolate: this scan is one piece, or it is a scan of "
                "the flat surface itself", 6000)
            return
        model.points, model.colors, model.normals = kept, found["colors"], found["normals"]
        model.whole = whole
        share = len(kept) / max(len(whole[0]), 1)
        model.properties["Points"] = (f"{len(kept):,} isolated of {len(whole[0]):,} "
                                      f"({share:.0%})")
        said = ("the surface it stood on and " if found["surface_removed"] else "")
        print(f"{model.name}: isolated {len(kept):,} of {len(whole[0]):,} points "
              f"({share:.0%}); removed {said}{found['pieces'] - 1} loose piece(s)", flush=True)
        self._after_cloud_changed(
            model, f"Kept {len(kept):,} of {len(whole[0]):,} points ({share:.0%})")

    #: The cube edge to offer, as a multiple of the cloud's own spacing:
    #: enough to take a dense scan down to size, and little enough that what
    #: the scanner itself resolved survives the thinning.
    SIMPLIFY_SPACING_MULTIPLE = 3.0
    #: What the dialog will accept, in millimetres. Below a tenth of one there
    #: is nothing to take out of a scan; above a hundred the object goes too.
    SIMPLIFY_MIN_MM = 0.1
    SIMPLIFY_MAX_MM = 100.0

    def simplify_model(self) -> None:
        """Thins the model to one point per cube, or puts the points back.

        A scan holds a point for every pixel the scanner saw, which is far
        more than the surface it describes needs: a POP 4 frame at a metre is
        a quarter of a million points for a wall flat to half a millimetre.
        One point per cube a few times the cloud's own spacing keeps
        everything that spacing could resolve, and makes meshing, fitting and
        saving the scan that much quicker. What was taken out is kept, so
        this undoes."""
        model = self.model_panel.current_model()
        # A model's points, colours and normals are set together — from a
        # frame, from the fusion, or from a file, which is given plain colours
        # and built normals when it carries neither — so having points is
        # enough to have all three.
        if model is None or model.points is None:
            return
        if self._simplifying:
            # One thinning is with the worker. A second would be measured
            # against points that are already on their way out.
            self.viewport.show_toast("Still thinning the last cloud — try again "
                                     "in a moment", 4000)
            return
        if model.unthinned is not None:  # put it back
            model.points, model.colors, model.normals = model.unthinned
            model.unthinned = None
            said = "simplification undone"
            if model.whole is not None:
                # The isolated cloud was picked out of the thinned one, so
                # putting the full cloud back takes that edit with it.
                model.whole = None
                said += ", isolation undone as well"
            model.properties["Points"] = f"{len(model.points):,} ({said})"
            print(f"{model.name}: put back {len(model.points):,} points", flush=True)
            self._after_cloud_changed(model, f"Put back {len(model.points):,} points")
            return
        edge, ok = QInputDialog.getDouble(
            self, "Simplify",
            f"Keep one point per cube of this edge (mm), thinning "
            f"{len(model.points):,} points:",
            self._simplify_voxel_mm(model), self.SIMPLIFY_MIN_MM, self.SIMPLIFY_MAX_MM, 2)
        if not ok:
            return  # nothing asked for, nothing changed
        self._simplifying = True
        self._update_rea_tools()
        self.viewport.show_toast(f"Thinning {len(model.points):,} points to "
                                 f"{edge:g} mm cubes…", 120_000)
        self.simplify_requested.emit(SimplifyJob(model, float(edge)))

    def _simplify_voxel_mm(self, model) -> float:
        """The cube edge to offer: a few times the cloud's own spacing, so
        that pressing return thins a scan without taking out anything its own
        spacing could resolve."""
        try:
            spacing = engine.typical_spacing(model.points)
        except (ValueError, OSError) as exc:
            print(f"the spacing of {model.name} could not be measured: "
                  f"{describe(exc)}", file=sys.stderr, flush=True)
            spacing = 0.0
        span = float(np.ptp(model.points, axis=0).max()) if len(model.points) else 0.0
        if not math.isfinite(spacing) or spacing <= 0.0:
            # Too few points to share a cube for the probe to judge. Take the
            # spacing from how wide the cloud is, and how many points it
            # spreads over: a surface, so the square root.
            spacing = span / max(math.sqrt(len(model.points)), 1.0)
        # A cloud whose points never share a cube answers with the probe's own
        # ten millimetres, which on a small object would take the object
        # itself. Never offer a cube that big a share of what was scanned.
        ceiling = min(self.SIMPLIFY_MAX_MM, span / 20.0) if span > 0.0 else self.SIMPLIFY_MAX_MM
        return float(np.clip(spacing * self.SIMPLIFY_SPACING_MULTIPLE,
                             self.SIMPLIFY_MIN_MM, ceiling))

    def _on_simplified(self, job: SimplifyJob, points, colors, normals,
                       seconds: float) -> None:
        self._simplifying = False
        self._update_rea_tools()
        model = job.model
        before = len(model.points)
        if len(points) == before:
            # Nothing to take out: the points already sit further apart than
            # the cubes asked for. The cloud is left exactly as it was.
            self.viewport.show_toast(
                f"Nothing to take out: at {job.voxel_mm:g} mm these points are "
                "already one to a cube", 6000)
            return
        model.unthinned = (model.points, model.colors, model.normals)
        model.points, model.colors, model.normals = points, colors, normals
        share = len(points) / max(before, 1)
        model.properties["Points"] = (f"{len(points):,} of {before:,} points "
                                      f"({share:.0%}) at {job.voxel_mm:g} mm cubes")
        print(f"{model.name}: thinned {before:,} points to {len(points):,} "
              f"({share:.0%}) at {job.voxel_mm:g} mm cubes in {seconds:.2f}s", flush=True)
        if self.model_panel.current_model() is model:
            self._after_cloud_changed(
                model, f"Kept {len(points):,} of {before:,} points ({share:.0%})")
        else:
            # Another model was chosen while this one was being thinned. It
            # will be drawn as it now is when it is chosen again; say what
            # happened rather than leave the window silent about it.
            self.viewport.show_toast(f"{model.name}: thinned to {len(points):,} points",
                                     5000)

    def _on_simplify_failed(self, job: SimplifyJob, message: str) -> None:
        self._simplifying = False
        self._update_rea_tools()
        print(f"simplify failed: {message}", file=sys.stderr, flush=True)
        self.viewport.show_toast(f"Simplify failed: {message}", 6000)

    def _after_cloud_changed(self, model, said: str) -> None:
        """Puts the view and the fits back in step with a cloud that has
        just been edited."""
        # The fits were measured against the old points, and a surface built
        # from the old cloud no longer describes this one.
        model.session = rea.ReaSession(model.points, model.normals)
        model.surface = None
        self._shown_model = None
        self.model_panel.refresh_primitives()
        self.model_panel._show(self.model_panel.models.currentItem())
        self.viewport.show_cloud(model.points, model.colors, model.normals)
        self._update_rea_tools()
        self.viewport.show_toast(said, 5000)

    # Scans from elsewhere: reading them in and writing them out.

    #: How small a scan has to measure before it is taken to be in metres.
    #: A real scanned object is tens of millimetres across at the least.
    METRES_LOOK_LIKE_MM = 10.0

    def _file_filters(self) -> tuple[str, dict[str, str]]:
        """The save dialog's filters, and which format each one names."""
        formats, by_filter = [], {}
        for name, what, extension, _mesh, _colour in engine.scan_formats():
            text = f"{what} (*.{extension})"
            formats.append(text)
            by_filter[text] = name
        return ";;".join(formats), by_filter

    def open_scan(self, path: str | Path | None = None) -> ScanModel | None:
        """Opens a scan another tool or another scanner wrote.

        Everything the app does after capture — cleaning, meshing, fitting,
        exporting — works on it exactly as on a scan taken here, so a
        scanner All3DScan cannot drive is still a scanner it can work with.
        """
        if path is None:
            path, _ = QFileDialog.getOpenFileName(
                self, "Open scan", str(Path.home()),
                "Scans (*.ply *.obj *.stl *.pcd *.asc *.xyz *.pts *.txt *.p3);;"
                "All files (*)")
            if not path:
                return None
        path = Path(path)
        self.setCursor(Qt.CursorShape.WaitCursor)
        try:
            read = engine.read_scan(str(path))
        except (ValueError, OSError) as exc:
            print(f"opening {path} failed: {describe(exc)}", file=sys.stderr, flush=True)
            QMessageBox.warning(self, "Could not open that scan", str(exc))
            return None
        finally:
            self.unsetCursor()

        points, colors = read["points"], read["colors"]
        normals, triangles = read["normals"], read["triangles"]
        points = self._as_millimetres(path, points, read["extent"])
        if normals is None:
            # The fitting needs a normal per point, and a file need not carry
            # them. Build them from the surface the points already describe.
            normals = self._normals_for(points, triangles)

        self._scans += 1
        name = path.stem or f"Scan {self._scans:02d}"
        low, high = read["extent"]
        size = tuple(round(h - l, 1) for l, h in zip(low, high))
        model = ScanModel(name, {
            "Model name": name,
            "Scanner": f"Opened from {path.name}",
            "Rendering state": "Meshed" if triangles is not None else "Raw",
            "Rendering frames": "—",
            "Points": f"{len(points):,} read from the file",
            "Scan settings": f"{size[0]} × {size[1]} × {size[2]} mm"
                             + (f" · {len(triangles):,} triangles" if triangles is not None else ""),
        }, points, colors if colors is not None else self._plain_colors(points), normals)
        if triangles is not None:
            model.surface = (points, normals, triangles)
        self._shown_model = None
        self.left.setCurrentWidget(self.model_panel)
        self.viewport.set_stage(scanning=False)
        self.model_panel.add_model(model)
        print(f"{name}: opened {len(points):,} points"
              + (f" and {len(triangles):,} triangles" if triangles is not None else "")
              + f" from {path}", flush=True)
        self.viewport.show_toast(f"Opened {len(points):,} points from {path.name}", 5000)
        return model

    def open_pika_capture(self, directory: str | Path | None = None) -> ScanModel | None:
        """Shows what a recorded Pika capture reconstructs to.

        This is a preview of the offline tools' answer, not scanning support:
        the frames were recorded by `tools/pika_capture.py` and the
        reconstruction is `tools/pika_depth.py`'s. It is here because the
        question they leave unanswered is what the traced lines look like as
        one object in three dimensions, and a CSV of depths cannot answer it.

        The warning that comes back with the cloud is part of the result, not
        decoration: the lateral scale has never been measured on the bench, so
        the millimetres across the target are provisional even when its depth
        is right. The model carries that warning, so it is on screen exactly
        as long as that model is what is being looked at.
        """
        if directory is None:
            directory = QFileDialog.getExistingDirectory(
                self, "Open Pika capture", str(Path.home()))
            if not directory:
                return None
        directory = Path(directory)
        self.setCursor(Qt.CursorShape.WaitCursor)
        try:
            # Imported here rather than at the top of the file: these are the
            # offline analysis tools, and the window should start, and be
            # usable, without them.
            import pika_preview

            preview = pika_preview.preview_for_directory(directory)
        except (OSError, ValueError, ImportError) as exc:
            print(f"previewing {directory} failed: {describe(exc)}",
                  file=sys.stderr, flush=True)
            QMessageBox.warning(self, "Could not preview that capture", str(exc))
            return None
        finally:
            self.unsetCursor()

        cloud = preview["cloud"]
        if cloud is None:
            points = colors = normals = None
        else:
            points, colors, normals, _fit = cloud
        self._scans += 1
        name = directory.name or f"Capture {self._scans:02d}"
        model = ScanModel(name, preview["properties"], points, colors, normals,
                          preview=(preview["difference"], preview["overlay"]),
                          warning=preview["warning"],
                          # This capture recorded frames in plenty; it is the
                          # reconstruction that came to nothing, and the line
                          # over the empty 3D view has to say which of the two
                          # it is looking at — now, and every time this model
                          # is chosen again after another one was looked at.
                          empty_note="nothing reconstructed")
        self._shown_model = None
        self.left.setCurrentWidget(self.model_panel)
        self.viewport.set_stage(scanning=False)
        self.model_panel.add_model(model)
        print(f"{name}: Pika preview of {directory} — {preview['status']}"
              + (f", {len(model.points):,} points" if model.points is not None else "")
              + (f", {len(preview['problems'])} problem(s)" if preview["problems"] else ""),
              flush=True)
        self.viewport.show_toast(f"Previewed {name}: {preview['status']}", 5000)
        return model

    def open_pika_stereo_capture(self, directory: str | Path | None = None) -> ScanModel | None:
        """Shows what a two-camera (line-stereo) recording reconstructs to.

        The stereo counterpart of `open_pika_capture`. Where that one
        triangulates a single camera's traced lines against a calibration
        curve, this matches each IR camera's lines against the other's
        across the rig baseline (`pika_preview.preview_for_stereo_directory`,
        which runs `all3dscan_engine.pika_line_stereo`). Stereo is its own
        route - the fan capture's path is left untouched, as M13 requires.
        The warning that comes back with the cloud is part of the result:
        it states the coverage and median depth this recording actually
        reached, so a weak or non-stereo pairing says so on screen.
        """
        if directory is None:
            directory = QFileDialog.getExistingDirectory(
                self, "Open Pika line-stereo capture", str(Path.home()))
            if not directory:
                return None
        directory = Path(directory)
        self.setCursor(Qt.CursorShape.WaitCursor)
        try:
            # Imported here rather than at the top of the file: the window
            # should start, and be usable, without the offline tools.
            import pika_preview

            floor = self.camera_panel.pika_stereo_floor()
            preview = pika_preview.preview_for_stereo_directory(
                directory,
                # 0 on the knob is Auto (pika_floor): the recording's own
                # scene picks the floor.
                min_signal=None if floor <= 0 else floor,
                track_dedup_px=self.camera_panel.pika_track_dedup())
        except (OSError, ValueError, ImportError) as exc:
            print(f"previewing {directory} failed: {describe(exc)}",
                  file=sys.stderr, flush=True)
            QMessageBox.warning(self, "Could not preview that capture", str(exc))
            return None
        finally:
            self.unsetCursor()

        cloud = preview["cloud"]
        if cloud is None:
            points = colors = normals = None
        else:
            points, colors, normals, _fit = cloud
        self._scans += 1
        name = directory.name or f"Capture {self._scans:02d}"
        model = ScanModel(name, preview["properties"], points, colors, normals,
                          preview=(preview["difference"], preview["overlay"]),
                          warning=preview["warning"],
                          empty_note="nothing reconstructed")
        self._shown_model = None
        self.left.setCurrentWidget(self.model_panel)
        self.viewport.set_stage(scanning=False)
        self.model_panel.add_model(model)
        print(f"{name}: Pika line-stereo preview of {directory} \u2014 {preview['status']}"
              + (f", {len(model.points):,} points" if model.points is not None else "")
              + (f", {len(preview['problems'])} problem(s)" if preview["problems"] else ""),
              flush=True)
        self.viewport.show_toast(f"Previewed {name}: {preview['status']}", 5000)
        return model

    def _as_millimetres(self, path: Path, points, extent) -> np.ndarray:
        """Scans are in millimetres here. A file written in metres measures
        a thousand times too small, which is plain enough to see, so ask
        rather than either guessing or leaving a model nothing will fit."""
        low, high = extent
        across = max(h - l for l, h in zip(low, high))
        if not 0 < across < self.METRES_LOOK_LIKE_MM:
            return points
        answer = QMessageBox.question(
            self, "Is this in metres?",
            f"{path.name} measures {across:.3g} across, which is too small for "
            f"millimetres — it was probably written in metres.\n\n"
            f"Scale it by 1000 to millimetres?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        if answer is QMessageBox.StandardButton.Yes:
            print(f"{path.name}: scaled from metres to millimetres", flush=True)
            return points * 1000.0
        return points

    @staticmethod
    def _plain_colors(points) -> np.ndarray:
        """One colour per point for a file that carried none."""
        return np.full((len(points), 3), 200, np.uint8)

    @staticmethod
    def _normals_for(points, triangles) -> np.ndarray:
        """Normals for a file that carried none.

        Fitting a plane or a cylinder needs a direction per point, so a file
        without them would otherwise open into a model nothing will fit.
        They come from the triangles where there are triangles, and
        otherwise from the shape the points themselves describe."""
        if triangles is not None and len(triangles):
            normals = np.zeros((len(points), 3), np.float32)
            corners = points[triangles.astype(np.int64)]
            faces = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
            for corner in range(3):
                np.add.at(normals, triangles[:, corner].astype(np.int64), faces)
            length = np.linalg.norm(normals, axis=1, keepdims=True)
            return np.divide(normals, length, out=normals,
                             where=length > 1e-12).astype(np.float32)
        return engine.estimate_normals(points)

    def save_scan(self, path: str | Path | None = None,
                  format: str | None = None) -> Path | None:
        """Writes the model showing to a file another tool can open."""
        model = self.model_panel.current_model()
        if model is None or model.points is None:
            self.viewport.show_toast("There is no model to save", 4000)
            return None
        filters, by_filter = self._file_filters()
        if path is None:
            path, chosen = QFileDialog.getSaveFileName(
                self, "Save scan as", str(Path.home() / f"{model.name}.ply"), filters)
            if not path:
                return None
            format = format or by_filter.get(chosen)
        path = Path(path)
        keeps_mesh = dict((name, mesh) for name, _w, _e, mesh, _c in engine.scan_formats())
        # A meshed model is saved as its surface wherever the format holds
        # one, and as its points where it does not.
        as_mesh = model.surface is not None and keeps_mesh.get(format or "ply", False)
        if as_mesh:
            vertices, normals, triangles = model.surface
            points, colors = vertices, None
        else:
            points, colors, normals, triangles = (model.points, model.colors,
                                                  model.normals, None)
        self.setCursor(Qt.CursorShape.WaitCursor)
        try:
            written = engine.write_scan(str(path), points, colors=colors, normals=normals,
                                        triangles=triangles, format=format)
        except (ValueError, OSError) as exc:
            print(f"saving {path} failed: {describe(exc)}", file=sys.stderr, flush=True)
            QMessageBox.warning(self, "Could not save that scan", str(exc))
            return None
        finally:
            self.unsetCursor()
        written = Path(written)
        what = (f"{len(triangles):,} triangles" if as_mesh else f"{len(points):,} points")
        print(f"{model.name}: saved {what} to {written}", flush=True)
        self.viewport.show_toast(f"Saved {what} to {written.name}", 5000)
        return written

    # Settings.

    def _on_preset(self, preset) -> None:
        self.viewport.gauge.set_bands(preset.band_edges_mm, preset.scale_mm)
        # The camera panel sends a changed exposure on to the POP 4.
        self.camera_panel.exposure.setValue(preset.exposure_us)
        # The POP 4's depth decoder searches the preset's working distance.
        self._control("set_depth_range", *map(float, preset.scale_mm))
        marker = preset.tracking in ("marker", "globalMarker")
        self.marker_scan.setChecked(marker)
        self.feature_scan.setChecked(not marker)
        self.marker_scan.setEnabled(self.scan_panel.tracking.findData("marker") >= 0)

    # The POP 4: picking it, its lights, exposure and scan mode.

    def _look_for_scanners(self) -> None:
        """Keeps the scanner list up to date with what is on the USB bus,
        including the scanners this cannot drive."""
        try:
            self._other_scanners = [s for s in scanners.plugged_in() if not s.drivable]
        except OSError as exc:  # sysfs unreadable: carry on with what we have
            print(f"looking for scanners failed: {describe(exc)}", file=sys.stderr, flush=True)
            return
        self.scan_panel.show_other_scanners(self._other_scanners)

    def _check_pop4_present(self) -> None:
        self._look_for_scanners()
        present = bool(self._pop4_present())
        self.scan_panel.set_pop4_present(present or self.scan_panel.pop4)
        self._autostart_pika()
        if self._pop4 and self._absent_ticks >= self.ABSENT_LOOKS and not self._connecting:
            # Unplugged between scans, where no capture is running to notice.
            self._on_sensor_lost("it is no longer on the USB bus")
            return
        if (self._pika and not self._connecting
                and self.scan_panel.device.findData("pika") < 0):
            # The Pika went off the bus while it was being looked through. The
            # device list already moved to another entry without asking anyone,
            # so say what happened rather than leave its panel up over a
            # scanner that is not there. A capture running notices for itself.
            self._on_sensor_lost("it is no longer on the USB bus")
            return
        # A scanner just back on the bus re-enumerates for a moment, so wait
        # for a second look before opening it.
        self._present_ticks = self._present_ticks + 1 if present else 0
        self._absent_ticks = 0 if present else self._absent_ticks + 1
        if self._absent_ticks == self.ABSENT_LOOKS:
            # Off the bus long enough to count as unplugged. Whenever it comes
            # back it gets a fresh set of tries, so a replug always reconnects
            # however many times it has been tried before.
            self._reconnects = 0
        wanted = self.scan_panel.pop4 and not self._pop4 and not self._connecting
        if wanted and self._present_ticks >= 2 and self._reconnects < self.MAX_RECONNECTS:
            self._reconnects += 1
            print(f"opening the POP 4 (try {self._reconnects} of "
                  f"{self.MAX_RECONNECTS})", flush=True)
            self._connect_pop4()

    def _on_device(self, key: str) -> None:
        self.camera_panel.set_pop4(False)
        self.scan_panel.set_ready(False)
        self._reconnects = 0
        if key == "pika":
            self._connect_pika()
            return
        self._clear_pika()
        if key == "pop4":
            self._connect_pop4()
            return
        self._connecting = False
        self.viewport.show_warning("")
        if key == "mock":
            self.mock_requested.emit()
            return
        # A scanner this cannot drive. Say what it is and what does work
        # with it, rather than failing to connect to it.
        self._explain_other_scanner(key)

    def _explain_other_scanner(self, key: str) -> None:
        found = next((s for s in self._other_scanners if s.key == key), None)
        if found is None:
            return
        self.scan_panel.set_connection("Cannot scan", ok=False)
        self._connection.setText('<span style="color:#e0a83e">●</span> '
                                 f"{found.vendor} {found.key} — no Linux protocol yet")
        print(f"{found.key} is recognised but cannot be scanned from: {found.label}",
              flush=True)
        self.viewport.show_warning(found.why_not())

    def _connect_pop4(self) -> None:
        self._connecting = True
        self.scan_panel.set_ready(False)
        self._connection.setText('<span style="color:#e0a83e">●</span> '
                                 "Connecting to the POP 4…")
        self.scan_panel.set_connection("Connecting…", ok=False)
        # After an earlier session the scanner may need a reset first, which
        # reboots it: measured at up to a minute and a half.
        self.viewport.show_toast("Connecting to the POP 4… (up to a minute and a half if it "
                                 "has to restart)", 120_000)
        self.pop4_requested.emit()

    def _connect_pika(self) -> None:
        """Opens a Pika to look through. There is no scan to take with it —
        nothing decodes its frames into a surface yet — so the window says so
        now, rather than leaving it to be found out by pressing Scan."""
        self._connecting = True
        self.scan_panel.set_ready(False)
        self._connection.setText('<span style="color:#e0a83e">●</span> '
                                 "Opening the Pika…")
        self.scan_panel.set_connection("Opening…", ok=False)
        self.viewport.show_warning("")
        self.camera_panel.clear_feeds()
        self.camera_panel.set_pika(True, engine.pika_illumination_presets())
        self._reset_pika_order()
        self._apply_pika_feed_titles()
        self.pika_requested.emit()

    def _autostart_pika(self) -> None:
        """What `--pika` asks for: go straight into a live line-stereo session
        on the Pika - stereo reconstruction at floor 25 under the line-mode-0
        pattern - without anyone touching the panel.

        The Pika takes a moment to show on the bus and a moment more to open,
        so this runs from the presence poll and from the open itself and does
        whatever the current state allows:

        - not connected yet and the Pika is on the device list: pick it, which
          starts the open the same way a manual choice does;
        - connected: set the floor, switch to line-stereo, ask for the
          line-mode-0 pattern and start reconstructing. Once - the flag stops
          it re-running on the illumination read-backs `_show_pika` gets after.
        """
        if not self._want_pika_autostart or self._pika_autostarted:
            return
        if self._pika:
            self._pika_autostarted = True
            self.camera_panel.pika_floor_spin.setValue(self.AUTOSTART_PIKA_FLOOR)
            self.camera_panel.pika_live_stereo.setChecked(True)
            preset_at = self.camera_panel.pika_preset.findData("line-mode-0")
            if preset_at >= 0:
                self.camera_panel.pika_preset.setCurrentIndex(preset_at)
                self._on_pika_preset("line-mode-0")
            self.camera_panel.pika_live.setChecked(True)
            floor = self.AUTOSTART_PIKA_FLOOR
            print(f"--pika: live line-stereo started at floor "
                  f"{'Auto (the scene picks its own)' if floor <= 0 else floor}"
                  f" (line-mode-0)", flush=True)
            return
        device_at = self.scan_panel.device.findData("pika")
        if device_at >= 0 and self.scan_panel.device.currentIndex() != device_at:
            self.scan_panel.device.setCurrentIndex(device_at)

    def _clear_pika(self) -> None:
        """Takes the Pika's controls out of the window. Its frames are not scan
        frames and its lights are not the POP 4's, so leaving its panel up over
        another scanner would suggest the two work the same way — and its feed
        captions name the Pika's two buffers rather than a POP 4's depth and
        colour cameras."""
        # The flag goes first and here: a frame still in flight on the GUI
        # thread when the device was switched would otherwise re-apply the
        # Pika's feed captions over the scanner that replaced it. Every caller
        # either already cleared this flag or is clearing it for the scanner
        # that takes the Pika's place, so this only makes it true sooner.
        self._pika = False
        self.camera_panel.set_pika(False)
        self.camera_panel.clear_pika()
        self.camera_panel.set_pop4_feed_titles()
        self.camera_panel.hide_pika_color()
        self._pika_color_jpeg = None
        # Move the counter so a colour grab still in flight from the Pika that
        # is going away drops its frame instead of logging it against whatever
        # scanner replaces this one.
        self._color_session += 1
        self._stop_live(keep=False)
        # The panel's stereo toggle was reset without its signal firing (as
        # the fan one is), so the flag goes with it.
        self._live_stereo = False
        self._pika_shot = None
        self._pika_state = {}
        self._reset_pika_order()

    def _on_sensor_changed(self, settings: dict) -> None:
        self._connecting = False
        self._intrinsics = tuple(settings.get("intrinsics", ()))
        self._color_calibration = settings.get("color_calibration")
        self._pop4 = settings["kind"] == "pop4"
        self._pika = settings["kind"] == "pika"
        if self._pika:
            self._show_pika(settings)
            self._keep_previewing()
            return
        self._clear_pika()
        if self._pop4:
            self._reconnects = 0
            self.viewport.show_warning("")
        self.camera_panel.set_pop4(self._pop4)
        if self._pop4:
            # The lights as the scanner has them; the exposure as the preset asks.
            self.camera_panel.show_controls(settings["lights"],
                                            self.scan_panel.preset.exposure_us)
            self._scan_mode = settings["mode"]
            self.scan_panel.set_mode(self._scan_mode)
            self._control("set_exposure", self.camera_panel.exposure.value())
            self._control("set_depth_range", *map(float, self.scan_panel.preset.scale_mm))
            self.viewport.show_toast(f"POP 4 {settings['serial']} connected: "
                                     f"{settings['backend']}", 5000)
            self._request_frame()  # the cameras come up with the scanner
            print(f"POP 4 {settings['serial']} connected: {settings['backend']}", flush=True)
        self._show_connection(self._pop4, settings.get("serial", ""))
        self.scan_panel.set_ready(True)

    def _show_pika(self, settings: dict) -> None:
        """A Pika is open, to look through and nothing else: its own panel, its
        own feeds, and a window that cannot scan with it.

        The feed captions say what they hold — the two halves of one exposure
        period — because a pane captioned "Depth camera" over a Pika frame would
        promise a distance that is not there. This arrives after every
        illumination control as well as after the open, so only the first of
        them says so out loud."""
        fresh = not self._pika_state
        previous = self._pika_state
        self._pika_state = settings
        if (fresh or previous.get("preset") != settings.get("preset")
                or previous.get("exposure") != settings.get("exposure")):
            # A new light program can change which exposure slot the light
            # lands on, and the projector's settling ramp changes both levels.
            # The device's own slot numbers survive that boundary; what the
            # levels meant by them does not, so the pooling starts again. The
            # same goes for a live reconstruction: periods taken at the old
            # settings are a different experiment from ones taken at the new,
            # so they are dropped rather than pooled across the change.
            self._reset_pika_order()
            self._live_periods.clear()
        self._reconnects = 0
        self.camera_panel.set_pop4(False)
        self.camera_panel.set_pika(True, settings.get("presets", []))
        self.camera_panel.show_pika(settings)
        self._discover_live_calibration()
        self._apply_pika_feed_titles()
        self._connection.setText('<span style="color:#5bbf5b">●</span> '
                                 "Creality Pika connected — preview only")
        self.scan_panel.set_connection("Preview only")
        self.scan_panel.set_ready(False)
        if fresh:
            self._pika_shot = None
            self.camera_panel.clear_feeds()
            self.viewport.show_warning("")
            self.viewport.show_toast(
                f"Pika connected: {settings['backend']} at {settings['fps']} fps — "
                "preview only. Nothing decodes its frames into a surface yet, so "
                "there is no scan to take with it.", 9000)
            print(f"Pika connected: {settings['backend']} at {settings['fps']} fps, "
                  f"{settings['width']}×{settings['height']} — preview only",
                  flush=True)
        self._report_pika_illumination(settings)
        self._request_frame()  # the camera comes up with the scanner
        self._autostart_pika()

    def _report_pika_illumination(self, settings: dict) -> None:
        """What the unit's emitters answered with, in the terminal.

        A gate left lit is the reason this read-back exists at all: a Pika left
        shining hands the next program a lit baseline and calls it ambient. And
        a write the firmware refused looks exactly like one it took from here,
        so the refusals and the properties the unit left off target are said out
        loud rather than left in a dict nobody reads."""
        gates = settings.get("lit_gates", [])
        if gates:
            print("the Pika's projector is lit: gate(s) "
                  f"{', '.join(str(gate) for gate in gates)}", flush=True)
        for prop, reason in settings.get("refusals", ()):
            print(f"the Pika refused property {prop}: {reason}", file=sys.stderr,
                  flush=True)
        for prop, held, wanted in settings.get("unrestored", ()):
            print(f"the Pika holds property {prop} at {held}, not the {wanted} it "
                  f"was asked for", file=sys.stderr, flush=True)
        if settings.get("refusals") or settings.get("unrestored"):
            self.viewport.show_toast("The Pika's firmware did not take some of the "
                                     "illumination settings — the terminal has the "
                                     "property numbers", 7000)

    def _on_open_failed(self, reason: str) -> None:
        self._connecting = False
        if self.scan_panel.pika:
            # A Pika that would not open. Nothing retries behind this one: it is
            # on the bus or it is not, and the device list says which.
            print(f"opening the Pika failed: {reason}", file=sys.stderr, flush=True)
            self.viewport.show_toast(f"Could not open the Pika: {reason}", 8000)
            self._pika = False
            self._clear_pika()
            self._connection.setText('<span style="color:#e0a83e">●</span> '
                                     "Creality Pika not connected")
            self.scan_panel.set_connection("Not connected", ok=False)
            if self.sensor is not None:
                self.scan_panel.device.setCurrentIndex(
                    self.scan_panel.device.findData("mock"))  # back to the stand-in
            return
        print(f"opening the POP 4 failed: {reason}", file=sys.stderr, flush=True)
        if 0 < self._reconnects < self.MAX_RECONNECTS:
            # Lost mid-session and not back yet; _check_pop4_present retries.
            self._show_waiting(reason)
            self.scan_panel.set_ready(self.sensor is not None)
            return
        self.viewport.show_toast(f"Could not open the POP 4: {reason}", 8000)
        if self.sensor is None:
            # The POP 4 is the only scanner there is. Wait for it rather than
            # leaving a window that looks ready to scan nothing.
            self._show_waiting(reason)
            return
        self.viewport.show_warning("")
        self.scan_panel.device.setCurrentIndex(
            self.scan_panel.device.findData("mock"))  # back to the stand-in

    def _on_sensor_lost(self, reason: str) -> None:
        """The scanner went away mid-session. Say so, rather than leaving a
        status bar that claims it is still there, and wait for it to return."""
        pika = self._pika
        self._pop4 = False
        self._pika = False
        self._connecting = False
        # The capture that died never came back through _on_frame and friends,
        # so clear the in-flight flag here: otherwise no later frame is ever
        # asked for and a scan after reconnecting would sit silent.
        self._in_flight = False
        self._reconnects = max(self._reconnects, 1)
        self._present_ticks = self._absent_ticks = 0
        self.camera_panel.set_pop4(False)
        self.camera_panel.depth_view.clear()
        self.camera_panel.rgb_view.clear()
        print(f"the {'Pika' if pika else 'POP 4'} disconnected: {reason}",
              file=sys.stderr, flush=True)
        self.scan_panel.cancel()  # a scan cannot go on without the scanner
        self.scan_panel.set_ready(self.sensor is not None)
        if pika:
            # The engine put its emitters out on the way out; the panel and its
            # captions go back to what another scanner would show.
            self._clear_pika()
            self._show_pika_waiting(reason)
            return
        self._show_waiting(reason)

    def _show_pika_waiting(self, reason: str) -> None:
        """The Pika went away. Nothing reconnects by itself: it is offered in
        the device list only while it is on the bus, so picking it again is how
        it comes back."""
        self._connection.setText('<span style="color:#e0a83e">●</span> '
                                 "Creality Pika disconnected — waiting for it")
        self.scan_panel.set_connection("Disconnected", ok=False)
        self.viewport.show_warning(
            f"The Pika disconnected ({reason}). Its projector was put out on the way "
            f"out, so nothing is left shining; plug it in again and pick it in the "
            f"scanner list to look through it once more.")

    def _show_waiting(self, reason: str) -> None:
        self._connection.setText('<span style="color:#e0a83e">●</span> '
                                 "Revopoint POP 4 disconnected — waiting for it")
        self.scan_panel.set_connection("Disconnected", ok=False)
        self.viewport.show_warning(
            f"The POP 4 disconnected ({reason}). It drops off USB and re-enumerates after "
            f"a session, so this happens; the app reconnects when it comes back. Unplug it "
            f"and plug it in again if it does not.")

    def _show_connection(self, pop4: bool, serial: str = "") -> None:
        if not pop4 and self.sensor is None:
            self._connection.setText('<span style="color:#e0a83e">●</span> '
                                     "No scanner — plug in a POP 4")
            self.scan_panel.set_connection("No scanner", ok=False)
            return
        name = f"Revopoint POP 4 {serial}".rstrip() if pop4 else "Mock depth sensor"
        self._connection.setText(f'<span style="color:#5bbf5b">●</span> {name} connected')
        self.scan_panel.set_connection("Connected")

    def _control(self, name: str, *args) -> None:
        """Has the POP 4 run one of its methods, between captures."""
        if self._pop4:
            self.control_requested.emit(name, args)

    def _pika_control(self, name: str, *args) -> None:
        """Has the Pika run one of its illumination methods, between captures.

        These are preview controls: what they change is what the depth camera is
        shown. There is no scan for them to be part of, and the window keeps the
        scan controls out of reach while a Pika is what is open."""
        if self._pika:
            self.control_requested.emit(name, args)

    def _flash_lights(self) -> None:
        """Turns the scanner's white lights on and off while a scan runs."""
        self._flash_on = not self._flash_on
        self._control("set_light", "fill light", self._flash_on)

    def _update_flashing(self) -> None:
        """The lights flash only while a scan is running with them chosen."""
        wanted = (self._pop4 and self._state is ScanState.SCANNING
                  and self.camera_panel.fill_light_button.isChecked())
        if wanted and not self._flash.isActive():
            self._flash_on = False
            self._flash.start(self.FLASH_MS)
        elif not wanted and self._flash.isActive():
            self._flash.stop()
            if self._flash_on:  # never leave them lit
                self._flash_on = False
                self._control("set_light", "fill light", False)

    def _tune_exposure(self) -> None:
        """Has the scanner try a few exposures and keep the best."""
        if not self._pop4 or self._tuning:
            return
        self._tuning = True
        self.camera_panel.exposure_box.setEnabled(False)
        tries = len(ScanWorker.EXPOSURES)
        self.viewport.show_toast(f"Trying {tries} exposures to see which shows most of the "
                                 f"object, then narrowing onto where it is…", 60_000)
        self.tune_exposure_requested.emit(tuple(map(float, self.scan_panel.preset.scale_mm)))

    def _on_exposure_tuned(self, result: dict) -> None:
        self._tuning = False
        self.camera_panel.exposure_box.setEnabled(self._pop4)
        self._request_frame()  # the sweep had the scanner to itself
        tried = ", ".join(f"{us / 1000:.1f} ms: {points:,}" for us, points in result["tried"])
        if result.get("trouble"):
            print(f"auto exposure: {result['trouble']} on the way, settings skipped",
                  file=sys.stderr, flush=True)
        if "error" in result:
            print(f"auto exposure failed: {result['error']} (tried {tried})",
                  file=sys.stderr, flush=True)
            self.viewport.show_toast(f"Auto exposure failed: {result['error']}", 6000)
            return
        chosen = result["exposure_us"]
        self.camera_panel.show_exposure(chosen)
        print(f"auto exposure: kept {chosen} us (points a frame — {tried})", flush=True)
        told = f"Depth exposure {chosen / 1000:.1f} ms, which saw the most of the object"
        band = result.get("range_mm")
        if band:
            self.viewport.gauge.set_bands(self.scan_panel.preset.band_edges_mm, band)
            self.scan_panel.show_scanning_distance(*band)
            print(f"auto range: looking {band[0]:.0f}–{band[1]:.0f} mm, where the object is",
                  flush=True)
            told += f"; looking {band[0]:.0f}–{band[1]:.0f} mm, where the object is"
        self.viewport.show_toast(told, 5000)

    def _on_light_toggled(self, light: str, on: bool) -> None:
        """The white lights flash while a scan runs, so the button arms them
        rather than switching a steady light."""
        if light == "fill light":
            self._update_flashing()
            if self._flash.isActive():
                return
        self._control("set_light", light, on)

    def _on_mode_picked(self, mode: str) -> None:
        if not self._pop4 or mode == self._scan_mode:
            return
        self.scan_panel.set_ready(False)
        if mode == "infrared":
            # Only a reboot gets a POP 4 out of blue laser or speckle mode.
            self.viewport.show_toast("Restarting the scanner into infrared (about 45 s)…",
                                     90_000)
        else:
            self.viewport.show_toast(f"Switching to {ScanPanel.MODES[mode].lower()}…", 10_000)
        self._control("set_scan_mode", mode)
        self._scan_mode_asked = mode

    def _on_control_done(self, name: str, error: str) -> None:
        if name == "set_scan_mode":
            if not error:
                self._scan_mode = self._scan_mode_asked
                self.viewport.show_toast(f"Scan mode: {ScanPanel.MODES[self._scan_mode]}", 4000)
            self.scan_panel.set_mode(self._scan_mode)
            self.scan_panel.set_ready(True)
        if error:
            scanner = "Pika" if self._pika else "POP 4"
            print(f"{scanner} {name} failed: {error}", file=sys.stderr, flush=True)
            self.viewport.show_toast(
                f"The {scanner} refused {name.replace('_', ' ')}: {error}", 6000)

    def _stop_worker(self) -> None:
        # Runs on close and on quit: Qt aborts the app if a QThread is
        # destroyed while it is still running.
        self._streaming = False
        self._presence.stop()
        for thread in (self._thread, self._rea_thread, self._fusion_thread,
                       self._simplify_thread, self._live_thread):
            if thread.isRunning():
                thread.quit()
                thread.wait()
        if self._color_grab_thread is not None:
            # The colour grab is a plain thread, not a QThread: let it finish -
            # and close the colour node in its finally - before the app exits,
            # rather than have a daemon thread killed mid-open.
            self._color_grab_thread.join(timeout=2.0)
        self._worker.close()  # its thread has stopped, so it is safe here

    def closeEvent(self, event) -> None:
        self._stop_worker()
        super().closeEvent(event)


def cloud_pixels(window: MainWindow) -> tuple[int, int]:
    """How many pixels of the 3D view show the cloud in its scan colour —
    green while scanning, blue once complete — and how many in a fitted
    primitive's tint, as last drawn."""
    rgb = image_pixels(window.viewport.view3d.grabFramebuffer()).astype(np.int16)
    red, green, blue = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    # By ratio, not by a fixed margin: shading takes a splat down to a third
    # of full brightness, where any fixed margin stops holding.
    scan_blue = blue > 1.4 * np.maximum(red, green)
    scan_green = green > 1.4 * np.maximum(red, blue)
    # Amber, pink and the rest of the palette: never grey, nor a scan colour.
    # A tint is strongly coloured, so ask for real chroma too: a splat's
    # soft rim blending green into the grey behind it is faintly green-grey,
    # not a tint, and would otherwise be counted as one.
    chroma = rgb.max(axis=-1) - rgb.min(axis=-1)
    # ...and a scan colour, however faint, is not a tint: a soft rim blends
    # green into the grey behind it and comes out green-leading but not
    # green enough for scan_green. No tint in the palette leads with green.
    greenish = (green > red + 15) & (green > blue + 15)
    tinted = ((np.maximum(red, green) > blue + 15) & ~scan_green & ~greenish
              & (chroma > 40))
    return int((scan_blue | scan_green).sum()), int(tinted.sum())


def run_smoke_test(app: QApplication, window: MainWindow, frames: int = 30) -> None:
    """Scans `frames` frames, completes the scan, fits a plane and a cylinder
    to it and exports them to STEP, checking each step; then exits 0, or 1
    on a failed check."""
    beat = {"last": time.perf_counter(), "longest": 0.0}
    report: dict[str, object] = {}
    folder = tempfile.TemporaryDirectory(prefix="all3dscan-smoke-")

    def tick() -> None:
        now = time.perf_counter()
        beat["longest"] = max(beat["longest"], now - beat["last"])
        beat["last"] = now

    heartbeat = QTimer(window)
    heartbeat.timeout.connect(tick)

    def on_frame(frame, _seconds: float) -> None:
        if window.frames == 1:
            print(f"first frame: points {frame.points.shape}, depth {frame.depth_mm.shape}, "
                  f"ir {frame.ir.shape}, rgb {frame.rgb.shape}", flush=True)
        if window.frames == frames:
            QTimer.singleShot(0, complete)

    def complete() -> None:
        heartbeat.stop()
        feeds = [window.camera_panel.depth_view, window.camera_panel.rgb_view]
        report["previews"] = all(not f.image.pixmap().isNull() for f in feeds)
        report["distance"] = window.viewport.gauge.distance_mm
        report["shown"] = window.viewport.view3d.point_count
        report["cloud pixels"], _ = cloud_pixels(window)
        window.scan_panel.complete()
        report["model"] = window.model_panel.models.count() == 1
        window._rea_worker.fitted.connect(on_fitted)
        window.fit("plane")

    def on_fitted(job, found, _seconds: float) -> None:
        # Connected after the window's own handler, which has added the primitive.
        report[job.kind] = found is not None
        if job.kind == "plane":
            QTimer.singleShot(0, lambda: window.fit("cylinder"))
        else:
            QTimer.singleShot(0, export)

    def export() -> None:
        session = window.model_panel.current_model().session
        report["fits"] = "; ".join(f"{p.name}: {p.summary()}" for p in session.primitives)
        _, report["tinted pixels"] = cloud_pixels(window)
        written = window.export_step(Path(folder.name) / "smoke.step")
        bodies = rea.read_step(written) if written else []
        report["STEP bodies"] = sorted(name for name, _, _ in bodies)
        finish()

    def finish() -> None:
        ok = (report["previews"] and report["shown"] and report["distance"] is not None
              and report["cloud pixels"] > 1000 and report["model"] and report.get("plane")
              and report.get("cylinder") and report["tinted pixels"] > 1000
              and report["STEP bodies"] == ["Cylinder 1", "Plane 1"])
        print(f"smoke test: {frames} frames streamed; previews "
              f"{'filled' if report['previews'] else 'EMPTY'}; 3D view showing "
              f"{report['shown']:,} points ({report['cloud pixels']:,} pixels of cloud); "
              f"distance {report['distance']} mm; model listed: {report['model']}; "
              f"fitted {report.get('fits') or 'nothing'} ({report['tinted pixels']:,} tinted "
              f"pixels); STEP bodies read back: {report['STEP bodies']}; the GUI thread's "
              f"longest pause while scanning was {beat['longest'] * 1000:.1f} ms", flush=True)
        folder.cleanup()
        app.exit(0 if ok else 1)

    def time_out() -> None:
        print(f"smoke test: timed out; so far {report}", file=sys.stderr)
        app.exit(2)

    def start() -> None:
        beat["last"] = time.perf_counter()  # measure from here, not from start-up
        window.scan_panel.new_scan()

    # Connected after the window's own handler, so on_frame sees the new count.
    window._worker.frame_ready.connect(on_frame)
    window._worker.failed.connect(lambda _message: app.exit(1))
    window._rea_worker.failed.connect(lambda _job, _message: app.exit(1))
    QTimer.singleShot(60_000, time_out)
    heartbeat.start(5)
    QTimer.singleShot(0, start)


def main(argv: list[str] | None = None) -> int:
    global LIVE_TRACER
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--smoke-test", action="store_true",
                        help="scan 30 frames, complete the scan, fit a plane and a cylinder, "
                             "export them to STEP, then exit")
    parser.add_argument("--mock", action="store_true",
                        help="also offer a stand-in depth camera, for working on the app "
                             "without a scanner. What it produces is not a scan of anything.")
    parser.add_argument("--pika-tracer", choices=("lines", "curves"),
                        default=LIVE_TRACER,
                        help="which tracer the live Pika view runs: 'lines' is the "
                             "band tracer, 'curves' follows the lines as they bend. "
                             "The formal decision between them is open; the live "
                             "default is stated at LIVE_TRACER.")
    parser.add_argument("--sample-frames", nargs="?", const=0.5, default=None,
                        type=float, metavar="HZ",
                        help="automatically write a frame recording every 1/HZ "
                             "seconds of a live session (HZ defaults to 0.5). "
                             "Clean reconstructions keep their frames too, not only "
                             "warned or refused ones; about 60 s of history is kept.")
    parser.add_argument("--pika", action="store_true",
                        help="connect to the Pika on startup and go straight into "
                             "live line-stereo: stereo reconstruction at stereo floor "
                             "25 under the line-mode-0 pattern, reconstructing as "
                             "soon as the unit is open. If no Pika is on the bus yet, "
                             "it waits for one to appear.")
    args, qt_args = parser.parse_known_args(argv)
    LIVE_TRACER = args.pika_tracer
    SAMPLE_FRAMES = args.sample_frames

    qt_argv = [sys.argv[0], *qt_args]
    # The window system and the samples per pixel have to be settled before
    # the QApplication exists, since Qt reads both as it starts.
    chosen = graphics.current()
    asked = graphics.platform_override(chosen)
    if asked and not any(a.startswith(("-platform", "--platform")) for a in qt_argv):
        # An explicit -platform on the command line still wins: someone who
        # started the app a particular way meant it.
        qt_argv[1:1] = ["-platform", asked]
    configure_opengl(qt_argv, samples=chosen.antialiasing)
    app = QApplication(qt_argv)
    warn_if_platform_differs()
    app.setApplicationName("All3DScan")
    app.setDesktopFileName(APP_ID)
    if APP_ICON.exists():
        app.setWindowIcon(QIcon(str(APP_ICON)))
    apply_theme(app, theme_named(current_theme()))

    def report_unhandled(exc_type, exc, tb) -> None:
        # With the default hook, PyQt6 aborts the whole app when a slot raises.
        traceback.print_exception(exc_type, exc, tb)
        if args.smoke_test:
            app.exit(1)

    sys.excepthook = report_unhandled
    # The smoke test runs with no one watching, so it scans the stand-in.
    mock = engine.MockDepthSensor(640, 480, seed=0) if args.mock or args.smoke_test else None
    window = MainWindow(mock, sample_hz=SAMPLE_FRAMES, autostart_pika=args.pika)
    window.viewport.use_graphics(chosen)
    window.show()
    if args.smoke_test:
        run_smoke_test(app, window)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
