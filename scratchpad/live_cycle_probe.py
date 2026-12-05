"""Operator-layer latency probe: drive the real MainWindow offscreen with a
replay sensor that hands out recorded Pika periods, and measure the three
latencies the user feels - preview arrival rate, GUI event-loop stall, and
live-cloud cycle - while the engine reconstructs for real.

The diagnosis this replaces: reconstruction delay (engine job, duty cycle)
versus app FPS. Both are measured here in one run, on the same machine the
user sits at, through the same window.

Usage: .venv/bin/python scratchpad/live_cycle_probe.py debug_logs/<session> [seconds]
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
from PyQt6.QtWidgets import QApplication

import pika_debug_log
import pika_replay
import app as app_mod

session = Path(sys.argv[1])
duration = float(sys.argv[2]) if len(sys.argv) > 2 else 20.0
calibration = ROOT / "captures/bench10-walk/depth_calibration_bench10_percam.json"

recordings = sorted(session.glob("frames-*")) or ([session] if (session / "frames.raw").exists() else [])
if not recordings:
    raise SystemExit(f"{session} holds no frames-* recording")
recording = pika_replay.load_recording(recordings[0])
width = recording["negotiated"]["width"]
height = recording["negotiated"]["height"]


class ReplaySensor:
    """Hands out recorded periods at the pace the app asks for, with the
    tags and buffers the live path reads off a real Pika."""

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
        # The stream thread consumes at its own pace now, so the fake has to
        # pace itself the way the unit does: one period per frame period.
        time.sleep(1.0 / 30.0)
        self.first = self.index
        self.index += 2
        if self.first + 1 >= len(self.frames):
            self.first = 0
            self.index = 2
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


def watched_result(token, preview, seconds):
    # The window's own handler stays connected and runs too; this one only
    # watches, so the busy flag and the cloud state keep updating as usual.
    global last_problems
    last_problems = preview.get("problems")
    cloud = preview.get("cloud")
    results.append((time.perf_counter(), seconds, preview.get("status"),
                    0 if cloud is None else len(cloud[0])))


last_problems = None


qt = QApplication.instance() or QApplication([])
sensor = ReplaySensor(recording)

# Watch the worker's engine call: the diagnosis needs the exact arguments,
# not a guess at them.
import pika_preview as preview_mod
_real_preview = preview_mod.preview_for_periods
job_args = []


def watched_preview(*args, **kwargs):
    job_args.append((args, kwargs))
    return _real_preview(*args, **kwargs)


preview_mod.preview_for_periods = watched_preview

window = app_mod.MainWindow(sensor, open_pop4=lambda: None, open_pika=lambda: None)
window._pika = True
window._worker._pika = True  # the capture thread's own flag: this is a Pika
# The worker's own sensor must not BE its mock, or start_pika_stream takes the
# "nothing real is open" branch: hand it the recording-backed sensor as the
# live one and leave the mock alone.
window._worker._sensor = sensor
window._worker._mock = object()  # not the same object: the guard below needs a real sensor
window._live_recon_active = True
window._live_calibration = str(calibration)
# No device here to read illumination from, and the engine's settings gate
# compares the scene's signature against the calibration's: hand it the
# calibration's own read-back, which is what a device still at the settings
# the calibration was fitted under would report.
with open(calibration) as handle:
    fitted_illumination = json.loads(json.load(handle)["settings_signature"])
window._live_illumination = lambda: fitted_illumination
log_dir = Path(tempfile.mkdtemp())
window._debug_log = pika_debug_log.LiveDebugLog(root=log_dir)
window.resize(1280, 800)
window.show()
qt.processEvents()
# The tape field holds what an operator typed: without it the live walk has
# no prior to pick the inversion branch with, and this target is refused as
# behind-asymptote. Blank is a valid state; this run is not testing it.
window.camera_panel.pika_tape.setText("200")
# The stream thread is what consumes the sensor now; the old request loop is
# guarded off for a Pika, so start it here the way _keep_previewing would.
window._worker.start_pika_stream()

arrivals = []
stalls = []
results = []
original_frame = window._on_pika_frame
original_result = window._on_live_reconstructed


def watched_frame(shot):
    arrivals.append(time.perf_counter())
    # The window's own handler stays connected and runs too.


offers = {"calls": 0, "busy": 0, "few": 0, "sent": 0, "maxlen": 0}
original_offer = window._offer_live_reconstruct


def counting_offer(shot):
    offers["calls"] += 1
    if window._live_recon_busy:
        offers["busy"] += 1
    elif len(window._live_periods) < window.LIVE_RECON_MIN_PERIODS:
        offers["few"] += 1
    else:
        offers["sent"] += 1
    result = original_offer(shot)
    offers["maxlen"] = max(offers.get("maxlen", 0), len(window._live_periods))
    offers["post"] = offers.get("post", 0) + 1
    if len(window._live_periods) < 4:
        offers["post_few"] = offers.get("post_few", 0) + 1
    return result


window._offer_live_reconstruct = counting_offer

# This bench has no Pika on the USB bus, and the window's presence poll
# (app.py _check_pop4_present) rightly drops a session whose scanner has
# gone away - which on a replay is every session, ~2 s in. The probe replays
# a recording with no hardware, so the poll is stopped here; on the bench,
# with the device present, it must stay live.
window._presence.stop()

shows = {"n": 0}
original_show = window._show_pika


def counted_show(settings):
    shows["n"] += 1
    shows.setdefault("fresh", 0)
    if not window._pika_state:
        shows["fresh"] += 1
    return original_show(settings)


window._show_pika = counted_show

rejections = {}
original_reject = window._note_live_rejected


def counted_reject(shot, why):
    rejections[why] = rejections.get(why, 0) + 1
    return original_reject(shot, why)


window._note_live_rejected = counted_reject

failures = []


def watched_failure(reason):
    failures.append((time.perf_counter(), reason))


window._worker.pika_frame_ready.connect(watched_frame)
window._live_worker.reconstructed.connect(watched_result)
window._live_worker.failed.connect(watched_failure)

t0 = time.perf_counter()


def post_stall_probe():
    posted = time.perf_counter()

    def landed():
        stalls.append(time.perf_counter() - posted)

    QTimer.singleShot(0, landed)
    if time.perf_counter() - t0 < duration:
        QTimer.singleShot(25, post_stall_probe)


QTimer.singleShot(25, post_stall_probe)
window._request_frame()
QTimer.singleShot(int(duration * 1000), qt.quit)
qt.exec()

end = time.perf_counter()
stalls.sort()
cycles = [results[i][0] - results[i - 1][0] for i in range(1, len(results))]
rates = [1.0 / (arrivals[i] - arrivals[i - 1]) for i in range(1, len(arrivals))]
print(f"run {end - t0:.1f}s  recording {recording['directory'].name}")
print(f"preview arrivals: {len(arrivals)}  rate med "
      f"{np.median(rates) if rates else 0:.1f}/s")
print(f"GUI stall (zero-timer latency): med {np.median(stalls) * 1000:.1f}ms  "
      f"p95 {stalls[int(len(stalls) * 0.95)] * 1000:.1f}ms  "
      f"max {stalls[-1] * 1000:.1f}ms")
print(f"offers: {offers}  rejections: {rejections}  shows: {shows}")
if failures:
    kinds = {}
    for _, reason in failures:
        kinds[reason] = kinds.get(reason, 0) + 1
    print(f"live failures: {len(failures)}  {kinds}")
print(f"live results: {len(results)}  cycle med "
      f"{np.median(cycles) if cycles else 0:.2f}s")
if results:
    jobs = [r[1] for r in results]
    print(f"engine job med {np.median(jobs):.2f}s  "
          f"status: {json.dumps({s: sum(1 for r in results if r[2] == s) for s in {r[2] for r in results}})}  "
          f"clouds: {[r[3] for r in results]}")
print("last problems:", last_problems)
if job_args:
    args, kwargs = job_args[0]
    periods = args[0] if args else kwargs.get("periods")
    print("job0:", len(periods), "periods",
          "shapes", {(p[0].shape, p[0].dtype) for p in periods},
          "kwargs", {k: v for k, v in kwargs.items() if k != "periods"})
window.close()
