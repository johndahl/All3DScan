"""The stereo signal floor, chosen per scene by measurement.

The floor (`min_signal`) is the ridge-strength threshold handed to
`pika_line_stereo`, and it plays a triple role in the tracer
(`engine_rust/src/pika_tracer.rs`): the seed amplitude floor, the
follower's break threshold (`ridge_across` returns None once the profile
drops below it), and - through `normal_width` - the follower's search
width. So the floor does not merely gate detections, it changes the
follower's geometry, and coverage's response to it is non-monotonic and
matcher-driven, not a smooth curve.

Measured on the bench (2026-12-09, `tools/pika_floor_study.py`, seven
recordings of the dark-box bench scene plus five diverse sessions):

- The live constant floor of 25 was suboptimal on every scene measured:
  the dark-box scene wants 30 (coverage 0.52 -> 0.85), the 2026-12-08
  "box scene" wants 30 (the spinbox tooltip's "floor 40" was a rescue
  from 60, not its optimum), and two brighter scenes want ~50.
- No single statistic predicts the optimum: p99 33.3 wants 50 while
  p99 36.9 wants 30. A formula fitted on this data would be a tuned
  constant in disguise, so the floor is chosen by measurement instead:
  a small ladder of candidates around a p99-seeded guess, run through
  the matcher, and the best result kept.
- The response is a staircase at integer grey levels, not a smooth curve:
  measured 2026-12-09 on the box scene, floor 29.9 gives coverage 0.24
  while floor 30.0 gives 0.64 - a 0.1 grey-level shift flips the
  follower's geometry (its break threshold and search width, not seed
  admission). A fractional ladder floor can therefore sit in the gap
  below a cliff and miss the optimum by a hair, so the seed and its rungs
  are whole grey levels.
- A floor below the scene's signal can hang the matcher outright: measured
  2026-12-09, floor 13 on the dim 2026-12-06 session ran past 25 s without
  finishing (the tracer's track count explodes when the floor admits noise).
  The ladder gives up on a run that overruns MATCH_TIMEOUT_S rather than
  stalling the worker that calls it.

The ladder is cheap because the optimum is a property of the scene, and
the scene holds for a session: the worker caches the chosen floor and
re-runs the ladder only when the scene's p99 drifts (P99_DRIFT). The
first stereo job of a session pays for the ladder (ten matcher calls,
~1.3 s estimated from the measured ~0.13 s per call of 2026-12-09); later
jobs pay nothing extra.

Selection is coverage-first with a points guard: a candidate must carry
at least MIN_POINTS_FRACTION of the richest candidate's points, because
coverage alone would crown a near-empty reconstruction - measured on the
dim 2026-12-06 session, where floor ~33 gives coverage 0.97 off a single
29-point track while floor ~20 gives 190 points across six.

The cache is fed by the session's FIRST capture, and that looks like a bug
worth fixing. Do not fix it without re-measuring. The first capture of every
session is structurally different - 4 periods against the steady 16 - and in
the three 2026-12-10 bench sessions it reads dimmer (p99 22.2 against the
steady 28.0) and ~30 mm shallower (236 against ~197), consistent with a
cold-start capture. P99_DRIFT=8 does not re-arm on that 5.8 step, so the
cold capture seeds the floor for the whole session. Measured 2026-12-10 on
those three sessions, across all their steady recordings: the cold-seeded
ladder's floor beat the steady-seeded one everywhere (073216: mean coverage
0.782 vs 0.763; 082550: 0.841 vs 0.763 with 1953 vs 933 points; 131528:
0.732 vs 0.665). Re-arming the cache on the warm-up step - or lowering
P99_DRIFT to catch it - would move these scenes from the better floor to the
worse one. Why the dimmer cold capture ladders to a better floor is not
understood; the measurement is the reason to leave it alone.

The same measurement bounds the other direction: P99_DRIFT=8 still has to
catch real mid-session scene changes - live-2026-12-08-223342 steps 10.8
mid-session (24.1 -> 34.8) - so the drift threshold cannot simply shrink to
the warm-up step's size either.
"""

import threading

import numpy as np

# The seed: floor = p99 + margin. Measured 2026-12-09: the dark-box
# scene's p99 is 27.5 and its optimum is 30; the margin keeps the seed
# just above the brightest 1% of the scene, where the dim fan lines sit.
FLOOR_SEED_MARGIN = 3.0

# The ladder around the seed, as whole grey levels. Every measured optimum
# sat within ~10 of the seed, and the +/-10 rungs proved load-bearing when
# the ladder was validated against the recordings (2026-12-09): the seed
# rung caught the dark-box scene (30), the bottom rung caught the box scene
# (30 = seed-10), the top rung caught the bright scene (62, coverage 0.81,
# above the study's swept optimum).
#
# The +/-5 rungs were added 2026-12-09 after a recording whose optimum sat
# between two rungs: p99 22.2 -> seed 25 -> rungs (15, 25, 35), while the
# scene's true optimum was 18-20; coverage fell off a cliff at the auto
# floor (0.44 vs 0.77-0.85 at the optimum) and whole fan lines dropped out.
# A 10-grey-level spacing cannot resolve a scene whose optimum sits a few
# levels from the seed, and this scene's lines are dim, exactly the regime
# where the staircase bites. Five rungs, two orderings each, ten matcher
# calls - ~0.8 s measured for six, so proportionally ~1.3 s - paid once
# per session, cached until the scene's p99 drifts (P99_DRIFT).
FLOOR_LADDER_OFFSETS = (-10, -5, 0, 5, 10)

# Clamp range: below FLOOR_MIN noise tracks collapse coverage (measured
# 2026-12-08, spinbox tooltip); above FLOOR_MAX there is nothing left to
# trace on any scene measured.
FLOOR_MIN = 10
FLOOR_MAX = 90

# Scene-change trigger: re-run the ladder when p99 moves this far. Within
# a session p99 held to +/-0.5 (2026-12-09, seven recordings); across
# scenes it spans 19.7-49.4, so 8 separates "same scene, noise" from
# "new scene".
P99_DRIFT = 8.0

# A candidate earns its coverage only with points: it must carry at least
# this fraction of the richest candidate's points. Coverage-first alone
# crowns the dim session's 29-point single track (coverage 0.97) over the
# 190-point six-track run (coverage 0.64) - measured 2026-12-09.
MIN_POINTS_FRACTION = 0.5

# A matcher run that has not returned in this long is abandoned. At a floor
# below the scene's signal the tracer's track count explodes and the call
# can run for minutes or forever (measured 2026-12-09: floor 13 on the dim
# session ran past 25 s). The Rust binding releases the GIL during the call
# (`py.detach` in engine_rust/src/lib.rs), so the ladder's thread can give
# up on a hung run and keep laddering; a legitimate run costs ~0.14 s, so
# this is ~15x headroom over normal and only bites a true hang.
MATCH_TIMEOUT_S = 2.0


def robust_bg_sigma(view):
    """The scene's background level and noise, robustly.

    The same estimator the audit uses (`tools/pika_dark_line_audit.py`):
    the median as the background, MAD/0.6745 as sigma, floored at 0.5 so
    a perfectly flat frame still yields a usable number (CLAUDE.md: an
    estimator must survive degenerate inputs).
    """
    flat = np.asarray(view, dtype=np.float64).ravel()
    bg = float(np.median(flat))
    mad = float(np.median(np.abs(flat - bg)))
    return bg, max(mad / 0.6745, 0.5)


def scene_p99(view_a, view_b):
    """The brighter of the two views' 99th percentiles.

    The seed statistic: p99 is where the dim fan lines sit above the
    background, and taking the brighter view keeps one specular-dark
    camera from dragging the seed down.
    """
    return float(max(np.percentile(np.asarray(view_a), 99),
                     np.percentile(np.asarray(view_b), 99)))


def candidate_floors(p99, bg, sigma):
    """The floors this scene's statistics propose, low to high, whole levels.

    Grey levels and line peaks are integers and the tracer's response is a
    staircase at integer thresholds (the box scene: floor 29.9 covers 0.24,
    floor 30.0 covers 0.64), so the seed is rounded to a whole level and
    the rungs are whole levels too - a fractional floor can sit in the gap
    below a cliff and miss the scene's optimum.

    A scene with no structure above the noise (p99 within 2 sigma of the
    background - the m4 flat-field frames) gets a single candidate: a
    ladder would spend six matcher calls to learn nothing.
    """
    seed = min(max(int(round(p99 + FLOOR_SEED_MARGIN)), FLOOR_MIN), FLOOR_MAX)
    if p99 <= bg + 2.0 * sigma:
        return (seed,)
    floors = {min(max(seed + off, FLOOR_MIN), FLOOR_MAX)
              for off in FLOOR_LADDER_OFFSETS}
    return tuple(sorted(floors))


def _run_bounded(run, left, right, floor, timeout_s):
    """One matcher run, abandoned if it overruns `timeout_s`.

    Raises TimeoutError - an OSError, which choose_floor already skips -
    when the run is still going after the timeout. The abandoned thread is
    a daemon, so it cannot block interpreter exit, and a run that merely
    finishes late frees its own memory; a truly hung one leaks, which is
    why the timeout is a safety net and not the plan.
    """
    box = {}

    def work():
        try:
            box["result"] = run(left, right, floor)
        except BaseException as exc:  # relayed to the caller below
            box["error"] = exc

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        raise TimeoutError("did not finish in %.0f s" % timeout_s)
    if "error" in box:
        raise box["error"]
    return box["result"]


def choose_floor(run, view_a, view_b, problems=None,
                 timeout_s=MATCH_TIMEOUT_S):
    """Pick the stereo floor this scene wants, by measurement.

    `run(left, right, floor)` is the matcher call - the caller closes
    over the engine and any dedup knob - and returns the engine's result
    dict. Both orderings are run at every candidate floor, because which
    view is left is decided by content, not by slot. A run that overruns
    `timeout_s` (None to wait forever) is abandoned and skipped.

    Returns `(floor, result, first_ordering_won)`; `(None, None, True)`
    when the matcher refused every run. A run that raises is skipped and
    noted in `problems` (when given), not fatal: one bad floor should not
    cost the scene its best one.
    """
    bg, sigma = robust_bg_sigma(view_a)
    candidates = candidate_floors(scene_p99(view_a, view_b), bg, sigma)
    results = []
    for floor in candidates:
        for first in (True, False):
            left, right = (view_a, view_b) if first else (view_b, view_a)
            try:
                if timeout_s is None:
                    res = run(left, right, floor)
                else:
                    res = _run_bounded(run, left, right, floor, timeout_s)
            except (OSError, ValueError) as exc:
                if problems is not None:
                    problems.append("line stereo at floor %.0f failed: %s"
                                    % (floor, exc))
                continue
            results.append((floor, float(res.get("coverage", 0.0)),
                            len(res.get("points", ())), res, first))
    if not results:
        return None, None, True
    richest = max(pts for (_, _, pts, _, _) in results)
    best = None
    for (floor, coverage, pts, res, first) in results:
        if pts < MIN_POINTS_FRACTION * richest:
            continue
        # Coverage first - the system's existing currency: the ordering is
        # picked by it and M13.2 gates on it - points as tiebreak, and the
        # lower floor wins an exact tie, the more permissive read.
        key = (coverage, pts, -floor)
        if best is None or key > best[0]:
            best = (key, floor, res, first)
    return best[1], best[2], best[3]
