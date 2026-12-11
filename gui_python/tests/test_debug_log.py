"""Tests for the live-reconstruction debug log and the reconstruction pairing.

The debug log's promise is that a warned live result can be replayed after
the fact: the frames it writes must load with the UNCHANGED offline tools.
So the round trip here goes through `pika_replay.load_recording` and
`observations` - the same code `pika_look` and `pika_depth` use - rather
than through a format the logger defines for itself.

Run from the repository root:

    .venv/bin/python -m unittest discover -s gui_python/tests
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np

GUI_DIR = Path(__file__).resolve().parents[1]
ROOT = GUI_DIR.parent
sys.path.insert(0, str(GUI_DIR))
sys.path.insert(0, str(ROOT / "tools"))

import pika_debug_log  # noqa: E402
import pika_replay  # noqa: E402
import pika_depth  # noqa: E402

import app  # noqa: E402


def fake_period(rng, height=6, width=8, ambient_mean=10, lit_mean=60):
    """An (ambient, lit) pair the level machinery can tell apart."""
    ambient = rng.normal(ambient_mean, 1, (height, width)).clip(0, 255)
    lit = rng.normal(lit_mean, 1, (height, width)).clip(0, 255)
    return ambient.astype(np.uint8), lit.astype(np.uint8)


def warned_preview():
    return {
        "status": "refused",
        "cloud": None,
        "problems": ["this scene traced 9 laser lines, but position matching "
                     "could not place every one of them"],
        "warning": "Nothing reconstructed: this scene traced 9...",
        "result": {"points": [], "counts": {"out-of-range": 3},
                   "matching": {"traced": 9, "fitted": 7, "matched": 0,
                                "by_position": False}},
        "calibration": {"status": "validated"},
    }


def clean_preview():
    xyz = np.zeros((4, 3), np.float32)
    return {
        "status": "preview",
        "cloud": (xyz, np.zeros((4, 3), np.uint8),
                  np.zeros((4, 3), np.float32), None),
        "problems": [],
        "warning": "Experimental Pika preview - metric scale unverified.",
        "result": {"points": [{}] * 4, "counts": {},
                   "matching": {"traced": 7, "fitted": 7, "matched": 7,
                                "by_position": True}},
        "calibration": {"status": "validated"},
    }


def fake_color_jpeg(height=6, width=8):
    """A real JPEG the way the Pika's colour node delivers one: bytes the log
    writes as they arrived. Pillow encodes it here the way the camera's
    firmware does there, so the fixture is a genuine JPEG and not a marker
    stub - the log's contract is that the file on disk is the frame it was
    given, byte for byte."""
    import io

    from PIL import Image

    rng = np.random.default_rng(3)
    array = rng.integers(0, 256, (height, width, 3), dtype=np.uint8)
    buffer = io.BytesIO()
    Image.fromarray(array).save(buffer, format="JPEG")
    return buffer.getvalue()


class DebugLogReplayTests(unittest.TestCase):
    """What the logger writes, the offline tools read - unchanged."""

    def setUp(self):
        self.rng = np.random.default_rng(7)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "logs"
        self.periods = [fake_period(self.rng) for _ in range(4)]
        self.slots = [(3340, 3084)] * 4  # darker tag first, lit tag second

    def preview_saved(self, log, preview, slots=None):
        log.log_result(self.periods, "some/cal.json", preview, 0.3,
                       slots=slots)
        session = log.session_dir
        self.assertIsNotNone(session, log.last_error)
        recordings = sorted(session.glob("frames-*"))
        self.assertEqual(len(recordings), 1)
        return session, recordings[0]

    def test_a_warned_result_replays_with_the_offline_tools(self):
        log = pika_debug_log.LiveDebugLog(root=self.root)
        session, recording = self.preview_saved(log, warned_preview(),
                                                slots=self.slots)
        loaded = pika_replay.load_recording(str(recording))
        found, rejects, _summary = pika_replay.observations(loaded)
        self.assertEqual(rejects, [])
        self.assertEqual(len(found), len(self.periods))
        for observation in found:
            self.assertIn("lit", observation,
                          "levels did not cluster: the offline tools would "
                          "refuse to label this recording")
        # The written frames really are the periods that were sent.
        first = found[0]
        written_lit = np.frombuffer(
            pika_replay.buffer_of(loaded, first["lit"]), np.uint8
        ).reshape(6, 8)
        self.assertTrue(np.array_equal(written_lit, self.periods[0][1]))

    def test_the_camera_tags_ride_in_and_survive_replay(self):
        log = pika_debug_log.LiveDebugLog(root=self.root)
        _session, recording = self.preview_saved(log, warned_preview(),
                                                 slots=self.slots)
        loaded = pika_replay.load_recording(str(recording))
        found, _rejects, _summary = pika_replay.observations(loaded)
        tags = [pika_depth.camera_tag_of(observation["lit"])
                for observation in found]
        self.assertEqual(tags, [3084] * len(found))
        ambient_tags = [pika_depth.camera_tag_of(observation["ambient"])
                        for observation in found]
        self.assertEqual(ambient_tags, [3340] * len(found))

    def test_unlabelled_periods_still_label_by_level(self):
        log = pika_debug_log.LiveDebugLog(root=self.root)
        _session, recording = self.preview_saved(log, warned_preview(),
                                                 slots=None)
        loaded = pika_replay.load_recording(str(recording))
        found, _rejects, _summary = pika_replay.observations(loaded)
        self.assertEqual(len(found), len(self.periods))
        for observation in found:
            self.assertIn("lit", observation)
            self.assertIsNone(pika_depth.camera_tag_of(observation["lit"]))

    def test_a_clean_result_logs_a_line_and_keeps_no_frames(self):
        log = pika_debug_log.LiveDebugLog(root=self.root)
        log.log_result(self.periods, "some/cal.json", clean_preview(), 0.2)
        session = log.session_dir
        self.assertEqual(list(session.glob("frames-*")), [])
        lines = (session / "log.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        import json
        record = json.loads(lines[0])
        self.assertEqual(record["event"], "result")
        self.assertEqual(record["matched"], 7)
        self.assertNotIn("recording", record)

    def test_the_temporal_gate_hold_list_rides_in_the_record(self):
        # The gate's withhold list is part of the result, so the log line says
        # which lines a job's cloud left out and at what reference - the
        # observable trail for "the distance between the lines jumped".
        log = pika_debug_log.LiveDebugLog(root=self.root)
        preview = clean_preview()
        preview["result"]["temporal_dropped"] = [
            {"identity": "line-3", "column": 771.0, "depth_mm": 184.0,
             "held_mm": 216.0, "n": 12}]
        log.log_result(self.periods, "some/cal.json", preview, 0.2,
                       stereo_floor=25.0)
        session = log.session_dir
        import json
        record = json.loads((session / "log.jsonl").read_text().strip())
        self.assertEqual(record["temporal_dropped"],
                         [{"identity": "line-3", "column": 771.0,
                           "depth_mm": 184.0, "held_mm": 216.0, "n": 12}])
        self.assertEqual(record["stereo_floor"], 25.0)

    def test_the_matcher_settings_and_illumination_ride_in_the_record(self):
        # The floor, the dedup radius and the light preset are what a job ran
        # with; a log line carrying them ties a result to the exact matcher
        # settings and illumination it was produced under.
        log = pika_debug_log.LiveDebugLog(root=self.root)
        log.log_result(self.periods, "some/cal.json", clean_preview(), 0.2,
                       stereo_floor=25.0, stereo_dedup=10.0,
                       illumination="line-mode-0")
        session = log.session_dir
        import json
        record = json.loads((session / "log.jsonl").read_text().strip())
        self.assertEqual(record["stereo_floor"], 25.0)
        self.assertEqual(record["stereo_dedup"], 10.0)
        self.assertEqual(record["illumination"], "line-mode-0")

    def test_a_fan_result_logs_null_matcher_settings_but_keeps_the_light(self):
        # Fan jobs carry no floor or dedup, but the light they ran under is
        # still worth a log line.
        log = pika_debug_log.LiveDebugLog(root=self.root)
        log.log_result(self.periods, "some/cal.json", clean_preview(), 0.2,
                       illumination="speckle-lit")
        session = log.session_dir
        import json
        record = json.loads((session / "log.jsonl").read_text().strip())
        self.assertIsNone(record["stereo_floor"])
        self.assertIsNone(record["stereo_dedup"])
        self.assertEqual(record["illumination"], "speckle-lit")

    def test_a_clean_result_keeps_frames_when_preview_frames_are_asked_for(
            self):
        # The fragment-hop trigger question needs the pixels of a cloud that
        # *looks* fine, so keeping frames for clean previews is the one knob
        # that makes that capture possible. Same replay path as a warned
        # result: the offline tools must load what it writes unchanged.
        log = pika_debug_log.LiveDebugLog(root=self.root,
                                          keep_preview_frames=True)
        session, recording = self.preview_saved(log, clean_preview())
        import json
        record = json.loads((session / "log.jsonl").read_text())
        self.assertEqual(record["status"], "preview")
        self.assertEqual(record["recording"], recording.name)
        loaded = pika_replay.load_recording(str(recording))
        found, rejects, _summary = pika_replay.observations(loaded)
        self.assertEqual(rejects, [])
        self.assertEqual(len(found), len(self.periods))

    def test_the_debugframes_environment_variable_turns_preview_frames_on(
            self):
        # The window builds LiveDebugLog bare, so the diagnostic flips it
        # through the environment; an explicit constructor value still wins.
        self.addCleanup(os.environ.pop, pika_debug_log.DEBUGFRAMES_ENV, None)
        os.environ[pika_debug_log.DEBUGFRAMES_ENV] = "1"
        log = pika_debug_log.LiveDebugLog(root=self.root)
        session, _recording = self.preview_saved(log, clean_preview())
        import json
        record = json.loads((session / "log.jsonl").read_text())
        self.assertIn("recording", record)
        forced_off = pika_debug_log.LiveDebugLog(root=self.root,
                                                 keep_preview_frames=False)
        forced_off.log_result(self.periods, "some/cal.json", clean_preview(),
                              0.2)
        self.assertEqual(list(forced_off.session_dir.glob("frames-*")), [])

    def test_a_partial_result_logs_what_was_dropped(self):
        # Fix 2 (operator decision 2026-12-06): a partial cloud's log line
        # says how many tracked lines position matching could not place and
        # which, instead of the whole scene being refused. The drop report is
        # what tells an operator reviewing the log what the cloud lost.
        import json
        log = pika_debug_log.LiveDebugLog(root=self.root)
        preview = clean_preview()
        preview["result"]["matching"].update(
            {"matched": 5, "by_position": False, "dropped": 2,
             "dropped_ids": ["line-5", "line-6"]})
        log.log_result(self.periods, "some/cal.json", preview, 0.2)
        record = json.loads((log.session_dir / "log.jsonl").read_text())
        self.assertEqual(record["event"], "result")
        self.assertEqual(record["matched"], 5)
        self.assertEqual(record["dropped"], 2)
        self.assertEqual(record["dropped_ids"], ["line-5", "line-6"])

    def test_the_record_says_which_camera_the_engine_chose(self):
        # The rich-cloud selector (reconstruct_scene keeping the richer
        # camera half) can answer differently from the routing request:
        # camera_bit is what the window asked for, camera is what the
        # engine's selector picked. A log line that carries both lets a
        # flipped camera name between jobs be seen without a frame.
        import json
        log = pika_debug_log.LiveDebugLog(root=self.root)
        preview = clean_preview()
        preview["camera_bit"] = 0
        preview["result"]["camera"] = "IR_R"
        log.log_result(self.periods, "some/cal.json", preview, 0.2)
        record = json.loads((log.session_dir / "log.jsonl").read_text())
        self.assertEqual(record["camera_bit"], 0)
        self.assertEqual(record["camera"], "IR_R")

    def test_a_calibration_without_cameras_logs_a_null_camera(self):
        import json
        log = pika_debug_log.LiveDebugLog(root=self.root)
        preview = clean_preview()  # no "camera" key in the result
        log.log_result(self.periods, "some/cal.json", preview, 0.2)
        record = json.loads((log.session_dir / "log.jsonl").read_text())
        self.assertIsNone(record["camera"])

    def test_the_line_depths_ride_in_the_record(self):
        # The jitter question ("the distance between the reconstructed lines
        # changes") is about which line's depth moved, so each result keeps
        # one entry per identity: the point count and the mean depth and pixel
        # position. Diffing consecutive log lines answers it without a frame.
        import json
        log = pika_debug_log.LiveDebugLog(root=self.root)
        preview = clean_preview()
        preview["result"]["points"] = [
            {"identity": "line-0", "depth_mm": 300.0, "row": 100.0,
             "column": 50.0},
            {"identity": "line-0", "depth_mm": 302.0, "row": 110.0,
             "column": 52.0},
            {"identity": "line-1", "depth_mm": 310.5, "row": 120.0,
             "column": 60.0},
        ]
        log.log_result(self.periods, "some/cal.json", preview, 0.2)
        record = json.loads((log.session_dir / "log.jsonl").read_text())
        lines = {entry["identity"]: entry for entry in record["lines"]}
        self.assertEqual(set(lines), {"line-0", "line-1"})
        self.assertEqual(lines["line-0"]["n"], 2)
        self.assertEqual(lines["line-0"]["depth_mm"], 301.0)
        self.assertEqual(lines["line-0"]["row"], 105.0)
        self.assertEqual(lines["line-1"]["n"], 1)
        self.assertEqual(lines["line-1"]["depth_mm"], 310.5)

    def test_a_line_split_across_fragments_keeps_each_one(self):
        # The bucket's internal motion is a line whose fragments straddle
        # two surfaces: the per-line mean sits between them and drifts as
        # the mix changes, so "the line moved" can really be "a different
        # fragment of the line is being drawn". The record keeps the
        # fragments apart - one identity, two track_ids, two depths - to
        # tell the two apart.
        import json
        log = pika_debug_log.LiveDebugLog(root=self.root)
        preview = clean_preview()
        preview["result"]["points"] = [
            {"identity": "line-1", "track_id": 3, "depth_mm": 219.0,
             "row": 420.0, "column": 500.0},
            {"identity": "line-1", "track_id": 3, "depth_mm": 219.5,
             "row": 430.0, "column": 502.0},
            {"identity": "line-1", "track_id": 7, "depth_mm": 260.0,
             "row": 510.0, "column": 505.0},
        ]
        log.log_result(self.periods, "some/cal.json", preview, 0.2)
        record = json.loads((log.session_dir / "log.jsonl").read_text())
        lines = {entry["identity"]: entry for entry in record["lines"]}
        # the mean the window draws sits between the two surfaces ...
        self.assertEqual(lines["line-1"]["depth_mm"], 232.833)
        # ... but the fragments are kept apart, each at its own depth.
        fragments = lines["line-1"]["fragments"]
        self.assertEqual([f["track_id"] for f in fragments], [3, 7])
        self.assertEqual(fragments[0]["depth_mm"], 219.25)
        self.assertEqual(fragments[0]["n"], 2)
        self.assertEqual(fragments[0]["row_min"], 420.0)
        self.assertEqual(fragments[0]["row_max"], 430.0)
        self.assertEqual(fragments[1]["depth_mm"], 260.0)
        self.assertEqual(fragments[1]["n"], 1)
        self.assertEqual(fragments[1]["row_min"], 510.0)
        self.assertEqual(fragments[1]["row_max"], 510.0)

    def test_points_without_depth_still_log_a_line_entry(self):
        # Defensive by the module's rule: a depth-only or field-less point
        # must not raise into the window, it just logs a null mean.
        import json
        log = pika_debug_log.LiveDebugLog(root=self.root)
        preview = clean_preview()
        preview["result"]["points"] = [{"identity": "line-0"}, {}]
        log.log_result(self.periods, "some/cal.json", preview, 0.2)
        record = json.loads((log.session_dir / "log.jsonl").read_text())
        identities = {entry["identity"] for entry in record["lines"]}
        self.assertEqual(identities, {"line-0", ""})
        for entry in record["lines"]:
            self.assertIsNone(entry["depth_mm"])

    def test_recordings_are_capped_and_the_lines_are_not(self):
        log = pika_debug_log.LiveDebugLog(root=self.root, max_recordings=2)
        for _ in range(3):
            log.log_result(self.periods, "some/cal.json", warned_preview(),
                           0.1, slots=self.slots)
        session = log.session_dir
        recordings = sorted(session.glob("frames-*"))
        self.assertEqual(len(recordings), 2)
        lines = (session / "log.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 3)
        # The deleted recording is the OLDEST: the newest evidence stays.
        # The log line still names it - lines are never rewritten - but the
        # directory is gone.
        import json
        kept = [json.loads(line).get("recording") for line in lines]
        self.assertEqual(kept[1:], [recording.name for recording in recordings])
        self.assertFalse((session / kept[0]).exists())

    def test_a_failure_keeps_its_frames(self):
        log = pika_debug_log.LiveDebugLog(root=self.root)
        log.log_failure(self.periods, "some/cal.json", "ValueError: bad shape",
                        slots=self.slots)
        session = log.session_dir
        self.assertEqual(len(list(session.glob("frames-*"))), 1)
        import json
        record = json.loads((session / "log.jsonl").read_text())
        self.assertEqual(record["event"], "failure")
        self.assertEqual(record["reason"], "ValueError: bad shape")

    def test_a_color_frame_rides_in_the_recording(self):
        """The scene beside the numbers: the colour node's JPEG, written as
        it arrived, named by the manifest and by the log line."""
        log = pika_debug_log.LiveDebugLog(root=self.root)
        jpeg = fake_color_jpeg()
        log.log_result(self.periods, "some/cal.json", warned_preview(), 0.3,
                       slots=self.slots, color=jpeg)
        session = log.session_dir
        self.assertEqual(log.last_error, "")
        import json
        record = json.loads((session / "log.jsonl").read_text())
        self.assertEqual(record["event"], "result")
        directory = session / record["recording"]
        self.assertEqual((directory / "color.jpg").read_bytes(), jpeg,
                         "the frame must be the JPEG as delivered, not a "
                         "re-encoding of it")
        manifest = json.loads((directory / "manifest.json").read_text())
        self.assertEqual(manifest["color"], "color.jpg")
        self.assertEqual(record["color"], f"{record['recording']}/color.jpg")

    def test_no_color_frame_keeps_no_picture_and_says_nothing(self):
        """A unit with no colour node - or one that has not delivered yet -
        records exactly what it recorded before: no picture, no error, no
        mention of one."""
        log = pika_debug_log.LiveDebugLog(root=self.root)
        log.log_result(self.periods, "some/cal.json", warned_preview(), 0.3,
                       slots=self.slots)
        session = log.session_dir
        self.assertEqual(log.last_error, "")
        import json
        record = json.loads((session / "log.jsonl").read_text())
        self.assertNotIn("color", record)
        directory = session / record["recording"]
        self.assertFalse((directory / "color.jpg").exists())
        manifest = json.loads((directory / "manifest.json").read_text())
        self.assertNotIn("color", manifest)

    def test_a_frame_that_is_not_a_jpeg_is_said_and_skipped(self):
        """A malformed frame is a line in last_error and no file, not a
        failure of the recording: the frames are the evidence, the picture
        is not required for them to mean anything."""
        log = pika_debug_log.LiveDebugLog(root=self.root)
        log.log_result(self.periods, "some/cal.json", warned_preview(), 0.3,
                       slots=self.slots, color=b"\x00\x01 not a JPEG at all")
        session = log.session_dir
        self.assertIn("not a JPEG", log.last_error)
        import json
        record = json.loads((session / "log.jsonl").read_text())
        self.assertNotIn("color", record)
        directory = session / record["recording"]
        self.assertFalse((directory / "color.jpg").exists())
        # The recording itself stands and replays.
        found, rejects, _summary = pika_replay.observations(
            pika_replay.load_recording(str(directory)))
        self.assertEqual(rejects, [])
        self.assertEqual(len(found), len(self.periods))

    def test_a_failure_keeps_its_color_frame(self):
        """A refusal is the likeliest thing worth seeing the scene of."""
        log = pika_debug_log.LiveDebugLog(root=self.root)
        jpeg = fake_color_jpeg()
        log.log_failure(self.periods, "some/cal.json", "ValueError: bad shape",
                        slots=self.slots, color=jpeg)
        session = log.session_dir
        import json
        record = json.loads((session / "log.jsonl").read_text())
        self.assertEqual(record["event"], "failure")
        directory = session / record["recording"]
        self.assertEqual((directory / "color.jpg").read_bytes(), jpeg)
        self.assertEqual(record["color"], f"{record['recording']}/color.jpg")

    def test_repeated_notes_log_once(self):
        log = pika_debug_log.LiveDebugLog(root=self.root)
        for _ in range(50):
            log.log_note("cannot tell the lit half from the ambient one")
        log.log_note("neither half of the frame carries a clear line pattern")
        session = log.session_dir
        lines = (session / "log.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)

    def test_warned_results_inside_one_clock_second_survive(self):
        """Live reconstructs about twice a second, so several warned results
        land inside the same clock second. Naming off `len(kept)` plus the
        clock collides once the eviction cap pins the count, and the
        failed-write cleanup used to rmtree the recording the collision
        hit - a run of warned results deleted all of its own evidence and
        the log lines pointed at directories that no longer existed."""
        log = pika_debug_log.LiveDebugLog(root=self.root, max_recordings=2)
        for _ in range(5):
            log.log_result(self.periods, "some/cal.json", warned_preview(),
                           0.1, slots=self.slots)
        self.assertEqual(log.last_error, "")
        session = log.session_dir
        import json
        lines = [json.loads(line) for line in
                 (session / "log.jsonl").read_text().splitlines()]
        names = [line["recording"] for line in lines]
        self.assertEqual(len(set(names)), len(names))
        for name in names[-2:]:
            self.assertTrue((session / name).is_dir(),
                            f"{name} logged but not on disk")
        for name in names[:-2]:
            self.assertFalse((session / name).exists())
        # And the newest survivor really replays.
        newest = names[-1]
        loaded = pika_replay.load_recording(str(session / newest))
        found, rejects, _summary = pika_replay.observations(loaded)
        self.assertEqual(rejects, [])
        self.assertEqual(len(found), len(self.periods))

    def test_a_session_starts_over_and_leaves_nothing_until_used(self):
        log = pika_debug_log.LiveDebugLog(root=self.root)
        self.assertIsNone(log.session_dir)  # untouched: no folder
        log.log_note("first")
        first = log.session_dir
        self.assertTrue(first.is_dir())
        log.new_session()
        log.log_note("first")  # a new session logs the note again
        second = log.session_dir
        self.assertNotEqual(first, second)
        self.assertEqual(len((second / "log.jsonl").read_text().splitlines()), 1)
        self.assertTrue((second / "README.txt").is_file())

    # -- automatic frame sampling (`--sample-frames HZ`) -------------------

    def test_sampling_keeps_frames_for_a_clean_result(self):
        # Sampling makes a *clean* result keep its periods too, so a session
        # that "looks fine" still leaves pixels to look at. The first sample
        # is due immediately. keep_preview_frames=False pins the cause to the
        # sampler, not the environment variable.
        log = pika_debug_log.LiveDebugLog(root=self.root, sample_hz=0.5,
                                          keep_preview_frames=False)
        session, recording = self.preview_saved(log, clean_preview())
        self.assertIn('"recording"', (session / "log.jsonl").read_text())

    def test_sampling_is_rate_limited(self):
        # At 0.5 Hz at most one recording per 2 s: two clean results back to
        # back keep a single frame set. Both still log a line.
        log = pika_debug_log.LiveDebugLog(root=self.root, sample_hz=0.5,
                                          keep_preview_frames=False)
        log.log_result(self.periods, "some/cal.json", clean_preview(), 0.1)
        log.log_result(self.periods, "some/cal.json", clean_preview(), 0.1)
        session = log.session_dir
        self.assertEqual(len(list(session.glob("frames-*"))), 1)
        self.assertEqual(len((session / "log.jsonl").read_text().splitlines()), 2)

    def test_sampling_resumes_after_the_interval(self):
        # A clean result more than 1/hz seconds after the last sampled one is
        # written again. The clock is patched so the test does not wait.
        from unittest import mock
        log = pika_debug_log.LiveDebugLog(root=self.root, sample_hz=0.5,
                                          keep_preview_frames=False)  # 2 s window
        clock = {"t": 100.0}
        with mock.patch.object(pika_debug_log.time, "monotonic",
                               side_effect=lambda: clock["t"]):
            log.log_result(self.periods, "some/cal.json", clean_preview(), 0.1)
            clock["t"] = 100.5   # 0.5 s later: still inside the 2 s window
            log.log_result(self.periods, "some/cal.json", clean_preview(), 0.1)
            clock["t"] = 102.5   # 2.5 s after the first sample: due again
            log.log_result(self.periods, "some/cal.json", clean_preview(), 0.1)
        session = log.session_dir
        self.assertEqual(len(list(session.glob("frames-*"))), 2)
        self.assertEqual(len((session / "log.jsonl").read_text().splitlines()), 3)

    def test_sampling_keeps_about_a_minute_of_history(self):
        # The retention cap is raised to cover SAMPLE_WINDOW_S at the sample
        # rate: 0.5 Hz * 60 s = 30 recordings, 1 Hz = 60 - not the default 6.
        self.assertEqual(
            pika_debug_log.LiveDebugLog(root=self.root,
                                        sample_hz=0.5)._max_recordings, 30)
        self.assertEqual(
            pika_debug_log.LiveDebugLog(root=self.root,
                                        sample_hz=1.0)._max_recordings, 60)

    def test_no_sampling_by_default(self):
        # Without --sample-frames a clean result keeps no frames (existing
        # behaviour) and the retention cap is unchanged.
        log = pika_debug_log.LiveDebugLog(root=self.root)
        self.assertIsNone(log._sample_hz)
        self.assertEqual(log._max_recordings,
                         pika_debug_log.DEFAULT_MAX_RECORDINGS)


class ReconPairTests(unittest.TestCase):
    """Which half of a period the subtraction runs with, and which tags to
    log. A tagged period is ordered by its tags, by size - the rule
    `pika_replay.observations` uses to label every recording the
    calibrations are fitted from, and the rule every calibration was
    therefore fitted under. Levels must never override it: measured on a
    logged live run, both halves carry the projector's pattern (the slots
    differ by exposure, not light) and the pattern delta flips sign 11
    periods out of 16; ordering by levels or by a pooled darkness vote
    fed the engine backwards periods and turned a coherent ~160 mm wall
    into thousands of behind-asymptote samples. Only an unlabelled period
    gets levels as evidence."""

    class Fake:
        """Just the state `_pika_recon_pair` reads."""

        PIKA_LEVEL_MARGIN = app.MainWindow.PIKA_LEVEL_MARGIN

        def __init__(self, orientation=None, delta=0.0):
            self._pika_orientation = orientation
            self._delta = delta

        def _pika_level_delta(self, shot):
            return self._delta

    def shot(self, slots=None, validated=False, flip=False):
        first = np.full((2, 2), 60 if flip else 10, np.uint8)
        second = np.full((2, 2), 10 if flip else 60, np.uint8)
        return app.PikaPreview(
            first=first, second=second, difference=second - first,
            gap_us=3000, levels_differ=True, dropped=0,
            slots=slots, slots_validated=validated)

    def test_a_tagged_period_is_ordered_by_its_tags_not_its_levels(self):
        # Tag 1 arrived second and the FIRST buffer carries the stronger
        # pattern - the measured 11/16 situation. The tag still decides,
        # and the tags logged follow the pair.
        window = self.Fake()
        shot = self.shot(slots=(1, 0), validated=True)
        pair, tags, why = app.MainWindow._pika_recon_pair(window, shot)
        self.assertIsNone(why)
        self.assertIs(pair[0], shot.second)
        self.assertIs(pair[1], shot.first)
        self.assertEqual(tags, (0, 1))

    def test_a_tagged_period_in_tag_order_is_left_alone(self):
        window = self.Fake(delta=-9.0)  # levels shout the other way
        shot = self.shot(slots=(0, 1), validated=True, flip=True)
        pair, tags, why = app.MainWindow._pika_recon_pair(window, shot)
        self.assertIsNone(why)
        self.assertIs(pair[0], shot.first)
        self.assertIs(pair[1], shot.second)
        self.assertEqual(tags, (0, 1))

    def test_an_unlabelled_period_uses_levels_then_orientation(self):
        # Its own levels speak first, even against the learned
        # orientation; only a flat period consults the orientation.
        window = self.Fake(orientation=1, delta=-4.0)  # first buffer lit
        shot = self.shot()
        pair, tags, why = app.MainWindow._pika_recon_pair(window, shot)
        self.assertIsNone(why)
        self.assertIs(pair[0], shot.second)
        self.assertIsNone(tags)
        window = self.Fake(orientation=1, delta=0.0)
        pair, _tags, why = app.MainWindow._pika_recon_pair(window, shot)
        self.assertIsNone(why)
        # Identity, not values: which half is lit is exactly what the
        # orientation is being asked to supply.
        self.assertIs(pair[0], shot.first)
        window = self.Fake(orientation=None, delta=0.0)
        pair, _tags, why = app.MainWindow._pika_recon_pair(window, shot)
        self.assertIsNone(pair)
        self.assertEqual(why, "arrival")


if __name__ == "__main__":
    unittest.main()
