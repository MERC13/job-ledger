"""``role-password``: the SQL line that sets a database role's password (SPEC.md, A73)."""

from __future__ import annotations

import argparse
import getpass
import sys
from typing import Any

from job_ledger.cli.exits import EXIT_OK
from job_ledger.cli.shared import add_verbose
from job_ledger.errors import ConfigError
from job_ledger.maintenance import roles


def add_commands(commands: Any) -> None:
    password = commands.add_parser(
        "role-password",
        help="read a role's new password at a hidden prompt and print the one SQL line that sets "
        "it, holding only its SCRAM-SHA-256 secret (connects to nothing)",
    )
    password.add_argument("role", choices=roles.ROLES)
    add_verbose(password)
    password.set_defaults(run=_role_password)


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
