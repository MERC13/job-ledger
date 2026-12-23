"""Why a Claude call was not made, or gave nothing usable: the names stored and reported."""

from __future__ import annotations

from job_ledger.claude.messages import ApiFailureKind

# The limit that refused a call (budget.py).
CAP_REACHED = "cap_reached"
MONTHLY_BUDGET_REACHED = "monthly_budget_reached"
MATCHING_SHARE_REACHED = "matching_share_reached"

# Why a request got no answer.
API_UNAVAILABLE = "api_unavailable"
NO_API_CREDIT = "no_api_credit"
CONSOLE_LIMIT_REACHED = "console_limit_reached"
TIME_LIMIT_REACHED = "time_limit_reached"

# What is wrong with an answer.
OUTPUT_CUT_OFF = "output_cut_off"
MODEL_REFUSED = "model_refused"
OUTPUT_INVALID = "output_invalid"

# Why calls stopped for the run, beyond the causes above: the report names it.
RESERVE_EXCEEDED = "reserve_exceeded"
# Calls stop after this many requests in a row that the API could not answer.
UNAVAILABLE_LIMIT = 3

# The cause a failed request gives the work it was for (SPEC.md 6.5).
FAILURE_CAUSES = {
    ApiFailureKind.NO_API_CREDIT: NO_API_CREDIT,
    ApiFailureKind.CONSOLE_LIMIT_REACHED: CONSOLE_LIMIT_REACHED,
    ApiFailureKind.KEY_REFUSED: API_UNAVAILABLE,
    ApiFailureKind.REQUEST_REJECTED: API_UNAVAILABLE,
    ApiFailureKind.UNAVAILABLE: API_UNAVAILABLE,
}
# Refusals that only the owner can lift: calls stop and the run exits 5.
REFUSALS = frozenset(
    {ApiFailureKind.NO_API_CREDIT, ApiFailureKind.CONSOLE_LIMIT_REACHED, ApiFailureKind.KEY_REFUSED}
)
