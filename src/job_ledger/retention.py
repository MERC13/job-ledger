"""Removing the text of postings that are no longer listed, 90 days after (SPEC.md, A32).

A posting is listed while it is open on a board the company list holds. It
stops being listed when it closes, or when the list drops its board (A47).
Ninety days after that its description is removed, unless a hold keeps it
(the ``text_holds`` view). Only the description goes: the row, its title,
location, links, compensation, fingerprints and dates, its events and its
decisions stay for good. A posting read in full again gets its text back.

Each run removes at most ``PRUNE_CAP`` descriptions, oldest first, in batches
of ``PRUNE_BATCH``, each batch one transaction, then runs a plain VACUUM so
the space can be used again. The database checks every removal itself (the
trigger of migration 0005). The report holds counts and sizes only: never a
posting ID, a title or a company name.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

# A32. Migration 0005's trigger says 90 days too; a test shows they agree.
TEXT_KEPT_FOR = timedelta(days=90)
# At most this many descriptions a run, so a mass trim of the list drains
# over several days instead of in one long transaction.
PRUNE_CAP = 5_000
PRUNE_BATCH = 1_000

# Sizes in MB of 1,048,576 bytes, as pg_size_pretty and Supabase's own
# figures count them. The Free plan turns the database read-only above 500 MB.
MB = 1_048_576
FREE_PLAN_MB = 500
WARN_ABOVE_MB = 400
FAIL_ABOVE_MB = 450

REPORT_VERSION = 1


@dataclass(frozen=True)
class TextCounts:
    """Postings no longer listed that still have their text."""

    # Past the window and not held: what a run removes, up to its cap.
    eligible: int = 0
    # Their descriptions' stored size, compressed as the database keeps it.
    eligible_bytes: int = 0
    # Kept at any age by a hold.
    held: int = 0
    # Not held, and still inside the window.
    within_window: int = 0
    # The earliest moment one of those stopped being listed.
    next_since: datetime | None = None
    # Postings whose description is gone, from every run so far.
    removed_in_all: int = 0


@dataclass(frozen=True)
class RemovedTexts:
    """What one batch, or a whole run, removed."""

    postings: int = 0
    bytes: int = 0
    # Boards whose ETag was forgotten, so their next read is a full one.
    boards_etag_cleared: int = 0

    def __add__(self, other: RemovedTexts) -> RemovedTexts:
        return RemovedTexts(
            self.postings + other.postings,
            self.bytes + other.bytes,
            self.boards_etag_cleared + other.boards_etag_cleared,
        )


@dataclass(frozen=True)
class StorageSizes:
    # Every database, the template databases included: Supabase's measure.
    database_bytes: int = 0
    # The postings table with its indexes and TOAST, and the TOAST part alone.
    postings_bytes: int = 0
    postings_toast_bytes: int = 0


class RetentionStore(Protocol):
    """What removing text needs from storage."""

    def take_run_lock(self) -> None:
        """Take the run lock, or raise ``RunInProgress`` at once."""
        ...

    def release_run_lock(self) -> None:
        """Release it, or raise ``RunLockError`` if it was lost."""
        ...

    def text_counts(self, cutoff: datetime) -> TextCounts: ...

    def remove_texts(self, *, cutoff: datetime, at: datetime, limit: int) -> RemovedTexts:
        """Remove the oldest ``limit`` descriptions past ``cutoff``, in one transaction."""
        ...

    def vacuum_postings(self) -> None: ...

    def storage_sizes(self) -> StorageSizes: ...


@dataclass(frozen=True)
class RetentionSummary:
    """One run of ``prune-text``, as counts and sizes."""

    at: datetime
    dry_run: bool
    cap: int
    before: TextCounts
    after: TextCounts
    removed: RemovedTexts
    vacuumed: bool
    sizes: StorageSizes

    @property
    def cutoff(self) -> datetime:
        return self.at - TEXT_KEPT_FOR

    @property
    def would_remove(self) -> int:
        """What a dry run would have removed."""
        return min(self.before.eligible, self.cap)

    @property
    def waiting_for_cap(self) -> int:
        """Past the window, not held, and left for a later run by the cap."""
        if self.dry_run:
            return self.before.eligible - self.would_remove
        return self.after.eligible

    @property
    def next_eligible_at(self) -> datetime | None:
        since = self.after.next_since
        # In UTC, where 90 days are always 2,160 hours, as in the trigger.
        return None if since is None else since.astimezone(UTC) + TEXT_KEPT_FOR

    @property
    def size_status(self) -> str:
        """``ok``, ``warning`` above 400 MB, or ``over_limit`` above 450 MB."""
        size = self.sizes.database_bytes
        if size > FAIL_ABOVE_MB * MB:
            return "over_limit"
        if size > WARN_ABOVE_MB * MB:
            return "warning"
        return "ok"

    def size_message(self) -> str | None:
        """What the owner is told when the database is getting full."""
        status = self.size_status
        if status == "ok":
            return None
        size = megabytes(self.sizes.database_bytes)
        if status == "over_limit":
            return (
                f"The database is {size} MB, above {FAIL_ABOVE_MB} MB of the Free plan's "
                f"{FREE_PLAN_MB} MB, where it turns read-only. Trim the company list or "
                "remove data by hand (SPEC.md A2, A32)."
            )
        return (
            f"The database is {size} MB, above {WARN_ABOVE_MB} MB of the Free plan's "
            f"{FREE_PLAN_MB} MB (SPEC.md A32)."
        )


def prune_text(
    store: RetentionStore,
    *,
    now: datetime,
    cap: int = PRUNE_CAP,
    batch: int = PRUNE_BATCH,
    dry_run: bool = False,
) -> RetentionSummary:
    """Remove the descriptions past the window, up to ``cap``, then report.

    ``now`` should be the database's own clock: the trigger refuses a removal
    dated after its own ``now()``. A dry run counts and changes nothing.
    """
    if not 0 < cap <= PRUNE_CAP or batch <= 0:
        raise ValueError(f"the cap must be between 1 and {PRUNE_CAP}, and a batch above 0")
    # In UTC: Python adds days to a time in a zone with summer time by the
    # wall clock, so 90 days would sometimes be 89 days and 23 hours.
    now = now.astimezone(UTC)
    cutoff = now - TEXT_KEPT_FOR
    store.take_run_lock()
    try:
        before = store.text_counts(cutoff)
        removed = RemovedTexts()
        if not dry_run:
            while removed.postings < cap:
                limit = min(batch, cap - removed.postings)
                done = store.remove_texts(cutoff=cutoff, at=now, limit=limit)
                removed += done
                if done.postings < limit:
                    break
        vacuumed = removed.postings > 0
        if vacuumed:
            store.vacuum_postings()
        after = store.text_counts(cutoff) if vacuumed else before
        sizes = store.storage_sizes()
    except BaseException:
        # The first error is the one to report.
        with contextlib.suppress(Exception):
            store.release_run_lock()
        raise
    store.release_run_lock()
    return RetentionSummary(
        at=now,
        dry_run=dry_run,
        cap=cap,
        before=before,
        after=after,
        removed=removed,
        vacuumed=vacuumed,
        sizes=sizes,
    )


def megabytes(size: int) -> str:
    """A size in MB of 1,048,576 bytes, to one decimal place: ``141.8``."""
    return f"{size / MB:.1f}"


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


def _day(moment: datetime | None) -> str:
    return f"{moment:%Y-%m-%d}" if moment is not None else "none"


def to_dict(summary: RetentionSummary) -> dict[str, Any]:
    """The report as plain data, ready to be written as JSON. Counts and sizes only."""
    return {
        "report_version": REPORT_VERSION,
        "dry_run": summary.dry_run,
        "at": summary.at.isoformat(),
        "window_days": TEXT_KEPT_FOR.days,
        "cutoff": summary.cutoff.isoformat(),
        "cap": summary.cap,
        # Before the run, and what this run removed (a dry run removes nothing).
        "eligible": summary.before.eligible,
        "eligible_bytes": summary.before.eligible_bytes,
        "would_remove": summary.would_remove if summary.dry_run else None,
        "removed": summary.removed.postings,
        "removed_bytes": summary.removed.bytes,
        "boards_etag_cleared": summary.removed.boards_etag_cleared,
        # After the run.
        "waiting_for_cap": summary.waiting_for_cap,
        "held": summary.after.held,
        "within_window": summary.after.within_window,
        "next_eligible_at": _iso(summary.next_eligible_at),
        "removed_in_all": summary.after.removed_in_all,
        "vacuumed": summary.vacuumed,
        "sizes": {
            "database_bytes": summary.sizes.database_bytes,
            "postings_bytes": summary.sizes.postings_bytes,
            "postings_toast_bytes": summary.sizes.postings_toast_bytes,
            "free_plan_mb": FREE_PLAN_MB,
            "warn_above_mb": WARN_ABOVE_MB,
            "fail_above_mb": FAIL_ABOVE_MB,
            "status": summary.size_status,
        },
    }


def _removed_line(summary: RetentionSummary) -> str:
    if summary.dry_run:
        return (
            f"would remove {summary.would_remove} of {summary.before.eligible} "
            f"({megabytes(summary.before.eligible_bytes)} MB stored); nothing changed"
        )
    return f"{summary.removed.postings} ({megabytes(summary.removed.bytes)} MB stored)"


def to_markdown(summary: RetentionSummary) -> str:
    """The report as Markdown, for a GitHub Actions job summary."""
    sizes = summary.sizes
    heading = "Text retention dry run" if summary.dry_run else "Text retention"
    lines = [
        f"## {heading} (SPEC.md A32)",
        "",
        f"{summary.at:%Y-%m-%d %H:%M} UTC. Descriptions are removed {TEXT_KEPT_FOR.days} days "
        f"after a posting stops being listed: here, from postings that closed, or whose board "
        f"left the list, before {summary.cutoff:%Y-%m-%d %H:%M} UTC.",
        "",
        "| Text retention | Value |",
        "| --- | --- |",
        f"| Descriptions removed this run | {_removed_line(summary)} |",
        f"| Past the window, waiting for a later run (cap {summary.cap}) | "
        f"{summary.waiting_for_cap} |",
        f"| Kept by a hold | {summary.after.held} |",
        f"| No longer listed, still within {TEXT_KEPT_FOR.days} days | "
        f"{summary.after.within_window}; the next is due {_day(summary.next_eligible_at)} |",
        f"| Removed in all | {summary.after.removed_in_all} |",
        f"| Boards whose ETag was cleared | {summary.removed.boards_etag_cleared} |",
        f"| VACUUM | {'ran' if summary.vacuumed else 'not needed'} |",
        f"| Postings table | {megabytes(sizes.postings_bytes)} MB, "
        f"{megabytes(sizes.postings_toast_bytes)} MB of it TOAST |",
        f"| Database, as Supabase counts it | {megabytes(sizes.database_bytes)} MB of the Free "
        f"plan's {FREE_PLAN_MB} MB |",
        "",
    ]
    message = summary.size_message()
    if message is not None:
        lines += [message, ""]
    if summary.size_status == "over_limit":
        lines += [
            f"Above {FAIL_ABOVE_MB} MB this step fails, so GitHub emails the owner (A34).",
            "",
        ]
    return "\n".join(lines) + "\n"


def to_text(summary: RetentionSummary) -> str:
    """The report as plain text, for the terminal."""
    sizes = summary.sizes
    lines = [
        f"{'Text retention dry run' if summary.dry_run else 'Text retention'}: "
        f"{TEXT_KEPT_FOR.days} days, cutoff {summary.cutoff:%Y-%m-%d %H:%M} UTC",
        f"Removed: {_removed_line(summary)}; {summary.waiting_for_cap} waiting for the cap of "
        f"{summary.cap}, {summary.after.held} held, {summary.after.within_window} within the "
        f"window (next due {_day(summary.next_eligible_at)}), "
        f"{summary.after.removed_in_all} removed in all",
        f"Sizes: database {megabytes(sizes.database_bytes)} MB of the Free plan's "
        f"{FREE_PLAN_MB} MB; postings {megabytes(sizes.postings_bytes)} MB "
        f"({megabytes(sizes.postings_toast_bytes)} MB TOAST); VACUUM "
        f"{'ran' if summary.vacuumed else 'not needed'}",
    ]
    return "\n".join(lines) + "\n"
