"""Where the 0.43 s live reconstruction job spends its time.

Measurement only (the bench-tools exemption): loads one warned live
recording, rebuilds the periods the window would have sent, and times the
stages of `pika_preview.preview_for_periods` separately - assembly, the
engine call, the cloud mapping, the gauge sample.
"""
import sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "gui_python"))

import numpy as np

import pika_preview
import pika_replay

REC = sys.argv[1] if len(sys.argv) > 1 else str(
    ROOT / "debug_logs/live-2026-12-05-011924/frames-56-012113")
CAL = sys.argv[2] if len(sys.argv) > 2 else str(
    ROOT / "captures/m4/depth_calibration.json")
N = int(sys.argv[3]) if len(sys.argv) > 3 else 16

loaded = pika_replay.load_recording(REC)
raw = np.frombuffer(loaded["raw"], dtype=np.uint8)
h, w = loaded["negotiated"]["height"], loaded["negotiated"]["width"]
buffers = [raw[i * h * w:(i + 1) * h * w].reshape(h, w)
           for i in range(len(loaded["entries"]))]
periods = [(buffers[i], buffers[i + 1]) for i in range(0, 2 * N, 2)]
print("recording %s: %d frames -> %d periods, %dx%d" %
      (Path(REC).name, len(buffers), len(periods), w, h))

# stage 1: assembly, exactly as preview_for_periods does it
t0 = time.perf_counter()
lit_frames = [np.asarray(lit, dtype=np.uint8) for _a, lit in periods]
ambient_frames = [np.asarray(a, dtype=np.uint8) for a, _l in periods]
t1 = time.perf_counter()
print("assembly: %.3f s" % (t1 - t0))

# stage 2: the engine, alone, three times
import all3dscan_engine as engine
for run in range(3):
    t0 = time.perf_counter()
    result = engine.pika_reconstruct(lit_frames, ambient_frames, CAL,
                                     tracer="curves", distance_mm=None,
                                     source="live", settings_signature=None)
    t1 = time.perf_counter()
    print("engine run %d: %.3f s -> status %s, points %d" %
          (run, t1 - t0, result.get("status"), len(result.get("points") or [])))

# stage 3: cloud mapping + gauge
t0 = time.perf_counter()
cloud = pika_preview.cloud_from_points(result.get("points") or [])
t1 = time.perf_counter()
print("cloud_from_points: %.3f s (%d points)" % (t1 - t0, len(cloud[0]) if cloud else 0))
t0 = time.perf_counter()
pika_preview.distance_sample({"result": result})
t1 = time.perf_counter()
print("distance_sample: %.3f s" % (t1 - t0))

# whole job, once
t0 = time.perf_counter()
pika_preview.preview_for_periods(periods, CAL, tracer="curves")
t1 = time.perf_counter()
print("preview_for_periods whole: %.3f s" % (t1 - t0))