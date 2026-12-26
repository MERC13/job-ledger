"""The weekly backup against a real PostgreSQL: counts and digests in the dump's own
snapshot, and the restore check, with pg_dump and pg_restore stood in for.

These tests need TEST_DATABASE_URL. The real tools run in the "Backup round trip"
workflow, which has Docker and the pinned image.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from psycopg import sql

import scenario
from job_ledger import cli
from job_ledger.cli import wiring
from job_ledger.database import connect
from job_ledger.maintenance import backup
from job_ledger.maintenance.backup import BackupError, Counts, Facts
from job_ledger.migrate import load_migrations, migrate
from job_ledger.storage.store import PgStore

pytestmark = pytest.mark.postgres

IMAGE = "postgres:17@sha256:" + "cd" * 32
# Every migration this code holds is applied before the dump.
APPLIED = f"migrations: {len(load_migrations())} applied, each checksum matches the code"
APPEND_ONLY = "append-only triggers: in place on 21 of 21 tables"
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
SEQUENCES = {
    "outside_jobs_outside_job_id_seq",
    "outside_status_outside_status_id_seq",
    "job_notes_job_note_id_seq",
    "ratings_rating_id_seq",
    "rough_ratings_rough_rating_id_seq",
    "api_calls_api_call_id_seq",
    "application_approvals_approval_id_seq",
    "application_packets_application_id_seq",
    "application_questions_question_id_seq",
    "application_requests_request_id_seq",
    "boards_board_id_seq",
    "claims_claim_id_seq",
    "companies_company_id_seq",
    "decisions_decision_id_seq",
    "label_items_label_item_id_seq",
    "label_sets_label_set_id_seq",
    "labels_label_id_seq",
    "owner_sources_owner_source_id_seq",
    "owner_status_owner_status_id_seq",
    "posting_events_event_id_seq",
    "prep_packets_packet_id_seq",
    "runs_run_id_seq",
    "sources_source_id_seq",
}
SAVED = "job_ledger_saved"


def scalar(conn: Any, query: str, *params: Any) -> Any:
    row = conn.execute(query, params or None).fetchone()
    return row[0]


@pytest.fixture
def url() -> str:
    return os.environ["TEST_DATABASE_URL"].strip()


@pytest.fixture
def story(pg_conn: Any) -> Iterator[Any]:
    """The decision story's invented rows and the owner's statuses, in every table of the schema."""
    pg_conn.execute(f"drop schema if exists {SAVED} cascade")
    migrate(pg_conn)
    scenario.decision_story(PgStore(pg_conn))
    scenario.mark_story(pg_conn)
    scenario.packet_story(pg_conn)
    scenario.stored_application(pg_conn)
    scenario.label_story(pg_conn)
    scenario.rating_story(pg_conn)
    scenario.outside_story(pg_conn)
    scenario.miss_story(pg_conn)
    scenario.rough_story(pg_conn)
    yield pg_conn
    pg_conn.execute(f"drop schema if exists {SAVED} cascade")


def facts_of(conn: Any) -> Facts:
    with backup.consistent_read(conn):
        return backup.take_facts(conn)


def facts_in_snapshot(url: str, snapshot: str) -> Facts:
    """What a second session sees after importing a snapshot, as pg_dump does."""
    with connect(url) as other, other.transaction():
        other.execute("set transaction isolation level repeatable read, read only")
        other.execute(sql.SQL("set transaction snapshot {}").format(sql.Literal(snapshot)))
        for statement in backup._SESSION:
            other.execute(statement)
        return backup.take_facts(other)


def listing_for(facts: Facts) -> str:
    """A pg_restore --list for an archive that holds these tables and sequences."""
    lines = [";", ";     Dumped by pg_dump version: 17.12 (Debian 17.12-1.pgdg13+1)", ";"]
    lines += ["1; 2615 1 SCHEMA - job_ledger postgres"]
    lines += [
        f"{n}; 0 1 TABLE DATA job_ledger {name} postgres" for n, name in enumerate(facts.tables)
    ]
    lines += [
        f"{n}; 0 0 SEQUENCE SET job_ledger {name} postgres"
        for n, name in enumerate(facts.sequences)
    ]
    return "\n".join(lines) + "\n"


def done(stdout: str = "", stderr: str = "", code: int = 0) -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess([], code, stdout.encode(), stderr.encode())


class FakeTools:
    """pg_dump and pg_restore stood in for, against the test database.

    The stand-in pg_dump imports the snapshot it is given, as the real one
    does, and notes what it saw. The stand-in restore runs ``restore``.
    """

    def __init__(
        self,
        url: str,
        *,
        failures: list[subprocess.CompletedProcess[bytes]] | None = None,
        before_dump: Callable[[], None] | None = None,
        restore: Callable[[], subprocess.CompletedProcess[bytes]] | None = None,
        listing: Callable[[Facts], str] = listing_for,
    ) -> None:
        self.url = url
        self.failures = list(failures or [])
        self.before_dump = before_dump
        self.restore = restore
        self.listing = listing
        self.calls: list[tuple[list[str], dict[str, str], bool]] = []
        self.prepared = False
        self.dumped: Facts | None = None

    def prepare(self) -> None:
        self.prepared = True

    def file(self, name: str) -> str:
        return f"/backup/{name}"

    def run(
        self, args: Any, *, folder: Path, env: Any, writable: bool
    ) -> subprocess.CompletedProcess[bytes]:
        args = list(args)
        self.calls.append((args, dict(env), writable))
        if args[0] == "pg_dump":
            if self.failures:
                # A pg_dump that fails can leave part of its file behind.
                (folder / backup.DUMP_NAME).write_bytes(b"PGDMP partial invented archive")
                return self.failures.pop(0)
            if self.before_dump:
                self.before_dump()
            snapshot = next((a.split("=", 1)[1] for a in args if a.startswith("--snapshot=")), None)
            if snapshot:
                self.dumped = facts_in_snapshot(self.url, snapshot)
            else:
                with connect(self.url) as conn:
                    self.dumped = facts_of(conn)
            (folder / backup.DUMP_NAME).write_bytes(b"PGDMP invented archive")
            return done()
        if args[:2] == ["pg_restore", "--list"]:
            assert self.dumped is not None
            return done(stdout=self.listing(self.dumped))
        assert args[0] == "pg_restore" and self.restore is not None
        return self.restore()


# --- Facts --------------------------------------------------------------------------


def test_the_facts_cover_every_table_and_sequence(story: Any) -> None:
    facts = facts_of(story)
    assert set(facts.tables) == TABLES
    assert set(facts.sequences) == SEQUENCES
    for name, table in facts.tables.items():
        assert table.rows == scalar(story, f"select count(*) from job_ledger.{name}"), name
        assert re.fullmatch(r"[0-9a-f]{32}", table.digest)
        assert table.row_security, name
        assert table.append_only == (name in backup.APPEND_ONLY_TABLES), name
    assert all(table.rows > 0 for table in facts.tables.values()), facts.tables
    for name, sequence in facts.sequences.items():
        table, column = {
            "api_calls_api_call_id_seq": ("api_calls", "api_call_id"),
            "application_approvals_approval_id_seq": ("application_approvals", "approval_id"),
            "application_packets_application_id_seq": ("application_packets", "application_id"),
            "application_questions_question_id_seq": ("application_questions", "question_id"),
            "application_requests_request_id_seq": ("application_requests", "request_id"),
            "boards_board_id_seq": ("boards", "board_id"),
            "claims_claim_id_seq": ("claims", "claim_id"),
            "companies_company_id_seq": ("companies", "company_id"),
            "decisions_decision_id_seq": ("decisions", "decision_id"),
            "label_items_label_item_id_seq": ("label_items", "label_item_id"),
            "label_sets_label_set_id_seq": ("label_sets", "label_set_id"),
            "job_notes_job_note_id_seq": ("job_notes", "job_note_id"),
            "labels_label_id_seq": ("labels", "label_id"),
            "outside_jobs_outside_job_id_seq": ("outside_jobs", "outside_job_id"),
            "outside_status_outside_status_id_seq": ("outside_status", "outside_status_id"),
            "owner_sources_owner_source_id_seq": ("owner_sources", "owner_source_id"),
            "owner_status_owner_status_id_seq": ("owner_status", "owner_status_id"),
            "posting_events_event_id_seq": ("posting_events", "event_id"),
            "prep_packets_packet_id_seq": ("prep_packets", "packet_id"),
            "ratings_rating_id_seq": ("ratings", "rating_id"),
            "rough_ratings_rough_rating_id_seq": ("rough_ratings", "rough_rating_id"),
            "runs_run_id_seq": ("runs", "run_id"),
            "sources_source_id_seq": ("sources", "source_id"),
        }[name]
        assert sequence.is_called
        assert sequence.last_value >= scalar(story, f"select max({column}) from job_ledger.{table}")


def test_the_append_only_tables_are_those_whose_triggers_reject_changes(pg_conn: Any) -> None:
    migrate(pg_conn)
    rows = pg_conn.execute(
        "select distinct c.relname from pg_trigger t join pg_class c on c.oid = t.tgrelid"
        " where t.tgfoid = 'job_ledger.reject_change()'::regprocedure"
    ).fetchall()
    assert {name for (name,) in rows} == backup.APPEND_ONLY_TABLES
    assert {
        n for n, t in facts_of(pg_conn).tables.items() if t.append_only
    } == backup.APPEND_ONLY_TABLES


def test_a_digest_follows_every_value_and_not_the_order_on_disk(story: Any) -> None:
    before = facts_of(story).tables["companies"]
    name = scalar(story, "select name from job_ledger.companies order by company_id limit 1")
    story.execute("update job_ledger.companies set name = name || ' ' where name = %s", (name,))
    changed = facts_of(story).tables["companies"]
    assert changed.rows == before.rows
    assert changed.digest != before.digest
    # Put back: the row now sits elsewhere on disk, and the digest is as before.
    story.execute("update job_ledger.companies set name = %s where name = %s", (name, name + " "))
    assert facts_of(story).tables["companies"] == before


def test_the_digest_does_not_depend_on_the_sessions_time_zone(story: Any) -> None:
    before = facts_of(story)
    story.execute("set timezone = 'Pacific/Auckland'")
    story.execute("set datestyle = 'SQL, DMY'")
    assert facts_of(story) == before


def test_another_session_importing_the_snapshot_sees_exactly_the_counted_rows(
    story: Any, url: str
) -> None:
    before = facts_of(story)
    with backup.consistent_read(story):
        snapshot = backup.export_snapshot(story)
        # A row arrives after the export and before the counting.
        with connect(url) as writer:
            writer.execute("insert into job_ledger.companies (name) values ('Late Co')")
        counted = backup.take_facts(story)
        # Rows follow the snapshot; sequence values never do, in pg_dump either.
        assert counted.tables == before.tables
        assert facts_in_snapshot(url, snapshot).tables == counted.tables
    now = facts_of(story)
    assert now.tables["companies"].rows == counted.tables["companies"].rows + 1


# --- The dump side ------------------------------------------------------------------


def test_the_dump_counts_what_pg_dump_reads_even_when_a_row_arrives_meanwhile(
    story: Any, url: str, tmp_path: Path
) -> None:
    def late_write() -> None:
        with connect(url) as writer:
            writer.execute("insert into job_ledger.companies (name) values ('Late Co')")

    tools = FakeTools(url, before_dump=late_write)
    out = tmp_path / "backup"
    outcome = backup.dump(url, out, tools)
    counts = backup.parse_counts((out / backup.COUNTS_NAME).read_text(encoding="utf-8"))
    assert counts.snapshot == "shared"
    assert tools.dumped is not None
    assert counts.facts.tables == tools.dumped.tables
    assert counts.facts.tables["companies"].rows == facts_of(story).tables["companies"].rows - 1
    assert counts.pg_dump == "17.12"
    assert counts.server_version == int(scalar(story, "show server_version_num"))
    assert tools.prepared
    ((dump_args, env, writable), (list_args, list_env, list_writable)) = tools.calls
    assert dump_args[0] == "pg_dump" and writable
    assert [a for a in dump_args if a.startswith("--snapshot=")]
    assert list_args == ["pg_restore", "--list", "/backup/job_ledger.dump"]
    assert list_env == {} and not list_writable
    # The address reaches the tools only as libpq variables.
    assert env == backup.connection_from(url).environment
    hidden = [value for value, _ in backup.connection_from(url).secrets]
    assert hidden
    assert not [a for a in dump_args if "postgresql://" in a or any(v in a for v in hidden)]
    assert outcome.lines[0] == (
        f"counts taken in the dump's own snapshot: {len(TABLES)} tables, "
        f"{counts.facts.rows} rows, {len(SEQUENCES)} sequences"
    )
    assert outcome.warnings == []


def test_the_dump_counts_in_the_snapshot_it_exports_even_when_a_row_arrives_before_counting(
    story: Any, url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = facts_of(story).tables
    export = backup.export_snapshot

    def export_then_write(conn: Any) -> str:
        snapshot = export(conn)
        # Committed by another session after the export, before the counting.
        with connect(url) as writer:
            writer.execute("insert into job_ledger.companies (name) values ('Late Co')")
        return snapshot

    monkeypatch.setattr(backup, "export_snapshot", export_then_write)
    tools = FakeTools(url)
    out = tmp_path / "backup"
    backup.dump(url, out, tools)
    counts = backup.parse_counts((out / backup.COUNTS_NAME).read_text(encoding="utf-8"))
    assert counts.snapshot == "shared"
    assert tools.dumped is not None
    assert counts.facts.tables == tools.dumped.tables
    # The late row is in neither the counts nor what pg_dump read.
    assert counts.facts.tables == before
    assert scalar(story, "select count(*) from job_ledger.companies where name = 'Late Co'") == 1
    assert facts_of(story).tables["companies"].rows == before["companies"].rows + 1


def test_the_dump_falls_back_when_the_pooler_refuses_the_snapshot(
    story: Any, url: str, tmp_path: Path
) -> None:
    refused = done(
        stderr='pg_dump: error: query failed: ERROR:  invalid snapshot identifier: "0-1"\n',
        code=1,
    )
    tools = FakeTools(url, failures=[refused])
    outcome = backup.dump(url, tmp_path, tools)
    counts = backup.parse_counts((tmp_path / backup.COUNTS_NAME).read_text(encoding="utf-8"))
    assert counts.snapshot == "separate"
    assert counts.facts == facts_of(story)
    first, second = (call[0] for call in tools.calls[:2])
    assert [a for a in first if a.startswith("--snapshot=")]
    assert not [a for a in second if a.startswith("--snapshot")]
    assert outcome.warnings and "snapshot" in outcome.warnings[0]
    assert outcome.lines[0].startswith("counts taken just before the dump:")


def test_a_failed_dump_reports_no_secret_and_leaves_no_file(
    story: Any, url: str, tmp_path: Path
) -> None:
    params = backup.connection_from(url).params
    message = (
        f'pg_dump: error: connection to server at "{params["host"]}", port {params["port"]} '
        f'failed: FATAL:  password authentication failed for user "{params["user"]}"\n'
        "DETAIL:  Key (name)=(Story Co) already exists.\n"
    )
    tools = FakeTools(url, failures=[done(stderr=message, code=1)])
    with pytest.raises(BackupError) as caught:
        backup.dump(url, tmp_path, tools)
    text = str(caught.value)
    assert "pg_dump failed" in text and "password authentication failed" in text
    for value in (params["host"], params["user"], "Story Co"):
        assert value not in text
    assert not (tmp_path / backup.DUMP_NAME).exists()
    assert not (tmp_path / backup.COUNTS_NAME).exists()


def test_a_dump_that_holds_no_data_for_a_table_is_refused(
    story: Any, url: str, tmp_path: Path
) -> None:
    def without_postings(facts: Facts) -> str:
        return listing_for(facts).replace("TABLE DATA job_ledger postings ", "TABLE job_ledger x ")

    with pytest.raises(BackupError, match="no data for table postings"):
        backup.dump(url, tmp_path, FakeTools(url, listing=without_postings))
    assert not (tmp_path / backup.COUNTS_NAME).exists()


def test_the_dump_command_prints_names_and_numbers_only(
    story: Any,
    url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(wiring, "make_backup_tools", lambda image: FakeTools(url))
    summary = tmp_path / "summary.md"
    out = tmp_path / "backup"
    args = ["--image", IMAGE, "--out", str(out), "--summary-file", str(summary)]
    assert cli.main(["backup-dump", *args]) == cli.EXIT_OK
    printed = capsys.readouterr()
    written = (out / backup.COUNTS_NAME).read_text(encoding="utf-8") + summary.read_text("utf-8")
    for text in (printed.out, printed.err, written):
        for private in ("Story Co", "storyco", "Software Engineering Intern", "Harbor City"):
            assert private not in text
    assert "### Backup" in summary.read_text(encoding="utf-8")
    data = json.loads((out / backup.COUNTS_NAME).read_text(encoding="utf-8"))
    assert set(data["tables"]) == TABLES


# --- The check side -----------------------------------------------------------------


def _backup_of(conn: Any, folder: Path) -> Counts:
    """counts.json for the database as it is, and a stand-in dump beside it."""
    counts = Counts(
        taken_at="2026-01-05T13:17:00Z",
        server_version=170012,
        pg_dump="17.12",
        snapshot="shared",
        archive_entries=94,
        facts=facts_of(conn),
    )
    (folder / backup.COUNTS_NAME).write_text(backup.counts_text(counts), encoding="utf-8")
    (folder / backup.DUMP_NAME).write_bytes(b"PGDMP invented archive")
    return counts


def _restorer(url: str, damage: str | None = None) -> Callable[[], Any]:
    """A stand-in restore: the saved schema comes back, then ``damage`` is done to it."""

    def restore() -> subprocess.CompletedProcess[bytes]:
        with connect(url) as conn:
            conn.execute(f"alter schema {SAVED} rename to job_ledger")
            if damage:
                conn.execute(damage)
        return done()

    return restore


def _saved(story: Any, folder: Path) -> Counts:
    counts = _backup_of(story, folder)
    story.execute(f"alter schema job_ledger rename to {SAVED}")
    return counts


def test_a_faithful_restore_matches_line_by_line(story: Any, url: str, tmp_path: Path) -> None:
    counts = _saved(story, tmp_path)
    tools = FakeTools(url, restore=_restorer(url))
    outcome, ok = backup.check(tmp_path, url, tools)
    assert ok, outcome.lines
    ((args, env, writable),) = tools.calls
    database = backup.connection_from(url).params["dbname"]
    assert args == backup.pg_restore_args(tools, database)
    assert not writable and env == backup.connection_from(url).environment
    assert outcome.lines[-1] == "result: the backup restores, and it matches what was dumped"
    rows = counts.facts.tables["postings"].rows
    assert f"postings: {rows} rows at dump, {rows} restored, same" in outcome.lines
    assert f"row-level security: on for {len(TABLES)} of {len(TABLES)} tables" in outcome.lines
    assert APPEND_ONLY in outcome.lines
    assert APPLIED in outcome.lines
    assert len(outcome.lines) == len(TABLES) + len(SEQUENCES) + 4


@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        (
            "delete from job_ledger.board_fetches where ctid = (select min(ctid) from job_ledger.board_fetches)",
            ["board_fetches: {n} rows at dump, {m} restored, different row count"],
        ),
        (
            "update job_ledger.postings set title = title || '!' where ctid = (select min(ctid) from job_ledger.postings)",
            ["postings: {n} rows at dump, {n} restored, different content"],
        ),
        (
            "alter table job_ledger.postings disable row level security",
            [
                "postings: {n} rows at dump, {n} restored, row-level security differs",
                f"row-level security: on for {len(TABLES) - 1} of {len(TABLES)} tables",
            ],
        ),
        (
            "drop trigger decisions_no_truncate on job_ledger.decisions",
            [
                "decisions: {n} rows at dump, {n} restored, triggers differ",
                "append-only triggers: in place on 20 of 21 tables",
            ],
        ),
        (
            "alter table job_ledger.posting_events disable trigger posting_events_append_only",
            [
                "posting_events: {n} rows at dump, {n} restored, triggers differ",
                "append-only triggers: in place on 20 of 21 tables",
            ],
        ),
        (
            "alter table job_ledger.decisions disable trigger decisions_no_truncate",
            [
                "decisions: {n} rows at dump, {n} restored, triggers differ",
                "append-only triggers: in place on 20 of 21 tables",
            ],
        ),
        (
            "update job_ledger.schema_migrations set checksum = 'x' where version = 2",
            [
                "schema_migrations: {n} rows at dump, {n} restored, different content",
                "migrations: migration 0002 has changed since it was applied",
            ],
        ),
        (
            "select setval('job_ledger.runs_run_id_seq', 999)",
            ["sequence runs_run_id_seq: {s} at dump, 999 restored, different"],
        ),
        (
            "drop table job_ledger.board_fetches cascade",
            ["board_fetches: {n} rows at dump, missing from the restore"],
        ),
    ],
    ids=[
        "lost row",
        "changed value",
        "no row-level security",
        "dropped trigger",
        "disabled trigger",
        "disabled truncate trigger",
        "changed migration",
        "moved sequence",
        "lost table",
    ],
)
def test_a_restore_that_differs_fails_and_says_where(
    story: Any, url: str, tmp_path: Path, damage: str, expected: list[str]
) -> None:
    counts = _saved(story, tmp_path)
    outcome, ok = backup.check(tmp_path, url, FakeTools(url, restore=_restorer(url, damage)))
    assert not ok
    table = re.match(r"(?:sequence )?(\w+)", expected[0])[1]  # type: ignore[index]
    n = counts.facts.tables[table].rows if table in counts.facts.tables else 0
    s = counts.facts.sequences["runs_run_id_seq"].last_value
    failed = [line for line in outcome.lines if not line.startswith("result:")]
    differences = [line for line in failed if not _is_ok_line(line)]
    assert differences == [text.format(n=n, m=n - 1, s=s) for text in expected]
    assert outcome.lines[-1] == f"result: {len(expected)} difference(s)"


def _is_ok_line(line: str) -> bool:
    return (
        line.endswith(", same")
        or re.fullmatch(r"row-level security: on for (\d+) of \1 tables", line) is not None
        or line == APPEND_ONLY
        or line.startswith(APPLIED)
    )


def test_the_restore_database_must_be_empty(story: Any, url: str, tmp_path: Path) -> None:
    _backup_of(story, tmp_path)
    tools = FakeTools(url, restore=_restorer(url))
    with pytest.raises(BackupError, match="already has a job_ledger schema"):
        backup.check(tmp_path, url, tools)
    assert tools.calls == []


def test_a_failed_restore_reports_no_row_content(story: Any, url: str, tmp_path: Path) -> None:
    _saved(story, tmp_path)
    message = (
        'pg_restore: error: COPY failed for table "companies": ERROR:  duplicate key value '
        'violates unique constraint "companies_name_key"\n'
        "DETAIL:  Key (name)=(Story Co) already exists.\n"
        'CONTEXT:  COPY companies, line 1: "1\tStory Co"\n'
    )
    tools = FakeTools(url, restore=lambda: done(stderr=message, code=1))
    with pytest.raises(BackupError) as caught:
        backup.check(tmp_path, url, tools)
    assert "pg_restore failed" in str(caught.value)
    assert "Story Co" not in str(caught.value)


def test_the_check_command_exits_1_on_a_difference_and_writes_the_summary(
    story: Any,
    url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _saved(story, tmp_path)
    damage = "delete from job_ledger.board_fetches"
    monkeypatch.setattr(
        wiring, "make_backup_tools", lambda image: FakeTools(url, restore=_restorer(url, damage))
    )
    monkeypatch.setenv("RESTORE_DATABASE_URL", url)
    summary = tmp_path / "summary.md"
    args = ["--dir", str(tmp_path), "--image", IMAGE, "--summary-file", str(summary)]
    assert cli.main(["backup-check", *args]) == cli.EXIT_RUN_FAILED
    out = capsys.readouterr().out
    assert "board_fetches:" in out and "different row count" in out
    text = summary.read_text(encoding="utf-8")
    assert "### Restore test" in text and "**differs**: board_fetches" in text
    assert "Story Co" not in out + text


def test_the_check_command_passes_a_faithful_restore(
    story: Any, url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _saved(story, tmp_path)
    monkeypatch.setattr(
        wiring, "make_backup_tools", lambda image: FakeTools(url, restore=_restorer(url))
    )
    monkeypatch.setenv("RESTORE_DATABASE_URL", url)
    assert cli.main(["backup-check", "--dir", str(tmp_path), "--image", IMAGE]) == cli.EXIT_OK


def test_the_round_trip_seed_fills_every_table(pg_conn: Any, url: str) -> None:
    import backup_seed

    backup_seed.seed(url)
    facts = facts_of(pg_conn)
    assert set(facts.tables) == TABLES
    assert all(table.rows > 0 for table in facts.tables.values()), facts.tables
    with pytest.raises(SystemExit, match="must name"):
        backup_seed.main({"SEED_DATABASE_URL": "postgresql://u:p@db.example.net/x_test"})
    with pytest.raises(SystemExit, match="must name"):
        backup_seed.main({"SEED_DATABASE_URL": "postgresql://u:p@localhost/production"})
    with pytest.raises(SystemExit, match="must name"):
        backup_seed.main({})
