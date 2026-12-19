"""Database code that can be tested without a database."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from psycopg import conninfo

from job_ledger import store
from job_ledger.migrate import Migration, MigrationError, check_sequence, load_migrations


@pytest.fixture
def connections(monkeypatch: pytest.MonkeyPatch) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Capture what ``store.connect`` would pass to psycopg, without connecting."""
    made: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def fake_connect(info: str = "", **options: Any) -> object:
        made.append((conninfo.conninfo_to_dict(info), options))
        return object()

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    return made


def test_a_remote_database_must_use_tls(connections: list[Any]) -> None:
    store.connect("postgresql://owner:pw@db.example.net:5432/ledger")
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
    store.connect(url)
    assert "sslmode" not in connections[0][0]


def test_a_stricter_tls_setting_is_kept(connections: list[Any]) -> None:
    store.connect("postgresql://owner:pw@db.example.net/ledger?sslmode=verify-full")
    assert connections[0][0]["sslmode"] == "verify-full"


def test_prepared_statements_are_off_for_poolers(connections: list[Any]) -> None:
    store.connect("postgresql://owner:pw@pooler.example.net:5432/postgres")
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
