"""The commands that look after the database: ``migrate`` and ``prune-text``."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from job_ledger.cli import wiring
from job_ledger.cli.exits import EXIT_OK, EXIT_RUN_FAILED, EXIT_USAGE
from job_ledger.cli.shared import (
    add_verbose,
    annotate,
    check_output,
    read_database_url,
    refuse_waiting_migrations,
    write_reports,
)
from job_ledger.errors import ConfigError
from job_ledger.maintenance import retention
from job_ledger.migrate import migrate


def add_commands(commands: Any) -> None:
    migrate_command = commands.add_parser(
        "migrate", help="apply database migrations that are not applied yet"
    )
    add_verbose(migrate_command)
    migrate_command.set_defaults(run=_migrate)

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
    add_verbose(prune)
    prune.set_defaults(run=_prune_text)


def _migrate(_: argparse.Namespace) -> int:
    with wiring.connect(read_database_url()) as conn:
        applied = migrate(conn)
    if applied:
        for name in applied:
            print(f"applied {name}")
    else:
        print("nothing to apply: the database is up to date")
    return EXIT_OK


def _prune_text(args: argparse.Namespace) -> int:
    """Remove old posting text and report counts and sizes (SPEC.md A32)."""
    if not 1 <= args.max_postings <= retention.PRUNE_CAP:
        raise ConfigError(f"--max-postings must be between 1 and {retention.PRUNE_CAP}")
    check_output(args.report_json, "--report-json")
    check_output(args.summary_file, "--summary-file")
    url = read_database_url("prune-text needs the database, with --dry-run too.")
    with wiring.connect(url) as conn:
        refuse_waiting_migrations(conn)
        store = wiring.PgStore(conn)
        summary = retention.prune_text(
            store, now=store.database_now(), cap=args.max_postings, dry_run=args.dry_run
        )
    sys.stdout.write(retention.to_text(summary))
    if not write_reports(
        args, lambda: retention.to_dict(summary), lambda: retention.to_markdown(summary)
    ):
        return EXIT_USAGE
    message = summary.size_message()
    if message is None:
        return EXIT_OK
    over = summary.size_status == "over_limit"
    level = "error" if over else "warning"
    print(f"{level}: {message}", file=sys.stderr)
    # A run that failed also emails the owner (A34).
    annotate(level, message)
    return EXIT_RUN_FAILED if over else EXIT_OK
