"""The boards that the public list reveals, and which of their postings are stored (SPEC.md, A5).

The run that compares discovery with the public list notes each board that an
in-scope miss names (``reveal``). From the next run on, the daily sweep reads
those boards after the owner's (``boards_to_read``). Such a board holds
postings of every kind and nobody asked for it, so only the postings that the
free rules let through are stored (``store_rule``); the rest are counted.

The owner's company list has the last word: a board it names is the owner's,
and one it names with ``enabled = false`` is not read.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg
from psycopg.types.json import Jsonb

from job_ledger.boards import ADAPTERS
from job_ledger.boards.company_list import parse_boards
from job_ledger.boards.links import BoardLink
from job_ledger.discovery.state import Sweep
from job_ledger.errors import ConfigError
from job_ledger.matching.preferences import Preferences, preferences_fingerprint
from job_ledger.matching.rules import PostingText, first_failing_rule, rules_hash
from job_ledger.models import BoardConfig, Posting

# The most revealed boards one run reads, about 13 minutes of requests (A120).
MAX_BOARDS = 500
# A revealed board that is gone is asked for again only after this long.
GONE_FOR = timedelta(days=7)


@dataclass(frozen=True)
class StoreRule:
    """Which postings of a revealed board are stored, and what that choice depends on."""

    fingerprint: str
    wanted: Callable[[Posting], bool]


def store_rule(prefs: Preferences) -> StoreRule:
    """The free rules, reading the whole posting as matching does.

    The miss rate reads the title and the places alone (6.2). A posting that
    passes by those passes in full too, so the estimate loses none.
    """

    def wanted(posting: Posting) -> bool:
        text = PostingText(
            title=posting.title,
            employment_type=posting.employment_type,
            description=posting.description_text,
            location=posting.location,
            locations=posting.locations,
        )
        return first_failing_rule(text, prefs) is None

    parts = f"{preferences_fingerprint(prefs)} {rules_hash()}"
    return StoreRule(hashlib.sha256(parts.encode()).hexdigest(), wanted)


# A board that any list named before keeps its row, so one that the owner
# listed and took out again is not brought back.
_REVEAL = """
with new as (
    select n.* from jsonb_to_recordset(%(boards)s) as n (
        company text, ats text, region text, token text, token_key text, api_host text)
    where not exists (
        select 1 from job_ledger.boards b
        where b.ats = n.ats and b.region = n.region and b.token_key = n.token_key
    )
),
company as (
    insert into job_ledger.companies (name) select distinct company from new
    on conflict (name) do update set name = excluded.name
    returning company_id, name
)
insert into job_ledger.boards (
    ats, region, token, token_key, api_host, company_name, company_id, origin, revealed_at
)
select n.ats, n.region, n.token, n.token_key, n.api_host, n.company, c.company_id,
    'public_list', %(at)s
from new n
join company c on c.name = n.company
on conflict (ats, region, token_key) do nothing
"""


def reveal(conn: psycopg.Connection, found: Iterable[tuple[str, BoardLink]], at: datetime) -> int:
    """Note the boards that are not known yet, for the next run. Returns how many.

    ``found`` holds a company's name and its board's link, the best name for a
    board first. A name the company list could not hold is left out.
    """
    boards: dict[tuple[str, str, str], BoardConfig] = {}
    for company, link in found:
        entry = {"company": company, "ats": link.ats, "token": link.token, "region": link.region}
        try:
            (board,) = parse_boards({"board": [entry]})
        except ConfigError:
            continue
        boards.setdefault(board.key, board)
    rows = [
        {
            "company": board.company,
            "ats": board.ats,
            "region": board.region,
            "token": board.token,
            "token_key": board.token_key,
            "api_host": ADAPTERS[board.ats].api_host(board),
        }
        for board in boards.values()
        if board.ats in ADAPTERS
    ]
    return conn.execute(_REVEAL, {"boards": Jsonb(rows), "at": at}).rowcount


# The boards the public list named last come first, so what a full run leaves
# out is what the list has stopped naming.
_REVEALED = """
select b.company_name, b.ats, b.region, b.token,
    coalesce((
        select f.outcome = 'not_found' and f.fetched_at > %(gone_since)s
        from job_ledger.board_fetches f
        where f.board_id = b.board_id and f.requests_sent > 0
        order by f.fetched_at desc, f.run_id desc
        limit 1
    ), false)
from job_ledger.boards b
left join (
    select ats, region, token, max(last_listed_at) as last_listed_at
    from job_ledger.second_source_entries
    group by ats, region, token
) e on e.ats = b.ats and e.region = b.region and e.token = b.token_key
where b.origin = 'public_list'
order by e.last_listed_at desc nulls last, b.board_id
"""


def boards_to_read(
    conn: psycopg.Connection,
    listed: Collection[tuple[str, str, str]],
    prefs: Preferences,
    at: datetime,
) -> Sweep:
    """The revealed boards of a run that starts at ``at``, without those in ``listed``."""
    rule = store_rule(prefs)
    boards: list[BoardConfig] = []
    gone = 0
    for company, ats, region, token, is_gone in conn.execute(
        _REVEALED, {"gone_since": at - GONE_FOR}
    ):
        board = BoardConfig(company, ats, token, region, stored_by=rule.fingerprint)
        if board.key in listed or ats not in ADAPTERS:
            continue
        if is_gone:
            gone += 1
        else:
            boards.append(board)
    return Sweep(
        boards=_spread(boards[:MAX_BOARDS]),
        wanted=rule.wanted,
        gone=gone,
        over_limit=max(0, len(boards) - MAX_BOARDS),
    )


def _spread(boards: list[BoardConfig]) -> tuple[BoardConfig, ...]:
    """Mix the systems evenly and number the boards.

    Requests to one host are spaced out, so a run that turns from host to host
    spends the wait reading.
    """
    sizes = Counter(board.ats for board in boards)
    places: Counter[str] = Counter()
    order: list[tuple[float, BoardConfig]] = []
    for board in boards:
        order.append(((places[board.ats] + 0.5) / sizes[board.ats], board))
        places[board.ats] += 1
    order.sort(key=lambda item: item[0])
    return tuple(
        BoardConfig(board.company, board.ats, board.token, board.region, index, board.stored_by)
        for index, (_, board) in enumerate(order, start=1)
    )
