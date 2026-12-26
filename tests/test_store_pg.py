"""The PostgreSQL store and the migrations, against a real PostgreSQL server.

These tests need TEST_DATABASE_URL and are skipped without it. CI runs them
against a PostgreSQL service container.
"""

from __future__ import annotations

import dataclasses
import os
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest

import scenario
from fakes import (
    START,
    CountingClient,
    FakeClaude,
    FakeSource,
    ListJob,
    MemoryStore,
    board,
    model_reply,
    posting,
)
from job_ledger.boards import READ_VERSION, Validator
from job_ledger.claude.budget import SpendTotals
from job_ledger.claude.messages import Usage
from job_ledger.database import connect
from job_ledger.discovery.discovery import run_discovery
from job_ledger.discovery.results import RunReport
from job_ledger.discovery.sync import plan_sync
from job_ledger.matching.decide import DecisionRow
from job_ledger.migrate import (
    Migration,
    MigrationError,
    load_migrations,
    migrate,
    pending_migrations,
)
from job_ledger.models import BoardConfig, BoardRecord, ErrorKind, FetchError, Outcome
from job_ledger.report import report
from job_ledger.storage import decisions
from job_ledger.storage.connection import RunInProgress, RunLockError
from job_ledger.storage.store import PgStore

pytestmark = pytest.mark.postgres

TABLES = {
    "schema_migrations",
    "boards",
    "runs",
    "board_fetches",
    "postings",
    "posting_events",
    "companies",
    "matcher_versions",
    "api_calls",
    "decisions",
    "owner_status",
    "owner_sources",
    "prep_packets",
    "sources",
    "claims",
    "application_requests",
    "application_packets",
    "application_questions",
    "application_approvals",
    "label_sets",
    "label_items",
    "labels",
    "second_source_entries",
    "miss_rate_snapshots",
    "ratings",
    "rough_ratings",
    "outside_jobs",
    "outside_status",
    "job_notes",
    "listed_jobs",
}
VIEWS = {
    "run_totals",
    "company_coverage",
    "open_postings",
    "current_decisions",
    "daily_list",
    "text_holds",
    "current_owner_status",
    "missed_postings",
    "current_ratings",
    "current_rough_ratings",
    "current_outside_status",
    "current_job_notes",
}
MIGRATIONS = [
    "0001_discovery",
    "0002_daily_run",
    "0003_listed_boards",
    "0004_decisions",
    "0005_text_retention",
    "0006_owner_status",
    "0007_prep_packets",
    "0008_applications",
    "0009_labels",
    "0010_miss_rate",
    "0011_revealed_boards",
    "0012_application_stages",
    "0013_ratings",
    "0014_outside_jobs",
    "0015_listed_jobs",
    "0016_owner_reads_versions",
    "0017_rough_ratings",
    "0018_job_notes",
]
# Every function the migrations make; none may be run by an API role.
FUNCTIONS = ("reject_change()", "check_text_removal()", "grant_app_roles()")
# Supabase's API roles. service_role bypasses row-level security, so only
# missing privileges keep it out.
API_ROLES = ("anon", "authenticated", "service_role")
RUN = {"started_at": START, "triggered_by": "test", "code_version": "test", "boards_listed": 1}


def scalar(conn: Any, query: str, *params: Any) -> Any:
    row = conn.execute(query, params).fetchone()
    return row[0]


# --- Migrations ---------------------------------------------------------------


def test_migrations_apply_once(pg_conn: Any) -> None:
    assert pending_migrations(pg_conn) == MIGRATIONS
    assert migrate(pg_conn) == MIGRATIONS
    assert migrate(pg_conn) == []
    assert pending_migrations(pg_conn) == []
    assert scalar(pg_conn, "select count(*) from job_ledger.schema_migrations") == len(MIGRATIONS)


def test_a_changed_migration_is_refused(pg_conn: Any) -> None:
    migrate(pg_conn)
    edited = [
        Migration(m.version, m.name, m.sql + "\n-- edited later\n") for m in load_migrations()
    ]
    with pytest.raises(MigrationError, match="has changed since it was applied"):
        migrate(pg_conn, edited)
    with pytest.raises(MigrationError, match="has changed since it was applied"):
        pending_migrations(pg_conn, edited)


def test_a_database_ahead_of_the_code_is_refused(pg_conn: Any) -> None:
    migrate(pg_conn)
    with pytest.raises(MigrationError, match="which this code does not have"):
        migrate(pg_conn, [])


def test_a_failing_migration_leaves_nothing_behind(pg_conn: Any) -> None:
    broken = Migration(
        len(MIGRATIONS) + 1,
        "0099_broken",
        "create table job_ledger.extra (id integer); select 1 / 0;",
    )
    with pytest.raises(psycopg.Error):
        migrate(pg_conn, [*load_migrations(), broken])
    assert scalar(pg_conn, "select to_regclass('job_ledger.extra')") is None
    assert scalar(pg_conn, "select to_regclass('job_ledger.boards')") is None
    assert pending_migrations(pg_conn) == MIGRATIONS


@pytest.mark.parametrize(
    ("ending", "still_pending"),
    [
        ("commit;", ["0099_commits"]),
        ("commit and chain;", ["0099_commits"]),
        ("commit; begin;", ["0099_commits"]),
        ("rollback; begin;", [*MIGRATIONS, "0099_commits"]),
    ],
)
def test_a_migration_that_ends_its_transaction_is_refused(
    pg_conn: Any, ending: str, still_pending: list[str]
) -> None:
    sql = f"create table job_ledger.extra (id integer); {ending}"
    committing = Migration(len(MIGRATIONS) + 1, "0099_commits", sql)
    with pytest.raises(MigrationError, match="must not commit or roll back"):
        migrate(pg_conn, [*load_migrations(), committing])
    # A commit cannot be undone, but the file is never recorded as applied.
    assert pending_migrations(pg_conn, [*load_migrations(), committing]) == still_pending


@pytest.mark.parametrize("view", sorted(VIEWS))
def test_the_views_obey_the_readers_own_row_level_security(pg_conn: Any, view: str) -> None:
    migrate(pg_conn)
    options = scalar(
        pg_conn, "select reloptions from pg_class where oid = %s::regclass", f"job_ledger.{view}"
    )
    assert options == ["security_invoker=true"]


def test_row_level_security_is_on_for_every_table_and_no_policy_opens_it(pg_conn: Any) -> None:
    migrate(pg_conn)
    rows = pg_conn.execute(
        "select c.relname, c.relrowsecurity from pg_class c"
        " join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'job_ledger' and c.relkind = 'r'"
    ).fetchall()
    assert {name for name, _ in rows} == TABLES
    assert all(enabled for _, enabled in rows)
    assert scalar(pg_conn, "select count(*) from pg_policies where schemaname = 'job_ledger'") == 0


def test_api_roles_get_nothing_even_with_generous_defaults(pg_conn: Any) -> None:
    # Supabase has roles named like these, and default privileges that grant
    # them access to new tables. The migration must leave them with nothing.
    for role in API_ROLES:
        if not scalar(pg_conn, "select count(*) from pg_roles where rolname = %s", role):
            bypass = "bypassrls" if role == "service_role" else "nobypassrls"
            pg_conn.execute(f"create role {role} nologin {bypass}")
    assert scalar(pg_conn, "select rolbypassrls from pg_roles where rolname = 'service_role'")
    roles = ", ".join(API_ROLES)
    pg_conn.execute(f"alter default privileges grant all on tables to {roles}")
    pg_conn.execute(f"alter default privileges grant usage on schemas to {roles}")
    try:
        migrate(pg_conn)
        for role in API_ROLES:
            assert not scalar(
                pg_conn, "select has_schema_privilege(%s, 'job_ledger', 'usage')", role
            )
            for table in sorted(TABLES | VIEWS):
                assert not scalar(
                    pg_conn,
                    "select has_table_privilege(%s, %s, 'select, insert, update, delete')",
                    role,
                    f"job_ledger.{table}",
                ), f"{role} can reach {table}"
            for function in FUNCTIONS:
                assert not scalar(
                    pg_conn,
                    "select has_function_privilege(%s, %s, 'execute')",
                    role,
                    f"job_ledger.{function}",
                ), f"{role} can run {function}"
    finally:
        pg_conn.execute(f"alter default privileges revoke all on tables from {roles}")
        pg_conn.execute(f"alter default privileges revoke usage on schemas from {roles}")


def test_the_functions_run_with_fixed_settings(pg_conn: Any) -> None:
    # An empty search_path, so a name a caller defines can never stand in for
    # one the function means; and the removal check counts its days in UTC (A65).
    migrate(pg_conn)
    settings = dict(
        pg_conn.execute(
            "select p.oid::regprocedure::text, p.proconfig from pg_proc p"
            " join pg_namespace n on n.oid = p.pronamespace where n.nspname = 'job_ledger'"
        ).fetchall()
    )
    assert settings == {
        "job_ledger.reject_change()": ['search_path=""'],
        "job_ledger.check_text_removal()": ['search_path=""', "TimeZone=UTC"],
        "job_ledger.grant_app_roles()": ['search_path=""'],
    }
    assert sorted(settings) == sorted(f"job_ledger.{function}" for function in FUNCTIONS)


# --- The store ----------------------------------------------------------------


def test_the_four_day_story_in_postgres(pg_conn: Any) -> None:
    migrate(pg_conn)
    reports = scenario.run_days(PgStore(pg_conn))
    assert [scenario.counts(item) for item in reports] == scenario.EXPECTED_COUNTS

    events = dict(
        pg_conn.execute(
            "select posting_id, array_agg(event_type order by event_id)"
            " from job_ledger.posting_events group by posting_id"
        ).fetchall()
    )
    assert events == scenario.EXPECTED_EVENTS
    backlog = pg_conn.execute(
        "select posting_id from job_ledger.posting_events"
        " where event_type = 'first_seen' and detail ->> 'backlog' = 'true'"
    ).fetchall()
    assert {row[0] for row in backlog} == {scenario.ID[1], scenario.ID[2], scenario.ID[3]}

    days = [START + timedelta(days=n) for n in range(4)]
    rows = {
        row[0]: row[1:]
        for row in pg_conn.execute(
            "select posting_id, status, first_seen_at, last_seen_at, closed_at, url,"
            " description_text, locations, first_seen_run_id, last_seen_run_id"
            " from job_ledger.postings"
        )
    }
    assert {key for key, row in rows.items() if row[0] == "open"} == scenario.EXPECTED_OPEN
    run_ids = [item.run_id for item in reports]
    # Posting 1: content rewritten on day 2, seen again on day 4.
    assert rows[scenario.ID[1]][5] == "The role has been rewritten."
    assert rows[scenario.ID[1]][1:4] == (days[0], days[3], None)
    assert rows[scenario.ID[1]][7:9] == (run_ids[0], run_ids[3])
    # Posting 2: only its link changed, which updates the row without an event.
    assert rows[scenario.ID[2]][4] == "https://careers.example.com/2"
    assert rows[scenario.ID[2]][6] == ["Springfield"]
    # Posting 3: closed on day 2, reopened on day 4.
    assert rows[scenario.ID[3]][0:4] == ("open", days[0], days[3], None)
    # Posting 4: first seen on day 2, closed on day 4; last seen stays at day 2.
    assert rows[scenario.ID[4]][0:4] == ("closed", days[1], days[1], days[3])


def test_runs_fetches_and_totals_match_the_report(pg_conn: Any) -> None:
    migrate(pg_conn)
    reports = scenario.run_days(PgStore(pg_conn))

    statuses = pg_conn.execute(
        "select status, finished_at is not null from job_ledger.runs order by run_id"
    ).fetchall()
    assert statuses == [(item.status, True) for item in reports]
    assert scalar(pg_conn, "select count(*) from job_ledger.board_fetches") == 12

    columns = (
        "boards_listed, boards_recorded, boards_checked, boards_failed, boards_skipped,"
        " boards_not_covered, postings_seen, postings_new, postings_backlog,"
        " postings_changed, postings_closed, postings_reopened"
    )
    for item in reports:
        totals = pg_conn.execute(
            f"select {columns} from job_ledger.run_totals where run_id = %s", (item.run_id,)
        ).fetchone()
        data = report.to_dict(item)
        expected = (
            3,
            3,
            *(data["boards"][key] for key in ("checked", "failed", "skipped", "not_covered")),
            *(data["postings"][key] or 0 for key in data["postings"]),
        )
        assert tuple(totals) == expected

    boards = pg_conn.execute(
        "select company_name, ats, api_host, first_read_at, last_read_at"
        " from job_ledger.boards order by board_id"
    ).fetchall()
    assert boards == [
        ("Example Co", "greenhouse", "boards.test", START, START + timedelta(days=3)),
        ("Missing Co", "greenhouse", "boards.test", None, None),
        ("Sample Co", "workday", "", None, None),
    ]
    first_reads = pg_conn.execute(
        "select f.run_id from job_ledger.board_fetches f where f.first_read"
    ).fetchall()
    assert first_reads == [(reports[0].run_id,)]
    failed = pg_conn.execute(
        "select outcome, error_kind, http_status, postings_seen from job_ledger.board_fetches"
        " where run_id = %s order by board_id",
        (reports[2].run_id,),
    ).fetchall()
    assert failed == [
        ("error", "http_error", 503, None),
        ("not_found", "not_found", 404, None),
        ("unsupported", None, None, None),
    ]


def test_events_cannot_be_changed_or_removed(pg_conn: Any) -> None:
    migrate(pg_conn)
    scenario.run_days(PgStore(pg_conn), days=2)
    before = scalar(pg_conn, "select count(*) from job_ledger.posting_events")
    assert before > 0
    for statement in (
        "update job_ledger.posting_events set event_type = 'closed'",
        "delete from job_ledger.posting_events",
        "truncate job_ledger.posting_events",
    ):
        with pytest.raises(psycopg.errors.RestrictViolation):
            pg_conn.execute(statement)
    assert scalar(pg_conn, "select count(*) from job_ledger.posting_events") == before


def test_odd_text_is_stored_exactly(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    of = board("ashby", "exampleco")
    odd = posting(
        of,
        "x-1",
        title='He said "hi", {then} left\\',
        department="NULL",
        team=None,
        locations=("Springfield, Freedonia", 'A "quoted" place', "{braces}", "caf\u00e9"),
        description_text="Line one\nLine two, with a comma; and 'quotes' \U0001f600",
        workplace_type="remote",
        is_listed=False,
        vendor_date=START,
    )
    plain = posting(of, "x-2", locations=(), url=None, vendor_date=None)
    run_id = store.start_run(**RUN)
    state = store.ensure_board(of, "api.ashbyhq.com")
    plan = plan_sync(store.load_postings(state.board_id), [odd, plain], first_read=state.first_read)
    record = BoardRecord(of, Outcome.OK, START, postings_seen=2, first_read=True)
    store.record_fetch(run_id, state.board_id, record, plan)

    row = pg_conn.execute(
        "select title, department, team, locations, description_text, workplace_type,"
        " is_listed, vendor_date, content_hash, meta_hash, external_id"
        " from job_ledger.postings where posting_id = %s",
        (odd.posting_id,),
    ).fetchone()
    assert row == (
        odd.title,
        "NULL",
        None,
        list(odd.locations),
        odd.description_text,
        "remote",
        False,
        START,
        odd.content_hash,
        odd.meta_hash,
        "x-1",
    )
    other = pg_conn.execute(
        "select locations, url, vendor_date from job_ledger.postings where posting_id = %s",
        (plain.posting_id,),
    ).fetchone()
    assert other == ([], None, None)
    assert store.load_postings(state.board_id).keys() == {odd.posting_id, plain.posting_id}


@pytest.mark.parametrize("failing", ["the first statement", "the last statement"])
def test_a_board_is_written_completely_or_not_at_all(pg_conn: Any, failing: str) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    of = board()
    run_id = store.start_run(**RUN)
    state = store.ensure_board(of, "boards.test")
    if failing == "the first statement":
        bad = posting(of, "2", workplace_type="on the moon")  # breaks a check constraint
        plan = plan_sync({}, [posting(of, "1"), bad], first_read=True)
        record = BoardRecord(of, Outcome.OK, START, postings_seen=2, first_read=True)
    else:
        # Postings, events and the board's dates are written before the fetch
        # row, whose missing count breaks a check constraint.
        plan = plan_sync({}, [posting(of, "1"), posting(of, "2")], first_read=True)
        record = BoardRecord(of, Outcome.OK, START, postings_seen=None, first_read=True)
    with pytest.raises(psycopg.errors.CheckViolation):
        store.record_fetch(run_id, state.board_id, record, plan)
    assert scalar(pg_conn, "select count(*) from job_ledger.postings") == 0
    assert scalar(pg_conn, "select count(*) from job_ledger.posting_events") == 0
    assert scalar(pg_conn, "select count(*) from job_ledger.board_fetches") == 0
    assert scalar(pg_conn, "select first_read_at from job_ledger.boards") is None


def run_boards(
    store: PgStore,
    boards: list[BoardConfig],
    source: FakeSource,
    day: int = 0,
    *,
    hours: float = 0,
    read_floor: timedelta = timedelta(0),
    proves_complete: bool = True,
) -> RunReport:
    return run_discovery(
        boards,
        client=CountingClient(),
        store=store,
        now=lambda: START + timedelta(days=day, hours=hours),
        triggered_by="test",
        code_version="test",
        request_cap=2 * len(boards) + 20,
        adapters={"greenhouse": source.adapter(proves_complete=proves_complete)},
        read_floor=read_floor,
    )


def test_two_boards_keep_their_postings_apart(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    first = board("greenhouse", "co1", company="First Co", index=1)
    second = board("greenhouse", "co2", company="Second Co", index=2)
    source = FakeSource(
        boards={"co1": [posting(first, "1"), posting(first, "2")], "co2": [posting(second, "1")]}
    )
    run_boards(store, [first, second], source)
    source.boards["co2"] = []
    later = run_boards(store, [first, second], source, day=1)
    assert [(r.postings_seen, r.postings_closed) for r in later.records] == [(2, 0), (0, 1)]
    rows = pg_conn.execute(
        "select b.token, p.posting_id, p.status from job_ledger.postings p"
        " join job_ledger.boards b using (board_id) order by p.posting_id"
    ).fetchall()
    assert rows == [
        ("co1", "greenhouse:co1:1", "open"),
        ("co1", "greenhouse:co1:2", "open"),
        ("co2", "greenhouse:co2:1", "closed"),
    ]


def test_a_board_is_known_by_its_system_region_and_token(pg_conn: Any) -> None:
    # The same parts as its postings' stable IDs.
    migrate(pg_conn)
    store = PgStore(pg_conn)
    global_board = store.ensure_board(board("lever", "ExampleCo"), "api.lever.co")
    eu_board = store.ensure_board(board("lever", "exampleco", region="eu"), "api.eu.lever.co")
    assert global_board.board_id != eu_board.board_id
    # A board read at a new address keeps its ID, and so its postings.
    moved = store.ensure_board(board("lever", "EXAMPLECO"), "api2.lever.co")
    assert moved.board_id == global_board.board_id
    row = pg_conn.execute(
        "select region, token, api_host from job_ledger.boards where board_id = %s",
        (moved.board_id,),
    ).fetchone()
    assert row == ("global", "EXAMPLECO", "api2.lever.co")


def test_a_fetch_is_stored_with_every_detail(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    of = board()
    run_id = store.start_run(**RUN)
    state = store.ensure_board(of, "boards.test")
    record = BoardRecord(
        of,
        Outcome.OK,
        START,
        requests_sent=2,
        http_status=200,
        first_read=True,
        postings_seen=1,
        postings_new=0,
        postings_backlog=1,
        postings_changed=0,
        postings_closed=0,
        postings_reopened=0,
        warnings=("1 duplicate posting IDs in the feed",),
        vendor_company_name="Example Co, as the vendor writes it",
    )
    store.record_fetch(
        run_id, state.board_id, record, plan_sync({}, [posting(of, "1")], first_read=True)
    )
    failed = BoardRecord(
        of,
        Outcome.ERROR,
        START,
        requests_sent=3,
        error_kind=ErrorKind.RATE_LIMITED,
        error_detail="HTTP 429 after every attempt",
        http_status=429,
    )
    later = store.start_run(**{**RUN, "started_at": START + timedelta(days=1)})
    store.record_fetch(later, state.board_id, failed)
    rows = pg_conn.execute(
        "select run_id, board_id, fetched_at, outcome, error_kind, error_detail, http_status,"
        " first_read, requests_sent, postings_seen, postings_new, postings_backlog,"
        " postings_changed, postings_closed, postings_reopened, warnings"
        " from job_ledger.board_fetches order by run_id"
    ).fetchall()
    ok_row = (run_id, state.board_id, START, "ok", None, None, 200, True, 2)
    error_row = (later, state.board_id, START, "error", "rate_limited")
    assert rows == [
        (*ok_row, 1, 0, 1, 0, 0, 0, ["1 duplicate posting IDs in the feed"]),
        (*error_row, "HTTP 429 after every attempt", 429, False, 3, *[None] * 6, []),
    ]
    assert scalar(pg_conn, "select vendor_company_name from job_ledger.boards") == (
        "Example Co, as the vendor writes it"
    )
    store.finish_run(later, finished_at=START, status="complete_with_errors", requests_sent=3)
    assert pg_conn.execute(
        "select status, requests_sent from job_ledger.runs where run_id = %s", (later,)
    ).fetchone() == ("complete_with_errors", 3)


def test_paused_and_faulty_boards_are_stored_with_their_reasons(pg_conn: Any) -> None:
    migrate(pg_conn)
    source = FakeSource()
    boards = [board("greenhouse", f"co{n}", index=n) for n in range(1, 6)]
    source.boards["co1"] = KeyError("https://boards.test/co1")
    for item in boards[1:4]:
        source.boards[item.token] = FetchError(ErrorKind.NETWORK, "the connection failed")
    source.boards["co5"] = [posting(boards[4], "1")]
    run_boards(PgStore(pg_conn), boards, source)
    rows = pg_conn.execute(
        "select outcome, error_kind, error_detail, requests_sent"
        " from job_ledger.board_fetches order by board_id"
    ).fetchall()
    assert rows == [
        ("error", "internal", "unexpected KeyError while reading the board", 1),
        ("error", "network", "the connection failed", 1),
        ("error", "network", "the connection failed", 1),
        ("error", "network", "the connection failed", 1),
        ("skipped", "host_paused", "not requested: 3 boards in a row failed on this host", 0),
    ]


def test_a_second_run_the_same_day_requests_nothing_and_adds_nothing(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    scenario.run_day(store, 1)
    again = scenario.run_day(store, 1, hours=2)
    # The board that was not found has no read to stand in, so it is held
    # back but counts as not read.
    assert [record.outcome for record in again.records] == [
        Outcome.RECENT,
        Outcome.SKIPPED,
        Outcome.UNSUPPORTED,
    ]
    assert again.requests_sent == 0
    assert again.status == "complete_with_errors"
    assert scalar(pg_conn, "select count(*) from job_ledger.postings") == 3
    assert scalar(pg_conn, "select count(*) from job_ledger.posting_events") == 3
    rows = pg_conn.execute(
        "select outcome, error_kind, postings_seen, error_detail from job_ledger.board_fetches"
        " where run_id = %s order by board_id",
        (again.run_id,),
    ).fetchall()
    assert [row[:3] for row in rows] == [
        ("recent", None, None),
        ("skipped", "too_soon", None),
        ("unsupported", None, None),
    ]
    assert rows[0][3].startswith("read 2.0 hours ago, and that read stands")
    assert rows[1][3].startswith("not requested: its last request, 2.0 hours ago,")
    coverage = dict(
        pg_conn.execute(
            "select company_name, coverage from job_ledger.company_coverage where run_id = %s",
            (again.run_id,),
        ).fetchall()
    )
    assert coverage["Missing Co"] == "not_read"


def test_reading_a_board_again_the_same_day_adds_nothing(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    scenario.run_day(store, 1)
    again = scenario.run_day(store, 1, hours=6)
    assert scenario.counts(again) == {
        "seen": 3,
        "new": 0,
        "backlog": 0,
        "changed": 0,
        "closed": 0,
        "reopened": 0,
    }
    assert scalar(pg_conn, "select count(*) from job_ledger.postings") == 3
    assert scalar(pg_conn, "select count(*) from job_ledger.posting_events") == 3


def test_only_one_run_writes_at_a_time(pg_conn: Any) -> None:
    migrate(pg_conn)
    first = PgStore(pg_conn)
    run_id = first.start_run(**RUN)
    with connect(os.environ["TEST_DATABASE_URL"]) as other:
        with pytest.raises(RunInProgress):
            PgStore(other).start_run(**RUN)
        first.finish_run(run_id, finished_at=START, status="complete", requests_sent=1)
        assert PgStore(other).start_run(**RUN) > run_id


def test_a_run_that_lost_its_lock_cannot_finish_quietly(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    run_id = store.start_run(**RUN)
    # What a transaction-mode pooler does: the next statement has another session.
    pg_conn.execute("select pg_advisory_unlock_all()")
    with pytest.raises(RunLockError, match="the run lock was lost"):
        store.finish_run(run_id, finished_at=START, status="complete", requests_sent=0)
    # Its totals cannot be trusted, so it is not stored as complete.
    row = pg_conn.execute("select status, finished_at, requests_sent from job_ledger.runs")
    assert row.fetchone() == ("failed", START, 0)


def test_a_run_another_run_marked_failed_stays_failed(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    run_id = store.start_run(**RUN)
    pg_conn.execute("update job_ledger.runs set status = 'failed' where run_id = %s", (run_id,))
    with pytest.raises(RunLockError):
        store.finish_run(run_id, finished_at=START, status="complete", requests_sent=0)
    assert scalar(pg_conn, "select status from job_ledger.runs") == "failed"
    assert not scalar(pg_conn, "select count(*) from pg_locks where locktype = 'advisory'")


def test_a_run_that_died_is_marked_failed_by_the_next(pg_conn: Any) -> None:
    migrate(pg_conn)
    with connect(os.environ["TEST_DATABASE_URL"]) as doomed:
        dead = PgStore(doomed).start_run(**RUN)
    # The dead session's lock goes when its server process exits, a moment later.
    for _ in range(200):
        if not scalar(pg_conn, "select count(*) from pg_locks where locktype = 'advisory'"):
            break
        time.sleep(0.05)
    later = START + timedelta(days=1)
    alive = PgStore(pg_conn).start_run(**{**RUN, "started_at": later})
    rows = pg_conn.execute(
        "select run_id, status, finished_at from job_ledger.runs order by run_id"
    ).fetchall()
    assert rows == [(dead, "failed", later), (alive, "running", None)]


# --- Milestone 2: conditional reads, the floor, companies ----------------------


def test_migration_0002_carries_existing_boards_and_fetches_over(pg_conn: Any) -> None:
    # A database at 0001 with a run in it, as Supabase will be when 0002 arrives.
    first, second = load_migrations()[:2]
    migrate(pg_conn, [first])
    run_id = scalar(
        pg_conn,
        "insert into job_ledger.runs (started_at, status, triggered_by, code_version,"
        " boards_listed) values (%s, 'complete', 'test', 'test', 2) returning run_id",
        START,
    )
    for token, company in (("co1", "Example Co"), ("co2", "Example Co")):
        board_id = scalar(
            pg_conn,
            "insert into job_ledger.boards (ats, region, token, token_key, api_host, company_name)"
            " values ('greenhouse', 'global', %s, %s, 'boards.test', %s) returning board_id",
            token,
            token,
            company,
        )
        pg_conn.execute(
            "insert into job_ledger.board_fetches (run_id, board_id, fetched_at, outcome,"
            " error_kind, requests_sent) values (%s, %s, %s, 'error', 'network', 1)",
            (run_id, board_id, START),
        )
    assert migrate(pg_conn, [first, second]) == ["0002_daily_run"]
    assert scalar(pg_conn, "select count(*) from job_ledger.companies") == 1
    assert scalar(pg_conn, "select count(distinct company_id) from job_ledger.board_fetches") == 1
    row = pg_conn.execute(
        "select company_name, boards_listed, boards_failed, coverage"
        " from job_ledger.company_coverage"
    ).fetchone()
    assert row == ("Example Co", 2, 2, "not_read")
    assert scalar(pg_conn, "select count(*) from job_ledger.board_fetches where not_modified") == 0


def test_a_validator_is_kept_with_a_complete_read_and_cleared_without_one(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    of = board()
    state = store.ensure_board(of, "boards.test")
    assert (state.validator, state.last_request_at) == (None, None)

    def read(day: int, validator: Validator | None, requests: int = 1) -> None:
        run_id = store.start_run(**{**RUN, "started_at": START + timedelta(days=day)})
        at = START + timedelta(days=day)
        plan = plan_sync(
            store.load_postings(state.board_id), [posting(of, "1")], first_read=day == 0
        )
        record = BoardRecord(
            of, Outcome.OK, at, requests_sent=requests, postings_seen=1, first_read=day == 0
        )
        store.record_fetch(run_id, state.board_id, record, plan, validator)
        store.finish_run(run_id, finished_at=at, status="complete", requests_sent=requests)

    read(0, Validator('W/"abc"', items=3))
    kept = store.ensure_board(of, "boards.test")
    assert kept.validator == Validator('W/"abc"', items=3, version=READ_VERSION)
    assert kept.last_request_at == START
    assert not kept.first_read

    read(1, None)
    cleared = store.ensure_board(of, "boards.test")
    assert cleared.validator is None
    assert cleared.last_request_at == START + timedelta(days=1)

    # A failed read leaves the stored validator as it was.
    read(2, Validator('"xyz"'))
    run_id = store.start_run(**{**RUN, "started_at": START + timedelta(days=3)})
    failed = BoardRecord(
        of,
        Outcome.ERROR,
        START + timedelta(days=3),
        requests_sent=2,
        error_kind=ErrorKind.NETWORK,
        error_detail="the connection failed",
    )
    store.record_fetch(run_id, state.board_id, failed)
    after = store.ensure_board(of, "boards.test")
    assert after.validator == Validator('"xyz"', version=READ_VERSION)
    assert after.last_request_at == START + timedelta(days=3), "a failed request still counts"


def test_an_unchanged_board_keeps_its_postings_and_is_stored_as_not_modified(
    pg_conn: Any,
) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    of = board("greenhouse", "co1", company="First Co")
    source = FakeSource(boards={"co1": [posting(of, "1"), posting(of, "2")]}, etags={"co1": '"v1"'})
    run_boards(store, [of], source)
    later = run_boards(store, [of], source, day=1)
    (record,) = later.records
    assert record.not_modified
    assert (record.postings_seen, record.postings_closed) == (2, 0)
    rows = pg_conn.execute(
        "select outcome, not_modified, postings_seen, postings_new, postings_closed"
        " from job_ledger.board_fetches where run_id = %s",
        (later.run_id,),
    ).fetchall()
    assert rows == [("ok", True, 2, 0, 0)]
    assert (
        scalar(
            pg_conn,
            "select boards_not_modified from job_ledger.run_totals where run_id = %s",
            later.run_id,
        )
        == 1
    )
    statuses = pg_conn.execute(
        "select status, last_seen_at from job_ledger.postings order by posting_id"
    ).fetchall()
    assert statuses == [("open", START + timedelta(days=1))] * 2


def test_a_board_read_too_recently_is_stored_as_recent(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    of = board("greenhouse", "co1", company="First Co")
    source = FakeSource(boards={"co1": [posting(of, "1")]})
    run_boards(store, [of], source, read_floor=timedelta(hours=6))
    soon = run_boards(store, [of], source, hours=5, read_floor=timedelta(hours=6))
    later = run_boards(store, [of], source, hours=6, read_floor=timedelta(hours=6))
    assert [r.outcome for r in (*soon.records, *later.records)] == [Outcome.RECENT, Outcome.OK]
    row = pg_conn.execute(
        "select outcome, requests_sent, postings_seen from job_ledger.board_fetches"
        " where run_id = %s",
        (soon.run_id,),
    ).fetchone()
    assert row == ("recent", 0, None)
    # The floor counts from the last request, not from the last recorded row.
    assert store.ensure_board(of, "boards.test").last_request_at == START + timedelta(hours=6)


def test_company_coverage_in_the_database_matches_the_report(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    boards = [
        board("greenhouse", "a1", company="All Read", index=1),
        board("greenhouse", "a2", company="All Read", index=2),
        board("greenhouse", "p1", company="Partly", index=3),
        board("greenhouse", "p2", company="Partly", index=4),
        board("greenhouse", "n1", company="Unread", index=5),
        board("workday", "w1", company="Elsewhere", index=6),
        board("greenhouse", "m1", company="Mixed", index=7),
        board("icims", "m2", company="Mixed", index=8),
    ]
    source = FakeSource()
    for item in boards:
        source.boards[item.token] = [posting(item, "1")]
    source.boards["p2"] = FetchError(ErrorKind.NETWORK, "the connection failed")
    source.boards["n1"] = FetchError(ErrorKind.HTTP_ERROR, "HTTP 503 after every attempt", 503)
    result = run_boards(store, boards, source)
    expected = result.company_coverage()
    stored = dict(
        pg_conn.execute(
            "select company_name, coverage from job_ledger.company_coverage where run_id = %s",
            (result.run_id,),
        ).fetchall()
    )
    assert stored == {
        "All Read": "covered",
        "Partly": "partial",
        "Unread": "not_read",
        "Elsewhere": "not_covered",
        "Mixed": "partial",
    }
    assert stored == expected


def test_a_company_renamed_in_the_list_keeps_its_boards(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    old = store.ensure_board(board("greenhouse", "co1", company="Old Name"), "boards.test")
    new = store.ensure_board(board("greenhouse", "co1", company="New Name"), "boards.test")
    assert old.board_id == new.board_id
    row = pg_conn.execute(
        "select b.company_name, c.name from job_ledger.boards b"
        " join job_ledger.companies c using (company_id)"
    ).fetchone()
    assert row == ("New Name", "New Name")


def test_an_unconfirmed_read_is_stored_and_confirmed_by_the_next(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    of = board("greenhouse", "co1", company="First Co")
    source = FakeSource(boards={"co1": [posting(of, "1"), posting(of, "2")]})
    run_boards(store, [of], source, proves_complete=False)
    source.boards["co1"] = []
    held = run_boards(store, [of], source, day=1, proves_complete=False)
    assert [(r.outcome, r.error_kind) for r in held.records] == [
        (Outcome.ERROR, ErrorKind.UNCONFIRMED)
    ]
    row = pg_conn.execute(
        "select outcome, error_kind, requests_sent from job_ledger.board_fetches where run_id = %s",
        (held.run_id,),
    ).fetchone()
    assert row == ("error", "unconfirmed", 1)
    assert store.ensure_board(of, "boards.test").last_read_held
    assert scalar(pg_conn, "select count(*) from job_ledger.postings where status = 'open'") == 2
    # A failed request in between reads nothing, so the next read still confirms.
    source.boards["co1"] = FetchError(ErrorKind.NETWORK, "it failed")
    run_boards(store, [of], source, day=2, proves_complete=False)
    assert store.ensure_board(of, "boards.test").last_read_held
    source.boards["co1"] = []
    confirmed = run_boards(store, [of], source, day=3, proves_complete=False)
    assert [(r.outcome, r.postings_closed) for r in confirmed.records] == [(Outcome.OK_EMPTY, 2)]
    assert scalar(pg_conn, "select count(*) from job_ledger.postings where status = 'open'") == 0
    assert not store.ensure_board(of, "boards.test").last_read_held


def listed(conn: Any) -> list[tuple[str, bool]]:
    return conn.execute("select token, listed from job_ledger.boards order by token").fetchall()


def open_postings(conn: Any) -> list[str]:
    rows = conn.execute("select posting_id from job_ledger.open_postings order by 1").fetchall()
    return [row[0] for row in rows]


def test_a_board_that_leaves_the_list_leaves_the_open_postings(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    first = board("greenhouse", "co1", company="First Co", index=1)
    second = board("greenhouse", "co2", company="Second Co", index=2)
    source = FakeSource(boards={"co1": [posting(first, "1")], "co2": [posting(second, "1")]})
    run_boards(store, [first, second], source)
    assert open_postings(pg_conn) == ["greenhouse:co1:1", "greenhouse:co2:1"]
    run_boards(store, [first], source, day=1)
    assert listed(pg_conn) == [("co1", True), ("co2", False)]
    assert open_postings(pg_conn) == ["greenhouse:co1:1"]
    # The posting itself stays as its last read left it.
    assert (
        scalar(
            pg_conn, "select status from job_ledger.postings where posting_id = 'greenhouse:co2:1'"
        )
        == "open"
    )
    run_boards(store, [first, second], source, day=2)
    assert listed(pg_conn) == [("co1", True), ("co2", True)]
    assert open_postings(pg_conn) == ["greenhouse:co1:1", "greenhouse:co2:1"]


def test_a_run_that_did_not_record_its_whole_list_leaves_the_marks_alone(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    first = board("greenhouse", "co1", company="First Co", index=1)
    second = board("greenhouse", "co2", company="Second Co", index=2)
    source = FakeSource(boards={"co1": [posting(first, "1")], "co2": [posting(second, "1")]})
    run_boards(store, [first, second], source)
    at = START + timedelta(days=1)
    run_id = store.start_run(
        started_at=at, triggered_by="test", code_version="test", boards_listed=2
    )
    state = store.ensure_board(first, "boards.test")
    store.record_fetch(
        run_id,
        state.board_id,
        BoardRecord(first, Outcome.SKIPPED, at, error_kind=ErrorKind.REQUEST_CAP, error_detail="x"),
    )
    store.finish_run(run_id, finished_at=at, status="failed", requests_sent=0)
    assert listed(pg_conn) == [("co1", True), ("co2", True)]


def test_a_board_back_in_the_list_is_listed_once_a_read_is_applied(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    first = board("greenhouse", "co1", company="First Co", index=1)
    second = board("greenhouse", "co2", company="Second Co", index=2)
    source = FakeSource(boards={"co1": [posting(first, "1")], "co2": [posting(second, "1")]})
    run_boards(store, [first, second], source)
    run_boards(store, [first], source, day=1)
    source.boards["co2"] = FetchError(ErrorKind.NETWORK, "it failed")
    run_boards(store, [first, second], source, day=2)
    assert listed(pg_conn) == [("co1", True), ("co2", False)]
    assert open_postings(pg_conn) == ["greenhouse:co1:1"]
    source.boards["co2"] = [posting(second, "1")]
    run_boards(store, [first, second], source, day=3)
    assert listed(pg_conn) == [("co1", True), ("co2", True)]


def test_a_revealed_board_that_a_run_leaves_out_is_unlisted_too(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    first = board("greenhouse", "co1", company="First Co", index=1)
    second = board("greenhouse", "co2", company="Second Co", index=2)
    source = FakeSource(boards={"co1": [posting(first, "1")], "co2": [posting(second, "1")]})
    run_boards(store, [first, second], source)
    pg_conn.execute(
        "update job_ledger.boards set origin = 'public_list', revealed_at = created_at"
        " where token = 'co2'"
    )
    run_boards(store, [first], source, day=1)
    assert listed(pg_conn) == [("co1", True), ("co2", False)]


# --- Decisions (milestone 3) ----------------------------------------------------

DECISION_COLUMNS = (
    "posting_id, run_id, content_hash, seen_event_id, matcher_version, outcome, decided_by,"
    " rule_name, reason_category, reason, not_decided_cause, tags, api_call_id"
)
MEMORY_KEYS = (
    "posting_id",
    "run_id",
    "content_hash",
    "seen_event_id",
    "matcher_version",
    "outcome",
    "decided_by",
    "rule_name",
    "reason_category",
    "reason",
    "cause",
    "tags",
    "api_call_id",
)


def test_both_stores_queue_and_decide_the_story_alike(pg_conn: Any) -> None:
    migrate(pg_conn)
    pg_queues = scenario.decision_story(PgStore(pg_conn))
    memory = MemoryStore()
    memory_queues = scenario.decision_story(memory)
    assert [scenario.queue_of(queue) for queue in pg_queues] == scenario.EXPECTED_QUEUES
    # Hashes, event IDs, texts and current outcomes too.
    assert pg_queues == memory_queues
    rows = pg_conn.execute(
        f"select {DECISION_COLUMNS} from job_ledger.decisions order by decision_id"
    ).fetchall()
    assert rows == [tuple(row[key] for key in MEMORY_KEYS) for row in memory.decisions]
    assert PgStore(pg_conn).open_outcomes() == memory.open_outcomes()
    calls = pg_conn.execute(
        "select run_id, purpose, reserved_usd, cost_usd, input_tokens, output_tokens,"
        " cache_write_tokens, cache_read_tokens, stop_reason, refusal_category, error_kind"
        " from job_ledger.api_calls order by api_call_id"
    ).fetchall()
    assert calls == [
        (
            call["run_id"],
            call["purpose"],
            call["reserved_usd"],
            call["cost_usd"],
            *(
                (0, 0, 0, 0)
                if call["usage"] is None
                else (
                    call["usage"].input_tokens,
                    call["usage"].output_tokens,
                    call["usage"].cache_write,
                    call["usage"].cache_read,
                )
            ),
            call["stop_reason"],
            call["refusal_category"],
            call["error_kind"],
        )
        for call in memory.api_calls.values()
    ]


def test_candidate_texts_and_decisions_are_read_and_written_in_batches(
    pg_conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(pg_conn)
    whole = scenario.decision_story(PgStore(pg_conn))
    pg_conn.execute("drop schema job_ledger cascade")
    migrate(pg_conn)
    monkeypatch.setattr(decisions, "_TEXT_BATCH", 2)
    assert scenario.decision_story(PgStore(pg_conn)) == whole
    # Posting 7's second no_description wrote no row.
    assert scalar(pg_conn, "select count(*) from job_ledger.decisions") == 9


def test_decisions_are_written_in_batches_in_their_order(
    pg_conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    run_id, version, content_hash, event_id = _decided_store(store)
    monkeypatch.setattr(decisions, "_DECISION_BATCH", 2)
    causes = ["cap_reached", "no_description", "api_unavailable", "cap_reached", "output_invalid"]
    rows = [
        _row(content_hash=content_hash, seen_event_id=event_id, outcome="not_decided",
             cause=cause, tags=(f"tag {n}",), **FREE)
        for n, cause in enumerate(causes)
    ]  # fmt: skip
    store.record_decisions(run_id, START, version, rows)
    stored = pg_conn.execute(
        "select not_decided_cause, tags from job_ledger.decisions order by decision_id"
    ).fetchall()
    assert stored == [(cause, [f"tag {n}"]) for n, cause in enumerate(causes)]
    assert scalar(pg_conn, "select not_decided_cause from job_ledger.current_decisions") == (
        "output_invalid"
    )


@pytest.mark.parametrize("table", ["decisions", "matcher_versions"])
def test_decisions_and_matcher_versions_cannot_be_changed_or_removed(
    pg_conn: Any, table: str
) -> None:
    migrate(pg_conn)
    scenario.decision_story(PgStore(pg_conn))
    before = scalar(pg_conn, f"select count(*) from job_ledger.{table}")
    assert before > 0
    for statement in (
        f"update job_ledger.{table} set matcher_version = 'other'",
        f"delete from job_ledger.{table}",
        f"truncate job_ledger.{table} cascade",
    ):
        with pytest.raises(psycopg.errors.RestrictViolation):
            pg_conn.execute(statement)
    assert scalar(pg_conn, f"select count(*) from job_ledger.{table}") == before


def _decided_store(store: Any) -> tuple[int, str, str, int]:
    """A store with one stored posting and a matcher version: (run_id, version, hash, event)."""
    from job_ledger.matching.matcher import matcher_version

    settings = scenario.story_settings()
    version = matcher_version(settings.model, settings.profile_fp, settings.preferences_fp)
    run_discovery(
        [scenario.DECIDED],
        client=CountingClient(),
        store=store,
        now=lambda: START,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={"greenhouse": FakeSource(boards={"storyco": [scenario.intern(1)]}).adapter()},
        read_floor=timedelta(0),
    )
    store.ensure_matcher_version(version, START)
    run_id = store.start_run(
        started_at=START + timedelta(days=1),
        triggered_by="test",
        code_version="test",
        boards_listed=1,
    )
    (candidate,) = store.decision_candidates(run_id, version.id)
    return run_id, version.id, candidate.content_hash, candidate.seen_event_id


def _row(**changes: Any) -> DecisionRow:
    values: dict[str, Any] = {
        "posting_id": scenario.STORY_ID[1],
        "content_hash": "",
        "seen_event_id": 0,
        "outcome": "no_match",
        "decided_by": "rule",
        "rule_name": "outside_country",
        "reason_category": "location",
        "reason": "Every listed location is outside the wanted country.",
    }
    values.update(changes)
    return DecisionRow(**values)


FREE = {"decided_by": None, "rule_name": None, "reason_category": None, "reason": None}
BAD_ROWS = {
    "not decided without a cause": _row(outcome="not_decided", **FREE),
    "decided with a cause": _row(cause="cap_reached"),
    "an unknown cause": _row(outcome="not_decided", cause="tired", **FREE),
    "an unknown outcome": _row(outcome="maybe"),
    "not decided with a reason": _row(
        outcome="not_decided", cause="cap_reached", **{**FREE, "reason": "No."}
    ),
    "a rule without its name": _row(rule_name=None),
    "an unknown rule": _row(rule_name="too_far"),
    "a model decision without its call": _row(decided_by="model", rule_name=None),
    "an unknown reason category": _row(reason_category="mood"),
    "a reason of two lines": _row(reason="One line.\nTwo lines."),
    "a reason of 200 characters": _row(reason="x" * 200),
    "an unknown posting": _row(posting_id="greenhouse:storyco:99"),
    "an unknown call": _row(decided_by="model", rule_name=None, api_call_id=99),
}


@pytest.mark.parametrize("name", BAD_ROWS)
def test_both_stores_refuse_a_decision_that_breaks_a_check(pg_conn: Any, name: str) -> None:
    migrate(pg_conn)
    pg = PgStore(pg_conn)
    memory = MemoryStore()
    for store, error in ((pg, psycopg.errors.IntegrityError), (memory, ValueError)):
        run_id, version, content_hash, event_id = _decided_store(store)
        good = dataclasses.replace(
            BAD_ROWS[name], content_hash=content_hash, seen_event_id=event_id
        )
        with pytest.raises(error):
            store.record_decisions(run_id, START, version, [good])
        # The same row with the check met is stored.
        store.record_decisions(
            run_id, START, version, [_row(content_hash=content_hash, seen_event_id=event_id)]
        )
    assert scalar(pg_conn, "select count(*) from job_ledger.decisions") == 1
    assert len(memory.decisions) == 1


def test_an_unknown_matcher_version_is_refused(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    run_id, _, content_hash, event_id = _decided_store(store)
    row = _row(content_hash=content_hash, seen_event_id=event_id)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        store.record_decisions(run_id, START, "not-a-version", [row])


def test_a_matcher_version_is_stored_once(pg_conn: Any) -> None:
    from job_ledger.matching.matcher import matcher_version

    migrate(pg_conn)
    store = PgStore(pg_conn)
    settings = scenario.story_settings()
    version = matcher_version(settings.model, settings.profile_fp, settings.preferences_fp)
    store.ensure_matcher_version(version, START)
    store.ensure_matcher_version(version, START + timedelta(days=3))
    row = pg_conn.execute(
        "select matcher_version, model, effort, profile_fingerprint, first_used_at"
        " from job_ledger.matcher_versions"
    ).fetchall()
    assert row == [(version.id, version.model, version.effort, settings.profile_fp, START)]


VERSION_PARTS = [
    "model", "effort", "instructions_hash", "rules_hash", "schema_hash", "profile_fingerprint",
    "preferences_fingerprint",
]  # fmt: skip


def test_every_part_of_a_matcher_version_is_tried_below() -> None:
    from job_ledger.matching.matcher import MatcherVersion

    assert [field.name for field in dataclasses.fields(MatcherVersion)] == ["id", *VERSION_PARTS]


@pytest.mark.parametrize("part", VERSION_PARTS)
def test_only_a_new_resume_lets_a_decision_stand(pg_conn: Any, part: str) -> None:
    from job_ledger.matching.matcher import matcher_version

    migrate(pg_conn)
    settings = scenario.story_settings()
    version = matcher_version(settings.model, settings.profile_fp, settings.preferences_fp)
    other = dataclasses.replace(version, id="m1:other", **{part: "other"})
    for store in (PgStore(pg_conn), MemoryStore()):
        run_id, version_id, content_hash, event_id = _decided_store(store)
        assert version_id == version.id
        store.ensure_matcher_version(other, START)
        row = _row(content_hash=content_hash, seen_event_id=event_id)
        store.record_decisions(run_id, START, version_id, [row])
        assert list(store.decision_candidates(run_id, version_id)) == []
        queue = list(store.decision_candidates(run_id, other.id))
        if part == "profile_fingerprint":
            assert queue == []
            # A posting whose answer failed is tried again, still after every other.
            failed = _row(
                content_hash=content_hash,
                seen_event_id=event_id,
                outcome="not_decided",
                cause="output_cut_off",
                **FREE,
            )
            store.record_decisions(run_id, START, version_id, [failed])
            queue = list(store.decision_candidates(run_id, other.id))
        assert [(each.current.judged_alike, each.priority) for each in queue] == [
            (True, 3) if part == "profile_fingerprint" else (False, 2)
        ]


def test_api_call_checks(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    run_id = store.start_run(**RUN)
    insert = (
        "insert into job_ledger.api_calls (run_id, purpose, model, started_at, reserved_usd,"
        " finished_at, cost_usd, stop_reason, error_kind) values (%s, %s, 'm', %s, %s, %s, %s, %s, %s)"
    )
    for values in (
        ("matching", START, Decimal("-0.01"), None, None, None, None),
        ("dreaming", START, Decimal("0.1"), None, None, None, None),
        ("matching", START, Decimal("0.1"), START, None, None, None),
        ("matching", START, Decimal("0.1"), None, Decimal("0.1"), None, None),
        ("matching", START, Decimal("0.1"), START, Decimal("0.1"), "end_turn", "unavailable"),
        ("matching", START, Decimal("0.1"), START, Decimal("0.1"), None, "angry"),
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            pg_conn.execute(insert, (run_id, *values))
    assert scalar(pg_conn, "select count(*) from job_ledger.api_calls") == 0


def test_finishing_a_call_stores_its_decision_in_the_same_transaction(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    run_id, version, content_hash, event_id = _decided_store(store)
    call_id = store.start_api_call(
        run_id,
        purpose="matching",
        model="claude-opus-5-5",
        started_at=START,
        reserved_usd=Decimal("0.115"),
    )
    finish = {
        "finished_at": START,
        "cost_usd": Decimal("0.0342"),
        "usage": Usage(input_tokens=1_800, cache_write_5m=3_000, output_tokens=600),
        "stop_reason": "end_turn",
        "refusal_category": None,
        "error_kind": None,
        "http_status": None,
        "request_id": "req_test",
        "matcher_version": version,
        "run_id": run_id,
    }
    model_row = _row(
        content_hash=content_hash,
        seen_event_id=event_id,
        outcome="match",
        decided_by="model",
        rule_name=None,
        reason_category="fits",
        reason="It fits.",
        api_call_id=call_id,
        tags=("preferred_location",),
    )
    # A decision that breaks a check leaves the call open, at its reserve.
    with pytest.raises(psycopg.errors.CheckViolation):
        store.finish_api_call(
            call_id, **finish, decision=dataclasses.replace(model_row, reason="x\ny")
        )
    assert pg_conn.execute("select finished_at, cost_usd from job_ledger.api_calls").fetchall() == [
        (None, None)
    ]
    assert scalar(pg_conn, "select count(*) from job_ledger.decisions") == 0
    store.finish_api_call(call_id, **finish, decision=model_row)
    assert pg_conn.execute(
        "select cost_usd, input_tokens, output_tokens, cache_write_tokens, cache_read_tokens,"
        " request_id from job_ledger.api_calls"
    ).fetchall() == [(Decimal("0.034200"), 1_800, 600, 3_000, 0, "req_test")]
    assert pg_conn.execute(
        "select outcome, decided_by, api_call_id, tags from job_ledger.current_decisions"
    ).fetchall() == [("match", "model", call_id, ["preferred_location"])]
    # A call is finished once.
    with pytest.raises(ValueError, match="not open"):
        store.finish_api_call(call_id, **finish, decision=None)


def _longer_story_postings(day: int) -> list[Any]:
    """The board on each day of ``_longer_story``."""
    intern = scenario.intern
    first = {
        1: intern(1),
        2: intern(2, vendor_date=START - timedelta(days=5)),
        3: intern(3, vendor_date=START - timedelta(days=1)),
        4: intern(4),
        5: intern(5, vendor_date=START - timedelta(days=20)),
        6: intern(6, description_text="  "),
    }
    if day == 0:
        return list(first.values())
    # Day 1: 2 closes, 3 changes, 4's link moves (a refresh, no event), and two
    # postings first seen together sort differently in "C" and in a locale.
    second = [
        first[1],
        intern(3, vendor_date=START - timedelta(days=1), description_text="Changed text."),
        intern(4, url="https://jobs.example.com/4-moved"),
        first[5],
        first[6],
        intern("Zed"),
        intern("alpha"),
    ]
    if day == 1:
        return second
    if day == 2:
        return [*second, first[2]]  # 2 reopens
    # Day 3 on: posting 1 changes, read by a run that does not decide.
    return [intern(1, description_text="Changed for summer 2027."), *second[1:], first[2]]


def _longer_story(store: Any) -> list[tuple[list[Any], Any]]:
    """Seven runs over a matcher-version change, closes, reopens, refreshes and ties.

    Returns each deciding run's queue and the store's open outcomes after it.
    """
    from job_ledger.matching.decide import run_decisions
    from job_ledger.matching.matcher import matcher_version

    opus = scenario.story_settings()
    sonnet = scenario.story_settings(CLAUDE_MODEL="claude-sonnet-5-5")
    sonnet_no_budget = scenario.story_settings(
        CLAUDE_MODEL="claude-sonnet-5-5", CLAUDE_MONTHLY_BUDGET_USD="0"
    )
    opus_no_budget = scenario.story_settings(CLAUDE_MONTHLY_BUDGET_USD="0")
    days: list[tuple[list[Any], Any]] = []

    def run_day(day: int, settings: Any, claude: Any, *, decide: bool = True) -> None:
        moment = START + timedelta(days=day)
        queue: list[Any] = []

        def hook(run_id: int) -> None:
            version = matcher_version(settings.model, settings.profile_fp, settings.preferences_fp)
            store.ensure_matcher_version(version, moment)
            queue.extend(store.decision_candidates(run_id, version.id))
            run_decisions(
                store=store,
                run_id=run_id,
                settings=settings,
                transport_factory=lambda key: claude,
                now=lambda: moment,
            )

        run_discovery(
            [scenario.DECIDED],
            client=CountingClient(),
            store=store,
            now=lambda: moment,
            triggered_by="test",
            code_version="test",
            request_cap=22,
            adapters={
                "greenhouse": FakeSource(boards={"storyco": _longer_story_postings(day)}).adapter()
            },
            read_floor=timedelta(0),
            before_finish=hook if decide else None,
        )
        if decide:
            days.append((queue, store.open_outcomes()))

    run_day(0, opus, FakeClaude([model_reply("match")] * 5))
    run_day(1, opus, FakeClaude([model_reply("match")] * 3))
    # A new matcher version, and 2 reopened: some answers fail.
    run_day(
        2,
        sonnet,
        FakeClaude(
            [
                model_reply("match"),
                model_reply(stop_reason="max_tokens"),
                model_reply("match"),
                model_reply(stop_reason="refusal", refusal_category="general_harms"),
                model_reply("match"),
                model_reply("match"),
                model_reply("no_match", "level"),
            ]
        ),
    )
    run_day(3, sonnet, FakeClaude(), decide=False)
    # No budget: the failed answers stay last unless their posting changed.
    run_day(4, sonnet_no_budget, FakeClaude())
    run_day(5, sonnet_no_budget, FakeClaude())
    # Another version: a failed answer under the old one is not last any more.
    run_day(6, opus_no_budget, FakeClaude())
    return days


def _queue_view(queue: list[Any]) -> list[Any]:
    return [
        (
            candidate.posting_id,
            candidate.priority,
            candidate.seen_event_id,
            candidate.content_hash,
            None if candidate.current is None else dataclasses.astuple(candidate.current),
        )
        for candidate in queue
    ]


def test_both_stores_agree_on_a_longer_story(pg_conn: Any) -> None:
    migrate(pg_conn)
    memory = MemoryStore()
    pg_days = _longer_story(PgStore(pg_conn))
    memory_days = _longer_story(memory)
    assert [_queue_view(queue) for queue, _ in pg_days] == [
        _queue_view(queue) for queue, _ in memory_days
    ]
    assert [outcomes for _, outcomes in pg_days] == [outcomes for _, outcomes in memory_days]
    rows = pg_conn.execute(
        f"select {DECISION_COLUMNS} from job_ledger.decisions order by decision_id"
    ).fetchall()
    assert rows == [tuple(row[key] for key in MEMORY_KEYS) for row in memory.decisions]
    # The story does what it says. Day 1: Zed before alpha, as "C" sorts them,
    # and 2 is closed, so 7 postings are open.
    ids = [candidate.posting_id.rsplit(":", 1)[1] for candidate in pg_days[1][0]]
    assert ids.index("Zed") < ids.index("alpha")
    assert pg_days[1][1].open_total == 7
    # Day 2: 2 reopened comes first; Zed's answer is cut off and 1's refused.
    assert (pg_days[2][0][0].posting_id, pg_days[2][0][0].priority) == (scenario.STORY_ID[2], 1)
    # Day 5: Zed waits last, its failure kept through day 4's deferral; 1, changed
    # by day 3's run, which did not decide, does not.
    priorities = {c.posting_id.rsplit(":", 1)[1]: c.priority for c in pg_days[4][0]}
    assert priorities == {"1": 2, "6": 2, "Zed": 3}
    assert pg_days[4][1].waiting["output_cut_off"] == 1
    # Day 6, a new version: nothing is last. Zed, found new on day 1 and never
    # judged, counts as new again (A122); what was judged before waits.
    priorities = {c.posting_id.rsplit(":", 1)[1]: c.priority for c in pg_days[5][0]}
    assert priorities.pop("Zed") == 1
    assert set(priorities.values()) == {2}
    missing = scalar(
        pg_conn,
        "select count(*) from job_ledger.open_postings p left join job_ledger.current_decisions d"
        " on d.posting_id = p.posting_id where d.posting_id is null",
    )
    assert missing == 0


def _listed_story(store: Any) -> list[list[tuple[str, int]]]:
    """Three days without a decision: each day's queue, as posting numbers with priorities."""
    days: list[list[tuple[str, int]]] = []

    def run_day(day: int, numbers: Any, listed: Any) -> None:
        moment = START + timedelta(days=day)

        def hook(run_id: int) -> None:
            # What the list's step stores, just before the decisions.
            jobs = [ListJob(f"entry-{n}", posting_id=scenario.STORY_ID[n]) for n in listed]
            # A job that no posting stands for changes nothing.
            store.keep_list(run_id, [*jobs, ListJob("entry-none")] if listed else [], moment)
            queue = store.decision_candidates(run_id, "version")
            days.append([(each.posting_id.rsplit(":", 1)[1], each.priority) for each in queue])

        # The higher its number, the newer a posting is.
        postings = [scenario.intern(n, vendor_date=START - timedelta(days=40 - n)) for n in numbers]
        run_discovery(
            [scenario.DECIDED],
            client=CountingClient(),
            store=store,
            now=lambda: moment,
            triggered_by="test",
            code_version="test",
            request_cap=22,
            adapters={"greenhouse": FakeSource(boards={"storyco": postings}).adapter()},
            read_floor=timedelta(0),
            before_finish=hook,
        )

    run_day(0, (1, 2, 3, 4), (1, 3))
    # New ones come before the backlog, listed or not; within each, the listed first.
    run_day(1, (1, 2, 3, 4, 5, 6), (2, 5))
    # The list could not be read: its newest read still counts, and the older one never.
    run_day(2, (1, 2, 3, 4, 5, 6), ())
    return days


def test_what_the_list_names_is_judged_first_among_its_equals(pg_conn: Any) -> None:
    # SPEC.md, A143: so that few of the list's jobs need a rough score.
    migrate(pg_conn)
    in_database = _listed_story(scenario.store_with_list(pg_conn))
    assert in_database == _listed_story(MemoryStore())
    first, second, third = in_database
    ids = {scenario.STORY_ID[n].rsplit(":", 1)[1]: n for n in range(1, 7)}
    # The first read of a board is a backlog. Without the list the newest goes first.
    assert [(ids[number], priority) for number, priority in first] == [
        (3, 2),
        (1, 2),
        (4, 2),
        (2, 2),
    ]
    assert [(ids[number], priority) for number, priority in second] == [
        (5, 1),
        (6, 1),
        (2, 2),
        (4, 2),
        (3, 2),
        (1, 2),
    ]
    assert third == second


def _seed_spending(store: Any, run_id: int) -> None:
    def call(purpose: str, at: Any, reserve: str, cost: str | None) -> None:
        call_id = store.start_api_call(
            run_id,
            purpose=purpose,
            model="claude-opus-5-5",
            started_at=at,
            reserved_usd=Decimal(reserve),
        )
        if cost is not None:
            store.finish_api_call(
                call_id,
                finished_at=at,
                cost_usd=Decimal(cost),
                usage=None,
                stop_reason=None,
                refusal_category=None,
                error_kind="unavailable",
                http_status=None,
                request_id=None,
                decision=None,
                matcher_version="",
                run_id=run_id,
            )

    now = START + timedelta(days=40)
    call("matching", now - timedelta(days=31), "1.00", "1.00")  # just outside the window
    call("matching", now - timedelta(days=30), "0.50", "2.00")  # cost over its reserve
    call("prep", now - timedelta(days=1), "0.50", None)  # still open: counted at its reserve
    call("matching", now - timedelta(hours=1), "0.115", "0.0342")
    # Exactly the first of the month counts in that month.
    call("matching", datetime(now.year, now.month, 1, tzinfo=UTC), "0.01", "0.01")


def test_spending_counts_31_days_and_open_calls_at_their_reserve(pg_conn: Any) -> None:
    from job_ledger.claude.budget import WINDOW, month_start

    migrate(pg_conn)
    pg = PgStore(pg_conn)
    memory = MemoryStore()
    now = START + timedelta(days=40)
    totals = []
    for store in (pg, memory):
        _seed_spending(store, store.start_run(**RUN))
        totals.append(store.spending(since=now - WINDOW, month_start=month_start(now)))
    assert totals[0] == totals[1]
    assert totals[0] == SpendTotals(
        window_all=Decimal("2.5442"),
        window_matching=Decimal("2.0442"),
        window_calls=4,
        month_all=Decimal("0.5442"),
    )


def test_the_daily_list_shows_matches_and_postings_not_judged(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    scenario.decision_story(store)
    rows = pg_conn.execute(
        "select posting_id, list, preferred_location, not_decided_cause, reason is null,"
        " company_name from job_ledger.daily_list order by posting_id"
    ).fetchall()
    # Day 2 matched 1, 2, 3 and 5 and left 7 without a description; 4 matched on day 1.
    # Every story posting is in a preferred area, so each carries the code's tag.
    ids = scenario.STORY_ID
    not_judged = "passed the rules, not judged"
    assert rows == [
        *((ids[n], "match", True, None, False, "Story Co") for n in (1, 2, 3, 4, 5)),
        (ids[7], not_judged, True, "no_description", True, "Story Co"),
    ]


def test_the_daily_list_flags_unlisted_postings_and_the_models_tags(pg_conn: Any) -> None:
    migrate(pg_conn)
    postings = [
        scenario.intern(1),
        scenario.intern(2, is_listed=False, location="Elsewhere, CA", locations=("Elsewhere, CA",)),
        scenario.intern(3),
    ]
    claude = FakeClaude(
        [
            model_reply("match", tags=["term_not_stated"]),
            model_reply("match"),
            model_reply("no_match", "level"),
        ]
    )
    scenario.decide_once(PgStore(pg_conn), postings, scenario.story_settings(), claude)
    rows = pg_conn.execute(
        "select posting_id, preferred_location, term_not_stated, not_publicly_listed"
        " from job_ledger.daily_list order by posting_id"
    ).fetchall()
    # Posting 3 is no match, so it is not listed.
    assert rows == [
        (scenario.STORY_ID[1], True, True, False),
        (scenario.STORY_ID[2], False, False, True),
    ]


def test_a_board_that_left_the_list_leaves_the_daily_list(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    scenario.decision_story(store)
    other = board("greenhouse", "otherco", company="Other Co", index=2)
    run_boards(store, [other], FakeSource(boards={"otherco": []}), day=5)
    assert scalar(pg_conn, "select count(*) from job_ledger.daily_list") == 0


def test_marking_unlisted_boards_twice_changes_nothing_more(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    first = board("greenhouse", "co1", company="First Co", index=1)
    second = board("greenhouse", "co2", company="Second Co", index=2)
    source = FakeSource(boards={"co1": [posting(first, "1")], "co2": [posting(second, "1")]})
    run_boards(store, [first, second], source)
    at = START + timedelta(days=1)
    run_id = store.start_run(
        started_at=at, triggered_by="test", code_version="test", boards_listed=1
    )
    state = store.ensure_board(first, "boards.test")
    store.record_fetch(run_id, state.board_id, BoardRecord(first, Outcome.RECENT, at))
    store.mark_unlisted(run_id)
    assert listed(pg_conn) == [("co1", True), ("co2", False)]
    store.mark_unlisted(run_id)
    store.finish_run(run_id, finished_at=at, status="complete", requests_sent=1)
    assert listed(pg_conn) == [("co1", True), ("co2", False)]
    assert open_postings(pg_conn) == ["greenhouse:co1:1"]
