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

The commands are in the files beside this one, listed in ``app.py``; what they
reach the outside with is in ``wiring.py``.
"""

from job_ledger.cli.app import build_parser, main
from job_ledger.cli.exits import (
    EXIT_API_REFUSED,
    EXIT_DATABASE,
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_RUN_FAILED,
    EXIT_USAGE,
    database_failure,
)

__all__ = [
    "EXIT_API_REFUSED",
    "EXIT_DATABASE",
    "EXIT_INTERNAL",
    "EXIT_OK",
    "EXIT_RUN_FAILED",
    "EXIT_USAGE",
    "build_parser",
    "database_failure",
    "main",
]
