"""The recorded-capture preview (gui_python/pika_preview.py).

No Qt here: what is under test is the judgement about what a capture can be
shown as, and what it cannot be claimed to be. The window's own half — the
model, the viewport, the warning banner — is in test_app.py.

Run from the repository root:

    .venv/bin/python -m unittest discover -s gui_python/tests
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))  # gui_python itself

import pika_preview as pp  # noqa: E402
import pika_fixture as fx  # noqa: E402
import pika_levels as pl  # noqa: E402
from pika_fixture import ILLUMINATION, write_capture  # noqa: E402


class CaptureFixture(unittest.TestCase):
    """A temporary directory per test, and the capture built in it."""

    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory(prefix="all3dscan-preview-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)


class CalibrationSearchTests(CaptureFixture):
    def test_the_bench_layout_is_found_one_level_up(self):
        placement = write_capture(self.root)
        self.assertEqual(pp.find_calibration(placement),
                         self.root / "depth_calibration.json")

    def test_the_search_does_not_climb_for_ever(self):
        # A calibration three sessions up is not this session's. Reaching the
        # filesystem root is how a stray file in /tmp reconstructs a target at
        # a distance it was never standing at.
        write_capture(self.root)  # the calibration lands in self.root
        expected = self.root.resolve() / pp.CALIBRATION_NAME
        for depth in range(1, pp.CALIBRATION_SEARCH_LEVELS + 2):
            placement = self.root
            for level in range(depth):
                placement = placement / f"level-{level}"
            placement.mkdir(parents=True, exist_ok=True)
            found = pp.find_calibration(placement)
            if depth <= pp.CALIBRATION_SEARCH_LEVELS:
                self.assertEqual(found, expected,
                                 f"{depth} levels up is this session's own")
            else:
                self.assertIsNone(found, f"{depth} levels up is another session's")


class PreviewTests(CaptureFixture):
    def test_a_calibrated_capture_comes_back_as_a_cloud_at_its_tape_distance(self):
        # The fixture's target stands at 250 mm and the calibration was fitted
        # at 200 and 300, so this is depth the fit was never shown.
        out = pp.preview_for_directory(write_capture(self.root))
        self.assertEqual(out["status"], "preview")
        self.assertEqual(out["problems"], [])
        xyz, colors, normals, fit = out["cloud"]
        self.assertEqual(len(colors), len(xyz))
        self.assertEqual(len(normals), len(xyz))
        np.testing.assert_allclose(xyz[:, 2], 250.0, atol=1e-6)
        self.assertLess(fit["rms_mm"], 1e-6, "three lines of a flat target came back unflat")
        np.testing.assert_allclose(np.linalg.norm(normals, axis=1), 1.0)

    def test_each_traced_line_is_a_colour_of_its_own(self):
        # The cloud is a handful of lines, not a surface: without a colour per
        # line there is no way to see which line a fit took.
        _xyz, colors, _normals, _fit = pp.preview_for_directory(
            write_capture(self.root))["cloud"]
        self.assertEqual(len({tuple(int(v) for v in row) for row in colors}), 3)

    def test_the_capture_comes_with_its_own_pictures(self):
        out = pp.preview_for_directory(write_capture(self.root))
        self.assertEqual(out["difference"].shape, (960, 1280))
        self.assertEqual(out["overlay"].shape, (960, 1280, 3))
        painted = ((out["overlay"][:, :, 0] > 200)
                   & (out["overlay"][:, :, 1] < 120)).sum()
        self.assertGreater(painted, 0, "no traced line was drawn over the difference")

    def test_the_warning_is_part_of_the_result_not_decoration(self):
        out = pp.preview_for_directory(write_capture(self.root))
        self.assertIn("unverified", out["warning"])
        self.assertIn("lateral", out["warning"])  # the intrinsics' own caveat
        self.assertIn("no-holdout", out["warning"])  # and the calibration's status

    def test_the_frames_are_only_needed_for_the_pictures(self):
        # scene.json carries the trace, so the cloud does not depend on the
        # recording's bytes being there. Their absence is a problem reported
        # alongside, not a reason to show nothing.
        out = pp.preview_for_directory(write_capture(self.root, recording=False))
        self.assertIsNotNone(out["cloud"])
        self.assertIsNone(out["overlay"])
        self.assertTrue(any("manifest.json is missing" in problem
                            for problem in out["problems"]))

    def test_a_calibration_without_intrinsics_gives_depth_but_no_cloud(self):
        # Depth without a lateral scale is a depth map. Inventing a focal
        # length to make it a point cloud is the mistake this preview exists to
        # avoid, so it stays a report.
        out = pp.preview_for_directory(write_capture(self.root, intrinsics=False))
        self.assertEqual(out["result"]["status"], "reconstructed")
        self.assertTrue(out["result"]["points"])
        self.assertIsNone(out["cloud"])
        self.assertEqual(out["status"], "reconstructed")
        self.assertIn("0 reconstructed", out["properties"]["Points"])

    def test_a_capture_with_no_calibration_says_so_rather_than_guessing(self):
        placement = write_capture(self.root, calibration=False)
        with mock.patch.object(pp, "find_calibration", lambda directory: None):
            out = pp.preview_for_directory(placement)
        self.assertIsNone(out["cloud"])
        self.assertEqual(out["status"], "no-preview")
        self.assertTrue(any(pp.CALIBRATION_NAME in problem
                            for problem in out["problems"]))
        self.assertIn(pp.CALIBRATION_NAME, out["warning"])

    def test_a_directory_that_is_not_a_capture_is_reported_not_raised(self):
        (self.root / "notes.txt").write_text("not a capture")
        out = pp.preview_for_directory(self.root)
        self.assertEqual(out["status"], "not-a-capture")
        self.assertIsNone(out["cloud"])
        self.assertTrue(out["problems"])
        # The properties still describe what was asked for, so the window has
        # something to show beside the warning.
        self.assertEqual(out["properties"]["Model name"], self.root.name)


class LiveReconstructionTests(CaptureFixture):
    """The live path: in-memory periods, no recording on disk.

    `preview_for_periods` is the live counterpart of `preview_for_directory`.
    What has to hold is that it recovers the same known geometry the offline
    preview recovers, from the same frames held in memory rather than read
    back off disk - and that it refuses, rather than guessing, when the
    stream is not the scene the calibration was fitted on.
    """

    def _periods(self, distance=250.0):
        # The two buffers of a period as the engine hands them to the live path:
        # ambient and lit share the target's base brightness, so their
        # difference is the projector's lines and nothing else. (The fixture's
        # on-disk recording makes the lit buffer globally brighter instead, so
        # `pika_replay` can label the pair by level - but the live path is
        # handed the pair already labelled and needs no such pedestal.)
        ambient = np.full((fx.HEIGHT, fx.WIDTH), fx.BACKGROUND + fx.SPILL,
                          np.uint8)
        lit = fx.frame(distance, lit=True)
        return [(ambient, lit), (ambient, lit)]

    def test_live_periods_recover_the_known_geometry(self):
        placement = write_capture(self.root)
        calibration = pp.find_calibration(placement)
        out = pp.preview_for_periods(self._periods(), calibration,
                                     illumination=ILLUMINATION)
        self.assertEqual(out["status"], "preview")
        self.assertEqual(out["problems"], [])
        xyz, colors, normals, fit = out["cloud"]
        # The target stands at 250 mm and the fit was built at 200 and 300, so
        # this is depth the calibration was never shown - reached from live
        # frames with no scene.json and no recording on disk.
        np.testing.assert_allclose(xyz[:, 2], 250.0, atol=1.0)
        self.assertLess(fit["rms_mm"], 1.0, "a flat target came back unflat")
        self.assertEqual(len({tuple(int(v) for v in row) for row in colors}), 3,
                         "the three traced lines did not come back as three")

    def test_the_warning_says_how_the_lines_were_matched(self):
        # The status line names the matching, so a cloud that survived a curved
        # or partly-occluded object (matched by position) reads differently from
        # one that only worked because every line happened to be there (by rank).
        placement = write_capture(self.root)
        calibration = pp.find_calibration(placement)
        out = pp.preview_for_periods(self._periods(), calibration,
                                     illumination=ILLUMINATION)
        self.assertEqual(out["status"], "preview")
        matching = out["result"]["matching"]
        self.assertTrue(matching["by_position"])
        self.assertIn("Matched %d of %d lines by position"
                      % (matching["matched"], matching["fitted"]), out["warning"])

    def test_the_warning_reports_dropped_tracks(self):
        # Fix 2 (operator decision 2026-12-06): a partial cloud says how
        # many tracked lines position matching could not place and which,
        # instead of the whole scene being refused. The warning is what the
        # operator reads over the cloud, so the drop report belongs in it.
        warning = pp._warning(None, [], True, {
            "traced": 7, "fitted": 6, "matched": 5,
            "by_position": False, "dropped": 2,
            "dropped_ids": ["line-5", "line-6"]})
        self.assertIn("Dropped 2 tracked lines", warning)
        self.assertIn("line-5, line-6", warning)
        # A scene that dropped nothing carries no drop report.
        quiet = pp._warning(None, [], True, {
            "traced": 6, "fitted": 6, "matched": 6,
            "by_position": True, "dropped": 0, "dropped_ids": []})
        self.assertNotIn("Dropped", quiet)

    def test_a_device_read_back_reaches_the_calibration_signature(self):
        # The GUI builds the live illumination dict from what the device reports
        # back — a list of (property, value) pairs — not from what it asked for.
        # That mapping is the contract between the window and reconstruct's
        # settings guard: get it wrong and a matching stream is refused, or a
        # mismatched one let through. Mirror the window's _live_illumination.
        placement = write_capture(self.root)
        calibration = pp.find_calibration(placement)
        read_back = [(192, 0), (3, 1)]  # as PikaSensor.illumination returns it
        illumination = {"preset": "line-mode-0",
                        "as_read_back": {str(int(p)): int(v) for p, v in read_back}}
        out = pp.preview_for_periods(self._periods(), calibration,
                                     illumination=illumination)
        self.assertEqual(out["status"], "preview")
        self.assertEqual(out["problems"], [])
        self.assertIsNotNone(out["cloud"])

    def test_live_refuses_when_the_settings_are_not_the_calibration(self):
        # A live stream at different device settings is a different experiment;
        # reconstructing it against this calibration would be geometry the fit
        # was never made for. The refusal is the safe answer, not a cloud.
        placement = write_capture(self.root)
        calibration = pp.find_calibration(placement)
        out = pp.preview_for_periods(self._periods(), calibration,
                                     illumination={"preset": "other-mode",
                                                   "as_read_back": {}})
        self.assertIsNone(out["cloud"])
        self.assertNotEqual(out["status"], "preview")
        self.assertTrue(any("settings" in problem for problem in out["problems"]))

    def test_live_without_a_calibration_says_so_rather_than_guessing(self):
        placement = write_capture(self.root)
        out = pp.preview_for_periods(self._periods(), None,
                                     illumination=ILLUMINATION)
        self.assertIsNone(out["cloud"])
        self.assertEqual(out["status"], "no-preview")
        self.assertTrue(any(pp.CALIBRATION_NAME in problem
                            for problem in out["problems"]))

    def test_live_with_no_periods_is_reported_not_raised(self):
        placement = write_capture(self.root)
        calibration = pp.find_calibration(placement)
        out = pp.preview_for_periods([], calibration, illumination=ILLUMINATION)
        self.assertEqual(out["status"], "no-periods")
        self.assertIsNone(out["cloud"])
        self.assertTrue(out["problems"])

    def test_camera_bit_one_keeps_the_positive_half(self):
        # The fixture's difference is positive-only: the lit buffer's lines
        # stand above the ambient one and nothing stands below. Bit 1's clip
        # keeps exactly that half, so the geometry is the one the merged
        # difference gives - and the preview says which bit it ran on.
        placement = write_capture(self.root)
        calibration = pp.find_calibration(placement)
        out = pp.preview_for_periods(self._periods(), calibration,
                                     illumination=ILLUMINATION, camera_bit=1)
        self.assertEqual(out["status"], "preview")
        self.assertEqual(out["camera_bit"], 1)
        xyz, _colors, _normals, _fit = out["cloud"]
        np.testing.assert_allclose(xyz[:, 2], 250.0, atol=1.0)

    def test_camera_bit_zero_keeps_the_negative_half_and_finds_nothing_there(self):
        # The other half of a positive-only difference is empty: bit 0 must
        # come back with no cloud, not with the positive half's geometry.
        # This is the routing the live window runs once per camera; a clip
        # that leaked the wrong half would pass as a cloud here.
        placement = write_capture(self.root)
        calibration = pp.find_calibration(placement)
        out = pp.preview_for_periods(self._periods(), calibration,
                                     illumination=ILLUMINATION, camera_bit=0)
        self.assertIsNone(out["cloud"])
        self.assertNotEqual(out["status"], "preview")
        self.assertEqual(out["camera_bit"], 0)


class PatternLevelTests(unittest.TestCase):
    """Reading lit-vs-ambient off the line pattern, not the mean level.

    The bench failure this guards: line-mode-0 on a dark target puts only thin
    lines on one half, and thin lines move a frame's mean by hundredths of a
    level — so the engine reports the two buffers as the same level and a mean
    (trimmed or not) cannot tell the halves apart. The bright tail can."""

    WIDTH, HEIGHT = 1280, 960
    PEAK = 25

    def _lines(self, sign: int) -> np.ndarray:
        """A difference that is flat background with three thin vertical lines,
        at `sign` * PEAK — the shape a lit-minus-ambient period really is."""
        difference = np.zeros((self.HEIGHT, self.WIDTH), np.int16)
        for column in (300, 390, 480):
            difference[:, column] = sign * self.PEAK
        return difference

    def test_second_lit_reads_positive_and_first_lit_negative(self):
        forward = pl.pattern_level_delta(self._lines(+1))
        reverse = pl.pattern_level_delta(self._lines(-1))
        self.assertGreater(forward, self.PEAK * 0.5)
        self.assertLess(reverse, -self.PEAK * 0.5)

    def test_flat_difference_says_nothing(self):
        # Projector off, or both halves lit alike: no tail either way.
        flat = np.zeros((self.HEIGHT, self.WIDTH), np.int16)
        self.assertEqual(pl.pattern_level_delta(flat), 0.0)

    def test_sparse_lines_defeat_a_mean_but_not_the_tail(self):
        """The regression this fixes: the same difference that the old trimmed
        mean could not separate, the tail statistic separates cleanly."""
        difference = self._lines(+1)
        flat = difference.ravel()
        trimmed = np.sort(flat)
        trim = trimmed.size // 5
        mean_evidence = float(np.mean(trimmed[trim:-trim]))
        tail_evidence = pl.pattern_level_delta(difference)
        # A mean is under the margin the window needs to decide...
        self.assertLess(abs(mean_evidence), 0.25)
        # ...while the tail is far above it.
        self.assertGreater(tail_evidence, 0.25)

    def test_a_hand_in_both_frames_does_not_flip_the_sign(self):
        """A hand is the scene, so it is in both buffers and cancels in the
        difference; a bright blob added to the difference's background (not the
        lines) must not outvote the line pattern."""
        difference = self._lines(+1)
        difference[400:500, 100:200] += 4  # a broad, sub-floor bump
        self.assertGreater(pl.pattern_level_delta(difference), 0.25)


class SettingsMatchTests(unittest.TestCase):
    """The settings guard for a live stream: a subset read-back that agrees.

    A live read-back carries only the properties this session wrote or probed,
    so it is a subset of the full property dump a recorded calibration carries.
    The guard has to accept that subset when the properties they share agree,
    and still refuse a real settings change."""

    match = staticmethod(pp.pika_scene.settings_match)

    @staticmethod
    def _sig(preset, read_back):
        return json.dumps({"preset": preset, "as_read_back": read_back},
                          sort_keys=True)

    def test_a_subset_read_back_that_agrees_is_a_match(self):
        # The bench calibration carries a full property dump; the live session
        # probed only the preset's gates. Same experiment, subset read-back.
        calibration = self._sig("line-mode-0",
                                {"192": 0, "3": 1, "152": 1, "2026": 1000})
        scene = self._sig("line-mode-0", {"192": 0, "3": 1})
        self.assertTrue(self.match(scene, calibration))

    def test_a_shared_property_that_disagrees_is_not_a_match(self):
        calibration = self._sig("line-mode-0", {"192": 0, "3": 1})
        scene = self._sig("line-mode-0", {"192": 0, "3": 0})
        self.assertFalse(self.match(scene, calibration))

    def test_a_different_preset_is_not_a_match(self):
        calibration = self._sig("line-mode-0", {"192": 0, "3": 1})
        scene = self._sig("line-mode-6", {"192": 0, "3": 1})
        self.assertFalse(self.match(scene, calibration))

    def test_both_empty_read_backs_match_on_the_preset(self):
        self.assertTrue(self.match(self._sig("line-mode-0", {}),
                                   self._sig("line-mode-0", {})))

    def test_one_side_reporting_properties_the_other_omits_is_not_a_match(self):
        self.assertFalse(self.match(self._sig("line-mode-0", {}),
                                    self._sig("line-mode-0", {"192": 0})))

    def test_missing_settings_on_one_side_is_not_a_match(self):
        self.assertFalse(self.match(None, self._sig("line-mode-0", {"192": 0})))
        self.assertTrue(self.match(None, None))


class DarkTargetLiveTests(CaptureFixture):
    """A dark target: thin dim lines, no spill, must still trace and fit.

    The bench failure: line-mode-0 on a dark target puts only thin lines whose
    peak difference is a couple of levels, and the scene's 99th-percentile level
    falls back into the background, so the signal threshold sits at its floor. A
    floor of 2 threw a 2-level line out and the trace came back empty; the floor
    is now 1, so a faint line clears it and the calibration's ranks get traced."""

    def _dark_periods(self, distance=250.0, peak=2):
        # No spill: the target is dark, so the only thing the lit buffer adds is
        # the line itself - a 2-level peak with 1-level wings on a flat floor.
        ambient = np.full((fx.HEIGHT, fx.WIDTH), fx.BACKGROUND, np.uint8)
        lit = np.full((fx.HEIGHT, fx.WIDTH), fx.BACKGROUND, np.uint8)
        rows = np.arange(fx.HEIGHT)
        for line in sorted(fx.BASE):
            columns = np.round(fx.across(line, distance, rows)).astype(int)
            for offset, wing in ((-1, 1), (0, peak), (1, 1)):
                hit = columns + offset
                inside = (hit >= 0) & (hit < fx.WIDTH)
                lit[rows[inside], hit[inside]] = fx.BACKGROUND + wing
        return [(ambient, lit), (ambient, lit)]

    def test_a_dark_dim_target_still_traces_and_reconstructs(self):
        placement = write_capture(self.root)
        calibration = pp.find_calibration(placement)
        out = pp.preview_for_periods(self._dark_periods(), calibration,
                                     illumination=ILLUMINATION)
        self.assertEqual(out["status"], "preview", str(out["problems"]))
        self.assertEqual(out["problems"], [])
        self.assertIsNotNone(out["cloud"])
        xyz, _colors, _normals, _fit = out["cloud"]
        np.testing.assert_allclose(xyz[:, 2], 250.0, atol=1.0)


if __name__ == "__main__":
    unittest.main()
