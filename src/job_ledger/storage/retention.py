"""Old posting texts: how many there are, removing them, and the database's size."""

from __future__ import annotations

from datetime import datetime

from job_ledger.maintenance.retention import RemovedTexts, StorageSizes, TextCounts
from job_ledger.storage.connection import PgConnection

# When a posting stopped being listed: the moment it closed, or, open on a
# board the company list dropped, the start of the run that dropped the board
# (SPEC.md, A32 and A47). A closed posting on a dropped board closed first.
_SINCE = "case when p.status = 'closed' then p.closed_at else b.unlisted_at end"

# Postings no longer listed that still have their text, counted for the
# report: those past the window, those a hold keeps, those still inside it.
_COUNT_TEXTS = f"""
with kept as (
    select
        pg_column_size(p.description_text) as bytes,
        {_SINCE} as since,
        exists (select 1 from job_ledger.text_holds h where h.posting_id = p.posting_id) as held
    from job_ledger.postings p
    join job_ledger.boards b on b.board_id = p.board_id
    where p.text_cleared_at is null
        and (p.status = 'closed' or (p.status = 'open' and not b.listed))
)
select
    count(*) filter (where not held and since <= %(cutoff)s),
    coalesce(sum(bytes) filter (where not held and since <= %(cutoff)s), 0),
    count(*) filter (where held),
    count(*) filter (where not held and since > %(cutoff)s),
    min(since) filter (where not held and since > %(cutoff)s),
    (select count(*) from job_ledger.postings where text_cleared_at is not null)
from kept
"""

# One batch: the oldest postings past the window lose their description,
# and nothing else. pg_column_size reads the stored size from the TOAST
# pointer, without reading the text. The trigger checks every row again.
_REMOVE_TEXTS = f"""
with picked as (
    select p.posting_id, p.board_id, p.status, pg_column_size(p.description_text) as bytes
    from job_ledger.postings p
    join job_ledger.boards b on b.board_id = p.board_id
    where p.text_cleared_at is null
        and (
            (p.status = 'closed' and p.closed_at <= %(cutoff)s)
            or (p.status = 'open' and not b.listed and b.unlisted_at <= %(cutoff)s)
        )
        and not exists (select 1 from job_ledger.text_holds h where h.posting_id = p.posting_id)
    order by {_SINCE}, p.posting_id collate "C"
    limit %(limit)s
)
update job_ledger.postings p
set description_text = '', text_cleared_at = %(at)s
from picked
where p.posting_id = picked.posting_id
returning picked.board_id, picked.status, picked.bytes
"""

# A board whose open postings lost their text forgets its ETag, so its next
# read is a full one, never an HTTP 304 that would leave the text out.
_FORGET_ETAGS = """
update job_ledger.boards
set etag = null, etag_items = null, etag_version = null
where board_id = any(%s::bigint[]) and etag is not null
"""

# The database size as Supabase counts it against the Free plan's 500 MB:
# every database, the template databases included.
_SIZES = """
select
    (select sum(pg_database_size(d.datname)) from pg_database d),
    pg_total_relation_size(c.oid),
    coalesce(pg_total_relation_size(nullif(c.reltoastrelid, 0)), 0)
from pg_class c
where c.oid = 'job_ledger.postings'::regclass
"""


class PgRetention(PgConnection):
    """Removing old posting texts, and what the database holds."""

    def text_counts(self, cutoff: datetime) -> TextCounts:

        row = self._conn.execute(_COUNT_TEXTS, {"cutoff": cutoff}).fetchone()
        assert row is not None
        eligible, eligible_bytes, held, within, next_since, removed = row
        return TextCounts(
            eligible=int(eligible),
            eligible_bytes=int(eligible_bytes),
            held=int(held),
            within_window=int(within),
            next_since=next_since,
            removed_in_all=int(removed),
        )

    def remove_texts(self, *, cutoff: datetime, at: datetime, limit: int) -> RemovedTexts:

        with self._conn.transaction():
            # The owner's shortlist must not land while the batch runs: the
            # batch would miss the new hold and remove the text (A74). SHARE
            # makes the owner's insert wait for this batch, and an insert not
            # yet committed makes this batch wait for it, so the hold check
            # below sees every hold. Readers are not blocked.
            self._conn.execute("lock table job_ledger.owner_status in share mode")
            rows = self._conn.execute(
                _REMOVE_TEXTS, {"cutoff": cutoff, "at": at, "limit": limit}
            ).fetchall()
            boards = sorted({board_id for board_id, status, _ in rows if status == "open"})
            forgotten = self._conn.execute(_FORGET_ETAGS, (boards,)).rowcount if boards else 0
        return RemovedTexts(
            postings=len(rows),
            bytes=sum(int(size) for _, _, size in rows),
            boards_etag_cleared=forgotten,
        )

    def vacuum_postings(self) -> None:
        """Make the removed text's space reusable. Plain VACUUM blocks no read or write."""
        # VACUUM cannot run inside a transaction block; this connection is in
        # autocommit mode. Never VACUUM FULL: it locks the table and needs room
        # for a whole copy.
        self._conn.execute("set statement_timeout = '10min'")
        try:
            self._conn.execute("vacuum (analyze) job_ledger.postings")
        finally:
            self._conn.execute("reset statement_timeout")

    def storage_sizes(self) -> StorageSizes:

        row = self._conn.execute(_SIZES).fetchone()
        assert row is not None
        return StorageSizes(
            database_bytes=int(row[0]), postings_bytes=int(row[1]), postings_toast_bytes=int(row[2])
        )
