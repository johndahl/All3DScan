"""Does the track_dedup_px knob reach the matcher and change behaviour?

frames-57 is the job where a double-traced left line made the matcher flip
between the box (~218 mm) and the desk (~187 mm). The left-dedup fix (default
10 px) holds it on the box. Disabling dedup (0) should re-open the flip, which
proves the knob is wired end to end - not merely accepted by the binding.

Runs the SHIPPED matcher on each recorded frames dir at both settings.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "gui_python"))

import pika_replay  # noqa: E402
import pika_preview  # noqa: E402
import all3dscan_engine as engine  # noqa: E402


def run(frames_dir, min_signal, dedup):
    recording = pika_replay.load_recording(str(frames_dir))
    views, counts = pika_preview._stereo_views(recording)
    if len(views) != 2:
        return None
    (ta, va), (tb, vb) = sorted(views.items())
    best = None
    for a, b in ((va, vb), (vb, va)):
        res = engine.pika_line_stereo(a, b, min_signal=min_signal,
                                      track_dedup_px=dedup)
        if best is None or res["coverage"] > best["coverage"]:
            best = res
    return best


def main():
    session = sys.argv[1] if len(sys.argv) > 1 else \
        "debug_logs/live-2026-12-09-094514"
    dirs = sorted(Path(session).glob("frames-*"))
    if not dirs:
        print(f"no frames in {session}")
        return
    for dedup in (10.0, 0.0):
        print(f"--- track_dedup_px={dedup} ---")
        for d in dirs:
            res = run(d, 25.0, dedup)
            if res is None:
                print(f"  {d.name}: not stereo")
                continue
            med = res["median_depth_mm"]
            med_s = f"{med:.1f}" if med is not None else "None"
            print(f"  {d.name}: coverage={res['coverage']:.2f} "
                  f"L={res['tracks_left']} median={med_s} mm")


if __name__ == "__main__":
    main()