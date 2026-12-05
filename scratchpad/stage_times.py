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
for n in (4, 8, 16):
    L, A = lit[:n], amb[:n]
    ts = []
    for _ in range(3):
        t0 = time.perf_counter(); engine.pika_summarize(L, A, trace=True, tracer="curves"); ts.append(time.perf_counter()-t0)
    tr = []
    for _ in range(3):
        t0 = time.perf_counter(); engine.pika_reconstruct(L, A, CAL, tracer="curves", source="live"); tr.append(time.perf_counter()-t0)
    print("n=%2d  summarize med %.3f  reconstruct med %.3f  decode+tri med %.3f" %
          (n, sorted(ts)[1], sorted(tr)[1], sorted(tr)[1]-sorted(ts)[1]))
