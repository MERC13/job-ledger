"""The owner's statuses and the two roles of milestone 4, against a real PostgreSQL.

The roles log in for real here, each with an invented password set from the
SCRAM secret that ``role-password`` makes, and the tests show what each may
and may not do (SPEC.md, A69 to A74). Roles belong to the whole server, so each
test that lets one log in takes LOGIN and the password away again.

These tests need TEST_DATABASE_URL. CI's server checks passwords (SCRAM); a
local throwaway server may trust every local login, and then the wrong-password
check below has nothing to check.
"""

from __future__ import annotations

import base64
import contextlib
import os
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg import conninfo, sql

import conftest
import scenario
from fakes import START
from job_ledger import cli, stages
from job_ledger.database import connect
from job_ledger.maintenance import retention, roles
from job_ledger.migrate import migrate
from job_ledger.owner import owner
from job_ledger.storage.store import PgStore
from test_store_pg import FUNCTIONS, TABLES, VIEWS

pytestmark = pytest.mark.postgres

# Invented, and used only against throwaway local databases.
PASSWORD = "Invented0Password1For2Tests3Only4"
DASHBOARD, OWNER = roles.ROLES
# What the owner's tool reads, and below it the columns it writes.
OWNER_READS = {
    "schema_migrations",
    "boards",
    "postings",
    "open_postings",
    "decisions",
    "current_decisions",
    "owner_status",
    "current_owner_status",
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
    "matcher_versions",
}
OWNER_WRITES = {
    "owner_status": {"posting_id", "status", "applied_on", "reason"},
    "owner_sources": {"posting_id", "url"},
    "application_requests": {"posting_id", "questions"},
    "application_approvals": {"application_id", "sha256"},
    "label_sets": {"matcher_version", "matches", "model_rejects", "rule_rejects", "not_decided"},
    "label_items": {"label_set_id", "position", "posting_id", "decision_id", "stratum", "shown"},
    "labels": {"label_item_id", "is_match", "unsure", "rubric_fp"},
}
# The columns the dashboard writes: the owner's stages (A123), jobs from
# elsewhere (A130) and notes (A145). The database says when.
DASHBOARD_WRITES = {
    "owner_status": {"posting_id", "status", "applied_on", "reason"},
    "outside_jobs": {
        "source",
        "source_key",
        "company",
        "title",
        "location",
        "url",
        "note",
        "posting_id",
    },
    "outside_status": {"outside_job_id", "status", "applied_on"},
    "job_notes": {"posting_id", "outside_job_id", "note"},
}
PRIVILEGES = ("select", "insert", "update", "delete", "truncate", "references", "trigger")
S = scenario.STORY_ID


def scalar(conn: Any, query: Any, *params: Any) -> Any:
    row = conn.execute(query, params or None).fetchone()
    return row[0]


def url_for(role: str, password: str = PASSWORD) -> str:
    params = conninfo.conninfo_to_dict(os.environ["TEST_DATABASE_URL"].strip())
    params.update(user=role, password=password)
    return conninfo.make_conninfo(**params)


@contextlib.contextmanager
def login_allowed(admin: Any, role: str) -> Iterator[str]:
    """Give ``role`` LOGIN and the invented password, as the owner's pasted line does."""
    line = roles.alter_role_line(role, roles.scram_secret(PASSWORD))
    admin.execute(line)
    try:
        yield url_for(role)
    finally:
        admin.execute(
            sql.SQL("alter role {} with nologin password null").format(sql.Identifier(role))
        )


@contextlib.contextmanager
def logged_in(admin: Any, role: str) -> Iterator[Any]:
    with login_allowed(admin, role) as url, connect(url) as conn:
        yield conn


def refused(conn: Any, statement: Any) -> type[psycopg.Error]:
    """The class of error a statement fails with."""
    with pytest.raises(psycopg.Error) as caught:
        conn.execute(statement)
    return type(caught.value)


@pytest.fixture
def story(pg_conn: Any) -> Any:
    """The decision story, the owner's statuses and a packet: rows in every table and view."""
    migrate(pg_conn)
    scenario.decision_story(PgStore(pg_conn))
    scenario.mark_story(pg_conn)
    scenario.packet_story(pg_conn)
    scenario.stored_application(pg_conn)
    scenario.label_story(pg_conn)
    scenario.rating_story(pg_conn)
    scenario.outside_story(pg_conn)
    return pg_conn


# --- owner_status --------------------------------------------------------------------


def test_owner_statuses_cannot_be_changed_or_removed(story: Any) -> None:
    for statement in (
        "update job_ledger.owner_status set status = 'cleared'",
        "delete from job_ledger.owner_status",
        # Without "cascade", the packets that name a status refuse it first.
        "truncate job_ledger.owner_status cascade",
    ):
        with pytest.raises(psycopg.errors.RestrictViolation, match="append-only"):
            story.execute(statement)
    assert scalar(story, "select count(*) from job_ledger.owner_status") == 4


@pytest.mark.parametrize(
    ("values", "error"),
    [
        ("'applied', null, 'a reason'", psycopg.errors.CheckViolation),
        ("'shortlisted', date '2026-01-05', null", psycopg.errors.CheckViolation),
        ("'interested', null, 'a reason'", psycopg.errors.CheckViolation),
        ("'oa_todo', date '2026-01-05', null", psycopg.errors.CheckViolation),
        ("'shortlisted', null, 'a reason'", psycopg.errors.CheckViolation),
        ("'dismissed', null, ''", psycopg.errors.CheckViolation),
        ("'dismissed', null, repeat('x', 200)", psycopg.errors.CheckViolation),
        ("'dismissed', null, E'two\\nlines'", psycopg.errors.CheckViolation),
        ("'dismissed', null, E'a\\rb'", psycopg.errors.CheckViolation),
        ("'labeled', null, null", psycopg.errors.CheckViolation),
    ],
)
def test_each_status_carries_exactly_its_detail(
    story: Any, values: str, error: type[psycopg.Error]
) -> None:
    with pytest.raises(error):
        story.execute(
            "insert into job_ledger.owner_status (posting_id, status, applied_on, reason)"
            f" values ('{S[1]}', {values})"
        )
    story.execute(
        "insert into job_ledger.owner_status (posting_id, status, reason)"
        f" values ('{S[1]}', 'dismissed', repeat('x', 199))"
    )


def test_every_stage_can_be_stored_and_a_dismissal_needs_no_reason(story: Any) -> None:
    for status in (*stages.STAGE_LABELS, "dismissed"):
        assert owner.record(story, S[1], owner.Mark(status)).status == status


def test_applied_may_be_stored_without_a_day(story: Any) -> None:
    """The owner's lists do not always say the day, and none is made up (A132)."""
    story.execute(
        "insert into job_ledger.owner_status (posting_id, status) values (%s, 'applied')", (S[1],)
    )
    stored = owner.current_status(story, S[1])
    assert stored is not None and (stored.status, stored.applied_on) == ("applied", None)
    assert owner.describe(stored) == "applied"


def test_a_status_needs_a_stored_posting(story: Any) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        owner.record(story, "greenhouse:storyco:999", owner.Mark("shortlisted"))


def test_the_latest_row_is_the_current_status(story: Any) -> None:
    current = dict(
        story.execute("select posting_id, status from job_ledger.current_owner_status").fetchall()
    )
    assert current == {S[2]: "shortlisted", S[4]: "applied", S[5]: "cleared"}
    history = story.execute(
        "select posting_id, array_agg(status order by owner_status_id)"
        " from job_ledger.owner_status group by posting_id"
    ).fetchall()
    assert dict(history) == scenario.EXPECTED_MARKS
    assert owner.current_status(story, S[4]).applied_on == START.date()  # type: ignore[union-attr]
    assert owner.current_status(story, S[1]) is None


def test_shortlisted_and_applied_postings_hold_their_text(story: Any) -> None:
    def holds() -> set[str]:
        return {row[0] for row in story.execute("select posting_id from job_ledger.text_holds")}

    assert holds() == {S[2], S[4]}
    owner.record(story, S[2], owner.Mark("dismissed", reason="Invented reason."))
    assert holds() == {S[4]}
    owner.record(story, S[4], owner.Mark("cleared"))
    assert holds() == set()
    owner.record(story, S[5], owner.Mark("applied", applied_on=START.date()))
    assert holds() == {S[5]}
    # Every stage of an application keeps the text, a finished one included.
    for status in stages.STAGE_LABELS:
        owner.record(story, S[1], owner.Mark(status))
        assert holds() == {S[1], S[5]}, status


def test_the_removal_keeps_a_shortlisted_or_applied_postings_text(pg_conn: Any) -> None:
    # Posting 4 of the four-day story closed on day 4, long more than 90 days
    # ago; the others are open on a listed board.
    migrate(pg_conn)
    store = PgStore(pg_conn)
    scenario.run_days(store)
    story = pg_conn
    closed = scenario.ID[4]
    remove = (
        "update job_ledger.postings set description_text = '', text_cleared_at = now()"
        f" where posting_id = '{closed}'"
    )
    for mark in (owner.Mark("shortlisted"), owner.Mark("applied", applied_on=START.date())):
        owner.record(story, closed, mark)
        with pytest.raises(psycopg.errors.CheckViolation, match="a hold keeps"):
            story.execute(remove)
        summary = retention.prune_text(store, now=store.database_now())
        assert (summary.before.held, summary.removed.postings) == (1, 0)
    # Dismissing it releases the hold at once.
    owner.record(story, closed, owner.Mark("dismissed", reason="Invented reason."))
    summary = retention.prune_text(store, now=store.database_now())
    assert (summary.before.held, summary.removed.postings) == (0, 1)
    assert scalar(
        story,
        f"select text_cleared_at is not null from job_ledger.postings where posting_id = '{closed}'",
    )


def test_a_shortlist_landing_during_the_removal_keeps_its_text(pg_conn: Any) -> None:
    # The owner's shortlist is written but not yet committed when the daily
    # run's removal starts. The removal waits for it, then sees the hold
    # (A74). Without the wait it would remove the text of a posting that is
    # shortlisted a moment later.
    migrate(pg_conn)
    store = PgStore(pg_conn)
    scenario.run_days(store)
    closed = scenario.ID[4]
    done: list[Any] = []
    with psycopg.connect(os.environ["TEST_DATABASE_URL"].strip()) as tool:
        owner.record(tool, closed, owner.Mark("shortlisted"))
        removal = threading.Thread(
            target=lambda: done.append(retention.prune_text(store, now=store.database_now()))
        )
        removal.start()
        try:
            deadline = time.monotonic() + 10
            while not scalar(
                tool,
                "select count(*) from pg_locks"
                " where relation = 'job_ledger.owner_status'::regclass and not granted",
            ):
                assert removal.is_alive(), "the removal did not wait for the owner's shortlist"
                assert time.monotonic() < deadline, "the removal never asked for its lock"
                time.sleep(0.05)
        finally:
            tool.commit()
            removal.join(timeout=30)
    assert not removal.is_alive()
    assert done[0].removed.postings == 0
    assert not scalar(
        pg_conn,
        f"select text_cleared_at is not null from job_ledger.postings where posting_id = '{closed}'",
    )


# --- The roles ----------------------------------------------------------------------


def test_the_roles_have_no_right_but_reading_past_row_level_security(pg_conn: Any) -> None:
    migrate(pg_conn)
    for role in roles.ROLES:
        row = pg_conn.execute(
            "select rolcanlogin, rolbypassrls, rolinherit, rolsuper, rolcreaterole, rolcreatedb,"
            " rolreplication, rolpassword is null, rolvaliduntil"
            " from pg_authid where rolname = %s",
            (role,),
        ).fetchone()
        # No login and no password until the owner sets one (A73).
        assert row == (False, True, False, False, False, False, False, True, None), role
        assert not scalar(
            pg_conn,
            "select count(*) from pg_auth_members m join pg_roles r on r.oid = m.member"
            " where r.rolname = %s",
            role,
        ), f"{role} is a member of another role"
    settings = dict(
        pg_conn.execute(
            "select r.rolname, s.setconfig from pg_db_role_setting s"
            " join pg_roles r on r.oid = s.setrole where s.setdatabase = 0"
            " and r.rolname like 'job\\_ledger\\_%'"
        ).fetchall()
    )
    assert settings == {
        DASHBOARD: [
            "statement_timeout=20s",
            "idle_in_transaction_session_timeout=60s",
            "default_transaction_read_only=on",
        ],
        OWNER: ["statement_timeout=20s", "idle_in_transaction_session_timeout=60s"],
    }


def _privileges(conn: Any, role: str) -> set[tuple[str, str]]:
    return {
        (name, privilege)
        for name in sorted(TABLES | VIEWS)
        for privilege in PRIVILEGES
        if scalar(
            conn,
            "select has_table_privilege(%s, %s, %s)",
            role,
            f"job_ledger.{name}",
            privilege,
        )
    }


def test_the_dashboard_may_read_everything_and_add_only_the_owners_jobs(pg_conn: Any) -> None:
    migrate(pg_conn)
    assert _privileges(pg_conn, DASHBOARD) == {(name, "select") for name in TABLES | VIEWS}
    columns = pg_conn.execute(
        "select c.relname, a.attname from pg_attribute a join pg_class c on c.oid = a.attrelid"
        " join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'job_ledger' and a.attnum > 0 and not a.attisdropped"
    ).fetchall()
    for table, column in columns:
        for privilege in ("insert", "update", "references"):
            allowed = privilege == "insert" and column in DASHBOARD_WRITES.get(table, set())
            assert allowed == scalar(
                pg_conn,
                "select has_column_privilege(%s, %s, %s, %s)",
                DASHBOARD,
                f"job_ledger.{table}",
                column,
                privilege,
            ), (table, column, privilege)


def test_the_owner_tool_may_read_what_it_shows_and_write_ten_columns(pg_conn: Any) -> None:
    migrate(pg_conn)
    assert _privileges(pg_conn, OWNER) == {(name, "select") for name in OWNER_READS}
    for table, columns in OWNER_WRITES.items():
        inserts = {
            column
            for (column,) in pg_conn.execute(
                "select attname from pg_attribute where attrelid = %s::regclass"
                " and attnum > 0 and has_column_privilege(%s, attrelid, attnum, 'insert')",
                (f"job_ledger.{table}", OWNER),
            ).fetchall()
        }
        assert inserts == columns
        for privilege in ("update", "references"):
            assert not scalar(
                pg_conn,
                "select has_any_column_privilege(%s, %s, %s)",
                OWNER,
                f"job_ledger.{table}",
                privilege,
            )
    others = (TABLES | VIEWS) - set(OWNER_WRITES)
    for name in sorted(others):
        assert not scalar(
            pg_conn,
            "select has_any_column_privilege(%s, %s, 'insert, update')",
            OWNER,
            f"job_ledger.{name}",
        ), name


def test_neither_role_nor_anyone_may_run_a_function_or_create_anything(pg_conn: Any) -> None:
    migrate(pg_conn)
    sequences = [
        name
        for (name,) in pg_conn.execute(
            "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace"
            " where n.nspname = 'job_ledger' and c.relkind = 'S'"
        ).fetchall()
    ]
    assert "owner_status_owner_status_id_seq" in sequences
    for role in roles.ROLES:
        assert scalar(pg_conn, "select has_schema_privilege(%s, 'job_ledger', 'usage')", role)
        assert not scalar(pg_conn, "select has_schema_privilege(%s, 'job_ledger', 'create')", role)
        for function in FUNCTIONS:
            assert not scalar(
                pg_conn,
                "select has_function_privilege(%s, %s, 'execute')",
                role,
                f"job_ledger.{function}",
            ), (role, function)
        for sequence in sequences:
            assert not scalar(
                pg_conn,
                "select has_sequence_privilege(%s, %s, 'usage, select, update')",
                role,
                f"job_ledger.{sequence}",
            ), (role, sequence)
    # PUBLIC, every role there is, gets nothing on grant_app_roles() either.
    acl = pg_conn.execute(
        "select proacl::text[] from pg_proc where oid = 'job_ledger.grant_app_roles()'::regprocedure"
    ).fetchone()[0]
    assert acl is not None and not [entry for entry in acl if entry.startswith("=")]


def test_a_role_cannot_log_in_before_the_owner_sets_its_password(pg_conn: Any) -> None:
    migrate(pg_conn)
    for role in roles.ROLES:
        # A server that checks passwords refuses the missing one first.
        refusal = "not permitted to log in|password authentication failed"
        with pytest.raises(psycopg.OperationalError, match=refusal):
            connect(url_for(role)).close()


def test_the_dashboard_logged_in_reads_every_row_past_row_level_security(story: Any) -> None:
    scenario.miss_story(story)
    scenario.rough_story(story)
    expected = {
        name: scalar(
            story, sql.SQL("select count(*) from job_ledger.{}").format(sql.Identifier(name))
        )
        for name in sorted(TABLES | VIEWS)
    }
    assert all(expected[name] > 0 for name in TABLES), expected
    with logged_in(story, DASHBOARD) as dashboard:
        assert scalar(dashboard, "select current_user") == DASHBOARD
        seen = {
            name: scalar(
                dashboard,
                sql.SQL("select count(*) from job_ledger.{}").format(sql.Identifier(name)),
            )
            for name in sorted(TABLES | VIEWS)
        }
    assert seen == expected


def test_the_dashboard_logged_in_can_add_the_owners_jobs_and_nothing_else(story: Any) -> None:
    columns = dict(
        story.execute(
            "select table_name, min(column_name) from information_schema.columns"
            " where table_schema = 'job_ledger' and is_identity = 'NO'"
            " and is_generated = 'NEVER' group by table_name"
        ).fetchall()
    )
    with logged_in(story, DASHBOARD) as dashboard:
        # Its sessions start read-only, which even a temporary table obeys.
        assert scalar(dashboard, "show default_transaction_read_only") == "on"
        for statement in (
            "insert into job_ledger.owner_status (posting_id, status) values ('x', 'shortlisted')",
            "create temporary table scratch (id integer)",
        ):
            assert refused(dashboard, statement) is psycopg.errors.ReadOnlySqlTransaction
        # With that switched off, which any session may do, it still lacks the rights.
        dashboard.execute("set default_transaction_read_only = off")
        for name in sorted(TABLES):
            table = sql.Identifier("job_ledger", name)
            column = sql.Identifier(columns[name])
            row = sql.SQL("insert into {} default values").format(table)
            if name in DASHBOARD_WRITES:
                clock = sql.Identifier("added_at" if name == "outside_jobs" else "recorded_at")
                row = sql.SQL("insert into {} ({}) values (now())").format(table, clock)
            for statement in (
                row,
                sql.SQL("update {} set {} = {}").format(table, column, column),
                sql.SQL("delete from {}").format(table),
                sql.SQL("truncate {}").format(table),
            ):
                assert refused(dashboard, statement) is psycopg.errors.InsufficientPrivilege, (
                    statement.as_string(dashboard)
                )
        for statement in (
            "create table job_ledger.scratch (id integer)",
            "create view job_ledger.scratch as select 1 as one",
            "select job_ledger.grant_app_roles()",
            "select nextval('job_ledger.owner_status_owner_status_id_seq')",
            "insert into job_ledger.outside_jobs (outside_job_id, source, source_key, company,"
            " title) overriding system value values (99, 'simplify', 'k', 'c', 't')",
        ):
            assert refused(dashboard, statement) is psycopg.errors.InsufficientPrivilege, statement
        # A new stage is a new row; the database's clock says when.
        assert owner.record(dashboard, S[1], owner.Mark("interested")).status == "interested"
        # In a session of its own, only a transaction that asks to write can.
        dashboard.execute("reset default_transaction_read_only")
        assert scalar(dashboard, "show transaction_read_only") == "on"
        dashboard.execute("begin isolation level read committed read write")
        owner.record(dashboard, S[1], owner.Mark("oa_todo"))
        dashboard.execute(
            "with job as (insert into job_ledger.outside_jobs (source, source_key, company, title)"
            " values ('simplify', 'k', 'Example Beta', 'Intern') returning outside_job_id)"
            " select outside_job_id from job"
        )
        dashboard.execute(
            "insert into job_ledger.outside_status (outside_job_id, status)"
            " select outside_job_id, 'interested' from job_ledger.outside_jobs"
            " where source_key = 'k'"
        )
        dashboard.execute(
            "insert into job_ledger.job_notes (posting_id, note) values (%s, 'one\ntwo')", (S[1],)
        )
        dashboard.execute("commit")
    assert scalar(story, "select count(*) from job_ledger.owner_status") == 6
    assert scalar(story, "select count(*) from job_ledger.outside_status") == 4
    assert scalar(story, "select count(*) from job_ledger.job_notes") == 4


# --- Jobs from elsewhere -------------------------------------------------------------


def test_jobs_from_elsewhere_cannot_be_changed_or_removed(story: Any) -> None:
    for statement in (
        "update job_ledger.outside_jobs set title = 'x'",
        "delete from job_ledger.outside_jobs",
        "truncate job_ledger.outside_jobs cascade",
        "update job_ledger.outside_status set status = 'cleared'",
        "delete from job_ledger.outside_status",
        "truncate job_ledger.outside_status",
    ):
        with pytest.raises(psycopg.errors.RestrictViolation, match="append-only"):
            story.execute(statement)
    current = story.execute(
        "select status, applied_on from job_ledger.current_outside_status"
    ).fetchall()
    assert current == [("rejected", None)]


@pytest.mark.parametrize(
    "changes",
    [
        {"source": "'elsewhere'"},
        {"source_key": "''"},
        {"source_key": "repeat('k', 601)"},
        {"company": "''"},
        {"company": "E'two\\nlines'"},
        {"title": "repeat('t', 301)"},
        {"title": "E'a\\rb'"},
        {"location": "''"},
        {"url": "'javascript:alert(1)'"},
        {"note": "repeat('n', 200)"},
        {"note": "E'two\\nlines'"},
    ],
)
def test_a_job_from_elsewhere_is_one_line_of_plain_text_each(
    story: Any, changes: dict[str, str]
) -> None:
    row = {"source": "'simplify'", "source_key": "'k'", "company": "'c'", "title": "'t'"}
    insert = "insert into job_ledger.outside_jobs ({}) values ({})"
    with pytest.raises(psycopg.errors.CheckViolation):
        story.execute(insert.format(", ".join(row | changes), ", ".join((row | changes).values())))
    story.execute(insert.format(", ".join(row), ", ".join(row.values())))
    # The same job of the same list is stored once.
    with pytest.raises(psycopg.errors.UniqueViolation):
        story.execute(insert.format(", ".join(row), ", ".join(row.values())))


def test_a_stage_from_elsewhere_carries_a_day_only_when_applied(story: Any) -> None:
    job = scalar(story, "select outside_job_id from job_ledger.outside_jobs where url is not null")
    insert = (
        "insert into job_ledger.outside_status (outside_job_id, status, applied_on)"
        " values (%s, %s, %s)"
    )
    for status, day in (("rejected", START.date()), ("shortlisted", None), ("labeled", None)):
        with pytest.raises(psycopg.errors.CheckViolation):
            story.execute(insert, (job, status, day))
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        story.execute(insert, (job + 1000, "applied", None))
    for status in (*stages.STAGE_LABELS, "dismissed", "cleared"):
        if status != "shortlisted":
            story.execute(insert, (job, status, None))


def test_a_note_is_the_latest_row_of_one_job(story: Any) -> None:
    for statement in (
        "update job_ledger.job_notes set note = 'x'",
        "delete from job_ledger.job_notes",
        "truncate job_ledger.job_notes",
    ):
        with pytest.raises(psycopg.errors.RestrictViolation, match="append-only"):
            story.execute(statement)
    notes = "select posting_id is null, note from job_ledger.current_job_notes order by 1"
    assert story.execute(notes).fetchall() == [(False, ""), (True, "An invented\nnote")]

    job = scalar(story, "select min(outside_job_id) from job_ledger.outside_jobs")
    insert = (
        "insert into job_ledger.job_notes (posting_id, outside_job_id, note) values (%s, %s, %s)"
    )
    for row in (
        (None, None, "x"),
        (S[1], job, "x"),
        (S[1], None, "x" * 2001),
        (S[1], None, "two\r\nlines"),
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            story.execute(insert, row)
    for row in (("greenhouse:none:1", None, "x"), (None, job + 1000, "x")):
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            story.execute(insert, row)
    story.execute(insert, (S[1], None, "x" * 2000))


def test_the_owner_logged_in_records_a_status_and_nothing_else(story: Any) -> None:
    with logged_in(story, OWNER) as tool:
        stored = owner.record(tool, S[1], owner.Mark("shortlisted"))
        assert stored.status == "shortlisted"
        assert owner.current_status(tool, S[1]) == stored
        for name in sorted(OWNER_READS):
            scalar(tool, sql.SQL("select count(*) from job_ledger.{}").format(sql.Identifier(name)))
        for name in sorted((TABLES | VIEWS) - OWNER_READS):
            statement = sql.SQL("select count(*) from job_ledger.{}").format(sql.Identifier(name))
            assert refused(tool, statement) is psycopg.errors.InsufficientPrivilege, name
        for statement in (
            # The database's clock says when; the tool cannot.
            "insert into job_ledger.owner_status (posting_id, status, recorded_at)"
            f" values ('{S[1]}', 'shortlisted', now() - interval '1 day')",
            "update job_ledger.owner_status set status = 'cleared'",
            "delete from job_ledger.owner_status",
            "truncate job_ledger.owner_status",
            f"insert into job_ledger.decisions (posting_id) values ('{S[1]}')",
            "insert into job_ledger.owner_sources (posting_id, url, recorded_at)"
            f" values ('{S[1]}', 'https://www.example.com/', now())",
            "delete from job_ledger.owner_sources",
            "update job_ledger.prep_packets set calls = 0",
            "insert into job_ledger.claims (packet_id, position, text, status)"
            " values (1, 99, 'x', 'dropped')",
            "update job_ledger.postings set title = title",
            "delete from job_ledger.boards",
            "create table job_ledger.scratch (id integer)",
            "select job_ledger.grant_app_roles()",
        ):
            assert refused(tool, statement) is psycopg.errors.InsufficientPrivilege, statement
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            owner.record(tool, "greenhouse:storyco:999", owner.Mark("shortlisted"))
    assert scalar(story, "select count(*) from job_ledger.owner_status") == 5


def _grants(conn: Any) -> list[tuple[Any, ...]]:
    """Every grant in the schema and both roles' settings, in a fixed order."""
    relations = conn.execute(
        "select c.relname, c.relacl::text from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'job_ledger' order by c.relname"
    ).fetchall()
    columns = conn.execute(
        "select c.relname, a.attname, a.attacl::text from pg_attribute a"
        " join pg_class c on c.oid = a.attrelid join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'job_ledger' and a.attacl is not null order by 1, 2"
    ).fetchall()
    schema = conn.execute("select nspacl::text from pg_namespace where nspname = 'job_ledger'")
    settings = conn.execute(
        "select r.rolname, s.setconfig from pg_db_role_setting s join pg_roles r on r.oid = s.setrole"
        " where r.rolname like 'job\\_ledger\\_%' order by 1"
    ).fetchall()
    return [*relations, *columns, *schema.fetchall(), *settings]


def test_grant_app_roles_runs_again_and_rebuilds_a_restored_database(pg_conn: Any) -> None:
    migrate(pg_conn)
    granted = _grants(pg_conn)
    assert any(DASHBOARD in str(entry) for entry in granted)
    pg_conn.execute("select job_ledger.grant_app_roles()")
    assert _grants(pg_conn) == granted
    # A restore keeps no grant, and a new database has neither role.
    for role in roles.ROLES:
        pg_conn.execute(sql.SQL("drop owned by {}").format(sql.Identifier(role)))
        pg_conn.execute(sql.SQL("drop role {}").format(sql.Identifier(role)))
    assert not any(DASHBOARD in str(entry) or OWNER in str(entry) for entry in _grants(pg_conn))
    pg_conn.execute("select job_ledger.grant_app_roles()")
    assert _grants(pg_conn) == granted


def test_a_role_already_holding_more_rights_is_refused(pg_conn: Any) -> None:
    migrate(pg_conn)
    for grant, undo in (
        (f"alter role {OWNER} superuser", f"alter role {OWNER} nosuperuser"),
        (f"alter role {OWNER} replication", f"alter role {OWNER} noreplication"),
        (f"alter role {OWNER} createdb", f"alter role {OWNER} nocreatedb"),
        (f"alter role {OWNER} createrole", f"alter role {OWNER} nocreaterole"),
        # A member of another role could SET ROLE to it, NOINHERIT or not.
        (f"grant pg_monitor to {OWNER}", f"revoke pg_monitor from {OWNER}"),
    ):
        pg_conn.execute(grant)
        try:
            with pytest.raises(psycopg.errors.RaiseException, match="rights beyond reading"):
                pg_conn.execute("select job_ledger.grant_app_roles()")
        finally:
            pg_conn.execute(undo)
    # An existing role that lost BYPASSRLS or gained INHERIT gets them back.
    pg_conn.execute(f"alter role {DASHBOARD} nobypassrls inherit")
    pg_conn.execute("select job_ledger.grant_app_roles()")
    assert pg_conn.execute(
        "select rolbypassrls, rolinherit from pg_roles where rolname = %s", (DASHBOARD,)
    ).fetchone() == (True, False)


def test_the_tests_refuse_a_server_where_a_role_can_already_log_in(pg_conn: Any) -> None:
    # Roles belong to the whole server. A role that can already log in means
    # the server is not a throwaway one, and the tests would take its LOGIN
    # and password away.
    migrate(pg_conn)
    conftest.throwaway_server(pg_conn)
    with (
        login_allowed(pg_conn, OWNER),
        pytest.raises(pytest.fail.Exception, match=f"{OWNER} can already log in"),
    ):
        conftest.throwaway_server(pg_conn)
    conftest.throwaway_server(pg_conn)


# --- Passwords (A73) ------------------------------------------------------------------


def test_the_secret_is_the_one_postgresql_makes_from_the_same_salt(pg_conn: Any) -> None:
    probe = "job_ledger_scram_probe"
    pg_conn.execute(f"drop role if exists {probe}")
    pg_conn.execute("set password_encryption = 'scram-sha-256'")
    pg_conn.execute(
        sql.SQL("create role {} nologin password {}").format(
            sql.Identifier(probe), sql.Literal(PASSWORD)
        )
    )
    try:
        made = scalar(pg_conn, "select rolpassword from pg_authid where rolname = %s", probe)
    finally:
        pg_conn.execute(f"drop role {probe}")
    found = roles.SECRET_PATTERN.fullmatch(made)
    assert found is not None
    salt = base64.b64decode(found["salt"])
    assert roles.scram_secret(PASSWORD, salt=salt, iterations=int(found["iterations"])) == made


def test_postgresql_keeps_the_secret_as_given_and_the_password_logs_in(pg_conn: Any) -> None:
    migrate(pg_conn)
    secret = roles.scram_secret(PASSWORD)
    pg_conn.execute(roles.alter_role_line(OWNER, secret))
    try:
        # Stored as it is, not hashed again as if it were a password.
        assert (
            scalar(pg_conn, "select rolpassword from pg_authid where rolname = %s", OWNER) == secret
        )
        with connect(url_for(OWNER)) as conn:
            assert scalar(conn, "select current_user") == OWNER
            method = scalar(conn, "select system_user")
        if method is not None:
            # This server checked the password (CI's does), so a wrong one fails.
            assert method == f"scram-sha-256:{OWNER}"
            with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
                connect(url_for(OWNER, PASSWORD[::-1])).close()
    finally:
        pg_conn.execute(f"alter role {OWNER} with nologin password null")


# --- The commands, logged in as the owner role ----------------------------------------


@pytest.fixture
def tool(story: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The story, with OWNER_DATABASE_URL logging in as the owner role."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(owner, "today", lambda: START.date() + timedelta(days=3))
    with login_allowed(story, OWNER) as url:
        monkeypatch.setenv(owner.URL_NAME, url)
        yield story


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    assert PASSWORD not in captured.out + captured.err
    return code, captured.out, captured.err


def _rows(conn: Any, posting_id: str) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select status, applied_on, reason from job_ledger.owner_status"
        " where posting_id = %s order by owner_status_id",
        (posting_id,),
    ).fetchall()


def test_each_command_writes_one_row_and_a_repeat_writes_nothing(
    tool: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    day = START.date() + timedelta(days=3)
    code, out, err = _run(capsys, "shortlist", f"  {S[1]} ")
    assert code == cli.EXIT_OK and err == ""
    assert out.startswith(
        f"{S[1]}: Software Engineering Intern, Story Co\nshortlisted, recorded at "
    )
    code, out, _ = _run(capsys, "shortlist", S[1])
    assert code == cli.EXIT_OK and "already shortlisted, since " in out
    assert out.endswith("; nothing was written\n")
    assert (
        _run(capsys, "applied", S[1])[1]
        .splitlines()[1]
        .startswith(f"applied on {day.isoformat()}, recorded at ")
    )
    assert _run(capsys, "applied", S[1], "--on", "2026-01-05")[0] == cli.EXIT_OK
    assert "nothing was written" in _run(capsys, "applied", S[1], "--on", "2026-01-05")[1]
    assert _run(capsys, "dismiss", S[1], "--reason", " Too far to commute. ")[0] == cli.EXIT_OK
    assert (
        "nothing was written" in _run(capsys, "dismiss", S[1], "--reason", "Too far to commute.")[1]
    )
    code, out, _ = _run(capsys, "unmark", S[1])
    assert "unmarked (it was dismissed: Too far to commute.)" in out
    assert "nothing to unmark" in _run(capsys, "unmark", S[1])[1]
    assert _rows(tool, S[1]) == [
        ("shortlisted", None, None),
        ("applied", day, None),
        ("applied", START.date(), None),
        ("dismissed", None, "Too far to commute."),
        ("cleared", None, None),
    ]
    assert "nothing to unmark" in _run(capsys, "unmark", S[3])[1]
    assert _rows(tool, S[3]) == []


def test_marked_counts_the_stages_set_on_the_dashboard(
    tool: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    owner.record(tool, S[4], owner.Mark("interview_1_done"))
    owner.record(tool, S[1], owner.Mark("dismissed"))
    lines = _run(capsys, "marked")[1].splitlines()
    assert lines[0].startswith("dismissed (since ")
    assert lines[-1] == (
        "3 posting(s) marked: 1 shortlisted, 0 applied, 1 dismissed, 1 interview 1 complete"
    )


def test_marked_lists_the_current_statuses_and_one_postings_history(
    tool: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _run(capsys, "marked", "--verbose")
    assert code == cli.EXIT_OK, err
    lines = out.splitlines()
    # Newest first; the posting dismissed and then unmarked is not listed.
    assert lines[0].startswith("applied on 2026-01-05 (since ")
    assert lines[1] == f"  {S[4]}: Software Engineering Intern, Story Co"
    assert lines[2].startswith("shortlisted (since ")
    assert lines[-1] == "2 posting(s) marked: 1 shortlisted, 1 applied, 0 dismissed"
    code, out, _ = _run(capsys, "marked", S[5])
    lines = out.splitlines()
    assert lines[:2] == [
        f"{S[5]}: Software Engineering Intern, Story Co",
        "open: yes; current decision: match",
    ]
    assert lines[2].endswith("dismissed: Invented reason: the team is too far.")
    assert lines[3].endswith("unmarked")
    assert _run(capsys, "marked", S[1])[1].endswith("no status recorded\n")


def test_nothing_marked_says_so(pg_conn: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    migrate(pg_conn)
    with login_allowed(pg_conn, OWNER) as url:
        monkeypatch.setenv(owner.URL_NAME, url)
        assert _run(capsys, "marked") == (cli.EXIT_OK, "nothing is marked\n", "")


def test_a_mark_on_a_posting_that_is_not_an_open_match_warns(
    tool: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(capsys, "applied", S[7])[2] == "warning: this posting is not decided yet\n"
    tool.execute(
        "update job_ledger.postings set status = 'closed', closed_at = now()"
        f" where posting_id = '{S[3]}'"
    )
    code, _, err = _run(capsys, "shortlist", S[3])
    assert code == cli.EXIT_OK
    assert err == "warning: this posting is no longer open: it closed, or its board left the list\n"
    # Dismissing needs no warning.
    assert _run(capsys, "dismiss", S[7], "--reason", "No.")[2] == ""


def test_an_unknown_posting_is_refused_and_nothing_is_written(
    tool: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _run(capsys, "shortlist", "greenhouse:storyco:999")
    assert code == cli.EXIT_USAGE
    assert "no stored posting has the ID 'greenhouse:storyco:999'" in err
    assert scalar(tool, "select count(*) from job_ledger.owner_status") == 4


def test_the_tool_refuses_any_login_but_the_owner_role(
    story: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The pipeline's own address, which could write everything.
    monkeypatch.setenv(owner.URL_NAME, os.environ["TEST_DATABASE_URL"])
    code, out, err = _run(capsys, "shortlist", S[1])
    assert (code, out) == (cli.EXIT_USAGE, "")
    assert "OWNER_DATABASE_URL must log in as job_ledger_owner" in err
    assert scalar(story, "select count(*) from job_ledger.owner_status") == 4


def test_the_tool_waits_for_a_migration(tool: Any, capsys: pytest.CaptureFixture[str]) -> None:
    tool.execute("delete from job_ledger.schema_migrations where version = 6")
    code, _, err = _run(capsys, "shortlist", S[1])
    assert code == cli.EXIT_DATABASE
    assert "1 migration(s) behind the code" in err
    assert _rows(tool, S[1]) == []


def test_a_missing_privilege_is_a_database_error(
    tool: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    tool.execute(f"revoke insert on job_ledger.owner_status from {OWNER}")
    code, _, err = _run(capsys, "shortlist", S[1])
    assert code == cli.EXIT_DATABASE
    assert "the database user lacks a privilege this needs" in err
    assert "InsufficientPrivilege, SQLSTATE 42501" in err
    url = os.environ[owner.URL_NAME]
    assert url not in err
