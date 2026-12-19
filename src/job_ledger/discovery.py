"""One discovery run: read every listed board, sync what was read, record what happened.

Every board ends the run with exactly one outcome, and one board's failure
never stops the others. Log lines name a board by its position in the list,
never by company or token, because the real list is private.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from job_ledger.boards import ADAPTERS, Adapter, JsonClient
from job_ledger.models import BoardConfig, BoardRecord, ErrorKind, FetchError, Outcome, Posting
from job_ledger.store import Store
from job_ledger.sync import plan_sync

log = logging.getLogger(__name__)

# After this many boards in a row fail on one host for a reason that belongs
# to the host, the rest of that host's boards are skipped for the run.
PAUSE_AFTER = 3

_HOST_KINDS = frozenset(
    {ErrorKind.NETWORK, ErrorKind.TIMEOUT, ErrorKind.RATE_LIMITED, ErrorKind.BLOCKED}
)
_SKIP_KINDS = frozenset({ErrorKind.REQUEST_CAP, ErrorKind.HOST_PAUSED})


class CountingClient(JsonClient, Protocol):
    """An HTTP client that also reports how many requests it has sent."""

    @property
    def requests_sent(self) -> int: ...


@dataclass(frozen=True)
class RunReport:
    """The result of one run. Totals are computed from the per-board records."""

    started_at: datetime
    finished_at: datetime
    dry_run: bool
    triggered_by: str
    code_version: str
    request_cap: int
    requests_sent: int
    records: tuple[BoardRecord, ...]
    run_id: int | None = None

    def _count(self, *outcomes: Outcome) -> int:
        return sum(record.outcome in outcomes for record in self.records)

    @property
    def boards_listed(self) -> int:
        return len(self.records)

    @property
    def boards_checked(self) -> int:
        return self._count(Outcome.OK, Outcome.OK_EMPTY)

    @property
    def boards_failed(self) -> int:
        return self._count(Outcome.NOT_FOUND, Outcome.ERROR)

    @property
    def boards_skipped(self) -> int:
        return self._count(Outcome.SKIPPED)

    @property
    def boards_not_covered(self) -> int:
        return self._count(Outcome.UNSUPPORTED)

    def total(self, field: str) -> int | None:
        """Sum a posting count over the boards that have it, or None if none has."""
        known = [value for record in self.records if (value := getattr(record, field)) is not None]
        return sum(known) if known else None

    @property
    def unread_share(self) -> float:
        """The share of boards on supported systems that were not read."""
        readable = self.boards_listed - self.boards_not_covered
        return (self.boards_failed + self.boards_skipped) / readable if readable else 1.0

    @property
    def status(self) -> str:
        if self.boards_checked == 0:
            return "failed"
        if self.boards_failed or self.boards_skipped:
            return "complete_with_errors"
        return "complete"

    def succeeded(self, max_unread_share: float) -> bool:
        """False when no board was read or too many boards could not be read."""
        return self.boards_checked > 0 and self.unread_share <= max_unread_share


def run_discovery(
    boards: Sequence[BoardConfig],
    *,
    client: CountingClient,
    store: Store | None,
    now: Callable[[], datetime],
    triggered_by: str,
    code_version: str,
    request_cap: int,
    adapters: Mapping[str, Adapter] = ADAPTERS,
    on_record: Callable[[BoardRecord], None] | None = None,
) -> RunReport:
    """Read every board once. ``store=None`` is a dry run: nothing is written."""
    started_at = now()
    run_id = None
    if store is not None:
        run_id = store.start_run(
            started_at=started_at,
            triggered_by=triggered_by,
            code_version=code_version,
            boards_listed=len(boards),
        )
    records: list[BoardRecord] = []
    failures_in_a_row: Counter[str] = Counter()
    paused: set[str] = set()

    try:
        for board in boards:
            adapter = adapters.get(board.ats)
            host = adapter.api_host(board) if adapter else ""
            if adapter is None:
                record = BoardRecord(board, Outcome.UNSUPPORTED, now())
                _save(store, run_id, board, host, record)
            elif host in paused:
                record = BoardRecord(
                    board,
                    Outcome.SKIPPED,
                    now(),
                    error_kind=ErrorKind.HOST_PAUSED,
                    error_detail=f"not requested: {PAUSE_AFTER} boards in a row failed on this host",
                )
                _save(store, run_id, board, host, record)
            else:
                record = _read_board(board, adapter, host, client, store, run_id, now)
                if record.error_kind in _SKIP_KINDS:
                    pass
                elif _is_host_failure(record):
                    failures_in_a_row[host] += 1
                    if failures_in_a_row[host] >= PAUSE_AFTER:
                        paused.add(host)
                        log.warning(
                            "%s boards in a row failed on one host; skipping the rest of it",
                            PAUSE_AFTER,
                        )
                else:
                    failures_in_a_row[host] = 0
            records.append(record)
            if on_record is not None:
                try:
                    on_record(record)
                except Exception:
                    # Progress output is a courtesy; the run itself goes on.
                    log.warning("progress output failed; the run continues without it")
                    on_record = None
    except BaseException:
        # Most likely the database failed. Record how the run ended if it can.
        if store is not None and run_id is not None:
            _mark_failed(store, run_id, now(), client.requests_sent)
        raise

    report = RunReport(
        started_at=started_at,
        finished_at=now(),
        dry_run=store is None,
        triggered_by=triggered_by,
        code_version=code_version,
        request_cap=request_cap,
        requests_sent=client.requests_sent,
        records=tuple(records),
        run_id=run_id,
    )
    if store is not None and run_id is not None:
        store.finish_run(
            run_id,
            finished_at=report.finished_at,
            status=report.status,
            requests_sent=report.requests_sent,
        )
    return report


def _mark_failed(store: Store, run_id: int, finished_at: datetime, requests_sent: int) -> None:
    """Mark a run that stopped early as failed, if the store still answers."""
    try:
        store.finish_run(
            run_id, finished_at=finished_at, status="failed", requests_sent=requests_sent
        )
    except Exception:
        # With the connection gone, the next run marks this one failed.
        log.debug("could not mark the run as failed", exc_info=True)


def _is_host_failure(record: BoardRecord) -> bool:
    if record.error_kind in _HOST_KINDS:
        return True
    return record.error_kind is ErrorKind.HTTP_ERROR and (record.http_status or 0) >= 500


def _save(
    store: Store | None, run_id: int | None, board: BoardConfig, host: str, record: BoardRecord
) -> None:
    """Record a board that was not read."""
    if store is not None and run_id is not None:
        state = store.ensure_board(board, host)
        store.record_fetch(run_id, state.board_id, record)


def _read_board(
    board: BoardConfig,
    adapter: Adapter,
    host: str,
    client: CountingClient,
    store: Store | None,
    run_id: int | None,
    now: Callable[[], datetime],
) -> BoardRecord:
    """Read one board and, unless this is a dry run, sync and record it."""
    sent_before = client.requests_sent
    try:
        result = adapter.fetch(client, board)
    except FetchError as error:
        if error.kind is ErrorKind.NOT_FOUND:
            outcome = Outcome.NOT_FOUND
        elif error.kind in _SKIP_KINDS:
            outcome = Outcome.SKIPPED
        else:
            outcome = Outcome.ERROR
        record = BoardRecord(
            board,
            outcome,
            now(),
            requests_sent=client.requests_sent - sent_before,
            error_kind=error.kind,
            error_detail=error.detail,
            http_status=error.http_status,
        )
        _save(store, run_id, board, host, record)
        return record
    except Exception as error:
        # A fault in reading one board must not stop the others. Only the
        # error's type is kept: its message could hold an address.
        log.debug("unexpected error while reading %s", board.ref, exc_info=True)
        record = BoardRecord(
            board,
            Outcome.ERROR,
            now(),
            requests_sent=client.requests_sent - sent_before,
            error_kind=ErrorKind.INTERNAL,
            error_detail=f"unexpected {type(error).__name__} while reading the board",
        )
        _save(store, run_id, board, host, record)
        return record

    postings, duplicates = _without_duplicates(result.postings)
    warnings = [f"{duplicates} duplicate posting IDs in the feed"] if duplicates else []
    fetched_at = now()
    requests_sent = client.requests_sent - sent_before
    outcome = Outcome.OK if postings else Outcome.OK_EMPTY
    if store is None or run_id is None:
        return BoardRecord(
            board,
            outcome,
            fetched_at,
            requests_sent=requests_sent,
            postings_seen=len(postings),
            warnings=tuple(warnings),
            vendor_company_name=result.company_name,
        )

    state = store.ensure_board(board, host)
    plan = plan_sync(store.load_postings(state.board_id), postings, first_read=state.first_read)
    if plan.mass_closure:
        warnings.append(
            f"{len(plan.closed)} of {plan.open_before} open postings are no longer listed"
        )
    if plan.mass_change:
        # Real when a company rewrites a shared paragraph; otherwise a sign
        # that the vendor changed its response in a way the checks missed.
        warnings.append(f"{len(plan.changed)} of {plan.open_before} open postings changed at once")
    record = BoardRecord(
        board,
        outcome,
        fetched_at,
        requests_sent=requests_sent,
        first_read=state.first_read,
        postings_seen=plan.seen,
        postings_new=plan.new_count,
        postings_backlog=plan.backlog_count,
        postings_changed=len(plan.changed),
        postings_closed=len(plan.closed),
        postings_reopened=len(plan.reopened),
        warnings=tuple(warnings),
        vendor_company_name=result.company_name,
    )
    store.record_fetch(run_id, state.board_id, record, plan)
    return record


def _without_duplicates(postings: Sequence[Posting]) -> tuple[list[Posting], int]:
    """Keep the first posting for each ID and count the repeats."""
    kept: dict[str, Posting] = {}
    for posting in postings:
        kept.setdefault(posting.posting_id, posting)
    return list(kept.values()), len(postings) - len(kept)
