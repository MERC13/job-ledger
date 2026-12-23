"""The public list that discovery is checked against, and the estimated miss rate (SPEC.md, 6.2).

After the boards are read, the daily run reads one public list of openings
kept by other people, works out which posting each entry links to, and
compares the list with what the boards' feeds held. Entries are linked by the
posting's ID in the address alone, never by title. The list is a checker: no
posting is stored from it, and no page it links to is requested. A board it
reveals is read by later runs, from the board's own feed (revealed.py).

The entries that suit the preferences are also kept as they are, for the owner
to read on the site (A134): most are on systems this tool cannot read.

Log lines and the run's report hold counts only, never an entry.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import parse_qs, unquote, urlsplit

import psycopg
from psycopg.types.json import Jsonb

from job_ledger.boards.links import LinkError, board_from_link
from job_ledger.errors import ConfigError
from job_ledger.estimate import Estimate, estimate
from job_ledger.matching.preferences import Preferences, preferences_fingerprint
from job_ledger.matching.rules import PostingText, first_failing_rule, in_preferred_area, rules_hash
from job_ledger.models import ErrorKind, FetchError
from job_ledger.revealed import reveal
from job_ledger.text import squash
from job_ledger.web.host_rules import host_rules
from job_ledger.web.http import RobotsFile
from job_ledger.web.robots import RobotsPolicy, product_token

log = logging.getLogger(__name__)

URL_VARIABLE = "SECOND_SOURCE_URL"
# The list is a file in a public GitHub repository, read from this host alone.
LIST_HOST = "raw.githubusercontent.com"
# Jobs are pooled over this long and counted once (A19).
WINDOW = timedelta(days=28)
# A list with more unreadable entries than this has changed its format.
MAX_MALFORMED_SHARE = 0.1
# Longer texts in an entry are cut, and a longer address makes it unreadable.
MAX_TEXT = 300
MAX_URL = 2_000
MAX_LOCATIONS = 50

FOUND, MISSED, OUT_OF_SCOPE = "found", "missed", "out_of_scope"
NOT_ON_BOARD, CLOSED_BEFORE = "not_on_board", "closed_before"

# The list's sections, by the first word of the name each entry gives.
_KINDS = {
    "software": "software",
    "ai": "data",
    "data": "data",
    "quant": "quant",
    "quantitative": "quant",
    "hardware": "hardware",
    "product": "product",
}
OTHER_KIND = "other"
# What the list calls the degree a preference names.
_DEGREES = (
    ("bachelor", ("bachelor", "undergraduate")),
    ("master", ("master",)),
    ("phd", ("phd", "ph.d", "doctor")),
)

_REGIONAL_GREENHOUSE = re.compile(r"(?:job-)?boards\.[a-z]+\.greenhouse\.io")
_WEB = re.compile(r"https?://", re.IGNORECASE)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_NUMBER = re.compile(r"[0-9]{4,20}")
_ID_SHAPES = {"greenhouse": _NUMBER, "lever": _UUID, "ashby": _UUID}
# Company pages that show a board's posting name it in one of these.
_ID_PARAMETERS = {"gh_jid": "greenhouse", "ashby_jid": "ashby"}


@dataclass(frozen=True)
class PostingLink:
    """The posting an address names. ``token`` is None when it does not say whose board."""

    ats: str
    region: str
    token: str | None
    external_id: str


@dataclass(frozen=True)
class Entry:
    """One entry of the list, cleaned."""

    entry_id: str
    url: str = field(repr=False)
    company: str = field(repr=False)
    title: str = field(repr=False)
    locations: tuple[str, ...] = field(repr=False)
    listed: bool
    posted_at: datetime | None
    # What the list says besides; empty where it says nothing.
    category: str = ""
    terms: tuple[str, ...] = ()
    degrees: tuple[str, ...] = ()

    def in_scope(self, prefs: Preferences) -> bool:
        return in_scope(self.title, None, self.locations, prefs)

    @property
    def kind(self) -> str:
        words = re.findall(r"[a-z]+", self.category.lower())
        return _KINDS.get(words[0], OTHER_KIND) if words else OTHER_KIND

    def suits(self, prefs: Preferences) -> bool:
        """Whether the owner should see it: in scope, and for their season and degree.

        An entry that names no season or no degree is kept, as a wrong guess
        would hide it.
        """
        return (
            self.in_scope(prefs)
            and _names_one_of(self.terms, prefs.seasons)
            and _names_one_of(self.degrees, _degree_words(prefs))
        )


@dataclass(frozen=True)
class PublicList:
    """One read of the list: the entries it lists now, sorted by where they lead."""

    in_reach: tuple[tuple[Entry, PostingLink], ...]
    # On a system that is not read, or on a company's own site.
    outside: tuple[Entry, ...]
    # On a system that is read, with an address that names no posting.
    unlinked: tuple[Entry, ...]
    malformed: int

    @property
    def listed(self) -> int:
        return len(self.in_reach) + len(self.outside) + len(self.unlinked)


@dataclass(frozen=True)
class FeedJob:
    """A stored posting that was open at some time in the window."""

    posting_id: str
    # Copies of one job on a board share it (A9).
    job: tuple[Any, ...]
    title: str = field(repr=False)
    location: str | None = field(repr=False)
    locations: tuple[str, ...] = field(repr=False)
    # On a board the owner's list named first, or revealed before the window.
    own: bool


@dataclass(frozen=True)
class ListedJob:
    """An entry the list held at some time in the window, and what is stored about it."""

    entry_id: str
    link: PostingLink
    title: str = field(repr=False)
    locations: tuple[str, ...] = field(repr=False)
    posting_id: str | None
    # Its board was read completely in the window.
    board_read: bool


@dataclass(frozen=True)
class Comparison:
    estimate: Estimate
    not_on_board: int
    missed: int
    missed_boards: int
    states: Mapping[str, str] = field(repr=False)


@dataclass(frozen=True)
class MissRateSummary:
    """What the run's report says about the list and the estimate. Counts only."""

    skipped_because: str | None = None
    list_error: str | None = None
    requests_sent: int = 0
    listed: int = 0
    in_reach: int = 0
    outside: int = 0
    outside_in_scope: int = 0
    unlinked: int = 0
    malformed: int = 0
    window_start: datetime | None = None
    window_end: datetime | None = None
    not_on_board: int = 0
    missed: int = 0
    missed_boards: int = 0
    # Boards not known before, which the next run reads (A5).
    revealed: int = 0
    estimate: Estimate | None = None

    @classmethod
    def skipped(cls, reason: str) -> MissRateSummary:
        return cls(skipped_because=reason)


def _names_one_of(stated: Sequence[str], wanted: Sequence[str]) -> bool:
    said = [
        text.lower() for text in stated if re.sub(r"[^a-z]", "", text.lower()) not in ("", "na")
    ]
    return not said or not wanted or any(want.lower() in text for want in wanted for text in said)


def _degree_words(prefs: Preferences) -> tuple[str, ...]:
    level = str(prefs.data.get("education", {}).get("degree_level", "")).lower()
    return tuple(listed for listed, names in _DEGREES if any(name in level for name in names))


class ListClient(Protocol):
    """What reading the list needs from the HTTP client."""

    @property
    def requests_sent(self) -> int: ...

    def get_json(self, url: str) -> Any: ...

    def get_robots_txt(self, host: str) -> RobotsFile: ...

    def set_min_interval(self, host: str, seconds: float) -> None: ...

    def set_robots_policy(self, host: str, policy: RobotsPolicy) -> None: ...

    def close(self) -> None: ...


def url_from_env(environ: Mapping[str, str]) -> str | None:
    """The list's address, or None when it is not set. A wrong one stops the run early."""
    url = environ.get(URL_VARIABLE, "").strip()
    if not url:
        return None
    try:
        parts = urlsplit(url)
        fits = (
            parts.scheme == "https"
            and parts.netloc.lower() == LIST_HOST
            and parts.path.endswith(".json")
            and not parts.query
            and not parts.fragment
        )
    except ValueError:
        fits = False
    if not fits:
        raise ConfigError(
            f"{URL_VARIABLE} must be the address of a .json file on https://{LIST_HOST}/"
        )
    return url


# --- the list ---------------------------------------------------------------------


def posting_from_link(link: str) -> PostingLink | None:
    """The posting an address names, or None when it leads outside the systems that are read.

    Raises ``LinkError`` for an address on one of those systems that names no
    posting. A company's own page that shows a board's posting names its ID
    (``gh_jid``, ``ashby_jid``) but not the board; the ID alone is enough,
    because these systems never give one ID to two postings.
    """
    try:
        parts = urlsplit(link)
        host = (parts.hostname or "").lower().rstrip(".")
        path = [unquote(part) for part in parts.path.split("/") if part]
        query = parse_qs(parts.query)
    except ValueError:
        return None
    if _REGIONAL_GREENHOUSE.fullmatch(host):
        return None  # Greenhouse's regional hosts, such as the EU's, are not read yet.
    try:
        board = board_from_link(link)
    except LinkError:
        for name, ats in _ID_PARAMETERS.items():
            if name in query:
                return PostingLink(ats, "global", None, _shaped(ats, query[name][:1]))
        if host.endswith(".greenhouse.io") and path[:1] == ["embed"]:
            # An application form's own address, without the board's name.
            return PostingLink(
                "greenhouse", "global", None, _shaped("greenhouse", query.get("token", []))
            )
        if host.endswith((".greenhouse.io", ".lever.co", ".ashbyhq.com")):
            raise
        return None
    if not board.supported:
        return None
    # The board's name can look like an ID too, so the ID is looked for after it.
    names = [part for part in path if part.lower() != board.token.lower()]
    values = [*names, *query.get("token", []), *query.get("gh_jid", [])]
    # An address can hide a character, such as %00, that the database refuses.
    token = squash(board.token).lower()
    if not token:
        raise LinkError("this address names no board")
    return PostingLink(board.ats, board.region, token, _shaped(board.ats, values))


def _shaped(ats: str, values: Iterable[str]) -> str:
    """The first value that has the shape of the system's posting IDs."""
    for value in values:
        if _ID_SHAPES[ats].fullmatch(value.strip().lower()):
            return value.strip().lower()
    raise LinkError("this address names no posting")


def parse_list(data: Any) -> PublicList:
    """Check and sort the list's entries, or raise ``FetchError`` when it is not one."""
    if not isinstance(data, list) or not data:
        raise FetchError(ErrorKind.INVALID_RESPONSE, "the list is not a list of entries")
    entries: dict[str, Entry] = {}
    malformed = 0
    for item in data:
        entry = _entry(item)
        if entry is None or entry.entry_id in entries:
            malformed += 1
        else:
            entries[entry.entry_id] = entry
    if malformed > MAX_MALFORMED_SHARE * len(data):
        raise FetchError(
            ErrorKind.INVALID_RESPONSE,
            f"{malformed} of the list's {len(data)} entries cannot be read, so its format "
            "has probably changed",
        )
    in_reach, outside, unlinked = [], [], []
    for entry in entries.values():
        if not entry.listed:
            continue
        try:
            link = posting_from_link(entry.url)
        except LinkError:
            unlinked.append(entry)
            continue
        if link is None:
            outside.append(entry)
        else:
            in_reach.append((entry, link))
    return PublicList(tuple(in_reach), tuple(outside), tuple(unlinked), malformed)


def _entry(item: Any) -> Entry | None:
    if not isinstance(item, dict):
        return None
    texts = [item.get(name) for name in ("id", "url", "company_name", "title")]
    flags = [item.get(name) for name in ("active", "is_visible")]
    locations = item.get("locations")
    if (
        not all(isinstance(text, str) and squash(text) for text in texts)
        or not all(isinstance(flag, bool) for flag in flags)
        or not isinstance(locations, list)
        or not all(isinstance(place, str) for place in locations)
    ):
        return None
    entry_id, url, company, title = (squash(text) for text in texts)
    if len(entry_id) > MAX_TEXT or len(url) > MAX_URL or not _WEB.match(url):
        return None
    return Entry(
        entry_id=entry_id,
        url=url,
        company=company[:MAX_TEXT],
        title=title[:MAX_TEXT],
        locations=tuple(squash(place)[:MAX_TEXT] for place in locations[:MAX_LOCATIONS]),
        # What the list no longer shows is not listed, whatever else it says.
        listed=all(flags),
        posted_at=_moment(item.get("date_posted")),
        category=_words([item.get("category")])[0],
        terms=_words(item.get("terms")),
        degrees=_words(item.get("degrees")),
    )


def _words(values: Any) -> tuple[str, ...]:
    """Short texts the list may leave out or change: anything else reads as empty."""
    if not isinstance(values, list):
        return ()
    return tuple(squash(v)[:MAX_TEXT] if isinstance(v, str) else "" for v in values[:MAX_LOCATIONS])


def _moment(seconds: Any) -> datetime | None:
    if isinstance(seconds, bool) or not isinstance(seconds, int | float):
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (ValueError, OverflowError, OSError):
        return None


def read_list(client: ListClient, url: str, *, user_agent: str) -> PublicList:
    """Read the list once, as its host's robots.txt allows, or raise ``FetchError``."""
    rules = host_rules(LIST_HOST, client, product_token(user_agent))
    if rules.refusal is not None:
        raise rules.refusal
    return parse_list(client.get_json(url))


# --- the comparison ---------------------------------------------------------------


def in_scope(
    title: str, location: str | None, locations: Sequence[str], prefs: Preferences
) -> bool:
    """The scope rule of both ways of looking: the free rules, reading no more than the list has."""
    text = PostingText(title=title, location=location, locations=tuple(locations))
    return first_failing_rule(text, prefs, title_only=True) is None


def compare(feed: Sequence[FeedJob], listed: Sequence[ListedJob], prefs: Preferences) -> Comparison:
    """Count the jobs each way found, and say what became of every entry.

    An entry whose posting is stored is judged by the stored title and
    places, so one job never passes the scope rule for one way and fails it
    for the other. An entry is left out of the count when its board was read
    and did not have it: the job was gone, or hidden from the feed.
    """
    wanted = {
        job.posting_id: job
        for job in feed
        if in_scope(job.title, job.location, job.locations, prefs)
    }
    open_ids = {job.posting_id for job in feed}
    by_feeds = {job.job for job in wanted.values() if job.own}
    by_list: set[tuple[Any, ...]] = set()
    states: dict[str, str] = {}
    boards: set[tuple[str, str, str]] = set()
    missed: set[tuple[Any, ...]] = set()
    not_on_board: set[tuple[Any, ...]] = set()
    for entry in listed:
        key: tuple[Any, ...] = (entry.link.ats, entry.link.external_id)
        if entry.posting_id is not None:
            if entry.posting_id not in open_ids:
                state = CLOSED_BEFORE
            elif entry.posting_id not in wanted:
                state = OUT_OF_SCOPE
            else:
                state = FOUND
                by_list.add(wanted[entry.posting_id].job)
        elif not in_scope(entry.title, None, entry.locations, prefs):
            state = OUT_OF_SCOPE
        elif entry.board_read:
            state = NOT_ON_BOARD
            not_on_board.add(key)
        else:
            state = MISSED
            missed.add(key)
            by_list.add(key)
            if entry.link.token is not None:
                boards.add((entry.link.ats, entry.link.region, entry.link.token))
        states[entry.entry_id] = state
    return Comparison(
        estimate(len(by_feeds), len(by_list), len(by_feeds & by_list)),
        not_on_board=len(not_on_board),
        missed=len(missed),
        missed_boards=len(boards),
        states=states,
    )


# --- storage ----------------------------------------------------------------------

_STORE_ENTRIES = """
insert into job_ledger.second_source_entries
    (entry_id, url, company_name, title, locations, ats, region, token, external_id, posted_at,
     first_listed_at, last_listed_at, last_run_id)
select e.entry_id, e.url, e.company_name, e.title, e.locations, e.ats, e.region, e.token,
    e.external_id, e.posted_at, %(at)s, %(at)s, %(run_id)s
from jsonb_to_recordset(%(entries)s) as e (
    entry_id text, url text, company_name text, title text, locations jsonb, ats text,
    region text, token text, external_id text, posted_at timestamptz)
on conflict (entry_id) do update
set url = excluded.url, company_name = excluded.company_name, title = excluded.title,
    locations = excluded.locations, ats = excluded.ats, region = excluded.region,
    token = excluded.token, external_id = excluded.external_id, posted_at = excluded.posted_at,
    last_listed_at = greatest(job_ledger.second_source_entries.last_listed_at,
                              excluded.last_listed_at),
    last_run_id = excluded.last_run_id
"""
# The window never starts before the list was first read: what closed earlier
# could only have been found one way.
_WINDOW_START = """
select greatest(%(since)s, coalesce(
    (select min(r.started_at) from job_ledger.miss_rate_snapshots s
        join job_ledger.runs r on r.run_id = s.run_id where s.list_error is null),
    (select r.started_at from job_ledger.runs r where r.run_id = %(run_id)s)))
"""
# A posting still open counts even when its board was last read before the
# window began, as after two runs within six hours.
_FEED_JOBS = """
select p.posting_id, p.board_id, p.group_key, p.title, p.location, p.locations,
    b.revealed_at is null or b.revealed_at < %(start)s
from job_ledger.postings p
join job_ledger.boards b on b.board_id = p.board_id
where (p.status = 'open' and b.listed) or p.last_seen_at >= %(start)s
"""
_LISTED_JOBS = """
select e.entry_id, e.ats, e.region, e.token, e.external_id, e.title, e.locations, p.posting_id,
    exists (
        select 1 from job_ledger.boards b
        where b.ats = e.ats and b.region = e.region and b.token_key = e.token
            and b.last_read_at >= %(start)s
    )
from job_ledger.second_source_entries e
left join lateral (
    select p.posting_id
    from job_ledger.boards b
    join job_ledger.postings p on p.board_id = b.board_id and p.external_id = e.external_id
    where b.ats = e.ats
        and (e.token is null or (b.region = e.region and b.token_key = e.token))
    order by p.status = 'open' desc, p.posting_id
    limit 1
) p on true
where e.last_listed_at >= %(start)s
order by e.entry_id
"""
_MARK_ENTRIES = """
update job_ledger.second_source_entries e
set state = n.state, posting_id = n.posting_id
from unnest(%(ids)s::text[], %(states)s::text[], %(postings)s::text[])
    as n (entry_id, state, posting_id)
where e.entry_id = n.entry_id
    and (e.state is distinct from n.state or e.posting_id is distinct from n.posting_id)
"""


def _insert_snapshot(conn: psycopg.Connection, values: Mapping[str, Any]) -> None:
    names = list(values)
    conn.execute(
        f"insert into job_ledger.miss_rate_snapshots ({', '.join(names)})"
        f" values ({', '.join(f'%({name})s' for name in names)})",
        values,
    )


def _store(conn: psycopg.Connection, run_id: int, found: PublicList, at: datetime) -> None:
    rows = [
        {
            "entry_id": entry.entry_id,
            "url": entry.url,
            "company_name": entry.company,
            "title": entry.title,
            "locations": list(entry.locations),
            "ats": link.ats,
            "region": link.region,
            "token": link.token,
            "external_id": link.external_id,
            "posted_at": entry.posted_at.isoformat() if entry.posted_at else None,
        }
        for entry, link in found.in_reach
    ]
    conn.execute(_STORE_ENTRIES, {"entries": Jsonb(rows), "at": at, "run_id": run_id})


_KEEP_JOBS = """
insert into job_ledger.listed_jobs
    (entry_id, url, company_name, title, locations, kind, preferred_location, posted_at,
     first_listed_at, last_listed_at, last_run_id)
select e.entry_id, e.url, e.company_name, e.title, e.locations, e.kind, e.preferred_location,
    e.posted_at, %(at)s, %(at)s, %(run_id)s
from jsonb_to_recordset(%(entries)s) as e (
    entry_id text, url text, company_name text, title text, locations jsonb, kind text,
    preferred_location boolean, posted_at timestamptz)
on conflict (entry_id) do update
set url = excluded.url, company_name = excluded.company_name, title = excluded.title,
    locations = excluded.locations, kind = excluded.kind,
    preferred_location = excluded.preferred_location, posted_at = excluded.posted_at,
    last_listed_at = greatest(job_ledger.listed_jobs.last_listed_at, excluded.last_listed_at),
    last_run_id = excluded.last_run_id
"""


def _keep(
    conn: psycopg.Connection, run_id: int, found: PublicList, prefs: Preferences, at: datetime
) -> int:
    """Store the entries that suit the owner, whatever system they are on (A134)."""
    entries = [entry for entry, _ in found.in_reach] + [*found.outside, *found.unlinked]
    rows = [
        {
            "entry_id": entry.entry_id,
            "url": entry.url,
            "company_name": entry.company,
            "title": entry.title,
            "locations": list(entry.locations),
            "kind": entry.kind,
            "preferred_location": in_preferred_area(
                PostingText(title=entry.title, location=None, locations=entry.locations), prefs
            ),
            "posted_at": entry.posted_at.isoformat() if entry.posted_at else None,
        }
        for entry in entries
        if entry.suits(prefs)
    ]
    conn.execute(_KEEP_JOBS, {"entries": Jsonb(rows), "at": at, "run_id": run_id})
    return len(rows)


def _load(conn: psycopg.Connection, start: datetime) -> tuple[list[FeedJob], list[ListedJob]]:
    feed = [
        FeedJob(
            posting_id=posting_id,
            job=("board", board_id, group_key) if group_key else ("posting", posting_id),
            title=title,
            location=location,
            locations=tuple(locations),
            own=own,
        )
        for posting_id, board_id, group_key, title, location, locations, own in conn.execute(
            _FEED_JOBS, {"start": start}
        )
    ]
    listed = [
        ListedJob(
            entry_id=entry_id,
            link=PostingLink(ats, region, token, external_id),
            title=title,
            locations=tuple(locations),
            posting_id=posting_id,
            board_read=board_read,
        )
        for (
            entry_id, ats, region, token, external_id, title, locations, posting_id, board_read,
        ) in conn.execute(_LISTED_JOBS, {"start": start})
    ]  # fmt: skip
    return feed, listed


def _reveal(
    conn: psycopg.Connection, found: PublicList, states: Mapping[str, str], at: datetime
) -> int:
    """Note the boards of the misses listed now, each under the name its newest entry gives."""
    missed = [
        entry
        for entry, link in found.in_reach
        if link.token is not None and states[entry.entry_id] == MISSED
    ]
    missed.sort(key=lambda entry: entry.entry_id)
    missed.sort(key=lambda entry: entry.posted_at or datetime.min.replace(tzinfo=UTC), reverse=True)
    # The address, unlike the stored link, keeps the board's name as written.
    return reveal(conn, [(entry.company, board_from_link(entry.url)) for entry in missed], at)


def run_miss_rate(
    *,
    conn: psycopg.Connection,
    run_id: int,
    url: str,
    prefs: Preferences,
    client_factory: Callable[[], ListClient],
    user_agent: str,
    now: Callable[[], datetime],
) -> MissRateSummary:
    """Read the list, compare it with the feeds and store the estimate, once per run.

    A list that cannot be read is recorded and reported, and never fails the
    run: the boards were read all the same.
    """
    client = client_factory()
    try:
        found = read_list(client, url, user_agent=user_agent)
    except FetchError as error:
        reason = f"{error.kind.value}: {error.detail}"
        if error.kind is ErrorKind.NOT_FOUND:
            reason = f"{error.kind.value}: no file exists at {URL_VARIABLE}"
        log.warning("the public list could not be read; no miss rate this run")
        _insert_snapshot(conn, {"run_id": run_id, "computed_at": now(), "list_error": reason})
        return MissRateSummary(list_error=reason, requests_sent=client.requests_sent)
    finally:
        client.close()

    at = now()
    with conn.transaction():
        _store(conn, run_id, found, at)
        kept = _keep(conn, run_id, found, prefs, at)
        row = conn.execute(_WINDOW_START, {"since": at - WINDOW, "run_id": run_id}).fetchone()
        assert row is not None
        # The database answers in its session's time zone; the report writes UTC (A76).
        start: datetime = row[0].astimezone(UTC)
        feed, listed = _load(conn, start)
        result = compare(feed, listed, prefs)
        conn.execute(
            _MARK_ENTRIES,
            {
                "ids": [entry.entry_id for entry in listed],
                "states": [result.states[entry.entry_id] for entry in listed],
                "postings": [entry.posting_id for entry in listed],
            },
        )
        revealed = _reveal(conn, found, result.states, at)
        figures = result.estimate.figures
        outside_in_scope = sum(entry.in_scope(prefs) for entry in found.outside)
        _insert_snapshot(
            conn,
            {
                "run_id": run_id,
                "computed_at": at,
                "entries_listed": found.listed,
                "entries_in_reach": len(found.in_reach),
                "entries_outside": len(found.outside),
                "outside_in_scope": outside_in_scope,
                "entries_unlinked": len(found.unlinked),
                "entries_malformed": found.malformed,
                "window_start": start,
                "n1": result.estimate.n1,
                "n2": result.estimate.n2,
                "m": result.estimate.m,
                "not_on_board": result.not_on_board,
                "missed": result.missed,
                "missed_boards": result.missed_boards,
                "status": result.estimate.status,
                **(vars(figures) if figures else {}),
                "preferences_fingerprint": preferences_fingerprint(prefs),
                "rules_hash": rules_hash(),
            },
        )
    log.info("miss rate: %s", dict(Counter(result.states.values())))
    log.info("the list's jobs that suit the preferences: %d", kept)
    return MissRateSummary(
        requests_sent=client.requests_sent,
        listed=found.listed,
        in_reach=len(found.in_reach),
        outside=len(found.outside),
        outside_in_scope=outside_in_scope,
        unlinked=len(found.unlinked),
        malformed=found.malformed,
        window_start=start,
        window_end=at,
        not_on_board=result.not_on_board,
        missed=result.missed,
        missed_boards=result.missed_boards,
        revealed=revealed,
        estimate=result.estimate,
    )
