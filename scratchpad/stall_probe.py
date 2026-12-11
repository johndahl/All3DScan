"""Throwaway: localise the GUI-thread stall the fusion test measures.

Reproduces test_fusion_runs_off_the_gui_thread but timestamps each phase and
records every QTimer gap, so the 0.247 s block can be attributed to the call
that caused it. Measurement only - touches nothing in the repo.
"""
import sys
import time

sys.path.insert(0, "gui_python")
sys.path.insert(0, ".")

from gui_python.tests import test_app as ta

ta.setUpModule()  # the same hermetic settings the suite runs under

import all3dscan_engine as engine
from PyQt6.QtCore import QTimer


class Probe(ta.WindowTestCase):
    def runTest(self):
        pass


p = Probe()
try:
    p.setUp()
except Exception as exc:  # setUp may belong to a subclass; not fatal here
    print(f"(setUp skipped: {exc})", flush=True)

window = p.open_window(engine.MockDepthSensor(640, 480, seed=1))
print("window open", flush=True)

beats = []
last = [time.perf_counter()]


def tick():
    now = time.perf_counter()
    beats.append(now - last[0])
    last[0] = now


timer = QTimer()
timer.timeout.connect(tick)
timer.start(2)

phases = {}
t0 = time.perf_counter()
window.scan_panel.new_scan()
phases["new_scan"] = time.perf_counter() - t0

t0 = time.perf_counter()
ta.wait_until(lambda: window._tracked >= 2, timeout_s=60)
phases["wait_tracked"] = time.perf_counter() - t0

t0 = time.perf_counter()
window.scan_panel.toggle_pause()
phases["toggle_pause"] = time.perf_counter() - t0
timer.stop()

gaps = sorted(beats, reverse=True)[:6]
print("phases (s):", {k: round(v, 4) for k, v in phases.items()}, flush=True)
print("top timer gaps (s):", [round(g, 4) for g in gaps], flush=True)
print("ticks:", len(beats), flush=True)
window.close()