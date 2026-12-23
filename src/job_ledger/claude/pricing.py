"""Claude API prices, the reserve held before a call, and what a call cost (SPEC.md 6.5).

Prices are in US dollars per million tokens, keyed by model ID, and were
checked against Anthropic's pricing page on ``PRICES_CHECKED``. A model with
no price here cannot be used: its cost could not be counted against the caps.
Amounts are ``Decimal`` and rounded up to six decimal places, as the database
stores them, so a total never comes out lower than what was spent.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from types import MappingProxyType
from typing import TYPE_CHECKING

from job_ledger.errors import ConfigError

if TYPE_CHECKING:
    from job_ledger.claude.messages import Usage

PRICES_CHECKED = "2026-12-19"

# Input tokens the reserve adds to the counted ones: the count is an
# estimate, and the API adds prompts of its own for thinking and for the
# output format.
RESERVE_OVERHEAD_TOKENS = 2_000

# A call that ran with inference_geo "us" is billed at 1.1 times every
# price (pricing page, checked on PRICES_CHECKED). The requests do not ask
# for it, but a workspace's default can; the usage reports it. Any region
# other than "global" is priced this way, the higher of the two.
REGIONAL_MULTIPLIER = Decimal("1.1")
_STANDARD_REGIONS = frozenset({None, "global"})

_MILLION = Decimal(1_000_000)
_PLACES = Decimal("0.000001")


@dataclass(frozen=True)
class Price:
    """Dollars per million tokens of each kind."""

    input: Decimal
    cache_write_5m: Decimal
    cache_write_1h: Decimal
    cache_read: Decimal
    output: Decimal


def _price(input: str, write_5m: str, write_1h: str, read: str, output: str) -> Price:
    return Price(
        Decimal(input), Decimal(write_5m), Decimal(write_1h), Decimal(read), Decimal(output)
    )


PRICES: Mapping[str, Price] = MappingProxyType(
    {
        "claude-opus-5-5": _price("4", "5", "8", "0.20", "20"),
        "claude-sonnet-5-5": _price("2", "2.50", "4", "0.10", "10"),
        "claude-haiku-5-5": _price("0.10", "0.125", "0.20", "0.01", "0.50"),
    }
)
# Models whose prices rise for a long prompt: above this many input tokens,
# cache writes and reads included, the whole request is priced at the second
# rate.
LONG_PROMPT: Mapping[str, tuple[int, Price]] = MappingProxyType(
    {"claude-haiku-5-5": (100_000, _price("0.50", "0.625", "1.00", "0.05", "2.50"))}
)


def price_for(model: str, *, prompt_tokens: int = 0) -> Price:
    """The prices for a model, for a prompt of ``prompt_tokens`` input tokens."""
    price = PRICES.get(model)
    if price is None:
        known = ", ".join(sorted(PRICES))
        raise ConfigError(f"CLAUDE_MODEL must be a model this program has prices for: {known}")
    long_prompt = LONG_PROMPT.get(model)
    if long_prompt is not None and prompt_tokens > long_prompt[0]:
        return long_prompt[1]
    return price


def round_up(amount: Decimal) -> Decimal:
    """Round up to six places, the precision the database stores."""
    return amount.quantize(_PLACES, rounding=ROUND_CEILING)


def reserve_usd(model: str, counted_input: int, max_tokens: int) -> Decimal:
    """The most a call can cost, held against the caps before it is sent.

    The counted input, plus ``RESERVE_OVERHEAD_TOKENS``, is priced at the
    5-minute cache-write rate, the highest input rate this program's requests
    can incur, and ``max_tokens`` at the output price. A call that a
    workspace's default region bills at ``REGIONAL_MULTIPLIER`` can cost up
    to that much more; such a cost is caught as more than the reserve.
    """
    if counted_input < 0 or max_tokens < 0:
        raise ValueError("token counts cannot be negative")
    input_tokens = counted_input + RESERVE_OVERHEAD_TOKENS
    price = price_for(model, prompt_tokens=input_tokens)
    return round_up((input_tokens * price.cache_write_5m + max_tokens * price.output) / _MILLION)


def lower_bound_usd(model: str, max_tokens: int) -> Decimal:
    """The least any reserve can be: ``max_tokens`` at the output price.

    Checked before tokens are counted, so a cap or budget that cannot cover
    even this makes no request at all.
    """
    if max_tokens < 0:
        raise ValueError("token counts cannot be negative")
    return round_up(max_tokens * price_for(model).output / _MILLION)


def cost_usd(model: str, usage: Usage) -> Decimal:
    """What a call cost, from the usage the API reported.

    A cache write that the usage does not split by lifetime is priced at the
    5-minute rate: the requests ask only for the 5-minute cache, so that is
    what they write, and the cost stays within the reserve.
    """
    prompt_tokens = (
        usage.input_tokens
        + usage.cache_write_5m
        + usage.cache_write_1h
        + usage.cache_write_unsplit
        + usage.cache_read
    )
    price = price_for(model, prompt_tokens=prompt_tokens)
    total = (
        usage.input_tokens * price.input
        + (usage.cache_write_5m + usage.cache_write_unsplit) * price.cache_write_5m
        + usage.cache_write_1h * price.cache_write_1h
        + usage.cache_read * price.cache_read
        + usage.output_tokens * price.output
    )
    if usage.inference_geo not in _STANDARD_REGIONS:
        total *= REGIONAL_MULTIPLIER
    return round_up(total / _MILLION)


def usd(amount: Decimal) -> str:
    """An amount in dollars, with two to six decimal places: ``0.1392``, ``35.00``."""
    whole, _, places = f"{amount.quantize(Decimal('0.000001')):f}".partition(".")
    return f"{whole}.{places.rstrip('0').ljust(2, '0')}"
