"""Where a run's results are kept: PostgreSQL, in the ``job_ledger`` schema.

``PgStore`` is what the pipeline is handed. Each feature says what it needs of
a store beside its own code (a ``Protocol``), and the file here named after the
feature holds the SQL that gives it.
"""

from __future__ import annotations

from job_ledger.storage.applications import PgApplications
from job_ledger.storage.boards import PgBoards
from job_ledger.storage.decisions import PgDecisions
from job_ledger.storage.prep import PgPrep
from job_ledger.storage.ratings import PgRatings
from job_ledger.storage.retention import PgRetention
from job_ledger.storage.rough import PgRoughRatings


class PgStore(
    PgBoards, PgDecisions, PgPrep, PgApplications, PgRatings, PgRoughRatings, PgRetention
):
    """Everything the pipeline stores, through one connection. Each part is in its own file."""
