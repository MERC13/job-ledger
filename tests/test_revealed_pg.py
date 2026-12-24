"""Revealed boards against a real PostgreSQL (SPEC.md, A5 and A117 to A121)."""

from __future__ import annotations

from collections.abc import Collection
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from fakes import CountingClient, FakeSource, posting
from job_ledger.boards.links import BoardLink
from job_ledger.discovery.discovery import run_discovery
from job_ledger.discovery.results import RunReport
from job_ledger.migrate import migrate
from job_ledger.models import BoardConfig, ErrorKind, FetchError
from job_ledger.public_list import revealed
from job_ledger.public_list.second_source import MissRateSummary, run_miss_rate
from job_ledger.storage.store import PgStore
from scenario import (
    LIST_START,
    LIST_URL,
    LISTED,
    FakeList,
    list_entry,
    listed_intern,
    number,
    on_board,
    story_settings,
)
from test_owner_pg import scalar

pytestmark = pytest.mark.postgres

NEW = BoardConfig("New Co", "greenhouse", "NewCo")


@pytest.fixture
def conn(pg_conn: Any) -> Any:
    migrate(pg_conn)
    return pg_conn


def new_intern(of: int, **changes: Any) -> Any:
    values: dict[str, Any] = {"title": "Data Intern", "location": "Harbor City, CA"}
    values["locations"] = ("Harbor City, CA",)
    return posting(NEW, number(of), **{**values, **changes})


def daily(
    conn: Any,
    source: FakeSource,
    entries: Any,
    *,
    days: float = 0,
    boards: Any = (LISTED,),
    off: Collection[tuple[str, str, str]] = (),
) -> tuple[RunReport, MissRateSummary]:
    """One daily run: the owner's boards, the revealed ones, then the comparison."""
    moment = LIST_START + timedelta(days=days)
    prefs = story_settings().preferences
    known = {*(board.key for board in boards), *off}
    found: list[MissRateSummary] = []

    def check(run_id: int) -> None:
        found.append(
            run_miss_rate(
                conn=conn,
                run_id=run_id,
                url=LIST_URL,
                prefs=prefs,
                client_factory=lambda: FakeList(entries),
                user_agent="example-reader/1.0",
                now=lambda: moment + timedelta(minutes=5),
            )
        )

    result = run_discovery(
        list(boards),
        client=CountingClient(),
        store=PgStore(conn),
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=30,
        adapters={"greenhouse": source.adapter()},
        before_finish=check,
        sweep=revealed.boards_to_read(conn, known, prefs, moment),
    )
    return result, found[0]


def story() -> tuple[FakeSource, list[Any]]:
    """Ten interns on the owner's board and on the list, and two on a board nobody listed."""
    own = [listed_intern(n) for n in range(1, 11)]
    new = [new_intern(21), new_intern(23), posting(NEW, number(24), title="Office Manager")]
    entries = [list_entry(on_board(n)) for n in range(1, 11)]
    entries += [
        list_entry(on_board(21, "NewCo"), company_name="New Co", date_posted=1_790_000_200),
        list_entry(on_board(22, "newco"), company_name="Newco Inc.", date_posted=1_790_000_100),
        list_entry(on_board(41, "otherco"), title="Office Manager"),
    ]
    return FakeSource(boards={"listco": own, "NewCo": new}), entries


def board_row(conn: Any, key: str = "newco") -> Any:
    return conn.execute(
        "select b.token, c.name, b.origin, b.listed, b.revealed_at, b.api_host"
        " from job_ledger.boards b join job_ledger.companies c using (company_id)"
        " where b.token_key = %s",
        (key,),
    ).fetchone()


def stored(conn: Any) -> list[str]:
    query = """
        select p.external_id from job_ledger.open_postings p
        join job_ledger.boards b on b.board_id = p.board_id
        where b.token_key = 'newco' order by 1"""
    return [row[0] for row in conn.execute(query)]


def test_a_miss_reveals_its_board_and_the_next_run_reads_it(conn: Any) -> None:
    source, entries = story()
    first, found = daily(conn, source, entries)
    assert first.revealed is not None and first.revealed.records == ()
    assert (found.missed, found.missed_boards, found.revealed) == (2, 1, 1)
    # A role nobody wants reveals nothing.
    assert board_row(conn, "otherco") is None
    # Named as its newest entry writes it, and not read yet.
    at = LIST_START + timedelta(minutes=5)
    assert board_row(conn) == (
        "NewCo", "New Co", "public_list", False, at, "boards-api.greenhouse.io",
    )  # fmt: skip
    assert stored(conn) == []

    second, found = daily(conn, source, entries, days=1)
    assert second.revealed is not None
    (record,) = second.revealed.records
    assert (record.board.token, record.postings_seen, record.postings_not_stored) == ("NewCo", 2, 1)
    assert stored(conn) == [number(21), number(23)]
    assert board_row(conn)[3] is True
    # One miss is found; the other was not on the board, so it no longer counts.
    assert (found.missed, found.not_on_board, found.revealed) == (0, 1, 0)
    assert scalar(conn, "select count(*) from job_ledger.missed_postings") == 0


def test_a_revealed_board_counts_as_the_feeds_only_once_it_was_known_before_the_window(
    conn: Any,
) -> None:
    source, entries = story()
    _, first = daily(conn, source, entries)
    assert (first.estimate.n1, first.estimate.n2, first.estimate.m) == (10, 12, 10)
    _, second = daily(conn, source, entries, days=1)
    assert (second.estimate.n1, second.estimate.n2, second.estimate.m) == (10, 11, 10)
    # Listing it does not make the owner the one who found it.
    mine = BoardConfig("New Co", "greenhouse", "NewCo", index=2)
    result, third = daily(conn, source, entries, days=2, boards=(LISTED, mine))
    # Now read in full: the posting left out before was there all along.
    assert (result.records[1].postings_backlog, result.records[1].postings_new) == (1, 0)
    assert board_row(conn)[2] == "list" and board_row(conn)[4] is not None
    assert (third.estimate.n1, third.estimate.n2, third.estimate.m) == (10, 11, 10)
    _, later = daily(conn, source, entries, days=30, boards=(LISTED, mine))
    # Its two interns, and the one that was not on the list, count now.
    assert (later.estimate.n1, later.estimate.n2, later.estimate.m) == (12, 11, 11)


def test_the_views_keep_the_owners_list_apart(conn: Any) -> None:
    source, entries = story()
    daily(conn, source, entries)
    daily(conn, source, entries, days=1)
    totals = conn.execute(
        "select boards_listed, boards_recorded, boards_checked, postings_seen"
        " from job_ledger.run_totals where run_id = 2"
    ).fetchone()
    assert totals == (1, 1, 1, 10)
    found = conn.execute(
        "select boards_revealed, boards_recorded, boards_checked, postings_seen,"
        " postings_backlog, postings_not_stored from job_ledger.revealed_totals order by run_id"
    ).fetchall()
    assert found == [(0, 0, 0, 0, 0, 0), (1, 1, 1, 2, 2, 1)]
    companies = "select company_name from job_ledger.company_coverage where run_id = 2"
    assert conn.execute(companies).fetchall() == [(LISTED.company,)]


def test_the_company_list_has_the_last_word(conn: Any) -> None:
    source, entries = story()
    daily(conn, source, entries)
    result, _ = daily(conn, source, entries, days=1, off=[("greenhouse", "global", "newco")])
    assert result.revealed is not None and result.revealed.records == ()
    assert stored(conn) == []
    # Once the owner has listed a board, taking it out does not hand it to the sweep.
    mine = BoardConfig("New Co", "greenhouse", "NewCo", index=2)
    daily(conn, source, entries, days=2, boards=(LISTED, mine))
    assert len(stored(conn)) == 3
    result, found = daily(conn, source, entries, days=3)
    assert result.revealed is not None and result.revealed.records == ()
    assert (stored(conn), found.revealed) == ([], 0)


def test_a_board_that_is_gone_is_asked_for_again_after_a_week(conn: Any) -> None:
    source, entries = story()
    daily(conn, source, entries)
    source.boards["NewCo"] = FetchError(ErrorKind.NOT_FOUND, "no board has this name")
    counts = []
    for day in (1, 2, 7, 8.5):
        result, _ = daily(conn, source, entries, days=day)
        assert result.revealed is not None
        counts.append((len(result.revealed.records), result.revealed.gone))
    assert counts == [(1, 0), (0, 1), (0, 1), (1, 0)]
    # Any other failure is tried again the next day.
    source.boards["NewCo"] = FetchError(ErrorKind.NETWORK, "it failed")
    daily(conn, source, entries, days=16)
    result, _ = daily(conn, source, entries, days=17)
    assert result.revealed is not None and len(result.revealed.records) == 1


def test_a_board_that_is_gone_leaves_the_open_postings(conn: Any) -> None:
    source, entries = story()
    entries.append(list_entry(on_board(31, "oldco")))
    source.boards["oldco"] = []
    daily(conn, source, entries)
    daily(conn, source, entries, days=1)
    assert stored(conn) == [number(21), number(23)]
    source.boards["NewCo"] = FetchError(ErrorKind.NOT_FOUND, "no board has this name")
    daily(conn, source, entries, days=2)
    assert stored(conn) == [number(21), number(23)]
    # The next run reads the other board, and no longer this one.
    result, _ = daily(conn, source, entries, days=3)
    assert result.revealed is not None and len(result.revealed.records) == 1
    assert (stored(conn), board_row(conn)[3]) == ([], False)


def test_past_the_limit_the_boards_the_list_named_last_are_read(
    conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, entries = story()
    old = [list_entry(on_board(31, "oldco")), list_entry(on_board(32, "olderco"))]
    source.boards.update(oldco=[], olderco=[])
    daily(conn, source, [*entries, *old])
    daily(conn, source, [*entries, old[0]], days=1)
    prefs = story_settings().preferences
    at = LIST_START + timedelta(days=2)
    monkeypatch.setattr(revealed, "MAX_BOARDS", 2)
    sweep = revealed.boards_to_read(conn, (), prefs, at)
    assert {board.token for board in sweep.boards} == {"NewCo", "oldco"}
    assert (sweep.over_limit, sweep.gone) == (1, 0)


def test_only_a_name_the_company_list_could_hold_is_noted(conn: Any) -> None:
    found = [
        ("Path Co", BoardLink("greenhouse", "../../secrets")),
        ("Empty Co", BoardLink("greenhouse", "%")),
        ("Good Co", BoardLink("lever", "good.co", "eu")),
        ("Same Co", BoardLink("lever", "Good.Co", "eu")),
        ("Elsewhere Co", BoardLink("workday", "elsewhere")),
    ]
    assert revealed.reveal(conn, found, LIST_START) == 1
    row = conn.execute("select ats, region, token, company_name from job_ledger.boards").fetchall()
    assert row == [("lever", "eu", "good.co", "Good Co")]
    assert scalar(conn, "select count(*) from job_ledger.companies") == 1
    # A board already known adds nothing, not even the name a new entry gives it.
    renamed = [("Renamed Co", BoardLink("lever", "good.co", "eu"))]
    assert revealed.reveal(conn, renamed, LIST_START + timedelta(days=1)) == 0
    assert scalar(conn, "select count(*) from job_ledger.companies") == 1
    assert revealed.reveal(conn, [], LIST_START) == 0


def test_the_owners_postings_are_judged_before_revealed_ones(conn: Any) -> None:
    source, entries = story()
    daily(conn, source, entries)
    # The revealed board's postings are the newest of all.
    source.boards["NewCo"] = [
        new_intern(21, vendor_date=LIST_START + timedelta(hours=20)),
        new_intern(23, vendor_date=LIST_START + timedelta(hours=20)),
    ]
    daily(conn, source, entries, days=1)
    queue = list(PgStore(conn).decision_candidates(2, "version"))
    boards = [candidate.posting_id.split(":")[1] for candidate in queue]
    assert boards == ["listco"] * 10 + ["newco"] * 2
    # What a run finds new comes before what waited, wherever it was found.
    source.boards["NewCo"].append(new_intern(25))
    daily(conn, source, entries, days=2)
    queue = list(PgStore(conn).decision_candidates(3, "version"))
    assert queue[0].posting_id == f"greenhouse:newco:{number(25)}"
    assert [candidate.priority for candidate in queue] == [1] + [2] * 12
    # Nobody judged it, so the next day it is still new, and still first (A122).
    daily(conn, source, entries, days=3)
    queue = list(PgStore(conn).decision_candidates(4, "version"))
    assert queue[0].posting_id == f"greenhouse:newco:{number(25)}"
    assert [candidate.waiting for candidate in queue] == [False] + [True] * 12


def test_what_the_list_names_goes_before_the_owners_other_postings(conn: Any) -> None:
    # SPEC.md, A143. Intern 11 is on the owner's board alone, and the newest of all.
    source, entries = story()
    source.boards["listco"].append(listed_intern(11, vendor_date=LIST_START - timedelta(hours=1)))
    daily(conn, source, entries)
    daily(conn, source, entries, days=1)
    queue = [each.posting_id for each in PgStore(conn).decision_candidates(2, "version")]
    # The list's jobs on the owner's board, its job on a revealed one, then the rest.
    assert {each.split(":")[1] for each in queue[:10]} == {"listco"}
    assert queue[10:] == [
        f"greenhouse:newco:{number(21)}",
        f"greenhouse:listco:{number(11)}",
        f"greenhouse:newco:{number(23)}",
    ]


@pytest.mark.parametrize(
    "statement",
    [
        "update job_ledger.boards set origin = 'sweep'",
        "update job_ledger.boards set origin = 'public_list', revealed_at = null",
        "update job_ledger.runs set boards_revealed = -1",
        "insert into job_ledger.board_fetches (run_id, board_id, company_id, fetched_at, outcome,"
        " postings_seen, postings_not_stored) select 2, board_id, company_id, now(), 'ok', 1, 1"
        " from job_ledger.boards where token_key = 'listco'",
    ],
)
def test_the_database_refuses_what_no_run_writes(conn: Any, statement: str) -> None:
    source, entries = story()
    daily(conn, source, entries)
    conn.execute(
        "insert into job_ledger.runs (started_at, status, triggered_by, code_version,"
        " boards_listed) values (now(), 'running', 'test', 'test', 1)"
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(statement)
