"""Test doubles and builders. Every company, posting and response here is invented."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from job_ledger.boards import Adapter, FetchResult
from job_ledger.models import BoardConfig, BoardRecord, FetchError, Posting, make_posting
from job_ledger.store import BoardState
from job_ledger.sync import StoredPosting, SyncPlan

START = datetime(2026, 1, 5, 13, 17, tzinfo=UTC)


class FakeTime:
    """A clock that only moves when something sleeps or a test advances it."""

    def __init__(self) -> None:
        self.elapsed = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return 1000.0 + self.elapsed

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.elapsed += seconds

    def advance(self, seconds: float) -> None:
        self.elapsed += seconds

    def now(self) -> datetime:
        return START + timedelta(seconds=self.elapsed)


def board(
    ats: str = "greenhouse",
    token: str = "exampleco",
    *,
    company: str = "Example Co",
    region: str = "global",
    index: int = 1,
) -> BoardConfig:
    return BoardConfig(company=company, ats=ats, token=token, region=region, index=index)


def posting(of: BoardConfig, external_id: str = "1", **changes: Any) -> Posting:
    values: dict[str, Any] = {
        "title": "Software Engineer",
        "url": f"https://jobs.example.com/{external_id}",
        "location": "Springfield",
        "locations": ("Springfield",),
        "description_text": "Build and run the example service.",
    }
    values.update(changes)
    return make_posting(of, external_id=external_id, **values)


class ScriptedClient:
    """A JSON client that answers from a script and records what was asked."""

    def __init__(self, answers: Mapping[str, Any] | None = None) -> None:
        self.answers = dict(answers or {})
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.requests_sent = 0

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        query = dict(params or {})
        self.calls.append((url, query))
        self.requests_sent += 1
        key = url if "skip" not in query else f"{url}?skip={query['skip']}"
        answer = self.answers[key]
        if isinstance(answer, Exception):
            raise answer
        return answer


@dataclass
class FakeSource:
    """Stands in for a job-board system: boards are set by token, per test."""

    host: str = "boards.test"
    boards: dict[str, list[Posting] | Exception] = field(default_factory=dict)
    requests_per_read: int = 1

    def adapter(self, name: str = "greenhouse") -> Adapter:
        def fetch(client: Any, of: BoardConfig) -> FetchResult:
            client.requests_sent += self.requests_per_read
            content = self.boards[of.token]
            if isinstance(content, Exception):
                raise content
            return FetchResult(postings=tuple(content))

        return Adapter(name, lambda of: self.host, fetch)


class CountingClient:
    """The least a run needs from a client when adapters are fakes."""

    def __init__(self) -> None:
        self.requests_sent = 0

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        raise AssertionError("fake adapters do not use the client")


class MemoryStore:
    """An in-memory store with the same rules as the PostgreSQL one."""

    def __init__(self) -> None:
        self.runs: dict[int, dict[str, Any]] = {}
        self.boards: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.postings: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.fetches: list[dict[str, Any]] = []
        self.fail_on_record: Callable[[BoardRecord], bool] | None = None

    def start_run(
        self, *, started_at: datetime, triggered_by: str, code_version: str, boards_listed: int
    ) -> int:
        for run in self.runs.values():
            if run["status"] == "running":
                run.update(status="failed", finished_at=started_at)
        run_id = len(self.runs) + 1
        self.runs[run_id] = {
            "started_at": started_at,
            "finished_at": None,
            "status": "running",
            "triggered_by": triggered_by,
            "code_version": code_version,
            "boards_listed": boards_listed,
            "requests_sent": 0,
        }
        return run_id

    def ensure_board(self, board: BoardConfig, api_host: str) -> BoardState:
        key = (board.ats, board.region, board.token_key)
        row = self.boards.setdefault(
            key, {"board_id": len(self.boards) + 1, "first_read_at": None, "last_read_at": None}
        )
        row.update(token=board.token, api_host=api_host, company_name=board.company)
        return BoardState(board_id=row["board_id"], first_read=row["first_read_at"] is None)

    def load_postings(self, board_id: int) -> dict[str, StoredPosting]:
        return {
            posting_id: StoredPosting(
                posting_id, row["content_hash"], row["meta_hash"], is_open=row["status"] == "open"
            )
            for posting_id, row in self.postings.items()
            if row["board_id"] == board_id
        }

    def record_fetch(
        self, run_id: int, board_id: int, record: BoardRecord, plan: SyncPlan | None = None
    ) -> None:
        if self.fail_on_record is not None and self.fail_on_record(record):
            raise RuntimeError("the store failed")
        at = record.fetched_at
        if plan is not None:
            for item in plan.new:
                self.postings[item.posting_id] = {
                    "board_id": board_id,
                    "posting": item,
                    "content_hash": item.content_hash,
                    "meta_hash": item.meta_hash,
                    "status": "open",
                    "first_seen_at": at,
                    "last_seen_at": at,
                    "closed_at": None,
                }
                detail = {"backlog": True} if plan.first_read else {}
                self._event(item.posting_id, run_id, "first_seen", at, detail)
            for kind, items in (
                ("changed", plan.changed),
                ("reopened", plan.reopened),
                (None, plan.refreshed),
            ):
                for item in items:
                    self.postings[item.posting_id].update(
                        posting=item,
                        content_hash=item.content_hash,
                        meta_hash=item.meta_hash,
                        status="open",
                        closed_at=None,
                        last_seen_at=at,
                    )
                    if kind:
                        self._event(item.posting_id, run_id, kind, at, {})
            for posting_id in plan.unchanged:
                self.postings[posting_id]["last_seen_at"] = at
            for posting_id in plan.closed:
                self.postings[posting_id].update(status="closed", closed_at=at)
                self._event(posting_id, run_id, "closed", at, {})
            for row in self.boards.values():
                if row["board_id"] == board_id:
                    row["first_read_at"] = row["first_read_at"] or at
                    row["last_read_at"] = at
        self.fetches.append({"run_id": run_id, "board_id": board_id, "record": record})

    def finish_run(
        self, run_id: int, *, finished_at: datetime, status: str, requests_sent: int
    ) -> None:
        self.runs[run_id].update(
            finished_at=finished_at, status=status, requests_sent=requests_sent
        )

    def _event(
        self, posting_id: str, run_id: int, kind: str, at: datetime, detail: dict[str, Any]
    ) -> None:
        self.events.append(
            {
                "posting_id": posting_id,
                "run_id": run_id,
                "event_type": kind,
                "at": at,
                "detail": detail,
            }
        )

    def events_of(self, posting_id: str) -> list[str]:
        return [event["event_type"] for event in self.events if event["posting_id"] == posting_id]

    def open_ids(self) -> set[str]:
        return {posting_id for posting_id, row in self.postings.items() if row["status"] == "open"}


def not_found() -> FetchError:
    from job_ledger.models import ErrorKind

    return FetchError(ErrorKind.NOT_FOUND, "no board exists at this address", 404)
