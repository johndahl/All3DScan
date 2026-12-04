"""Step 10 at the user's layer: replay the logged live windows from a
session through the engine's reconstruct, and say what the operator
would now have seen. Refusals before/after come from the session's
own log.jsonl; the frames on disk are the evidence.

Usage: python3 scratchpad/step10_live_replay.py debug_logs/<session>
"""
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    session = Path(sys.argv[1])
    calibration_path = sys.argv[2] if len(sys.argv) > 2 else \
        str(ROOT / "captures" / "m4" / "depth_calibration.json")
    scene = load_module("pika_scene_live", ROOT / "tools" / "pika_scene.py")
    depth = load_module("pika_depth_live", ROOT / "tools" / "pika_depth.py")
    import all3dscan_engine as engine

    calibration = depth.load_calibration(calibration_path)

    logged = {}
    with open(session / "log.jsonl") as handle:
        for line in handle:
            record = json.loads(line)
            if record.get("event") == "result" and record.get("recording"):
                logged[Path(record["recording"]).name] = record

    for directory in sorted((p for p in session.iterdir()
                             if p.is_dir() and p.name.startswith("frames-"))):
        window = int(directory.name.split("-")[1])
        recording = scene.load_recording(str(directory))
        width = recording["negotiated"]["width"]
        height = recording["negotiated"]["height"]
        found, _rejects, _grouping = scene.observations(recording)
        lit, ambient = [], []
        for observation in found:
            if observation.get("lit") is None or observation.get("ambient") is None:
                continue
            lit.append(np.frombuffer(scene.buffer_of(recording, observation["lit"]),
                                     dtype=np.uint8).reshape(height, width))
            ambient.append(np.frombuffer(scene.buffer_of(recording, observation["ambient"]),
                                         dtype=np.uint8).reshape(height, width))
        # The recording does not store the live device's settings: the
        # session's settings gate ran against the settings the device
        # reported at the time, and it passed them (every refusal in
        # this session names identity, not settings). Replay the same
        # way: no signature, gate not applied.
        got = engine.pika_reconstruct(
            lit, ambient, calibration, tracer="curves", distance_mm=None,
            source=str(directory),
            settings_signature=calibration.get("settings_signature"))
        before = logged.get(directory.name, {})
        points = got.get("points") or []
        depths = sorted(p["depth_mm"] for p in points)
        near = [d for d in depths if d < 260.0]
        far = [d for d in depths if d > 300.0]
        print("%s:" % directory.name)
        print("   before (live): %s traced=%s matched=%s  %s" % (
            before.get("status"), before.get("traced"),
            before.get("matched"),
            " ; ".join(before.get("problems") or [])[:110]))
        print("   after  (step10): %s matched=%s/%s points=%d "
              "near(<260)=%d far(>300)=%d estimates=%d" % (
                  got["status"],
                  (got.get("matching") or {}).get("matched", "-"),
                  (got.get("matching") or {}).get("traced", "-"),
                  len(points), len(near), len(far),
                  len(got.get("depth_estimates") or [])))
        for problem in (got.get("problems") or [])[:3]:
            print("     problem: %s" % problem[:140])


if __name__ == "__main__":
    main()
