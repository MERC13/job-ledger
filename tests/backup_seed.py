"""Invented rows for the backup round trip in CI (``backup-round-trip.yml``).

Run as ``python tests/backup_seed.py`` with SEED_DATABASE_URL naming an empty
throwaway database on this machine, whose name ends in ``_test``. It applies
the migrations and stores the tests' two invented stories, the owner's
statuses on them, a prep packet, an application, hand labels, ratings, jobs
from elsewhere, a comparison with a public list and rough scores of its jobs,
so every table has rows. Nothing here is real data.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

import psycopg
from psycopg import conninfo

import scenario
from job_ledger import database
from job_ledger.database import connect
from job_ledger.migrate import migrate
from job_ledger.storage.store import PgStore

NAME = "SEED_DATABASE_URL"


def seed(url: str) -> None:
    with connect(url) as conn:
        migrate(conn)
        scenario.decision_story(PgStore(conn))
        scenario.mark_story(conn)
        scenario.packet_story(conn)
        scenario.stored_application(conn)
        scenario.label_story(conn)
        scenario.rating_story(conn)
        scenario.outside_story(conn)
        scenario.run_days(PgStore(conn))
        scenario.miss_story(conn)
        scenario.rough_story(conn)


def main(environ: Mapping[str, str]) -> None:
    url = environ.get(NAME, "").strip()
    try:
        params = conninfo.conninfo_to_dict(url) if url else {}
    except psycopg.Error:
        params = {}
    local = database.is_local(str(params.get("host") or "")) and database.is_local(
        str(params.get("hostaddr") or "")
    )
    if not (url and local and str(params.get("dbname") or "").endswith("_test")):
        raise SystemExit(
            f"{NAME} must name a throwaway database on this machine whose name ends in _test"
        )
    seed(url)
    print("stored the invented stories")


if __name__ == "__main__":
    main(os.environ)
