"""Connecting to PostgreSQL: which addresses are accepted, and how the connection is protected."""

from __future__ import annotations

import os
from typing import Any

import psycopg
from psycopg import conninfo

from job_ledger.errors import ConfigError

_LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1"})


class DatabaseUrlError(ConfigError):
    """A database address cannot be used. The message never repeats any part of it."""


def parse_database_url(database_url: str, name: str = "DATABASE_URL") -> dict[str, Any]:
    """Split a connection string into its settings, or fail without echoing it.

    The address holds a password, and the parser's own messages quote the
    part they could not read. ``name`` is the variable the address came from,
    which the messages name.
    """
    try:
        params = conninfo.conninfo_to_dict(database_url)
    except psycopg.Error:
        raise DatabaseUrlError(f"{name} is not a valid PostgreSQL connection string") from None
    if "@" in str(params.get("host") or ""):
        # A password with an "@" that is not written as %40 ends up in the host.
        raise DatabaseUrlError(
            f"{name} has an '@' in its host: write any '@' in the password as %40"
        )
    # One port per host, comma-separated; an empty one means the default.
    ports = [part.strip() for part in str(params.get("port") or "").split(",")]
    if not all(port.isdigit() for port in ports if port):
        raise DatabaseUrlError(
            f"{name} has a port that is not a number: write any ':' or '/' in the "
            "password as %3A or %2F"
        )
    return params


def is_local(hosts: str) -> bool:
    """True when every host in a list is this machine or a Unix socket."""
    return all(
        part.strip().lower() in _LOCAL_HOSTS or part.strip().startswith("/")
        for part in hosts.split(",")
    )


def connect(database_url: str, name: str = "DATABASE_URL") -> psycopg.Connection:
    """Open a connection that works through a connection pooler.

    Server-side prepared statements are off. A remote host must use TLS unless
    the address or PGSSLMODE says otherwise. The host may also come from
    PGHOST or PGHOSTADDR, which libpq reads; a service file's host is not seen.
    ``name`` is the variable the address came from, for error messages.
    """
    params = parse_database_url(database_url, name)
    if "sslmode" not in params and not os.environ.get("PGSSLMODE"):
        host = str(params.get("host") or os.environ.get("PGHOST") or "")
        hostaddr = str(params.get("hostaddr") or os.environ.get("PGHOSTADDR") or "")
        if not (is_local(host) and is_local(hostaddr)):
            params["sslmode"] = "require"
    params.setdefault("connect_timeout", "15")
    params.setdefault("application_name", "job-ledger")
    return psycopg.connect(
        conninfo.make_conninfo(**params), autocommit=True, prepare_threshold=None
    )
