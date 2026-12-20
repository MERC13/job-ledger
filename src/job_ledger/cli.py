"""Command line: ``discover``, ``migrate``, ``prune-text``, ``add-board``, ``build-profile`` and the backup commands.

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
on a database error and 4 on an unexpected error in this program.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import json
import logging
import os
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psycopg

from job_ledger import __version__, backup, report, retention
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
from job_ledger.store import PgStore, RemovedTextError, RunLockError, connect

if TYPE_CHECKING:
    from job_ledger.claude import ClaudeTransport
    from job_ledger.decide import DecisionSummary, MatchSettings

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
    return parser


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
    from job_ledger.claude import AnthropicTransport

    return AnthropicTransport(api_key)


def _tolerate_unprintable(stream: Any) -> None:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        with contextlib.suppress(ValueError, OSError):
            reconfigure(errors="backslashreplace")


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


def _append(path: Path, text: str) -> None:
    with open(path, "a", encoding="utf-8", newline="") as handle:
        handle.write(text)


def _match_settings() -> tuple[MatchSettings | None, DecisionSummary | None]:
    """Check every setting decisions use, or say why they are skipped.

    Called before any request, so a setting that cannot work stops the run
    before a board is read.
    """
    from job_ledger import decide

    # Importing the SDK set its loggers from ANTHROPIC_LOG.
    _quiet_loggers()
    settings = decide.settings_from_env(os.environ)
    if settings is not None:
        return settings, None
    names = decide.empty_secrets(os.environ)
    reason = f"{' and '.join(names)} {'is' if len(names) == 1 else 'are'} empty"
    print(f"decisions are skipped: {reason}", file=sys.stderr)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning::Decisions are skipped: {reason}", flush=True)
    return None, decide.DecisionSummary.skipped(reason)


def _decision_exit(decisions: DecisionSummary | None) -> int:
    """The exit code decisions call for, once discovery has succeeded."""
    if decisions is None or decisions.spending is None:
        return EXIT_OK
    stopped = decisions.spending.stopped
    if decisions.request_rejected:
        print(
            f"error: the Claude API rejected a request as faulty ({stopped}); "
            "model calls stopped for this run",
            file=sys.stderr,
        )
        return EXIT_INTERNAL
    if decisions.api_refused:
        print(
            f"error: the Claude API refused calls ({stopped}); the postings left wait for a "
            "later run",
            file=sys.stderr,
        )
        return EXIT_API_REFUSED
    return EXIT_OK


def _discover(args: argparse.Namespace) -> int:
    if not 0 <= args.max_unread_share <= 1:
        raise ConfigError("--max-unread-share must be between 0 and 1")
    if args.decide and args.dry_run:
        raise ConfigError("--decide stores its decisions, so it cannot be used with --dry-run")
    boards = load_boards(args.companies)
    user_agent = _user_agent()
    _check_output(args.report_json, "--report-json")
    _check_output(args.summary_file, "--summary-file")
    settings: MatchSettings | None = None
    decisions: DecisionSummary | None = None
    if args.decide:
        settings, decisions = _match_settings()
    request_cap = request_cap_for(len(boards))
    total = len(boards)
    position = 0

    def progress(record: BoardRecord) -> None:
        nonlocal position
        position += 1
        line = report.board_line(record, position, total, show_names=args.show_names)
        print(line, file=sys.stderr, flush=True)

    def decide_postings(store: PgStore, run_id: int) -> None:
        nonlocal decisions
        from job_ledger.decide import run_decisions

        assert settings is not None
        decisions = run_decisions(
            store=store,
            run_id=run_id,
            settings=settings,
            transport_factory=make_transport,
            now=lambda: datetime.now(UTC),
        )

    def run(store: PgStore | None) -> int:
        hook = None
        if store is not None and settings is not None:
            # Called after the last board, while the run still holds its lock.
            hook = functools.partial(decide_postings, store)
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
                before_finish=hook,
            )
        shown = {"show_names": args.show_names, "decisions": decisions}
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
        return _decision_exit(decisions)

    if args.dry_run:
        return run(None)
    with connect(_database_url()) as conn:
        _refuse_waiting_migrations(conn)
        return run(PgStore(conn))
