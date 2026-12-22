"""How good the matching is, worked out from the owner's hand labels (SPEC.md, 6.3).

Arithmetic only: no database and no Claude call. Precision has a Wilson
interval. Recall weighs the two groups the model judged by their sizes, and
its range comes from seeded draws, so the same labels always give the same
figures. The rules' rejects are audited apart, with an exact upper bound.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable
from dataclasses import dataclass

MATCH, MODEL_REJECT, RULE_REJECT = "match", "model_reject", "rule_reject"
STRATA = (MATCH, MODEL_REJECT, RULE_REJECT)
# The normal quantile of a 95% interval.
Z = 1.959963984540054
DRAWS = 10_000
SEED = 20_270_301
# With fewer labeled true matches, recall reads "insufficient data".
MIN_TRUE_MATCHES = 10


@dataclass(frozen=True)
class Range:
    low: float
    high: float


@dataclass(frozen=True)
class Share:
    """``yes`` of ``labeled`` postings of one group are matches, by the owner's labels."""

    yes: int
    labeled: int

    @property
    def value(self) -> float | None:
        return self.yes / self.labeled if self.labeled else None


@dataclass(frozen=True)
class Recall:
    value: float
    range: Range


@dataclass(frozen=True)
class Figures:
    matches: Share
    model_rejects: Share
    rule_rejects: Share
    # None when nothing was labeled in the group.
    precision_range: Range | None
    # None when there is too little to say.
    recall: Recall | None
    # At most this share of the rules' rejects are matches (one-sided, 95%).
    rule_rejects_at_most: float | None

    @property
    def true_matches(self) -> int:
        return self.matches.yes + self.model_rejects.yes


def wilson(yes: int, labeled: int) -> Range | None:
    """The 95% Wilson score interval of a share."""
    if labeled == 0:
        return None
    share = yes / labeled
    square = Z * Z / labeled
    middle = (share + square / 2) / (1 + square)
    half = Z * math.sqrt(share * (1 - share) / labeled + square / (4 * labeled)) / (1 + square)
    # Exact at the ends, where rounding would leave a tiny remainder.
    low = 0.0 if yes == 0 else middle - half
    high = 1.0 if yes == labeled else middle + half
    return Range(low, high)


def at_most(yes: int, labeled: int, confidence: float = 0.95) -> float | None:
    """The exact one-sided upper bound of a share: 0 of 20 gives 13.9%."""
    if labeled == 0:
        return None
    if yes == labeled:
        return 1.0

    def chance_of_so_few(share: float) -> float:
        return math.fsum(
            math.comb(labeled, k) * share**k * (1 - share) ** (labeled - k) for k in range(yes + 1)
        )

    low, high = 0.0, 1.0
    for _ in range(60):
        middle = (low + high) / 2
        if chance_of_so_few(middle) > 1 - confidence:
            low = middle
        else:
            high = middle
    return high


def recall_of(matches: Share, rejects: Share, match_size: int, reject_size: int) -> Recall | None:
    """The share of the pool's true matches that the model called a match.

    The pool is what the model judged: ``match_size`` predicted matches and
    ``reject_size`` rejects, each known only through its labeled sample.
    """
    if matches.yes + rejects.yes < MIN_TRUE_MATCHES:
        return None
    if (match_size and not matches.labeled) or (reject_size and not rejects.labeled):
        return None

    def recall(found_share: float, missed_share: float) -> float:
        found, missed = found_share * match_size, missed_share * reject_size
        return found / (found + missed) if found + missed else 0.0

    # Seeded, so that the same labels always show the same range.
    draw = random.Random(SEED)

    def drawn(share: Share) -> float:
        if not share.labeled:
            return 0.0
        return draw.betavariate(share.yes + 0.5, share.labeled - share.yes + 0.5)

    values = sorted(recall(drawn(matches), drawn(rejects)) for _ in range(DRAWS))
    low, high = values[int(DRAWS * 0.025)], values[int(DRAWS * 0.975) - 1]
    return Recall(recall(matches.value or 0.0, rejects.value or 0.0), Range(low, high))


def figures(labels: Iterable[tuple[str, bool]], *, match_size: int, reject_size: int) -> Figures:
    """The figures from (group, is a match) pairs and the sizes of the two judged groups."""
    counts = {stratum: [0, 0] for stratum in STRATA}
    for stratum, is_match in labels:
        counts[stratum][0] += is_match
        counts[stratum][1] += 1
    matches, rejects, ruled = (Share(*counts[stratum]) for stratum in STRATA)
    return Figures(
        matches=matches,
        model_rejects=rejects,
        rule_rejects=ruled,
        precision_range=wilson(matches.yes, matches.labeled),
        recall=recall_of(matches, rejects, match_size, reject_size),
        rule_rejects_at_most=at_most(ruled.yes, ruled.labeled),
    )
