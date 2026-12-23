"""The coverage report of one run, as JSON, Markdown and plain text.

The report holds counts and reasons only: no posting titles or text. Company
names and board tokens appear only when ``show_names`` is set, because the
real company list is private and reports reach logs. Decisions and the
spending receipt (SPEC.md 6.5) are counts and amounts too: never a decision's
reason, a posting ID, the profile or the preferences. So are the prep packets
(6.4): never a claim, a quote, a source's address or a suggestion. So are the
applications (6.6): never a question, an answer or a resume line. So are the
miss rate (6.2) and the rough scores (2.8): never an entry of the public list,
nor the name of a board that the list revealed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from job_ledger.discovery.results import COVERAGE_STATES, RunReport
from job_ledger.models import Outcome, public_system
from job_ledger.report.boards import (
    BOARD_LABELS,
    POSTING_FIELDS,
    UNREAD,
    board_label,
    failure_reason,
    outcome_words,
    postings_line,
    revealed_data,
    revealed_line,
    revealed_markdown,
)
from job_ledger.report.claude_steps import (
    applying_data,
    applying_line,
    applying_markdown,
    prep_data,
    prep_line,
    prep_markdown,
    rating_data,
    rating_line,
    rating_markdown,
    rough_data,
    rough_line,
    rough_markdown,
)
from job_ledger.report.decisions import (
    decisions_data,
    decisions_line,
    decisions_markdown,
    spending_data,
    spending_line,
    spending_markdown,
)
from job_ledger.report.miss_rate import miss_rate_data, miss_rate_line, miss_rate_markdown
from job_ledger.report.wording import label_words, shown_count, table_cell

if TYPE_CHECKING:
    from job_ledger.applying.drafts import DraftSummary
    from job_ledger.matching.decide import DecisionSummary
    from job_ledger.matching.rating import RatingSummary
    from job_ledger.matching.rough import RoughSummary
    from job_ledger.prep.prep import PrepSummary
    from job_ledger.public_list.second_source import MissRateSummary

REPORT_VERSION = 10


def to_dict(
    report: RunReport,
    *,
    show_names: bool = False,
    decisions: DecisionSummary | None = None,
    prep: PrepSummary | None = None,
    drafts: DraftSummary | None = None,
    ratings: RatingSummary | None = None,
    roughs: RoughSummary | None = None,
    miss_rate: MissRateSummary | None = None,
) -> dict[str, Any]:
    """Return the report as plain data, ready to be written as JSON.

    Without ``decisions``, ``prep``, ``drafts``, ``ratings``, ``roughs`` or
    ``miss_rate``, those are reported as not computed.
    """
    rows = []
    for record in report.records:
        row: dict[str, Any] = {
            "board": board_label(record, show_names),
            "ats": record.board.ats if show_names else public_system(record.board.ats),
            "outcome": record.outcome.value,
            "requests": record.requests_sent,
            "first_read": record.first_read,
            "postings": {name: getattr(record, field) for name, field in POSTING_FIELDS},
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
        "postings": {name: report.total(field) for name, field in POSTING_FIELDS},
        "errors": [
            {"board": board_label(record, show_names), "reason": failure_reason(record)}
            for record in report.records
            if record.outcome in UNREAD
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
        "revealed": revealed_data(report, show_names),
        "miss_rate": miss_rate_data(report, miss_rate),
        "prep": prep_data(report, prep),
        "applying": applying_data(report, drafts),
        "rating": rating_data(report, ratings),
        "rough": rough_data(report, roughs),
        "decisions": decisions_data(report, decisions),
        "spending": spending_data(decisions),
    }
    if show_names:
        data["company_results"] = [
            {"company": company, "coverage": state} for company, state in coverage.items()
        ]
    return data


_COMPANY_LABELS = {
    "partial": "Partly covered",
    "not_read": "Not read",
    "not_covered": "Not covered",
}


def _heading(report: RunReport) -> str:
    return "Discovery dry run" if report.dry_run else "Discovery run"


def _when(report: RunReport) -> str:
    seconds = round((report.finished_at - report.started_at).total_seconds())
    return f"{report.started_at:%Y-%m-%d %H:%M} UTC, {seconds} s"


def to_markdown(
    report: RunReport,
    *,
    show_names: bool = False,
    decisions: DecisionSummary | None = None,
    prep: PrepSummary | None = None,
    drafts: DraftSummary | None = None,
    ratings: RatingSummary | None = None,
    roughs: RoughSummary | None = None,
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
        roughs=roughs,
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
        *(
            f"| {label_words(name, BOARD_LABELS)} | {count} |"
            for name, count in data["boards"].items()
        ),
        "",
        f"Of the boards checked, {data['boards_not_modified']} had not changed since their "
        "last read (HTTP 304).",
        "",
        "| Companies | Count |",
        "| --- | ---: |",
        *(
            f"| {label_words(name, _COMPANY_LABELS)} | {count} |"
            for name, count in data["companies"].items()
        ),
        "",
        "| Postings | Count |",
        "| --- | ---: |",
        *(
            f"| {name.capitalize()} | {shown_count(count)} |"
            for name, count in data["postings"].items()
        ),
        "",
    ]
    if report.dry_run:
        lines += [
            "A dry run writes nothing and has no stored state, so only boards and postings seen are computed.",
            "",
        ]
    lines += revealed_markdown(data)
    lines += miss_rate_markdown(data)
    lines += prep_markdown(data)
    lines += applying_markdown(data)
    lines += decisions_markdown(data)
    lines += rating_markdown(data)
    lines += rough_markdown(data)
    lines += spending_markdown(data)
    for title, items in (
        ("Errors", [f"{item['board']}: {item['reason']}" for item in data["errors"]]),
        ("Not covered", list(data["not_covered"])),
        ("Warnings", [f"{item['board']}: {item['warning']}" for item in data["warnings"]]),
    ):
        if items:
            lines += [f"### {title}", "", *(f"- {table_cell(item)}" for item in items), ""]
    lines += [
        "### Boards",
        "",
        "| Board | Outcome | Seen | New | Backlog | Changed | Closed | Reopened | Requests |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for record in report.records:
        counts = " | ".join(
            "" if getattr(record, field) is None else str(getattr(record, field))
            for _, field in POSTING_FIELDS
        )
        lines.append(
            f"| {table_cell(board_label(record, show_names))} | {outcome_words(record)} | {counts} "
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
                f"| {table_cell(item['company'])} | {label_words(item['coverage'], _COMPANY_LABELS).lower()} |"
                for item in data["company_results"]
            ),
        ]
    return "\n".join(lines) + "\n"


def to_text(
    report: RunReport,
    *,
    show_names: bool = False,
    decisions: DecisionSummary | None = None,
    prep: PrepSummary | None = None,
    drafts: DraftSummary | None = None,
    ratings: RatingSummary | None = None,
    roughs: RoughSummary | None = None,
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
        roughs=roughs,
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
        "Postings: " + postings_line(postings),
        f"Requests: {report.requests_sent} sent of at most {report.request_cap}",
        revealed_line(data),
        miss_rate_line(data),
        prep_line(data),
        applying_line(data),
        decisions_line(data),
        rating_line(data),
        rough_line(data),
    ]
    spending = spending_line(data)
    if spending is not None:
        lines.append(spending)
    for item in [*data["errors"], *data["revealed"].get("errors", ())]:
        lines.append(f"Error:    {item['board']}: {item['reason']}")
    for item in [*data["warnings"], *data["revealed"].get("warnings", ())]:
        lines.append(f"Warning:  {item['board']}: {item['warning']}")
    return "\n".join(lines) + "\n"
