"""How many postings two ways of looking both missed (SPEC.md, section 6.2).

Arithmetic only. The feeds found ``n1`` jobs, a public list ``n2``, and
``m`` of them are the same. Chapman's estimator turns the overlap into a
total, and a transformed-logit interval gives its range. The two ways are not
independent, which makes the total too low, so every share here is a floor.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

ESTIMATED, NOT_ENOUGH_DATA, NOT_ESTIMABLE = "estimated", "not_enough_data", "not_estimable"
# With fewer jobs found by both, only the counts are shown (A19).
MIN_OVERLAP = 7
Z = 1.96


@dataclass(frozen=True)
class Figures:
    """The estimated total and the shares missed, each from 0 to 1."""

    total: float
    total_low: float
    total_high: float
    missed_by_feeds: float
    missed_by_feeds_low: float
    missed_by_feeds_high: float
    missed_by_both: float


@dataclass(frozen=True)
class Estimate:
    n1: int
    n2: int
    m: int
    status: str
    # None unless the status is ``estimated``.
    figures: Figures | None = None


def estimate(n1: int, n2: int, m: int) -> Estimate:
    """The miss rate from the two counts and their overlap, or why there is none."""
    if not 0 <= m <= min(n1, n2):
        raise ValueError("the overlap cannot be larger than either count")
    if m == 0:
        return Estimate(n1, n2, m, NOT_ESTIMABLE)
    if m < MIN_OVERLAP:
        return Estimate(n1, n2, m, NOT_ENOUGH_DATA)
    found = n1 + n2 - m
    total = (n1 + 1) * (n2 + 1) / (m + 1) - 1
    a, b, c = n1 - m + 0.5, n2 - m + 0.5, m + 0.5
    spread = math.exp(Z * math.sqrt(1 / a + 1 / b + 1 / c + c / (a * b)))
    low = found - 0.5 + (a * b / c) / spread
    high = found - 0.5 + (a * b / c) * spread
    return Estimate(
        n1,
        n2,
        m,
        ESTIMATED,
        Figures(
            total=total,
            total_low=low,
            total_high=high,
            missed_by_feeds=_share_missing(n1, total),
            missed_by_feeds_low=_share_missing(n1, low),
            missed_by_feeds_high=_share_missing(n1, high),
            missed_by_both=_share_missing(found, total),
        ),
    )


def _share_missing(found: int, total: float) -> float:
    # Half a job is taken off the interval's limits, so the lower one can fall
    # just under what was found; a share is never below zero.
    return max(0.0, 1 - found / total)
