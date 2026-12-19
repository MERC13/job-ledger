"""Applies the numbered SQL files in ``job_ledger/migrations``, once each, in order.

Each applied file's checksum is recorded. If an applied file later changes,
the runner stops, because the database no longer matches the code.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources

import psycopg
from psycopg import pq

_FILE_NAME = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")

# An arbitrary constant: two migration runs at once wait for each other.
MIGRATION_LOCK_KEY = 4_107_220_001

_BOOTSTRAP = """
create schema if not exists job_ledger;
create table if not exists job_ledger.schema_migrations (
    version    integer primary key,
    name       text not null,
    checksum   text not null,
    applied_at timestamptz not null default now()
);
alter table job_ledger.schema_migrations enable row level security;
"""


class MigrationError(Exception):
    """The migration files and the database disagree."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        # Line endings are normalized so a Windows checkout gives the same value.
        text = self.sql.replace("\r\n", "\n")
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_migrations() -> list[Migration]:
    """Read the packaged migration files, in version order."""
    migrations: list[Migration] = []
    for entry in resources.files("job_ledger").joinpath("migrations").iterdir():
        match = _FILE_NAME.match(entry.name)
        if match is None:
            if entry.name.endswith(".sql"):
                raise MigrationError(
                    f"migration file {entry.name!r} is not named like 0001_name.sql"
                )
            continue
        migrations.append(
            Migration(int(match[1]), entry.name.removesuffix(".sql"), entry.read_text("utf-8"))
        )
    migrations.sort(key=lambda migration: migration.version)
    check_sequence(migrations)
    return migrations


def check_sequence(migrations: Sequence[Migration]) -> None:
    """Versions must run 1, 2, 3 and so on, with no gap or repeat."""
    for expected, migration in enumerate(migrations, start=1):
        if migration.version != expected:
            raise MigrationError(
                f"expected migration {expected:04d} but found {migration.version:04d}"
            )


def _pending(applied: dict[int, str], known: Sequence[Migration]) -> list[Migration]:
    """Return the migrations not applied yet, after checking the applied ones."""
    if len(applied) > len(known):
        raise MigrationError(
            f"the database is at migration {max(applied):04d}, which this code does not have"
        )
    for migration in known:
        if migration.version in applied and applied[migration.version] != migration.checksum:
            raise MigrationError(
                f"migration {migration.version:04d} has changed since it was applied"
            )
    return [migration for migration in known if migration.version not in applied]


def _applied(conn: psycopg.Connection) -> dict[int, str]:
    exists = conn.execute(
        "select to_regclass('job_ledger.schema_migrations') is not null"
    ).fetchone()
    if not exists or not exists[0]:
        return {}
    rows = conn.execute("select version, checksum from job_ledger.schema_migrations")
    return {row[0]: row[1] for row in rows}


def pending_migrations(
    conn: psycopg.Connection, migrations: Sequence[Migration] | None = None
) -> list[str]:
    """Return the names of migrations the database still needs. Changes nothing."""
    known = load_migrations() if migrations is None else list(migrations)
    check_sequence(known)
    return [migration.name for migration in _pending(_applied(conn), known)]


def migrate(conn: psycopg.Connection, migrations: Sequence[Migration] | None = None) -> list[str]:
    """Apply every migration not yet applied and return their names."""
    known = load_migrations() if migrations is None else list(migrations)
    check_sequence(known)
    applied_now: list[str] = []
    with conn.transaction():
        conn.execute("select pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))
        conn.execute(_BOOTSTRAP)
        transaction = _transaction_id(conn)
        for migration in _pending(_applied(conn), known):
            conn.execute(migration.sql)
            if (
                conn.info.transaction_status != pq.TransactionStatus.INTRANS
                or _transaction_id(conn) != transaction
            ):
                # A file that commits or rolls back breaks the all-or-nothing
                # promise of this function for everything after it, also
                # when it opens a new transaction afterwards ("commit and
                # chain", or "commit; begin;").
                raise MigrationError(
                    f"migration {migration.version:04d} ended the transaction it runs in: "
                    "a migration file must not commit or roll back"
                )
            conn.execute(
                "insert into job_ledger.schema_migrations (version, name, checksum)"
                " values (%s, %s, %s)",
                (migration.version, migration.name, migration.checksum),
            )
            applied_now.append(migration.name)
    return applied_now


def _transaction_id(conn: psycopg.Connection) -> str:
    """The ID of the current transaction, which a commit or rollback changes."""
    row = conn.execute("select pg_current_xact_id()::text").fetchone()
    return str(row[0]) if row else ""
