"""Database code that can be tested without a database."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from psycopg import conninfo

from job_ledger import database
from job_ledger.migrate import Migration, MigrationError, check_sequence, load_migrations


@pytest.fixture
def connections(monkeypatch: pytest.MonkeyPatch) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Capture what ``database.connect`` would pass to psycopg, without connecting."""
    made: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def fake_connect(info: str = "", **options: Any) -> object:
        made.append((conninfo.conninfo_to_dict(info), options))
        return object()

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    # libpq reads these too; the tests set them where they need them.
    for name in ("PGHOST", "PGHOSTADDR", "PGSSLMODE"):
        monkeypatch.delenv(name, raising=False)
    return made


def test_a_remote_database_must_use_tls(connections: list[Any]) -> None:
    database.connect("postgresql://owner:pw@db.example.net:5432/ledger")
    params, options = connections[0]
    assert params["sslmode"] == "require"
    assert params["application_name"] == "job-ledger"
    assert options == {"autocommit": True, "prepare_threshold": None}


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres:postgres@localhost:5432/job_ledger_test",
        "postgresql://postgres:postgres@127.0.0.1/job_ledger_test",
        "host=/var/run/postgresql dbname=job_ledger_test",
        "dbname=job_ledger_test",
    ],
)
def test_a_local_database_is_left_alone(url: str, connections: list[Any]) -> None:
    database.connect(url)
    assert "sslmode" not in connections[0][0]


def test_a_stricter_tls_setting_is_kept(
    connections: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    database.connect("postgresql://owner:pw@db.example.net/ledger?sslmode=verify-full")
    assert connections[0][0]["sslmode"] == "verify-full"
    # Set in the environment, it is libpq's to apply: an explicit "require"
    # would override it.
    monkeypatch.setenv("PGSSLMODE", "verify-full")
    database.connect("postgresql://owner:pw@db.example.net/ledger")
    assert "sslmode" not in connections[1][0]


@pytest.mark.parametrize(
    ("url", "environment"),
    [
        ("dbname=ledger", {"PGHOST": "db.example.net"}),
        ("dbname=ledger", {"PGHOSTADDR": "192.0.2.10"}),
        ("postgresql:///ledger?hostaddr=192.0.2.10", {}),
        ("postgresql://owner:pw@localhost,db.example.net/ledger", {}),
    ],
)
def test_a_remote_host_from_anywhere_libpq_looks_needs_tls(
    url: str,
    environment: dict[str, str],
    connections: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    database.connect(url)
    assert connections[0][0]["sslmode"] == "require"


def test_local_names_are_matched_whatever_their_case(connections: list[Any]) -> None:
    database.connect("postgresql://postgres:postgres@LocalHost/job_ledger_test")
    assert "sslmode" not in connections[0][0]


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("postgresql://owner:hunt@er2@db.example.net/ledger", "write any '@' in the password"),
        ("postgresql://owner:hunter2/x@db.example.net/ledger", "a port that is not a number"),
        ("postgresql://owner:hunter2@db.example.net/ledger?sslmode=%zz", "not a valid"),
        ("host=db.example.net password='hunter2", "not a valid"),
    ],
)
def test_a_broken_address_is_refused_without_repeating_it(
    url: str, message: str, connections: list[Any]
) -> None:
    with pytest.raises(database.DatabaseUrlError, match=message) as caught:
        database.connect(url)
    for part in ("hunt", "er2", "db.example", "owner"):
        assert part not in str(caught.value)
    # No chained parser error, whose message would quote the address, is shown.
    error = caught.value
    assert error.__cause__ is None and (error.__context__ is None or error.__suppress_context__)
    assert connections == []


def test_prepared_statements_are_off_for_poolers(connections: list[Any]) -> None:
    database.connect("postgresql://owner:pw@pooler.example.net:5432/postgres")
    assert connections[0][1]["prepare_threshold"] is None


def test_packaged_migrations_are_found_in_order() -> None:
    migrations = load_migrations()
    assert [m.name for m in migrations][:1] == ["0001_discovery"]
    assert [m.version for m in migrations] == list(range(1, len(migrations) + 1))
    assert all("job_ledger." in m.sql for m in migrations)


def test_checksum_ignores_line_ending_style() -> None:
    unix = Migration(1, "0001_x", "create table t (\n    id integer\n);\n")
    windows = Migration(1, "0001_x", "create table t (\r\n    id integer\r\n);\r\n")
    assert unix.checksum == windows.checksum
    assert Migration(1, "0001_x", unix.sql + " ").checksum != unix.checksum


def test_versions_must_have_no_gap_or_repeat() -> None:
    check_sequence([Migration(1, "0001_a", ""), Migration(2, "0002_b", "")])
    with pytest.raises(MigrationError, match="expected migration 0002 but found 0003"):
        check_sequence([Migration(1, "0001_a", ""), Migration(3, "0003_c", "")])
    with pytest.raises(MigrationError, match="expected migration 0002 but found 0001"):
        check_sequence([Migration(1, "0001_a", ""), Migration(1, "0001_b", "")])


def test_every_table_in_a_migration_gets_row_level_security() -> None:
    # A cheap check that runs everywhere; the PostgreSQL tests check the result.
    import re

    for migration in load_migrations():
        created = set(re.findall(r"create table (job_ledger\.\w+)", migration.sql))
        secured = set(
            re.findall(r"alter table (job_ledger\.\w+) enable row level security", migration.sql)
        )
        assert created == secured, migration.name
