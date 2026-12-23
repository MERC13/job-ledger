"""One discovery run: read every listed board, sync what was read, record what happened.

Every board ends the run with exactly one outcome, and one board's failure
never stops the others. Log lines name a board by its position in the list,
never by company or token, because the real list is private.

Before a board is requested, three things are checked (SPEC.md, section 2.1):
that no run requested it in the last 6 hours, that its host's robots.txt
allows it, and, after a complete read, whether the server can answer "not
changed" (HTTP 304) to the next read.
"""

from __future__ import annotations

import difflib
import logging
import math
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta

from job_ledger.boards import ADAPTERS, Adapter
from job_ledger.discovery.results import RevealedReport, RunReport
from job_ledger.discovery.state import BoardState, CountingClient, Store, Sweep
from job_ledger.discovery.sync import plan_sync, plan_unchanged
from job_ledger.models import BoardConfig, BoardRecord, ErrorKind, FetchError, Outcome, Posting
from job_ledger.web.host_rules import HostRules, host_rules
from job_ledger.web.http import DEFAULT_USER_AGENT
from job_ledger.web.robots import product_token

log = logging.getLogger(__name__)

# After this many boards in a row fail on one host for a reason that belongs
# to the host, the rest of that host's boards are skipped for the run.
PAUSE_AFTER = 3

# A run with a database never requests a board that any stored run requested
# less than this long ago. Dry runs store nothing, so they are not held back.
READ_FLOOR = timedelta(hours=6)

ROBOTS_AGENT = product_token(DEFAULT_USER_AGENT)

_HOST_KINDS = frozenset(
    {ErrorKind.NETWORK, ErrorKind.TIMEOUT, ErrorKind.RATE_LIMITED, ErrorKind.BLOCKED}
)
_SKIP_KINDS = frozenset(
    {ErrorKind.REQUEST_CAP, ErrorKind.HOST_PAUSED, ErrorKind.ROBOTS, ErrorKind.TOO_SOON}
)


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
    read_floor: timedelta = READ_FLOOR,
    robots_agent: str = ROBOTS_AGENT,
    before_finish: Callable[[int], None] | None = None,
    sweep: Sweep | None = None,
) -> RunReport:
    """Read every board once. ``store=None`` is a dry run: nothing is written.

    The boards of ``sweep`` are read after the listed ones, under the same
    rules, and only their wanted postings are stored.

    ``before_finish`` is called with the run's ID after the last board, while
    the run still holds its lock (``discover --decide``). If it fails, the
    run is marked failed, as for any other failure.
    """
    started_at = now()
    run_id = None
    if store is not None:
        run_id = store.start_run(
            started_at=started_at,
            triggered_by=triggered_by,
            code_version=code_version,
            boards_listed=len(boards),
            boards_revealed=len(sweep.boards) if sweep is not None else 0,
        )
    records: list[BoardRecord] = []
    revealed: list[BoardRecord] = []
    failures_in_a_row: Counter[str] = Counter()
    paused: set[str] = set()
    hosts: dict[str, HostRules] = {}

    try:
        for board in [*boards, *(sweep.boards if sweep is not None else ())]:
            adapter = adapters.get(board.ats)
            host = adapter.api_host(board) if adapter else ""
            state = store.ensure_board(board, host) if store is not None else None
            if adapter is None:
                hint = _misspelt(board.ats, adapters)
                record = BoardRecord(
                    board,
                    Outcome.UNSUPPORTED,
                    now(),
                    warnings=(
                        (f"the system name looks like a misspelling of {hint}, which is read",)
                        if hint
                        else ()
                    ),
                )
                _save(store, run_id, state, record)
            elif (recent := _too_soon(board, state, now(), read_floor)) is not None:
                record = recent
                _save(store, run_id, state, record)
            elif host in paused:
                record = BoardRecord(
                    board,
                    Outcome.SKIPPED,
                    now(),
                    error_kind=ErrorKind.HOST_PAUSED,
                    error_detail=f"not requested: {PAUSE_AFTER} boards in a row failed on this host",
                )
                _save(store, run_id, state, record)
            elif (
                refused := _refused(board, adapter, host, client, hosts, robots_agent, now)
            ) is not None:
                record = refused
                _save(store, run_id, state, record)
            else:
                wanted = sweep.wanted if sweep is not None and board.revealed else None
                record = _read_board(board, adapter, client, store, run_id, state, now, wanted)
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
            (revealed if board.revealed else records).append(record)
            if on_record is not None:
                try:
                    on_record(record)
                except Exception:
                    # Progress output is a courtesy; the run itself goes on.
                    log.warning("progress output failed; the run continues without it")
                    on_record = None
        if before_finish is not None and store is not None and run_id is not None:
            before_finish(run_id)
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
        revealed=RevealedReport(tuple(revealed), sweep.gone, sweep.over_limit)
        if sweep is not None
        else None,
    )
    if store is not None and run_id is not None:
        store.finish_run(
            run_id,
            finished_at=report.finished_at,
            status=report.status,
            requests_sent=report.requests_sent,
        )
    return report


def _misspelt(ats: str, adapters: Mapping[str, Adapter]) -> str | None:
    """The system that is read which ``ats`` looks like a misspelling of, if any.

    Any other system is reported as not covered, so a misspelt name would
    quietly go unread. A name with a deliberate suffix, such as
    ``greenhouse-eu``, is not a misspelling.
    """
    if any(ats.startswith(f"{name}{sep}") for name in adapters for sep in "-_."):
        return None
    close = difflib.get_close_matches(ats, list(adapters), n=1, cutoff=0.8)
    return close[0] if close else None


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
    store: Store | None, run_id: int | None, state: BoardState | None, record: BoardRecord
) -> None:
    """Record a board that was not read."""
    if store is not None and run_id is not None and state is not None:
        store.record_fetch(run_id, state.board_id, record)


def _too_soon(
    board: BoardConfig, state: BoardState | None, at: datetime, read_floor: timedelta
) -> BoardRecord | None:
    """The record of a board that a run requested less than ``read_floor`` ago.

    If that request ended in a complete read, the read stands and the board
    is ``recent``, which counts as read. Otherwise there is no read to stand
    in, so the board is skipped and counts as not read.
    """
    if state is None or state.last_request_at is None or read_floor <= timedelta(0):
        return None
    age = at - state.last_request_at
    if age >= read_floor:
        return None
    # Rounded down, so that 5 hours 57 minutes never reads as "6.0 hours".
    hours = math.floor(max(age.total_seconds(), 0) / 360) / 10
    rule = f"a board is requested at most once every {read_floor.total_seconds() / 3600:g} hours"
    if state.last_request_read:
        return BoardRecord(
            board,
            Outcome.RECENT,
            at,
            error_detail=f"read {hours:.1f} hours ago, and that read stands; {rule}",
        )
    return BoardRecord(
        board,
        Outcome.SKIPPED,
        at,
        error_kind=ErrorKind.TOO_SOON,
        error_detail=(
            f"not requested: its last request, {hours:.1f} hours ago, did not end in a "
            f"complete read, and {rule}"
        ),
    )


def _refused(
    board: BoardConfig,
    adapter: Adapter,
    host: str,
    client: CountingClient,
    hosts: dict[str, HostRules],
    robots_agent: str,
    now: Callable[[], datetime],
) -> BoardRecord | None:
    """A ``skipped`` record when the host's robots.txt keeps this board from being read."""
    rules = hosts.get(host)
    if rules is None:
        rules = host_rules(host, client, robots_agent)
        if rules.refusal is None or rules.refusal.kind is ErrorKind.ROBOTS:
            # A cap that stopped the robots.txt request is not the host's
            # answer, so it is asked again for the next board.
            hosts[host] = rules
    if rules.refusal is not None:
        return BoardRecord(
            board,
            Outcome.SKIPPED,
            now(),
            error_kind=rules.refusal.kind,
            error_detail=rules.refusal.detail,
            http_status=rules.refusal.http_status,
        )
    assert rules.policy is not None
    if rules.policy.allows(adapter.board_path(board)):
        return None
    return BoardRecord(
        board,
        Outcome.SKIPPED,
        now(),
        error_kind=ErrorKind.ROBOTS,
        error_detail="not requested: the host's robots.txt disallows this board's address",
    )


def _read_board(
    board: BoardConfig,
    adapter: Adapter,
    client: CountingClient,
    store: Store | None,
    run_id: int | None,
    state: BoardState | None,
    now: Callable[[], datetime],
    wanted: Callable[[Posting], bool] | None = None,
) -> BoardRecord:
    """Read one board and, unless this is a dry run, sync and record it.

    With ``wanted``, a posting that is neither wanted nor stored already is
    counted and not stored. One that is stored is followed to its end, so its
    changes and its closing are never missed.
    """
    sent_before = client.requests_sent
    # Only a stored complete read can be confirmed unchanged.
    validator = state.validator if state is not None and not state.first_read else None
    try:
        result = adapter.fetch(client, board, validator)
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
        _save(store, run_id, state, record)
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
        _save(store, run_id, state, record)
        return record

    fetched_at = now()
    requests_sent = client.requests_sent - sent_before
    if result.not_modified and (store is None or run_id is None or state is None):
        # Only a stored read can be confirmed unchanged; an adapter fault.
        return BoardRecord(
            board,
            Outcome.ERROR,
            fetched_at,
            requests_sent=requests_sent,
            error_kind=ErrorKind.INTERNAL,
            error_detail="the read reported no change, but there was no stored read to compare",
        )
    if result.not_modified:
        assert store is not None and run_id is not None and state is not None
        plan = plan_unchanged(store.load_postings(state.board_id))
        record = BoardRecord(
            board,
            # An unchanged board with nothing stored may hold what is not wanted.
            Outcome.OK if plan.unchanged or wanted is not None else Outcome.OK_EMPTY,
            fetched_at,
            requests_sent=requests_sent,
            first_read=False,
            postings_seen=plan.seen,
            postings_new=0,
            postings_backlog=0,
            postings_changed=0,
            postings_closed=0,
            postings_reopened=0,
            not_modified=True,
        )
        store.record_fetch(run_id, state.board_id, record, plan, result.validator)
        return record

    postings, duplicates = _without_duplicates(result.postings)
    warnings = [f"{duplicates} duplicate posting IDs in the feed"] if duplicates else []
    outcome = Outcome.OK if postings else Outcome.OK_EMPTY
    if store is None or run_id is None or state is None:
        return BoardRecord(
            board,
            outcome,
            fetched_at,
            requests_sent=requests_sent,
            postings_seen=len(postings),
            warnings=tuple(warnings),
            vendor_company_name=result.company_name,
        )

    stored = store.load_postings(state.board_id)
    not_stored = None
    if wanted is not None:
        kept = [item for item in postings if item.posting_id in stored or wanted(item)]
        not_stored = len(postings) - len(kept)
        postings = kept
    plan = plan_sync(stored, postings, first_read=state.first_read)
    if (
        not adapter.proves_complete
        and (plan.empties_board or plan.mass_closure)
        and not state.last_read_held
    ):
        # Nothing shows this read is whole, and losing most of a board at
        # once is also what a faulty response looks like. The next read
        # confirms it or corrects it (SPEC.md, A46).
        record = BoardRecord(
            board,
            Outcome.ERROR,
            fetched_at,
            requests_sent=requests_sent,
            error_kind=ErrorKind.UNCONFIRMED,
            warnings=tuple(warnings),
            error_detail=(
                f"not applied: this read would close {len(plan.closed)} of "
                f"{plan.open_before} open postings, and this system's feed cannot show "
                "that a read is complete; the next read confirms or corrects it"
            ),
        )
        _save(store, run_id, state, record)
        return record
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
        postings_not_stored=not_stored,
        warnings=tuple(warnings),
        vendor_company_name=result.company_name,
    )
    store.record_fetch(run_id, state.board_id, record, plan, result.validator)
    return record


def _without_duplicates(postings: Sequence[Posting]) -> tuple[list[Posting], int]:
    """Keep the first posting for each ID and count the repeats."""
    kept: dict[str, Posting] = {}
    for posting in postings:
        kept.setdefault(posting.posting_id, posting)
    return list(kept.values()), len(postings) - len(kept)
