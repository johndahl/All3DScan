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


class ReconPairTests(unittest.TestCase):
    """Which half of a period the subtraction runs with, and which tags to
    log. The panes follow the device's tags; the reconstruction follows the
    light. This is the gate that decides whether live reconstruction sees
    any frames at all: an app that can only order periods by tag used to
    skip every labelled one, and a unit that labels its streams is exactly
    the unit on the bench."""

    class Fake:
        """Just the state `_pika_recon_pair` reads."""

        def __init__(self, dimmer=None, orientation=None):
            self._dimmer = dimmer
            self._pika_orientation = orientation

        def _pika_dimmer_slot(self):
            return self._dimmer

    def shot(self, slots=None, validated=False, flip=False):
        first = np.full((2, 2), 60 if flip else 10, np.uint8)
        second = np.full((2, 2), 10 if flip else 60, np.uint8)
        return app.PikaPreview(
            first=first, second=second, difference=second - first,
            gap_us=3000, levels_differ=True, dropped=0,
            slots=slots, slots_validated=validated)

    def test_a_tagged_period_orders_by_the_level_votes(self):
        # The pooled votes say tag 3084 is the darker stream. The driver
        # delivered 3084 second this period, so the helper must swap the
        # arrival order, not trust it.
        window = self.Fake(dimmer=3084)
        shot = self.shot(slots=(3340, 3084), validated=True, flip=True)
        pair, tags, why = app.MainWindow._pika_recon_pair(window, shot)
        self.assertIsNone(why)
        self.assertEqual(tags, (3084, 3340))
        self.assertLess(pair[0].mean(), pair[1].mean())

    def test_a_tagged_period_waits_while_the_votes_are_split(self):
        window = self.Fake(dimmer=None)
        shot = self.shot(slots=(3084, 3340), validated=True)
        pair, tags, why = app.MainWindow._pika_recon_pair(window, shot)
        self.assertIsNone(pair)
        self.assertIsNone(tags)
        self.assertEqual(why, "slot")

    def test_an_unlabelled_period_uses_the_learned_orientation(self):
        shot = self.shot()
        for orientation, expect in ((1, "first"), (-1, "second"),
                                    (None, None)):
            window = self.Fake(orientation=orientation)
            pair, tags, why = app.MainWindow._pika_recon_pair(window, shot)
            if expect is None:
                self.assertIsNone(pair)
                self.assertEqual(why, "arrival")
            else:
                first_side = (pair[0] == shot.first).all()
                self.assertEqual(expect == "first", first_side)
                self.assertIsNone(tags)

    def test_a_tagged_period_never_falls_back_to_arrival_order(self):
        # A labelled period with no settled dimmer stays unpaired even
        # though an orientation is learned from earlier unlabelled frames:
        # the tags name buffers, not light, and mixing the two orders would
        # subtract across cameras.
        window = self.Fake(dimmer=None, orientation=1)
        shot = self.shot(slots=(3084, 3340), validated=True)
        pair, _tags, why = app.MainWindow._pika_recon_pair(window, shot)
        self.assertIsNone(pair)
        self.assertEqual(why, "slot")


if __name__ == "__main__":
    unittest.main()
