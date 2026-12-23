"""The rules that turn one complete read of a board into changes. No I/O here.

Only a complete, successful read reaches this module. A failed or partial read
changes nothing, so an error can never close a posting.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from job_ledger.models import Posting
from job_ledger.text import hash_version

# A board that loses this many postings, and more than half of its open ones,
# in a single read gets a warning in the report. The same goes for postings
# whose content changed.
MASS_CLOSURE_MIN = 5
MASS_CHANGE_MIN = 5


@dataclass(frozen=True)
class StoredPosting:
    """What the store already knows about a posting."""

    posting_id: str
    content_hash: str
    meta_hash: str
    is_open: bool
    # Its description was removed (SPEC.md, A32). The fingerprints still
    # describe the text it had, so a read with the same content refreshes
    # the row, which brings the text back without an event.
    text_cleared: bool = False


@dataclass(frozen=True)
class SyncPlan:
    """The changes one complete read calls for."""

    first_read: bool
    # Not stored before: inserted, with a "first_seen" event.
    new: tuple[Posting, ...] = ()
    # Stored open with different content: updated, with a "changed" event.
    changed: tuple[Posting, ...] = ()
    # Stored closed and listed again: updated and opened, with a "reopened" event.
    reopened: tuple[Posting, ...] = ()
    # Same content, but a link or label changed, the fingerprint version did,
    # or the stored text was removed: updated without an event.
    refreshed: tuple[Posting, ...] = ()
    # Stored open and identical: only "last seen" moves.
    unchanged: tuple[str, ...] = ()
    # Stored open and absent from this read: closed, with a "closed" event.
    closed: tuple[str, ...] = ()
    open_before: int = 0

    @property
    def seen(self) -> int:
        return (
            len(self.new)
            + len(self.changed)
            + len(self.reopened)
            + len(self.refreshed)
            + len(self.unchanged)
        )

    @property
    def new_count(self) -> int:
        """Postings that appeared on a board that had been read before."""
        return 0 if self.first_read else len(self.new)

    @property
    def backlog_count(self) -> int:
        """Postings stored on a board's first complete read."""
        return len(self.new) if self.first_read else 0

    @property
    def mass_closure(self) -> bool:
        return len(self.closed) >= MASS_CLOSURE_MIN and len(self.closed) * 2 > self.open_before

    @property
    def empties_board(self) -> bool:
        """The read lists nothing, and the board had open postings."""
        return self.open_before > 0 and self.seen == 0

    @property
    def mass_change(self) -> bool:
        return len(self.changed) >= MASS_CHANGE_MIN and len(self.changed) * 2 > self.open_before


def plan_unchanged(stored: Mapping[str, StoredPosting]) -> SyncPlan:
    """The plan for a board the server says has not changed since its latest complete read.

    That read is what is stored, so every open posting is seen again as it
    was, and closed postings stay closed.
    """
    open_ids = tuple(sorted(posting_id for posting_id, known in stored.items() if known.is_open))
    return SyncPlan(first_read=False, unchanged=open_ids, open_before=len(open_ids))


def plan_sync(
    stored: Mapping[str, StoredPosting], fetched: Sequence[Posting], *, first_read: bool
) -> SyncPlan:
    """Compare a complete read with what is stored for the board."""
    new: list[Posting] = []
    changed: list[Posting] = []
    reopened: list[Posting] = []
    refreshed: list[Posting] = []
    unchanged: list[str] = []
    fetched_ids: set[str] = set()
    for posting in fetched:
        if posting.posting_id in fetched_ids:
            raise ValueError("a read holds the same posting ID twice; remove duplicates first")
        fetched_ids.add(posting.posting_id)
        known = stored.get(posting.posting_id)
        if known is None:
            new.append(posting)
        elif not known.is_open:
            reopened.append(posting)
        elif known.content_hash == posting.content_hash:
            if known.meta_hash == posting.meta_hash and not known.text_cleared:
                unchanged.append(posting.posting_id)
            else:
                refreshed.append(posting)
        elif hash_version(known.content_hash) != hash_version(posting.content_hash):
            # Fingerprints of different versions cannot be compared, so a new
            # version alone is never reported as an edit.
            refreshed.append(posting)
        else:
            changed.append(posting)
    open_ids = [posting_id for posting_id, known in stored.items() if known.is_open]
    return SyncPlan(
        first_read=first_read,
        new=tuple(new),
        changed=tuple(changed),
        reopened=tuple(reopened),
        refreshed=tuple(refreshed),
        unchanged=tuple(unchanged),
        closed=tuple(sorted(set(open_ids) - fetched_ids)),
        open_before=len(open_ids),
    )
