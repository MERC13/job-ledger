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
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlsplit

import psycopg

from job_ledger.boards.links import board_from_link
from job_ledger.errors import ConfigError
from job_ledger.matching.preferences import Preferences, preferences_fingerprint
from job_ledger.matching.rules import rules_hash
from job_ledger.models import ErrorKind, FetchError
from job_ledger.public_list.compare import MISSED, compare
from job_ledger.public_list.entries import LIST_HOST, PublicList, parse_list
from job_ledger.public_list.estimate import Estimate
from job_ledger.public_list.revealed import reveal
from job_ledger.public_list.rows import (
    MARK_ENTRIES,
    WINDOW_START,
    insert_snapshot,
    keep_suiting,
    load_jobs,
    store_entries,
)
from job_ledger.web.host_rules import host_rules
from job_ledger.web.http import RobotsFile
from job_ledger.web.robots import RobotsPolicy, product_token

log = logging.getLogger(__name__)

URL_VARIABLE = "SECOND_SOURCE_URL"
# Jobs are pooled over this long and counted once (A19).
WINDOW = timedelta(days=28)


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


def read_list(client: ListClient, url: str, *, user_agent: str) -> PublicList:
    """Read the list once, as its host's robots.txt allows, or raise ``FetchError``."""
    rules = host_rules(LIST_HOST, client, product_token(user_agent))
    if rules.refusal is not None:
        raise rules.refusal
    return parse_list(client.get_json(url))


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
        insert_snapshot(conn, {"run_id": run_id, "computed_at": now(), "list_error": reason})
        return MissRateSummary(list_error=reason, requests_sent=client.requests_sent)
    finally:
        client.close()

    at = now()
    with conn.transaction():
        store_entries(conn, run_id, found, at)
        kept = keep_suiting(conn, run_id, found, prefs, at)
        row = conn.execute(WINDOW_START, {"since": at - WINDOW, "run_id": run_id}).fetchone()
        assert row is not None
        # The database answers in its session's time zone; the report writes UTC (A76).
        start: datetime = row[0].astimezone(UTC)
        feed, listed = load_jobs(conn, start)
        result = compare(feed, listed, prefs)
        conn.execute(
            MARK_ENTRIES,
            {
                "ids": [entry.entry_id for entry in listed],
                "states": [result.states[entry.entry_id] for entry in listed],
                "postings": [entry.posting_id for entry in listed],
            },
        )
        revealed = _reveal(conn, found, result.states, at)
        figures = result.estimate.figures
        outside_in_scope = sum(entry.in_scope(prefs) for entry in found.outside)
        insert_snapshot(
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
