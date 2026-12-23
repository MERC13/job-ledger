"""The report's boards: the label and line of each, and those the public list revealed."""

from __future__ import annotations

from typing import Any

from job_ledger.discovery.results import RunReport
from job_ledger.models import BoardRecord, Outcome
from job_ledger.report.wording import NOT_COMPUTED, label_words, table_cell

POSTING_FIELDS = (
    ("seen", "postings_seen"),
    ("new", "postings_new"),
    ("backlog", "postings_backlog"),
    ("changed", "postings_changed"),
    ("closed", "postings_closed"),
    ("reopened", "postings_reopened"),
)
UNREAD = (Outcome.NOT_FOUND, Outcome.ERROR, Outcome.SKIPPED)


def board_label(record: BoardRecord, show_names: bool) -> str:
    """Name a board: by its place in the list, or in full when names may be shown."""
    board = record.board
    if not show_names:
        return board.ref
    return f"{board.company} ({board.source}:{board.token})"


def failure_reason(record: BoardRecord) -> str:
    kind = record.error_kind.value if record.error_kind else record.outcome.value
    return f"{kind}: {record.error_detail}" if record.error_detail else kind


def revealed_data(report: RunReport, show_names: bool) -> dict[str, Any]:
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
            **{name: found.total(field) or 0 for name, field in POSTING_FIELDS},
            "not_stored": found.total("postings_not_stored") or 0,
        },
        "errors": [
            {"board": board_label(record, show_names), "reason": failure_reason(record)}
            for record in found.records
            if record.outcome in UNREAD
        ],
        "warnings": [
            {"board": board_label(record, show_names), "warning": warning}
            for record in found.records
            for warning in record.warnings
        ],
    }


BOARD_LABELS = {"recent": "Recently read", "not_covered": "Not covered"}


def outcome_words(record: BoardRecord) -> str:
    return f"{record.outcome.value} (unchanged)" if record.not_modified else record.outcome.value


def revealed_markdown(data: dict[str, Any]) -> list[str]:
    found = data["revealed"]
    lines = ["### Boards the public list revealed", ""]
    if not found["computed"]:
        return [*lines, f"Not read: {table_cell(found['skipped_because'])}.", ""]
    postings = found["postings"]
    lines += [
        "| Revealed boards | Count |",
        "| --- | ---: |",
        *(
            f"| {label_words(name, BOARD_LABELS) if name != 'listed' else 'To read'} | {count} |"
            for name, count in found["boards"].items()
        ),
        f"| Left alone: gone in the last 7 days | {found['boards_gone']} |",
        f"| Left alone: over the limit of one run | {found['boards_over_limit']} |",
        f"| Postings stored and followed | {postings['seen']} |",
        f"| Not stored: the free rules reject them | {postings['not_stored']} |",
        *(
            f"| {name.capitalize()} | {postings[name]} |"
            for name, _ in POSTING_FIELDS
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
            lines += [f"{title}:", "", *(f"- {table_cell(item)}" for item in items), ""]
    return lines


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
        detail = failure_reason(record)
    return f"[{position}/{total}] {label}: {record.outcome.value}, {detail}"


def postings_line(postings: dict[str, int | None]) -> str:
    computed = [f"{count} {name}" for name, count in postings.items() if count is not None]
    missing = [name for name, count in postings.items() if count is None]
    if not missing:
        return ", ".join(computed)
    return "; ".join(
        [*([", ".join(computed)] if computed else []), f"{NOT_COMPUTED}: {', '.join(missing)}"]
    )


def revealed_line(data: dict[str, Any]) -> str:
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
        f"{found['boards_over_limit']} over the limit; postings: {postings_line(postings)}"
    ).replace("not_stored", "not stored")
