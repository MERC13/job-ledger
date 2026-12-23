"""The parser, the start of every command, and the exit code of every error."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

import psycopg

from job_ledger import __version__
from job_ledger.cli import (
    applications,
    backups,
    database,
    discover,
    labeling,
    marks,
    passwords,
    setup,
)
from job_ledger.cli.exits import (
    EXIT_DATABASE,
    EXIT_INTERNAL,
    EXIT_RUN_FAILED,
    EXIT_USAGE,
    database_failure,
)
from job_ledger.cli.shared import quiet_loggers, tolerate_unprintable
from job_ledger.errors import ConfigError
from job_ledger.maintenance.backup import BackupError
from job_ledger.migrate import MigrationError
from job_ledger.storage.connection import RunLockError
from job_ledger.storage.decisions import RemovedTextError

# Each has ``add_commands``, which adds its commands to the parser and names
# the function that runs each one. The order is the order of ``--help``.
COMMAND_FILES = (
    discover,
    database,
    setup,
    backups,
    marks,
    applications,
    labeling,
    passwords,
)

log = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m job_ledger",
        description="Read public job boards and report what was checked.",
    )
    parser.add_argument("--version", action="version", version=f"job-ledger {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    for file in COMMAND_FILES:
        file.add_commands(commands)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # A company name the console cannot show must not stop a run that
    # already happened from printing its report.
    tolerate_unprintable(sys.stdout)
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(message)s",
        stream=sys.stderr,
    )
    quiet_loggers()
    try:
        return args.run(args)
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
    except BackupError as error:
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
