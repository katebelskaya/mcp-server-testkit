"""Percentiles and the early-stop rules of the budget sampling."""

from __future__ import annotations

import math
from collections.abc import Sequence


def percentile(values: Sequence[float], q: float) -> float:
    """The q-quantile (0..1) with linear interpolation between closest ranks, as NumPy's default method."""
    if not values:
        raise ValueError("percentile of an empty sequence")
    if not 0.0 <= q <= 1.0:
        raise ValueError("q must be between 0 and 1")
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (position - low) * (ordered[high] - ordered[low])


def samples_that_settle_p95(planned: int) -> int:
    """How many samples above the p95 threshold make the final p95 exceed it, whatever the other samples are.

    p95 is at least the value at sorted index floor(0.95 * (n - 1)); once that many slow samples are in, that
    index holds a slow sample.
    """
    if planned < 1:
        raise ValueError("planned must be at least 1")
    return planned - math.floor(0.95 * (planned - 1))


def allowed_errors(planned: int, max_error_rate: float) -> int:
    """The most errors `planned` calls may have and stay within `max_error_rate`."""
    return math.floor(max_error_rate * planned + 1e-9)
