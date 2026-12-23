"""The coverage report of one run, as JSON, Markdown and plain text.

The report holds counts and reasons only: no posting titles or text. Company
names and board tokens appear only when ``show_names`` is set, because the
real company list is private and reports reach logs. Decisions and the
spending receipt (SPEC.md 6.5) are counts and amounts too: never a decision's
reason, a posting ID, the profile or the preferences. So are the prep packets
(6.4): never a claim, a quote, a source's address or a suggestion. So are the
applications (6.6): never a question, an answer or a resume line. So is the
miss rate (6.2): never an entry of the public list, nor the name of a board
that the list revealed.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from job_ledger.discovery.results import COVERAGE_STATES, RunReport
from job_ledger.models import BoardRecord, Outcome, public_system

if TYPE_CHECKING:
    from job_ledger.applying.drafts import DraftSummary
    from job_ledger.claude.metered import CallSpending
    from job_ledger.matching.decide import DecisionSummary
    from job_ledger.matching.rating import RatingSummary
    from job_ledger.prep.prep import PrepSummary
    from job_ledger.second_source import MissRateSummary

REPORT_VERSION = 9
NOT_COMPUTED = "not computed"
# How much of a fingerprint the report shows.
FINGERPRINT_CHARS = 12

_POSTING_FIELDS = (
    ("seen", "postings_seen"),
    ("new", "postings_new"),
    ("backlog", "postings_backlog"),
    ("changed", "postings_changed"),
    ("closed", "postings_closed"),
    ("reopened", "postings_reopened"),
)
_UNREAD = (Outcome.NOT_FOUND, Outcome.ERROR, Outcome.SKIPPED)


def board_label(record: BoardRecord, show_names: bool) -> str:
    """Name a board: by its place in the list, or in full when names may be shown."""
    board = record.board
    if not show_names:
        return board.ref
    return f"{board.company} ({board.source}:{board.token})"


def _reason(record: BoardRecord) -> str:
    kind = record.error_kind.value if record.error_kind else record.outcome.value
    return f"{kind}: {record.error_detail}" if record.error_detail else kind


def to_dict(
    report: RunReport,
    *,
    show_names: bool = False,
    decisions: DecisionSummary | None = None,
    prep: PrepSummary | None = None,
    drafts: DraftSummary | None = None,
    ratings: RatingSummary | None = None,
    miss_rate: MissRateSummary | None = None,
) -> dict[str, Any]:
    """Return the report as plain data, ready to be written as JSON.

    Without ``decisions``, ``prep``, ``drafts``, ``ratings`` or ``miss_rate``,
    those are reported as not computed.
    """
    rows = []
    for record in report.records:
        row: dict[str, Any] = {
            "board": board_label(record, show_names),
            "ats": record.board.ats if show_names else public_system(record.board.ats),
            "outcome": record.outcome.value,
            "requests": record.requests_sent,
            "first_read": record.first_read,
            "postings": {name: getattr(record, field) for name, field in _POSTING_FIELDS},
            "not_modified": record.not_modified,
            "error_kind": record.error_kind.value if record.error_kind else None,
            "error_detail": record.error_detail,
            "http_status": record.http_status,
            "warnings": list(record.warnings),
        }
        if show_names:
            row["company"] = record.board.company
            row["vendor_company_name"] = record.vendor_company_name
        rows.append(row)
    coverage = report.company_coverage()
    companies: dict[str, Any] = {"listed": len(coverage)}
    companies.update(
        {state: sum(found == state for found in coverage.values()) for state in COVERAGE_STATES}
    )
    data: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        # "boards", "companies" and "postings" are those of the owner's list;
        # "revealed" holds the boards that only the public list named.
        "dry_run": report.dry_run,
        "run_id": report.run_id,
        "status": report.status,
        "started_at": report.started_at.isoformat(),
        "finished_at": report.finished_at.isoformat(),
        "triggered_by": report.triggered_by,
        "code_version": report.code_version,
        "requests": {"sent": report.requests_sent, "cap": report.request_cap},
        "boards": {
            "listed": report.boards_listed,
            "checked": report.boards_checked,
            "recent": report.boards_recent,
            "failed": report.boards_failed,
            "skipped": report.boards_skipped,
            "not_covered": report.boards_not_covered,
        },
        # Of the boards checked, those the server said had not changed (HTTP 304).
        "boards_not_modified": report.boards_not_modified,
        "companies": companies,
        # null means "not computed": a dry run has no stored state to compare with.
        "postings": {name: report.total(field) for name, field in _POSTING_FIELDS},
        "errors": [
            {"board": board_label(record, show_names), "reason": _reason(record)}
            for record in report.records
            if record.outcome in _UNREAD
        ],
        "not_covered": [
            board_label(record, show_names)
            for record in report.records
            if record.outcome is Outcome.UNSUPPORTED
        ],
        "warnings": [
            {"board": board_label(record, show_names), "warning": warning}
            for record in report.records
            for warning in record.warnings
        ],
        "board_results": rows,
        "revealed": _revealed(report, show_names),
        "miss_rate": _miss_rate(report, miss_rate),
        "prep": _prep(report, prep),
        "applying": _applying(report, drafts),
        "rating": _rating(report, ratings),
        "decisions": _decisions(report, decisions),
        "spending": _spending(decisions),
    }
    if show_names:
        data["company_results"] = [
            {"company": company, "coverage": state} for company, state in coverage.items()
        ]
    return data


def _skip_reason(report: RunReport, decisions: DecisionSummary | None) -> str | None:
    if decisions is None:
        return "a dry run stores nothing" if report.dry_run else "--decide was not given"
    return decisions.skipped_because


def _decisions(report: RunReport, decisions: DecisionSummary | None) -> dict[str, Any]:
    reason = _skip_reason(report, decisions)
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


def _revealed(report: RunReport, show_names: bool) -> dict[str, Any]:
    """What was read of the boards the public list revealed (SPEC.md, A5), as counts."""
    found = report.revealed
    if found is None:
        reason = (
            "a dry run stores nothing" if report.dry_run else "this run did not use the public list"
        )
        return {"computed": False, "skipped_because": reason}
    return {
        "computed": True,
        "skipped_because": None,
        "boards": {
            "listed": found.boards_listed,
            "checked": found.boards_checked,
            "recent": found.boards_recent,
            "failed": found.boards_failed,
            "skipped": found.boards_skipped,
        },
        "boards_not_modified": found.boards_not_modified,
        # Revealed boards this run left alone.
        "boards_gone": found.gone,
        "boards_over_limit": found.over_limit,
        # "seen" are the postings stored; the free rules reject the others.
        "postings": {
            **{name: found.total(field) or 0 for name, field in _POSTING_FIELDS},
            "not_stored": found.total("postings_not_stored") or 0,
        },
        "errors": [
            {"board": board_label(record, show_names), "reason": _reason(record)}
            for record in found.records
            if record.outcome in _UNREAD
        ],
        "warnings": [
            {"board": board_label(record, show_names), "warning": warning}
            for record in found.records
            for warning in record.warnings
        ],
    }


def _miss_rate(report: RunReport, found: MissRateSummary | None) -> dict[str, Any]:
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
        "window": {"from": _iso(found.window_start), "to": _iso(found.window_end)},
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


def _prep(report: RunReport, prep: PrepSummary | None) -> dict[str, Any]:
    """The run's prep packets (SPEC.md 6.4), as counts."""
    if prep is None:
        reason: str | None = (
            "a dry run stores nothing" if report.dry_run else "--prep was not given"
        )
    else:
        reason = prep.skipped_because
    if prep is None or reason is not None or prep.spending is None:
        return {"computed": False, "skipped_because": reason}
    receipt = prep.spending
    return {
        "computed": True,
        "skipped_because": None,
        "requests": prep.requests,
        "already_made": prep.already_made,
        "made": prep.made,
        "not_made": dict(prep.not_made),
        "waiting": dict(prep.waiting),
        # Of the packets stored in this run.
        "sources": dict(prep.sources),
        "lines": prep.lines,
        "quote_checks": {"passed": prep.quotes_passed, "failed": prep.quotes_failed},
        "second_pass": dict(prep.verdicts),
        "claims": dict(prep.claims),
        "dropped": dict(prep.dropped),
        # Of every packet the run worked on, one that then waited included.
        "spending": _call_spending("prep", receipt, prep.api_refused),
    }


def _applying(report: RunReport, drafts: DraftSummary | None) -> dict[str, Any]:
    """The run's applications (SPEC.md 6.6), as counts."""
    if drafts is None:
        reason: str | None = (
            "a dry run stores nothing" if report.dry_run else "--draft was not given"
        )
    else:
        reason = drafts.skipped_because
    if drafts is None or reason is not None or drafts.spending is None:
        return {"computed": False, "skipped_because": reason}
    return {
        "computed": True,
        "skipped_because": None,
        "requests": drafts.requests,
        "already_made": drafts.already_made,
        "made": drafts.made,
        "not_made": dict(drafts.not_made),
        "waiting": dict(drafts.waiting),
        # Of the applications stored in this run.
        "forms": {"read": drafts.forms_read, "failed": drafts.forms_failed},
        "questions": dict(drafts.questions),
        "outcomes": dict(drafts.outcomes),
        "resume_lines_chosen": drafts.bullets,
        "sentences": {"written": drafts.sentences, "kept": drafts.kept},
        "rejected": dict(drafts.rejected),
        "submitted": 0,
        # Of every application the run worked on, one that then waited included.
        "spending": _call_spending("applying", drafts.spending, drafts.api_refused),
    }


def _rating(report: RunReport, ratings: RatingSummary | None) -> dict[str, Any]:
    """The ratings of the matches, as counts: never a posting, a score of one, or a reason."""
    if ratings is None:
        reason: str | None = (
            "a dry run stores nothing" if report.dry_run else "--rate was not given"
        )
    else:
        reason = ratings.skipped_because
    if ratings is None or reason is not None or ratings.spending is None:
        return {"computed": False, "skipped_because": reason}
    return {
        "computed": True,
        "skipped_because": None,
        "matches_to_rate": ratings.requests,
        "rated": ratings.rated,
        "not_rated": dict(ratings.not_rated),
        "waiting": dict(ratings.waiting),
        "experience": {str(score): count for score, count in ratings.experience.items()},
        "chance": {str(score): count for score, count in ratings.chance.items()},
        "spending": _call_spending("rating", ratings.spending, ratings.api_refused),
    }


def _call_spending(purpose: str, receipt: CallSpending, api_refused: bool) -> dict[str, Any]:
    """What one purpose's calls cost, for prep, applying and rating."""
    return {
        "purpose": purpose,
        "model": receipt.model,
        "prices_checked": receipt.prices_checked,
        "token_counts": receipt.token_counts,
        "calls": receipt.calls,
        "tokens": {
            "input": receipt.input_tokens,
            "output": receipt.output_tokens,
            "cache_write": receipt.cache_write_tokens,
            "cache_read": receipt.cache_read_tokens,
        },
        "cost_usd": usd(receipt.cost),
        "run_cap_usd": usd(receipt.run_cap),
        "refusals": receipt.refusals,
        "cut_off": receipt.cut_off,
        "invalid": receipt.invalid,
        "unavailable": receipt.unavailable,
        "reserve_exceeded": receipt.reserve_exceeded,
        "stopped": receipt.stopped,
        "window_31_days_usd": usd(receipt.window_total),
        "budget_usd": usd(receipt.budget),
        "month_to_date_usd": usd(receipt.month_total),
        "api_refused": api_refused,
    }


def usd(amount: Decimal) -> str:
    """An amount in dollars, with two to six decimal places: ``0.1392``, ``35.00``."""
    whole, _, places = f"{amount.quantize(Decimal('0.000001')):f}".partition(".")
    return f"{whole}.{places.rstrip('0').ljust(2, '0')}"


_TOKEN_KINDS = ("input", "output", "cache_write", "cache_read")
SHARE_CLAMPED_NOTE = (
    "MATCH_MONTHLY_CAP_USD is above the monthly budget, so the matching share is the budget"
)
MONTH_NOTE = "compare with the Console's spend limit"


def _spending(decisions: DecisionSummary | None) -> dict[str, Any] | None:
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
            "from": _iso(receipt.window_from),
            "to": _iso(receipt.window_to),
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
            "from": _iso(receipt.month_from),
            "total_usd": usd(receipt.month_total),
            "note": MONTH_NOTE,
        },
        "api_refused": decisions.api_refused,
    }


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


_BOARD_LABELS = {"recent": "Recently read", "not_covered": "Not covered"}
_COMPANY_LABELS = {
    "partial": "Partly covered",
    "not_read": "Not read",
    "not_covered": "Not covered",
}
# Causes and stop kinds as they read mid-sentence.
_CAUSE_LABELS = {
    "no_api_credit": "no API credit",
    "api_unavailable": "API unavailable",
    "unavailable": "API unavailable",
    "request_rejected": "request rejected by the API",
    "reserve_exceeded": "a call cost more than its reserve",
}


def _cause(name: str) -> str:
    return _CAUSE_LABELS.get(name, name.replace("_", " "))


def _label(name: str, labels: dict[str, str]) -> str:
    return labels.get(name, name.replace("_", " ").capitalize())


def _outcome(record: BoardRecord) -> str:
    return f"{record.outcome.value} (unchanged)" if record.not_modified else record.outcome.value


def _shown(value: int | None) -> str:
    return NOT_COMPUTED if value is None else str(value)


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _heading(report: RunReport) -> str:
    return "Discovery dry run" if report.dry_run else "Discovery run"


def _when(report: RunReport) -> str:
    seconds = round((report.finished_at - report.started_at).total_seconds())
    return f"{report.started_at:%Y-%m-%d %H:%M} UTC, {seconds} s"


def _decisions_markdown(data: dict[str, Any]) -> list[str]:
    decisions = data["decisions"]
    lines = ["### Decisions", ""]
    if not decisions["computed"]:
        return [*lines, f"Not computed: {_cell(decisions['skipped_because'])}.", ""]
    lines += [
        f"Matcher version {decisions['matcher_version']}, profile "
        f"{decisions['profile_fingerprint']}.",
        "",
        "| Decisions | Count |",
        "| --- | ---: |",
        f"| Candidates | {decisions['candidates']} |",
        *(
            f"| No match by rule: {_label(rule, {}).lower()} | {count} |"
            for rule, count in decisions["by_rule"].items()
        ),
        f"| Match | {decisions['model']['match']} |",
        f"| No match by the model | {decisions['model']['no_match']} |",
        *(
            f"| Not decided: {_cause(cause)} | {count} |"
            for cause, count in decisions["not_decided"].items()
            if count
        ),
        f"| Rows written | {decisions['rows_written']} |",
        f"| Open postings | {decisions['open_total']} |",
        f"| Open postings with a current outcome | {decisions['open_with_outcome']} |",
        *(
            f"| Waiting after the run: {_cause(cause)} | {count} |"
            for cause, count in decisions["waiting_after_run"].items()
            if count
        ),
        "",
    ]
    return lines


def _counts(counts: dict[str, int]) -> str:
    """The counts above zero in words, or "none"."""
    return ", ".join(f"{_cause(name)} {count}" for name, count in counts.items() if count) or "none"


def _percent(share: float) -> str:
    return f"{share * 100:.0f}%"


def _revealed_markdown(data: dict[str, Any]) -> list[str]:
    found = data["revealed"]
    lines = ["### Boards the public list revealed", ""]
    if not found["computed"]:
        return [*lines, f"Not read: {_cell(found['skipped_because'])}.", ""]
    postings = found["postings"]
    lines += [
        "| Revealed boards | Count |",
        "| --- | ---: |",
        *(
            f"| {_label(name, _BOARD_LABELS) if name != 'listed' else 'To read'} | {count} |"
            for name, count in found["boards"].items()
        ),
        f"| Left alone: gone in the last 7 days | {found['boards_gone']} |",
        f"| Left alone: over the limit of one run | {found['boards_over_limit']} |",
        f"| Postings stored and followed | {postings['seen']} |",
        f"| Not stored: the free rules reject them | {postings['not_stored']} |",
        *(
            f"| {name.capitalize()} | {postings[name]} |"
            for name, _ in _POSTING_FIELDS
            if name != "seen"
        ),
        "",
        f"Of the boards checked, {found['boards_not_modified']} had not changed since their last "
        "read (HTTP 304), so their other postings are not counted again. None of these boards is "
        "part of the tables above.",
        "",
    ]
    for title, items in (
        ("Errors", [f"{item['board']}: {item['reason']}" for item in found["errors"]]),
        ("Warnings", [f"{item['board']}: {item['warning']}" for item in found["warnings"]]),
    ):
        if items:
            lines += [f"{title}:", "", *(f"- {_cell(item)}" for item in items), ""]
    return lines


def _miss_rate_words(data: dict[str, Any]) -> str:
    """The estimate in one sentence, or why there is none (A19)."""
    found = data["miss_rate"]
    if found["status"] == "not_estimable":
        return "not estimable: no job was found both ways"
    if found["status"] == "not_enough_data":
        return f"not enough data: {found['found_by_both']} found both ways, and 7 are needed"
    low, high = found["missed_by_feeds_range"]
    return (
        f"at least about {_percent(found['missed_by_feeds'])} "
        f"(range {_percent(low)} to {_percent(high)})"
    )


def _miss_rate_reason(found: dict[str, Any]) -> str:
    if found["list_error"] is not None:
        return f"the public list could not be read ({found['list_error']})"
    return str(found["skipped_because"])


def _miss_rate_markdown(data: dict[str, Any]) -> list[str]:
    found = data["miss_rate"]
    lines = ["### Miss rate", ""]
    if not found["computed"]:
        return [*lines, f"Not computed: {_cell(_miss_rate_reason(found))}.", ""]
    entries, window = found["entries"], found["window"]
    lines += [
        "| Miss rate | Value |",
        "| --- | --- |",
        f"| Missed by the feeds | {_miss_rate_words(data)} |",
    ]
    if found["missed_by_both"] is not None:
        low, high = found["total_range"]
        lines += [
            f"| Missed by the feeds and the list | about {_percent(found['missed_by_both'])} |",
            f"| Jobs in scope, estimated | {found['total']:.0f} ({low:.0f} to {high:.0f}) |",
        ]
    lines += [
        f"| Found by the feeds | {found['found_by_feeds']} |",
        f"| Found by the public list | {found['found_by_list']} |",
        f"| Found by both | {found['found_by_both']} |",
        f"| On the list only | {found['missed']}, on {found['missed_boards']} boards not read |",
        f"| Boards the list revealed, read from the next run on | {found['boards_revealed']} |",
        f"| Left out: their board was read without them | {found['not_on_board']} |",
        f"| Window | {_moment(window['from'])} to {_moment(window['to'])} |",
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


def _prep_markdown(data: dict[str, Any]) -> list[str]:
    prep = data["prep"]
    lines = ["### Prep packets", ""]
    if not prep["computed"]:
        return [*lines, f"Not computed: {_cell(prep['skipped_because'])}.", ""]
    checks = prep["quote_checks"]
    lines += [
        "| Prep | Value |",
        "| --- | --- |",
        f"| Shortlisted postings | {prep['requests']} |",
        f"| Packet made in an earlier run | {prep['already_made']} |",
        f"| Packets made | {prep['made']} |",
        f"| Not made | {_counts(prep['not_made'])} |",
        f"| Waiting for a later run | {_counts(prep['waiting'])} |",
        f"| Sources | {_counts(prep['sources'])} |",
        f"| Lines written by the model | {prep['lines']} |",
        f"| Quote checks | passed {checks['passed']}, failed {checks['failed']} |",
        f"| Second pass | {_counts(prep['second_pass'])} |",
        f"| Claims | {_counts(prep['claims'])} |",
        f"| Dropped because | {_counts(prep['dropped'])} |",
        *_call_rows(prep["spending"]),
        "",
    ]
    return lines + _refused_note(prep["spending"])


def _applying_markdown(data: dict[str, Any]) -> list[str]:
    applying = data["applying"]
    lines = ["### Applications", ""]
    if not applying["computed"]:
        return [*lines, f"Not computed: {_cell(applying['skipped_because'])}.", ""]
    forms, sentences = applying["forms"], applying["sentences"]
    lines += [
        "| Applying | Value |",
        "| --- | --- |",
        f"| Asked for by the owner | {applying['requests']} |",
        f"| Answered in an earlier run | {applying['already_made']} |",
        f"| Applications made | {applying['made']} |",
        f"| Not made | {_counts(applying['not_made'])} |",
        f"| Waiting for a later run | {_counts(applying['waiting'])} |",
        f"| Public forms | read {forms['read']}, failed {forms['failed']} |",
        f"| Questions | {_counts(applying['questions'])} |",
        f"| Outcomes | {_counts(applying['outcomes'])} |",
        f"| Resume lines chosen | {applying['resume_lines_chosen']} |",
        f"| Sentences | written {sentences['written']}, kept {sentences['kept']} |",
        f"| Rejected because | {_counts(applying['rejected'])} |",
        "| Submitted | 0: the owner submits every application |",
        *_call_rows(applying["spending"]),
        "",
    ]
    return lines + _refused_note(applying["spending"])


def _rating_markdown(data: dict[str, Any]) -> list[str]:
    rating = data["rating"]
    lines = ["### Ratings of the matches", ""]
    if not rating["computed"]:
        return [*lines, f"Not computed: {_cell(rating['skipped_because'])}.", ""]
    lines += [
        "| Rating | Value |",
        "| --- | --- |",
        f"| Open matches to rate | {rating['matches_to_rate']} |",
        f"| Rated | {rating['rated']} |",
        f"| Not rated | {_counts(rating['not_rated'])} |",
        f"| Waiting for a later run | {_counts(rating['waiting'])} |",
        f"| Experience, by score | {_scores(rating['experience'])} |",
        f"| Chance of an interview, by score | {_scores(rating['chance'])} |",
        *_call_rows(rating["spending"]),
        "",
    ]
    return lines + _refused_note(rating["spending"])


def _scores(counts: dict[str, int]) -> str:
    """How many ratings gave each score, the highest first: ``5: 2, 4: 11``."""
    given = [f"{score}: {counts[score]}" for score in sorted(counts, reverse=True) if counts[score]]
    return ", ".join(given) or "none"


def _call_rows(spending: dict[str, Any]) -> list[str]:
    stopped = spending["stopped"]
    return [
        f"| Model | {_cell(spending['model'])} (prices checked {spending['prices_checked']}) |",
        f"| Calls | {spending['calls']}, after {spending['token_counts']} token counts |",
        f"| Tokens | {_counts(spending['tokens'])} |",
        f"| Cost | ${spending['cost_usd']} of a ${spending['run_cap_usd']} cap |",
        f"| Unusable answers | refused {spending['refusals']}, cut off {spending['cut_off']}, "
        f"invalid {spending['invalid']} |",
        f"| API unavailable | {spending['unavailable']} |",
        f"| Over their reserve | {spending['reserve_exceeded']} |",
        f"| Calls stopped | {_cause(stopped) if stopped else 'no'} |",
    ]


def _refused_note(spending: dict[str, Any]) -> list[str]:
    if spending["api_refused"]:
        return ["The Claude API refused calls, so the run exits 5.", ""]
    return []


def _spending_markdown(data: dict[str, Any]) -> list[str]:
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
        f"| Model | {_cell(spending['model'])} (prices checked {spending['prices_checked']}) |",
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
        f"| Calls stopped | {_cause(stopped) if stopped else 'no'} |",
        f"| Last 31 days | ${window['total_usd']} of the ${window['budget_usd']} budget; "
        f"matching ${window['matching_usd']} of the ${window['share_usd']} share, "
        f"${window['kept_for_new_usd']} of it kept for new postings; "
        f"{window['calls']} calls since {_moment(window['from'])} |",
        f"| Month to date | ${month['total_usd']} since {_moment(month['from'])}; {MONTH_NOTE} |",
        "",
    ]
    if window["note"]:
        lines += [f"{window['note']}.", ""]
    if spending["api_refused"]:
        lines += ["The Claude API refused calls, so the run exits 5.", ""]
    return lines


def _moment(iso: str | None) -> str:
    return f"{datetime.fromisoformat(iso):%Y-%m-%d %H:%M} UTC" if iso else NOT_COMPUTED


def to_markdown(
    report: RunReport,
    *,
    show_names: bool = False,
    decisions: DecisionSummary | None = None,
    prep: PrepSummary | None = None,
    drafts: DraftSummary | None = None,
    ratings: RatingSummary | None = None,
    miss_rate: MissRateSummary | None = None,
) -> str:
    """Return the report as Markdown, for a GitHub Actions job summary."""
    data = to_dict(
        report,
        show_names=show_names,
        decisions=decisions,
        prep=prep,
        drafts=drafts,
        ratings=ratings,
        miss_rate=miss_rate,
    )
    lines = [
        f"## {_heading(report)}",
        "",
        f"{_when(report)}. Status: **{report.status}**. "
        f"Requests sent: {report.requests_sent} of at most {report.request_cap}.",
        "",
        "| Boards | Count |",
        "| --- | ---: |",
        *(f"| {_label(name, _BOARD_LABELS)} | {count} |" for name, count in data["boards"].items()),
        "",
        f"Of the boards checked, {data['boards_not_modified']} had not changed since their "
        "last read (HTTP 304).",
        "",
        "| Companies | Count |",
        "| --- | ---: |",
        *(
            f"| {_label(name, _COMPANY_LABELS)} | {count} |"
            for name, count in data["companies"].items()
        ),
        "",
        "| Postings | Count |",
        "| --- | ---: |",
        *(f"| {name.capitalize()} | {_shown(count)} |" for name, count in data["postings"].items()),
        "",
    ]
    if report.dry_run:
        lines += [
            "A dry run writes nothing and has no stored state, so only boards and postings seen are computed.",
            "",
        ]
    lines += _revealed_markdown(data)
    lines += _miss_rate_markdown(data)
    lines += _prep_markdown(data)
    lines += _applying_markdown(data)
    lines += _decisions_markdown(data)
    lines += _rating_markdown(data)
    lines += _spending_markdown(data)
    for title, items in (
        ("Errors", [f"{item['board']}: {item['reason']}" for item in data["errors"]]),
        ("Not covered", list(data["not_covered"])),
        ("Warnings", [f"{item['board']}: {item['warning']}" for item in data["warnings"]]),
    ):
        if items:
            lines += [f"### {title}", "", *(f"- {_cell(item)}" for item in items), ""]
    lines += [
        "### Boards",
        "",
        "| Board | Outcome | Seen | New | Backlog | Changed | Closed | Reopened | Requests |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for record in report.records:
        counts = " | ".join(
            "" if getattr(record, field) is None else str(getattr(record, field))
            for _, field in _POSTING_FIELDS
        )
        lines.append(
            f"| {_cell(board_label(record, show_names))} | {_outcome(record)} | {counts} "
            f"| {record.requests_sent} |"
        )
    if show_names and data.get("company_results"):
        lines += [
            "",
            "### Companies",
            "",
            "| Company | Coverage |",
            "| --- | --- |",
            *(
                f"| {_cell(item['company'])} | {_label(item['coverage'], _COMPANY_LABELS).lower()} |"
                for item in data["company_results"]
            ),
        ]
    return "\n".join(lines) + "\n"


def board_line(record: BoardRecord, position: int, total: int, *, show_names: bool = False) -> str:
    """One progress line for a board, printed as the run goes."""
    label = board_label(record, show_names)
    if record.not_modified:
        detail = f"{record.postings_seen} postings, unchanged since the last read (HTTP 304)"
    elif record.outcome in (Outcome.OK, Outcome.OK_EMPTY):
        detail = f"{record.postings_seen} postings"
        if record.postings_new is not None:
            detail += (
                f" ({record.postings_new} new, {record.postings_backlog} backlog, "
                f"{record.postings_changed} changed, {record.postings_closed} closed, "
                f"{record.postings_reopened} reopened)"
            )
        if record.postings_not_stored is not None:
            detail += f", {record.postings_not_stored} more not stored"
        if show_names and record.vendor_company_name:
            detail += f", named {record.vendor_company_name!r} by the vendor"
    elif record.outcome is Outcome.UNSUPPORTED:
        detail = "this system is not read yet"
    elif record.outcome is Outcome.RECENT:
        detail = record.error_detail or "read recently"
    else:
        detail = _reason(record)
    return f"[{position}/{total}] {label}: {record.outcome.value}, {detail}"


def _postings_line(postings: dict[str, int | None]) -> str:
    computed = [f"{count} {name}" for name, count in postings.items() if count is not None]
    missing = [name for name, count in postings.items() if count is None]
    if not missing:
        return ", ".join(computed)
    return "; ".join(
        [*([", ".join(computed)] if computed else []), f"{NOT_COMPUTED}: {', '.join(missing)}"]
    )


def _decisions_line(data: dict[str, Any]) -> str:
    decisions = data["decisions"]
    if not decisions["computed"]:
        return f"Decisions: {NOT_COMPUTED} ({decisions['skipped_because']})"
    waiting = sum(decisions["not_decided"].values())
    causes = ", ".join(
        f"{_cause(cause)} {count}" for cause, count in decisions["not_decided"].items() if count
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


def _revealed_line(data: dict[str, Any]) -> str:
    found = data["revealed"]
    if not found["computed"]:
        return f"Revealed: not read ({found['skipped_because']})"
    boards, postings = found["boards"], found["postings"]
    unchanged = found["boards_not_modified"]
    return (
        f"Revealed: {boards['listed']} boards, {boards['checked']} checked"
        + (f" ({unchanged} unchanged)" if unchanged else "")
        + f", {boards['recent']} recently read, {boards['failed']} failed, "
        f"{boards['skipped']} skipped, {found['boards_gone']} gone, "
        f"{found['boards_over_limit']} over the limit; postings: {_postings_line(postings)}"
    ).replace("not_stored", "not stored")


def _miss_rate_line(data: dict[str, Any]) -> str:
    found = data["miss_rate"]
    if not found["computed"]:
        return f"Missed:   {NOT_COMPUTED} ({_miss_rate_reason(found)})"
    return (
        f"Missed:   {_miss_rate_words(data)}; found by the feeds {found['found_by_feeds']}, by the "
        f"public list {found['found_by_list']}, by both {found['found_by_both']}; "
        f"{found['entries']['outside_in_scope']} more on systems not read"
    )


def _prep_line(data: dict[str, Any]) -> str:
    prep = data["prep"]
    if not prep["computed"]:
        return f"Prep:     {NOT_COMPUTED} ({prep['skipped_because']})"
    return (
        f"Prep:     {prep['requests']} shortlisted, {prep['already_made']} with a packet already, "
        f"{prep['made']} made, not made: {_counts(prep['not_made'])}, waiting: "
        f"{_counts(prep['waiting'])}; {_cost_line(prep['spending'])}"
    )


def _applying_line(data: dict[str, Any]) -> str:
    applying = data["applying"]
    if not applying["computed"]:
        return f"Applying: {NOT_COMPUTED} ({applying['skipped_because']})"
    return (
        f"Applying: {applying['requests']} asked for, {applying['already_made']} answered already, "
        f"{applying['made']} made, not made: {_counts(applying['not_made'])}, waiting: "
        f"{_counts(applying['waiting'])}; {_cost_line(applying['spending'])}; none submitted"
    )


def _rating_line(data: dict[str, Any]) -> str:
    rating = data["rating"]
    if not rating["computed"]:
        return f"Rating:   {NOT_COMPUTED} ({rating['skipped_because']})"
    return (
        f"Rating:   {rating['matches_to_rate']} matches to rate, {rating['rated']} rated, "
        f"not rated: {_counts(rating['not_rated'])}, waiting: {_counts(rating['waiting'])}; "
        f"{_cost_line(rating['spending'])}"
    )


def _cost_line(spending: dict[str, Any]) -> str:
    stopped = spending["stopped"]
    return (
        f"{spending['calls']} calls, ${spending['cost_usd']} of a ${spending['run_cap_usd']} cap"
        + (f"; calls stopped: {_cause(stopped)}" if stopped else "")
    )


def _spending_line(data: dict[str, Any]) -> str | None:
    spending = data["spending"]
    if spending is None:
        return None
    window = spending["window_31_days"]
    stopped = spending["stopped"]
    return (
        f"Spending: {spending['calls']} calls, ${spending['cost_usd']} of a "
        f"${spending['run_cap_usd']} cap; last 31 days ${window['total_usd']} of "
        f"${window['budget_usd']} (matching ${window['matching_usd']} of "
        f"${window['share_usd']}, ${window['kept_for_new_usd']} of it kept for new postings)"
        + (f"; calls stopped: {_cause(stopped)}" if stopped else "")
    )


def to_text(
    report: RunReport,
    *,
    show_names: bool = False,
    decisions: DecisionSummary | None = None,
    prep: PrepSummary | None = None,
    drafts: DraftSummary | None = None,
    ratings: RatingSummary | None = None,
    miss_rate: MissRateSummary | None = None,
) -> str:
    """Return the totals as plain text, for the terminal."""
    data = to_dict(
        report,
        show_names=show_names,
        decisions=decisions,
        prep=prep,
        drafts=drafts,
        ratings=ratings,
        miss_rate=miss_rate,
    )
    boards = data["boards"]
    companies = data["companies"]
    postings = data["postings"]
    unchanged = data["boards_not_modified"]
    lines = [
        f"{_heading(report)}: {report.status} ({_when(report)})",
        f"Boards:   {boards['listed']} listed, {boards['checked']} checked"
        + (f" ({unchanged} unchanged)" if unchanged else "")
        + f", {boards['recent']} recently read, {boards['failed']} failed, "
        f"{boards['skipped']} skipped, {boards['not_covered']} not covered",
        f"Companies: {companies['listed']} listed, {companies['covered']} covered, "
        f"{companies['partial']} partly covered, {companies['not_read']} not read, "
        f"{companies['not_covered']} not covered",
        "Postings: " + _postings_line(postings),
        f"Requests: {report.requests_sent} sent of at most {report.request_cap}",
        _revealed_line(data),
        _miss_rate_line(data),
        _prep_line(data),
        _applying_line(data),
        _decisions_line(data),
        _rating_line(data),
    ]
    spending = _spending_line(data)
    if spending is not None:
        lines.append(spending)
    for item in [*data["errors"], *data["revealed"].get("errors", ())]:
        lines.append(f"Error:    {item['board']}: {item['reason']}")
    for item in [*data["warnings"], *data["revealed"].get("warnings", ())]:
        lines.append(f"Warning:  {item['board']}: {item['warning']}")
    return "\n".join(lines) + "\n"
