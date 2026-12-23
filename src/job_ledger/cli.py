"""Command line: ``discover``, ``migrate``, ``prune-text``, ``add-board``, ``build-profile``,
the backup commands, the owner's commands and ``role-password``.

Run as ``python -m job_ledger``.

Settings come from environment variables. This program does not read ``.env``.

Exit codes: 0 success; 1 the run finished but read no board, or too many
boards could not be read, or, for ``prune-text``, the database is above
450 MB; 2 a usage or configuration error, including an output file that
cannot be written; 3 a database error, or another run holds the run lock;
4 an unexpected error in this program, including a Claude API request the
API rejected as faulty; 5 the Claude API refused calls (no API credit, the
Console spend limit, or the key) while the monthly budget is above 0. When
several apply, the first in this order wins: 2, 1, 4, 5. The backup commands
exit 1 when a step fails or the restored copy differs, 2 on a usage error, 3
on a database error and 4 on an unexpected error in this program. The owner's
commands (``shortlist``, ``applied``, ``dismiss``, ``unmark``, ``marked``,
``add-source``, ``packet``, ``draft``, ``application``, ``approve``,
``label-sample``, ``label`` and ``accuracy``) and ``role-password`` exit 0 on success, 2 on a
usage or configuration error, such as an unknown posting, a login as another
role or a password that ``role-password`` refuses, 3 on a database error, such
as a waiting migration or a login the database refuses, and 4 on an unexpected
error.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import getpass
import importlib
import json
import logging
import os
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psycopg

from job_ledger import __version__, stages
from job_ledger.applying.questions import read_pasted
from job_ledger.boards import ADAPTERS
from job_ledger.boards.company_list import listed_keys, parse_list_text, read_list_text
from job_ledger.boards.links import board_from_link, entry_text
from job_ledger.database import connect
from job_ledger.discovery.discovery import READ_FLOOR, run_discovery
from job_ledger.discovery.state import Sweep
from job_ledger.errors import ConfigError
from job_ledger.maintenance import backup, retention, roles
from job_ledger.matching.preferences import preferences_fingerprint, read_preferences
from job_ledger.matching.profile import (
    build_profile,
    contact_details_in,
    load_resume,
    profile_fingerprint,
    upload_command,
)
from job_ledger.matching.rules import rule_status
from job_ledger.matching.settings import empty_secrets, settings_from_env
from job_ledger.migrate import MigrationError, migrate, pending_migrations
from job_ledger.models import BoardConfig, BoardRecord
from job_ledger.owner import labels, owner
from job_ledger.prep import sources
from job_ledger.prep.sources import PageReader, check_source_url
from job_ledger.report import report
from job_ledger.report.boards import board_line
from job_ledger.storage.connection import RunLockError
from job_ledger.storage.decisions import RemovedTextError
from job_ledger.storage.store import PgStore
from job_ledger.text import read_text_file
from job_ledger.web.http import DEFAULT_USER_AGENT, Limits, PoliteClient, request_cap_for
from job_ledger.web.robots import product_token

if TYPE_CHECKING:
    from job_ledger.applying.drafts import DraftSettings, DraftSummary
    from job_ledger.applying.forms import FormSource
    from job_ledger.claude.messages import ClaudeTransport
    from job_ledger.matching.decide import DecisionSummary
    from job_ledger.matching.rating import RateSettings, RatingSummary
    from job_ledger.matching.settings import MatchSettings
    from job_ledger.prep.prep import PrepSettings, PrepSummary
    from job_ledger.public_list.second_source import ListClient, MissRateSummary

EXIT_OK, EXIT_RUN_FAILED, EXIT_USAGE, EXIT_DATABASE, EXIT_INTERNAL = 0, 1, 2, 3, 4
EXIT_API_REFUSED = 5
MAX_USER_AGENT_LENGTH = 200

log = logging.getLogger(__name__)

# httpx and httpcore log every request address, which would name the boards.
# The Claude SDK's loggers (anthropic, httpx2, httpcore2) log every request's
# options at DEBUG, the prompt with the profile included.
QUIET_LOGGERS = ("httpx", "httpcore", "anthropic", "httpx2", "httpcore2")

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
    discover.add_argument(
        "--decide",
        action="store_true",
        help="decide the open postings after the boards are read: the free rules, then Claude "
        "within the spending limits (needs a database)",
    )
    discover.add_argument(
        "--prep",
        action="store_true",
        help="before that, make a prep packet for each posting shortlisted since the last one, "
        "within PREP_RUN_CAP_USD (needs --decide)",
    )
    discover.add_argument(
        "--draft",
        action="store_true",
        help="also draft each application the owner asked for since the last run, within "
        "APPLY_RUN_CAP_USD (needs --decide); nothing is ever submitted",
    )
    discover.add_argument(
        "--rate",
        action="store_true",
        help="after the decisions, have Claude estimate the experience and the chance of an "
        "interview for each open match, within RATE_RUN_CAP_USD (needs --decide)",
    )
    discover.add_argument(
        "--miss-rate",
        action="store_true",
        help="first compare the boards with the public list at SECOND_SOURCE_URL and estimate "
        "what discovery misses (needs --decide)",
    )
    discover.add_argument("--verbose", action="store_true", help="log details of unexpected errors")

    migrate_command = commands.add_parser(
        "migrate", help="apply database migrations that are not applied yet"
    )
    migrate_command.add_argument(
        "--verbose", action="store_true", help="log details of unexpected errors"
    )

    prune = commands.add_parser(
        "prune-text",
        help="remove the descriptions of postings no longer listed for 90 days (SPEC.md A32); "
        "their rows, dates and decisions stay",
    )
    prune.add_argument(
        "--dry-run",
        action="store_true",
        help="count and report what would be removed; change nothing",
    )
    prune.add_argument(
        "--max-postings",
        type=int,
        default=retention.PRUNE_CAP,
        metavar="N",
        help=f"remove at most this many descriptions, oldest first (1 to {retention.PRUNE_CAP}; "
        f"default {retention.PRUNE_CAP})",
    )
    prune.add_argument("--report-json", metavar="PATH", help="write the report as JSON")
    prune.add_argument(
        "--summary-file", metavar="PATH", help="append the report as Markdown, for a job summary"
    )
    prune.add_argument("--verbose", action="store_true", help="log details of unexpected errors")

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
    _add_backup_commands(commands)
    _add_owner_commands(commands)
    return parser


def _add_owner_commands(commands: Any) -> None:
    """The owner's tool (SPEC.md, A28 and A69 to A74) and the role passwords (A73)."""
    posting = {"metavar": "ID", "help": "the posting's ID, system:board:posting"}
    verbose = {"action": "store_true", "help": "log details of unexpected errors"}
    where = f"(reads {owner.URL_NAME}; writes only the owner's statuses)"

    shortlist = commands.add_parser("shortlist", help=f"mark a posting shortlisted {where}")
    shortlist.add_argument("posting_id", **posting)
    shortlist.add_argument("--verbose", **verbose)

    applied = commands.add_parser("applied", help=f"mark a posting applied {where}")
    applied.add_argument("posting_id", **posting)
    applied.add_argument(
        "--on",
        metavar="YYYY-MM-DD",
        help="the day you applied (default: today on this computer); not a day still to come",
    )
    applied.add_argument("--verbose", **verbose)

    dismiss = commands.add_parser("dismiss", help=f"dismiss a posting, with a reason {where}")
    dismiss.add_argument("posting_id", **posting)
    dismiss.add_argument(
        "--reason",
        required=True,
        metavar="TEXT",
        help=f"why, in one line of at most {owner.MAX_REASON} characters",
    )
    dismiss.add_argument("--verbose", **verbose)

    unmark = commands.add_parser(
        "unmark", help=f"end a posting's status; its history stays {where}"
    )
    unmark.add_argument("posting_id", **posting)
    unmark.add_argument("--verbose", **verbose)

    listing = commands.add_parser(
        "marked",
        help=f"list the postings with a status, or one posting's history (reads {owner.URL_NAME}; "
        "writes nothing)",
    )
    listing.add_argument("posting_id", nargs="?", **posting)
    listing.add_argument("--verbose", **verbose)

    source = commands.add_parser(
        owner.SOURCE_COMMAND,
        help="add a public page, such as the company's About page, for a posting's prep packet "
        f"to read (reads {owner.URL_NAME}; writes only the owner's addresses; fetches nothing)",
    )
    source.add_argument("posting_id", **posting)
    source.add_argument("url", metavar="ADDRESS", help="the page's address, https only")
    source.add_argument("--verbose", **verbose)

    packet = commands.add_parser(
        owner.PACKET_COMMAND,
        help=f"print a posting's prep packet (reads {owner.URL_NAME}; writes nothing)",
    )
    packet.add_argument("posting_id", **posting)
    packet.add_argument("--verbose", **verbose)

    resume = {
        "default": "profile/resume.yaml",
        "metavar": "PATH",
        "help": "the resume in RenderCV's format (default: profile/resume.yaml)",
    }
    out = {
        "default": "profile/applications",
        "metavar": "FOLDER",
        "help": "where applications' files are kept (default: profile/applications)",
    }
    draft = commands.add_parser(
        owner.DRAFT_COMMAND,
        help="ask the next daily run for a tailored resume and drafted answers "
        f"(reads {owner.URL_NAME}; writes only the owner's request; submits nothing)",
    )
    draft.add_argument("posting_id", **posting)
    draft.add_argument(
        "--questions",
        metavar="FILE",
        help="a text file with the form's questions, one a line, for a job board that does not "
        "publish them (Lever, Ashby)",
    )
    draft.add_argument("--verbose", **verbose)

    application = commands.add_parser(
        owner.APPLICATION_COMMAND,
        help="write a posting's tailored resume and drafted answers to files on this computer "
        f"and print what they rest on (reads {owner.URL_NAME}; submits nothing)",
    )
    application.add_argument("posting_id", **posting)
    application.add_argument("--resume", **resume)
    application.add_argument(
        "--preferences",
        default="profile/preferences.toml",
        metavar="PATH",
        help="where work-authorization answers are copied from (default: profile/preferences.toml)",
    )
    application.add_argument("--out", **out)
    application.add_argument("--verbose", **verbose)

    approve = commands.add_parser(
        owner.APPROVE_COMMAND,
        help="record that you approve an application's files exactly as they are, by their "
        f"SHA-256 (reads {owner.URL_NAME}; writes only the approval; submits nothing)",
    )
    approve.add_argument("posting_id", **posting)
    approve.add_argument("--resume", **resume)
    approve.add_argument("--out", **out)
    approve.add_argument("--verbose", **verbose)

    sample = commands.add_parser(
        owner.SAMPLE_COMMAND,
        help="draw about 100 decided postings at random for you to label by hand "
        f"(reads {owner.URL_NAME}; writes only the sample)",
    )
    sample.add_argument(
        "--anyway",
        action="store_true",
        help="draw even if there are few matches yet, or if the last sample has labels",
    )
    sample.add_argument("--verbose", **verbose)

    label = commands.add_parser(
        owner.LABEL_COMMAND,
        help="show the sample's postings one at a time, with the decision hidden, and save your "
        f"yes or no (reads {owner.URL_NAME}; writes only your labels)",
    )
    label.add_argument("--verbose", **verbose)

    accuracy = commands.add_parser(
        owner.ACCURACY_COMMAND,
        help="print how good the matching is by your labels, once all are in "
        f"(reads {owner.URL_NAME}; writes nothing)",
    )
    accuracy.add_argument("--verbose", **verbose)

    password = commands.add_parser(
        "role-password",
        help="read a role's new password at a hidden prompt and print the one SQL line that sets "
        "it, holding only its SCRAM-SHA-256 secret (connects to nothing)",
    )
    password.add_argument("role", choices=roles.ROLES)
    password.add_argument("--verbose", **verbose)


def _add_backup_commands(commands: Any) -> None:
    """The four steps of the weekly backup (SPEC.md, A33), each run in its own workflow step."""
    folder = {"metavar": "FOLDER", "required": True}
    image = {
        "metavar": "IMAGE",
        "required": True,
        "help": "the PostgreSQL image whose pg_dump and pg_restore are used, pinned by digest",
    }
    summary = {"metavar": "PATH", "help": "append what was done as Markdown, for a job summary"}
    verbose = {"action": "store_true", "help": "log details of unexpected errors"}

    dump = commands.add_parser(
        "backup-dump",
        help="dump the job_ledger schema and take its counts in the same snapshot (DATABASE_URL)",
    )
    dump.add_argument("--image", **image)
    dump.add_argument("--out", help="where to write the dump and counts.json", **folder)
    dump.add_argument("--summary-file", **summary)
    dump.add_argument("--verbose", **verbose)

    encrypt = commands.add_parser(
        "backup-encrypt",
        help=f"encrypt the dump with {backup.PASSPHRASE_NAME}, delete the plaintext and check "
        f"the size against {backup.MAX_MB_NAME}",
    )
    encrypt.add_argument("--dir", help="the folder backup-dump wrote", **folder)
    encrypt.add_argument("--summary-file", **summary)
    encrypt.add_argument("--verbose", **verbose)

    decrypt = commands.add_parser(
        "backup-decrypt",
        help=f"check SHA256SUMS and decrypt the dump with {backup.PASSPHRASE_NAME}",
    )
    decrypt.add_argument("--dir", help="the folder that holds the backup", **folder)
    decrypt.add_argument("--verbose", **verbose)

    check = commands.add_parser(
        "backup-check",
        help=f"restore the decrypted dump into the empty throwaway database "
        f"{backup.RESTORE_URL_NAME} and compare it with counts.json",
    )
    check.add_argument("--dir", help="the folder that holds the decrypted backup", **folder)
    check.add_argument("--image", **image)
    check.add_argument("--summary-file", **summary)
    check.add_argument("--verbose", **verbose)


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
    _quiet_loggers()
    try:
        if args.command == "migrate":
            return _migrate()
        if args.command == "add-board":
            return _add_board(args)
        if args.command == "build-profile":
            return _build_profile(args)
        if args.command.startswith("backup-"):
            return _backup(args)
        if args.command in owner.COMMANDS:
            return _owner(args)
        if args.command == "role-password":
            return _role_password(args)
        if args.command == "prune-text":
            return _prune_text(args)
        return _discover(args)
    except ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_USAGE
    except RemovedTextError as error:
        # A fault in this program, with a message that names no posting.
        print(f"error: {error}", file=sys.stderr)
        return EXIT_INTERNAL
    except (RunLockError, MigrationError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_DATABASE
    except backup.BackupError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_RUN_FAILED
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


def _quiet_loggers() -> None:
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def make_transport(api_key: str) -> ClaudeTransport:
    """The Claude API client that decisions use. Tests replace it."""
    from job_ledger.claude.client import AnthropicTransport

    return AnthropicTransport(api_key)


def make_reader(urls: Sequence[str], *, user_agent: str) -> PageReader:
    """The reader of the owner's addresses that prep uses. Tests replace it."""
    return PageReader(urls, user_agent=user_agent)


def make_forms(*, user_agent: str) -> FormSource:
    """The reader of public application forms that drafting uses. Tests replace it."""
    from job_ledger.applying.forms import FormReader

    return FormReader(user_agent=user_agent)


def make_list_client(*, user_agent: str) -> ListClient:
    """The client the public list is read with (SPEC.md A18). Tests replace this with a fake one."""
    from job_ledger.public_list.entries import LIST_HOST

    return PoliteClient(user_agent=user_agent, allowed_hosts=frozenset({LIST_HOST}))


def _tolerate_unprintable(stream: Any) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        with contextlib.suppress(ValueError, OSError):
            reconfigure(errors="backslashreplace")


def _write_utf8(stream: Any) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        with contextlib.suppress(ValueError, OSError):
            reconfigure(encoding="utf-8")


def _database_url(hint: str = "Use --dry-run to read boards without a database.") -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise ConfigError(f"DATABASE_URL is not set. {hint}")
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
    from job_ledger.owner import tailor

    # Importing the SDK set its loggers from ANTHROPIC_LOG.
    _quiet_loggers()
    built = build_profile(load_resume(args.resume))
    # Found now, since the daily run would only find it after paying for a draft.
    tailor.numbered_lines(built)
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


def _backup(args: argparse.Namespace) -> int:
    """Run one backup step and print what it did: names and numbers, never row content."""
    summary_file = getattr(args, "summary_file", None)
    _check_output(summary_file, "--summary-file")
    ok = True
    if args.command == "backup-dump":
        outcome = backup.dump(_database_url(), Path(args.out), _tools(args.image))
    elif args.command == "backup-encrypt":
        outcome, ok = backup.encrypt(Path(args.dir), os.environ)
    elif args.command == "backup-decrypt":
        outcome = backup.decrypt(Path(args.dir), os.environ)
    else:
        url = os.environ.get(backup.RESTORE_URL_NAME, "").strip()
        if not url:
            raise ConfigError(f"{backup.RESTORE_URL_NAME} is not set")
        outcome, ok = backup.check(Path(args.dir), url, _tools(args.image))
    for warning in outcome.warnings:
        print(f"warning: {warning}", file=sys.stderr)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::warning::{warning}", flush=True)
    for line in outcome.lines:
        print(line, flush=True)
    if summary_file and outcome.summary:
        text = "\n".join(outcome.summary) + "\n\n"
        if not _write_output(lambda: _append(Path(summary_file), text), "summary file"):
            return EXIT_USAGE
    return EXIT_OK if ok else EXIT_RUN_FAILED


def _tools(image: str) -> backup.Tools:
    """Where pg_dump and pg_restore run. Tests replace it."""
    return backup.DockerTools(backup.require_pinned(image))


def _refuse_waiting_migrations(conn: psycopg.Connection) -> None:
    waiting = pending_migrations(conn)
    if waiting:
        raise MigrationError(
            f"the database is {len(waiting)} migration(s) behind the code: "
            "run the migrate command first"
        )


def _prune_text(args: argparse.Namespace) -> int:
    """Remove old posting text and report counts and sizes (SPEC.md A32)."""
    if not 1 <= args.max_postings <= retention.PRUNE_CAP:
        raise ConfigError(f"--max-postings must be between 1 and {retention.PRUNE_CAP}")
    _check_output(args.report_json, "--report-json")
    _check_output(args.summary_file, "--summary-file")
    url = _database_url("prune-text needs the database, with --dry-run too.")
    with connect(url) as conn:
        _refuse_waiting_migrations(conn)
        store = PgStore(conn)
        summary = retention.prune_text(
            store, now=store.database_now(), cap=args.max_postings, dry_run=args.dry_run
        )
    sys.stdout.write(retention.to_text(summary))
    written = True
    if args.report_json:
        data = json.dumps(retention.to_dict(summary), indent=2)
        written &= _write_output(
            lambda: Path(args.report_json).write_text(data + "\n", encoding="utf-8"),
            "JSON report",
        )
    if args.summary_file:
        markdown = retention.to_markdown(summary)

        def append_summary() -> None:
            with open(args.summary_file, "a", encoding="utf-8") as handle:
                handle.write(markdown)

        written &= _write_output(append_summary, "summary file")
    if not written:
        return EXIT_USAGE
    message = summary.size_message()
    if message is None:
        return EXIT_OK
    over = summary.size_status == "over_limit"
    print(f"{'error' if over else 'warning'}: {message}", file=sys.stderr)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # GitHub shows these on the run; a failed run also emails the owner (A34).
        print(f"::{'error' if over else 'warning'}::{message}", flush=True)
    return EXIT_RUN_FAILED if over else EXIT_OK


def _owner_mark(args: argparse.Namespace) -> owner.Mark | None:
    """What a command asks to record, checked before any connection; None if no status."""
    if args.command == "shortlist":
        return owner.Mark("shortlisted")
    if args.command == "applied":
        return owner.Mark("applied", applied_on=owner.applied_on_from(args.on, owner.today()))
    if args.command == "dismiss":
        return owner.Mark("dismissed", reason=owner.reason_from(args.reason))
    if args.command == "unmark":
        return owner.Mark("cleared")
    return None


@contextlib.contextmanager
def _owner_connection() -> Iterator[psycopg.Connection]:
    """A connection as the owner's role, checked before anything is read or written."""
    # Only this variable: the pipeline's DATABASE_URL can write everything.
    url = os.environ.get(owner.URL_NAME, "").strip()
    if not url:
        raise ConfigError(
            f"{owner.URL_NAME} is not set. It is the address that logs in as {owner.ROLE} "
            "(NEXT_STEPS.md, item 6)."
        )
    with connect(url, name=owner.URL_NAME) as conn:
        owner.check_role(conn)
        _refuse_waiting_migrations(conn)
        yield conn


def _owner(args: argparse.Namespace) -> int:
    """Record or list the owner's statuses, or work on a packet or an application.

    SPEC.md, A69 to A74, A92, A97, A100 to A106 and A108 to A111.
    """
    if args.command in owner.LABEL_COMMANDS:
        return _labels(args)
    mark = _owner_mark(args)
    pasted = None
    if args.command == owner.DRAFT_COMMAND and args.questions is not None:
        pasted = read_pasted(read_text_file(args.questions, "questions"))
    address = check_source_url(args.url) if args.command == owner.SOURCE_COMMAND else None
    posting_id = None if args.posting_id is None else owner.posting_id_from(args.posting_id)
    with _owner_connection() as conn:
        if posting_id is None:
            return _list_marked(conn)
        posting = owner.find_posting(conn, posting_id)
        if posting is None:
            raise ConfigError(f"no stored posting has the ID {posting_id!r}; nothing was written")
        if address is not None:
            return _add_source(conn, posting, address)
        if args.command == owner.PACKET_COMMAND:
            return _show_packet(conn, posting)
        if args.command == owner.DRAFT_COMMAND:
            return _ask_for_draft(conn, posting, pasted)
        if args.command == owner.APPLICATION_COMMAND:
            return _show_application(conn, posting, args)
        if args.command == owner.APPROVE_COMMAND:
            return _approve(conn, posting, args)
        if mark is None:
            return _show_history(conn, posting)
        return _record_mark(conn, posting, mark)


def _labels(args: argparse.Namespace) -> int:
    """Draw the sample, ask for labels, or print the figures (SPEC.md, 6.3)."""
    # Postings hold any character, and Git Bash is UTF-8.
    _write_utf8(sys.stdout)
    with _owner_connection() as conn:
        if args.command == owner.SAMPLE_COMMAND:
            drawn = labels.draw_set(conn, anyway=args.anyway)
            print(
                f"sample {drawn.label_set_id}: {drawn.items} postings drawn from {drawn.matches} "
                f"matches, {drawn.model_rejects} rejected by the model and {drawn.rule_rejects} "
                f"rejected by rules; not decided, so in no group: {drawn.not_decided}"
            )
            print("Now run label. You can stop at any time and go on later.")
            return EXIT_OK
        current = labels.newest_set(conn)
        if current is None:
            raise ConfigError(f"no sample is drawn yet: run {owner.SAMPLE_COMMAND} first")
        if args.command == owner.ACCURACY_COMMAND:
            if not current.is_finished:
                print(
                    f"{current.labeled} of {current.items} postings are labeled. The figures wait "
                    "for the rest, so that they cannot steer a label."
                )
                return EXIT_OK
            found = labels.labeled_of(conn, current)
            sys.stdout.write(labels.report(current, found, labels.newest_version(conn)))
            return EXIT_OK
        if current.is_finished:
            print(f"all {current.items} postings are labeled: run {owner.ACCURACY_COMMAND}")
            return EXIT_OK
        items = labels.items_of(conn, current)

    # The connection is closed while the owner reads, which can take an hour;
    # each answer opens one of its own.
    def store(item: labels.Item) -> None:
        with _owner_connection() as conn:
            labels.save(conn, item)

    def read() -> str:
        try:
            return sys.stdin.readline()
        except KeyboardInterrupt:
            # Ctrl-C stops like q: every answer so far is saved.
            return ""

    print(labels.RUBRIC)
    missing = labels.ask(items, store=store, read=read, write=lambda text: print(text, flush=True))
    if missing:
        print(f"{missing} of {current.items} still to label: run label again to go on.")
    else:
        print(f"All {current.items} postings are labeled: run {owner.ACCURACY_COMMAND}.")
    return EXIT_OK


def _record_mark(conn: psycopg.Connection, posting: owner.Posting, mark: owner.Mark) -> int:
    current = owner.current_status(conn, posting.posting_id)
    if mark.status == "cleared" and (current is None or current.status == "cleared"):
        print(f"{owner.name_of(posting)}\nnothing to unmark: it has no status; nothing was written")
        return EXIT_OK
    if current is not None and current.same_as(mark):
        print(
            f"{owner.name_of(posting)}\nalready {owner.describe(current)}, since "
            f"{owner.when(current.recorded_at)}; nothing was written"
        )
        return EXIT_OK
    stored = owner.record(conn, posting.posting_id, mark)
    print(owner.name_of(posting))
    if mark.status == "cleared" and current is not None:
        print(f"unmarked (it was {owner.describe(current)}), at {owner.when(stored.recorded_at)}")
    else:
        print(f"{owner.describe(stored)}, recorded at {owner.when(stored.recorded_at)}")
    for warning in owner.warnings_for(posting, mark):
        print(f"warning: {warning}", file=sys.stderr)
    return EXIT_OK


def _list_marked(conn: psycopg.Connection) -> int:
    rows = owner.marked(conn)
    if not rows:
        print("nothing is marked")
        return EXIT_OK
    for row in rows:
        print(f"{owner.describe(row.status)} (since {owner.when(row.status.recorded_at)})")
        print(f"  {owner.name_of(row.posting)}")
    counts = Counter(row.status.status for row in rows)
    parts = [f"{counts[name]} {name}" for name in stages.MARKED_COUNTS]
    parts += [
        f"{counts[name]} {label}" for name, label in stages.STAGE_LABELS.items() if counts[name]
    ]
    print(f"{len(rows)} posting(s) marked: {', '.join(parts)}")
    return EXIT_OK


def _show_history(conn: psycopg.Connection, posting: owner.Posting) -> int:
    print(owner.name_of(posting))
    print(
        f"open: {'yes' if posting.is_open else 'no'}; current decision: {posting.outcome or 'none'}"
    )
    entries = owner.history(conn, posting.posting_id)
    if not entries:
        print("no status recorded")
    for entry in entries:
        print(f"  {owner.when(entry.recorded_at)}  {owner.describe(entry)}")
    return EXIT_OK


def _add_source(conn: psycopg.Connection, posting: owner.Posting, address: str) -> int:
    from job_ledger.owner import packet_view

    # Importing the SDK set its loggers from ANTHROPIC_LOG.
    _quiet_loggers()
    known = owner.sources_of(conn, posting.posting_id)
    if address in known:
        print(f"{owner.name_of(posting)}\nthis address is already added; nothing was written")
        return EXIT_OK
    if len(known) >= sources.MAX_SOURCES:
        raise ConfigError(
            f"this posting has {len(known)} addresses already, the most a packet reads; "
            "nothing was written"
        )
    owner.add_source(conn, posting.posting_id, address)
    print(owner.name_of(posting))
    print(f"added {address} ({len(known) + 1} of at most {sources.MAX_SOURCES} addresses)")
    if packet_view.request_for(conn, posting.posting_id) is None:
        print("warning: no packet is queued until you shortlist this posting", file=sys.stderr)
    return EXIT_OK


def _show_packet(conn: psycopg.Connection, posting: owner.Posting) -> int:
    from job_ledger.owner import packet_view

    # Importing the SDK set its loggers from ANTHROPIC_LOG.
    _quiet_loggers()
    # Quotes hold any character, and Git Bash and its files are UTF-8.
    _write_utf8(sys.stdout)
    sys.stdout.write(packet_view.render(posting, packet_view.load(conn, posting.posting_id)))
    return EXIT_OK


def _ask_for_draft(
    conn: psycopg.Connection, posting: owner.Posting, pasted: tuple[str, ...] | None
) -> int:
    from job_ledger.owner import application_view

    # Importing the SDK set its loggers from ANTHROPIC_LOG.
    _quiet_loggers()
    status = owner.current_status(conn, posting.posting_id)
    if status is None or status.status not in stages.DRAFTABLE:
        raise ConfigError(
            "shortlist this posting first: only a posting marked shortlisted, interested or "
            "applied gets an application; nothing was written"
        )
    waiting = application_view.queued_request(conn, posting.posting_id)
    if waiting is not None:
        asked = None if waiting[2] is None else tuple(waiting[2])
        if asked == pasted:
            print(
                f"{owner.name_of(posting)}\nalready asked for, at {owner.when(waiting[1])}; "
                "nothing was written"
            )
            return EXIT_OK
    application_view.ask(conn, posting.posting_id, pasted)
    print(owner.name_of(posting))
    print(
        "asked for: the next daily run chooses your resume lines and drafts the answers, if it "
        "fits the limits"
    )
    if pasted is not None:
        print(f"with the {len(pasted)} question(s) of your file")
    elif not posting.posting_id.startswith("greenhouse:"):
        print(
            "warning: this job board does not publish its questions, so only the resume is "
            "tailored. For answers, run draft again with --questions FILE, one question a line",
            file=sys.stderr,
        )
    if not posting.is_open:
        print("warning: this posting is no longer open", file=sys.stderr)
    return EXIT_OK


def _show_application(
    conn: psycopg.Connection, posting: owner.Posting, args: argparse.Namespace
) -> int:
    """Write an application's files where they are missing, and print what they rest on."""
    from job_ledger.owner import application_view as view
    from job_ledger.owner import tailor

    _quiet_loggers()
    _write_utf8(sys.stdout)
    state = view.load(conn, posting.posting_id)
    if state.shown is None:
        sys.stdout.write(view.render(posting, state))
        return EXIT_OK
    resume = load_resume(args.resume)
    preferences = read_preferences(args.preferences)
    folder = view.folder_for(Path(args.out), posting.posting_id, state.shown.application_id)
    source, pdf = folder / view.RESUME_FILE, folder / view.PDF_FILE
    texts = {folder / view.ANSWERS_FILE: view.answers_text(posting, state.shown, preferences)}
    facts = tailored = None
    try:
        built, facts = tailor.resume_facts(resume, state.shown.row["profile_fp"])
    except tailor.OtherResume:
        # The owner may have corrected resume.yaml since, as approve asks. The
        # tailored file that is there still counts; without it, a new draft must.
        if not source.exists():
            raise
    else:
        tailored = tailor.tailor(resume, built, state.shown.row["bullets"])
        texts[source] = tailor.dump_resume(tailored.data)
    notes = []

    def write_files() -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for path, text in texts.items():
            # A file that is there may hold the owner's edits.
            if path.exists():
                if path.read_bytes() != text.encode("utf-8"):
                    notes.append(f"kept your edited {path.name}")
            else:
                path.write_text(text, encoding="utf-8", newline="\n")

    if not _write_output(write_files, "application's files"):
        return EXIT_USAGE
    sys.stdout.write(view.render(posting, state))
    sys.stdout.write(view.details(state.shown, facts, tailored, folder))
    for note in notes:
        print(note)
    made = view.pdf_state(folder)
    if made.exists and not made.is_ours:
        print(
            f"kept your own {pdf.name}: approve takes only the one made from {source.name}, so "
            "delete it and run this again"
        )
    elif not made.is_current:
        # Last, so that a resume RenderCV cannot read still leaves the rest.
        view.record_rendered(folder, tailor.render_pdf(source, pdf, Path(args.resume).parent))
        print(f"rendered {pdf.as_posix()}")
    return EXIT_OK


def _approve(conn: psycopg.Connection, posting: owner.Posting, args: argparse.Namespace) -> int:
    """Record the hash of the files as they are, once they hold nothing invented (A106)."""
    from job_ledger.owner import application_view as view
    from job_ledger.owner import tailor

    _quiet_loggers()
    _write_utf8(sys.stdout)
    shown = view.load(conn, posting.posting_id).shown
    if shown is None:
        raise ConfigError("this posting has no application yet; nothing was written")
    folder = view.folder_for(Path(args.out), posting.posting_id, shown.application_id)
    digest, hashes = view.files_digest(folder)
    source, pdf = folder / view.RESUME_FILE, folder / view.PDF_FILE
    answers = read_text_file(folder / view.ANSWERS_FILE, "answers")
    # Everything that is in the way, at once, so that one fix does not lead to the next.
    steps = []
    foreign = tailor.not_from_resume(load_resume(source), load_resume(args.resume))
    if foreign:
        steps.append(
            f"{source.as_posix()} holds text that is not word for word in {args.resume} "
            f"({'; '.join(foreign)}): make the change in {args.resume} too"
        )
    made = view.pdf_state(folder)
    if not made.is_ours:
        steps.append(
            f"{pdf.as_posix()} is not the one made from {view.RESUME_FILE}: delete it and run the "
            "application command"
        )
    elif not made.is_current:
        steps.append(
            f"{pdf.as_posix()} was made before {view.RESUME_FILE} was changed: run the application "
            "command to make it again, and look at it"
        )
    if steps:
        raise ConfigError(f"{'. Then, '.join(steps)}. Nothing was written")
    print(owner.name_of(posting))
    known = {sha256: moment for sha256, moment in shown.approvals}
    if digest in known:
        print(f"already approved, at {owner.when(known[digest])}; nothing was written")
        return EXIT_OK
    at = view.record_approval(conn, shown.application_id, digest)
    print(f"approved application {shown.application_id} at {owner.when(at)}: {digest}")
    for name, sha256 in hashes.items():
        print(f"  {sha256}  {name}")
    left = view.marks_left(answers)
    if left:
        print(
            f"warning: {view.ANSWERS_FILE} still has {left} place(s) marked {view.YOURS}",
            file=sys.stderr,
        )
    print("Nothing was submitted. Apply on the employer's page yourself, then run applied.")
    return EXIT_OK


def _read_password(role: str) -> str:
    """A hidden prompt at a terminal; otherwise one line from standard input."""
    stream = sys.stdin
    if stream is None:
        raise ConfigError("no password was given; nothing was printed")
    try:
        if stream.isatty():
            return getpass.getpass(f"New password for {role} (not shown; paste it, then Enter): ")
        text = stream.read()
    except (EOFError, KeyboardInterrupt):
        raise ConfigError("no password was given; nothing was printed") from None
    text = text.removesuffix("\n").removesuffix("\r")
    if "\n" in text or "\r" in text:
        raise roles.PasswordError("give the password as one line; nothing was printed")
    return text


def _role_password(args: argparse.Namespace) -> int:
    """Print the SQL line that sets a role's password, from its SCRAM secret only (A73)."""
    password = roles.check_password(_read_password(args.role))
    print(roles.alter_role_line(args.role, roles.scram_secret(password)))
    return EXIT_OK


def _append(path: Path, text: str) -> None:
    with open(path, "a", encoding="utf-8", newline="") as handle:
        handle.write(text)


def _match_settings() -> tuple[MatchSettings | None, DecisionSummary | None]:
    """Check every setting decisions use, or say why they are skipped.

    Called before any request, so a setting that cannot work stops the run
    before a board is read.
    """
    from job_ledger.matching import decide

    settings = settings_from_env(os.environ)
    if settings is not None:
        # Load the SDK now, though the first call comes after the boards: one
        # that is not installed right stops the run before a board is read.
        # Importing it sets its loggers from ANTHROPIC_LOG.
        importlib.import_module("job_ledger.claude.client")
        _quiet_loggers()
        return settings, None
    names = empty_secrets(os.environ)
    reason = f"{' and '.join(names)} {'is' if len(names) == 1 else 'are'} empty"
    print(f"decisions are skipped: {reason}", file=sys.stderr)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning::Decisions are skipped: {reason}", flush=True)
    return None, decide.DecisionSummary.skipped(reason)


def _claude_exit(
    *results: PrepSummary | DraftSummary | DecisionSummary | RatingSummary | None,
) -> int:
    """The exit code the Claude calls call for, once discovery has succeeded."""
    summaries = [each for each in results if each is not None and each.spending]
    for summary in summaries:
        if summary.request_rejected and summary.spending is not None:
            print(
                "error: the Claude API rejected a request as faulty "
                f"({summary.spending.stopped}); model calls stopped for this run",
                file=sys.stderr,
            )
            return EXIT_INTERNAL
    for summary in summaries:
        if summary.api_refused and summary.spending is not None:
            print(
                f"error: the Claude API refused calls ({summary.spending.stopped}); the "
                "postings left wait for a later run",
                file=sys.stderr,
            )
            return EXIT_API_REFUSED
    return EXIT_OK


def _limits(boards: Sequence[BoardConfig]) -> Limits:
    """The run's request limits: in all, and for the host with the most boards."""
    hosts = Counter(
        ADAPTERS[board.ats].api_host(board) for board in boards if board.ats in ADAPTERS
    )
    busiest = max(hosts.values(), default=0)
    return Limits(
        max_requests=request_cap_for(len(boards)),
        max_requests_per_host=max(Limits.max_requests_per_host, request_cap_for(busiest)),
    )


def _discover(args: argparse.Namespace) -> int:
    if not 0 <= args.max_unread_share <= 1:
        raise ConfigError("--max-unread-share must be between 0 and 1")
    if args.decide and args.dry_run:
        raise ConfigError("--decide stores its decisions, so it cannot be used with --dry-run")
    if args.prep and not args.decide:
        raise ConfigError("--prep uses the settings of --decide, so give both")
    if args.draft and not args.decide:
        raise ConfigError("--draft uses the settings of --decide, so give both")
    if args.rate and not args.decide:
        raise ConfigError("--rate uses the settings of --decide, so give both")
    if args.miss_rate and not args.decide:
        raise ConfigError("--miss-rate uses the settings of --decide, so give both")
    companies = read_list_text(args.companies)
    boards = parse_list_text(companies)
    user_agent = _user_agent()
    _check_output(args.report_json, "--report-json")
    _check_output(args.summary_file, "--summary-file")
    settings: MatchSettings | None = None
    decisions: DecisionSummary | None = None
    prep_with: PrepSettings | None = None
    prep: PrepSummary | None = None
    draft_with: DraftSettings | None = None
    drafts: DraftSummary | None = None
    rate_with: RateSettings | None = None
    ratings: RatingSummary | None = None
    if args.decide:
        settings, decisions = _match_settings()
    if args.prep:
        from job_ledger.prep.prep import PrepSummary, prep_settings

        if settings is not None:
            prep_with = prep_settings(settings, os.environ)
        else:
            assert decisions is not None and decisions.skipped_because is not None
            prep = PrepSummary.skipped(decisions.skipped_because)
    if args.draft:
        from job_ledger.applying.drafts import DraftSummary, draft_settings

        if settings is not None:
            draft_with = draft_settings(settings, os.environ)
        else:
            assert decisions is not None and decisions.skipped_because is not None
            drafts = DraftSummary.skipped(decisions.skipped_because)
    if args.rate:
        from job_ledger.matching.rating import RatingSummary, rate_settings

        if settings is not None:
            rate_with = rate_settings(settings, os.environ)
        else:
            assert decisions is not None and decisions.skipped_because is not None
            ratings = RatingSummary.skipped(decisions.skipped_because)
    list_url: str | None = None
    miss_rate: MissRateSummary | None = None
    if args.miss_rate:
        from job_ledger.public_list.second_source import URL_VARIABLE, MissRateSummary, url_from_env

        list_url = url_from_env(os.environ)
        if settings is None:
            assert decisions is not None and decisions.skipped_because is not None
            miss_rate = MissRateSummary.skipped(decisions.skipped_because)
        elif list_url is None:
            miss_rate = MissRateSummary.skipped(f"{URL_VARIABLE} is not set")
    total = len(boards)
    position = 0

    def progress(record: BoardRecord) -> None:
        nonlocal position
        position += 1
        line = board_line(record, position, total, show_names=args.show_names)
        print(line, file=sys.stderr, flush=True)

    def decide_postings(store: PgStore, run_id: int) -> None:
        nonlocal decisions
        from job_ledger.matching.decide import run_decisions

        assert settings is not None
        decisions = run_decisions(
            store=store,
            run_id=run_id,
            settings=settings,
            transport_factory=make_transport,
            now=lambda: datetime.now(UTC),
        )

    def make_packets(store: PgStore, run_id: int) -> None:
        nonlocal prep
        if prep_with is not None:
            from job_ledger.prep.prep import run_prep

            prep = run_prep(
                store=store,
                run_id=run_id,
                settings=prep_with,
                transport_factory=make_transport,
                reader_factory=functools.partial(make_reader, user_agent=user_agent),
                now=lambda: datetime.now(UTC),
            )

    def draft_applications(store: PgStore, run_id: int) -> None:
        nonlocal drafts
        if draft_with is not None:
            from job_ledger.applying.drafts import run_drafts

            drafts = run_drafts(
                store=store,
                run_id=run_id,
                settings=draft_with,
                transport_factory=make_transport,
                form_factory=functools.partial(make_forms, user_agent=user_agent),
                now=lambda: datetime.now(UTC),
            )

    def rate_matches(store: PgStore, run_id: int) -> None:
        nonlocal ratings
        if rate_with is not None:
            from job_ledger.matching.rating import run_ratings

            ratings = run_ratings(
                store=store,
                run_id=run_id,
                settings=rate_with,
                transport_factory=make_transport,
                now=lambda: datetime.now(UTC),
            )

    def check_against_list(store: PgStore, run_id: int) -> None:
        nonlocal miss_rate
        if settings is not None and list_url is not None:
            from job_ledger.public_list.second_source import run_miss_rate

            miss_rate = run_miss_rate(
                conn=store.connection,
                run_id=run_id,
                url=list_url,
                prefs=settings.preferences,
                client_factory=functools.partial(make_list_client, user_agent=user_agent),
                user_agent=user_agent,
                now=lambda: datetime.now(UTC),
            )

    def after_boards(store: PgStore, run_id: int) -> None:
        # The few postings the owner chose go before the backlog (A94, A107),
        # and the ratings go last, so that they cover the day's matches (A126).
        # A fault in one step still fails the run, after the steps that follow.
        steps = [
            check_against_list,
            make_packets,
            draft_applications,
            decide_postings,
            rate_matches,
        ]

        def run_from(position: int) -> None:
            if position == len(steps):
                return
            try:
                steps[position](store, run_id)
            except Exception:
                run_from(position + 1)
                raise
            run_from(position + 1)

        run_from(0)

    def run(store: PgStore | None) -> int:
        nonlocal total
        hook = None
        sweep: Sweep | None = None
        if store is not None and settings is not None:
            # Called after the last board, while the run still holds its lock.
            hook = functools.partial(after_boards, store)
            if list_url is not None:
                from job_ledger.public_list.revealed import boards_to_read

                sweep = boards_to_read(
                    store.connection,
                    listed_keys(companies),
                    settings.preferences,
                    datetime.now(UTC),
                )
                total += len(sweep.boards)
        request_cap = request_cap_for(total)
        limits = _limits([*boards, *(sweep.boards if sweep is not None else ())])
        with PoliteClient(user_agent=user_agent, limits=limits) as client:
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
                before_finish=hook,
                sweep=sweep,
            )
        shown = {
            "show_names": args.show_names,
            "decisions": decisions,
            "prep": prep,
            "drafts": drafts,
            "ratings": ratings,
            "miss_rate": miss_rate,
        }
        sys.stdout.write(report.to_text(result, **shown))
        written = True
        if args.report_json:
            data = json.dumps(report.to_dict(result, **shown), indent=2)
            written &= _write_output(
                lambda: Path(args.report_json).write_text(data + "\n", encoding="utf-8"),
                "JSON report",
            )
        if args.summary_file:
            markdown = report.to_markdown(result, **shown)

            def append_summary() -> None:
                with open(args.summary_file, "a", encoding="utf-8") as handle:
                    handle.write(markdown)

            written &= _write_output(append_summary, "summary file")
        if not written:
            return EXIT_USAGE
        if not result.succeeded(args.max_unread_share):
            return EXIT_RUN_FAILED
        return _claude_exit(prep, drafts, decisions, ratings)

    if args.dry_run:
        return run(None)
    with connect(_database_url()) as conn:
        _refuse_waiting_migrations(conn)
        return run(PgStore(conn))
