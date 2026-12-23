"""Shared test setup. Tests never reach the network and never call a paid API."""

from __future__ import annotations

import os
import socket
from collections.abc import Iterator
from typing import Any

import pytest

_LOOPBACK = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that tries to open a connection beyond this machine."""
    real_connect = socket.socket.connect

    def guarded_connect(self: socket.socket, address: object) -> None:
        host = address[0] if isinstance(address, tuple) else address
        if host not in _LOOPBACK:
            raise RuntimeError("tests must not open network connections")
        real_connect(self, address)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


@pytest.fixture(autouse=True)
def _no_claude_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test in which the command line would build a real Claude client.

    A test of ``--decide`` hands the command line a fake transport instead.
    """
    from job_ledger.cli import wiring

    def refuse(api_key: str) -> object:
        raise AssertionError("tests must hand the command line a fake Claude transport")

    monkeypatch.setattr(wiring, "make_transport", refuse)


def throwaway_server(conn: Any) -> None:
    """Fail unless the test server is a throwaway one.

    The tests make, change and drop the roles job_ledger_dashboard and
    job_ledger_owner, and roles belong to the whole server, not to the
    ``_test`` database. So they never run on Supabase, nor where either role
    can already log in. Nothing has been changed when this fails.
    """
    supabase, can_log_in = conn.execute(
        "select exists (select 1 from pg_roles where rolname = 'supabase_admin'),"
        " (select string_agg(rolname, ', ' order by rolname) from pg_roles"
        "  where rolname in ('job_ledger_dashboard', 'job_ledger_owner') and rolcanlogin)"
    ).fetchone()
    if supabase:
        pytest.fail(
            "TEST_DATABASE_URL points at a Supabase server; the postgres tests change "
            "server-wide roles and run only on a throwaway server; nothing was changed"
        )
    if can_log_in:
        pytest.fail(
            f"{can_log_in} can already log in on this server, so it is not a throwaway "
            "server; nothing was changed"
        )


@pytest.fixture
def pg_conn() -> Iterator[object]:
    """A connection to an empty test database, for tests marked ``postgres``.

    Set TEST_DATABASE_URL to run them. The database name must end in ``_test``,
    because the ``job_ledger`` schema is dropped before every test.
    """
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        if os.environ.get("REQUIRE_POSTGRES_TESTS") == "1":
            pytest.fail("REQUIRE_POSTGRES_TESTS is set but TEST_DATABASE_URL is not")
        pytest.skip("TEST_DATABASE_URL is not set")

    from psycopg import conninfo

    from job_ledger.database import connect

    name = str(conninfo.conninfo_to_dict(url).get("dbname") or "")
    if not name.endswith("_test"):
        pytest.fail("TEST_DATABASE_URL must name a database whose name ends in _test")
    with connect(url) as conn:
        throwaway_server(conn)
        conn.execute("drop schema if exists job_ledger cascade")
        try:
            yield conn
        finally:
            # A closed connection gives up its locks a moment later; the next
            # test must not have to wait for that.
            if not conn.closed:
                conn.execute("select pg_advisory_unlock_all()")
