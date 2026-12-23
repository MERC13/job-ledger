"""What one run found: the counts, each company's coverage and the run's status (SPEC.md 6.1)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from job_ledger.models import READ_OUTCOMES, BoardRecord, Outcome

# The coverage states of a company, from its boards' outcomes. The view
# job_ledger.company_coverage applies the same rules.
COVERAGE_STATES = ("covered", "partial", "not_read", "not_covered")


class _BoardTotals:
    """Totals over the records of a set of boards."""

    records: tuple[BoardRecord, ...]

    def _count(self, *outcomes: Outcome) -> int:
        return sum(record.outcome in outcomes for record in self.records)

    @property
    def boards_listed(self) -> int:
        return len(self.records)

    @property
    def boards_checked(self) -> int:
        return self._count(Outcome.OK, Outcome.OK_EMPTY)

    @property
    def boards_not_modified(self) -> int:
        """Checked boards that the server said had not changed (HTTP 304)."""
        return sum(record.not_modified for record in self.records)

    @property
    def boards_recent(self) -> int:
        return self._count(Outcome.RECENT)

    @property
    def boards_failed(self) -> int:
        return self._count(Outcome.NOT_FOUND, Outcome.ERROR)

    @property
    def boards_skipped(self) -> int:
        return self._count(Outcome.SKIPPED)

    @property
    def boards_not_covered(self) -> int:
        return self._count(Outcome.UNSUPPORTED)

    def total(self, field: str) -> int | None:
        """Sum a posting count over the boards that have it, or None if none has."""
        known = [value for record in self.records if (value := getattr(record, field)) is not None]
        return sum(known) if known else None


@dataclass(frozen=True)
class RevealedReport(_BoardTotals):
    """What a run read of the boards that the public list revealed."""

    records: tuple[BoardRecord, ...]
    gone: int = 0
    over_limit: int = 0


@dataclass(frozen=True)
class RunReport(_BoardTotals):
    """The result of one run. Totals are computed from the per-board records.

    ``records`` are the boards of the owner's list, and every total is about
    them alone, so a board nobody listed never makes the list look better
    covered. ``revealed`` holds the others; None when the run read none.
    """

    started_at: datetime
    finished_at: datetime
    dry_run: bool
    triggered_by: str
    code_version: str
    request_cap: int
    requests_sent: int
    records: tuple[BoardRecord, ...]
    run_id: int | None = None
    revealed: RevealedReport | None = None

    @property
    def unread_share(self) -> float:
        """The share of boards on supported systems that were not read.

        A board read recently enough by an earlier run counts as read.
        """
        readable = self.boards_listed - self.boards_not_covered
        return (self.boards_failed + self.boards_skipped) / readable if readable else 1.0

    @property
    def status(self) -> str:
        if self.boards_checked + self.boards_recent == 0:
            return "failed"
        revealed = self.revealed
        if (
            self.boards_failed
            or self.boards_skipped
            or (revealed is not None and (revealed.boards_failed or revealed.boards_skipped))
        ):
            return "complete_with_errors"
        return "complete"

    def succeeded(self, max_unread_share: float) -> bool:
        """False when no board was read or too many boards could not be read.

        Only the owner's list counts: revealed boards are extra, and hundreds
        of them read well must not hide that the list's own were not.
        """
        read = self.boards_checked + self.boards_recent
        return read > 0 and self.unread_share <= max_unread_share

    def company_coverage(self) -> dict[str, str]:
        """Each company's coverage state, in list order."""
        return company_coverage(self.records)


def company_coverage(records: Sequence[BoardRecord]) -> dict[str, str]:
    """Each company's coverage state, from the outcomes of its boards, in list order."""
    outcomes: dict[str, list[Outcome]] = {}
    for record in records:
        outcomes.setdefault(record.board.company, []).append(record.outcome)
    return {company: _coverage(found) for company, found in outcomes.items()}


def _coverage(outcomes: Sequence[Outcome]) -> str:
    read = sum(outcome in READ_OUTCOMES or outcome is Outcome.RECENT for outcome in outcomes)
    if all(outcome is Outcome.UNSUPPORTED for outcome in outcomes):
        return "not_covered"
    if read == len(outcomes):
        return "covered"
    return "partial" if read else "not_read"
