"""Deciding which half of a Pika period is the lit one, from the difference.

Kept apart from the window and from `pika_preview` so it can be tested without
PyQt or the Rust engine: it is numpy and nothing else.

The window used to read the lit/ambient decision off the two buffers' mean
level, and so did the engine's own `levels_alternate` flag. Both fail on a line
scanner aimed at a dark target: three thin lines move a frame's mean by only
hundredths of a level, so the engine reports the two buffers as the same level
and a mean — trimmed or not — cannot separate them. The pattern is there in the
difference, just sparse. So this reads the bright tail, not the mean.
"""

import numpy as np


def pattern_level_delta(difference, floor: float = 8.0, stride: int = 97) -> float:
    """Which half of a period carries the projected line pattern, and by how much.

    `difference` is the period's second buffer minus its first. A lit half shows
    up as a bright tail: if the second buffer is lit the lines stand out as
    strongly-positive pixels, if the first is lit they stand out as strongly-
    negative ones. So add the mean of the strongly-positive pixels to the mean of
    the strongly-negative ones (the latter is already negative) — the sign of the
    result is which half is lit. The flat background and a hand (present in both
    buffers, so it cancels in the difference) feed neither tail, so neither can
    flip the sign — which is what a plain mean could not promise.

    `stride` samples the difference the same way the engine samples buffer
    levels, so the preview weighs the same kind of evidence the pairing trusts.

    Positive says the second buffer is the lit one, negative the first, and 0
    that neither half carries a pattern worth calling lit. The value is in levels
    (the mean of the tail), so it is large whenever a real pattern is present and
    near zero when there is none — projector off, or both halves lit alike."""
    if difference is None or difference.size == 0:
        return 0.0
    samples = difference[::stride].astype(np.float64).ravel()
    if samples.size < 8:
        return 0.0
    high = samples[samples > floor]
    low = samples[samples < -floor]
    upper = float(high.mean()) if high.size else 0.0
    lower = float(low.mean()) if low.size else 0.0
    return upper + lower
