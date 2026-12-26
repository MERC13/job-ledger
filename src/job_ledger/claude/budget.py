"""The spending limits on Claude API calls, and the check made before each one (SPEC.md 6.5, A48).

Three limits hold, checked in this order before every call with the call's
reserve, its most possible cost:

1. the run cap: what this run may spend;
2. the budget: what every purpose together may spend in the last 31 days;
3. the share: what matching may spend in the same 31 days, never more than the budget.
   A posting that waited from an earlier run may use only two thirds of it: the last
   third is kept for the postings runs find new (A122).

Prep (milestone 7), applying (milestone 8), rating the matches and scoring the public
list's jobs have their own run caps, ``PREP_RUN_CAP_USD``, ``APPLY_RUN_CAP_USD``,
``RATE_RUN_CAP_USD`` and ``ROUGH_RUN_CAP_USD``, and draw on the same budget; the matching
share does not apply to them (A22, A38, A128, A142).

The 31-day totals are read once, at the start of the run, under the run
lock; the run's own spending is added as it goes. ``CLAUDE_BUDGET_SINCE`` may start
the count later than 31 days ago, for the day the plan's credits renew (A146).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal

from job_ledger.claude.causes import CAP_REACHED, MATCHING_SHARE_REACHED, MONTHLY_BUDGET_REACHED
from job_ledger.errors import ConfigError

WINDOW = timedelta(days=31)
DEFAULT_RUN_CAP = Decimal("1.00")
# Unset means no call at all: spending must be switched on.
DEFAULT_BUDGET = Decimal("0")
DEFAULT_SHARE = Decimal("25")
# The owner's Console spend limit (A48): no setting may go above it.
MAX_BUDGET = Decimal("40")

# The variables that set the limits. The daily workflow hands each one over
# by this name, and tests/test_repository.py checks that it does.
RUN_CAP_VARIABLE = "MATCH_RUN_CAP_USD"
BUDGET_VARIABLE = "CLAUDE_MONTHLY_BUDGET_USD"
SHARE_VARIABLE = "MATCH_MONTHLY_CAP_USD"
SINCE_VARIABLE = "CLAUDE_BUDGET_SINCE"
LIMIT_VARIABLES = (RUN_CAP_VARIABLE, BUDGET_VARIABLE, SHARE_VARIABLE, SINCE_VARIABLE)
PREP_RUN_CAP_VARIABLE = "PREP_RUN_CAP_USD"
DEFAULT_PREP_RUN_CAP = Decimal("3.00")
APPLY_RUN_CAP_VARIABLE = "APPLY_RUN_CAP_USD"
DEFAULT_APPLY_RUN_CAP = Decimal("1.00")
RATE_RUN_CAP_VARIABLE = "RATE_RUN_CAP_USD"
DEFAULT_RATE_RUN_CAP = Decimal("2.00")
ROUGH_RUN_CAP_VARIABLE = "ROUGH_RUN_CAP_USD"
# The first run scores the whole list, later ones only what is new on it.
DEFAULT_ROUGH_RUN_CAP = Decimal("5.00")

_DOLLARS = re.compile(r"\d+(?:\.\d+)?")


@dataclass(frozen=True)
class Limits:
    run_cap: Decimal
    budget: Decimal
    # The share actually applied: never more than the budget.
    share: Decimal
    # True when MATCH_MONTHLY_CAP_USD was set above the budget and was lowered
    # to it. The default share is lowered too, but nobody asked for it.
    share_clamped: bool
    # Calls before this moment are not counted (A146). None: every one of the 31 days is.
    since: datetime | None = None

    def window_start(self, at: datetime) -> datetime:
        """Where the count of what was spent starts, for a run that starts at ``at``.

        A date still to come is left out of account: it would count nothing at all.
        """
        start = at - WINDOW
        if self.since is None or self.since > at:
            return start
        return max(start, self.since)

    def for_step(self, run_cap: Decimal) -> Limits:
        """The limits of a step other than matching: its own run cap, and no share."""
        return replace(self, run_cap=run_cap, share=self.budget, share_clamped=False)

    @property
    def kept_for_new(self) -> Decimal:
        """The part of the share that postings waiting from earlier runs may not use (A122)."""
        return (self.share / 3).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def limits_from_env(environ: Mapping[str, str]) -> Limits:
    """Read the limits. An empty variable, as GitHub Actions gives for an unset one, means unset."""
    run_cap = _dollars(environ, RUN_CAP_VARIABLE, DEFAULT_RUN_CAP, places=2)
    budget = _dollars(environ, BUDGET_VARIABLE, DEFAULT_BUDGET)
    share = _dollars(environ, SHARE_VARIABLE, DEFAULT_SHARE, ceiling=None)
    # Lowered, not refused: on the day the budget drops to 0, the share
    # variable is still set, and the run must go on without calls. The report
    # notes it only when the variable was set, or every run with the budget
    # unset would say the owner asked for more than the budget.
    clamped = bool(environ.get(SHARE_VARIABLE, "").strip()) and share > budget
    return Limits(
        run_cap=run_cap,
        budget=budget,
        share=min(share, budget),
        share_clamped=clamped,
        since=_moment(environ, SINCE_VARIABLE),
    )


def prep_run_cap_from_env(environ: Mapping[str, str]) -> Decimal:
    """What one run may spend on prep packets: $3.00 when unset (A22)."""
    return _dollars(environ, PREP_RUN_CAP_VARIABLE, DEFAULT_PREP_RUN_CAP, places=2)


def apply_run_cap_from_env(environ: Mapping[str, str]) -> Decimal:
    """What one run may spend on applications: $1.00 when unset (A38)."""
    return _dollars(environ, APPLY_RUN_CAP_VARIABLE, DEFAULT_APPLY_RUN_CAP, places=2)


def rate_run_cap_from_env(environ: Mapping[str, str]) -> Decimal:
    """What one run may spend on rating the matches: $2.00 when unset (A128)."""
    return _dollars(environ, RATE_RUN_CAP_VARIABLE, DEFAULT_RATE_RUN_CAP, places=2)


def rough_run_cap_from_env(environ: Mapping[str, str]) -> Decimal:
    """What one run may spend on scoring the public list's jobs: $5.00 when unset (A142)."""
    return _dollars(environ, ROUGH_RUN_CAP_VARIABLE, DEFAULT_ROUGH_RUN_CAP, places=2)


def _moment(environ: Mapping[str, str], name: str) -> datetime | None:
    text = environ.get(name, "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        moment = None
    if moment is None or moment.tzinfo is None:
        raise ConfigError(f"{name} must be a time with its zone, such as 2026-01-31T00:00:00Z")
    return moment.astimezone(UTC)


def _dollars(
    environ: Mapping[str, str],
    name: str,
    default: Decimal,
    *,
    places: int | None = None,
    ceiling: Decimal | None = MAX_BUDGET,
) -> Decimal:
    text = environ.get(name, "").strip()
    if not text:
        return default
    if not _DOLLARS.fullmatch(text):
        raise ConfigError(f"{name} must be an amount in dollars, such as 1.00")
    if places is not None and len(text.partition(".")[2]) > places:
        raise ConfigError(f"{name} must have at most {places} digits after the point")
    amount = Decimal(text)
    if ceiling is not None and amount > ceiling:
        raise ConfigError(f"{name} must be from 0 to {ceiling}")
    return amount


@dataclass
class Ledger:
    """What may still be spent in this run, and the check made before each call."""

    limits: Limits
    # Spending of every purpose, and of matching, since ``Limits.window_start``.
    window_all: Decimal
    window_matching: Decimal
    run_spent: Decimal = Decimal(0)
    # False for every other purpose: only matching has a share of the budget.
    matching: bool = True

    def refusal(self, reserve: Decimal, *, waiting: bool = False) -> str | None:
        """The limit a call with this reserve would break, or None when it may be made.

        ``waiting`` is for a posting that is not new: a third of the share is
        kept from it, so a long backlog cannot leave new postings unjudged.
        """
        if self.run_spent + reserve > self.limits.run_cap:
            return CAP_REACHED
        if self.window_all + self.run_spent + reserve > self.limits.budget:
            return MONTHLY_BUDGET_REACHED
        share = min(self.limits.share, self.limits.budget)
        if waiting:
            share -= self.limits.kept_for_new
        if self.matching and self.window_matching + self.run_spent + reserve > share:
            return MATCHING_SHARE_REACHED
        return None

    def add(self, cost: Decimal) -> None:
        """Count what a call cost."""
        if cost < 0:
            raise ValueError("a cost cannot be negative")
        self.run_spent += cost


@dataclass(frozen=True)
class SpendTotals:
    """What stored calls cost: each counts at its cost, or at its reserve while it is open."""

    # Every purpose, and matching alone, since ``Limits.window_start``.
    window_all: Decimal = Decimal(0)
    window_matching: Decimal = Decimal(0)
    window_calls: int = 0
    # Every purpose, since the first of the month (UTC).
    month_all: Decimal = Decimal(0)


def month_start(at: datetime) -> datetime:
    """The first moment of ``at``'s calendar month, in UTC."""
    return at.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
