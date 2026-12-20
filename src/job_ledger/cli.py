"""Command line: ``discover``, ``migrate``, ``add-board`` and ``build-profile``.

Run as ``python -m job_ledger``.

Settings come from environment variables. This program does not read ``.env``.

Exit codes: 0 success; 1 the run finished but read no board, or too many
boards could not be read; 2 a usage or configuration error, including an
output file that cannot be written; 3 a database error; 4 an unexpected
error in this program.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from job_ledger import __version__, report
from job_ledger.config import ConfigError, load_boards, parse_list_text, read_list_text
from job_ledger.discovery import READ_FLOOR, run_discovery
from job_ledger.http import DEFAULT_USER_AGENT, Limits, PoliteClient, request_cap_for
from job_ledger.links import board_from_link, entry_text
from job_ledger.migrate import MigrationError, migrate, pending_migrations
from job_ledger.models import BoardRecord
from job_ledger.preferences import preferences_fingerprint, read_preferences
from job_ledger.profile import (
    build_profile,
    contact_details_in,
    load_resume,
    profile_fingerprint,
    upload_command,
)
from job_ledger.robots import product_token
from job_ledger.rules import rule_status
from job_ledger.store import PgStore, RunLockError, connect

EXIT_OK, EXIT_RUN_FAILED, EXIT_USAGE, EXIT_DATABASE, EXIT_INTERNAL = 0, 1, 2, 3, 4
MAX_USER_AGENT_LENGTH = 200

log = logging.getLogger(__name__)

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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m job_ledger",
        description="Read public job boards and report what was checked.",
    )
    parser.add_argument("--version", action="version", version=f"job-ledger {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    discover = commands.add_parser(
        "discover", help="read every board in a company list and report coverage"
    )
    discover.add_argument(
        "--companies", required=True, metavar="PATH", help="the company list (TOML)"
    )
    discover.add_argument(
        "--dry-run",
        action="store_true",
        help="read the boards and report, without a database: nothing is stored",
    )
    discover.add_argument(
        "--show-names",
        action="store_true",
        help="show company names and board tokens in output (off by default: the real list is private)",
    )
    discover.add_argument("--report-json", metavar="PATH", help="write the report as JSON")
    discover.add_argument(
        "--summary-file", metavar="PATH", help="append the report as Markdown, for a job summary"
    )
    discover.add_argument(
        "--triggered-by",
        default="manual",
        metavar="NAME",
        help="what started the run (default: manual)",
    )
    discover.add_argument(
        "--max-unread-share",
        type=float,
        default=0.2,
        metavar="SHARE",
        help="exit with an error when more than this share of boards could not be read (default: 0.2)",
    )
    discover.add_argument("--verbose", action="store_true", help="log details of unexpected errors")

    migrate_command = commands.add_parser(
        "migrate", help="apply database migrations that are not applied yet"
    )
    migrate_command.add_argument(
        "--verbose", action="store_true", help="log details of unexpected errors"
    )

    add_board = commands.add_parser(
        "add-board",
        help="turn a job-board or job-posting link into a company-list entry (nothing is requested)",
    )
    add_board.add_argument("link", help="the address of a company's job board or of one posting")
    add_board.add_argument(
        "--company",
        metavar="NAME",
        help="your name for the company (default: the board's name in the link)",
    )
    add_board.add_argument(
        "--to",
        metavar="PATH",
        help="append the entry to this company list, after checking that it is not there already",
    )
    add_board.add_argument(
        "--verbose", action="store_true", help="log details of unexpected errors"
    )

    build = commands.add_parser(
        "build-profile",
        help="build the profile text for matching from the resume, on this computer "
        "(nothing is sent)",
    )
    build.add_argument(
        "--resume",
        default="profile/resume.yaml",
        metavar="PATH",
        help="the resume in RenderCV's format (default: profile/resume.yaml)",
    )
    build.add_argument(
        "--preferences",
        default="profile/preferences.toml",
        metavar="PATH",
        help="the preferences, checked here (default: profile/preferences.toml)",
    )
    build.add_argument(
        "--out",
        default="profile/profile_for_matching.md",
        metavar="PATH",
        help="where to write the profile text (default: profile/profile_for_matching.md)",
    )
    build.add_argument("--verbose", action="store_true", help="log details of unexpected errors")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # A company name the console cannot show must not stop a run that
    # already happened from printing its report.
    _tolerate_unprintable(sys.stdout)
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(message)s",
        stream=sys.stderr,
    )
    # These libraries log every request address, which would name the boards.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        if args.command == "migrate":
            return _migrate()
        if args.command == "add-board":
            return _add_board(args)
        if args.command == "build-profile":
            return _build_profile(args)
        return _discover(args)
    except ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    except (RunLockError, MigrationError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_DATABASE
    except psycopg.Error as error:
        # The full message can name the database host, user and database, so
        # it is shown only on request.
        print(f"error: database failure: {database_failure(error)}", file=sys.stderr)
        log.debug("database error", exc_info=True)
        return EXIT_DATABASE
    except Exception as error:
        print(
            f"error: unexpected {type(error).__name__}; run again with --verbose for details",
            file=sys.stderr,
        )
        log.debug("unexpected error", exc_info=True)
        return EXIT_INTERNAL


def database_failure(error: psycopg.Error) -> str:
    """Describe a database error without the host, user or database name."""
    sqlstate = error.sqlstate or ""
    cause = _SQLSTATE_CAUSES.get(sqlstate)
    if cause is None and isinstance(error, psycopg.OperationalError) and not sqlstate:
        message = str(error).lower()
        cause = next((text for needle, text in _CONNECTION_CAUSES if needle in message), None)
    detail = type(error).__name__ + (f", SQLSTATE {sqlstate}" if sqlstate else "")
    return f"{cause} ({detail})" if cause else detail


def _tolerate_unprintable(stream: Any) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        with contextlib.suppress(ValueError, OSError):
            reconfigure(errors="backslashreplace")


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise ConfigError(
            "DATABASE_URL is not set. Use --dry-run to read boards without a database."
        )
    return url


def _user_agent() -> str:
    value = os.environ.get("JOB_LEDGER_USER_AGENT", "").strip()
    if not value:
        return DEFAULT_USER_AGENT
    if len(value) > MAX_USER_AGENT_LENGTH or not all(32 <= ord(ch) < 127 for ch in value):
        raise ConfigError(
            "JOB_LEDGER_USER_AGENT must be one line of plain ASCII, at most "
            f"{MAX_USER_AGENT_LENGTH} characters"
        )
    return value


def _code_version() -> str:
    commit = os.environ.get("GITHUB_SHA", "").strip()[:12]
    return f"{__version__}+{commit}" if commit else __version__


def _check_output(path_text: str | None, option: str) -> None:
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


def _write_output(write: Callable[[], object], what: str) -> bool:
    try:
        write()
    except OSError as error:
        print(
            f"error: could not write the {what}: {error.strerror or 'unknown cause'}",
            file=sys.stderr,
        )
        return False
    return True


def _migrate() -> int:
    with connect(_database_url()) as conn:
        applied = migrate(conn)
    if applied:
        for name in applied:
            print(f"applied {name}")
    else:
        print("nothing to apply: the database is up to date")
    return EXIT_OK


def _add_board(args: argparse.Namespace) -> int:
    link = board_from_link(args.link)
    company = args.company.strip() if args.company is not None else link.token
    entry = entry_text(link, company)
    if not args.to:
        sys.stdout.write(entry)
        return EXIT_OK
    path = Path(args.to)
    text = read_list_text(path) if path.exists() else ""
    eol = "\r\n" if "\r\n" in text else "\n"
    addition = ("\n" if text and not text.endswith("\n") else "") + ("\n" if text.strip() else "")
    addition += entry
    # The whole list must still be valid: no repeated board, no unknown key.
    try:
        boards = parse_list_text(text + addition)
    except ConfigError as error:
        raise ConfigError(f"nothing was added: {error}") from None
    if not _write_output(lambda: _append(path, addition.replace("\n", eol)), "company list"):
        return EXIT_USAGE
    sys.stdout.write(entry)
    print(
        f"added to {path}, which now lists {len(boards)} enabled boards. Nothing was "
        "requested: a dry run of discover shows whether the board can be read.",
        file=sys.stderr,
    )
    return EXIT_OK


def _build_profile(args: argparse.Namespace) -> int:
    """Write the profile text and check the preferences, printing counts only.

    Nothing from the resume or the preferences is printed: the owner reads
    the written file itself.
    """
    built = build_profile(load_resume(args.resume))
    left = contact_details_in(built.text)
    if left:
        raise ConfigError(
            f"the profile text would still hold {' and '.join(left)}; nothing was written"
        )
    prefs = read_preferences(args.preferences)
    _check_output(args.out, "--out")
    out = Path(args.out)
    if not _write_output(
        lambda: out.write_text(built.text, encoding="utf-8", newline="\n"), "profile text"
    ):
        return EXIT_USAGE
    lines = built.text.count("\n")
    print(f"wrote {out.as_posix()}: {lines} lines, {profile_fingerprint(built.text)[:15]}")
    header = sorted(k.removeprefix("header:") for k in built.left_out if k.startswith("header:"))
    others = sorted((k, n) for k, n in built.left_out.items() if not k.startswith("header:"))
    dropped = [f"the resume's {', '.join(header)}"] if header else []
    dropped += [f"{kind} x{count}" for kind, count in others]
    if dropped:
        print(f"left out: {'; '.join(dropped)}")
    print(f"the preferences are valid: {preferences_fingerprint(prefs)[:15]}")
    for rule, off in rule_status(prefs):
        print(f"rule {rule}: " + (f"off ({off})" if off else "on"))
    print(
        f"\nRead all of {out.as_posix()} before uploading it. This command removes contact\n"
        'details, links and names in "(w/ ...)" notes, but it cannot find a person\'s\n'
        "name in an ordinary sentence.\n"
        "Then upload both, in Git Bash from the repository folder:\n"
        f"  {upload_command(out, 'PROFILE_TEXT')}\n"
        f"  {upload_command(args.preferences, 'PREFERENCES_TOML')}"
    )
    return EXIT_OK


def _append(path: Path, text: str) -> None:
    with open(path, "a", encoding="utf-8", newline="") as handle:
        handle.write(text)


def _discover(args: argparse.Namespace) -> int:
    if not 0 <= args.max_unread_share <= 1:
        raise ConfigError("--max-unread-share must be between 0 and 1")
    boards = load_boards(args.companies)
    user_agent = _user_agent()
    _check_output(args.report_json, "--report-json")
    _check_output(args.summary_file, "--summary-file")
    request_cap = request_cap_for(len(boards))
    total = len(boards)
    position = 0

    def progress(record: BoardRecord) -> None:
        nonlocal position
        position += 1
        line = report.board_line(record, position, total, show_names=args.show_names)
        print(line, file=sys.stderr, flush=True)

    def run(store: PgStore | None) -> int:
        with PoliteClient(user_agent=user_agent, limits=Limits(max_requests=request_cap)) as client:
            result = run_discovery(
                boards,
                client=client,
                store=store,
                now=lambda: datetime.now(UTC),
                triggered_by=args.triggered_by,
                code_version=_code_version(),
                request_cap=request_cap,
                on_record=progress,
                read_floor=READ_FLOOR,
                robots_agent=product_token(user_agent),
            )
        sys.stdout.write(report.to_text(result, show_names=args.show_names))
        written = True
        if args.report_json:
            data = json.dumps(report.to_dict(result, show_names=args.show_names), indent=2)
            written &= _write_output(
                lambda: Path(args.report_json).write_text(data + "\n", encoding="utf-8"),
                "JSON report",
            )
        if args.summary_file:
            markdown = report.to_markdown(result, show_names=args.show_names)

            def append_summary() -> None:
                with open(args.summary_file, "a", encoding="utf-8") as handle:
                    handle.write(markdown)

            written &= _write_output(append_summary, "summary file")
        if not written:
            return EXIT_USAGE
        return EXIT_OK if result.succeeded(args.max_unread_share) else EXIT_RUN_FAILED

    if args.dry_run:
        return run(None)
    with connect(_database_url()) as conn:
        waiting = pending_migrations(conn)
        if waiting:
            raise MigrationError(
                f"the database is {len(waiting)} migration(s) behind the code: "
                "run the migrate command first"
            )
        return run(PgStore(conn))
