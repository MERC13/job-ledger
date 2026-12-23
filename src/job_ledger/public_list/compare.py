"""What the list has against what the boards' feeds had, one state for each entry (SPEC.md 6.2)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from job_ledger.matching.preferences import Preferences
from job_ledger.public_list.entries import PostingLink, in_scope
from job_ledger.public_list.estimate import Estimate, estimate

FOUND, MISSED, OUT_OF_SCOPE = "found", "missed", "out_of_scope"
NOT_ON_BOARD, CLOSED_BEFORE = "not_on_board", "closed_before"


@dataclass(frozen=True)
class FeedJob:
    """A stored posting that was open at some time in the window."""

    posting_id: str
    # Copies of one job on a board share it (A9).
    job: tuple[Any, ...]
    title: str = field(repr=False)
    location: str | None = field(repr=False)
    locations: tuple[str, ...] = field(repr=False)
    # On a board the owner's list named first, or revealed before the window.
    own: bool


@dataclass(frozen=True)
class ListedJob:
    """An entry the list held at some time in the window, and what is stored about it."""

    entry_id: str
    link: PostingLink
    title: str = field(repr=False)
    locations: tuple[str, ...] = field(repr=False)
    posting_id: str | None
    # Its board was read completely in the window.
    board_read: bool


@dataclass(frozen=True)
class Comparison:
    estimate: Estimate
    not_on_board: int
    missed: int
    missed_boards: int
    states: Mapping[str, str] = field(repr=False)


def compare(feed: Sequence[FeedJob], listed: Sequence[ListedJob], prefs: Preferences) -> Comparison:
    """Count the jobs each way found, and say what became of every entry.

    An entry whose posting is stored is judged by the stored title and
    places, so one job never passes the scope rule for one way and fails it
    for the other. An entry is left out of the count when its board was read
    and did not have it: the job was gone, or hidden from the feed.
    """
    wanted = {
        job.posting_id: job
        for job in feed
        if in_scope(job.title, job.location, job.locations, prefs)
    }
    open_ids = {job.posting_id for job in feed}
    by_feeds = {job.job for job in wanted.values() if job.own}
    by_list: set[tuple[Any, ...]] = set()
    states: dict[str, str] = {}
    boards: set[tuple[str, str, str]] = set()
    missed: set[tuple[Any, ...]] = set()
    not_on_board: set[tuple[Any, ...]] = set()
    for entry in listed:
        key: tuple[Any, ...] = (entry.link.ats, entry.link.external_id)
        if entry.posting_id is not None:
            if entry.posting_id not in open_ids:
                state = CLOSED_BEFORE
            elif entry.posting_id not in wanted:
                state = OUT_OF_SCOPE
            else:
                state = FOUND
                by_list.add(wanted[entry.posting_id].job)
        elif not in_scope(entry.title, None, entry.locations, prefs):
            state = OUT_OF_SCOPE
        elif entry.board_read:
            state = NOT_ON_BOARD
            not_on_board.add(key)
        else:
            state = MISSED
            missed.add(key)
            by_list.add(key)
            if entry.link.token is not None:
                boards.add((entry.link.ats, entry.link.region, entry.link.token))
        states[entry.entry_id] = state
    return Comparison(
        estimate(len(by_feeds), len(by_list), len(by_feeds & by_list)),
        not_on_board=len(not_on_board),
        missed=len(missed),
        missed_boards=len(boards),
        states=states,
    )
