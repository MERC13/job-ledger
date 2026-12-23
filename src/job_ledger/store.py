"""Where a run's results are kept: PostgreSQL, in the ``job_ledger`` schema.

Each board's changes are written in one transaction with that board's fetch
record, so the counts in the report and the rows they describe always agree.
Statements take whole columns as arrays, so a board costs a handful of round
trips however many postings it has.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol

import psycopg
from psycopg import conninfo
from psycopg.types.json import Jsonb

from job_ledger.boards import Validator
from job_ledger.errors import ConfigError
from job_ledger.models import BoardConfig, BoardRecord, Outcome, Posting
from job_ledger.owner import DRAFTABLE, ENDS_PREP, UNDECIDED_STAGES
from job_ledger.rules import PostingText
from job_ledger.sync import StoredPosting, SyncPlan

if TYPE_CHECKING:
    # Imported where used: they bring in the Claude SDK, which commands that
    # make no decision should not wait for.
    from job_ledger.claude.budget import SpendTotals
    from job_ledger.claude.messages import Usage
    from job_ledger.decide import Candidate, DecisionRow, OpenOutcomes
    from job_ledger.drafts import ApplicationRequest, ApplicationRow
    from job_ledger.matcher import MatcherVersion
    from job_ledger.prep import PacketRow, PrepRequest
    from job_ledger.rating import RatingRequest, RatingRow
    from job_ledger.retention import RemovedTexts, StorageSizes, TextCounts

# An arbitrary constant: only one discovery run writes at a time.
RUN_LOCK_KEY = 4_107_220_002

_LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1"})


class DatabaseUrlError(ConfigError):
    """A database address cannot be used. The message never repeats any part of it."""


class RunLockError(Exception):
    """The run lock could not be taken, or was lost while the run was writing."""


class RunInProgress(RunLockError):
    """Another discovery run is writing to this database."""


class RemovedTextError(Exception):
    """An open posting to be decided has no text because it was removed (SPEC.md, A32).

    A fault in this program: decided on an emptied description, a posting would
    get a false no-match. The message names no posting.
    """

    def __init__(self) -> None:
        super().__init__(
            "an open posting to be decided has had its description removed (SPEC.md A32); "
            "nothing was decided from it"
        )


@dataclass(frozen=True)
class BoardState:
    board_id: int
    # True until the board has had one complete read. True again when other
    # rules choose what is stored of it than at its latest read (A118): what
    # the next read adds was there before, so it is backlog, not new.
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
        self,
        *,
        started_at: datetime,
        triggered_by: str,
        code_version: str,
        boards_listed: int,
        boards_revealed: int = 0,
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


def parse_database_url(database_url: str, name: str = "DATABASE_URL") -> dict[str, Any]:
    """Split a connection string into its settings, or fail without echoing it.

    The address holds a password, and the parser's own messages quote the
    part they could not read. ``name`` is the variable the address came from,
    which the messages name.
    """
    try:
        params = conninfo.conninfo_to_dict(database_url)
    except psycopg.Error:
        raise DatabaseUrlError(f"{name} is not a valid PostgreSQL connection string") from None
    if "@" in str(params.get("host") or ""):
        # A password with an "@" that is not written as %40 ends up in the host.
        raise DatabaseUrlError(
            f"{name} has an '@' in its host: write any '@' in the password as %40"
        )
    # One port per host, comma-separated; an empty one means the default.
    ports = [part.strip() for part in str(params.get("port") or "").split(",")]
    if not all(port.isdigit() for port in ports if port):
        raise DatabaseUrlError(
            f"{name} has a port that is not a number: write any ':' or '/' in the "
            "password as %3A or %2F"
        )
    return params


def _is_local(hosts: str) -> bool:
    """True when every host in a list is this machine or a Unix socket."""
    return all(
        part.strip().lower() in _LOCAL_HOSTS or part.strip().startswith("/")
        for part in hosts.split(",")
    )


def connect(database_url: str, name: str = "DATABASE_URL") -> psycopg.Connection:
    """Open a connection that works through a connection pooler.

    Server-side prepared statements are off. A remote host must use TLS unless
    the address or PGSSLMODE says otherwise. The host may also come from
    PGHOST or PGHOSTADDR, which libpq reads; a service file's host is not seen.
    ``name`` is the variable the address came from, for error messages.
    """
    params = parse_database_url(database_url, name)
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

# A posting read in full again gets its text back (SPEC.md, A32).
_UPDATE_POSTINGS = f"""
update job_ledger.postings as p set
    {", ".join(f"{name} = {_value(name)}" for name in _NAMES if name not in ("posting_id", "external_id"))},
    status = 'open',
    closed_at = null,
    text_cleared_at = null,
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
    postings_changed, postings_closed, postings_reopened, warnings, revealed, postings_not_stored
)
select
    %(run_id)s, b.board_id, b.company_id, %(fetched_at)s, %(outcome)s, %(error_kind)s,
    %(error_detail)s, %(http_status)s, %(first_read)s, %(not_modified)s, %(requests_sent)s,
    %(postings_seen)s, %(postings_new)s, %(postings_backlog)s, %(postings_changed)s,
    %(postings_closed)s, %(postings_reopened)s, %(warnings)s, %(revealed)s,
    %(postings_not_stored)s
from job_ledger.boards b
where b.board_id = %(board_id)s
"""

# The company is created on first sight, and the board is filed under it. A
# board of the owner's list is the owner's from then on, whoever named it
# first; when the public list did, revealed_at still says so (A117).
_ENSURE_BOARD = """
with company as (
    insert into job_ledger.companies (name) values (%(company)s)
    on conflict (name) do update set name = excluded.name
    returning company_id
)
insert into job_ledger.boards as b
    (ats, region, token, token_key, api_host, company_name, company_id, origin, revealed_at)
select %(ats)s, %(region)s, %(token)s, %(token_key)s, %(api_host)s, %(company)s, company_id,
    case when %(revealed)s then 'public_list' else 'list' end,
    case when %(revealed)s then now() end
from company
on conflict (ats, region, token_key) do update
set token = excluded.token, api_host = excluded.api_host,
    company_name = excluded.company_name, company_id = excluded.company_id,
    origin = case when %(revealed)s then b.origin else 'list' end
returning board_id, first_read_at is null or stored_by is distinct from %(stored_by)s::text,
    etag, etag_items, etag_version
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
# (SPEC.md, A47). So it is with a revealed board the run did not set out to
# read (A117). A run that stopped early leaves the marks as they were.
# The run's start is when the board left: its text is kept 90 days from then
# (A32). Marked once, so a second call in the run changes nothing.
_UNLIST_BOARDS = """
update job_ledger.boards b
set listed = false,
    unlisted_at = (select r.started_at from job_ledger.runs r where r.run_id = %(run_id)s)
where b.listed
  and (select count(*) from job_ledger.board_fetches f where f.run_id = %(run_id)s)
      = (select r.boards_listed + r.boards_revealed from job_ledger.runs r
         where r.run_id = %(run_id)s)
  and not exists (
      select 1 from job_ledger.board_fetches f
      where f.run_id = %(run_id)s and f.board_id = b.board_id
  )
"""

# A board back in the list counts as listed again once a read of it is
# applied, because its postings are up to date again (A47). A board on a
# system that is not read is listed again when it is recorded, but only if it
# has no open posting: nothing keeps such a posting up to date, so it stays
# out of open_postings, and its text counts from unlisted_at (A61).
_RELIST_BOARD = """
update job_ledger.boards b
set listed = true, unlisted_at = null
where b.board_id = %(board_id)s
  and not b.listed
  and (
      %(read)s
      or not exists (
          select 1 from job_ledger.postings p
          where p.board_id = b.board_id and p.status = 'open'
      )
  )
"""

# Whether a board has an open posting whose text was removed (A32): such a
# board is read in full, never answered "not changed" (HTTP 304), so the
# text comes back with the read.
_TEXT_REMOVED_OPEN = """
select exists (
    select 1 from job_ledger.postings
    where board_id = %s and status = 'open' and text_cleared_at is not null
)
"""


# --- Decisions (milestone 3) -------------------------------------------------

_ENSURE_MATCHER_VERSION = """
insert into job_ledger.matcher_versions (
    matcher_version, model, effort, instructions_hash, rules_hash, schema_hash,
    profile_fingerprint, preferences_fingerprint, first_used_at
)
values (
    %(id)s, %(model)s, %(effort)s, %(instructions_hash)s, %(rules_hash)s, %(schema_hash)s,
    %(profile_fingerprint)s, %(preferences_fingerprint)s, %(at)s
)
on conflict (matcher_version) do nothing
"""

# The open postings that need a decision (plan 3.5), in the order they are
# decided: an event in this run first, with postings a run found new that nobody
# has judged yet (A122); then the rest; then postings whose last answer from the
# model failed under the same version and content. Within
# each, the boards of the owner's list come before revealed ones (A119), and
# the newest first; a backlog posting counts from the vendor's date when it
# is earlier. Staleness comes from events, never from comparing fingerprints.
# The C collation makes the order the same as Python's.
_CANDIDATES = """
with events as (
    select
        e.posting_id,
        max(e.event_id) as last_event_id,
        max(e.event_id) filter (where e.event_type in ('changed', 'reopened')) as last_edit_id,
        bool_or(
            e.run_id = %(run_id)s
            and (
                e.event_type in ('changed', 'reopened')
                or (
                    e.event_type = 'first_seen'
                    and not coalesce((e.detail ->> 'backlog')::boolean, false)
                )
            )
        ) as event_this_run,
        bool_or(
            e.event_type = 'first_seen' and coalesce((e.detail ->> 'backlog')::boolean, false)
        ) as backlog
    from job_ledger.posting_events e
    where e.posting_id in (select posting_id from job_ledger.open_postings)
    group by e.posting_id
),
candidates as (
    select
        p.posting_id,
        ev.last_event_id,
        case
            when ev.event_this_run then 1
            when d.outcome = 'not_decided'
                and d.not_decided_cause in ('model_refused', 'output_cut_off', 'output_invalid')
                and d.matcher_version = %(version)s
                and coalesce(ev.last_edit_id, 0) <= d.seen_event_id
                then 3
            when not ev.backlog and coalesce(d.outcome, 'not_decided') = 'not_decided' then 1
            else 2
        end as priority,
        case
            when ev.backlog then least(p.vendor_date, p.first_seen_at)
            else p.first_seen_at
        end as recency,
        b.origin = 'public_list' as revealed,
        d.outcome,
        d.not_decided_cause,
        d.matcher_version,
        d.content_hash,
        d.seen_event_id
    from job_ledger.open_postings p
    join job_ledger.boards b on b.board_id = p.board_id
    join events ev on ev.posting_id = p.posting_id
    left join job_ledger.current_decisions d on d.posting_id = p.posting_id
    where d.posting_id is null
        or d.matcher_version <> %(version)s
        or d.outcome = 'not_decided'
        or ev.last_edit_id > d.seen_event_id
)
select
    posting_id, last_event_id, priority, outcome, not_decided_cause, matcher_version,
    content_hash, seen_event_id
from candidates
order by priority, revealed, recency desc nulls last, posting_id collate "C"
"""

# The text of a batch of candidates, fetched as they are decided, so a long
# queue is never held in memory at once.
_CANDIDATE_TEXTS = """
select
    posting_id, title, employment_type, description_text, location, locations, workplace_type,
    content_hash, text_cleared_at is not null
from job_ledger.postings
where posting_id = any(%s::text[])
"""
_TEXT_BATCH = 500

# Each call counts at its cost, or at its reserve while it is open (A48).
_SPENDING = """
select
    coalesce(sum(coalesce(cost_usd, reserved_usd)) filter (where started_at > %(since)s), 0),
    coalesce(
        sum(coalesce(cost_usd, reserved_usd))
            filter (where started_at > %(since)s and purpose = 'matching'),
        0
    ),
    count(*) filter (where started_at > %(since)s),
    coalesce(
        sum(coalesce(cost_usd, reserved_usd)) filter (where started_at >= %(month_start)s), 0
    )
from job_ledger.api_calls
where started_at > %(since)s or started_at >= %(month_start)s
"""

_FINISH_API_CALL = """
update job_ledger.api_calls set
    finished_at = %(finished_at)s,
    cost_usd = %(cost_usd)s,
    input_tokens = %(input_tokens)s,
    output_tokens = %(output_tokens)s,
    cache_write_tokens = %(cache_write_tokens)s,
    cache_read_tokens = %(cache_read_tokens)s,
    stop_reason = %(stop_reason)s,
    refusal_category = %(refusal_category)s,
    error_kind = %(error_kind)s,
    http_status = %(http_status)s,
    request_id = %(request_id)s
where api_call_id = %(api_call_id)s and finished_at is null
"""

_INSERT_DECISIONS = """
insert into job_ledger.decisions (
    posting_id, run_id, decided_at, content_hash, seen_event_id, matcher_version, outcome,
    decided_by, rule_name, reason_category, reason, not_decided_cause, tags, api_call_id
)
select
    t.posting_id, %(run_id)s::bigint, %(decided_at)s::timestamptz, t.content_hash,
    t.seen_event_id, %(matcher_version)s::text, t.outcome, t.decided_by, t.rule_name,
    t.reason_category, t.reason, t.cause, t.tags::jsonb, t.api_call_id
from unnest(
    %(posting_id)s::text[], %(content_hash)s::text[], %(seen_event_id)s::bigint[],
    %(outcome)s::text[], %(decided_by)s::text[], %(rule_name)s::text[],
    %(reason_category)s::text[], %(reason)s::text[], %(cause)s::text[], %(tags)s::text[],
    %(api_call_id)s::bigint[]
) as t(
    posting_id, content_hash, seen_event_id, outcome, decided_by, rule_name, reason_category,
    reason, cause, tags, api_call_id
)
"""
_DECISION_BATCH = 1_000

_OPEN_TOTALS = """
select count(*), count(d.posting_id)
from job_ledger.open_postings p
left join job_ledger.current_decisions d on d.posting_id = p.posting_id
"""

_WAITING = """
select d.not_decided_cause, count(*)
from job_ledger.open_postings p
join job_ledger.current_decisions d on d.posting_id = p.posting_id
where d.outcome = 'not_decided'
group by d.not_decided_cause
"""


# --- Prep packets (milestone 7) ------------------------------------------------

# The postings the owner shortlisted and has not given one of
# owner.ENDS_PREP since, the oldest shortlist first (A93, A124). Marking one
# applied, or a later stage of its application, keeps its request.
# With each come the owner's addresses and the requests its packets answer.
_PREP_REQUESTS = """
with shortlists as (
    select posting_id, max(owner_status_id) as shortlist_id
    from job_ledger.owner_status
    where status = 'shortlisted'
    group by posting_id
)
select
    p.posting_id, w.shortlist_id, p.content_hash, b.company_name, p.url, p.last_seen_at,
    p.text_cleared_at is not null,
    p.title, p.employment_type, p.description_text, p.location, p.locations, p.workplace_type,
    array(
        select o.url from job_ledger.owner_sources o
        where o.posting_id = p.posting_id
        order by o.owner_source_id
    ),
    (
        select coalesce(
            jsonb_agg(jsonb_build_array(k.shortlist_id, k.content_hash, k.sources_key)), '[]'
        )
        from job_ledger.prep_packets k
        where k.posting_id = p.posting_id
    )
from shortlists w
join job_ledger.postings p on p.posting_id = w.posting_id
join job_ledger.boards b on b.board_id = p.board_id
where not exists (
    select 1 from job_ledger.owner_status later
    where later.posting_id = w.posting_id
        and later.owner_status_id > w.shortlist_id
        and later.status = any(%s::text[])
)
order by w.shortlist_id
"""

_INSERT_PACKET = """
insert into job_ledger.prep_packets (
    posting_id, run_id, made_at, shortlist_id, content_hash, sources_key, prep_version, model,
    status, not_made_cause, calls, cost_usd, suggestions, suggestions_cause
)
values (
    %(posting_id)s, %(run_id)s, %(made_at)s, %(shortlist_id)s, %(content_hash)s,
    %(sources_key)s, %(prep_version)s, %(model)s, %(status)s, %(not_made_cause)s, %(calls)s,
    %(cost)s, %(suggestions)s, %(suggestions_cause)s
)
returning packet_id
"""

_INSERT_SOURCE = """
insert into job_ledger.sources (
    packet_id, position, kind, url, title, fetched_at, outcome, error_kind, error_detail,
    http_status, redirect_to, text, sha256, truncated
)
values (
    %(packet_id)s, %(position)s, %(kind)s, %(url)s, %(title)s, %(fetched_at)s, %(outcome)s,
    %(error_kind)s, %(error_detail)s, %(http_status)s, %(redirect_to)s, %(text)s, %(sha256)s,
    %(truncated)s
)
"""

_INSERT_CLAIM = """
insert into job_ledger.claims (
    packet_id, position, text, quotes, verdict, verdict_note, status, drop_reason,
    not_checked_cause, api_call_id
)
values (
    %(packet_id)s, %(position)s, %(text)s, %(quotes)s, %(verdict)s, %(verdict_note)s,
    %(status)s, %(drop_reason)s, %(not_checked_cause)s, %(api_call_id)s
)
"""


# --- Applications (milestone 8) ------------------------------------------------

# Each posting's latest request, while its status is one of owner.DRAFTABLE,
# the oldest first (A100, A124). An earlier request that a later one replaced is
# never answered.
_APPLICATION_REQUESTS = """
select r.request_id, p.posting_id, p.content_hash, b.ats, b.token, p.external_id,
    p.status = 'open',
    p.title, p.employment_type, p.description_text, p.location, p.locations, p.workplace_type,
    r.questions,
    exists (
        select 1 from job_ledger.application_packets k where k.request_id = r.request_id
    )
from (
    select distinct on (posting_id) request_id, posting_id, questions
    from job_ledger.application_requests
    order by posting_id, request_id desc
) r
join job_ledger.current_owner_status s on s.posting_id = r.posting_id
join job_ledger.postings p on p.posting_id = r.posting_id
join job_ledger.boards b on b.board_id = p.board_id
where s.status = any(%s::text[])
order by r.request_id
"""

_INSERT_APPLICATION = """
insert into job_ledger.application_packets (
    request_id, posting_id, run_id, made_at, content_hash, profile_fp, apply_version, model,
    status, not_made_cause, calls, cost_usd, questions_from, questions_error, bullets, check_cause
)
values (
    %(request_id)s, %(posting_id)s, %(run_id)s, %(made_at)s, %(content_hash)s, %(profile_fp)s,
    %(apply_version)s, %(model)s, %(status)s, %(not_made_cause)s, %(calls)s, %(cost)s,
    %(questions_from)s, %(questions_error)s, %(bullets)s, %(check_cause)s
)
returning application_id
"""

_INSERT_QUESTION = """
insert into job_ledger.application_questions (
    application_id, position, label, required, field_type, options, category, outcome, sentences
)
values (
    %(application_id)s, %(position)s, %(label)s, %(required)s, %(field_type)s, %(options)s,
    %(category)s, %(outcome)s, %(sentences)s
)
"""


# --- Ratings of the matches ------------------------------------------------------

# The open matches the owner has not applied to or put aside, without an
# answer from this rater for their present content; the most recently posted
# first (A126). The vendor's date can be later than the first read, for a
# posting that was edited, so the earlier of the two counts.
_RATING_REQUESTS = """
select p.posting_id, p.content_hash, b.company_name, least(p.vendor_date, p.first_seen_at),
    p.title, p.employment_type, p.description_text, p.location, p.locations, p.workplace_type
from job_ledger.open_postings p
join job_ledger.boards b on b.board_id = p.board_id
join job_ledger.current_decisions d on d.posting_id = p.posting_id
left join job_ledger.current_owner_status s on s.posting_id = p.posting_id
where d.outcome = 'match'
    and coalesce(s.status, 'cleared') = any(%(stages)s::text[])
    and not exists (
        select 1 from job_ledger.ratings r
        where r.posting_id = p.posting_id
            and r.content_hash = p.content_hash
            and r.rater_version = %(version)s
    )
order by least(p.vendor_date, p.first_seen_at) desc, p.posting_id collate "C"
"""

_INSERT_RATING = """
insert into job_ledger.ratings (
    posting_id, run_id, rated_at, content_hash, rater_version, model,
    experience, experience_reason, chance, chance_reason, not_rated_cause, api_call_id
)
values (
    %(posting_id)s, %(run_id)s, %(rated_at)s, %(content_hash)s, %(rater_version)s, %(model)s,
    %(experience)s, %(experience_reason)s, %(chance)s, %(chance_reason)s, %(not_rated_cause)s,
    %(api_call_id)s
)
returning rating_id
"""


# --- Text retention (storage milestone) ---------------------------------------

# When a posting stopped being listed: the moment it closed, or, open on a
# board the company list dropped, the start of the run that dropped the board
# (SPEC.md, A32 and A47). A closed posting on a dropped board closed first.
_SINCE = "case when p.status = 'closed' then p.closed_at else b.unlisted_at end"

# Postings no longer listed that still have their text, counted for the
# report: those past the window, those a hold keeps, those still inside it.
_COUNT_TEXTS = f"""
with kept as (
    select
        pg_column_size(p.description_text) as bytes,
        {_SINCE} as since,
        exists (select 1 from job_ledger.text_holds h where h.posting_id = p.posting_id) as held
    from job_ledger.postings p
    join job_ledger.boards b on b.board_id = p.board_id
    where p.text_cleared_at is null
        and (p.status = 'closed' or (p.status = 'open' and not b.listed))
)
select
    count(*) filter (where not held and since <= %(cutoff)s),
    coalesce(sum(bytes) filter (where not held and since <= %(cutoff)s), 0),
    count(*) filter (where held),
    count(*) filter (where not held and since > %(cutoff)s),
    min(since) filter (where not held and since > %(cutoff)s),
    (select count(*) from job_ledger.postings where text_cleared_at is not null)
from kept
"""

# One batch: the oldest postings past the window lose their description,
# and nothing else. pg_column_size reads the stored size from the TOAST
# pointer, without reading the text. The trigger checks every row again.
_REMOVE_TEXTS = f"""
with picked as (
    select p.posting_id, p.board_id, p.status, pg_column_size(p.description_text) as bytes
    from job_ledger.postings p
    join job_ledger.boards b on b.board_id = p.board_id
    where p.text_cleared_at is null
        and (
            (p.status = 'closed' and p.closed_at <= %(cutoff)s)
            or (p.status = 'open' and not b.listed and b.unlisted_at <= %(cutoff)s)
        )
        and not exists (select 1 from job_ledger.text_holds h where h.posting_id = p.posting_id)
    order by {_SINCE}, p.posting_id collate "C"
    limit %(limit)s
)
update job_ledger.postings p
set description_text = '', text_cleared_at = %(at)s
from picked
where p.posting_id = picked.posting_id
returning picked.board_id, picked.status, picked.bytes
"""

# A board whose open postings lost their text forgets its ETag, so its next
# read is a full one, never an HTTP 304 that would leave the text out.
_FORGET_ETAGS = """
update job_ledger.boards
set etag = null, etag_items = null, etag_version = null
where board_id = any(%s::bigint[]) and etag is not null
"""

# The database size as Supabase counts it against the Free plan's 500 MB:
# every database, the template databases included.
_SIZES = """
select
    (select sum(pg_database_size(d.datname)) from pg_database d),
    pg_total_relation_size(c.oid),
    coalesce(pg_total_relation_size(nullif(c.reltoastrelid, 0)), 0)
from pg_class c
where c.oid = 'job_ledger.postings'::regclass
"""


def _decision_arrays(rows: Sequence[DecisionRow]) -> dict[str, list[Any]]:
    return {
        "posting_id": [row.posting_id for row in rows],
        "content_hash": [row.content_hash for row in rows],
        "seen_event_id": [row.seen_event_id for row in rows],
        "outcome": [row.outcome for row in rows],
        "decided_by": [row.decided_by for row in rows],
        "rule_name": [row.rule_name for row in rows],
        "reason_category": [row.reason_category for row in rows],
        "reason": [row.reason for row in rows],
        "cause": [row.cause for row in rows],
        "tags": [json.dumps(list(row.tags)) for row in rows],
        "api_call_id": [row.api_call_id for row in rows],
    }


def _fields(row: Any) -> dict[str, Any]:
    """A row's own fields by name, without copying what they hold."""
    return {each.name: getattr(row, each.name) for each in fields(row)}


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

    @property
    def connection(self) -> psycopg.Connection:
        """The run's own connection, for a step that keeps its SQL beside its code."""
        return self._conn

    def start_run(
        self,
        *,
        started_at: datetime,
        triggered_by: str,
        code_version: str,
        boards_listed: int,
        boards_revealed: int = 0,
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
            " (started_at, status, triggered_by, code_version, boards_listed, boards_revealed)"
            " values (%s, 'running', %s, %s, %s, %s) returning run_id",
            (started_at, triggered_by, code_version, boards_listed, boards_revealed),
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
                    "revealed": board.revealed,
                    "stored_by": board.stored_by,
                },
            ).fetchone()
            assert row is not None
            board_id, first_read, etag, etag_items, etag_version = row
            last = self._conn.execute(_LAST_REQUEST, (board_id,)).fetchone()
            held = self._conn.execute(_LAST_READ_HELD, (board_id,)).fetchone()
            removed = self._conn.execute(_TEXT_REMOVED_OPEN, (board_id,)).fetchone()
        validator = (
            Validator(etag, items=etag_items, version=etag_version)
            if etag is not None and etag_version is not None and not (removed and removed[0])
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
            "select posting_id, content_hash, meta_hash, status, text_cleared_at is not null"
            " from job_ledger.postings where board_id = %s",
            (board_id,),
        )
        return {
            row[0]: StoredPosting(
                row[0], row[1], row[2], is_open=row[3] == "open", text_cleared=row[4]
            )
            for row in rows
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
                    "revealed": record.board.revealed,
                    "postings_not_stored": record.postings_not_stored,
                },
            )
            if inserted.rowcount != 1:
                raise ValueError("a fetch was recorded for a board that is not stored")
            if plan is not None or record.outcome is Outcome.UNSUPPORTED:
                # Its postings are up to date again, or it has none open (A47, A61).
                self._conn.execute(_RELIST_BOARD, {"board_id": board_id, "read": plan is not None})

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

    # --- decisions (milestone 3) ------------------------------------------------

    def mark_unlisted(self, run_id: int) -> None:
        """Mark the boards that left the list now, as ``finish_run`` does again later."""
        self._conn.execute(_UNLIST_BOARDS, {"run_id": run_id})

    def ensure_matcher_version(self, version: MatcherVersion, at: datetime) -> None:
        self._conn.execute(
            _ENSURE_MATCHER_VERSION,
            {
                "id": version.id,
                "model": version.model,
                "effort": version.effort,
                "instructions_hash": version.instructions_hash,
                "rules_hash": version.rules_hash,
                "schema_hash": version.schema_hash,
                "profile_fingerprint": version.profile_fingerprint,
                "preferences_fingerprint": version.preferences_fingerprint,
                "at": at,
            },
        )

    def decision_candidates(self, run_id: int, matcher_version: str) -> Iterator[Candidate]:
        from job_ledger.decide import Candidate, CurrentDecision

        rows = self._conn.execute(
            _CANDIDATES, {"run_id": run_id, "version": matcher_version}
        ).fetchall()
        for start in range(0, len(rows), _TEXT_BATCH):
            batch = rows[start : start + _TEXT_BATCH]
            texts = {
                found[0]: found[1:]
                for found in self._conn.execute(_CANDIDATE_TEXTS, ([row[0] for row in batch],))
            }
            for posting_id, last_event_id, priority, outcome, cause, version, hash_, seen in batch:
                (
                    title,
                    employment_type,
                    description,
                    location,
                    locations,
                    workplace,
                    content,
                    removed,
                ) = texts[posting_id]
                if removed:
                    raise RemovedTextError
                yield Candidate(
                    posting_id=posting_id,
                    text=PostingText(
                        title=title,
                        employment_type=employment_type,
                        description=description,
                        location=location,
                        locations=tuple(locations),
                        workplace_type=workplace,
                    ),
                    content_hash=content,
                    seen_event_id=int(last_event_id),
                    priority=int(priority),
                    current=(
                        CurrentDecision(outcome, cause, version, hash_, int(seen))
                        if outcome is not None
                        else None
                    ),
                )

    def spending(self, *, since: datetime, month_start: datetime) -> SpendTotals:
        from job_ledger.claude.budget import SpendTotals

        row = self._conn.execute(_SPENDING, {"since": since, "month_start": month_start}).fetchone()
        assert row is not None
        window_all, window_matching, window_calls, month_all = row
        return SpendTotals(
            window_all=Decimal(window_all),
            window_matching=Decimal(window_matching),
            window_calls=int(window_calls),
            month_all=Decimal(month_all),
        )

    def start_api_call(
        self,
        run_id: int,
        *,
        purpose: str,
        model: str,
        started_at: datetime,
        reserved_usd: Decimal,
    ) -> int:
        row = self._conn.execute(
            "insert into job_ledger.api_calls (run_id, purpose, model, started_at, reserved_usd)"
            " values (%s, %s, %s, %s, %s) returning api_call_id",
            (run_id, purpose, model, started_at, reserved_usd),
        ).fetchone()
        assert row is not None
        return int(row[0])

    def finish_api_call(
        self,
        api_call_id: int,
        *,
        finished_at: datetime,
        cost_usd: Decimal,
        usage: Usage | None,
        stop_reason: str | None,
        refusal_category: str | None,
        error_kind: str | None,
        http_status: int | None,
        request_id: str | None,
        decision: DecisionRow | None,
        matcher_version: str,
        run_id: int,
    ) -> None:
        with self._conn.transaction():
            finished = self._conn.execute(
                _FINISH_API_CALL,
                {
                    "api_call_id": api_call_id,
                    "finished_at": finished_at,
                    "cost_usd": cost_usd,
                    "input_tokens": usage.input_tokens if usage else 0,
                    "output_tokens": usage.output_tokens if usage else 0,
                    "cache_write_tokens": usage.cache_write if usage else 0,
                    "cache_read_tokens": usage.cache_read if usage else 0,
                    "stop_reason": stop_reason,
                    "refusal_category": refusal_category,
                    "error_kind": error_kind,
                    "http_status": http_status,
                    "request_id": request_id,
                },
            )
            if finished.rowcount != 1:
                raise ValueError("an API call was finished that is not open")
            if decision is not None:
                self._insert_decisions(run_id, finished_at, matcher_version, [decision])

    def record_decisions(
        self, run_id: int, decided_at: datetime, matcher_version: str, rows: Sequence[DecisionRow]
    ) -> None:
        for start in range(0, len(rows), _DECISION_BATCH):
            self._insert_decisions(
                run_id, decided_at, matcher_version, rows[start : start + _DECISION_BATCH]
            )

    def open_outcomes(self) -> OpenOutcomes:
        from job_ledger.decide import OpenOutcomes

        totals = self._conn.execute(_OPEN_TOTALS).fetchone()
        assert totals is not None
        waiting = {cause: int(count) for cause, count in self._conn.execute(_WAITING)}
        return OpenOutcomes(
            open_total=int(totals[0]), open_with_outcome=int(totals[1]), waiting=waiting
        )

    def _insert_decisions(
        self,
        run_id: int,
        decided_at: datetime,
        matcher_version: str,
        rows: Sequence[DecisionRow],
    ) -> None:
        self._conn.execute(
            _INSERT_DECISIONS,
            {
                "run_id": run_id,
                "decided_at": decided_at,
                "matcher_version": matcher_version,
                **_decision_arrays(rows),
            },
        )

    # --- prep packets (milestone 7) ----------------------------------------------

    def prep_requests(self) -> list[PrepRequest]:
        from job_ledger.prep import PrepRequest

        return [
            PrepRequest(
                posting_id=row[0],
                shortlist_id=int(row[1]),
                content_hash=row[2],
                company=row[3],
                url=row[4],
                seen_at=row[5],
                text_removed=row[6],
                text=PostingText(
                    title=row[7],
                    employment_type=row[8],
                    description=row[9],
                    location=row[10],
                    locations=tuple(row[11]),
                    workplace_type=row[12],
                ),
                owner_urls=tuple(row[13]),
                finished=frozenset((int(shortlist), *rest) for shortlist, *rest in row[14]),
            )
            for row in self._conn.execute(_PREP_REQUESTS, (list(ENDS_PREP),)).fetchall()
        ]

    def record_packet(self, run_id: int, packet: PacketRow) -> int:
        with self._conn.transaction(), self._conn.cursor() as cursor:
            row = cursor.execute(
                _INSERT_PACKET,
                {
                    **_fields(packet),
                    "run_id": run_id,
                    "status": packet.status,
                    "suggestions": (
                        None if packet.suggestions is None else Jsonb(list(packet.suggestions))
                    ),
                },
            ).fetchone()
            assert row is not None
            packet_id = int(row[0])
            cursor.executemany(
                _INSERT_SOURCE,
                [{**_fields(source), "packet_id": packet_id} for source in packet.sources],
            )
            cursor.executemany(
                _INSERT_CLAIM,
                [
                    {
                        **_fields(claim),
                        "packet_id": packet_id,
                        "quotes": Jsonb([dict(quote) for quote in claim.quotes]),
                    }
                    for claim in packet.claims
                ],
            )
        return packet_id

    # --- applications (milestone 8) -----------------------------------------------

    def application_requests(self) -> list[ApplicationRequest]:
        from job_ledger.drafts import ApplicationRequest

        return [
            ApplicationRequest(
                request_id=int(row[0]),
                posting_id=row[1],
                content_hash=row[2],
                ats=row[3],
                token=row[4],
                external_id=row[5],
                is_open=row[6],
                text=PostingText(
                    title=row[7],
                    employment_type=row[8],
                    description=row[9],
                    location=row[10],
                    locations=tuple(row[11]),
                    workplace_type=row[12],
                ),
                pasted=None if row[13] is None else tuple(row[13]),
                is_finished=row[14],
            )
            for row in self._conn.execute(_APPLICATION_REQUESTS, (list(DRAFTABLE),)).fetchall()
        ]

    def record_application(self, run_id: int, application: ApplicationRow) -> int:
        from job_ledger.drafts import RowRefused

        try:
            return self._insert_application(run_id, application)
        except (psycopg.errors.IntegrityError, psycopg.errors.DataError) as error:
            # The message can hold the row, so only the error's kind is kept.
            raise RowRefused(type(error).__name__) from None

    def _insert_application(self, run_id: int, application: ApplicationRow) -> int:
        with self._conn.transaction(), self._conn.cursor() as cursor:
            row = cursor.execute(
                _INSERT_APPLICATION,
                {
                    **_fields(application),
                    "run_id": run_id,
                    "status": application.status,
                    "bullets": (
                        None if application.bullets is None else Jsonb(list(application.bullets))
                    ),
                },
            ).fetchone()
            assert row is not None
            application_id = int(row[0])
            cursor.executemany(
                _INSERT_QUESTION,
                [
                    {
                        "application_id": application_id,
                        "position": item.position,
                        "label": item.question.label,
                        "required": item.question.required,
                        "field_type": item.question.field_type,
                        "options": Jsonb(list(item.question.options)),
                        "category": item.question.category,
                        "outcome": item.outcome,
                        "sentences": Jsonb(
                            [
                                {
                                    "text": sentence.text,
                                    "facts": list(sentence.facts),
                                    "rejected": sentence.rejected,
                                    "note": sentence.note,
                                }
                                for sentence in item.sentences
                            ]
                        ),
                    }
                    for item in application.questions
                ],
            )
        return application_id

    # --- ratings of the matches -----------------------------------------------------

    def rating_requests(self, rater_version: str) -> list[RatingRequest]:
        from job_ledger.rating import RatingRequest

        return [
            RatingRequest(
                posting_id=row[0],
                content_hash=row[1],
                company=row[2],
                posted_at=row[3],
                text=PostingText(
                    title=row[4],
                    employment_type=row[5],
                    description=row[6],
                    location=row[7],
                    locations=tuple(row[8]),
                    workplace_type=row[9],
                ),
            )
            for row in self._conn.execute(
                _RATING_REQUESTS, {"version": rater_version, "stages": list(UNDECIDED_STAGES)}
            ).fetchall()
        ]

    def record_rating(self, run_id: int, rating: RatingRow) -> int:
        scores = rating.scores
        row = self._conn.execute(
            _INSERT_RATING,
            {
                **_fields(rating),
                "run_id": run_id,
                "experience": scores.experience if scores else None,
                "experience_reason": scores.experience_reason if scores else None,
                "chance": scores.chance if scores else None,
                "chance_reason": scores.chance_reason if scores else None,
            },
        ).fetchone()
        assert row is not None
        return int(row[0])

    # --- text retention (storage milestone) -------------------------------------

    def database_now(self) -> datetime:
        """The database's own clock, which the removal trigger checks against."""
        row = self._conn.execute("select now()").fetchone()
        assert row is not None
        return row[0]

    def take_run_lock(self) -> None:
        """Take the lock a discovery run takes, or fail at once if a run holds it."""
        locked = self._conn.execute("select pg_try_advisory_lock(%s)", (RUN_LOCK_KEY,)).fetchone()
        if not locked or not locked[0]:
            raise RunInProgress("another run is writing to this database")

    def release_run_lock(self) -> None:
        released = self._conn.execute("select pg_advisory_unlock(%s)", (RUN_LOCK_KEY,)).fetchone()
        if not released or not released[0]:
            raise RunLockError(
                "the run lock was lost while text was being removed; connect directly or "
                "through a session pooler"
            )

    def text_counts(self, cutoff: datetime) -> TextCounts:
        from job_ledger.retention import TextCounts

        row = self._conn.execute(_COUNT_TEXTS, {"cutoff": cutoff}).fetchone()
        assert row is not None
        eligible, eligible_bytes, held, within, next_since, removed = row
        return TextCounts(
            eligible=int(eligible),
            eligible_bytes=int(eligible_bytes),
            held=int(held),
            within_window=int(within),
            next_since=next_since,
            removed_in_all=int(removed),
        )

    def remove_texts(self, *, cutoff: datetime, at: datetime, limit: int) -> RemovedTexts:
        from job_ledger.retention import RemovedTexts

        with self._conn.transaction():
            # The owner's shortlist must not land while the batch runs: the
            # batch would miss the new hold and remove the text (A74). SHARE
            # makes the owner's insert wait for this batch, and an insert not
            # yet committed makes this batch wait for it, so the hold check
            # below sees every hold. Readers are not blocked.
            self._conn.execute("lock table job_ledger.owner_status in share mode")
            rows = self._conn.execute(
                _REMOVE_TEXTS, {"cutoff": cutoff, "at": at, "limit": limit}
            ).fetchall()
            boards = sorted({board_id for board_id, status, _ in rows if status == "open"})
            forgotten = self._conn.execute(_FORGET_ETAGS, (boards,)).rowcount if boards else 0
        return RemovedTexts(
            postings=len(rows),
            bytes=sum(int(size) for _, _, size in rows),
            boards_etag_cleared=forgotten,
        )

    def vacuum_postings(self) -> None:
        """Make the removed text's space reusable. Plain VACUUM blocks no read or write."""
        # VACUUM cannot run inside a transaction block; this connection is in
        # autocommit mode. Never VACUUM FULL: it locks the table and needs room
        # for a whole copy.
        self._conn.execute("set statement_timeout = '10min'")
        try:
            self._conn.execute("vacuum (analyze) job_ledger.postings")
        finally:
            self._conn.execute("reset statement_timeout")

    def storage_sizes(self) -> StorageSizes:
        from job_ledger.retention import StorageSizes

        row = self._conn.execute(_SIZES).fetchone()
        assert row is not None
        return StorageSizes(
            database_bytes=int(row[0]), postings_bytes=int(row[1]), postings_toast_bytes=int(row[2])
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
            " etag = %s, etag_items = %s, etag_version = %s, stored_by = %s"
            " where board_id = %s",
            (
                at,
                at,
                record.vendor_company_name,
                validator.etag if validator else None,
                validator.items if validator else None,
                validator.version if validator else None,
                record.board.stored_by,
                board_id,
            ),
        )
