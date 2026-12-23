"""The public list's rows in PostgreSQL: its entries, the jobs kept for the site, and the snapshots."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from job_ledger.matching.preferences import Preferences
from job_ledger.matching.rules import PostingText, in_preferred_area
from job_ledger.public_list.compare import FeedJob, ListedJob
from job_ledger.public_list.entries import PostingLink, PublicList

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
WINDOW_START = """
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
MARK_ENTRIES = """
update job_ledger.second_source_entries e
set state = n.state, posting_id = n.posting_id
from unnest(%(ids)s::text[], %(states)s::text[], %(postings)s::text[])
    as n (entry_id, state, posting_id)
where e.entry_id = n.entry_id
    and (e.state is distinct from n.state or e.posting_id is distinct from n.posting_id)
"""


def insert_snapshot(conn: psycopg.Connection, values: Mapping[str, Any]) -> None:
    names = list(values)
    conn.execute(
        f"insert into job_ledger.miss_rate_snapshots ({', '.join(names)})"
        f" values ({', '.join(f'%({name})s' for name in names)})",
        values,
    )


def store_entries(conn: psycopg.Connection, run_id: int, found: PublicList, at: datetime) -> None:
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


def keep_suiting(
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


def load_jobs(conn: psycopg.Connection, start: datetime) -> tuple[list[FeedJob], list[ListedJob]]:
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
