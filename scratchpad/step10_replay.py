"""Step 10 gate: replay the BENCH-07 ball fixture through both the
Python prototype and the engine's reconstruct phase, and say whether
the wall AND the nearer surfaces now decode to shared line identities.

Usage: python3 scratchpad/step10_replay.py [calibration.json]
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


def frames_of(scene, recording):
    width, height = recording['negotiated']['width'], recording['negotiated']['height']
    frame_bytes = (recording['frame_bytes']
                   or recording['negotiated'].get('frame_bytes'))
    out = []
    for entry in recording['entries']:
        if entry['bytes'] != frame_bytes:
            continue
        out.append(np.frombuffer(scene.buffer_of(recording, entry),
                                 dtype=np.uint8).reshape(height, width))
    return out


def main():
    calibration_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/m5-cal-300-new.json"
    scene = load_module("pika_scene_step10", ROOT / "tools" / "pika_scene.py")
    depth = load_module("pika_depth_step10", ROOT / "tools" / "pika_depth.py")
    import all3dscan_engine as engine

    recording = scene.load_recording(str(ROOT / "captures" / "step5-ball" / "ball-lit"))
    control = scene.load_recording(str(ROOT / "captures" / "step5-ball" / "ball-control"))
    calibration = depth.load_calibration(calibration_path)

    summary = scene.analyze(recording, control=control, tracer="curves")
    result = depth.reconstruct(summary, calibration, distance_mm=None)
    print("python(with control):  status=%s matched=%s/%s points=%d rejected=%d estimates=%d" % (
        result["status"],
        (result.get("matching") or {}).get("matched", "-"),
        (result.get("matching") or {}).get("traced", "-"),
        len(result.get("points") or []),
        len(result.get("rejected") or []),
        len(result.get("depth_estimates") or [])))
    for problem in result.get("problems") or []:
        print("         problem: %s" % problem)
    if result.get("points"):
        depths = sorted(p["depth_mm"] for p in result["points"])
        print("         depths: min %.1f median %.1f max %.1f" % (
            depths[0], depths[len(depths) // 2], depths[-1]))
        by_identity = {}
        for point in result["points"]:
            by_identity.setdefault(point["identity"], []).append(point["depth_mm"])
        for identity in sorted(by_identity, key=lambda k: int(k.split("-")[1])):
            values = sorted(by_identity[identity])
            clusters = []
            for value in values:
                if clusters and value - clusters[-1][-1] < 20.0:
                    clusters[-1].append(value)
                else:
                    clusters.append([value])
            print("         %s: %d points, %d depth cluster(s): %s" % (
                identity, len(values), len(clusters),
                ", ".join("%.0f-%.0f" % (c[0], c[-1]) for c in clusters)))

    # The engine's single entry point: the same observation pairs the
    # live path feeds it (lit and ambient as they arrived, no control
    # recording - the live view never has one).
    width = recording['negotiated']['width']
    height = recording['negotiated']['height']
    found, _rejects, _note = scene.observations(recording)
    lit, ambient = [], []
    for observation in found:
        if observation.get('lit') is None or observation.get('ambient') is None:
            continue
        lit.append(np.frombuffer(scene.buffer_of(recording, observation['lit']),
                                 dtype=np.uint8).reshape(height, width))
        ambient.append(np.frombuffer(scene.buffer_of(recording, observation['ambient']),
                                     dtype=np.uint8).reshape(height, width))
    # The same subtraction the engine never gets, for the like-for-like
    # Python comparison without a control recording.
    plain = scene.analyze(recording, tracer="curves")
    plain_result = depth.reconstruct(plain, calibration, distance_mm=None)
    print("python(no control):    status=%s matched=%s/%s points=%d rejected=%d estimates=%d" % (
        plain_result["status"],
        (plain_result.get("matching") or {}).get("matched", "-"),
        (plain_result.get("matching") or {}).get("traced", "-"),
        len(plain_result.get("points") or []),
        len(plain_result.get("rejected") or []),
        len(plain_result.get("depth_estimates") or [])))
    for problem in plain_result.get("problems") or []:
        print("         problem: %s" % problem)
    got = engine.pika_reconstruct(
        lit, ambient, calibration, tracer="curves", distance_mm=None,
        source=str(ROOT / "captures" / "step5-ball" / "ball-lit"),
        settings_signature=scene._settings_signature(plain))
    print("engine:  status=%s matched=%s/%s points=%d rejected=%d estimates=%d" % (
        got["status"],
        (got.get("matching") or {}).get("matched", "-"),
        (got.get("matching") or {}).get("traced", "-"),
        len(got.get("points") or []),
        len(got.get("rejected") or []),
        len(got.get("depth_estimates") or [])))
    for problem in got.get("problems") or []:
        print("         problem: %s" % problem)


if __name__ == "__main__":
    main()
