"""Test doubles and builders. Every company, posting and response here is invented."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from job_ledger.applying.drafts import ApplicationRequest, ApplicationRow
from job_ledger.boards import Adapter, FetchResult, Validator
from job_ledger.claude.budget import SpendTotals
from job_ledger.claude.messages import ModelReply, ModelRequest, Usage
from job_ledger.discovery.state import BoardState
from job_ledger.discovery.sync import StoredPosting, SyncPlan
from job_ledger.maintenance.retention import RemovedTexts, StorageSizes, TextCounts
from job_ledger.matching.decide import (
    NOT_DECIDED_CAUSES,
    RETRIED_LAST,
    Candidate,
    CurrentDecision,
    DecisionRow,
    OpenOutcomes,
)
from job_ledger.matching.matcher import REASON_CATEGORIES, MatcherVersion, posting_text
from job_ledger.matching.rating import RatingRequest, RatingRow
from job_ledger.matching.rough import RoughJob, RoughRow
from job_ledger.matching.rules import RuleName
from job_ledger.models import (
    READ_OUTCOMES,
    BoardConfig,
    BoardRecord,
    ErrorKind,
    FetchError,
    Outcome,
    Posting,
    make_posting,
)
from job_ledger.prep.prep import PacketRow, PrepRequest
from job_ledger.public_list.entries import MAIN_SECTIONS, SECTIONS
from job_ledger.stages import DRAFTABLE, ENDS_PREP, UNDECIDED_STAGES
from job_ledger.storage.connection import RunInProgress, RunLockError
from job_ledger.storage.decisions import RemovedTextError
from job_ledger.web.http import Page, RobotsFile

# What a fake host answers for robots.txt unless a test says otherwise:
# the file does not exist, which restricts nothing.
NO_ROBOTS = RobotsFile(404, None)
NOT_MODIFIED = object()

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
    """A JSON client that answers from a script and records what was asked.

    An answer of ``NOT_MODIFIED`` stands for HTTP 304, given only when the
    request names an ETag. ``etags`` holds the ETag each answer carries.
    """

    def __init__(
        self, answers: Mapping[str, Any] | None = None, etags: Mapping[str, str] | None = None
    ) -> None:
        self.answers = dict(answers or {})
        self.etags = dict(etags or {})
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.sent_etags: list[str | None] = []
        self.requests_sent = 0

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        return self.get_page(url, params).data

    def get_page(
        self, url: str, params: Mapping[str, str] | None = None, *, etag: str | None = None
    ) -> Page:
        query = dict(params or {})
        self.calls.append((url, query))
        self.sent_etags.append(etag)
        self.requests_sent += 1
        key = url if "skip" not in query else f"{url}?skip={query['skip']}"
        answer = self.answers[key]
        if isinstance(answer, Exception):
            raise answer
        if answer is NOT_MODIFIED:
            assert etag is not None, "a 304 answers only a request that names an ETag"
            return Page(None, etag, not_modified=True)
        return Page(answer, self.etags.get(key))


@dataclass
class FakeSource:
    """Stands in for a job-board system: boards are set by token, per test.

    A board with an entry in ``etags`` hands out that ETag, and answers "not
    changed" when a read sends the same one back.
    """

    host: str = "boards.test"
    boards: dict[str, list[Posting] | Exception] = field(default_factory=dict)
    etags: dict[str, str] = field(default_factory=dict)
    requests_per_read: int = 1
    path: str = "/"

    def adapter(self, name: str = "greenhouse", *, proves_complete: bool = True) -> Adapter:
        def fetch(client: Any, of: BoardConfig, validator: Validator | None = None) -> FetchResult:
            client.requests_sent += self.requests_per_read
            etag = self.etags.get(of.token)
            if validator is not None and etag is not None and validator.etag == etag:
                return FetchResult(postings=(), not_modified=True, validator=validator)
            content = self.boards[of.token]
            if isinstance(content, Exception):
                raise content
            return FetchResult(postings=tuple(content), validator=Validator(etag) if etag else None)

        return Adapter(
            name,
            lambda of: self.host,
            fetch,
            lambda of: f"{self.path}{of.token}",
            proves_complete=proves_complete,
        )


class CountingClient:
    """The least a run needs from a client when adapters are fakes.

    robots.txt answers come from ``robots`` by host, and are not counted as
    requests unless ``count_robots`` is set.
    """

    def __init__(
        self,
        robots: Mapping[str, RobotsFile | FetchError] | None = None,
        *,
        count_robots: bool = False,
    ) -> None:
        self.requests_sent = 0
        self.robots = dict(robots or {})
        self.count_robots = count_robots
        self.robots_asked: list[str] = []
        self.intervals: dict[str, float] = {}
        self.policies: dict[str, Any] = {}

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        raise AssertionError("fake adapters do not use the client")

    def get_page(
        self, url: str, params: Mapping[str, str] | None = None, *, etag: str | None = None
    ) -> Page:
        raise AssertionError("fake adapters do not use the client")

    def get_robots_txt(self, host: str) -> RobotsFile:
        self.robots_asked.append(host)
        if self.count_robots:
            self.requests_sent += 1
        answer = self.robots.get(host, NO_ROBOTS)
        if isinstance(answer, FetchError):
            raise answer
        return answer

    def set_min_interval(self, host: str, seconds: float) -> None:
        self.intervals[host] = seconds

    def set_robots_policy(self, host: str, policy: Any) -> None:
        self.policies[host] = policy


@dataclass(frozen=True)
class ListJob:
    """A job of the public list as it is stored, and the posting its link leads to."""

    entry_id: str
    company: str = "Listed Co"
    title: str = "Software Engineering Intern"
    kind: str = "software"
    posted_at: datetime | None = START
    posting_id: str | None = None


class MemoryStore:
    """An in-memory store with the same rules as the PostgreSQL one."""

    def __init__(self) -> None:
        self.runs: dict[int, dict[str, Any]] = {}
        self.boards: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.postings: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.fetches: list[dict[str, Any]] = []
        self.fail_on_record: Callable[[BoardRecord], bool] | None = None
        self.matcher_versions: dict[str, dict[str, Any]] = {}
        self.api_calls: dict[int, dict[str, Any]] = {}
        self.decisions: list[dict[str, Any]] = []
        # Prep: the owner's statuses and addresses as (ID, posting, value) rows,
        # and the packets with the run that stored each.
        self.owner_statuses: list[tuple[int, str, str]] = []
        self.owner_sources: list[tuple[int, str, str]] = []
        self.packets: list[tuple[int, PacketRow]] = []
        # Applications: the owner's requests as (ID, posting, questions) rows,
        # and the applications with the run that stored each.
        self.asked: list[tuple[int, str, tuple[str, ...] | None]] = []
        self.applications: list[tuple[int, ApplicationRow]] = []
        self.ratings: list[tuple[int, RatingRow]] = []
        # The public list by entry ID: each job with the run that last found it and
        # when it was first found, the stage and the posting of a job the owner
        # tracks, and the rough scores with the run that stored each.
        self.listed: dict[str, tuple[ListJob, int, datetime]] = {}
        self.tracked: dict[str, tuple[str, str | None]] = {}
        self.roughs: list[tuple[int, RoughRow]] = []
        # Text retention: the text_holds view, the run lock, the database's
        # clock and the sizes it reports, and the VACUUMs run.
        self.text_holds: set[str] = set()
        self.run_lock_held = False
        self.now = START
        self.sizes = StorageSizes()
        self.vacuums = 0

    def start_run(
        self,
        *,
        started_at: datetime,
        triggered_by: str,
        code_version: str,
        boards_listed: int,
        boards_revealed: int = 0,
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
            "boards_revealed": boards_revealed,
            "requests_sent": 0,
        }
        return run_id

    def ensure_board(self, board: BoardConfig, api_host: str) -> BoardState:
        key = (board.ats, board.region, board.token_key)
        row = self.boards.setdefault(
            key,
            {
                "board_id": len(self.boards) + 1,
                "first_read_at": None,
                "last_read_at": None,
                "validator": None,
                "listed": True,
                "unlisted_at": None,
                "origin": "public_list",
                "stored_by": None,
            },
        )
        row.update(token=board.token, api_host=api_host, company_name=board.company)
        if not board.revealed:
            row["origin"] = "list"
        first_read = row["first_read_at"] is None or row["stored_by"] != board.stored_by
        requested = [
            fetch["record"]
            for fetch in self.fetches
            if fetch["board_id"] == row["board_id"] and fetch["record"].requests_sent > 0
        ]
        # As in SQL: the latest, and among equal times the one stored last.
        last = sorted(requested, key=lambda record: record.fetched_at)[-1] if requested else None
        # As in SQL: the latest read, applied or held back.
        reads = [
            fetch["record"]
            for fetch in self.fetches
            if fetch["board_id"] == row["board_id"]
            and (
                fetch["record"].outcome in READ_OUTCOMES
                or fetch["record"].error_kind is ErrorKind.UNCONFIRMED
            )
        ]
        last_read = sorted(reads, key=lambda record: record.fetched_at)[-1] if reads else None
        # As in SQL: a board with an open posting whose text was removed is read in full.
        removed = any(
            item["board_id"] == row["board_id"]
            and item["status"] == "open"
            and item["text_cleared_at"] is not None
            for item in self.postings.values()
        )
        return BoardState(
            board_id=row["board_id"],
            first_read=first_read,
            validator=None if removed else row["validator"],
            last_request_at=last.fetched_at if last else None,
            last_request_read=last is not None and last.outcome in READ_OUTCOMES,
            last_read_held=last_read is not None and last_read.error_kind is ErrorKind.UNCONFIRMED,
        )

    def load_postings(self, board_id: int) -> dict[str, StoredPosting]:
        return {
            posting_id: StoredPosting(
                posting_id,
                row["content_hash"],
                row["meta_hash"],
                is_open=row["status"] == "open",
                text_cleared=row["text_cleared_at"] is not None,
            )
            for posting_id, row in self.postings.items()
            if row["board_id"] == board_id
        }

    def record_fetch(
        self,
        run_id: int,
        board_id: int,
        record: BoardRecord,
        plan: SyncPlan | None = None,
        validator: Validator | None = None,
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
                    "text_cleared_at": None,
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
                        text_cleared_at=None,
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
                    row["validator"] = validator
                    row["stored_by"] = record.board.stored_by
        # As in SQL: its postings are up to date again, or it has none open.
        none_open = not any(
            row["board_id"] == board_id and row["status"] == "open"
            for row in self.postings.values()
        )
        if plan is not None or (record.outcome is Outcome.UNSUPPORTED and none_open):
            for row in self.boards.values():
                if row["board_id"] == board_id:
                    row.update(listed=True, unlisted_at=None)
        self.fetches.append({"run_id": run_id, "board_id": board_id, "record": record})

    def finish_run(
        self, run_id: int, *, finished_at: datetime, status: str, requests_sent: int
    ) -> None:
        self.runs[run_id].update(
            finished_at=finished_at, status=status, requests_sent=requests_sent
        )
        self.mark_unlisted(run_id)

    def mark_unlisted(self, run_id: int) -> None:
        recorded = {fetch["board_id"] for fetch in self.fetches if fetch["run_id"] == run_id}
        run = self.runs[run_id]
        if len(recorded) == run["boards_listed"] + run["boards_revealed"]:
            # As in SQL: a run that recorded its whole list marks what left it,
            # once, with the run's start.
            for row in self.boards.values():
                if row["board_id"] not in recorded and row["listed"]:
                    row.update(listed=False, unlisted_at=self.runs[run_id]["started_at"])

    def _event(
        self, posting_id: str, run_id: int, kind: str, at: datetime, detail: dict[str, Any]
    ) -> None:
        self.events.append(
            {
                # As in SQL: numbered in the order they are stored.
                "event_id": len(self.events) + 1,
                "posting_id": posting_id,
                "run_id": run_id,
                "event_type": kind,
                "at": at,
                "detail": detail,
            }
        )

    def events_of(self, posting_id: str) -> list[str]:
        return [event["event_type"] for event in self.events if event["posting_id"] == posting_id]

    def listed_open_ids(self) -> set[str]:
        """Open postings on boards the list still holds, as the open_postings view."""
        listed = {row["board_id"] for row in self.boards.values() if row["listed"]}
        return {
            posting_id
            for posting_id, row in self.postings.items()
            if row["status"] == "open" and row["board_id"] in listed
        }

    def open_ids(self) -> set[str]:
        return {posting_id for posting_id, row in self.postings.items() if row["status"] == "open"}

    # --- decisions, with the same rules as the PostgreSQL store ------------------

    def ensure_matcher_version(self, version: MatcherVersion, at: datetime) -> None:
        self.matcher_versions.setdefault(version.id, {"version": version, "first_used_at": at})

    def current_decisions(self) -> dict[str, dict[str, Any]]:
        """Each posting's latest decision row, as the current_decisions view."""
        latest: dict[str, dict[str, Any]] = {}
        for row in self.decisions:
            latest[row["posting_id"]] = row
        return latest

    def decisions_of(self, posting_id: str) -> list[dict[str, Any]]:
        return [row for row in self.decisions if row["posting_id"] == posting_id]

    def _judges_alike(self, version_id: str, other_id: str) -> bool:
        """Whether two stored versions differ in nothing but their ID and the profile."""
        one, other = (
            dataclasses.replace(
                self.matcher_versions[each]["version"], id="", profile_fingerprint=""
            )
            for each in (version_id, other_id)
        )
        return one == other

    def decision_candidates(self, run_id: int, matcher_version: str) -> list[Candidate]:
        edits = ("changed", "reopened")
        current = self.current_decisions()
        found: list[tuple[int, bool, bool, float, str, Candidate]] = []
        on_public_list = {job.posting_id for job, _ in self._newest_list()}
        origins = {row["board_id"]: row["origin"] for row in self.boards.values()}
        for posting_id in self.listed_open_ids():
            row = self.postings[posting_id]
            events = [event for event in self.events if event["posting_id"] == posting_id]
            last_edit = max(
                (event["event_id"] for event in events if event["event_type"] in edits),
                default=None,
            )
            this_run = any(
                event["run_id"] == run_id
                and (
                    event["event_type"] in edits
                    or (event["event_type"] == "first_seen" and not event["detail"].get("backlog"))
                )
                for event in events
            )
            backlog = any(
                event["event_type"] == "first_seen" and event["detail"].get("backlog")
                for event in events
            )
            decision = current.get(posting_id)
            alike = decision is not None and self._judges_alike(
                decision["matcher_version"], matcher_version
            )
            same_content = decision is not None and (
                last_edit is None or last_edit <= decision["seen_event_id"]
            )
            if (
                decision is not None
                and alike
                and decision["outcome"] != "not_decided"
                and same_content
            ):
                continue
            if this_run:
                priority = 1
            elif (
                decision is not None
                and decision["cause"] in RETRIED_LAST
                and alike
                and same_content
            ):
                priority = 3
            elif not backlog and (decision is None or decision["outcome"] == "not_decided"):
                priority = 1
            else:
                priority = 2
            if row["text_cleared_at"] is not None:
                # As in SQL: an emptied description never reaches a decision.
                raise RemovedTextError
            posting: Posting = row["posting"]
            recency = row["first_seen_at"]
            if backlog and posting.vendor_date is not None:
                recency = min(recency, posting.vendor_date)
            candidate = Candidate(
                posting_id=posting_id,
                text=posting_text(posting),
                content_hash=row["content_hash"],
                seen_event_id=max(event["event_id"] for event in events),
                priority=priority,
                current=(
                    CurrentDecision(
                        decision["outcome"],
                        decision["cause"],
                        alike,
                        decision["content_hash"],
                        decision["seen_event_id"],
                    )
                    if decision is not None
                    else None
                ),
            )
            revealed = origins[row["board_id"]] == "public_list"
            not_named = posting_id not in on_public_list
            found.append(
                (priority, not_named, revealed, -recency.timestamp(), posting_id, candidate)
            )
        found.sort(key=lambda item: item[:5])
        return [item[5] for item in found]

    def spending(self, *, since: datetime, month_start: datetime) -> SpendTotals:
        def counted(call: dict[str, Any]) -> Decimal:
            return call["reserved_usd"] if call["cost_usd"] is None else call["cost_usd"]

        window = [call for call in self.api_calls.values() if call["started_at"] > since]
        return SpendTotals(
            window_all=sum((counted(call) for call in window), Decimal(0)),
            window_matching=sum(
                (counted(call) for call in window if call["purpose"] == "matching"), Decimal(0)
            ),
            window_calls=len(window),
            month_all=sum(
                (
                    counted(call)
                    for call in self.api_calls.values()
                    if call["started_at"] >= month_start
                ),
                Decimal(0),
            ),
        )

    def start_api_call(
        self,
        run_id: int,
        *,
        purpose: str,
        model: str,
        started_at: datetime,
        reserved_usd: Decimal,
    ) -> int:
        if reserved_usd < 0:
            raise ValueError("a reserve cannot be negative")
        api_call_id = len(self.api_calls) + 1
        self.api_calls[api_call_id] = {
            "run_id": run_id,
            "purpose": purpose,
            "model": model,
            "started_at": started_at,
            "reserved_usd": reserved_usd,
            "finished_at": None,
            "cost_usd": None,
        }
        return api_call_id

    def finish_api_call(
        self,
        api_call_id: int,
        *,
        finished_at: datetime,
        cost_usd: Decimal,
        usage: Usage | None,
        stop_reason: str | None,
        refusal_category: str | None,
        error_kind: str | None,
        http_status: int | None,
        request_id: str | None,
        decision: DecisionRow | None,
        matcher_version: str,
        run_id: int,
    ) -> None:
        call = self.api_calls[api_call_id]
        if call["finished_at"] is not None:
            raise ValueError("an API call was finished that is not open")
        if cost_usd < 0 or (error_kind is not None and stop_reason is not None):
            raise ValueError("this API call breaks a check of the api_calls table")
        if decision is not None:
            self._check_decision(decision, matcher_version)
        call.update(
            finished_at=finished_at,
            cost_usd=cost_usd,
            usage=usage,
            stop_reason=stop_reason,
            refusal_category=refusal_category,
            error_kind=error_kind,
            http_status=http_status,
            request_id=request_id,
        )
        if decision is not None:
            self._store_decision(run_id, finished_at, matcher_version, decision)

    def record_decisions(
        self, run_id: int, decided_at: datetime, matcher_version: str, rows: Sequence[DecisionRow]
    ) -> None:
        # As in SQL, a batch is stored whole or not at all.
        for row in rows:
            self._check_decision(row, matcher_version)
        for row in rows:
            self._store_decision(run_id, decided_at, matcher_version, row)

    def open_outcomes(self) -> OpenOutcomes:
        current = self.current_decisions()
        open_ids = self.listed_open_ids()
        waiting: dict[str, int] = {}
        for posting_id in open_ids:
            row = current.get(posting_id)
            if row is not None and row["outcome"] == "not_decided":
                waiting[row["cause"]] = waiting.get(row["cause"], 0) + 1
        return OpenOutcomes(
            open_total=len(open_ids),
            open_with_outcome=sum(posting_id in current for posting_id in open_ids),
            waiting=waiting,
        )

    # --- prep packets, with the same rules as the PostgreSQL store ----------------

    def mark(self, posting_id: str, status: str) -> int:
        """What the owner's tool does: add a status row."""
        self.owner_statuses.append((len(self.owner_statuses) + 1, posting_id, status))
        return len(self.owner_statuses)

    def add_source(self, posting_id: str, url: str) -> None:
        self.owner_sources.append((len(self.owner_sources) + 1, posting_id, url))

    def prep_requests(self) -> list[PrepRequest]:
        shortlists: dict[str, int] = {}
        for status_id, posting_id, status in self.owner_statuses:
            if status == "shortlisted":
                shortlists[posting_id] = status_id
            elif status in ENDS_PREP:
                shortlists.pop(posting_id, None)
        companies = {row["board_id"]: row["company_name"] for row in self.boards.values()}
        found = []
        for posting_id, shortlist_id in sorted(shortlists.items(), key=lambda item: item[1]):
            row = self.postings[posting_id]
            posting: Posting = row["posting"]
            found.append(
                PrepRequest(
                    posting_id=posting_id,
                    shortlist_id=shortlist_id,
                    content_hash=row["content_hash"],
                    company=companies[row["board_id"]],
                    url=posting.url,
                    text=posting_text(posting),
                    seen_at=row["last_seen_at"],
                    text_removed=row["text_cleared_at"] is not None,
                    owner_urls=tuple(url for _, of, url in self.owner_sources if of == posting_id),
                    finished=frozenset(
                        (packet.shortlist_id, packet.content_hash, packet.sources_key)
                        for _, packet in self.packets
                        if packet.posting_id == posting_id
                    ),
                )
            )
        return found

    def record_packet(self, run_id: int, packet: PacketRow) -> int:
        self.packets.append((run_id, packet))
        return len(self.packets)

    # --- applications, with the same rules as the PostgreSQL store ----------------

    def ask(self, posting_id: str, questions: Sequence[str] | None = None) -> int:
        """What the owner's draft command does: add a request."""
        row = (len(self.asked) + 1, posting_id, None if questions is None else tuple(questions))
        self.asked.append(row)
        return row[0]

    def application_requests(self) -> list[ApplicationRequest]:
        status = {posting_id: status for _, posting_id, status in self.owner_statuses}
        latest = {posting_id: row for row in self.asked for posting_id in [row[1]]}
        boards = {row["board_id"]: key for key, row in self.boards.items()}
        finished = {row.request_id for _, row in self.applications}
        found = []
        for request_id, posting_id, questions in sorted(latest.values()):
            if status.get(posting_id) not in DRAFTABLE:
                continue
            row = self.postings[posting_id]
            posting: Posting = row["posting"]
            ats, _, token = boards[row["board_id"]]
            found.append(
                ApplicationRequest(
                    request_id=request_id,
                    posting_id=posting_id,
                    content_hash=row["content_hash"],
                    ats=ats,
                    token=token,
                    external_id=posting.external_id,
                    is_open=row["status"] == "open",
                    text=posting_text(posting),
                    pasted=questions,
                    is_finished=request_id in finished,
                )
            )
        return found

    def record_application(self, run_id: int, application: ApplicationRow) -> int:
        self.applications.append((run_id, application))
        return len(self.applications)

    # --- ratings, with the same rules as the PostgreSQL store ---------------------

    def profile_fingerprints(self) -> set[str]:
        return {each["version"].profile_fingerprint for each in self.matcher_versions.values()}

    def rating_requests(self, rater_versions: Collection[str]) -> list[RatingRequest]:
        status = {posting_id: status for _, posting_id, status in self.owner_statuses}
        companies = {row["board_id"]: row["company_name"] for row in self.boards.values()}
        latest = {row.posting_id: row for _, row in self.ratings}
        answered = {
            (row.posting_id, row.content_hash)
            for row in latest.values()
            if row.rater_version in rater_versions
        }
        current = self.current_decisions()
        found = []
        for posting_id in self.listed_open_ids():
            row = self.postings[posting_id]
            posting: Posting = row["posting"]
            if (
                current.get(posting_id, {}).get("outcome") != "match"
                or status.get(posting_id, "cleared") not in UNDECIDED_STAGES
                or (posting_id, row["content_hash"]) in answered
            ):
                continue
            posted = row["first_seen_at"]
            if posting.vendor_date is not None:
                posted = min(posted, posting.vendor_date)
            found.append(
                RatingRequest(
                    posting_id=posting_id,
                    content_hash=row["content_hash"],
                    company=companies[row["board_id"]],
                    posted_at=posted,
                    text=posting_text(posting),
                )
            )
        return sorted(found, key=lambda each: (-each.posted_at.timestamp(), each.posting_id))

    def record_rating(self, run_id: int, rating: RatingRow) -> int:
        self.ratings.append((run_id, rating))
        return len(self.ratings)

    # --- the public list and its rough scores, with the same rules as the PostgreSQL store

    def keep_list(self, run_id: int, jobs: Sequence[ListJob], at: datetime) -> None:
        """What reading the public list does: store the jobs it names."""
        for job in jobs:
            _, _, first = self.listed.get(job.entry_id, (None, None, at))
            self.listed[job.entry_id] = (job, run_id, first)

    def track(self, entry_id: str, status: str, posting_id: str | None = None) -> None:
        """What the site does: store the stage of a listed job as one of the owner's own."""
        self.tracked[entry_id] = (status, posting_id)

    def _newest_list(self) -> list[tuple[ListJob, datetime]]:
        newest = max((run_id for _, run_id, _ in self.listed.values()), default=None)
        return [(job, first) for job, run_id, first in self.listed.values() if run_id == newest]

    def rough_requests(self, rater_versions: Collection[str]) -> list[RoughJob]:
        status = {posting_id: status for _, posting_id, status in self.owner_statuses}
        latest = {(row.company_name, row.title): row.rater_version for _, row in self.roughs}
        current = self.current_decisions()
        found: dict[tuple[str, str], tuple[int, datetime]] = {}
        for job, first in self._newest_list():
            stage, tracked_as = self.tracked.get(job.entry_id, ("cleared", None))
            posting_id = job.posting_id or tracked_as
            stages = [stage]
            if posting_id is not None:
                outcome = current.get(posting_id, {}).get("outcome", "not_decided")
                row = self.postings[posting_id]
                read = any(
                    b["board_id"] == row["board_id"] and b["listed"] for b in self.boards.values()
                )
                waits = outcome == "not_decided" or (outcome == "match" and not read)
                if row["status"] != "open" or not waits:
                    continue
                stages.append(status.get(posting_id, "cleared"))
            key = (job.company, job.title)
            if not set(stages) <= set(UNDECIDED_STAGES) or latest.get(key) in rater_versions:
                continue
            section, posted = SECTIONS.index(job.kind), job.posted_at or first
            if key in found:
                section, posted = min(section, found[key][0]), max(posted, found[key][1])
            found[key] = (section, posted)
        ordered = sorted(
            (section >= len(MAIN_SECTIONS), -posted.timestamp(), *key, SECTIONS[section])
            for key, (section, posted) in found.items()
        )
        return [RoughJob(company, title, section) for _, _, company, title, section in ordered]

    def record_roughs(self, run_id: int, rows: Sequence[RoughRow]) -> None:
        self.roughs += [(run_id, row) for row in rows]

    # --- text retention, with the same rules as the PostgreSQL store -------------

    def database_now(self) -> datetime:
        return self.now

    def take_run_lock(self) -> None:
        if self.run_lock_held:
            raise RunInProgress("another run is writing to this database")
        self.run_lock_held = True

    def release_run_lock(self) -> None:
        if not self.run_lock_held:
            raise RunLockError("the run lock was lost while text was being removed")
        self.run_lock_held = False

    def _since(self, row: dict[str, Any]) -> datetime | None:
        """When a posting stopped being listed, as the SQL's _SINCE; None while listed."""
        if row["status"] == "closed":
            return row["closed_at"]
        board = next(item for item in self.boards.values() if item["board_id"] == row["board_id"])
        return None if board["listed"] else board["unlisted_at"]

    def _text_kept(self) -> list[tuple[datetime, str, dict[str, Any]]]:
        """Postings no longer listed that still have their text, oldest first."""
        kept = []
        for posting_id, row in self.postings.items():
            since = self._since(row)
            if row["text_cleared_at"] is None and since is not None:
                kept.append((since, posting_id, row))
        return sorted(kept, key=lambda item: item[:2])

    def text_counts(self, cutoff: datetime) -> TextCounts:
        kept = self._text_kept()
        free = [
            (since, row) for since, posting_id, row in kept if posting_id not in self.text_holds
        ]
        past = [row for since, row in free if since <= cutoff]
        within = [since for since, row in free if since > cutoff]
        return TextCounts(
            eligible=len(past),
            eligible_bytes=sum(len(row["posting"].description_text.encode()) for row in past),
            held=len(kept) - len(free),
            within_window=len(within),
            next_since=min(within, default=None),
            removed_in_all=sum(
                row["text_cleared_at"] is not None for row in self.postings.values()
            ),
        )

    def remove_texts(self, *, cutoff: datetime, at: datetime, limit: int) -> RemovedTexts:
        picked = [
            row
            for since, posting_id, row in self._text_kept()
            if since <= cutoff and posting_id not in self.text_holds
        ][:limit]
        removed_bytes = 0
        boards: set[int] = set()
        for row in picked:
            removed_bytes += len(row["posting"].description_text.encode())
            row.update(
                posting=dataclasses.replace(row["posting"], description_text=""),
                text_cleared_at=at,
            )
            if row["status"] == "open":
                boards.add(row["board_id"])
        forgotten = 0
        for board in self.boards.values():
            if board["board_id"] in boards and board["validator"] is not None:
                board["validator"] = None
                forgotten += 1
        return RemovedTexts(len(picked), removed_bytes, forgotten)

    def vacuum_postings(self) -> None:
        self.vacuums += 1

    def storage_sizes(self) -> StorageSizes:
        return self.sizes

    def _check_decision(self, row: DecisionRow, matcher_version: str) -> None:
        """The checks and references of the decisions table."""
        not_decided = row.outcome == "not_decided"
        problems = [
            row.posting_id not in self.postings,
            matcher_version not in self.matcher_versions,
            row.api_call_id is not None and row.api_call_id not in self.api_calls,
            row.outcome not in ("match", "no_match", "not_decided"),
            not_decided != (row.cause is not None),
            not_decided != (row.decided_by is None),
            not_decided != (row.reason is None),
            not_decided != (row.reason_category is None),
            (row.decided_by == "rule") != (row.rule_name is not None),
            row.decided_by == "model" and row.api_call_id is None,
            row.cause is not None and row.cause not in NOT_DECIDED_CAUSES,
            row.decided_by not in (None, "rule", "model"),
            row.rule_name is not None and row.rule_name not in {name.value for name in RuleName},
            row.reason_category is not None and row.reason_category not in REASON_CATEGORIES,
            row.reason is not None
            and (len(row.reason) >= 200 or "\n" in row.reason or "\r" in row.reason),
        ]
        if any(problems):
            raise ValueError("this decision breaks a check of the decisions table")

    def _store_decision(
        self, run_id: int, decided_at: datetime, matcher_version: str, row: DecisionRow
    ) -> None:
        self.decisions.append(
            {
                "decision_id": len(self.decisions) + 1,
                "posting_id": row.posting_id,
                "run_id": run_id,
                "decided_at": decided_at,
                "content_hash": row.content_hash,
                "seen_event_id": row.seen_event_id,
                "matcher_version": matcher_version,
                "outcome": row.outcome,
                "decided_by": row.decided_by,
                "rule_name": row.rule_name,
                "reason_category": row.reason_category,
                "reason": row.reason,
                "cause": row.cause,
                "tags": list(row.tags),
                "api_call_id": row.api_call_id,
            }
        )


def not_found() -> FetchError:
    from job_ledger.models import ErrorKind

    return FetchError(ErrorKind.NOT_FOUND, "no board exists at this address", 404)


# The usage of the first call in SPEC.md 6.5's worked example.
EXAMPLE_USAGE = Usage(input_tokens=1_800, cache_write_5m=3_000, output_tokens=600)


def model_reply(
    outcome: str = "match",
    reason_category: str | None = None,
    reason: str = "The title names a summer 2027 internship in Springfield.",
    tags: Sequence[str] = (),
    *,
    usage: Usage = EXAMPLE_USAGE,
    stop_reason: str | None = "end_turn",
    text: str | None = None,
    request_id: str | None = "req_test",
    refusal_category: str | None = None,
) -> ModelReply:
    """A reply as the API would send it. ``text`` replaces the JSON answer when given."""
    if text is None and stop_reason != "refusal":
        category = reason_category or ("fits" if outcome == "match" else "role_type")
        answer = {"outcome": outcome, "reason_category": category, "reason": reason}
        text = json.dumps({**answer, "tags": list(tags)})
    return ModelReply(
        stop_reason=stop_reason,
        text=text,
        usage=usage,
        request_id=request_id,
        refusal_category=refusal_category,
    )


class FakeClaude:
    """Stands in for the Claude API: answers from a script and records every call.

    ``replies`` are given out in order, one per ``create``; an exception in
    the list (an ``ApiFailure``, say) is raised instead. ``counts`` is the
    token count of every request, or a list given out in order the same way.
    A call with nothing left to give fails the test.
    """

    def __init__(
        self,
        replies: Sequence[ModelReply | BaseException] = (),
        *,
        counts: int | Sequence[int | BaseException] = 5_000,
    ) -> None:
        self.replies = list(replies)
        self.counts: int | list[int | BaseException] = (
            counts if isinstance(counts, int) else list(counts)
        )
        # Every call in order: ("count_tokens" or "create", the request).
        self.calls: list[tuple[str, ModelRequest]] = []

    @property
    def count_calls(self) -> list[ModelRequest]:
        return [request for kind, request in self.calls if kind == "count_tokens"]

    @property
    def create_calls(self) -> list[ModelRequest]:
        return [request for kind, request in self.calls if kind == "create"]

    def count_tokens(self, request: ModelRequest) -> int:
        self.calls.append(("count_tokens", request))
        if isinstance(self.counts, int):
            return self.counts
        if not self.counts:
            raise AssertionError("FakeClaude has no token count left to give")
        answer = self.counts.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def create(self, request: ModelRequest) -> ModelReply:
        self.calls.append(("create", request))
        if not self.replies:
            raise AssertionError("FakeClaude has no reply left to give")
        answer = self.replies.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer
