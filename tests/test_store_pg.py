"""The PostgreSQL store and the migrations, against a real PostgreSQL server.

These tests need TEST_DATABASE_URL and are skipped without it. CI runs them
against a PostgreSQL service container.
"""

from __future__ import annotations

import os
import time
from datetime import timedelta
from typing import Any

import psycopg
import pytest

import scenario
from fakes import START, board, posting
from job_ledger import report
from job_ledger.migrate import (
    Migration,
    MigrationError,
    load_migrations,
    migrate,
    pending_migrations,
)
from job_ledger.models import BoardRecord, Outcome
from job_ledger.store import PgStore, RunInProgress, connect
from job_ledger.sync import plan_sync

pytestmark = pytest.mark.postgres

TABLES = {"schema_migrations", "boards", "runs", "board_fetches", "postings", "posting_events"}
API_ROLES = ("anon", "authenticated")
RUN = {"started_at": START, "triggered_by": "test", "code_version": "test", "boards_listed": 1}


def scalar(conn: Any, query: str, *params: Any) -> Any:
    row = conn.execute(query, params).fetchone()
    return row[0]


# --- Migrations ---------------------------------------------------------------


def test_migrations_apply_once(pg_conn: Any) -> None:
    assert pending_migrations(pg_conn) == ["0001_discovery"]
    assert migrate(pg_conn) == ["0001_discovery"]
    assert migrate(pg_conn) == []
    assert pending_migrations(pg_conn) == []
    assert scalar(pg_conn, "select count(*) from job_ledger.schema_migrations") == 1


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
        2, "0002_broken", "create table job_ledger.extra (id integer); select 1 / 0;"
    )
    with pytest.raises(psycopg.Error):
        migrate(pg_conn, [*load_migrations(), broken])
    assert scalar(pg_conn, "select to_regclass('job_ledger.extra')") is None
    assert scalar(pg_conn, "select to_regclass('job_ledger.boards')") is None
    assert pending_migrations(pg_conn) == ["0001_discovery"]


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
            pg_conn.execute(f"create role {role} nologin")
    roles = ", ".join(API_ROLES)
    pg_conn.execute(f"alter default privileges grant all on tables to {roles}")
    pg_conn.execute(f"alter default privileges grant usage on schemas to {roles}")
    try:
        migrate(pg_conn)
        for role in API_ROLES:
            assert not scalar(
                pg_conn, "select has_schema_privilege(%s, 'job_ledger', 'usage')", role
            )
            for table in sorted(TABLES | {"run_totals"}):
                assert not scalar(
                    pg_conn,
                    "select has_table_privilege(%s, %s, 'select, insert, update, delete')",
                    role,
                    f"job_ledger.{table}",
                ), f"{role} can reach {table}"
    finally:
        pg_conn.execute(f"alter default privileges revoke all on tables from {roles}")
        pg_conn.execute(f"alter default privileges revoke usage on schemas from {roles}")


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


def test_a_board_is_written_completely_or_not_at_all(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    of = board()
    run_id = store.start_run(**RUN)
    state = store.ensure_board(of, "boards.test")
    bad = posting(of, "2", workplace_type="on the moon")  # breaks a check constraint
    plan = plan_sync({}, [posting(of, "1"), bad], first_read=True)
    record = BoardRecord(of, Outcome.OK, START, postings_seen=2, first_read=True)
    with pytest.raises(psycopg.errors.CheckViolation):
        store.record_fetch(run_id, state.board_id, record, plan)
    assert scalar(pg_conn, "select count(*) from job_ledger.postings") == 0
    assert scalar(pg_conn, "select count(*) from job_ledger.posting_events") == 0
    assert scalar(pg_conn, "select count(*) from job_ledger.board_fetches") == 0
    assert scalar(pg_conn, "select first_read_at from job_ledger.boards") is None


def test_reading_a_board_again_the_same_day_adds_nothing(pg_conn: Any) -> None:
    migrate(pg_conn)
    store = PgStore(pg_conn)
    scenario.run_day(store, 1)
    again = scenario.run_day(store, 1)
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
