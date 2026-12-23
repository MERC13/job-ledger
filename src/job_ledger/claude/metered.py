"""Making a run's Claude calls for one purpose, within the spending limits (SPEC.md 6.5).

Prep (milestone 7), applying (milestone 8), rating and the rough scores share this:
every call is checked against the limits, its row is stored before the request and
completed after, and its cost is counted. A request the API does not answer
is made again after a pause; the third failure in a row ends the purpose's
calls for the run. Once stopped, all work left waits with the cause.

Log lines hold counts and causes only.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from job_ledger.claude import causes
from job_ledger.claude.budget import Ledger, Limits, SpendTotals
from job_ledger.claude.causes import (
    API_UNAVAILABLE,
    CAP_REACHED,
    CONSOLE_LIMIT_REACHED,
    FAILURE_CAUSES,
    MONTHLY_BUDGET_REACHED,
    NO_API_CREDIT,
    REFUSALS,
    RESERVE_EXCEEDED,
    TIME_LIMIT_REACHED,
    UNAVAILABLE_LIMIT,
)
from job_ledger.claude.messages import (
    ApiFailure,
    ApiFailureKind,
    ClaudeTransport,
    ModelReply,
    ModelRequest,
    Usage,
    check_api_key,
)
from job_ledger.claude.pricing import PRICES_CHECKED, cost_usd, reserve_usd

log = logging.getLogger(__name__)

# The pause before a call the API did not answer is made again, times the
# failures in a row. The third in a row ends the run's calls.
RETRY_SECONDS = 5.0
# Why work waits for a later run. None of it is stored.
WAITING_CAUSES = (
    CAP_REACHED,
    MONTHLY_BUDGET_REACHED,
    CONSOLE_LIMIT_REACHED,
    NO_API_CREDIT,
    API_UNAVAILABLE,
    TIME_LIMIT_REACHED,
)
# The API's code for documents it cannot split into sentences.
_TOO_LONG_CODE = "document_text_limit_exceeded"


@dataclass(frozen=True)
class CallSpending:
    """The run's spending on one purpose (SPEC.md 6.5). Counts and amounts only."""

    model: str
    prices_checked: str
    run_cap: Decimal
    budget: Decimal
    token_counts: int = 0
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    cost: Decimal = Decimal(0)
    refusals: int = 0
    cut_off: int = 0
    invalid: int = 0
    unavailable: int = 0
    reserve_exceeded: int = 0
    stopped: str | None = None
    window_total: Decimal = Decimal(0)
    month_total: Decimal = Decimal(0)


class Waits(Exception):
    """The piece of work being done must wait for a later run."""

    def __init__(self, cause: str) -> None:
        super().__init__(cause)
        self.cause = cause


class Unanswered(Waits):
    """The API did not answer this time; the same request may well succeed."""


class TooLong(Exception):
    """The API could not split the documents into sentences: they are too long."""


class CallSettings(Protocol):
    """What the calls need from a purpose's settings."""

    @property
    def model(self) -> str: ...

    @property
    def limits(self) -> Limits: ...

    @property
    def api_key(self) -> str | None: ...


class CallStore(Protocol):
    """Where the calls are recorded."""

    def spending(self, *, since: datetime, month_start: datetime) -> SpendTotals: ...

    def start_api_call(
        self,
        run_id: int,
        *,
        purpose: str,
        model: str,
        started_at: datetime,
        reserved_usd: Decimal,
    ) -> int: ...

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
        # Only matching stores a decision with its call, and it keeps its own calls.
        decision: None,
        matcher_version: str,
        run_id: int,
    ) -> None: ...


class MeteredRun:
    """One purpose's Claude calls in one run, and what they came to."""

    def __init__(
        self,
        *,
        purpose: str,
        store: CallStore,
        run_id: int,
        settings: CallSettings,
        ledger: Ledger,
        transport_factory: Callable[[str], ClaudeTransport],
        now: Callable[[], datetime],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.purpose = purpose
        self.store = store
        self.run_id = run_id
        self.settings = settings
        self.ledger = ledger
        self.transport_factory = transport_factory
        self.transport: ClaudeTransport | None = None
        self.now = now
        self.clock = clock
        self.sleep = sleep
        self.started_clock = clock()
        # Answers that could not be used, by cause.
        self.answers: Counter[str] = Counter()
        self.token_counts = 0
        self.calls = 0
        self.usage = Counter[str]()
        self.unavailable = 0
        self.unavailable_in_a_row = 0
        self.reserve_exceeded = 0
        # Once set, all work left waits with ``stop_cause``.
        self.stopped: str | None = None
        self.stop_cause: str | None = None
        self.api_refused = False
        self.request_rejected = False

    def _check_can_start(self, lower: Decimal, time_limit: float) -> None:
        """Raise ``Waits`` when no new piece of work may start.

        ``lower`` is less than any piece can cost, so a cap or budget below it
        fetches nothing and makes no request.
        """
        self._check_stopped()
        if self.clock() - self.started_clock >= time_limit:
            self._stop(TIME_LIMIT_REACHED, TIME_LIMIT_REACHED)
        else:
            refusal = self.ledger.refusal(lower)
            if refusal is not None:
                self._stop(refusal, refusal)
        self._check_stopped()

    # --- requests ----------------------------------------------------------------

    def _reserve(self, request: ModelRequest, *, cites: bool = False) -> Decimal:
        """Count a request's input tokens, which is free, and return the most it can cost.

        ``cites`` marks the extraction, whose documents the API may find too long.
        """
        counted = self._until_answered(lambda: self._count(request, cites))
        return reserve_usd(self.settings.model, counted, request.max_tokens)

    def _count(self, request: ModelRequest, cites: bool) -> int:
        self._check_stopped()
        self.token_counts += 1
        try:
            counted = self._transport().count_tokens(request)
        except ApiFailure as failure:
            raise self._failed(failure, cites) from None
        self.unavailable_in_a_row = 0
        return counted

    def _call(
        self, request: ModelRequest, reserve: Decimal, *, cites: bool = False
    ) -> tuple[ModelReply, int]:
        """Make one model call, again if the API does not answer."""
        return self._until_answered(lambda: self._attempt(request, reserve, cites))

    def _until_answered[T](self, send: Callable[[], T]) -> T:
        """Send a request, again after a pause if the API does not answer.

        A packet's earlier calls are paid for, so one failure does not give
        the packet up. The third failure in a row stops prep.
        """
        while True:
            try:
                return send()
            except Unanswered:
                self._check_stopped()
                self.sleep(RETRY_SECONDS * self.unavailable_in_a_row)

    def _attempt(
        self, request: ModelRequest, reserve: Decimal, cites: bool
    ) -> tuple[ModelReply, int]:
        """One request. Its row is stored before the request and completed after.

        Each attempt is checked against the limits, because one that got no
        answer counts at its whole reserve and uses up the packet's room.
        """
        self._check_stopped()
        self._check_limits(reserve)
        transport = self._transport()
        api_call_id = self.store.start_api_call(
            self.run_id,
            purpose=self.purpose,
            model=self.settings.model,
            started_at=self.now(),
            reserved_usd=reserve,
        )
        self.calls += 1
        try:
            reply = transport.create(request)
        except ApiFailure as failure:
            # As in matching: an answer with a status was not billed; a
            # request that got no answer may have been.
            cost = Decimal(0) if failure.http_status is not None else reserve
            self._finish(api_call_id, cost, failure=failure)
            raise self._failed(failure, cites) from None
        self.unavailable_in_a_row = 0
        cost = cost_usd(self.settings.model, reply.usage)
        self._finish(api_call_id, cost, reply=reply)
        usage = reply.usage
        self.usage.update(
            input=usage.input_tokens,
            output=usage.output_tokens,
            cache_write=usage.cache_write,
            cache_read=usage.cache_read,
        )
        if cost > reserve:
            # The caps cannot be trusted while a reserve is too small.
            self.reserve_exceeded += 1
            log.warning("a Claude call cost more than its reserve; no further call is made")
            self._stop(RESERVE_EXCEEDED, CAP_REACHED)
        return reply, api_call_id

    def _finish(
        self,
        api_call_id: int,
        cost: Decimal,
        *,
        reply: ModelReply | None = None,
        failure: ApiFailure | None = None,
    ) -> None:
        answer = reply or failure
        self.store.finish_api_call(
            api_call_id,
            finished_at=self.now(),
            cost_usd=cost,
            usage=reply.usage if reply else None,
            stop_reason=reply.stop_reason if reply else None,
            refusal_category=reply.refusal_category if reply else None,
            error_kind=failure.kind.value if failure else None,
            http_status=failure.http_status if failure else None,
            request_id=answer.request_id if answer else None,
            decision=None,
            matcher_version="",
            run_id=self.run_id,
        )
        self.ledger.add(cost)

    def _failed(self, failure: ApiFailure, cites: bool) -> Exception:
        """Count a request the API did not answer, and say what becomes of its packet."""
        if cites and failure.error_code == _TOO_LONG_CODE:
            return TooLong()
        status = f" (HTTP {failure.http_status})" if failure.http_status is not None else ""
        log.warning("a Claude API request failed: %s%s", failure.kind.value, status)
        if failure.kind is ApiFailureKind.UNAVAILABLE:
            self.unavailable += 1
            self.unavailable_in_a_row += 1
            if self.unavailable_in_a_row >= UNAVAILABLE_LIMIT:
                self._stop(API_UNAVAILABLE, API_UNAVAILABLE)
            return Unanswered(API_UNAVAILABLE)
        if failure.kind in REFUSALS:
            self.api_refused = True
        if failure.kind is ApiFailureKind.REQUEST_REJECTED:
            self.request_rejected = True
        cause = FAILURE_CAUSES[failure.kind]
        self._stop(failure.kind.value, cause)
        return Waits(cause)

    def _check_limits(self, reserve: Decimal) -> None:
        refusal = self.ledger.refusal(reserve)
        if refusal is not None:
            self._stop(refusal, refusal)
            raise Waits(refusal)

    def _check_stopped(self) -> None:
        if self.stop_cause is not None:
            raise Waits(self.stop_cause)

    def _stop(self, why: str, cause: str) -> None:
        if self.stop_cause is None:
            self.stopped, self.stop_cause = why, cause
            log.info("Claude calls for %s stopped for the rest of the run: %s", self.purpose, why)

    def _transport(self) -> ClaudeTransport:
        if self.transport is None:
            self.transport = self.transport_factory(check_api_key(self.settings.api_key))
        return self.transport

    def _close(self, *resources: object) -> None:
        for resource in (*resources, self.transport):
            close = getattr(resource, "close", None)
            if callable(close):
                close()

    def spending_receipt(self, before: SpendTotals) -> CallSpending:
        spent, limits = self.ledger.run_spent, self.settings.limits
        return CallSpending(
            model=self.settings.model,
            prices_checked=PRICES_CHECKED,
            run_cap=limits.run_cap,
            budget=limits.budget,
            token_counts=self.token_counts,
            calls=self.calls,
            input_tokens=self.usage["input"],
            output_tokens=self.usage["output"],
            cache_write_tokens=self.usage["cache_write"],
            cache_read_tokens=self.usage["cache_read"],
            cost=spent,
            refusals=self.answers[causes.MODEL_REFUSED],
            cut_off=self.answers[causes.OUTPUT_CUT_OFF],
            invalid=self.answers[causes.OUTPUT_INVALID],
            unavailable=self.unavailable,
            reserve_exceeded=self.reserve_exceeded,
            stopped=self.stopped,
            window_total=before.window_all + spent,
            month_total=before.month_all + spent,
        )
