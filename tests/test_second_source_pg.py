"""The public list and the estimate against a real PostgreSQL (SPEC.md, 6.2)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

import scenario
from job_ledger.migrate import migrate
from job_ledger.models import ErrorKind, FetchError
from job_ledger.public_list import second_source
from scenario import LIST_START, compare_once, list_entry, listed_intern, number, on_board
from test_owner_pg import scalar
from test_prep_pg import rows

pytestmark = pytest.mark.postgres

UUID = "22222222-aaaa-4bbb-8ccc-000000000001"
ENTRIES, SNAPSHOTS = "second_source_entries", "miss_rate_snapshots"


@pytest.fixture
def conn(pg_conn: Any) -> Any:
    migrate(pg_conn)
    return pg_conn


def test_the_window_is_reported_in_utc_whatever_the_databases_time_zone(conn: Any) -> None:
    conn.execute("set timezone to 'America/Los_Angeles'")
    summary = scenario.miss_story(conn)
    assert summary.window_start.isoformat() == LIST_START.isoformat()


def states(conn: Any) -> dict[str, str | None]:
    return {
        row[0]: row[1]
        for row in conn.execute("select url, state from job_ledger.second_source_entries")
    }


def test_a_run_compares_the_list_with_the_boards(conn: Any) -> None:
    feed = [
        *(listed_intern(n) for n in range(1, 10)),
        # Two copies of one job, and a role outside the scope rule.
        listed_intern(10, group_key="g"),
        listed_intern(11, group_key="g"),
        listed_intern(12, title="Software Engineer"),
    ]
    page = f"https://careers.example.com/open?gh_jid={number(8)}"
    entries = [
        *(list_entry(on_board(n)) for n in range(1, 8)),
        list_entry(page),
        list_entry(on_board(10)),
        list_entry(on_board(11)),
        list_entry(on_board(12)),
        list_entry(on_board(13)),  # Not in the feed, though its board was read.
        list_entry(on_board(21, "newco"), title="Data Intern", date_posted=1_790_000_100),
        list_entry(on_board(22, "newco")),
        list_entry(on_board(23, "otherco"), title="Data Engineer"),
        list_entry(on_board(24, "otherco"), active=False),
        list_entry("https://jobs.example.com/roles/1"),
        list_entry("https://jobs.example.com/roles/2", locations=["Paris, France"]),
        list_entry("https://jobs.ashbyhq.com/exampleco"),
    ]
    summary = compare_once(conn, feed, entries)
    # Feed: nine jobs and the copied one. List: 1 to 8, the copied one, 21 and 22.
    assert summary.estimate is not None and summary.estimate.figures is not None
    assert (summary.estimate.n1, summary.estimate.n2, summary.estimate.m) == (10, 11, 9)
    assert (summary.missed, summary.missed_boards, summary.not_on_board) == (2, 1, 1)
    assert (summary.listed, summary.in_reach, summary.outside, summary.unlinked) == (18, 15, 2, 1)
    assert (summary.outside_in_scope, summary.requests_sent) == (1, 2)

    (row,) = rows(conn, SNAPSHOTS, "run_id")
    assert (row["n1"], row["n2"], row["m"], row["status"]) == (10, 11, 9, "estimated")
    assert row["missed_by_feeds"] == pytest.approx(summary.estimate.figures.missed_by_feeds)
    assert row["entries_outside"] == 2 and row["outside_in_scope"] == 1
    assert row["computed_at"] == LIST_START + timedelta(minutes=5)
    # The list's first read: the window starts with this run.
    assert row["window_start"] == LIST_START == summary.window_start

    found = states(conn)
    assert len(found) == 15
    assert found[page] == found[on_board(1)] == found[on_board(11)] == "found"
    assert found[on_board(12)] == found[on_board(23, "otherco")] == "out_of_scope"
    assert found[on_board(13)] == "not_on_board"
    linked = scalar(
        conn, "select posting_id from job_ledger.second_source_entries where url = %s", page
    )
    assert linked == f"greenhouse:listco:{number(8)}"

    # The owner's list of concrete misses: the newest first, with its link.
    missed = conn.execute(
        "select title, url, token, posted_on is not null from job_ledger.missed_postings"
    ).fetchall()
    assert missed == [
        ("Data Intern", on_board(21, "newco"), "newco", True),
        ("Software Engineering Intern", on_board(22, "newco"), "newco", True),
    ]


def test_too_few_found_both_ways_stores_the_counts_alone(conn: Any) -> None:
    feed = [listed_intern(n) for n in range(1, 10)]
    summary = compare_once(conn, feed, [list_entry(on_board(n)) for n in range(1, 7)])
    assert summary.estimate.status == "not_enough_data"
    summary = compare_once(conn, feed, [list_entry(on_board(21, "newco"))], days=40)
    assert summary.estimate.status == "not_estimable"
    for row in rows(conn, SNAPSHOTS, "run_id"):
        assert row["missed_by_feeds"] is None and row["total"] is None and row["n1"] == 9


def test_jobs_are_pooled_over_28_days_and_counted_once(conn: Any) -> None:
    every = [listed_intern(n) for n in range(1, 11)]
    entries = [list_entry(on_board(n)) for n in range(1, 11)]
    compare_once(conn, every, entries)
    # Posting 1 closes and leaves the list; 2 closes and stays on the list.
    later = compare_once(conn, every[2:], entries[1:], days=10)
    assert later.window_start == LIST_START
    assert (later.estimate.n1, later.estimate.n2, later.estimate.m) == (10, 10, 10)
    # After the window both have left the count, whatever the list still says.
    last = compare_once(conn, every[2:], entries[1:], days=39)
    assert last.window_start == LIST_START + timedelta(days=11, minutes=5)
    assert (last.estimate.n1, last.estimate.n2, last.estimate.m) == (8, 8, 8)
    assert states(conn)[on_board(2)] == "closed_before"
    row = conn.execute(
        "select first_listed_at, last_listed_at from job_ledger.second_source_entries"
        " where url = %s",
        (on_board(3),),
    ).fetchone()
    assert row == (LIST_START + timedelta(minutes=5), LIST_START + timedelta(days=39, minutes=5))


def test_a_board_revealed_before_the_window_joins_the_feeds(conn: Any) -> None:
    feed = [listed_intern(n) for n in range(1, 11)]
    entries = [list_entry(on_board(n)) for n in range(1, 11)]
    compare_once(conn, feed, entries)
    conn.execute(
        "update job_ledger.boards set origin = 'public_list', revealed_at = %s",
        (LIST_START + timedelta(days=1),),
    )
    second = compare_once(conn, feed, entries, days=2)
    assert (second.estimate.n1, second.estimate.n2, second.estimate.m) == (0, 10, 0)
    assert set(states(conn).values()) == {"found"} and second.missed == 0
    third = compare_once(conn, feed, entries, days=31)
    assert (third.estimate.n1, third.estimate.m) == (10, 10)


def test_an_open_posting_counts_though_an_earlier_run_read_its_board(conn: Any) -> None:
    """Two runs within six hours: the second reads no board, and nothing is lost."""
    feed = [listed_intern(n) for n in range(1, 11)]
    compare_once(conn, feed, FetchError(ErrorKind.TIMEOUT, "no answer in time"))
    summary = compare_once(conn, [], [list_entry(on_board(n)) for n in range(1, 11)], days=0.1)
    assert summary.window_start == LIST_START + timedelta(days=0.1)
    assert (summary.estimate.n1, summary.estimate.m) == (10, 10)


def test_a_miss_is_found_once_its_board_is_read(conn: Any) -> None:
    feed = [listed_intern(n) for n in range(1, 10)]
    entries = [list_entry(on_board(n)) for n in range(1, 11)]
    compare_once(conn, feed, entries)
    assert states(conn)[on_board(10)] == "not_on_board"
    compare_once(conn, [*feed, listed_intern(10)], entries, days=1)
    assert states(conn)[on_board(10)] == "found"


def test_a_board_not_read_for_the_whole_window_says_nothing_about_an_entry(conn: Any) -> None:
    entries = [list_entry(on_board(1))]
    compare_once(conn, [listed_intern(2)], entries)
    assert states(conn)[on_board(1)] == "not_on_board"
    down = FetchError(ErrorKind.HTTP_ERROR, "HTTP 503 after every attempt", 503)
    summary = compare_once(conn, down, entries, days=40)
    assert (states(conn)[on_board(1)], summary.not_on_board) == ("missed", 0)


def test_a_list_that_cannot_be_read_is_recorded_and_fails_nothing(conn: Any) -> None:
    scenario.miss_story(conn)
    assert scalar(conn, "select count(*) from job_ledger.missed_postings") == 2
    missing = FetchError(ErrorKind.NOT_FOUND, "no board exists at this address", 404)
    summary = compare_once(conn, [], missing, days=1)
    assert summary.list_error == "not_found: no file exists at SECOND_SOURCE_URL"
    assert (summary.estimate, summary.requests_sent) == (None, 2)
    first, second = rows(conn, SNAPSHOTS, "run_id")
    assert first["list_error"] is None and second["list_error"] == summary.list_error
    assert second["n1"] is None and second["status"] is None
    # What the last good read found stays on the owner's list.
    assert scalar(conn, "select count(*) from job_ledger.missed_postings") == 2
    # The failed read does not move the window's start.
    third = compare_once(conn, [listed_intern(1)], [list_entry(on_board(1))], days=2)
    assert third.window_start == LIST_START


def test_an_entry_that_left_the_list_is_no_longer_shown_as_missed(conn: Any) -> None:
    scenario.miss_story(conn)
    entries = [list_entry(on_board(21, "newco"))]
    compare_once(conn, [listed_intern(1)], entries, days=1)
    urls = conn.execute("select url from job_ledger.missed_postings").fetchall()
    assert urls == [(on_board(21, "newco"),)]


def test_the_jobs_that_suit_the_owner_are_kept_wherever_they_lead(conn: Any) -> None:
    away = "https://jobs.example.com/roles/"
    entries = [
        list_entry(on_board(1), category="Software"),
        list_entry(
            f"{away}1", category="AI/ML/Data", locations=["Farville, TX", "Harbor City, CA"]
        ),
        list_entry(f"{away}2", locations=["Farville, TX"], date_posted=None),
        list_entry(f"{away}3", title="Software Engineer"),
        list_entry(f"{away}4", terms=["Fall 2026"]),
        list_entry(f"{away}5", active=False),
        list_entry("https://jobs.ashbyhq.com/exampleco"),
    ]
    compare_once(conn, [listed_intern(1)], entries)
    kept = {row["url"]: row for row in rows(conn, "listed_jobs", "url")}
    assert set(kept) == {on_board(1), f"{away}1", f"{away}2", "https://jobs.ashbyhq.com/exampleco"}
    first = kept[f"{away}1"]
    assert (first["entry_id"], first["company_name"]) == (entries[1]["id"], "Listed Co")
    assert (first["title"], first["kind"]) == ("Software Engineering Intern", "data")
    assert first["locations"] == ["Farville, TX", "Harbor City, CA"]
    assert first["posted_at"].timestamp() == 1_790_000_000
    assert (kept[on_board(1)]["kind"], kept[f"{away}2"]["kind"]) == ("software", "other")
    assert (first["preferred_location"], kept[f"{away}2"]["preferred_location"]) == (True, False)
    assert kept[f"{away}2"]["posted_at"] is None

    # The next run updates what is still listed, and leaves the rest at the run that saw it last.
    renamed = list_entry(f"{away}1", title="Data Intern", category="Quant")
    compare_once(conn, [listed_intern(1)], [renamed], days=1)
    kept = {row["url"]: row for row in rows(conn, "listed_jobs", "url")}
    again = kept[f"{away}1"]
    assert (len(kept), again["title"], again["kind"]) == (4, "Data Intern", "quant")
    assert again["first_listed_at"] == first["first_listed_at"]
    assert again["last_listed_at"] == first["last_listed_at"] + timedelta(days=1)
    assert again["last_run_id"] > kept[f"{away}2"]["last_run_id"] == first["last_run_id"]


def test_a_failure_while_comparing_stores_nothing(
    conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any) -> Any:
        raise RuntimeError("invented")

    monkeypatch.setattr(second_source, "compare", fail)
    with pytest.raises(RuntimeError):
        scenario.miss_story(conn)
    assert rows(conn, ENTRIES, "entry_id") == [] == rows(conn, SNAPSHOTS, "run_id")
    assert rows(conn, "listed_jobs", "entry_id") == []
    assert scalar(conn, "select status from job_ledger.runs") == "failed"


def test_a_snapshot_is_never_changed_or_removed(conn: Any) -> None:
    scenario.miss_story(conn)
    for statement in (
        "update job_ledger.miss_rate_snapshots set n1 = 0",
        "delete from job_ledger.miss_rate_snapshots",
        "truncate job_ledger.miss_rate_snapshots",
    ):
        with pytest.raises(psycopg.errors.RestrictViolation, match="append-only"):
            conn.execute(statement)


@pytest.mark.parametrize(
    "values",
    [
        {"list_error": "timeout", "n1": 3},
        {"list_error": None},
        {"list_error": None, "status": "not_estimable"},
    ],
)
def test_a_snapshot_must_make_sense(conn: Any, values: dict[str, Any]) -> None:
    scenario.miss_story(conn)
    conn.execute(
        "insert into job_ledger.runs (started_at, status, triggered_by, code_version,"
        " boards_listed) values (now(), 'complete', 'test', 'test', 0)"
    )
    names = ", ".join(values)
    marks = ", ".join(f"%({name})s" for name in values)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            f"insert into job_ledger.miss_rate_snapshots (run_id, computed_at, {names})"
            f" select max(run_id), now(), {marks} from job_ledger.runs",
            values,
        )


def test_a_figure_needs_its_whole_set_and_enough_data(conn: Any) -> None:
    scenario.miss_story(conn)
    (row,) = rows(conn, SNAPSHOTS, "run_id")
    conn.execute(
        "insert into job_ledger.runs (started_at, status, triggered_by, code_version,"
        " boards_listed) values (now(), 'complete', 'test', 'test', 0)"
    )
    row["run_id"] = scalar(conn, "select max(run_id) from job_ledger.runs")
    names = ", ".join(row)
    marks = ", ".join(f"%({name})s" for name in row)
    statement = f"insert into job_ledger.miss_rate_snapshots ({names}) values ({marks})"
    for change in (
        {"total": None},
        {"status": "not_enough_data"},
        {"m": row["n1"] + 1},
        {"missed_by_feeds": 1.2},
        {"window_start": None},
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(statement, {**row, **change})
    conn.execute(statement, row)


def test_broken_characters_in_an_entry_do_not_fail_the_run(conn: Any) -> None:
    broken = {"title": "Intern \ud83d \x00 \u202e", "company_name": "Half \udc00 Co"}
    entries = [
        list_entry(on_board(21, "newco"), **broken, locations=["City \ud800"]),
        {**list_entry(on_board(22)), "url": on_board(22, "new\ud800co")},
        list_entry(on_board(24, "new%00co")),
        list_entry(f"https://jobs.ashbyhq.com/a%00b/{UUID}"),
        list_entry(on_board(23, "newco"), id="entry \udfff"),
        {**list_entry(on_board(25)), "url": "https://jobs.example.com/\ud83d"},
        *(list_entry(on_board(n)) for n in range(1, 40)),
    ]
    summary = compare_once(conn, [listed_intern(1)], entries)
    assert summary.estimate is not None
