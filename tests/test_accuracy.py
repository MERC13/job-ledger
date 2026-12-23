"""The arithmetic of precision and recall (SPEC.md, 6.3), against its worked examples."""

from __future__ import annotations

import math

import pytest

from job_ledger.owner.accuracy import (
    MATCH,
    MODEL_REJECT,
    RULE_REJECT,
    Share,
    at_most,
    figures,
    recall_of,
    wilson,
)


def rounded(value: float) -> float:
    return round(value * 100, 1)


@pytest.mark.parametrize(
    ("yes", "labeled", "low", "high"),
    [(36, 40, 76.9, 96.0), (18, 20, 69.9, 97.2), (0, 10, 0.0, 27.8), (10, 10, 72.2, 100.0)],
)
def test_wilson(yes: int, labeled: int, low: float, high: float) -> None:
    found = wilson(yes, labeled)
    assert found is not None
    assert (rounded(found.low), rounded(found.high)) == (low, high)


@pytest.mark.parametrize(
    ("yes", "labeled", "limit"), [(0, 20, 13.9), (0, 100, 3.0), (1, 20, 21.6), (20, 20, 100.0)]
)
def test_the_most_a_share_can_be(yes: int, labeled: int, limit: float) -> None:
    found = at_most(yes, labeled)
    assert found is not None and rounded(found) == limit
    # What it means: at that share, so few would turn up one time in twenty.
    if yes == 0:
        assert math.isclose((1 - found) ** labeled, 0.05, rel_tol=1e-9)


def test_nothing_labeled_gives_no_figure() -> None:
    assert wilson(0, 0) is None and at_most(0, 0) is None
    found = figures([], match_size=5, reject_size=5)
    assert found.precision_range is None and found.recall is None
    assert found.rule_rejects_at_most is None and found.matches.value is None


def test_recall_weighs_each_group_by_its_size() -> None:
    # 90% of 300 matches are true: 270 found. 5% of 700 rejects are: 35 missed.
    found = recall_of(Share(36, 40), Share(2, 40), 300, 700)
    assert found is not None
    assert math.isclose(found.value, 270 / 305)
    assert found.range.low < found.value < found.range.high
    # The same shares in a larger rejected group mean more missed.
    larger = recall_of(Share(36, 40), Share(2, 40), 300, 7_000)
    assert larger is not None and larger.value < found.value
    assert larger.range.high < found.range.high


def test_the_same_labels_always_give_the_same_range() -> None:
    first, second = (recall_of(Share(36, 40), Share(2, 40), 300, 700) for _ in range(2))
    assert first == second


def test_the_recall_range_holds_95_percent_of_the_draws() -> None:
    """Checked against the beta distributions themselves, by another seed."""
    import random

    found = recall_of(Share(30, 40), Share(4, 40), 100, 100)
    assert found is not None
    rng = random.Random(99)
    inside = 0
    for _ in range(20_000):
        p, q = rng.betavariate(30.5, 10.5), rng.betavariate(4.5, 36.5)
        inside += found.range.low <= p / (p + q) <= found.range.high
    assert 0.94 < inside / 20_000 < 0.96


@pytest.mark.parametrize(
    ("matches", "rejects", "known"),
    [
        (Share(9, 40), Share(0, 40), False),
        (Share(9, 40), Share(1, 40), True),
        (Share(10, 40), Share(0, 40), True),
        # Rejects exist and none was labeled: what was missed is unknown.
        (Share(30, 40), Share(0, 0), False),
    ],
)
def test_recall_needs_ten_true_matches_and_both_groups(
    matches: Share, rejects: Share, known: bool
) -> None:
    assert (recall_of(matches, rejects, 100, 100) is not None) == known


def test_with_no_rejects_at_all_nothing_was_missed() -> None:
    found = recall_of(Share(30, 40), Share(0, 0), 100, 0)
    assert found is not None and (found.value, found.range.low) == (1.0, 1.0)


def test_labels_are_counted_in_their_group() -> None:
    labels = [(MATCH, True)] * 3 + [(MATCH, False), (MODEL_REJECT, True), (RULE_REJECT, False)]
    found = figures(labels, match_size=4, reject_size=1)
    assert (found.matches, found.model_rejects) == (Share(3, 4), Share(1, 1))
    assert found.rule_rejects == Share(0, 1)
    assert found.true_matches == 4
