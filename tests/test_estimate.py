"""The miss-rate arithmetic against SPEC.md's worked example, and its guards (6.2, A19)."""

from __future__ import annotations

import random

import pytest

from job_ledger.public_list.estimate import MIN_OVERLAP, estimate


def test_the_worked_example_of_spec_6_2() -> None:
    result = estimate(40, 25, 20)
    assert result.status == "estimated"
    figures = result.figures
    assert figures is not None
    assert figures.total == pytest.approx(49.76, abs=0.005)
    assert (round(figures.total_low, 1), round(figures.total_high, 1)) == (46.0, 65.3)
    shares = (figures.missed_by_feeds, figures.missed_by_feeds_low, figures.missed_by_feeds_high)
    assert [round(share * 100) for share in shares] == [20, 13, 39]
    assert round(figures.missed_by_both * 100) == 10


@pytest.mark.parametrize(("n1", "n2"), [(0, 0), (50, 0), (0, 30), (50, 30)])
def test_no_overlap_is_not_estimable(n1: int, n2: int) -> None:
    result = estimate(n1, n2, 0)
    assert (result.n1, result.n2, result.m) == (n1, n2, 0)
    assert (result.status, result.figures) == ("not_estimable", None)


def test_a_small_overlap_shows_the_counts_only() -> None:
    assert MIN_OVERLAP == 7
    for m in range(1, 7):
        result = estimate(40, 25, m)
        assert (result.status, result.figures) == ("not_enough_data", None)
    assert estimate(40, 25, 7).status == "estimated"


def test_every_job_found_both_ways_leaves_nothing_missed() -> None:
    figures = estimate(12, 12, 12).figures
    assert figures is not None
    assert (figures.missed_by_feeds, figures.missed_by_both) == (0, 0)
    # The interval's lower limit falls just under what was found: still no share below zero.
    # With no job found one way only, its upper limit says almost nothing, and stays a share.
    assert figures.missed_by_feeds_low == 0
    assert 0.9 < figures.missed_by_feeds_high < 1


@pytest.mark.parametrize(("n1", "n2", "m"), [(3, 9, 4), (9, 3, 4), (9, 9, -1)])
def test_an_impossible_overlap_is_refused(n1: int, n2: int, m: int) -> None:
    with pytest.raises(ValueError, match="overlap"):
        estimate(n1, n2, m)


def test_the_figures_are_ordered_shares_and_find_a_known_total() -> None:
    rng = random.Random(7)
    inside = 0
    rounds = 400
    for _ in range(rounds):
        # 500 jobs, each found by either way on its own chance: 60% and 30%.
        feeds = {job for job in range(500) if rng.random() < 0.6}
        listed = {job for job in range(500) if rng.random() < 0.3}
        figures = estimate(len(feeds), len(listed), len(feeds & listed)).figures
        assert figures is not None
        assert (
            0
            <= figures.missed_by_feeds_low
            <= figures.missed_by_feeds
            <= figures.missed_by_feeds_high
            <= 1
        )
        assert figures.missed_by_both <= figures.missed_by_feeds
        inside += figures.total_low <= 500 <= figures.total_high
    # A 95% range holds the truth about 95 times in 100.
    assert 0.92 <= inside / rounds <= 0.99
