from __future__ import annotations

import pytest

from mcp_testkit.stats import allowed_errors, percentile, samples_that_settle_p95


@pytest.mark.parametrize(
    ("values", "q", "expected"),
    [
        ([1.0, 2.0, 3.0, 4.0], 0.5, 2.5),
        ([1.0, 2.0, 3.0, 4.0], 0.95, 3.85),
        ([4.0, 1.0, 3.0, 2.0], 0.95, 3.85),
        ([10.0], 0.95, 10.0),
        ([1.0, 2.0], 0.0, 1.0),
        ([1.0, 2.0], 1.0, 2.0),
        ([float(i) for i in range(1, 21)], 0.95, 19.05),
    ],
)
def test_percentile_matches_linear_interpolation(values: list[float], q: float, expected: float) -> None:
    # expected values are NumPy's default ("linear") method
    assert percentile(values, q) == pytest.approx(expected)


def test_percentile_rejects_bad_input() -> None:
    with pytest.raises(ValueError, match="empty"):
        percentile([], 0.5)
    with pytest.raises(ValueError, match="between"):
        percentile([1.0], 1.5)


@pytest.mark.parametrize(("planned", "expected"), [(1, 1), (2, 2), (5, 2), (20, 2), (37, 3), (100, 6)])
def test_samples_that_settle_p95(planned: int, expected: int) -> None:
    assert samples_that_settle_p95(planned) == expected


@pytest.mark.parametrize("planned", [1, 2, 5, 20, 37, 100])
def test_the_settling_count_is_exact(planned: int) -> None:
    # threshold 1.0; slow samples sit just above it, the others are instant
    slow = samples_that_settle_p95(planned)
    values = [0.0] * (planned - slow) + [1.01] * slow
    assert percentile(values, 0.95) > 1.0
    if slow > 1:
        # one slow sample fewer and p95 can still be within the threshold
        values = [0.0] * (planned - slow + 1) + [1.01] * (slow - 1)
        assert percentile(values, 0.95) <= 1.0


@pytest.mark.parametrize(
    ("planned", "rate", "expected"),
    [(20, 0.05, 1), (20, 0.0, 0), (10, 0.05, 0), (100, 0.1, 10), (3, 1.0, 3)],
)
def test_allowed_errors(planned: int, rate: float, expected: int) -> None:
    assert allowed_errors(planned, rate) == expected
