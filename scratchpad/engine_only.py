import sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import numpy as np, pika_replay
import all3dscan_engine as engine
loaded = pika_replay.load_recording(str(ROOT / "debug_logs/live-2026-12-05-011924/frames-56-012113"))
raw = np.frombuffer(loaded["raw"], dtype=np.uint8)
h, w = loaded["negotiated"]["height"], loaded["negotiated"]["width"]
bufs = [raw[i*h*w:(i+1)*h*w].reshape(h, w) for i in range(32)]
lit = [bufs[i+1] for i in range(0, 32, 2)]
amb = [bufs[i] for i in range(0, 32, 2)]
CAL = str(ROOT / "captures/m4/depth_calibration.json")
for _ in range(5):
    engine.pika_reconstruct(lit, amb, CAL, tracer="curves", source="live")
