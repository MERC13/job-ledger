"""Where a run's results are kept: PostgreSQL, in the ``job_ledger`` schema.

Each board's changes are written in one transaction with that board's fetch
record, so the counts in the report and the rows they describe always agree.
Statements take whole columns as arrays, so a board costs a handful of round
trips however many postings it has.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import psycopg
from psycopg import conninfo
from psycopg.types.json import Jsonb

from job_ledger.boards import Validator
from job_ledger.config import ConfigError
from job_ledger.models import BoardConfig, BoardRecord, Outcome, Posting
from job_ledger.sync import StoredPosting, SyncPlan

# An arbitrary constant: only one discovery run writes at a time.
RUN_LOCK_KEY = 4_107_220_002

_LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1"})


class DatabaseUrlError(ConfigError):
    """DATABASE_URL cannot be used. The message never repeats any part of it."""


class RunLockError(Exception):
    """The run lock could not be taken, or was lost while the run was writing."""


class RunInProgress(RunLockError):
    """Another discovery run is writing to this database."""


@dataclass(frozen=True)
class BoardState:
    board_id: int
    # True until the board has had one complete read.
    first_read: bool
    # What the latest complete read left for the next one to send back.
    validator: Validator | None = None
    # When a run last sent the board a request, whatever came of it.
    last_request_at: datetime | None = None
    # Whether that request ended in a complete read.
    last_request_read: bool = False
    # Whether the latest read, applied or held back, was held back as
    # unconfirmed (SPEC.md, A46).
    last_read_held: bool = False


class Store(Protocol):
    """What a discovery run needs from its storage."""

    def start_run(
        self, *, started_at: datetime, triggered_by: str, code_version: str, boards_listed: int
    ) -> int: ...

    def ensure_board(self, board: BoardConfig, api_host: str) -> BoardState: ...

    def load_postings(self, board_id: int) -> dict[str, StoredPosting]: ...

    def record_fetch(
        self,
        run_id: int,
        board_id: int,
        record: BoardRecord,
        plan: SyncPlan | None = None,
        validator: Validator | None = None,
    ) -> None:
        """Record one board's outcome. With ``plan`` (a complete read), apply it and keep ``validator``."""
        ...

    def finish_run(
        self, run_id: int, *, finished_at: datetime, status: str, requests_sent: int
    ) -> None: ...


def parse_database_url(database_url: str) -> dict[str, Any]:
    """Split a connection string into its settings, or fail without echoing it.

    The address holds a password, and the parser's own messages quote the
    part they could not read.
    """
    try:
        params = conninfo.conninfo_to_dict(database_url)
    except psycopg.Error:
        raise DatabaseUrlError("DATABASE_URL is not a valid PostgreSQL connection string") from None
    if "@" in str(params.get("host") or ""):
        # A password with an "@" that is not written as %40 ends up in the host.
        raise DatabaseUrlError(
            "DATABASE_URL has an '@' in its host: write any '@' in the password as %40"
        )
    # One port per host, comma-separated; an empty one means the default.
    ports = [part.strip() for part in str(params.get("port") or "").split(",")]
    if not all(port.isdigit() for port in ports if port):
        raise DatabaseUrlError(
            "DATABASE_URL has a port that is not a number: write any ':' or '/' in the "
            "password as %3A or %2F"
        )
    return params


def _is_local(hosts: str) -> bool:
    """True when every host in a list is this machine or a Unix socket."""
    return all(
        part.strip().lower() in _LOCAL_HOSTS or part.strip().startswith("/")
        for part in hosts.split(",")
    )


def connect(database_url: str) -> psycopg.Connection:
    """Open a connection that works through a connection pooler.

    Server-side prepared statements are off. A remote host must use TLS unless
    the address or PGSSLMODE says otherwise. The host may also come from
    PGHOST or PGHOSTADDR, which libpq reads; a service file's host is not seen.
    """
    params = parse_database_url(database_url)
    if "sslmode" not in params and not os.environ.get("PGSSLMODE"):
        host = str(params.get("host") or os.environ.get("PGHOST") or "")
        hostaddr = str(params.get("hostaddr") or os.environ.get("PGHOSTADDR") or "")
        if not (_is_local(host) and _is_local(hostaddr)):
            params["sslmode"] = "require"
    params.setdefault("connect_timeout", "15")
    params.setdefault("application_name", "job-ledger")
    return psycopg.connect(
        conninfo.make_conninfo(**params), autocommit=True, prepare_threshold=None
    )


# Posting columns sent as arrays, with their PostgreSQL element types.
_POSTING_COLUMNS: tuple[tuple[str, str], ...] = (
    ("posting_id", "text"),
    ("external_id", "text"),
    ("group_key", "text"),
    ("title", "text"),
    ("url", "text"),
    ("apply_url", "text"),
    ("location", "text"),
    ("locations", "text"),
    ("country", "text"),
    ("workplace_type", "text"),
    ("employment_type", "text"),
    ("department", "text"),
    ("team", "text"),
    ("compensation", "text"),
    ("description_text", "text"),
    ("is_listed", "boolean"),
    ("vendor_date", "timestamptz"),
    ("content_hash", "text"),
    ("meta_hash", "text"),
)
_NAMES = [name for name, _ in _POSTING_COLUMNS]
_UNNEST = (
    "unnest("
    + ", ".join(f"%({name})s::{pg_type}[]" for name, pg_type in _POSTING_COLUMNS)
    + ") as t("
    + ", ".join(_NAMES)
    + ")"
)


def _value(name: str) -> str:
    """How a column of the unnested rows is written into the table."""
    return "t.locations::jsonb" if name == "locations" else f"t.{name}"


_INSERT_POSTINGS = f"""
insert into job_ledger.postings (
    board_id, {", ".join(_NAMES)},
    status, first_seen_at, last_seen_at, first_seen_run_id, last_seen_run_id
)
select
    %(board_id)s::bigint, {", ".join(_value(name) for name in _NAMES)},
    'open', %(at)s::timestamptz, %(at)s::timestamptz, %(run_id)s::bigint, %(run_id)s::bigint
from {_UNNEST}
"""

_UPDATE_POSTINGS = f"""
update job_ledger.postings as p set
    {", ".join(f"{name} = {_value(name)}" for name in _NAMES if name not in ("posting_id", "external_id"))},
    status = 'open',
    closed_at = null,
    last_seen_at = %(at)s::timestamptz,
    last_seen_run_id = %(run_id)s::bigint
from {_UNNEST}
where p.posting_id = t.posting_id and p.board_id = %(board_id)s::bigint
"""

_TOUCH_POSTINGS = """
update job_ledger.postings set
    last_seen_at = %(at)s::timestamptz,
    last_seen_run_id = %(run_id)s::bigint
where board_id = %(board_id)s::bigint and posting_id = any(%(ids)s::text[])
"""

_CLOSE_POSTINGS = """
update job_ledger.postings set
    status = 'closed',
    closed_at = %(at)s::timestamptz
where board_id = %(board_id)s::bigint and posting_id = any(%(ids)s::text[]) and status = 'open'
"""

_INSERT_EVENTS = """
insert into job_ledger.posting_events (posting_id, run_id, event_type, occurred_at, detail)
select t.posting_id, %(run_id)s::bigint, t.event_type, %(at)s::timestamptz, t.detail::jsonb
from unnest(%(posting_id)s::text[], %(event_type)s::text[], %(detail)s::text[])
    as t(posting_id, event_type, detail)
"""

# The fetch is filed under the company the board belongs to now, so a board
# that moves to another company keeps its history under the old one.
_INSERT_FETCH = """
insert into job_ledger.board_fetches (
    run_id, board_id, company_id, fetched_at, outcome, error_kind, error_detail, http_status,
    first_read, not_modified, requests_sent, postings_seen, postings_new, postings_backlog,
    postings_changed, postings_closed, postings_reopened, warnings
)
select
    %(run_id)s, b.board_id, b.company_id, %(fetched_at)s, %(outcome)s, %(error_kind)s,
    %(error_detail)s, %(http_status)s, %(first_read)s, %(not_modified)s, %(requests_sent)s,
    %(postings_seen)s, %(postings_new)s, %(postings_backlog)s, %(postings_changed)s,
    %(postings_closed)s, %(postings_reopened)s, %(warnings)s
from job_ledger.boards b
where b.board_id = %(board_id)s
"""

# The company is created on first sight, and the board is filed under it.
_ENSURE_BOARD = """
with company as (
    insert into job_ledger.companies (name) values (%(company)s)
    on conflict (name) do update set name = excluded.name
    returning company_id
)
insert into job_ledger.boards (ats, region, token, token_key, api_host, company_name, company_id)
select %(ats)s, %(region)s, %(token)s, %(token_key)s, %(api_host)s, %(company)s, company_id
from company
on conflict (ats, region, token_key) do update
set token = excluded.token, api_host = excluded.api_host,
    company_name = excluded.company_name, company_id = excluded.company_id
returning board_id, first_read_at is null, etag, etag_items, etag_version
"""

_LAST_REQUEST = """
select fetched_at, outcome in ('ok', 'ok_empty') from job_ledger.board_fetches
where board_id = %s and requests_sent > 0
order by fetched_at desc, run_id desc
limit 1
"""


# Whether the board's latest read, applied or held back, was held back. A
# failed request in between reads nothing, so it does not count (A46).
_LAST_READ_HELD = """
select error_kind = 'unconfirmed' from job_ledger.board_fetches
where board_id = %s and (outcome in ('ok', 'ok_empty') or error_kind = 'unconfirmed')
order by fetched_at desc, run_id desc
limit 1
"""


# A run that recorded every board of its list knows the list: a board it
# did not record has left the list, and its postings are no longer read
# (SPEC.md, A47). A run that stopped early leaves the marks as they were.
_UNLIST_BOARDS = """
update job_ledger.boards b
set listed = false
where b.listed
  and b.origin = 'list'
  and (select count(*) from job_ledger.board_fetches f where f.run_id = %(run_id)s)
      = (select r.boards_listed from job_ledger.runs r where r.run_id = %(run_id)s)
  and not exists (
      select 1 from job_ledger.board_fetches f
      where f.run_id = %(run_id)s and f.board_id = b.board_id
  )
"""


def _posting_arrays(postings: Sequence[Posting]) -> dict[str, list[Any]]:
    arrays: dict[str, list[Any]] = {name: [] for name in _NAMES}
    for posting in postings:
        for name in _NAMES:
            value = getattr(posting, name)
            if name == "locations":
                value = json.dumps(list(value), ensure_ascii=False)
            arrays[name].append(value)
    return arrays


class PgStore:
    """Stores runs in PostgreSQL through one autocommit connection."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    def start_run(
        self, *, started_at: datetime, triggered_by: str, code_version: str, boards_listed: int
    ) -> int:
        locked = self._conn.execute("select pg_try_advisory_lock(%s)", (RUN_LOCK_KEY,)).fetchone()
        if not locked or not locked[0]:
            raise RunInProgress("another discovery run is writing to this database")
        # This run now holds the lock, so a run still marked as running has died.
        self._conn.execute(
            "update job_ledger.runs set status = 'failed', finished_at = %s"
            " where status = 'running'",
            (started_at,),
        )
        row = self._conn.execute(
            "insert into job_ledger.runs"
            " (started_at, status, triggered_by, code_version, boards_listed)"
            " values (%s, 'running', %s, %s, %s) returning run_id",
            (started_at, triggered_by, code_version, boards_listed),
        ).fetchone()
        assert row is not None
        return int(row[0])

    def ensure_board(self, board: BoardConfig, api_host: str) -> BoardState:
        # A board is known by the same parts as its postings' stable IDs.
        with self._conn.transaction():
            row = self._conn.execute(
                _ENSURE_BOARD,
                {
                    "company": board.company,
                    "ats": board.ats,
                    "region": board.region,
                    "token": board.token,
                    "token_key": board.token_key,
                    "api_host": api_host,
                },
            ).fetchone()
            assert row is not None
            board_id, first_read, etag, etag_items, etag_version = row
            last = self._conn.execute(_LAST_REQUEST, (board_id,)).fetchone()
            held = self._conn.execute(_LAST_READ_HELD, (board_id,)).fetchone()
        validator = (
            Validator(etag, items=etag_items, version=etag_version)
            if etag is not None and etag_version is not None
            else None
        )
        return BoardState(
            board_id=int(board_id),
            first_read=bool(first_read),
            validator=validator,
            last_request_at=last[0] if last else None,
            last_request_read=bool(last[1]) if last else False,
            last_read_held=bool(held[0]) if held else False,
        )

    def load_postings(self, board_id: int) -> dict[str, StoredPosting]:
        rows = self._conn.execute(
            "select posting_id, content_hash, meta_hash, status"
            " from job_ledger.postings where board_id = %s",
            (board_id,),
        )
        return {
            row[0]: StoredPosting(row[0], row[1], row[2], is_open=row[3] == "open") for row in rows
        }

    def record_fetch(
        self,
        run_id: int,
        board_id: int,
        record: BoardRecord,
        plan: SyncPlan | None = None,
        validator: Validator | None = None,
    ) -> None:
        with self._conn.transaction():
            if plan is not None:
                self._apply(run_id, board_id, record, plan, validator)
            inserted = self._conn.execute(
                _INSERT_FETCH,
                {
                    "run_id": run_id,
                    "board_id": board_id,
                    "fetched_at": record.fetched_at,
                    "outcome": record.outcome.value,
                    "error_kind": record.error_kind.value if record.error_kind else None,
                    "error_detail": record.error_detail,
                    "http_status": record.http_status,
                    "first_read": bool(record.first_read),
                    "not_modified": record.not_modified,
                    "requests_sent": record.requests_sent,
                    "postings_seen": record.postings_seen,
                    "postings_new": record.postings_new,
                    "postings_backlog": record.postings_backlog,
                    "postings_changed": record.postings_changed,
                    "postings_closed": record.postings_closed,
                    "postings_reopened": record.postings_reopened,
                    "warnings": Jsonb(list(record.warnings)),
                },
            )
            if inserted.rowcount != 1:
                raise ValueError("a fetch was recorded for a board that is not stored")
            if plan is not None or record.outcome is Outcome.UNSUPPORTED:
                # Its postings are up to date again, or it has none (A47).
                self._conn.execute(
                    "update job_ledger.boards set listed = true where board_id = %s and not listed",
                    (board_id,),
                )

    def finish_run(
        self, run_id: int, *, finished_at: datetime, status: str, requests_sent: int
    ) -> None:
        with self._conn.transaction():
            finished = self._conn.execute(
                "update job_ledger.runs set finished_at = %s, status = %s, requests_sent = %s"
                " where run_id = %s and status = 'running' returning run_id",
                (finished_at, status, requests_sent, run_id),
            ).fetchone()
            if finished is not None:
                self._conn.execute(_UNLIST_BOARDS, {"run_id": run_id})
            # The run's row stays locked until this transaction ends, so a run
            # that takes the lock the moment it is released cannot mark this
            # one failed in between.
            released = self._conn.execute(
                "select pg_advisory_unlock(%s)", (RUN_LOCK_KEY,)
            ).fetchone()
            held = bool(released and released[0])
            if finished is not None and not held:
                # Another run may have written at the same time, so the run's
                # totals cannot be trusted.
                self._conn.execute(
                    "update job_ledger.runs set status = 'failed' where run_id = %s", (run_id,)
                )
        if finished is None or not held:
            # Another run marked this one failed, or the session that held the
            # lock is gone: a transaction-mode pooler does not keep it.
            raise RunLockError(
                "the run lock was lost while this run was writing, so another run may have "
                "written at the same time; connect directly or through a session pooler"
            )

    # --- internals ---------------------------------------------------------

    def _apply(
        self,
        run_id: int,
        board_id: int,
        record: BoardRecord,
        plan: SyncPlan,
        validator: Validator | None,
    ) -> None:
        at = record.fetched_at
        scope = {"run_id": run_id, "board_id": board_id, "at": at}
        events: list[tuple[str, str, dict[str, Any]]] = []

        if plan.new:
            self._conn.execute(_INSERT_POSTINGS, {**scope, **_posting_arrays(plan.new)})
            for posting in plan.new:
                detail: dict[str, Any] = {"content_hash": posting.content_hash}
                if plan.first_read:
                    detail["backlog"] = True
                events.append((posting.posting_id, "first_seen", detail))

        updated = [*plan.changed, *plan.reopened, *plan.refreshed]
        if updated:
            self._conn.execute(_UPDATE_POSTINGS, {**scope, **_posting_arrays(updated)})
        events += [
            (posting.posting_id, "changed", {"content_hash": posting.content_hash})
            for posting in plan.changed
        ]
        events += [
            (posting.posting_id, "reopened", {"content_hash": posting.content_hash})
            for posting in plan.reopened
        ]

        if plan.unchanged:
            self._conn.execute(_TOUCH_POSTINGS, {**scope, "ids": list(plan.unchanged)})
        if plan.closed:
            self._conn.execute(_CLOSE_POSTINGS, {**scope, "ids": list(plan.closed)})
            events += [(posting_id, "closed", {}) for posting_id in plan.closed]

        if events:
            self._conn.execute(
                _INSERT_EVENTS,
                {
                    "run_id": run_id,
                    "at": at,
                    "posting_id": [event[0] for event in events],
                    "event_type": [event[1] for event in events],
                    "detail": [json.dumps(event[2]) for event in events],
                },
            )

        # The validator always belongs to the read whose postings are now
        # stored, so it changes in the same transaction; None clears it.
        self._conn.execute(
            "update job_ledger.boards set"
            " first_read_at = coalesce(first_read_at, %s::timestamptz),"
            " last_read_at = %s::timestamptz,"
            " vendor_company_name = coalesce(%s::text, vendor_company_name),"
            " etag = %s, etag_items = %s, etag_version = %s"
            " where board_id = %s",
            (
                at,
                at,
                record.vendor_company_name,
                validator.etag if validator else None,
                validator.items if validator else None,
                validator.version if validator else None,
                board_id,
            ),
        )
