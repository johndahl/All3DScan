"""The recorded-capture preview (gui_python/pika_preview.py).

No Qt here: what is under test is the judgement about what a capture can be
shown as, and what it cannot be claimed to be. The window's own half — the
model, the viewport, the warning banner — is in test_app.py.

Run from the repository root:

    .venv/bin/python -m unittest discover -s gui_python/tests
"""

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
from pika_fixture import write_capture  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
