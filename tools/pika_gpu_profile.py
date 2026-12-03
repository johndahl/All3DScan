#!/usr/bin/env python3
"""Milestone 11a: where the Pika pipeline actually spends its time.

Milestone 11's rule is that the profile fixes the GPU port order, so this
script measures the pipeline stage by stage on saved bench captures with
no GPU in the picture, and writes the numbers to JSON next to a printed
table. It runs the production call paths, not reimplementations of them:

  * `pika_replay.load_recording`      - reading a capture back
  * `pika_scene.observations`         - grouping frames into lit/ambient pairs
  * `pika_scene.pattern_difference`   - lit minus ambient, per observation
  * `pika_scene.summarize_patterns`   - the full summary, measured three ways:
        trace=False            (everything except tracing)
        trace=True, lines      (band tracer, the production default)
        trace=True, curves     (the curve tracer, the GPU-fit candidate)
    the tracing stage is the difference between these columns
  * `pika_tracer` via `pika_trace_curves` - the Rust curve tracer on the same
        difference frames, per frame (what a live Rust pipeline would call)
  * `pika_depth.reconstruct`          - triangulation against a saved calibration
  * `Fusion.add`                      - TSDF integration, proxied on a mock
        cloud at 640x480 (no saved Pika cloud at that size exists yet; the
        proxy is labelled as such in the output)

Everything is single-shot timed with perf_counter, repeated `--repeat`
times; the table reports min and median. Nothing here is a tuning claim -
it is the before-picture milestone 11e compares against.

Usage (the venv, so the engine stages run; without it they are skipped):

  .venv/bin/python tools/pika_gpu_profile.py \
      --capture captures/m4/flat-250mm --repeat 5

The default capture and calibration are the m4 sweep's 250 mm placement
with its control and the validated decoded calibration.
"""

import argparse
import importlib.util
import json
import os
import statistics
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import pika_replay  # noqa: E402
import pika_scene  # noqa: E402


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def timed(fn, repeat):
    """Run `fn` `repeat` times; return (result, times_in_seconds)."""
    times, result = [], None
    for _ in range(repeat):
        start = time.perf_counter()
        result = fn()
        times.append(time.perf_counter() - start)
    return result, times


def stage(name, fn, repeat, notes=None):
    result, times = timed(fn, repeat)
    record = {
        "seconds_min": min(times),
        "seconds_median": statistics.median(times),
        "repeat": repeat,
    }
    if notes:
        record["notes"] = notes
    print("%-38s %10.4f s   (min %8.4f, n=%d)"
          % (name, record["seconds_median"], record["seconds_min"], repeat))
    return result, record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--capture", default=os.path.join(ROOT, "captures/m4/flat-250mm"))
    parser.add_argument("--control", default=None,
                        help="dark control recording; defaults to <capture>-control")
    parser.add_argument("--calibration",
                        default=os.path.join(ROOT, "captures/m4/depth_calibration_decoded.json"))
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--out",
                        default=os.path.join(ROOT, "artifacts/pika_gpu_profile.json"))
    args = parser.parse_args(argv)

    control_dir = args.control
    if control_dir is None:
        guess = args.capture + "-control"
        control_dir = guess if os.path.isdir(guess) else None

    out = {"capture": args.capture, "control": control_dir,
           "calibration": args.calibration, "repeat": args.repeat,
           "stages": {}}

    print("Pika pipeline profile (no GPU in the picture)\n")

    recording, record = stage("load_recording",
                              lambda: pika_replay.load_recording(args.capture), 1)
    out["stages"]["load_recording"] = record
    control = None
    if control_dir:
        control = pika_replay.load_recording(control_dir)

    negotiated = recording["negotiated"]
    width, height = negotiated["width"], negotiated["height"]

    found, rejects, summary_note = pika_scene.observations(recording)
    labelled = [o for o in found if "lit" in o]
    _, record = stage("observations (frame grouping)",
                      lambda: pika_scene.observations(recording), args.repeat)
    out["stages"]["observations"] = record

    def build_patterns():
        lit_frames, patterns = [], []
        for observation in labelled:
            lit = np.frombuffer(pika_scene.buffer_of(recording, observation["lit"]),
                                dtype=np.uint8).reshape(height, width)
            ambient = np.frombuffer(pika_scene.buffer_of(recording, observation["ambient"]),
                                    dtype=np.uint8).reshape(height, width)
            lit_frames.append(lit)
            patterns.append(pika_scene.pattern_difference(lit, ambient))
        return lit_frames, patterns

    (lit_frames, patterns), record = stage(
        "pattern_difference x%d" % len(labelled), build_patterns, args.repeat)
    out["stages"]["pattern_difference"] = record
    out["observations"] = len(labelled)
    out["frame"] = {"width": width, "height": height}

    control_mean = control_note = None
    if control is not None:
        control_mean, control_note = pika_scene._control_difference(control, width, height)

    meta = {
        "recording": str(recording["directory"]),
        "fourcc": recording["fourcc"], "width": width, "height": height,
        "fps": negotiated.get("fps"),
        "observations": len(labelled), "unlabelled_observations": 0,
        "rejects": rejects,
        "illumination": recording["manifest"].get("illumination") or {},
    }

    def summarize(tracer):
        return pika_scene.summarize_patterns(
            patterns, lit_frames, width, height, meta=meta,
            control_mean=control_mean, control_note=control_note,
            trace=(tracer is not None), tracer=tracer or "lines")

    summary_plain, record = stage("summarize (no tracing)",
                                  lambda: summarize(None), args.repeat)
    out["stages"]["summarize_no_trace"] = record
    summary_lines, record = stage("summarize (band tracer)",
                                  lambda: summarize("lines"), args.repeat)
    out["stages"]["summarize_lines"] = record
    summary_curves, record = stage("summarize (curve tracer)",
                                   lambda: summarize("curves"), args.repeat)
    out["stages"]["summarize_curves"] = record
    out["derived"] = {
        "trace_lines_seconds_median": (out["stages"]["summarize_lines"]["seconds_median"]
                                       - out["stages"]["summarize_no_trace"]["seconds_median"]),
        "trace_curves_seconds_median": (out["stages"]["summarize_curves"]["seconds_median"]
                                        - out["stages"]["summarize_no_trace"]["seconds_median"]),
    }
    print("%-38s %10.4f s   (summarize minus no-trace)"
          % ("  derived: band tracing", out["derived"]["trace_lines_seconds_median"]))
    print("%-38s %10.4f s   (summarize minus no-trace)"
          % ("  derived: curve tracing", out["derived"]["trace_curves_seconds_median"]))

    try:
        pika_depth = _load_module("pika_depth", os.path.join(ROOT, "tools/pika_depth.py"))
        calibration = pika_depth.load_calibration(args.calibration)
        _, record = stage("reconstruct (pika_depth)",
                          lambda: pika_depth.reconstruct(summary_lines, calibration),
                          args.repeat)
        out["stages"]["reconstruct"] = record
    except Exception as exc:  # a refused summary must not blank the whole profile
        out["stages"]["reconstruct"] = {"error": "%s: %s" % (type(exc).__name__, exc)}
        print("%-38s refused: %s" % ("reconstruct (pika_depth)", exc))

    try:
        import all3dscan_engine as engine
    except ImportError:
        engine = None
        print("\nall3dscan_engine not importable: skipping the Rust stages")
    if engine is not None:
        frames = [p for p in patterns]
        _, record = stage("rust pika_trace_curves (per frame)",
                          lambda: [engine.pika_trace_curves(p, min_signal=1.0,
                                                            axis="vertical")
                                   for p in frames],
                          args.repeat,
                          notes="%d difference frames per repetition; divide by %d "
                                "for per-frame" % (len(frames), len(frames)))
        out["stages"]["rust_trace_curves_per_frame"] = {
            **record,
            "seconds_per_frame_median": record["seconds_median"] / len(frames),
            "seconds_per_frame_min": record["seconds_min"] / len(frames),
        }
        print("%-38s %10.4f s / frame"
              % ("  rust trace per frame",
                 out["stages"]["rust_trace_curves_per_frame"]["seconds_per_frame_median"]))

        def fusion_run():
            # MOCK ONLY. A 640x480 mock frame carries ~300k points; a
            # reconstructed Pika line-scan frame carries ~1,500. The
            # per-add number below belongs to a workload the Pika
            # never produces and must not set priorities. Real-cloud
            # numbers: engine_rust `fusion::bench::
            # add_timings_on_saved_m4_frames` (cargo test --release
            # --lib fusion -- --ignored): 1.2-3.1 ms per add, 0.13 ms
            # for the downsample stage. This mock stays only to watch
            # the O(model) term grow with an artificially dense model.
            sensor = engine.MockDepthSensor(640, 480, seed=1)
            fusion = engine.Fusion()
            added = 0
            for _ in range(8):
                frame = sensor.capture_frame()
                fusion.add(frame.points, frame.colors, frame.normals,
                           depth_mm=frame.depth_mm)
                added += 1
            return added

        _, record = stage("fusion add x8 (640x480 mock)", fusion_run,
                          max(2, args.repeat // 2),
                          notes="proxy: no saved Pika cloud at this size yet; "
                                "mock 640x480 point cloud")
        out["stages"]["fusion_add"] = {
            **record,
            "seconds_per_add_median": record["seconds_median"] / 8,
            "mock_only": True,
        }
        print("%-38s %10.4f s / add"
              % ("  fusion per add", out["stages"]["fusion_add"]["seconds_per_add_median"]))

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as handle:
        json.dump(out, handle, indent=1)
    print("\nwrote %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
