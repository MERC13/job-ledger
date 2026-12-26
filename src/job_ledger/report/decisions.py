"""The report's decisions, and the spending receipt (SPEC.md 6.5)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from job_ledger.claude.budget import WINDOW
from job_ledger.claude.pricing import usd
from job_ledger.discovery.results import RunReport
from job_ledger.report.wording import (
    NOT_COMPUTED,
    cause_words,
    iso_time,
    label_words,
    moment_words,
    table_cell,
)

if TYPE_CHECKING:
    from job_ledger.matching.decide import DecisionSummary

# How much of a fingerprint the report shows.
FINGERPRINT_CHARS = 12


def skip_reason(report: RunReport, decisions: DecisionSummary | None) -> str | None:
    if decisions is None:
        return "a dry run stores nothing" if report.dry_run else "--decide was not given"
    return decisions.skipped_because


def decisions_data(report: RunReport, decisions: DecisionSummary | None) -> dict[str, Any]:
    reason = skip_reason(report, decisions)
    if decisions is None or reason is not None:
        return {"computed": False, "skipped_because": reason}
    return {
        "computed": True,
        "matcher_version": decisions.matcher_version[:FINGERPRINT_CHARS],
        "profile_fingerprint": decisions.profile_fingerprint[:FINGERPRINT_CHARS],
        "candidates": decisions.candidates,
        "by_rule": dict(decisions.by_rule),
        "model": {"match": decisions.match, "no_match": decisions.no_match},
        # Every not-decided outcome of this run, no_description included, and
        # repeats that wrote no new row.
        "not_decided": dict(decisions.not_decided),
        "rows_written": decisions.rows_written,
        "waiting_after_run": dict(decisions.waiting_after_run),
        "open_total": decisions.open_total,
        "open_with_outcome": decisions.open_with_outcome,
    }


_TOKEN_KINDS = ("input", "output", "cache_write", "cache_read")
SHARE_CLAMPED_NOTE = (
    "MATCH_MONTHLY_CAP_USD is above the monthly budget, so the matching share is the budget"
)
MONTH_NOTE = "compare with the Console's spend limit"


def spending_data(decisions: DecisionSummary | None) -> dict[str, Any] | None:
    if decisions is None or decisions.spending is None:
        return None
    receipt = decisions.spending
    tokens = {
        "input": receipt.input_tokens,
        "output": receipt.output_tokens,
        "cache_write": receipt.cache_write_tokens,
        "cache_read": receipt.cache_read_tokens,
    }
    return {
        "purpose": "matching",
        "model": receipt.model,
        "prices_checked": receipt.prices_checked,
        "token_counts": receipt.token_counts,
        "calls": receipt.calls,
        # Output includes thinking.
        "tokens": tokens,
        "average_per_call": (
            {kind: round(count / receipt.calls) for kind, count in tokens.items()}
            if receipt.calls
            else None
        ),
        "cost_usd": usd(receipt.cost),
        "run_cap_usd": usd(receipt.run_cap),
        "deferred_by_cap": receipt.deferred_by_cap,
        "refusals": receipt.refusals,
        "cut_off": receipt.cut_off,
        "invalid": receipt.invalid,
        "unavailable": receipt.unavailable,
        "reserve_exceeded": receipt.reserve_exceeded,
        "stopped": receipt.stopped,
        "window_31_days": {
            "from": iso_time(receipt.window_from),
            "to": iso_time(receipt.window_to),
            "calls": receipt.window_calls,
            "total_usd": usd(receipt.window_total),
            "budget_usd": usd(receipt.budget),
            "matching_usd": usd(receipt.window_matching),
            "share_usd": usd(receipt.share),
            "share_clamped": receipt.share_clamped,
            "kept_for_new_usd": usd(receipt.kept_for_new),
            "note": SHARE_CLAMPED_NOTE if receipt.share_clamped else None,
        },
        "month_to_date": {
            "from": iso_time(receipt.month_from),
            "total_usd": usd(receipt.month_total),
            "note": MONTH_NOTE,
        },
        "api_refused": decisions.api_refused,
    }


def decisions_markdown(data: dict[str, Any]) -> list[str]:
    decisions = data["decisions"]
    lines = ["### Decisions", ""]
    if not decisions["computed"]:
        return [*lines, f"Not computed: {table_cell(decisions['skipped_because'])}.", ""]
    lines += [
        f"Matcher version {decisions['matcher_version']}, profile "
        f"{decisions['profile_fingerprint']}.",
        "",
        "| Decisions | Count |",
        "| --- | ---: |",
        f"| Candidates | {decisions['candidates']} |",
        *(
            f"| No match by rule: {label_words(rule, {}).lower()} | {count} |"
            for rule, count in decisions["by_rule"].items()
        ),
        f"| Match | {decisions['model']['match']} |",
        f"| No match by the model | {decisions['model']['no_match']} |",
        *(
            f"| Not decided: {cause_words(cause)} | {count} |"
            for cause, count in decisions["not_decided"].items()
            if count
        ),
        f"| Rows written | {decisions['rows_written']} |",
        f"| Open postings | {decisions['open_total']} |",
        f"| Open postings with a current outcome | {decisions['open_with_outcome']} |",
        *(
            f"| Waiting after the run: {cause_words(cause)} | {count} |"
            for cause, count in decisions["waiting_after_run"].items()
            if count
        ),
        "",
    ]
    return lines


def _window_words(window: dict[str, Any]) -> str:
    """What the budget was counted over: 31 days, or less when a start date was set (A146)."""
    start, end = window["from"], window["to"]
    if start and end and datetime.fromisoformat(end) - datetime.fromisoformat(start) < WINDOW:
        return "Since the budget's start date"
    return "Last 31 days"


def spending_markdown(data: dict[str, Any]) -> list[str]:
    spending = data["spending"]
    if spending is None:
        return []
    calls = spending["calls"]
    average = spending["average_per_call"] or {}

    def tokens(kind: str) -> str:
        count = spending["tokens"][kind]
        return f"{count} ({average[kind]} per call)" if calls else str(count)

    window = spending["window_31_days"]
    month = spending["month_to_date"]
    stopped = spending["stopped"]
    lines = [
        "### Spending receipt",
        "",
        "| Matching | Value |",
        "| --- | --- |",
        f"| Model | {table_cell(spending['model'])} (prices checked {spending['prices_checked']}) |",
        f"| Calls | {calls}, after {spending['token_counts']} token counts |",
        f"| Input tokens | {tokens('input')} |",
        f"| Output tokens, thinking included | {tokens('output')} |",
        f"| Cache writes | {tokens('cache_write')} |",
        f"| Cache reads | {tokens('cache_read')} |",
        f"| Cost | ${spending['cost_usd']} of a ${spending['run_cap_usd']} cap |",
        f"| Deferred by the cap | {spending['deferred_by_cap']} |",
        f"| Refused by the model | {spending['refusals']} |",
        f"| Cut off | {spending['cut_off']} |",
        f"| Invalid answers | {spending['invalid']} |",
        f"| API unavailable | {spending['unavailable']} |",
        f"| Over their reserve | {spending['reserve_exceeded']} |",
        f"| Calls stopped | {cause_words(stopped) if stopped else 'no'} |",
        f"| {_window_words(window)} | ${window['total_usd']} of the ${window['budget_usd']} budget; "
        f"matching ${window['matching_usd']} of the ${window['share_usd']} share, "
        f"${window['kept_for_new_usd']} of it kept for new postings; "
        f"{window['calls']} calls since {moment_words(window['from'])} |",
        f"| Month to date | ${month['total_usd']} since {moment_words(month['from'])}; {MONTH_NOTE} |",
        "",
    ]
    if window["note"]:
        lines += [f"{window['note']}.", ""]
    if spending["api_refused"]:
        lines += ["The Claude API refused calls, so the run exits 5.", ""]
    return lines


def decisions_line(data: dict[str, Any]) -> str:
    decisions = data["decisions"]
    if not decisions["computed"]:
        return f"Decisions: {NOT_COMPUTED} ({decisions['skipped_because']})"
    waiting = sum(decisions["not_decided"].values())
    causes = ", ".join(
        f"{cause_words(cause)} {count}"
        for cause, count in decisions["not_decided"].items()
        if count
    )
    return (
        f"Decisions: {decisions['candidates']} candidates: "
        f"{sum(decisions['by_rule'].values())} no match by rule, "
        f"{decisions['model']['match']} match, "
        f"{decisions['model']['no_match']} no match by the model, {waiting} not decided"
        + (f" ({causes})" if causes else "")
        + f"; {decisions['open_with_outcome']} of {decisions['open_total']} open postings "
        "have an outcome"
    )


def spending_line(data: dict[str, Any]) -> str | None:
    spending = data["spending"]
    if spending is None:
        return None
    window = spending["window_31_days"]
    stopped = spending["stopped"]
    return (
        f"Spending: {spending['calls']} calls, ${spending['cost_usd']} of a "
        f"${spending['run_cap_usd']} cap; {_window_words(window).lower()} ${window['total_usd']} of "
        f"${window['budget_usd']} (matching ${window['matching_usd']} of "
        f"${window['share_usd']}, ${window['kept_for_new_usd']} of it kept for new postings)"
        + (f"; calls stopped: {cause_words(stopped)}" if stopped else "")
    )
