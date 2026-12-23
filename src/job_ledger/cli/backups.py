"""The four steps of the weekly backup. Each prints names and numbers, never row content."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

from job_ledger.cli import wiring
from job_ledger.cli.exits import EXIT_OK, EXIT_RUN_FAILED, EXIT_USAGE
from job_ledger.cli.shared import (
    add_verbose,
    annotate,
    append,
    check_output,
    read_database_url,
    write_output,
)
from job_ledger.errors import ConfigError
from job_ledger.maintenance import backup


def add_commands(commands: Any) -> None:
    """The four steps of the weekly backup (SPEC.md, A33), each run in its own workflow step."""
    folder = {"metavar": "FOLDER", "required": True}
    image = {
        "metavar": "IMAGE",
        "required": True,
        "help": "the PostgreSQL image whose pg_dump and pg_restore are used, pinned by digest",
    }
    summary = {"metavar": "PATH", "help": "append what was done as Markdown, for a job summary"}

    dump = commands.add_parser(
        "backup-dump",
        help="dump the job_ledger schema and take its counts in the same snapshot (DATABASE_URL)",
    )
    dump.add_argument("--image", **image)
    dump.add_argument("--out", help="where to write the dump and counts.json", **folder)
    dump.add_argument("--summary-file", **summary)
    add_verbose(dump)
    dump.set_defaults(run=_dump)

    encrypt = commands.add_parser(
        "backup-encrypt",
        help=f"encrypt the dump with {backup.PASSPHRASE_NAME}, delete the plaintext and check "
        f"the size against {backup.MAX_MB_NAME}",
    )
    encrypt.add_argument("--dir", help="the folder backup-dump wrote", **folder)
    encrypt.add_argument("--summary-file", **summary)
    add_verbose(encrypt)
    encrypt.set_defaults(run=_encrypt)

    decrypt = commands.add_parser(
        "backup-decrypt",
        help=f"check SHA256SUMS and decrypt the dump with {backup.PASSPHRASE_NAME}",
    )
    decrypt.add_argument("--dir", help="the folder that holds the backup", **folder)
    add_verbose(decrypt)
    decrypt.set_defaults(run=_decrypt)

    check = commands.add_parser(
        "backup-check",
        help=f"restore the decrypted dump into the empty throwaway database "
        f"{backup.RESTORE_URL_NAME} and compare it with counts.json",
    )
    check.add_argument("--dir", help="the folder that holds the decrypted backup", **folder)
    check.add_argument("--image", **image)
    check.add_argument("--summary-file", **summary)
    add_verbose(check)
    check.set_defaults(run=_check)


def _dump(args: argparse.Namespace) -> int:
    check_output(args.summary_file, "--summary-file")
    outcome = backup.dump(read_database_url(), Path(args.out), wiring.make_backup_tools(args.image))
    return _finish(outcome, True, args.summary_file)


def _encrypt(args: argparse.Namespace) -> int:
    check_output(args.summary_file, "--summary-file")
    outcome, ok = backup.encrypt(Path(args.dir), os.environ)
    return _finish(outcome, ok, args.summary_file)


def _decrypt(args: argparse.Namespace) -> int:
    return _finish(backup.decrypt(Path(args.dir), os.environ), True, None)


def _check(args: argparse.Namespace) -> int:
    check_output(args.summary_file, "--summary-file")
    url = os.environ.get(backup.RESTORE_URL_NAME, "").strip()
    if not url:
        raise ConfigError(f"{backup.RESTORE_URL_NAME} is not set")
    outcome, ok = backup.check(Path(args.dir), url, wiring.make_backup_tools(args.image))
    return _finish(outcome, ok, args.summary_file)


def _finish(outcome: backup.Outcome, ok: bool, summary_file: str | None) -> int:
    """Print what a step did, and append it to the job summary."""
    for warning in outcome.warnings:
        print(f"warning: {warning}", file=sys.stderr)
        annotate("warning", warning)
    for line in outcome.lines:
        print(line, flush=True)
    if summary_file and outcome.summary:
        text = "\n".join(outcome.summary) + "\n\n"
        if not write_output(lambda: append(Path(summary_file), text), "summary file"):
            return EXIT_USAGE
    return EXIT_OK if ok else EXIT_RUN_FAILED
