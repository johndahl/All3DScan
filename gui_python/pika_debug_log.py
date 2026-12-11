"""A standing debug log for live Pika reconstruction.

Almost every live run says *something* over the viewport: a scale caveat, a
match count, or a whole refusal ("Nothing reconstructed: ..."). Those words
arrive and vanish with the next period, and the frames that produced them are
gone too - so the interesting refusal is never available to look at after the
fact. This log keeps both halves of the evidence:

* `log.jsonl` - one line per live reconstruction (and per failure, and per
  change in the gathering-reason note): status, seconds, point count,
  traced/fitted/matched, rejection counts, the problems list and the exact
  warning the window showed. Warning frequencies can be counted off this
  file without ever opening a frame.
* `frames-NN-hhmmss/` - the periods that produced a *warned* result, written
  in the same format `tools/pika_capture.py --out` writes (frames.raw +
  manifest.json), so every existing offline tool replays them unchanged:
  `tools/pika_look.py` to look, `tools/pika_depth.py --calibration ...` to
  re-run the reconstruction, the GUI's File ▸ Open Pika capture once the
  folder sits under `captures/`. A clean reconstruction logs its line and
  keeps no frames, unless DEBUGFRAMES_ENV is set or the app runs with
  `--sample-frames` (which also keeps clean results' frames, rate-limited).
  A recording made while the Pika's colour camera was feeding also carries
  `color.jpg` - the scene the scanner was looking at, from the "RG" node -
  and the log line says so under `color`: the numbers on their own do not
  say what the scanner saw, and a reader who has never held the unit needs
  the scene as much as the trace.

The manifest entries carry what the live stream knew: the device's camera
tag (3084/3340) as a metadata record when the period arrived labelled, and
the lit/ambient bit always (the app only sends periods whose darker half is
established by level evidence). The timestamps are synthetic and evenly
spaced - the live buffers arrive with real ones, but the pairing evidence
here is the app's decision, not a claim about when the photons landed.

Frame recordings are the expensive half (16 periods is ~40 MB), so a session
keeps at most `max_recordings` of them and deletes the oldest. The log lines
are never pruned: they are what "almost always warns" is measured against.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]

#: Where sessions go. Outside `captures/` on purpose: these are evidence for
#: debugging, not bench recordings, and the captures catalogue is curated.
DEFAULT_LOG_ROOT = ROOT / "debug_logs"

#: Frame recordings kept per session before the oldest is deleted. Sized for
#: a laptop disk: ~6 x 40 MB worst case. The JSONL lines are kept whatever
#: this is.
DEFAULT_MAX_RECORDINGS = 6

#: How much history frame *sampling* keeps. Started with `--sample-frames HZ`
#: the log also writes the periods of a *clean* result, at most once every
#: 1/HZ seconds; the retention cap is raised to cover SAMPLE_WINDOW_S at that
#: rate, so a sampled session is a usable time-series (60 s at 0.5 Hz is 30
#: recordings) rather than the default handful. Warned/refused recordings are
#: unaffected - always kept, up to the same cap.
SAMPLE_WINDOW_S = 60.0

#: Set to anything but "0" and the log also keeps frames for *clean preview*
#: results, not only warned or refused ones. A clean reconstruction says
#: nothing over the viewport, so by default its frames are the first to go -
#: but a diagnosis that needs the pixels of a cloud that *looks* fine (for
#: example settling which line a boundary fragment gets assigned to) turns it
#: on. Spelled like the ALL3DSCAN_* toggles the window reads elsewhere, and
#: read at construction so the app needs no code change to use it.
DEBUGFRAMES_ENV = "ALL3DSCAN_DEBUGFRAMES"

#: The cadence claimed for a written recording. The live stream's real rate
#: does not survive into memory (the app keeps a window of periods, not a
#: gap-faithful tape); the pairing offline tools need only be consistent,
#: and 20 Hz with a 10 ms intra-period gap is unambiguous at any fps half
#: threshold they derive.
RECORDING_FPS = 20.0
INTRA_PERIOD_GAP_US = 10_000

MANIFEST_NAME = "manifest.json"
RAW_NAME = "frames.raw"
COLOR_NAME = "color.jpg"

README = """Pika live reconstruction debug log

log.jsonl       one JSON line per live reconstruction attempt: the status,
                the problems list, the exact warning the window showed, the
                point counts, a `lines` summary (each reconstructed line's
                point count and mean depth/pixel position - diff consecutive
                lines to see which line's distance moved), the matcher
                settings a line-stereo job ran with (`stereo_floor`,
                `stereo_dedup`; null for fan jobs) and the illumination
                preset its frames were captured under (`illumination`), and
                - when frames were kept - the recording's directory name.
                Grep it to count
                which warning keeps happening:
                    grep -o '"problems": \\[[^]]*\\]' log.jsonl | sort | uniq -c

frames-NN-*/    the periods that produced a warned or refused result, in the
                pika_capture.py --out format, plus - when the Pika's colour
                camera was feeding - color.jpg, the scene the scanner was
                looking at (the manifest's `color` names it, and the log
                line's `color` gives its path). Replay them with the offline
                tools, e.g. from the repository root:
                    .venv/bin/python tools/pika_look.py debug_logs/<this>/frames-00-*
                    .venv/bin/python tools/pika_depth.py \\
                        --calibration captures/m4/depth_calibration.json \
                        debug_logs/<this>/frames-00-*
                or copy the directory under captures/ and open it from the
                app's File > Open Pika capture.

Frames are kept for warned or refused results, and - when ALL3DSCAN_DEBUGFRAMES
is set - for clean previews too. Every attempt logs a line. At most
%d frame recordings are kept per session, oldest deleted first.
""" % DEFAULT_MAX_RECORDINGS


def _line_summary(points):
    """One entry per reconstructed line: how many points it made, the mean
    depth and pixel position of them, and the fragments that fed it.

    A live result already carries every point's line identity and depth, but
    the record used to keep only counts. "The distance between the
    reconstructed lines changes" is a question about *which line's* depth
    moved, so consecutive log lines can now be diffed per identity: a line's
    mean depth jumping, a line appearing or vanishing, or identities being
    reassigned all show up here without opening a frame.

    The per-line mean is also a trap on a multi-surface scene. A fan line
    that crosses the bucket's front wall, rim and interior is fed by several
    traced fragments at different depths, and the single mean the window
    draws sits between them and drifts as the fragment mix changes - so "the
    line moved" can really be "a different fragment of the line is being
    drawn". Each line therefore also carries its fragments' own depths and
    pixel spans (keyed by the engine's `track_id`), which is what tells the
    two apart. Defensive by the module's rule - a point missing a field
    skips it, never raises into the window.
    """
    totals: dict = {}
    fragments: dict = {}
    for point in points:
        identity = str(point.get("identity") or "")
        entry = totals.setdefault(identity, {
            "n": 0,
            "depth_sum": 0.0, "depth_n": 0,
            "row_sum": 0.0, "row_n": 0,
            "column_sum": 0.0, "column_n": 0,
        })
        entry["n"] += 1
        for key, field in (("depth", "depth_mm"), ("row", "row"),
                           ("column", "column")):
            value = point.get(field)
            if value is not None:
                entry[key + "_sum"] += float(value)
                entry[key + "_n"] += 1
        track_id = point.get("track_id")
        if track_id is None:
            continue
        by_track = fragments.setdefault(identity, {})
        fragment = by_track.setdefault(track_id, {
            "track_id": track_id, "n": 0,
            "depth_sum": 0.0, "depth_n": 0,
            "depth_min": None, "depth_max": None,
            "row_min": None, "row_max": None,
            "column_min": None, "column_max": None,
        })
        fragment["n"] += 1
        depth = point.get("depth_mm")
        if depth is not None:
            depth = float(depth)
            fragment["depth_sum"] += depth
            fragment["depth_n"] += 1
            fragment["depth_min"] = (depth if fragment["depth_min"] is None
                                     else min(fragment["depth_min"], depth))
            fragment["depth_max"] = (depth if fragment["depth_max"] is None
                                     else max(fragment["depth_max"], depth))
        for axis in ("row", "column"):
            value = point.get(axis)
            if value is None:
                continue
            value = float(value)
            low, high = fragment[axis + "_min"], fragment[axis + "_max"]
            fragment[axis + "_min"] = value if low is None else min(low, value)
            fragment[axis + "_max"] = value if high is None else max(high, value)
    summary = []
    for identity in sorted(totals):
        entry = totals[identity]
        row = {"identity": identity, "n": entry["n"]}
        row["depth_mm"] = (round(entry["depth_sum"] / entry["depth_n"], 3)
                           if entry["depth_n"] else None)
        row["row"] = (round(entry["row_sum"] / entry["row_n"], 1)
                      if entry["row_n"] else None)
        row["column"] = (round(entry["column_sum"] / entry["column_n"], 1)
                         if entry["column_n"] else None)
        by_track = fragments.get(identity)
        if by_track:
            row["fragments"] = []
            for track_id in sorted(by_track):
                fragment = by_track[track_id]
                depth_n = fragment["depth_n"]
                row["fragments"].append({
                    "track_id": fragment["track_id"],
                    "n": fragment["n"],
                    "depth_mm": (round(fragment["depth_sum"] / depth_n, 3)
                                 if depth_n else None),
                    "depth_min": (round(fragment["depth_min"], 3)
                                  if fragment["depth_min"] is not None else None),
                    "depth_max": (round(fragment["depth_max"], 3)
                                  if fragment["depth_max"] is not None else None),
                    "row_min": (round(fragment["row_min"], 1)
                                if fragment["row_min"] is not None else None),
                    "row_max": (round(fragment["row_max"], 1)
                                if fragment["row_max"] is not None else None),
                    "column_min": (round(fragment["column_min"], 1)
                                   if fragment["column_min"] is not None else None),
                    "column_max": (round(fragment["column_max"], 1)
                                   if fragment["column_max"] is not None else None),
                })
        summary.append(row)
    return summary


class LiveDebugLog:
    """Appends live reconstruction results, and warned ones' frames, to disk.

    Nothing here raises into the window: a debug log that can break the app
    it is debugging is worse than no log. Every write failure is swallowed
    and reported through `last_error` so the window can show it if it likes.
    """

    def __init__(self, root: Path | None = None,
                 max_recordings: int = DEFAULT_MAX_RECORDINGS,
                 keep_preview_frames: bool | None = None,
                 sample_hz: float | None = None) -> None:
        self._root = Path(root) if root is not None else DEFAULT_LOG_ROOT
        self._max_recordings = max(0, int(max_recordings))
        # None means "ask the environment": the window builds this log bare,
        # so a diagnostic turns preview frames on without touching app code.
        # An explicit True/False (a test, a future menu item) wins over the env.
        if keep_preview_frames is None:
            keep_preview_frames = os.environ.get(DEBUGFRAMES_ENV, "0") != "0"
        self._keep_preview_frames = bool(keep_preview_frames)
        # Automatic frame sampling (`--sample-frames HZ`): also write the
        # periods of a *clean* result, at most one recording every
        # 1/sample_hz seconds. None or a non-positive rate leaves sampling
        # off. Raising the cap to SAMPLE_WINDOW_S at that rate keeps a
        # sampled session about a minute of history.
        self._sample_hz = (float(sample_hz)
                           if sample_hz is not None and sample_hz > 0
                           else None)
        if self._sample_hz is not None:
            self._max_recordings = max(
                self._max_recordings,
                math.ceil(self._sample_hz * SAMPLE_WINDOW_S))
        self._last_sample: float | None = None
        self._session: Path | None = None
        self._recordings: list[Path] = []
        self._recording_seq = 0
        self._last_note = ""
        self.last_error = ""

    # -- session ------------------------------------------------------------

    def new_session(self) -> Path | None:
        """Start (over) the session directory. Created lazily on the first
        line that needs it, so an app that never reconstructs leaves no
        empty folder behind."""
        self._session = None
        self._recordings = []
        self._recording_seq = 0
        self._last_note = ""
        self._last_sample = None
        return None

    @property
    def session_dir(self) -> Path | None:
        """The session directory, or None while nothing has been written.
        Asking must not create it: the menu that opens the log uses this,
        and an app that never reconstructed should not leave an empty
        folder behind just because the menu was opened."""
        return self._session

    def _ensure_session(self) -> Path | None:
        """The session directory, created on first write. None if it could
        not be created (the failure is reported through `last_error`)."""
        if self._session is not None:
            return self._session
        stamp = time.strftime("%Y-%m-%d-%H%M%S")
        base = self._root / f"live-{stamp}"
        directory, suffix = base, 1
        while directory.exists():
            # Two sessions inside one clock second must not share a folder:
            # stopping and restarting live reconstruction is exactly the
            # sequence that follows a confusing run.
            suffix += 1
            directory = self._root / f"live-{stamp}-{suffix}"
        try:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "README.txt").write_text(README)
        except OSError as exc:
            self.last_error = f"cannot create {directory}: {exc}"
            return None
        self._session = directory
        return directory

    # -- log lines ----------------------------------------------------------

    def _append(self, record: dict) -> None:
        directory = self._ensure_session()
        if directory is None:
            return
        record.setdefault("ts", time.strftime("%Y-%m-%d %H:%M:%S"))
        try:
            with open(directory / "log.jsonl", "a") as handle:
                handle.write(json.dumps(record, sort_keys=True) + "\n")
        except OSError as exc:
            self.last_error = f"cannot write log.jsonl: {exc}"

    def log_result(self, periods, calibration_path, preview: dict,
                   seconds: float, slots=None, tape=None,
                   stereo_floor=None, stereo_dedup=None,
                   illumination=None, color=None) -> None:
        """One live reconstruction came back (cloud or refusal).

        `periods` is exactly what was sent to the worker - the pairs are
        kept for the recording only if this result warned, but the counts
        line is written whatever happened. `tape` is the operator tape
        reading the job ran with, as read: null when the field was blank,
        so a log line says whether a result was tape-anchored or not.
        `stereo_floor` and `stereo_dedup` are the matcher settings a
        line-stereo job ran with (null for fan jobs); `illumination` is the
        preset the job's frames were captured under, as the unit last
        reported it, so a result can be tied to the light it was taken in.
        `color` is the Pika colour camera's newest frame as the JPEG bytes
        the node delivered, kept as color.jpg beside the recording when one
        is written: the scene beside the numbers, for a reader who has never
        held the unit. None - no colour node, or none delivering yet - keeps
        no picture, and the log says nothing about one.
        """
        result = preview.get("result") or {}
        matching = result.get("matching") or {}
        problems = list(preview.get("problems") or [])
        record = {
            "event": "result",
            "seconds": round(float(seconds), 3),
            "status": preview.get("status"),
            "periods": len(periods),
            # Which IR camera's view this result ran on, when the window
            # routed per camera: 0/1 the camera bit, None the merged
            # difference. Says whether a refusal was one camera's scene or
            # both cameras' lines mixed.
            "camera_bit": preview.get("camera_bit"),
            # Which camera half the ENGINE's selector chose: on a
            # two-camera calibration reconstruct_scene keeps the richer
            # half even on a bit-routed scene, and that choice can
            # alternate job to job. camera_bit is the routing request,
            # this is the answer - a log whose camera name flips between
            # jobs says the rich-cloud selector moved the cloud; one
            # that never flips exonerates it. Null when the calibration
            # knows no cameras.
            "camera": result.get("camera"),
            "tape_mm": tape,
            # The signal floor a line-stereo job ran with, as read: null for
            # fan jobs, so a log line says whether a refusal was the scene
            # or the floor the matcher was handed.
            "stereo_floor": stereo_floor,
            # The track-dedup radius (px) a line-stereo job ran with: null
            # for fan jobs. Says whether two near neighbours were merged
            # into one line before matching.
            "stereo_dedup": stereo_dedup,
            # The illumination preset this job's frames were captured under
            # (the unit's own last report, e.g. "line-mode-0"), so a result
            # can be tied to the light it was taken in. Null when unknown.
            "illumination": illumination,
            "calibration": str(calibration_path),
            "calibration_status": (preview.get("calibration") or {}).get(
                "status"),
            "points": len(result.get("points") or []),
            "traced": matching.get("traced"),
            "fitted": matching.get("fitted"),
            "matched": matching.get("matched"),
            "by_position": matching.get("by_position"),
            # Fix 2's drop report: what position matching could not place
            # is counted here, so a partial cloud's log line says what it
            # lost instead of the scene being refused whole.
            "dropped": matching.get("dropped"),
            "dropped_ids": matching.get("dropped_ids"),
            "rejected_counts": result.get("counts") or {},
            # The temporal gate's hold list: lines whose depth jumped while
            # their column held, withheld from this job's cloud. Null when the
            # gate held nothing, or when this was not a stereo job.
            "temporal_dropped": result.get("temporal_dropped"),
            "warning": preview.get("warning"),
            "problems": problems,
            # Per-reconstructed-line depths/positions. The jitter question
            # ("the distance between the reconstructed lines changes") is
            # about which line's depth moved, and a count cannot answer it;
            # this can, per identity, without a frame.
            "lines": _line_summary(result.get("points") or []),
        }
        keep = (bool(problems) or preview.get("cloud") is None
                or self._keep_preview_frames)
        if not keep and self._sample_hz is not None:
            # Sampling: a clean result's frames are kept too, but at most one
            # recording every 1/sample_hz seconds, so a 20 Hz job stream
            # leaves a usable time-series instead of burning the cap.
            now = time.monotonic()
            if (self._last_sample is None
                    or now - self._last_sample >= 1.0 / self._sample_hz):
                keep = True
                self._last_sample = now
        if keep:
            directory = self._write_recording(periods, slots, color)
            if directory:
                record["recording"] = directory
                # `directory` is the recording's name inside the session, not
                # a path: the picture is looked for beside it there.
                if (self._session / directory / COLOR_NAME).exists():
                    record["color"] = f"{directory}/{COLOR_NAME}"
        self._append(record)

    def log_failure(self, periods, calibration_path, reason: str,
                    slots=None, color=None) -> None:
        """The worker could not run the reconstruction at all. The frames
        are kept: a shape mismatch is exactly the thing worth replaying."""
        directory = self._write_recording(periods, slots, color)
        record = {
            "event": "failure",
            "reason": reason,
            "periods": len(periods),
            "calibration": str(calibration_path),
            "recording": directory,
        }
        if directory and (self._session / directory / COLOR_NAME).exists():
            record["color"] = f"{directory}/{COLOR_NAME}"
        self._append(record)

    def log_note(self, text: str, **extra) -> None:
        """A gathering-stage note (why arriving periods are not usable).
        Only logged when the reason *changes*: these repeat every frame."""
        if text == self._last_note:
            return
        self._last_note = text
        self._append({"event": "note", "note": text, **extra})

    # -- frame recordings ----------------------------------------------------

    def _write_recording(self, periods, slots, color=None) -> str | None:
        """Write the periods in the pika_capture recording format.

        `periods` holds (ambient, lit) pairs - the app only sends periods
        whose darker half is established, so the order is known, not
        guessed. `slots`, when given, is a per-period (ambient_tag, lit_tag)
        pair from the device's own metadata; it rides in as a metadata
        record whose field 1 is the camera tag (what
        `pika_depth.camera_tag_of` reads) so per-camera replay works too.
        `color` is the Pika colour camera's newest frame, written as
        color.jpg beside the raw capture when there is one: the scene the
        scanner was looking at, for a reader the trace alone cannot place.
        """
        directory = self._ensure_session()
        if directory is None or not periods:
            return None
        first = np.asarray(periods[0][1])
        if first.ndim != 2:
            return None
        height, width = first.shape
        # A per-session counter, never the count of kept recordings: at the
        # eviction cap that count is constant, so two warned results inside
        # one clock second (live reconstructs about twice a second) collide
        # on the name - and a collision used to rmtree the existing
        # recording it collided with, eating the newest evidence. The
        # counter outlives evictions: names never repeat in a session.
        self._recording_seq += 1
        name = "frames-%02d-%s" % (self._recording_seq,
                                   time.strftime("%H%M%S"))
        target = directory / name
        frame_bytes = int(first.dtype.itemsize) * width * height
        created = False
        try:
            target.mkdir(parents=True, exist_ok=False)
            created = True
            entries, payload = [], bytearray()
            index = 0
            for period, (ambient, lit) in enumerate(periods):
                ambient = np.ascontiguousarray(np.asarray(ambient, np.uint8))
                lit = np.ascontiguousarray(np.asarray(lit, np.uint8))
                tag_ambient = tag_lit = None
                if slots and period < len(slots) and slots[period]:
                    tag_ambient, tag_lit = slots[period]
                for frame, lit_bit, tag in (
                        (ambient, 0, tag_ambient), (lit, 1, tag_lit)):
                    stamp = (period * 1_000_000 // int(RECORDING_FPS)
                             + (INTRA_PERIOD_GAP_US if lit_bit else 0))
                    entry = {
                        "index": index,
                        "sequence": index,
                        "bytes": len(frame.tobytes()),
                        "offset": len(payload),
                        "kernel_ts_us": stamp,
                        # The exposure bit, stated directly: the offline
                        # tools accept this fixture form beside the record
                        # form, and it survives even without a camera tag.
                        "exposure_slot": lit_bit,
                    }
                    if tag is not None:
                        # A UVCH-shaped record: field 1 is the camera tag,
                        # field 4's low bit the exposure tag.
                        entry["metadata"] = {"records": [
                            {"fields": [0, int(tag), 0, 0, lit_bit]}]}
                    payload += frame.tobytes()
                    entries.append(entry)
                    index += 1
            manifest = {
                "source": "pika-live-debug",
                "note": "periods taken from the live stream; timestamps are "
                        "synthetic and evenly spaced, lit/ambient order is "
                        "the app's level-decided order, and camera tags are "
                        "the device's own where the period was labelled",
                "negotiated": {
                    "fourcc": "GREY",
                    "width": width, "height": height,
                    "frame_bytes": frame_bytes, "fps": RECORDING_FPS,
                },
                "frames": entries,
            }
            (target / RAW_NAME).write_bytes(bytes(payload))
            if self._write_color(target, color):
                manifest["color"] = COLOR_NAME
            (target / MANIFEST_NAME).write_text(
                json.dumps(manifest, indent=2) + "\n")
        except OSError as exc:
            self.last_error = f"cannot write {target}: {exc}"
            # Only remove what this call created. A failed name collision
            # must leave the recording it collided with standing.
            if created:
                shutil.rmtree(target, ignore_errors=True)
            return None
        self._recordings.append(target)
        while len(self._recordings) > self._max_recordings:
            oldest = self._recordings.pop(0)
            shutil.rmtree(oldest, ignore_errors=True)
        return name

    def _write_color(self, target: Path, frame) -> bool:
        """The Pika colour camera's newest frame as color.jpg beside the raw
        capture. The frame is the JPEG bytes exactly as the node delivered
        them - measured 2026-12-09, the RG node enumerates YUYV but only MJPG
        streams - so writing it is a copy, not a decode: the picture is
        evidence of a scene, not input to a replay, and re-encoding it would
        only lose quality. An absent frame is not a failure; a frame that is
        not a JPEG is a line in last_error and no file, by the module's rule.
        """
        if frame is None:
            return False
        try:
            data = bytes(frame)
        except TypeError as exc:
            self.last_error = f"cannot write color.jpg: {exc}"
            return False
        if len(data) < 4 or data[:2] != b"\xff\xd8" or data[-2:] != b"\xff\xd9":
            self.last_error = (f"cannot write color.jpg: frame is not a JPEG "
                               f"({len(data)} bytes)")
            return False
        try:
            (target / COLOR_NAME).write_bytes(data)
        except OSError as exc:
            self.last_error = f"cannot write color.jpg: {exc}"
            return False
        return True
