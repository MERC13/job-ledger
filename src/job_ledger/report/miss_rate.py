"""The report's miss rate: counts and an estimate, never an entry of the list (SPEC.md 6.2)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from job_ledger.discovery.results import RunReport
from job_ledger.report.wording import (
    NOT_COMPUTED,
    iso_time,
    moment_words,
    percent_words,
    table_cell,
)

if TYPE_CHECKING:
    from job_ledger.public_list.second_source import MissRateSummary


def miss_rate_data(report: RunReport, found: MissRateSummary | None) -> dict[str, Any]:
    """The comparison with the public list and the estimate (SPEC.md 6.2), as counts."""
    if found is None:
        reason: str | None = (
            "a dry run stores nothing" if report.dry_run else "--miss-rate was not given"
        )
    else:
        reason = found.skipped_because
    if found is None or reason is not None:
        return {"computed": False, "skipped_because": reason, "list_error": None}
    if found.estimate is None:
        return {"computed": False, "skipped_because": None, "list_error": found.list_error}
    figures = found.estimate.figures
    return {
        "computed": True,
        "skipped_because": None,
        "list_error": None,
        "requests": found.requests_sent,
        # Entries listed now. "outside" is on systems this tool does not read.
        "entries": {
            "listed": found.listed,
            "in_reach": found.in_reach,
            "outside": found.outside,
            "outside_in_scope": found.outside_in_scope,
            "unlinked": found.unlinked,
            "malformed": found.malformed,
        },
        "window": {"from": iso_time(found.window_start), "to": iso_time(found.window_end)},
        # In-scope jobs in the window.
        "found_by_feeds": found.estimate.n1,
        "found_by_list": found.estimate.n2,
        "found_by_both": found.estimate.m,
        "not_on_board": found.not_on_board,
        "missed": found.missed,
        "missed_boards": found.missed_boards,
        # Boards not known before, which the next run reads.
        "boards_revealed": found.revealed,
        "status": found.estimate.status,
        "total": round(figures.total, 1) if figures else None,
        "total_range": [round(figures.total_low, 1), round(figures.total_high, 1)]
        if figures
        else None,
        "missed_by_feeds": round(figures.missed_by_feeds, 4) if figures else None,
        "missed_by_feeds_range": [
            round(figures.missed_by_feeds_low, 4),
            round(figures.missed_by_feeds_high, 4),
        ]
        if figures
        else None,
        "missed_by_both": round(figures.missed_by_both, 4) if figures else None,
    }


def _miss_rate_words(data: dict[str, Any]) -> str:
    """The estimate in one sentence, or why there is none (A19)."""
    found = data["miss_rate"]
    if found["status"] == "not_estimable":
        return "not estimable: no job was found both ways"
    if found["status"] == "not_enough_data":
        return f"not enough data: {found['found_by_both']} found both ways, and 7 are needed"
    low, high = found["missed_by_feeds_range"]
    return (
        f"at least about {percent_words(found['missed_by_feeds'])} "
        f"(range {percent_words(low)} to {percent_words(high)})"
    )


def _miss_rate_reason(found: dict[str, Any]) -> str:
    if found["list_error"] is not None:
        return f"the public list could not be read ({found['list_error']})"
    return str(found["skipped_because"])


def miss_rate_markdown(data: dict[str, Any]) -> list[str]:
    found = data["miss_rate"]
    lines = ["### Miss rate", ""]
    if not found["computed"]:
        return [*lines, f"Not computed: {table_cell(_miss_rate_reason(found))}.", ""]
    entries, window = found["entries"], found["window"]
    lines += [
        "| Miss rate | Value |",
        "| --- | --- |",
        f"| Missed by the feeds | {_miss_rate_words(data)} |",
    ]
    if found["missed_by_both"] is not None:
        low, high = found["total_range"]
        lines += [
            f"| Missed by the feeds and the list | about {percent_words(found['missed_by_both'])} |",
            f"| Jobs in scope, estimated | {found['total']:.0f} ({low:.0f} to {high:.0f}) |",
        ]
    lines += [
        f"| Found by the feeds | {found['found_by_feeds']} |",
        f"| Found by the public list | {found['found_by_list']} |",
        f"| Found by both | {found['found_by_both']} |",
        f"| On the list only | {found['missed']}, on {found['missed_boards']} boards not read |",
        f"| Boards the list revealed, read from the next run on | {found['boards_revealed']} |",
        f"| Left out: their board was read without them | {found['not_on_board']} |",
        f"| Window | {moment_words(window['from'])} to {moment_words(window['to'])} |",
        f"| Entries listed now | {entries['listed']}: {entries['in_reach']} on systems this tool "
        f"reads, {entries['outside']} elsewhere, {entries['unlinked']} with no posting in the "
        f"link; {entries['malformed']} unreadable |",
        f"| Outside reach | {entries['outside_in_scope']} in scope on systems not read |",
        "",
        "Of the jobs in scope on the three systems this tool reads. The feeds and the list are "
        "not independent, so the real share is probably higher; the range covers chance only. "
        "Jobs outside reach are not part of it.",
        "",
    ]
    return lines


def miss_rate_line(data: dict[str, Any]) -> str:
    found = data["miss_rate"]
    if not found["computed"]:
        return f"Missed:   {NOT_COMPUTED} ({_miss_rate_reason(found)})"
    return (
        f"Missed:   {_miss_rate_words(data)}; found by the feeds {found['found_by_feeds']}, by the "
        f"public list {found['found_by_list']}, by both {found['found_by_both']}; "
        f"{found['entries']['outside_in_scope']} more on systems not read"
    )
