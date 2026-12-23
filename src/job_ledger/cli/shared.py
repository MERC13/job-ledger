"""What more than one command uses: settings, output files, and the owner's connection."""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg

from job_ledger import __version__
from job_ledger.cli import wiring
from job_ledger.errors import ConfigError
from job_ledger.migrate import MigrationError
from job_ledger.owner import owner
from job_ledger.web.http import DEFAULT_USER_AGENT

MAX_USER_AGENT_LENGTH = 200

# httpx and httpcore log every request address, which would name the boards.
# The Claude SDK's loggers (anthropic, httpx2, httpcore2) log every request's
# options at DEBUG, the prompt with the profile included.
QUIET_LOGGERS = ("httpx", "httpcore", "anthropic", "httpx2", "httpcore2")


def add_verbose(command: argparse.ArgumentParser) -> None:
    """Give a command the option that every one of them has."""
    command.add_argument("--verbose", action="store_true", help="log details of unexpected errors")


def quiet_loggers() -> None:
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def tolerate_unprintable(stream: Any) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        with contextlib.suppress(ValueError, OSError):
            reconfigure(errors="backslashreplace")


def write_utf8(stream: Any) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        with contextlib.suppress(ValueError, OSError):
            reconfigure(encoding="utf-8")


def read_database_url(hint: str = "Use --dry-run to read boards without a database.") -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise ConfigError(f"DATABASE_URL is not set. {hint}")
    return url


def read_user_agent() -> str:
    value = os.environ.get("JOB_LEDGER_USER_AGENT", "").strip()
    if not value:
        return DEFAULT_USER_AGENT
    if len(value) > MAX_USER_AGENT_LENGTH or not all(32 <= ord(ch) < 127 for ch in value):
        raise ConfigError(
            "JOB_LEDGER_USER_AGENT must be one line of plain ASCII, at most "
            f"{MAX_USER_AGENT_LENGTH} characters"
        )
    return value


def code_version() -> str:
    commit = os.environ.get("GITHUB_SHA", "").strip()[:12]
    return f"{__version__}+{commit}" if commit else __version__


def check_output(path_text: str | None, option: str) -> None:
    """Refuse an output file that cannot be written, before any request is sent."""
    if not path_text:
        return
    path = Path(path_text)
    if path.is_dir():
        raise ConfigError(f"{option} names a folder, not a file")
    if not path.parent.is_dir():
        raise ConfigError(f"{option}: the folder for this file does not exist")
    if not os.access(path if path.exists() else path.parent, os.W_OK):
        raise ConfigError(f"{option}: this file cannot be written")


def write_output(write: Callable[[], object], what: str) -> bool:
    try:
        write()
    except OSError as error:
        print(
            f"error: could not write the {what}: {error.strerror or 'unknown cause'}",
            file=sys.stderr,
        )
        return False
    return True


def append(path: Path, text: str) -> None:
    with open(path, "a", encoding="utf-8", newline="") as handle:
        handle.write(text)


def write_reports(
    args: argparse.Namespace, data: Callable[[], Any], markdown: Callable[[], str]
) -> bool:
    """Write the JSON report and the job summary, each if its option was given."""
    written = True
    if args.report_json:
        text = json.dumps(data(), indent=2)
        written &= write_output(
            lambda: Path(args.report_json).write_text(text + "\n", encoding="utf-8"),
            "JSON report",
        )
    if args.summary_file:
        summary = markdown()

        def append_summary() -> None:
            with open(args.summary_file, "a", encoding="utf-8") as handle:
                handle.write(summary)

        written &= write_output(append_summary, "summary file")
    return written


def annotate(level: str, message: str) -> None:
    """In GitHub Actions, show a warning or an error on the run's page."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::{level}::{message}", flush=True)


def refuse_waiting_migrations(conn: psycopg.Connection) -> None:
    waiting = wiring.pending_migrations(conn)
    if waiting:
        raise MigrationError(
            f"the database is {len(waiting)} migration(s) behind the code: "
            "run the migrate command first"
        )


@contextlib.contextmanager
def owner_connection() -> Iterator[psycopg.Connection]:
    """A connection as the owner's role, checked before anything is read or written."""
    # Only this variable: the pipeline's DATABASE_URL can write everything.
    url = os.environ.get(owner.URL_NAME, "").strip()
    if not url:
        raise ConfigError(
            f"{owner.URL_NAME} is not set. It is the address that logs in as {owner.ROLE} "
            "(NEXT_STEPS.md, item 6)."
        )
    with wiring.connect(url, name=owner.URL_NAME) as conn:
        owner.check_role(conn)
        refuse_waiting_migrations(conn)
        yield conn


@contextlib.contextmanager
def owner_posting(posting_id: str) -> Iterator[tuple[psycopg.Connection, owner.Posting]]:
    """The owner's connection and the posting an ID names. Nothing is written if there is none."""
    posting_id = owner.posting_id_from(posting_id)
    with owner_connection() as conn:
        posting = owner.find_posting(conn, posting_id)
        if posting is None:
            raise ConfigError(f"no stored posting has the ID {posting_id!r}; nothing was written")
        yield conn, posting
