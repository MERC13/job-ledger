"""Prices, the reserve before a call and the cost after it (SPEC.md 6.5)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from job_ledger.claude.messages import Usage
from job_ledger.claude.pricing import (
    LONG_PROMPT,
    PRICES,
    PRICES_CHECKED,
    REGIONAL_MULTIPLIER,
    RESERVE_OVERHEAD_TOKENS,
    Price,
    cost_usd,
    lower_bound_usd,
    price_for,
    reserve_usd,
    round_up,
)
from job_ledger.errors import ConfigError

OPUS = "claude-opus-5-5"
HAIKU = "claude-haiku-5-5"


def dollars(*values: str) -> Price:
    return Price(*(Decimal(value) for value in values))


def test_the_table_holds_the_checked_prices() -> None:
    assert PRICES_CHECKED == "2026-12-19"
    assert dict(PRICES) == {
        "claude-opus-5-5": dollars("4", "5", "8", "0.20", "20"),
        "claude-sonnet-5-5": dollars("2", "2.50", "4", "0.10", "10"),
        "claude-haiku-5-5": dollars("0.10", "0.125", "0.20", "0.01", "0.50"),
    }
    assert dict(LONG_PROMPT) == {
        "claude-haiku-5-5": (100_000, dollars("0.50", "0.625", "1.00", "0.05", "2.50"))
    }
    assert RESERVE_OVERHEAD_TOKENS == 2_000


def test_an_unknown_model_is_a_configuration_error() -> None:
    with pytest.raises(ConfigError, match="CLAUDE_MODEL") as caught:
        price_for("claude-unknown-1")
    assert "claude-opus-5-5" in str(caught.value)
    with pytest.raises(ConfigError):
        reserve_usd("claude-opus-5-5-20260401", 5_000, 4_000)
    with pytest.raises(ConfigError):
        cost_usd("", Usage())


def test_the_worked_example_reserve_is_0_115() -> None:
    # (7,000 x $5 + 4,000 x $20) / 10^6
    assert reserve_usd(OPUS, 5_000, 4_000) == Decimal("0.115")
    assert lower_bound_usd(OPUS, 4_000) == Decimal("0.08")


@pytest.mark.parametrize(
    ("usage", "cost"),
    [
        (Usage(input_tokens=1_800, cache_write_5m=3_000, output_tokens=600), "0.0342"),
        (Usage(input_tokens=2_200, cache_read=3_000, output_tokens=450), "0.0184"),
        (Usage(input_tokens=1_500, cache_read=3_000, output_tokens=4_000), "0.0866"),
    ],
)
def test_the_worked_example_costs(usage: Usage, cost: str) -> None:
    assert cost_usd(OPUS, usage) == Decimal(cost)
    # Each stays inside the reserve, even the one cut off at max_tokens.
    assert cost_usd(OPUS, usage) <= reserve_usd(OPUS, 5_000, 4_000)


def test_cache_writes_are_priced_by_lifetime_and_an_unsplit_write_at_five_minutes() -> None:
    assert cost_usd(OPUS, Usage(cache_write_5m=1_000_000)) == Decimal("5")
    assert cost_usd(OPUS, Usage(cache_write_1h=1_000_000)) == Decimal("8")
    # The requests ask only for the 5-minute cache, so that is what they write.
    assert cost_usd(OPUS, Usage(cache_write_unsplit=1_000_000)) == Decimal("5")
    assert cost_usd(OPUS, Usage(cache_read=1_000_000)) == Decimal("0.2")
    assert cost_usd(OPUS, Usage(input_tokens=1_000_000)) == Decimal("4")
    assert cost_usd(OPUS, Usage(output_tokens=1_000_000)) == Decimal("20")


@pytest.mark.parametrize("model", sorted(PRICES))
@pytest.mark.parametrize("counted", [0, 5_000, 20_000, 98_000, 150_000])
@pytest.mark.parametrize(
    "split",
    [
        # (uncached, 5-minute write, unsplit write, cache read) shares of the input.
        (1, 0, 0, 0),
        (0, 1, 0, 0),
        (0, 0, 1, 0),
        (0, 0, 0, 1),
        (1, 1, 1, 1),
    ],
)
def test_a_call_never_costs_more_than_its_reserve(
    model: str, counted: int, split: tuple[int, int, int, int]
) -> None:
    # Any usage the requests allow: input up to the count plus the margin,
    # written to the 5-minute cache or not, and output up to max_tokens.
    budget = counted + RESERVE_OVERHEAD_TOKENS
    share = budget // sum(split)
    plain, write_5m, unsplit, read = (part * share for part in split)
    usage = Usage(
        input_tokens=plain,
        cache_write_5m=write_5m,
        cache_write_unsplit=unsplit,
        cache_read=read,
        output_tokens=4_000,
    )
    assert cost_usd(model, usage) <= reserve_usd(model, counted, 4_000)


def test_a_call_billed_in_a_region_costs_more() -> None:
    usage = Usage(input_tokens=1_800, cache_write_5m=3_000, output_tokens=600)
    standard = cost_usd(OPUS, usage)
    assert standard == Decimal("0.0342")
    assert cost_usd(OPUS, replace(usage, inference_geo="global")) == standard
    assert Decimal("1.1") == REGIONAL_MULTIPLIER
    assert cost_usd(OPUS, replace(usage, inference_geo="us")) == Decimal("0.03762")
    # A region this program does not know is priced the higher way too.
    assert cost_usd(OPUS, replace(usage, inference_geo="eu")) == Decimal("0.03762")


def test_haiku_prices_rise_above_100k_prompt_tokens() -> None:
    # Every input token counts towards the threshold, cache reads and writes too.
    at_limit = Usage(input_tokens=50_000, cache_read=40_000, cache_write_5m=10_000)
    above = Usage(input_tokens=50_001, cache_read=40_000, cache_write_5m=10_000)
    short = price_for(HAIKU)
    long = price_for(HAIKU, prompt_tokens=100_001)
    assert price_for(HAIKU, prompt_tokens=100_000) == short
    assert long.input == Decimal("0.50")
    assert cost_usd(HAIKU, at_limit) == round_up(
        (50_000 * short.input + 40_000 * short.cache_read + 10_000 * short.cache_write_5m)
        / 1_000_000
    )
    assert cost_usd(HAIKU, above) == round_up(
        (50_001 * long.input + 40_000 * long.cache_read + 10_000 * long.cache_write_5m) / 1_000_000
    )
    # Opus has one price whatever the length.
    assert price_for(OPUS, prompt_tokens=900_000) == price_for(OPUS)


def test_the_haiku_reserve_uses_the_long_prompt_price_once_the_margin_crosses_100k() -> None:
    # 98,000 counted + 2,000 margin = 100,000: still the short price.
    assert reserve_usd(HAIKU, 98_000, 4_000) == Decimal("0.0145")
    # One more token and the whole request is priced at the long rate.
    assert reserve_usd(HAIKU, 98_001, 4_000) == round_up(
        (Decimal(100_001) * Decimal("0.625") + 4_000 * Decimal("2.50")) / 1_000_000
    )


def test_amounts_are_rounded_up_to_six_places() -> None:
    # One cache-read token on Opus is $0.0000002.
    assert cost_usd(OPUS, Usage(cache_read=1)) == Decimal("0.000001")
    assert cost_usd(OPUS, Usage(input_tokens=1)) == Decimal("0.000004")
    assert cost_usd(OPUS, Usage()) == Decimal("0")
    assert round_up(Decimal("0.1234561")) == Decimal("0.123457")
    assert round_up(Decimal("0.123456")) == Decimal("0.123456")
    assert reserve_usd(HAIKU, 1, 1).as_tuple().exponent == -6


def test_negative_token_counts_are_refused() -> None:
    with pytest.raises(ValueError):
        reserve_usd(OPUS, -1, 4_000)
    with pytest.raises(ValueError):
        lower_bound_usd(OPUS, -1)
