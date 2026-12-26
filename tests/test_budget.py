"""The spending limits and the check before each call (SPEC.md 6.5, A48)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from job_ledger.claude.budget import (
    DEFAULT_BUDGET,
    DEFAULT_RUN_CAP,
    DEFAULT_SHARE,
    MAX_BUDGET,
    PREP_RUN_CAP_VARIABLE,
    RATE_RUN_CAP_VARIABLE,
    ROUGH_RUN_CAP_VARIABLE,
    SINCE_VARIABLE,
    WINDOW,
    Ledger,
    Limits,
    limits_from_env,
    prep_run_cap_from_env,
    rate_run_cap_from_env,
    rough_run_cap_from_env,
)
from job_ledger.claude.causes import CAP_REACHED, MATCHING_SHARE_REACHED, MONTHLY_BUDGET_REACHED
from job_ledger.claude.messages import Usage
from job_ledger.claude.pricing import cost_usd, lower_bound_usd, reserve_usd
from job_ledger.errors import ConfigError
from job_ledger.matching.matcher import MAX_TOKENS

OPUS = "claude-opus-5-5"
VARIABLES = ("MATCH_RUN_CAP_USD", "CLAUDE_MONTHLY_BUDGET_USD", "MATCH_MONTHLY_CAP_USD")


def limits(run_cap: str = "1.00", budget: str = "35", share: str = "25") -> Limits:
    return limits_from_env(
        {
            "MATCH_RUN_CAP_USD": run_cap,
            "CLAUDE_MONTHLY_BUDGET_USD": budget,
            "MATCH_MONTHLY_CAP_USD": share,
        }
    )


def test_the_constants() -> None:
    assert timedelta(days=31) == WINDOW
    assert Decimal("1.00") == DEFAULT_RUN_CAP
    assert Decimal("0") == DEFAULT_BUDGET
    assert Decimal("25") == DEFAULT_SHARE
    assert Decimal("40") == MAX_BUDGET


@pytest.mark.parametrize(
    "environ", [{}, dict.fromkeys(VARIABLES, ""), dict.fromkeys(VARIABLES, " ")]
)
def test_unset_or_empty_variables_give_the_defaults(environ: dict[str, str]) -> None:
    # GitHub Actions passes an unset variable as "".
    found = limits_from_env(environ)
    # An unset budget means no call; the default share is then lowered to it,
    # and the report has nothing to say about a variable nobody set.
    assert found == Limits(
        run_cap=Decimal("1.00"), budget=Decimal("0"), share=Decimal("0"), share_clamped=False
    )


def test_set_values_are_read() -> None:
    assert limits(" 0.20 ", "35", "25") == Limits(
        run_cap=Decimal("0.20"), budget=Decimal("35"), share=Decimal("25"), share_clamped=False
    )
    assert limits("0", "40", "40").share == Decimal("40")
    assert limits("40", "0.5", "0").share == Decimal("0")


def test_a_share_above_the_budget_is_lowered_to_it() -> None:
    found = limits(budget="10", share="25")
    assert found.share == Decimal("10")
    assert found.share_clamped is True
    # On 2027-03-01 the budget goes to 0 and the share variable stays set.
    assert (limits(budget="0", share="25").share, limits(budget="0", share="25").share_clamped) == (
        Decimal("0"),
        True,
    )


def test_the_default_share_is_lowered_without_a_note() -> None:
    # The owner set only the budget: the share is the budget, and no variable was too high.
    found = limits_from_env({"CLAUDE_MONTHLY_BUDGET_USD": "10", "MATCH_MONTHLY_CAP_USD": " "})
    assert (found.share, found.share_clamped) == (Decimal("10"), False)
    assert limits_from_env({"CLAUDE_MONTHLY_BUDGET_USD": "35"}).share == Decimal("25")


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("MATCH_RUN_CAP_USD", "abc", "amount in dollars"),
        ("MATCH_RUN_CAP_USD", "-1", "amount in dollars"),
        ("MATCH_RUN_CAP_USD", "$1", "amount in dollars"),
        ("MATCH_RUN_CAP_USD", "1,00", "amount in dollars"),
        ("MATCH_RUN_CAP_USD", "1e1", "amount in dollars"),
        ("MATCH_RUN_CAP_USD", "NaN", "amount in dollars"),
        ("MATCH_RUN_CAP_USD", ".5", "amount in dollars"),
        ("MATCH_RUN_CAP_USD", "0.125", "at most 2 digits"),
        ("MATCH_RUN_CAP_USD", "40.01", "from 0 to 40"),
        ("CLAUDE_MONTHLY_BUDGET_USD", "-0.01", "amount in dollars"),
        ("CLAUDE_MONTHLY_BUDGET_USD", "40.5", "from 0 to 40"),
        ("CLAUDE_MONTHLY_BUDGET_USD", "100", "from 0 to 40"),
        ("MATCH_MONTHLY_CAP_USD", "-5", "amount in dollars"),
        ("MATCH_MONTHLY_CAP_USD", "lots", "amount in dollars"),
    ],
)
def test_bad_values_are_refused_naming_the_variable(name: str, value: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message) as caught:
        limits_from_env({name: value})
    assert name in str(caught.value)


def test_a_share_above_40_is_allowed_and_lowered_to_the_budget() -> None:
    found = limits(budget="35", share="100")
    assert (found.share, found.share_clamped) == (Decimal("35"), True)


AT = datetime(2026, 1, 20, 13, 17, tzinfo=UTC)


@pytest.mark.parametrize(
    ("since", "start"),
    [
        ("", AT - WINDOW),
        ("2026-01-19T02:37:00Z", datetime(2026, 1, 19, 2, 37, tzinfo=UTC)),
        ("2026-01-18T18:37:00-08:00", datetime(2026, 1, 19, 2, 37, tzinfo=UTC)),
        # Longer ago than the window: the 31 days hold again by themselves.
        ("2025-12-01T00:00:00Z", AT - WINDOW),
        # Still to come: it would count nothing, so it changes nothing.
        ("2026-01-20T13:17:01Z", AT - WINDOW),
    ],
)
def test_a_start_date_shortens_the_window(since: str, start: datetime) -> None:
    found = limits_from_env({"CLAUDE_MONTHLY_BUDGET_USD": "35", SINCE_VARIABLE: since})
    assert found.window_start(AT) == start
    # Every other step counts from the same moment, with its own cap and no share.
    step = found.for_step(Decimal("2.00"))
    assert (step.window_start(AT), step.run_cap, step.share) == (
        start,
        Decimal("2.00"),
        Decimal(35),
    )


@pytest.mark.parametrize("bad", ["2026-01-19T02:37:00", "2026-01-19", "soon", "1768790220"])
def test_a_start_date_needs_a_time_and_a_zone(bad: str) -> None:
    with pytest.raises(ConfigError, match=SINCE_VARIABLE):
        limits_from_env({SINCE_VARIABLE: bad})


def test_the_worked_example_stops_at_the_run_cap() -> None:
    # SPEC.md 6.5: Opus, 5,000 counted tokens per call, a $0.20 run cap.
    ledger = Ledger(limits(run_cap="0.20"), window_all=Decimal(0), window_matching=Decimal(0))
    reserve = reserve_usd(OPUS, 5_000, MAX_TOKENS)
    calls = [
        Usage(input_tokens=1_800, cache_write_5m=3_000, output_tokens=600),
        Usage(input_tokens=2_200, cache_read=3_000, output_tokens=450),
        Usage(input_tokens=1_500, cache_read=3_000, output_tokens=4_000),
    ]
    spent_before = []
    for usage in calls:
        assert ledger.refusal(reserve) is None
        spent_before.append(ledger.run_spent)
        ledger.add(cost_usd(OPUS, usage))
    assert spent_before == [Decimal(0), Decimal("0.0342"), Decimal("0.0526")]
    assert ledger.run_spent == Decimal("0.1392")
    # 0.1392 + 0.115 = 0.2542 > 0.20
    assert ledger.refusal(reserve) == CAP_REACHED


def test_the_share_binds_before_the_budget() -> None:
    # 31-day totals of $24.95, of which $24.90 is matching.
    ledger = Ledger(limits(), window_all=Decimal("24.95"), window_matching=Decimal("24.90"))
    reserve = Decimal("0.115")
    # Budget: 24.95 + 0.115 = 25.065 <= 35. Share: 24.90 + 0.115 = 25.015 > 25.
    assert ledger.refusal(reserve) == MATCHING_SHARE_REACHED


def test_a_third_of_the_share_is_kept_from_postings_that_waited() -> None:
    assert limits().kept_for_new == Decimal("8.33")
    used = Decimal("16.50")
    ledger = Ledger(limits(run_cap="10"), window_all=used, window_matching=used)
    # 25 - 8.33 = 16.67 is what waiting postings may reach.
    assert ledger.refusal(Decimal("0.17"), waiting=True) is None
    assert ledger.refusal(Decimal("0.170001"), waiting=True) == MATCHING_SHARE_REACHED
    # A new posting may use all of it.
    assert ledger.refusal(Decimal("0.170001")) is None
    ledger.add(Decimal("8.30"))
    assert ledger.refusal(Decimal("0.20")) is None
    assert ledger.refusal(Decimal("0.200001")) == MATCHING_SHARE_REACHED


@pytest.mark.parametrize(
    ("budget", "share", "kept"),
    [("35", "10", "3.33"), ("10", "25", "3.33"), ("35", "0.02", "0.00"), ("0", "25", "0.00")],
)
def test_what_is_kept_follows_the_share_applied(budget: str, share: str, kept: str) -> None:
    assert limits(budget=budget, share=share).kept_for_new == Decimal(kept)


def test_what_is_kept_counts_for_matching_only() -> None:
    prep = Ledger(limits(), window_all=Decimal(20), window_matching=Decimal(20), matching=False)
    assert prep.refusal(Decimal("0.5"), waiting=True) is None


def test_the_budget_binds_at_35() -> None:
    ledger = Ledger(limits(), window_all=Decimal("34.90"), window_matching=Decimal("10"))
    # 34.90 + 0.115 = 35.015 > 35
    assert ledger.refusal(Decimal("0.115")) == MONTHLY_BUDGET_REACHED


def test_rating_has_its_own_cap() -> None:
    assert rate_run_cap_from_env({}) == Decimal("2.00")
    assert rate_run_cap_from_env({RATE_RUN_CAP_VARIABLE: "0.50"}) == Decimal("0.50")
    for bad in ("1.005", "-1", "two", "1000"):
        with pytest.raises(ConfigError, match=RATE_RUN_CAP_VARIABLE):
            rate_run_cap_from_env({RATE_RUN_CAP_VARIABLE: bad})


def test_the_rough_scores_have_their_own_cap() -> None:
    assert rough_run_cap_from_env({}) == Decimal("5.00")
    assert rough_run_cap_from_env({ROUGH_RUN_CAP_VARIABLE: "0.50"}) == Decimal("0.50")
    # 0 leaves every job without a score, and the site then shows its default.
    assert rough_run_cap_from_env({ROUGH_RUN_CAP_VARIABLE: "0"}) == Decimal("0")
    for bad in ("1.005", "-1", "five", "1000"):
        with pytest.raises(ConfigError, match=ROUGH_RUN_CAP_VARIABLE):
            rough_run_cap_from_env({ROUGH_RUN_CAP_VARIABLE: bad})


def test_prep_has_its_own_cap_and_no_share() -> None:
    assert prep_run_cap_from_env({}) == Decimal("3.00")
    assert prep_run_cap_from_env({PREP_RUN_CAP_VARIABLE: "0.50"}) == Decimal("0.50")
    for bad in ("1.005", "-1", "three", "1000"):
        with pytest.raises(ConfigError, match=PREP_RUN_CAP_VARIABLE):
            prep_run_cap_from_env({PREP_RUN_CAP_VARIABLE: bad})
    used = {"window_all": Decimal("30"), "window_matching": Decimal("25")}
    assert Ledger(limits(), **used).refusal(Decimal("0.5")) == MATCHING_SHARE_REACHED
    prep = Ledger(limits(run_cap="3.00"), **used, matching=False)
    assert prep.refusal(Decimal("3")) is None
    prep.add(Decimal("2.6"))
    assert prep.refusal(Decimal("0.5")) == CAP_REACHED
    assert Ledger(limits(run_cap="9"), **used, matching=False).refusal(Decimal("5.01")) == (
        MONTHLY_BUDGET_REACHED
    )


def test_the_budget_is_checked_before_the_share() -> None:
    ledger = Ledger(limits(), window_all=Decimal("34.95"), window_matching=Decimal("24.95"))
    assert ledger.refusal(Decimal("0.115")) == MONTHLY_BUDGET_REACHED


def test_the_cap_is_checked_first() -> None:
    ledger = Ledger(limits(run_cap="0.10"), window_all=Decimal(35), window_matching=Decimal(25))
    assert ledger.refusal(Decimal("0.115")) == CAP_REACHED


def test_the_run_spending_counts_against_the_window() -> None:
    ledger = Ledger(limits(), window_all=Decimal("24.70"), window_matching=Decimal("24.70"))
    assert ledger.refusal(Decimal("0.115")) is None
    ledger.add(Decimal("0.2"))
    # 24.70 + 0.2 + 0.115 = 25.015 > 25
    assert ledger.refusal(Decimal("0.115")) == MATCHING_SHARE_REACHED


def test_a_spend_exactly_at_a_limit_is_allowed() -> None:
    ledger = Ledger(limits(run_cap="0.23"), window_all=Decimal(0), window_matching=Decimal(0))
    assert ledger.refusal(Decimal("0.23")) is None
    assert ledger.refusal(Decimal("0.230001")) == CAP_REACHED


def test_a_zero_cap_refuses_at_the_check_that_needs_no_call() -> None:
    ledger = Ledger(limits(run_cap="0.00"), window_all=Decimal(0), window_matching=Decimal(0))
    assert ledger.refusal(lower_bound_usd(OPUS, MAX_TOKENS)) == CAP_REACHED


@pytest.mark.parametrize(
    "environ", [{}, {"CLAUDE_MONTHLY_BUDGET_USD": ""}, {"CLAUDE_MONTHLY_BUDGET_USD": "0"}]
)
def test_an_unset_or_zero_budget_refuses_at_the_check_that_needs_no_call(
    environ: dict[str, str],
) -> None:
    ledger = Ledger(limits_from_env(environ), window_all=Decimal(0), window_matching=Decimal(0))
    assert ledger.refusal(lower_bound_usd(OPUS, MAX_TOKENS)) == MONTHLY_BUDGET_REACHED


def test_a_negative_cost_is_refused() -> None:
    ledger = Ledger(limits(), window_all=Decimal(0), window_matching=Decimal(0))
    with pytest.raises(ValueError):
        ledger.add(Decimal("-0.01"))
    assert ledger.run_spent == 0
