"""The one connection a run writes through, and the lock that keeps a second run out."""

from __future__ import annotations

from dataclasses import fields
from datetime import datetime
from typing import Any

import psycopg

# An arbitrary constant: only one discovery run writes at a time.
RUN_LOCK_KEY = 4_107_220_002


class RunLockError(Exception):
    """The run lock could not be taken, or was lost while the run was writing."""


class RunInProgress(RunLockError):
    """Another discovery run is writing to this database."""


def row_fields(row: Any) -> dict[str, Any]:
    """A row's own fields by name, without copying what they hold."""
    return {each.name: getattr(row, each.name) for each in fields(row)}


class PgConnection:
    """One autocommit connection, the server's clock and the lock that lets one run write at a time."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    @property
    def connection(self) -> psycopg.Connection:
        """The run's own connection, for a step that keeps its SQL beside its code."""
        return self._conn

    def database_now(self) -> datetime:
        """The database's own clock, which the removal trigger checks against."""
        row = self._conn.execute("select now()").fetchone()
        assert row is not None
        return row[0]

    def take_run_lock(self) -> None:
        """Take the lock a discovery run takes, or fail at once if a run holds it."""
        locked = self._conn.execute("select pg_try_advisory_lock(%s)", (RUN_LOCK_KEY,)).fetchone()
        if not locked or not locked[0]:
            raise RunInProgress("another run is writing to this database")

    def release_run_lock(self) -> None:
        released = self._conn.execute("select pg_advisory_unlock(%s)", (RUN_LOCK_KEY,)).fetchone()
        if not released or not released[0]:
            raise RunLockError(
                "the run lock was lost while text was being removed; connect directly or "
                "through a session pooler"
            )
