"""Flicker probe: does the left panel's geometry move when a message lands?

The complaint is flicker in the left message panel in fullscreen as new
messages arrive. A word-wrapped QLabel that changes height relayouts its whole
column; on a compositor that does not hold the frame, that relayout is the
flicker. This probe watches the geometry of the left stack, the camera panel
and its hint labels against the times messages are set, in a live run.

Usage: .venv/bin/python scratchpad/flicker_probe.py captures/<dir> [seconds]
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

ROOT = Path(__file__).resolve().parent.parent
for entry in (ROOT, ROOT / "gui_python", ROOT / "tools"):
    sys.path.insert(0, str(entry))

import numpy as np
from PyQt6.QtCore import QTimer, QObject, QEvent
from PyQt6.QtWidgets import QApplication

import pika_debug_log
import pika_replay
import app as app_mod

session = Path(sys.argv[1])
duration = float(sys.argv[2]) if len(sys.argv) > 2 else 15.0
calibration = ROOT / "captures/bench10-walk/depth_calibration_bench10_percam.json"

recordings = sorted(session.glob("frames-*")) or ([session] if (session / "frames.raw").exists() else [])
recording = pika_replay.load_recording(recordings[0])
width = recording["negotiated"]["width"]
height = recording["negotiated"]["height"]


class ReplaySensor:
    def __init__(self, recording):
        raw = recording["raw"]
        self.frames = [
            np.frombuffer(raw[e["offset"]:e["offset"] + e["bytes"]], np.uint8)
            .reshape(height, width)
            for e in recording["entries"]
        ]
        self.tags = [pika_replay.camera_tag_of(e) for e in recording["entries"]]
        self.index = 0
        self.first = 0
        self.connected = True
        self.intrinsics = ()
        self.gap_us = 0
        self.levels_alternate = True
        self.dropped_buffers = 0
        self.errored_buffers = 0
        self.missing_buffers = 0
        self.pair_threshold_us = 0
        self.metadata_error = None
        self.metadata_window_us = 0

    def capture(self):
        self.first = self.index
        self.index += 2
        return self.frames[self.first].copy()

    def second(self):
        return self.frames[self.first + 1].copy()

    def difference(self):
        return np.uint8(self.frames[self.first + 1] - self.frames[self.first])

    @property
    def exposure_slots(self):
        return (self.tags[self.first], self.tags[self.first + 1])

    @property
    def exposure_slots_validated(self):
        return True


class GeometryWatcher(QObject):
    """Records every resize of the widgets the complaint names, and of the
    panel that contains them, with the time it happened."""

    def __init__(self, widgets):
        super().__init__()
        self.widgets = {w: name for w, name in widgets.items()}
        self.events = []
        for widget in widgets:
            widget.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            self.events.append((time.perf_counter(), self.widgets[obj],
                                obj.width(), obj.height()))
        return super().eventFilter(obj, event)


class MessageWatcher(QObject):
    def __init__(self, panel):
        super().__init__()
        self.times = []
        for name in ("show_pika_alternation", "show_pika_live"):
            original = getattr(panel, name)

            def watched(*args, _name=name, _original=original):
                self.times.append((time.perf_counter(), _name))
                return _original(*args)

            setattr(panel, name, watched)


qt = QApplication.instance() or QApplication([])
sensor = ReplaySensor(recording)
window = app_mod.MainWindow(sensor, open_pop4=lambda: None, open_pika=lambda: None)
window._pika = True
window._worker._pika = True
window._live_recon_active = True
window._live_calibration = str(calibration)
with open(calibration) as handle:
    fitted = json.loads(json.load(handle)["settings_signature"])
window._live_illumination = lambda: fitted
window.camera_panel.pika_tape.setText("200")
log_dir = Path(tempfile.mkdtemp())
window._debug_log = pika_debug_log.LiveDebugLog(root=log_dir)
window.resize(1920, 1080)  # fullscreen-ish: the complaint is in fullscreen
window.show()
qt.processEvents()

panel = window.camera_panel
watcher = GeometryWatcher({
    window.left: "left stack",
    panel: "camera panel",
    panel.pika_status_box: "pika_status box",
    panel.pika_alternation_box: "pika_alternation box",
    panel.pika_live_status_box: "pika_live_status box",
    panel.depth_view.image: "ir feed",
})
messages = MessageWatcher(panel)

t0 = time.perf_counter()
QTimer.singleShot(int(duration * 1000), qt.quit)
window._request_frame()
qt.exec()

print(f"run {time.perf_counter() - t0:.1f}s  messages {len(messages.times)}  "
      f"geometry events {len(watcher.events)}")
for widget, count in sorted(
        {name: sum(1 for e in watcher.events if e[1] == name)
         for name in {e[1] for e in watcher.events}}.items()):
    sizes = sorted({(e[2], e[3]) for e in watcher.events if e[1] == widget})
    print(f"  {widget}: {count} resizes, sizes {sizes[:6]}")
# Did a resize land within 50ms of a message?
paired = 0
for mt, _ in messages.times:
    if any(0 <= gt - mt < 0.05 for gt, _, _, _ in watcher.events):
        paired += 1
print(f"messages followed by a resize within 50ms: {paired}/{len(messages.times)}")
window.close()

# --- second pass: pixel diff of the left panel across the run ---
