#!/usr/bin/env python3
"""Average one frames-NN-* period's frames per camera slot into raw u8 bins.

The live debug log interleaves the two cameras inside one period: the
manifest's `exposure_slot` is the device's own camera tag (0 = left IR,
1 = right IR). This reproduces scratchpad/live_avgs/recNN_{0,1}.bin from
debug_logs/<live>/frames-NN-*/frames.raw, so any other capture can be fed
to the same line-stereo bench.

usage: make_avgs.py <live_dir> <frames_dir_name> <out_prefix>
  e.g. make_avgs.py debug_logs/live-2026-12-11-141319 frames-03-141319 /tmp/gen03
"""
import json
import sys

import numpy as np


def main():
    live, frames_name, out = sys.argv[1:4]
    man = json.load(open(f"{live}/{frames_name}/manifest.json"))
    raw = np.fromfile(f"{live}/{frames_name}/frames.raw", dtype=np.uint8)
    n = len(man["frames"])
    frames = raw[: n * 1228800].reshape(n, 960, 1280)
    for slot in (0, 1):
        idx = [i for i, f in enumerate(man["frames"]) if f.get("exposure_slot") == slot]
        if not idx:
            print(f"slot {slot}: no frames")
            continue
        avg = frames[idx].astype(np.float64).mean(axis=0)
        avg.astype(np.uint8).tofile(f"{out}_{slot}.bin")
        print(f"slot {slot}: {len(idx)} frames -> {out}_{slot}.bin")


if __name__ == "__main__":
    main()