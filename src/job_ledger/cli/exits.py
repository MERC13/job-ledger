"""The exit codes, explained in this package's docstring, and the causes a database error is given."""

from __future__ import annotations

import psycopg

EXIT_OK, EXIT_RUN_FAILED, EXIT_USAGE, EXIT_DATABASE, EXIT_INTERNAL = 0, 1, 2, 3, 4
EXIT_API_REFUSED = 5

# Short causes for database errors whose full messages name the host, the
# user or the database. Matched against the message in lower case.
_CONNECTION_CAUSES = (
    ("password authentication failed", "the database refused the user name or password"),
    ("no pg_hba.conf entry", "the database refused connections from this address or user"),
    ("does not exist", "the database or its user does not exist"),
    ("could not translate host name", "the database host name could not be found"),
    ("connection refused", "the database server refused the connection"),
    ("timeout expired", "the connection to the database timed out"),
    ("timed out", "the connection to the database timed out"),
    ("ssl error", "the encrypted connection to the database failed"),
    ("does not support ssl", "the database server does not offer an encrypted connection"),
    ("server closed the connection", "the database server closed the connection"),
)
_SQLSTATE_CAUSES = {
    "28P01": "the database refused the user name or password",
    "28000": "the database refused the user name or password",
    "3D000": "the database does not exist",
    "42501": "the database user lacks a privilege this needs",
}


def database_failure(error: psycopg.Error) -> str:
    """Describe a database error without the host, user or database name."""
    sqlstate = error.sqlstate or ""
    cause = _SQLSTATE_CAUSES.get(sqlstate)
    if cause is None and isinstance(error, psycopg.OperationalError) and not sqlstate:
        message = str(error).lower()
        cause = next((text for needle, text in _CONNECTION_CAUSES if needle in message), None)
    detail = type(error).__name__ + (f", SQLSTATE {sqlstate}" if sqlstate else "")
    return f"{cause} ({detail})" if cause else detail
