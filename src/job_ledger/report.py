"""The coverage report of one run, as JSON, Markdown and plain text.

The report holds counts and reasons only: no posting titles or text. Company
names and board tokens appear only when ``show_names`` is set, because the
real company list is private and reports reach logs.
"""

from __future__ import annotations

from typing import Any

from job_ledger.discovery import RunReport
from job_ledger.models import BoardRecord, Outcome, public_system

NOT_COMPUTED = "not computed"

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


def to_dict(report: RunReport, *, show_names: bool = False) -> dict[str, Any]:
    """Return the report as plain data, ready to be written as JSON."""
    rows = []
    for record in report.records:
        row: dict[str, Any] = {
            "board": board_label(record, show_names),
            "ats": record.board.ats if show_names else public_system(record.board.ats),
            "outcome": record.outcome.value,
            "requests": record.requests_sent,
            "first_read": record.first_read,
            "postings": {name: getattr(record, field) for name, field in _POSTING_FIELDS},
            "error_kind": record.error_kind.value if record.error_kind else None,
            "error_detail": record.error_detail,
            "http_status": record.http_status,
            "warnings": list(record.warnings),
        }
        if show_names:
            row["vendor_company_name"] = record.vendor_company_name
        rows.append(row)
    return {
        "report_version": 1,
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
            "failed": report.boards_failed,
            "skipped": report.boards_skipped,
            "not_covered": report.boards_not_covered,
        },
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
    }


def _shown(value: int | None) -> str:
    return NOT_COMPUTED if value is None else str(value)


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _heading(report: RunReport) -> str:
    return "Discovery dry run" if report.dry_run else "Discovery run"


def _when(report: RunReport) -> str:
    seconds = round((report.finished_at - report.started_at).total_seconds())
    return f"{report.started_at:%Y-%m-%d %H:%M} UTC, {seconds} s"


def to_markdown(report: RunReport, *, show_names: bool = False) -> str:
    """Return the report as Markdown, for a GitHub Actions job summary."""
    data = to_dict(report, show_names=show_names)
    lines = [
        f"## {_heading(report)}",
        "",
        f"{_when(report)}. Status: **{report.status}**. "
        f"Requests sent: {report.requests_sent} of at most {report.request_cap}.",
        "",
        "| Boards | Count |",
        "| --- | ---: |",
        *(
            f"| {name.replace('_', ' ').capitalize()} | {count} |"
            for name, count in data["boards"].items()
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
            f"| {_cell(board_label(record, show_names))} | {record.outcome.value} | {counts} "
            f"| {record.requests_sent} |"
        )
    return "\n".join(lines) + "\n"


def board_line(record: BoardRecord, position: int, total: int, *, show_names: bool = False) -> str:
    """One progress line for a board, printed as the run goes."""
    label = board_label(record, show_names)
    if record.outcome in (Outcome.OK, Outcome.OK_EMPTY):
        detail = f"{record.postings_seen} postings"
        if record.postings_new is not None:
            detail += (
                f" ({record.postings_new} new, {record.postings_backlog} backlog, "
                f"{record.postings_changed} changed, {record.postings_closed} closed, "
                f"{record.postings_reopened} reopened)"
            )
        if show_names and record.vendor_company_name:
            detail += f", named {record.vendor_company_name!r} by the vendor"
    elif record.outcome is Outcome.UNSUPPORTED:
        detail = "this system is not read yet"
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


def to_text(report: RunReport, *, show_names: bool = False) -> str:
    """Return the totals as plain text, for the terminal."""
    data = to_dict(report, show_names=show_names)
    boards = data["boards"]
    postings = data["postings"]
    lines = [
        f"{_heading(report)}: {report.status} ({_when(report)})",
        f"Boards:   {boards['listed']} listed, {boards['checked']} checked, {boards['failed']} failed, "
        f"{boards['skipped']} skipped, {boards['not_covered']} not covered",
        "Postings: " + _postings_line(postings),
        f"Requests: {report.requests_sent} sent of at most {report.request_cap}",
    ]
    for item in data["errors"]:
        lines.append(f"Error:    {item['board']}: {item['reason']}")
    for item in data["warnings"]:
        lines.append(f"Warning:  {item['board']}: {item['warning']}")
    return "\n".join(lines) + "\n"
