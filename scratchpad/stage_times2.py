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
def med(fn, n=5):
    ts=[]
    for _ in range(n):
        t0=time.perf_counter(); fn(); ts.append(time.perf_counter()-t0)
    return sorted(ts)[n//2]
for n in (4, 16):
    L, A = lit[:n], amb[:n]
    t_not = med(lambda: engine.pika_summarize(L, A, trace=False, tracer="curves"))
    t_tr = med(lambda: engine.pika_summarize(L, A, trace=True, tracer="curves"))
    t_lines = med(lambda: engine.pika_summarize(L, A, trace=True, tracer="lines"))
    print("n=%2d  notrace %.3f  trace(curves) %.3f  trace(lines) %.3f" % (n, t_not, t_tr, t_lines))
