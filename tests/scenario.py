"""A four-day story used to test a store: the same script runs against the
in-memory store and against PostgreSQL, so the two cannot drift apart.

Day 1  The board is read for the first time: postings 1, 2 and 3 are backlog.
       A second board does not exist (404).
Day 2  Posting 1 has new content, posting 2 has a new link only, posting 3 is
       gone and posting 4 appears.
Day 3  The read fails, so nothing changes.
Day 4  Posting 3 is back, posting 4 is gone and posting 1 is as it was.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fakes import START, CountingClient, FakeSource, board, not_found, posting
from job_ledger.discovery import READ_FLOOR, RunReport, run_discovery
from job_ledger.models import ErrorKind, FetchError

MAIN = board("greenhouse", "exampleco", company="Example Co", index=1)
MISSING = board("greenhouse", "nosuchboard", company="Missing Co", index=2)
UNSUPPORTED = board("workday", "sampleco", company="Sample Co", index=3)
BOARDS = [MAIN, MISSING, UNSUPPORTED]

ID = {n: f"greenhouse:exampleco:{n}" for n in range(1, 5)}


def _day(number: int) -> dict[str, Any]:
    one = posting(MAIN, "1")
    two = posting(MAIN, "2", title="Data Engineer")
    three = posting(MAIN, "3", title="Product Designer")
    four = posting(MAIN, "4", title="Account Manager")
    content: dict[int, Any] = {
        1: [one, two, three],
        2: [
            posting(MAIN, "1", description_text="The role has been rewritten."),
            posting(MAIN, "2", title="Data Engineer", url="https://careers.example.com/2"),
            four,
        ],
        3: FetchError(ErrorKind.HTTP_ERROR, "HTTP 503 after every attempt", 503),
        4: [
            posting(MAIN, "1", description_text="The role has been rewritten."),
            posting(MAIN, "2", title="Data Engineer", url="https://careers.example.com/2"),
            three,
        ],
    }
    return {"exampleco": content[number], "nosuchboard": not_found()}


def run_day(
    store: Any, number: int, *, read_floor: timedelta = READ_FLOOR, hours: float = 0
) -> RunReport:
    """Run one day of the story against ``store``, ``hours`` after the usual time."""
    source = FakeSource(boards=_day(number))
    moment = START + timedelta(days=number - 1, hours=hours)
    return run_discovery(
        BOARDS,
        client=CountingClient(),
        store=store,
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=26,
        adapters={"greenhouse": source.adapter()},
        read_floor=read_floor,
    )


def run_days(store: Any, days: int = 4) -> list[RunReport]:
    """Run the story from day 1 and return one report per day."""
    return [run_day(store, number) for number in range(1, days + 1)]


def counts(report: RunReport) -> dict[str, int | None]:
    """The main board's posting counts in one report."""
    record = report.records[0]
    return {
        "seen": record.postings_seen,
        "new": record.postings_new,
        "backlog": record.postings_backlog,
        "changed": record.postings_changed,
        "closed": record.postings_closed,
        "reopened": record.postings_reopened,
    }


EXPECTED_COUNTS = [
    {"seen": 3, "new": 0, "backlog": 3, "changed": 0, "closed": 0, "reopened": 0},
    {"seen": 3, "new": 1, "backlog": 0, "changed": 1, "closed": 1, "reopened": 0},
    {"seen": None, "new": None, "backlog": None, "changed": None, "closed": None, "reopened": None},
    {"seen": 3, "new": 0, "backlog": 0, "changed": 0, "closed": 1, "reopened": 1},
]

EXPECTED_EVENTS = {
    ID[1]: ["first_seen", "changed"],
    ID[2]: ["first_seen"],
    ID[3]: ["first_seen", "closed", "reopened"],
    ID[4]: ["first_seen", "closed"],
}

EXPECTED_OPEN = {ID[1], ID[2], ID[3]}
