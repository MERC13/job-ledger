"""Making prep packets for the postings the owner shortlisted, within the spending limits.

This runs inside a discovery run, before its decisions and before its run
lock is released (``discover --decide --prep``), so every Claude call holds
the lock and counts against the same 31-day window (SPEC.md A48).

A packet answers one request: the posting's latest shortlist, its content now
and the addresses the owner added (A93). It is finished in one go: its
sources are fetched, claims are extracted with citations, code looks for each
quote in the stored copy, a fresh request checks each claim, and suggestions
are drawn from the profile and the posting. Only a finished packet is stored,
in one transaction. A packet that meets a limit, or an API that does not
answer, waits: nothing of it is stored but its calls, the run's report counts
it by cause, and it goes first in the next run (A22).

Log lines hold counts only: never a title, a posting ID, an address, a claim,
a quote, the profile or an API message.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from job_ledger.claude import causes, replies
from job_ledger.claude.budget import (
    WINDOW,
    Ledger,
    Limits,
    SpendTotals,
    month_start,
    prep_run_cap_from_env,
)
from job_ledger.claude.causes import CAP_REACHED
from job_ledger.claude.messages import Citation, ClaudeTransport
from job_ledger.claude.metered import (
    WAITING_CAUSES,
    CallSpending,
    CallStore,
    MeteredRun,
    TooLong,
    Waits,
)
from job_ledger.claude.pricing import lower_bound_usd, reserve_usd
from job_ledger.matching.rules import PostingText
from job_ledger.matching.settings import MatchSettings
from job_ledger.prep import packet as asks
from job_ledger.prep.sources import MAX_SOURCE_URL_CHARS, MAX_SOURCES, FetchedPage, SourceFailure
from job_ledger.text import squash

log = logging.getLogger(__name__)

PURPOSE = "prep"
# No packet is started after this long. The job has 60 minutes, and decisions
# after prep may take 20.
TIME_LIMIT = timedelta(minutes=8)

# Why a finished packet has no claims at all. Each is final for its request.
NO_SOURCES = "no_sources"
SOURCES_TOO_LONG = "sources_too_long"
NOT_MADE_CAUSES = (
    NO_SOURCES,
    CAP_REACHED,
    SOURCES_TOO_LONG,
    causes.MODEL_REFUSED,
    causes.OUTPUT_CUT_OFF,
    causes.OUTPUT_INVALID,
)
# Why a line of the extraction's answer is not shown.
NO_CITATION = "no_citation"
QUOTE_NOT_FOUND = "quote_not_found"
NOT_SUPPORTED = "not_supported"
NOT_CHECKABLE = "not_checkable"
NOT_CHECKED = "not_checked"
OVER_LIMIT = "over_limit"
DROP_REASONS = (
    NO_CITATION,
    QUOTE_NOT_FOUND,
    NOT_SUPPORTED,
    NOT_CHECKABLE,
    NOT_CHECKED,
    OVER_LIMIT,
)

# A request a packet answers: the shortlist's row, the content and the addresses.
type RequestKey = tuple[int, str, str]


@dataclass(frozen=True)
class PrepRequest:
    """A posting the owner shortlisted, and what is stored for it."""

    posting_id: str
    # The latest owner_status row that shortlisted it.
    shortlist_id: int
    content_hash: str
    company: str = field(repr=False)
    url: str | None = field(repr=False)
    text: PostingText = field(repr=False)
    # When the posting's text was last confirmed by a read of its board.
    seen_at: datetime
    # Whether its description was removed by the text retention (A62).
    text_removed: bool = False
    # The owner's addresses, in the order they were added.
    owner_urls: tuple[str, ...] = field(default=(), repr=False)
    # The requests that stored packets of this posting already answer.
    finished: frozenset[RequestKey] = frozenset()

    @property
    def used_urls(self) -> tuple[str, ...]:
        return self.owner_urls[:MAX_SOURCES]

    @property
    def key(self) -> RequestKey:
        return (self.shortlist_id, self.content_hash, asks.sources_key(self.used_urls))

    @property
    def is_finished(self) -> bool:
        return self.key in self.finished


@dataclass(frozen=True)
class SourceRow:
    """One row of ``job_ledger.sources``."""

    position: int
    kind: str
    url: str | None = field(repr=False)
    title: str | None = field(repr=False)
    fetched_at: datetime
    outcome: str
    error_kind: str | None = None
    error_detail: str | None = None
    http_status: int | None = None
    redirect_to: str | None = field(default=None, repr=False)
    text: str | None = field(default=None, repr=False)
    sha256: str | None = None
    truncated: bool = False


@dataclass(frozen=True)
class ClaimRow:
    """One row of ``job_ledger.claims``."""

    position: int
    text: str = field(repr=False)
    quotes: tuple[Mapping[str, Any], ...] = field(repr=False)
    status: str
    verdict: str | None = None
    verdict_note: str | None = field(default=None, repr=False)
    drop_reason: str | None = None
    not_checked_cause: str | None = None
    api_call_id: int | None = None


@dataclass(frozen=True)
class PacketRow:
    """A finished packet: one row of ``job_ledger.prep_packets`` with its sources and claims."""

    posting_id: str
    shortlist_id: int
    content_hash: str
    sources_key: str
    prep_version: str
    model: str
    made_at: datetime
    not_made_cause: str | None = None
    calls: int = 0
    cost: Decimal = Decimal(0)
    suggestions: tuple[str, ...] | None = field(default=None, repr=False)
    suggestions_cause: str | None = None
    sources: tuple[SourceRow, ...] = ()
    claims: tuple[ClaimRow, ...] = ()

    @property
    def status(self) -> str:
        return "made" if self.not_made_cause is None else "not_made"


@dataclass(frozen=True)
class PrepSettings:
    """What prep needs from the environment. The secrets are left out of the repr."""

    model: str
    limits: Limits
    profile_text: str = field(repr=False)
    api_key: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class PrepSummary:
    """The prep packets of one run, as counts."""

    skipped_because: str | None = None
    # Shortlisted postings, and those whose packet is stored already.
    requests: int = 0
    already_made: int = 0
    made: int = 0
    not_made: Mapping[str, int] = field(default_factory=dict)
    waiting: Mapping[str, int] = field(default_factory=dict)
    # Over the packets stored in this run.
    sources: Mapping[str, int] = field(default_factory=dict)
    lines: int = 0
    quotes_passed: int = 0
    quotes_failed: int = 0
    verdicts: Mapping[str, int] = field(default_factory=dict)
    claims: Mapping[str, int] = field(default_factory=dict)
    dropped: Mapping[str, int] = field(default_factory=dict)
    spending: CallSpending | None = None
    api_refused: bool = False
    request_rejected: bool = False

    @classmethod
    def skipped(cls, reason: str) -> PrepSummary:
        return cls(skipped_because=reason)

    @property
    def computed(self) -> bool:
        return self.skipped_because is None


class PrepStore(CallStore, Protocol):
    """What prep needs from storage."""

    def prep_requests(self) -> Sequence[PrepRequest]:
        """Postings shortlisted and not dismissed or unmarked since, the oldest shortlist first."""
        ...

    def record_packet(self, run_id: int, packet: PacketRow) -> int:
        """Store a finished packet with its sources and claims, in one transaction."""
        ...


class PageSource(Protocol):
    """Reads the owner's addresses (``sources.PageReader``)."""

    def read(self, url: str) -> FetchedPage | SourceFailure: ...

    def close(self) -> None: ...


def prep_settings(match: MatchSettings, environ: Mapping[str, str]) -> PrepSettings:
    """Prep's settings: matching's model, budget, key and profile, with prep's own run cap."""
    budget = match.limits.budget
    return PrepSettings(
        model=match.model,
        limits=Limits(prep_run_cap_from_env(environ), budget, share=budget, share_clamped=False),
        profile_text=match.profile_text,
        api_key=match.api_key,
    )


def run_prep(
    *,
    store: PrepStore,
    run_id: int,
    settings: PrepSettings,
    transport_factory: Callable[[str], ClaudeTransport],
    reader_factory: Callable[[Sequence[str]], PageSource],
    now: Callable[[], datetime],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> PrepSummary:
    """Make every packet that is asked for and fits. Nothing is fetched or sent without one."""
    started = now()
    before = store.spending(since=started - WINDOW, month_start=month_start(started))
    requests = store.prep_requests()
    run = _Run(
        purpose=PURPOSE,
        store=store,
        run_id=run_id,
        settings=settings,
        ledger=Ledger(settings.limits, before.window_all, before.window_matching, matching=False),
        transport_factory=transport_factory,
        reader_factory=reader_factory,
        urls=[url for request in requests if not request.is_finished for url in request.used_urls],
        now=now,
        clock=clock,
        sleep=sleep,
    )
    try:
        for request in requests:
            run.make(request)
    finally:
        run.close()
    summary = run.summary(before)
    log.info(
        "prep: %d requests, %d already answered, %d packets made, %d not made, %d waiting; "
        "%d Claude calls",
        summary.requests,
        summary.already_made,
        summary.made,
        sum(summary.not_made.values()),
        sum(summary.waiting.values()),
        run.calls,
    )
    return summary


class _Run(MeteredRun):
    """The state of one run's packets."""

    store: PrepStore
    settings: PrepSettings

    def __init__(
        self,
        *,
        reader_factory: Callable[[Sequence[str]], PageSource],
        urls: Sequence[str],
        **calls: Any,
    ) -> None:
        super().__init__(**calls)
        self.reader_factory = reader_factory
        self.reader: PageSource | None = None
        self.urls = urls
        self.version = asks.prep_version(self.settings.model)
        # No packet can cost less than this.
        self.lower = lower_bound_usd(self.settings.model, asks.EXTRACT_MAX_TOKENS)
        self.check_bound = reserve_usd(
            self.settings.model, asks.CHECK_INPUT_BOUND, asks.CHECK_MAX_TOKENS
        )
        self.requests = 0
        self.already_made = 0
        self.stored: list[PacketRow] = []
        self.waiting: Counter[str] = Counter()

    # --- one packet ------------------------------------------------------------

    def make(self, request: PrepRequest) -> None:
        self.requests += 1
        if request.is_finished:
            self.already_made += 1
            return
        try:
            packet = self._packet(request)
        except Waits as waits:
            self.waiting[waits.cause] += 1
            return
        self.store.record_packet(self.run_id, packet)
        self.stored.append(packet)

    def _packet(self, request: PrepRequest) -> PacketRow:
        self._check_can_start(self.lower, TIME_LIMIT.total_seconds())

        calls, spent = self.calls, self.ledger.run_spent
        shortlist_id, content_hash, sources_key = request.key
        sources = self._sources(request)
        packet = PacketRow(
            posting_id=request.posting_id,
            shortlist_id=shortlist_id,
            content_hash=content_hash,
            sources_key=sources_key,
            prep_version=self.version,
            model=self.settings.model,
            made_at=self.now(),
            sources=sources,
        )

        def finished(**changes: Any) -> PacketRow:
            return replace(
                packet,
                made_at=self.now(),
                calls=self.calls - calls,
                cost=self.ledger.run_spent - spent,
                **changes,
            )

        # A document's place in the request is its source's place among those fetched.
        fetched = [source for source in sources if source.text is not None]
        if not fetched:
            return finished(not_made_cause=NO_SOURCES)
        extraction = asks.extract_request(
            self.settings.model,
            [
                asks.Document(source.title or "Untitled page", source.url, source.fetched_at, text)
                for source in fetched
                if (text := source.text) is not None
            ],
        )
        suggesting = (
            asks.suggest_request(self.settings.model, self.settings.profile_text, request.text)
            if squash(request.text.description or "")
            else None
        )
        try:
            extract_reserve = self._reserve(extraction, cites=True)
        except TooLong:
            return finished(not_made_cause=SOURCES_TOO_LONG)
        suggest_reserve = Decimal(0) if suggesting is None else self._reserve(suggesting)
        # The most the whole packet can cost, so one that starts can finish.
        whole = extract_reserve + asks.MAX_CLAIMS * self.check_bound + suggest_reserve
        if whole > self.settings.limits.run_cap:
            # This packet alone could cost more than a run may spend.
            return finished(not_made_cause=CAP_REACHED)
        self._check_limits(whole)

        try:
            reply, _ = self._call(extraction, extract_reserve, cites=True)
        except TooLong:
            return finished(not_made_cause=SOURCES_TOO_LONG)
        cause = replies.answer_cause(reply)
        if cause is not None:
            self.answers[cause] += 1
            return finished(not_made_cause=cause)
        claims = self._claims(asks.answer_lines(reply.pieces), fetched)
        suggestions, suggestions_cause = None, None
        if suggesting is not None:
            reply, _ = self._call(suggesting, suggest_reserve)
            answer = asks.read_suggestions(reply)
            if isinstance(answer, str):
                self.answers[answer] += 1
                suggestions_cause = answer
            else:
                suggestions = answer
        return finished(claims=claims, suggestions=suggestions, suggestions_cause=suggestions_cause)

    def _sources(self, request: PrepRequest) -> tuple[SourceRow, ...]:
        """The posting's stored text and the owner's addresses, each fetched or not."""
        rows = [_posting_source(request, self.now())]
        for url in request.used_urls:
            if self.reader is None:
                self.reader = self.reader_factory(self.urls)
            rows.append(_page_source(len(rows), self.reader.read(url)))
        return tuple(rows)

    def _claims(
        self, lines: Sequence[asks.Line], fetched: Sequence[SourceRow]
    ) -> tuple[ClaimRow, ...]:
        """Check each line's citations in code, then each claim that passes with a fresh request."""
        squashed = [squash(source.text or "") for source in fetched]
        rows = []
        cited = 0
        for position, line in enumerate(lines):
            if not line.citations:
                rows.append(_dropped(position, line, (), NO_CITATION))
                continue
            cited += 1
            quotes = tuple(_quote(citation, fetched, squashed) for citation in line.citations)
            if cited > asks.MAX_CLAIMS:
                rows.append(_dropped(position, line, quotes, OVER_LIMIT))
            elif not all(quote["found"] for quote in quotes):
                rows.append(_dropped(position, line, quotes, QUOTE_NOT_FOUND))
            else:
                rows.append(self._checked(position, line, quotes, fetched))
        return tuple(rows)

    def _checked(
        self,
        position: int,
        line: asks.Line,
        quotes: tuple[Mapping[str, Any], ...],
        fetched: Sequence[SourceRow],
    ) -> ClaimRow:
        """The second pass for one claim."""
        excerpts = []
        for citation in line.citations[: asks.MAX_CHECK_QUOTES]:
            source = fetched[citation.document_index]
            excerpts.append(
                asks.Excerpt(
                    title=source.title or "Untitled page",
                    fetched_on=f"{source.fetched_at:%Y-%m-%d}",
                    text=asks.excerpt_text(source.text or "", citation),
                )
            )
        request = asks.check_request(self.settings.model, line.text, excerpts)
        reply, api_call_id = self._call(request, self._reserve(request))
        answer = asks.read_check(reply)
        if isinstance(answer, str):
            self.answers[answer] += 1
            return ClaimRow(
                position=position,
                text=line.text,
                quotes=quotes,
                status="dropped",
                drop_reason=NOT_CHECKED,
                not_checked_cause=answer,
                api_call_id=api_call_id,
            )
        status, reason = {
            "supported": ("shown", None),
            "partly_supported": ("flagged", None),
            "not_supported": ("dropped", NOT_SUPPORTED),
            "not_checkable": ("dropped", NOT_CHECKABLE),
        }[answer.verdict]
        return ClaimRow(
            position=position,
            text=line.text,
            quotes=quotes,
            status=status,
            verdict=answer.verdict,
            verdict_note=answer.note,
            drop_reason=reason,
            api_call_id=api_call_id,
        )

    def close(self) -> None:
        self._close(self.reader)

    # --- the summary -------------------------------------------------------------

    def summary(self, before: SpendTotals) -> PrepSummary:
        sources = [source for packet in self.stored for source in packet.sources]
        claims = [claim for packet in self.stored for claim in packet.claims]
        outcomes = Counter(source.outcome for source in sources)
        statuses = Counter(claim.status for claim in claims)
        reasons = Counter(claim.drop_reason for claim in claims)
        verdicts = Counter(claim.verdict for claim in claims)
        not_made = Counter(packet.not_made_cause for packet in self.stored)
        # Claims over the limit are cited but never compared or checked.
        compared = [claim for claim in claims if claim.drop_reason not in (NO_CITATION, OVER_LIMIT)]
        return PrepSummary(
            requests=self.requests,
            already_made=self.already_made,
            made=not_made[None],
            not_made={cause: not_made[cause] for cause in NOT_MADE_CAUSES},
            waiting={cause: self.waiting[cause] for cause in WAITING_CAUSES},
            sources={
                "attempted": len(sources),
                **{name: outcomes[name] for name in ("fetched", "blocked", "failed")},
            },
            lines=len(claims),
            quotes_passed=len(compared) - reasons[QUOTE_NOT_FOUND],
            quotes_failed=reasons[QUOTE_NOT_FOUND],
            verdicts={verdict: verdicts[verdict] for verdict in asks.VERDICTS},
            claims={status: statuses[status] for status in ("shown", "flagged", "dropped")},
            dropped={reason: reasons[reason] for reason in DROP_REASONS},
            spending=self.spending_receipt(before),
            api_refused=self.api_refused and self.settings.limits.budget > 0,
            request_rejected=self.request_rejected,
        )


def _posting_source(request: PrepRequest, at: datetime) -> SourceRow:
    """The posting's own text, as its board's last read left it."""
    title = asks.document_title(f"Job posting at {request.company}: {request.text.title}")
    text = (request.text.description or "").strip()
    base = SourceRow(
        position=0,
        kind="posting",
        # Job boards set no limit on a link's length; the packet's row does.
        url=request.url if len(request.url or "") <= MAX_SOURCE_URL_CHARS else None,
        title=title,
        fetched_at=request.seen_at if text else at,
        outcome="fetched",
    )
    if not text:
        return replace(
            base,
            outcome="failed",
            error_kind="no_text",
            error_detail=(
                "the posting's description was removed after it closed"
                if request.text_removed
                else "the posting has no description"
            ),
        )
    cut = text[: asks.MAX_SOURCE_CHARS]
    return replace(base, text=cut, sha256=asks.text_sha256(cut), truncated=len(cut) < len(text))


def _page_source(position: int, page: FetchedPage | SourceFailure) -> SourceRow:
    if isinstance(page, FetchedPage):
        return SourceRow(
            position=position,
            kind="owner",
            url=page.url,
            title=page.title,
            fetched_at=page.fetched_at,
            outcome="fetched",
            http_status=page.http_status,
            text=page.text,
            sha256=page.sha256,
            truncated=page.truncated,
        )
    return SourceRow(
        position=position,
        kind="owner",
        url=page.url,
        title=None,
        fetched_at=page.fetched_at,
        outcome=page.outcome,
        error_kind=page.error_kind,
        error_detail=page.detail,
        http_status=page.http_status,
        redirect_to=page.redirect_to,
    )


def _quote(
    citation: Citation, fetched: Sequence[SourceRow], squashed: Sequence[str]
) -> dict[str, Any]:
    """A citation as stored: its source's position, the passage and whether code found it."""
    known = 0 <= citation.document_index < len(fetched)
    return {
        "source": fetched[citation.document_index].position if known else None,
        "text": asks.storable(citation.cited_text),
        "start": citation.start,
        "end": citation.end,
        "found": known and asks.quote_found(citation.cited_text, squashed[citation.document_index]),
    }


def _dropped(
    position: int, line: asks.Line, quotes: tuple[Mapping[str, Any], ...], reason: str
) -> ClaimRow:
    return ClaimRow(
        position=position, text=line.text, quotes=quotes, status="dropped", drop_reason=reason
    )
