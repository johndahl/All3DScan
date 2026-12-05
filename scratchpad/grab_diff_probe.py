"""Pixel-level flicker probe: what changes in the left panel, frame by frame?

The complaint is flicker in the left panel once the Pika is connected. The
geometry probe found no relayout, so this one looks at pixels: it grabs the
left panel every ~60 ms during a live run and diffs each grab against the
previous one, splitting the panel into the feed half and the message half so
the report says which half is moving, and whether any grab is blank.

Usage: .venv/bin/python scratchpad/grab_diff_probe.py captures/<dir> [seconds]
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
from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication

import pika_debug_log
import pika_replay
import app as app_mod

session = Path(sys.argv[1])
duration = float(sys.argv[2]) if len(sys.argv) > 2 else 12.0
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
        self.index = (self.index + 2) % len(self.frames)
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
window.resize(1920, 1080)
window.show()
qt.processEvents()

panel = window.camera_panel


def grab_pixels(widget):
    image = widget.grab().toImage().convertToFormat(QImage.Format.Format_RGB888)
    buffer = np.frombuffer(image.bits().asstring(image.sizeInBytes()), np.uint8)
    return buffer.reshape(image.height(), image.width(), 3)


samples = []
previous = None


def sample():
    global previous
    pixels = grab_pixels(panel)
    if previous is not None:
        diff = np.abs(pixels.astype(np.int16) - previous.astype(np.int16))
        split = pixels.shape[0] // 2
        blank = pixels.std() < 1.0
        samples.append((time.perf_counter(), float(diff.mean()),
                        float(diff[:split].mean()), float(diff[split:].mean()),
                        blank))
    previous = pixels


timer = QTimer()
timer.setInterval(60)
timer.timeout.connect(sample)
timer.start()

t0 = time.perf_counter()
QTimer.singleShot(int(duration * 1000), qt.quit)
window._request_frame()
qt.exec()
timer.stop()

print(f"run {time.perf_counter() - t0:.1f}s  grabs {len(samples) + 1}")
if samples:
    feeds = [s for s in samples]
    print(f"consecutive-grab mean diff: overall max {max(s[1] for s in samples):.2f}, "
          f"feed half max {max(s[2] for s in samples):.2f}, "
          f"message half max {max(s[3] for s in samples):.2f}")
    loud = [s for s in samples if s[1] > 5.0]
    print(f"grabs differing by more than 5.0 mean levels: {len(loud)}/{len(samples)}")
    for stamp, overall, feed, message, blank in loud[:10]:
        print(f"  +{stamp - t0:6.2f}s  overall {overall:7.2f}  feed {feed:7.2f}  "
              f"message {message:7.2f}  blank {blank}")
    print(f"blank grabs: {sum(1 for s in samples if s[4])}")
window.close()
