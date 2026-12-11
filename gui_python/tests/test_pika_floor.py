"""The per-scene stereo floor (gui_python/pika_floor.py).

No scanner, no engine, no Qt: `choose_floor` takes the matcher as a
callable, so these pin the selection rule with synthetic results - which
floor wins, the degenerate-scene guards, the clamps - and leave what the
matcher says on real scenes to the Rust suite and the bench captures
(`tools/pika_floor_study.py`).

Run from the repository root:

    .venv/bin/python -m unittest discover -s gui_python/tests
"""

import sys
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # gui_python itself

import pika_floor as pf  # noqa: E402


def _structured_view(base=16, bright=27):
    """A view with no real structure but a p99 above the noise floor.

    2% of the pixels sit at `bright`, so the 99th percentile is `bright`
    while the median and the MAD stay at the background: the same shape
    the dark-box bench scene has (bg 16, p99 27.5, sigma ~0.9).
    """
    view = np.full((64, 64), base, np.uint8)
    view.ravel()[::50] = bright
    return view


class RobustBgSigmaTests(unittest.TestCase):
    def test_a_flat_frame_still_yields_a_sigma(self):
        # CLAUDE.md: an estimator must survive degenerate inputs. The m4
        # flat-field frames are perfectly flat; MAD there is 0.
        bg, sigma = pf.robust_bg_sigma(np.full((32, 32), 25, np.uint8))
        self.assertEqual(bg, 25.0)
        self.assertEqual(sigma, 0.5)

    def test_the_bench_scene_measures_where_the_study_said(self):
        # Measured 2026-12-09 on frames-01-193014: bg 16.0, sigma 0.87.
        rng = np.random.default_rng(7)
        view = (16 + rng.integers(-2, 3, (64, 64))).astype(np.uint8)
        bg, sigma = pf.robust_bg_sigma(view)
        self.assertAlmostEqual(bg, 16.0, delta=1.0)
        self.assertGreater(sigma, 0.5)


class SceneP99Tests(unittest.TestCase):
    def test_the_brighter_view_sets_the_seed(self):
        # One specular-dark camera must not drag the seed down.
        dark = np.zeros((32, 32), np.uint8)
        bright = np.full((32, 32), 27, np.uint8)
        self.assertEqual(pf.scene_p99(dark, bright), 27.0)
        self.assertEqual(pf.scene_p99(bright, dark), 27.0)


class CandidateFloorTests(unittest.TestCase):
    def test_the_seed_sits_just_above_p99_on_whole_levels(self):
        # Measured 2026-12-09: dark-box scene p99 27.5, optimum 30. The
        # ladder is whole grey levels because the tracer's response is a
        # staircase at integer thresholds (box scene: floor 29.9 covers
        # 0.24, floor 30.0 covers 0.64).
        floors = pf.candidate_floors(27.5, 16.0, 0.87)
        self.assertEqual(floors, (20, 25, 30, 35, 40))

    def test_the_intermediate_rungs_resolve_a_seed_adjacent_optimum(self):
        # Measured 2026-12-09: p99 22.2 -> seed 25, optimum 18-20, missed
        # by the old (15, 25, 35) ladder. The +/-5 rungs must include 20.
        floors = pf.candidate_floors(22.2, 16.0, 0.9)
        self.assertIn(20, floors)
        self.assertEqual(floors, (15, 20, 25, 30, 35))

    def test_the_ladder_clamps_at_both_ends(self):
        self.assertEqual(min(pf.candidate_floors(5.0, 2.0, 0.5)), pf.FLOOR_MIN)
        self.assertEqual(max(pf.candidate_floors(200.0, 16.0, 1.0)),
                         pf.FLOOR_MAX)

    def test_a_flat_scene_gets_one_candidate(self):
        # No structure above noise: don't spend six matcher calls learning
        # nothing (the m4 flat-field frames, bg 25 flat).
        self.assertEqual(len(pf.candidate_floors(25.0, 25.0, 0.5)), 1)

    def test_a_scene_barely_above_noise_gets_one_candidate(self):
        # p99 within 2 sigma of the background is "no lines", not "ladder".
        self.assertEqual(len(pf.candidate_floors(17.0, 16.0, 0.9)), 1)


class ChooseFloorTests(unittest.TestCase):
    """The selection rule, with the matcher replaced by a table.

    The table is keyed `(floor, first_ordering)`; `first_ordering` is
    True when view_a was passed as left. The views are the structured
    pair from `_structured_view`, so the candidate ladder is exactly
    (20, 25, 30, 35, 40) at every test below.
    """

    def setUp(self):
        # The runner identifies the views by identity, not by value.
        self.view_a = _structured_view()
        self.view_b = _structured_view(base=16, bright=27)

    def _runner(self, table, problems=None):
        calls = []

        def run(left, right, floor):
            first = left is self.view_a
            calls.append((floor, first))
            entry = table[(floor, first)]
            if isinstance(entry, Exception):
                raise entry
            coverage, n_points = entry
            return {"coverage": coverage,
                    "points": [{"depth_mm": 200.0}] * n_points}

        return run, calls

    def test_coverage_wins_when_the_points_guard_passes(self):
        # The bench scene's shape (measured 2026-12-09): floor 30 matches
        # the most lines; its points are within the guard of the richest,
        # so coverage decides.
        table = {(20.0, True): (0.68, 1766), (20.0, False): (0.5, 100),
                 (25.0, True): (0.72, 800), (25.0, False): (0.5, 100),
                 (30.0, True): (0.85, 1405), (30.0, False): (0.5, 100),
                 (35.0, True): (0.55, 300), (35.0, False): (0.4, 200),
                 (40.0, True): (0.41, 169), (40.0, False): (0.3, 50)}
        run, _ = self._runner(table)
        floor, result, first = pf.choose_floor(run, self.view_a, self.view_b)
        self.assertEqual(floor, 30.0)
        self.assertTrue(first)
        self.assertEqual(result["coverage"], 0.85)

    def test_a_near_empty_high_coverage_candidate_is_not_crowned(self):
        # The dim 2026-12-06 session (measured): floor ~30 gives coverage
        # 0.97 off a single 29-point track; coverage-first alone would
        # crown it. The points guard keeps the 190-point six-track run.
        table = {(20.0, True): (0.64, 190), (20.0, False): (0.3, 50),
                 (25.0, True): (0.5, 120), (25.0, False): (0.3, 50),
                 (30.0, True): (0.97, 29), (30.0, False): (0.9, 20),
                 (35.0, True): (0.15, 8), (35.0, False): (0.1, 5),
                 (40.0, True): (0.20, 10), (40.0, False): (0.1, 5)}
        run, _ = self._runner(table)
        floor, result, _first = pf.choose_floor(run, self.view_a, self.view_b)
        self.assertEqual(floor, 20.0)
        self.assertEqual(result["coverage"], 0.64)

    def test_the_lower_floor_wins_an_exact_tie(self):
        # Equal coverage and points: the more permissive read wins.
        table = {(f, first): (0.8, 100)
                 for f in (20.0, 25.0, 30.0, 35.0, 40.0)
                 for first in (True, False)}
        run, _ = self._runner(table)
        floor, _, _first = pf.choose_floor(run, self.view_a, self.view_b)
        self.assertEqual(floor, 20.0)

    def test_both_orderings_run_at_every_candidate_floor(self):
        # Which view is left is decided by content, not by slot.
        table = {(f, first): (0.5, 100)
                 for f in (20.0, 25.0, 30.0, 35.0, 40.0)
                 for first in (True, False)}
        run, calls = self._runner(table)
        pf.choose_floor(run, self.view_a, self.view_b)
        self.assertEqual(calls, [(f, first)
                                 for f in (20.0, 25.0, 30.0, 35.0, 40.0)
                                 for first in (True, False)])

    def test_a_refused_run_does_not_kill_the_ladder(self):
        # One bad floor should not cost the scene its best one.
        table = {(20.0, True): (0.6, 100), (20.0, False): (0.5, 100),
                 (25.0, True): (0.55, 100), (25.0, False): (0.5, 100),
                 (30.0, True): OSError("the matcher refused"),
                 (30.0, False): OSError("the matcher refused"),
                 (35.0, True): (0.6, 100), (35.0, False): (0.5, 100),
                 (40.0, True): (0.7, 100), (40.0, False): (0.5, 100)}
        run, _ = self._runner(table)
        problems = []
        floor, _, _first = pf.choose_floor(run, self.view_a, self.view_b,
                                           problems)
        self.assertEqual(floor, 40.0)
        self.assertEqual(len(problems), 2)
        self.assertIn("floor 30", problems[0])

    def test_every_run_refused_yields_no_floor(self):
        table = {(f, first): ValueError("no")
                 for f in (20.0, 25.0, 30.0, 35.0, 40.0)
                 for first in (True, False)}
        run, _ = self._runner(table)
        floor, result, first = pf.choose_floor(run, self.view_a, self.view_b)
        self.assertIsNone(floor)
        self.assertIsNone(result)
        self.assertTrue(first)

    def test_a_run_that_overruns_the_timeout_is_skipped(self):
        # Measured 2026-12-09: a floor below the scene's signal can hang
        # the matcher (floor 13 on the dim session ran past 25 s). The
        # ladder abandons a run that overruns its timeout - both orderings
        # at the hung floor - and keeps laddering with the rest.
        import time

        results = {20: (0.9, 500), 25: (0.5, 100), 30: (0.6, 100),
                   35: (0.5, 100), 40: (0.4, 50)}

        def run(left, right, floor):
            if floor == 20:
                time.sleep(1.0)  # overruns the 0.2 s timeout below
            coverage, n_points = results[floor]
            return {"coverage": coverage,
                    "points": [{"depth_mm": 200.0}] * n_points}

        problems = []
        floor, result, _first = pf.choose_floor(
            run, self.view_a, self.view_b, problems, timeout_s=0.2)
        # Floor 20 had the best coverage (0.9) but timed out, so the
        # winner is the best of the floors that answered: 30 by coverage.
        self.assertEqual(floor, 30.0)
        self.assertEqual(result["coverage"], 0.6)
        self.assertEqual(len(problems), 2)
        self.assertIn("floor 20", problems[0])


if __name__ == "__main__":
    unittest.main()
