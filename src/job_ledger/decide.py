"""Deciding the open postings: the free rules first, then Claude, within the spending limits.

This runs inside a discovery run, before its run lock is released
(``discover --decide``), so every Claude call holds the lock and every run,
whoever started it, counts against the same 31-day window (SPEC.md A48).

After a run every open posting has exactly one current outcome: a match, a
no-match, or "not decided" with its cause (SPEC.md 2.2 and 6.5). A posting is
decided again when it changed, when the matcher version changed, or while it
is not decided. A "not decided" row whose cause costs nothing is written only
when something changed: its cause, the matcher version or the posting. Every
model call writes its own row.

Log lines hold counts only: never a title, a description, a reason, a posting
ID, the profile, the preferences or an API message.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol

from job_ledger.budget import (
    BUDGET_VARIABLE,
    CAP_REACHED,
    LIMIT_VARIABLES,
    MATCHING_SHARE_REACHED,
    MONTHLY_BUDGET_REACHED,
    WINDOW,
    Ledger,
    Limits,
    limits_from_env,
)
from job_ledger.claude import (
    API_KEY_NAME,
    ApiFailure,
    ApiFailureKind,
    ClaudeTransport,
    ModelRequest,
    Usage,
    check_api_key,
    check_sdk_environment,
)
from job_ledger.config import ConfigError
from job_ledger.matcher import (
    MAX_TOKENS,
    MODEL_REFUSED,
    OUTPUT_CUT_OFF,
    OUTPUT_INVALID,
    MatcherVersion,
    PromptPrefix,
    Verdict,
    build_request,
    code_tags,
    description_missing,
    description_too_long,
    matcher_version,
    prompt_prefix,
    read_reply,
)
from job_ledger.preferences import Preferences, parse_preferences, preferences_fingerprint
from job_ledger.pricing import PRICES_CHECKED, cost_usd, lower_bound_usd, price_for, reserve_usd
from job_ledger.profile import decode_secret, profile_fingerprint
from job_ledger.rules import PostingText, RuleName, first_failing_rule

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
PURPOSE = "matching"
# Model calls stop after this long, so a slow model cannot run into the
# job's own time limit (90 minutes).
TIME_LIMIT = timedelta(minutes=20)
# Model calls stop after this many answers in a row that the API could not give.
UNAVAILABLE_LIMIT = 3
# Free rows are written in batches of this many.
BATCH_SIZE = 1_000

# The secrets decisions need. Either one empty means no decisions this run.
PROFILE_SECRET = "PROFILE_TEXT"
PREFERENCES_SECRET = "PREFERENCES_TOML"
SECRET_NAMES = (PROFILE_SECRET, PREFERENCES_SECRET)
# The variable that names the model; empty means DEFAULT_MODEL.
MODEL_VARIABLE = "CLAUDE_MODEL"
# Every variable decisions read besides the secrets and the key. An empty
# one, as GitHub Actions gives for an unset one, means its default.
VARIABLE_NAMES = (MODEL_VARIABLE, *LIMIT_VARIABLES)

NO_DESCRIPTION = "no_description"
API_UNAVAILABLE = "api_unavailable"
TIME_LIMIT_REACHED = "time_limit_reached"
NO_API_CREDIT = "no_api_credit"
CONSOLE_LIMIT_REACHED = "console_limit_reached"
# Every not-decided cause, in the order of the database's check constraint.
NOT_DECIDED_CAUSES = (
    CAP_REACHED,
    MONTHLY_BUDGET_REACHED,
    MATCHING_SHARE_REACHED,
    CONSOLE_LIMIT_REACHED,
    NO_API_CREDIT,
    MODEL_REFUSED,
    OUTPUT_CUT_OFF,
    OUTPUT_INVALID,
    NO_DESCRIPTION,
    API_UNAVAILABLE,
    TIME_LIMIT_REACHED,
)
# Causes that come from a model's answer: retried, but after everything else
# (plan 3.5, priority 3).
RETRIED_LAST = frozenset({MODEL_REFUSED, OUTPUT_CUT_OFF, OUTPUT_INVALID})
# Why model calls stopped, beyond the not-decided causes: the report names it.
RESERVE_EXCEEDED = "reserve_exceeded"

# The not-decided cause a failed request gives its posting (SPEC.md 6.5).
FAILURE_CAUSES = {
    ApiFailureKind.NO_API_CREDIT: NO_API_CREDIT,
    ApiFailureKind.CONSOLE_LIMIT_REACHED: CONSOLE_LIMIT_REACHED,
    ApiFailureKind.KEY_REFUSED: API_UNAVAILABLE,
    ApiFailureKind.REQUEST_REJECTED: API_UNAVAILABLE,
    ApiFailureKind.UNAVAILABLE: API_UNAVAILABLE,
}
# Refusals that only the owner can lift: calls stop and the run exits 5.
REFUSALS = frozenset(
    {ApiFailureKind.NO_API_CREDIT, ApiFailureKind.CONSOLE_LIMIT_REACHED, ApiFailureKind.KEY_REFUSED}
)


@dataclass(frozen=True)
class CurrentDecision:
    """A posting's latest decision row."""

    outcome: str
    cause: str | None
    matcher_version: str
    content_hash: str
    seen_event_id: int


@dataclass(frozen=True)
class Candidate:
    """An open posting that needs a decision this run."""

    posting_id: str
    text: PostingText = field(repr=False)
    content_hash: str
    # The posting's latest event now.
    seen_event_id: int
    # 1: new, or an event in this run; 2: any other; 3: the model's answer failed last time.
    priority: int
    current: CurrentDecision | None

    @property
    def waiting(self) -> bool:
        """Not new, so a part of matching's share is kept from it (A122)."""
        return self.priority > 1


@dataclass(frozen=True)
class DecisionRow:
    """One row of ``job_ledger.decisions``. The reason can quote the posting, so no repr."""

    posting_id: str
    content_hash: str
    seen_event_id: int
    outcome: str
    decided_by: str | None = None
    rule_name: str | None = None
    reason_category: str | None = None
    reason: str | None = field(default=None, repr=False)
    cause: str | None = None
    tags: tuple[str, ...] = ()
    api_call_id: int | None = None


@dataclass(frozen=True)
class SpendTotals:
    """What stored calls cost: each counts at its cost, or at its reserve while it is open."""

    # Every purpose, and matching alone, in the 31-day window.
    window_all: Decimal = Decimal(0)
    window_matching: Decimal = Decimal(0)
    window_calls: int = 0
    # Every purpose, since the first of the month (UTC).
    month_all: Decimal = Decimal(0)


@dataclass(frozen=True)
class OpenOutcomes:
    """The open postings after a run, and how many have a current outcome."""

    open_total: int
    open_with_outcome: int
    # Open postings whose current outcome is "not decided", by cause.
    waiting: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class MatchSettings:
    """What decisions need from the environment. The secrets are left out of the repr."""

    model: str
    limits: Limits
    profile_fp: str
    preferences_fp: str
    profile_text: str = field(repr=False)
    preferences: Preferences = field(repr=False)
    # None when the budget is 0: no call is made, so no key is needed.
    api_key: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SpendingReceipt:
    """The run's spending on matching (SPEC.md 6.5). Counts and amounts only."""

    model: str
    prices_checked: str
    run_cap: Decimal
    budget: Decimal
    share: Decimal
    share_clamped: bool
    # The part of the share kept for new postings (A122).
    kept_for_new: Decimal
    token_counts: int = 0
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    cost: Decimal = Decimal(0)
    deferred_by_cap: int = 0
    refusals: int = 0
    cut_off: int = 0
    invalid: int = 0
    unavailable: int = 0
    reserve_exceeded: int = 0
    # Why model calls stopped, if they did.
    stopped: str | None = None
    window_from: datetime | None = None
    window_to: datetime | None = None
    window_calls: int = 0
    window_total: Decimal = Decimal(0)
    window_matching: Decimal = Decimal(0)
    month_from: datetime | None = None
    month_total: Decimal = Decimal(0)


@dataclass(frozen=True)
class DecisionSummary:
    """The decisions of one run, as counts."""

    skipped_because: str | None = None
    matcher_version: str = ""
    profile_fingerprint: str = ""
    candidates: int = 0
    by_rule: Mapping[str, int] = field(default_factory=dict)
    match: int = 0
    no_match: int = 0
    # Every not-decided outcome of this run by cause, repeats that wrote no row included.
    not_decided: Mapping[str, int] = field(default_factory=dict)
    rows_written: int = 0
    open_total: int = 0
    open_with_outcome: int = 0
    waiting_after_run: Mapping[str, int] = field(default_factory=dict)
    spending: SpendingReceipt | None = None
    # The API refused calls that only the owner can make possible again (exit 5).
    api_refused: bool = False
    # The API rejected a request as faulty: a fault in this program (exit 4).
    request_rejected: bool = False

    @classmethod
    def skipped(cls, reason: str) -> DecisionSummary:
        return cls(skipped_because=reason)

    @property
    def computed(self) -> bool:
        return self.skipped_because is None


class DecisionStore(Protocol):
    """What deciding needs from storage, besides what discovery needs."""

    def mark_unlisted(self, run_id: int) -> None:
        """Mark the boards that left the list, so open postings are right before deciding."""
        ...

    def ensure_matcher_version(self, version: MatcherVersion, at: datetime) -> None: ...

    def decision_candidates(self, run_id: int, matcher_version: str) -> Iterable[Candidate]:
        """The open postings that need a decision, in the order they are decided."""
        ...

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
        decision: DecisionRow | None,
        matcher_version: str,
        run_id: int,
    ) -> None:
        """Complete a call and store its decision, in one transaction."""
        ...

    def record_decisions(
        self, run_id: int, decided_at: datetime, matcher_version: str, rows: Sequence[DecisionRow]
    ) -> None: ...

    def open_outcomes(self) -> OpenOutcomes: ...


def empty_secrets(environ: Mapping[str, str]) -> list[str]:
    """The secrets decisions need that are empty or unset."""
    return [name for name in SECRET_NAMES if not environ.get(name, "").strip()]


def settings_from_env(environ: Mapping[str, str]) -> MatchSettings | None:
    """Read and check every setting decisions use, before any request is sent.

    Returns None when PROFILE_TEXT or PREFERENCES_TOML is empty: decisions are
    then skipped. Error messages name a variable, never its value.
    """
    model = environ.get(MODEL_VARIABLE, "").strip() or DEFAULT_MODEL
    price_for(model)
    limits = limits_from_env(environ)
    if empty_secrets(environ):
        return None
    profile_text = decode_secret(environ[PROFILE_SECRET], name=PROFILE_SECRET)
    preferences_text = decode_secret(environ[PREFERENCES_SECRET], name=PREFERENCES_SECRET)
    try:
        preferences = parse_preferences(preferences_text)
    except ConfigError as error:
        raise ConfigError(f"{PREFERENCES_SECRET}: {error}") from None
    api_key = None
    if limits.budget > 0:
        try:
            api_key = check_api_key(environ.get(API_KEY_NAME))
        except ConfigError as error:
            raise ConfigError(
                f"{error}, and it is needed while {BUDGET_VARIABLE} is above 0"
            ) from None
        check_sdk_environment(environ)
    return MatchSettings(
        model=model,
        limits=limits,
        profile_fp=profile_fingerprint(profile_text),
        preferences_fp=preferences_fingerprint(preferences),
        profile_text=profile_text,
        preferences=preferences,
        api_key=api_key,
    )


def month_start(at: datetime) -> datetime:
    """The first moment of ``at``'s calendar month, in UTC."""
    return at.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def run_decisions(
    *,
    store: DecisionStore,
    run_id: int,
    settings: MatchSettings,
    transport_factory: Callable[[str], ClaudeTransport],
    now: Callable[[], datetime],
    clock: Callable[[], float] = time.monotonic,
) -> DecisionSummary:
    """Decide every open posting that needs it. The transport is built only for a call."""
    store.mark_unlisted(run_id)
    started = now()
    version = matcher_version(settings.model, settings.profile_fp, settings.preferences_fp)
    store.ensure_matcher_version(version, started)
    window_from = started - WINDOW
    month_from = month_start(started)
    before = store.spending(since=window_from, month_start=month_from)
    run = _Run(
        store=store,
        run_id=run_id,
        settings=settings,
        version=version,
        ledger=Ledger(settings.limits, before.window_all, before.window_matching),
        prefix=prompt_prefix(settings.profile_text, settings.preferences),
        transport_factory=transport_factory,
        now=now,
        clock=clock,
    )
    try:
        for candidate in store.decision_candidates(run_id, version.id):
            run.decide(candidate)
        run.flush()
    finally:
        run.close()
    outcomes = store.open_outcomes()
    summary = run.summary(before, window_from, month_from, outcomes)
    log.info(
        "decisions: %d candidates, %d by rule, %d match, %d no match, %d not decided; "
        "%d Claude calls",
        summary.candidates,
        sum(summary.by_rule.values()),
        summary.match,
        summary.no_match,
        sum(summary.not_decided.values()),
        run.calls,
    )
    return summary


class _Run:
    """The state of one run's decisions."""

    def __init__(
        self,
        *,
        store: DecisionStore,
        run_id: int,
        settings: MatchSettings,
        version: MatcherVersion,
        ledger: Ledger,
        prefix: PromptPrefix,
        transport_factory: Callable[[str], ClaudeTransport],
        now: Callable[[], datetime],
        clock: Callable[[], float],
    ) -> None:
        self.store = store
        self.run_id = run_id
        self.settings = settings
        self.version = version
        self.ledger = ledger
        self.prefix = prefix
        self.transport_factory = transport_factory
        self.transport: ClaudeTransport | None = None
        self.now = now
        self.clock = clock
        self.started_clock = clock()
        # No call can cost less than this, so a cap or budget below it makes no request.
        self.lower = lower_bound_usd(settings.model, MAX_TOKENS)
        self.pending: list[DecisionRow] = []
        self.candidates = 0
        self.by_rule: Counter[str] = Counter()
        self.model_outcomes: Counter[str] = Counter()
        self.not_decided: Counter[str] = Counter()
        self.rows_written = 0
        self.token_counts = 0
        self.calls = 0
        self.usage = Counter[str]()
        self.unavailable = 0
        self.unavailable_in_a_row = 0
        self.reserve_exceeded = 0
        # Once set, every later posting that passes the rules gets ``stop_cause``.
        self.stopped: str | None = None
        self.stop_cause: str | None = None
        self.api_refused = False
        self.request_rejected = False

    # --- one posting -----------------------------------------------------------

    def decide(self, candidate: Candidate) -> None:
        self.candidates += 1
        text = candidate.text
        prefs = self.settings.preferences
        tags = code_tags(text, prefs)
        hit = first_failing_rule(text, prefs)
        if hit is not None:
            self.by_rule[hit.rule.value] += 1
            self._add(
                _row(
                    candidate,
                    outcome="no_match",
                    decided_by="rule",
                    rule_name=hit.rule.value,
                    reason_category=hit.reason_category,
                    reason=hit.reason,
                    tags=tags,
                )
            )
            return
        if description_missing(text):
            self._not_decided(candidate, NO_DESCRIPTION, tags)
            return
        if self.stop_cause is not None:
            self._not_decided(candidate, self.stop_cause, tags)
            return
        if description_too_long(text):
            # Larger than a run allows: skipped, and the run goes on.
            self._not_decided(candidate, CAP_REACHED, tags)
            return
        if self.clock() - self.started_clock >= TIME_LIMIT.total_seconds():
            self._stop(TIME_LIMIT_REACHED, TIME_LIMIT_REACHED)
            self._not_decided(candidate, TIME_LIMIT_REACHED, tags)
            return
        # A check that needs no request: a zero budget or cap makes none at all.
        # New postings come first in the queue, so the first waiting one that is
        # refused has only waiting ones after it.
        refusal = self.ledger.refusal(self.lower, waiting=candidate.waiting)
        if refusal is not None:
            self._stop(refusal, refusal)
            self._not_decided(candidate, refusal, tags)
            return
        request = build_request(self.settings.model, self.prefix, text)
        transport = self._transport()
        self.token_counts += 1
        try:
            counted = transport.count_tokens(request)
        except ApiFailure as failure:
            self._not_decided(candidate, self._failed(failure), tags)
            return
        reserve = reserve_usd(self.settings.model, counted, MAX_TOKENS)
        if reserve > self.settings.limits.run_cap:
            # This posting alone could cost more than a run may spend.
            self._not_decided(candidate, CAP_REACHED, tags)
            return
        refusal = self.ledger.refusal(reserve, waiting=candidate.waiting)
        if refusal is not None:
            self._stop(refusal, refusal)
            self._not_decided(candidate, refusal, tags)
            return
        self._call(candidate, transport, request, reserve, tags)

    def _call(
        self,
        candidate: Candidate,
        transport: ClaudeTransport,
        request: ModelRequest,
        reserve: Decimal,
        tags: tuple[str, ...],
    ) -> None:
        """Make one model call. Its row is stored before the request and completed after."""
        model = self.settings.model
        api_call_id = self.store.start_api_call(
            self.run_id,
            purpose=PURPOSE,
            model=model,
            started_at=self.now(),
            reserved_usd=reserve,
        )
        self.calls += 1
        try:
            reply = transport.create(request)
        except ApiFailure as failure:
            # An answer with a status was not billed. A request that got no
            # answer may have been, so it counts at its reserve.
            cost = Decimal(0) if failure.http_status is not None else reserve
            cause = self._failed(failure)
            self.not_decided[cause] += 1
            row = self._free_row(candidate, cause, tags, api_call_id=api_call_id)
            self.store.finish_api_call(
                api_call_id,
                finished_at=self.now(),
                cost_usd=cost,
                usage=None,
                stop_reason=None,
                refusal_category=None,
                error_kind=failure.kind.value,
                http_status=failure.http_status,
                request_id=failure.request_id,
                decision=row,
                matcher_version=self.version.id,
                run_id=self.run_id,
            )
            if row is not None:
                self.rows_written += 1
            self.ledger.add(cost)
            return
        self.unavailable_in_a_row = 0
        cost = cost_usd(model, reply.usage)
        verdict = read_reply(reply)
        if isinstance(verdict, Verdict):
            self.model_outcomes[verdict.outcome] += 1
            row = _row(
                candidate,
                outcome=verdict.outcome,
                decided_by="model",
                reason_category=verdict.reason_category,
                reason=verdict.reason,
                tags=(*verdict.tags, *tags),
                api_call_id=api_call_id,
            )
        else:
            self.not_decided[verdict] += 1
            row = _row(
                candidate, outcome="not_decided", cause=verdict, tags=tags, api_call_id=api_call_id
            )
        self.store.finish_api_call(
            api_call_id,
            finished_at=self.now(),
            cost_usd=cost,
            usage=reply.usage,
            stop_reason=reply.stop_reason,
            refusal_category=reply.refusal_category,
            error_kind=None,
            http_status=None,
            request_id=reply.request_id,
            decision=row,
            matcher_version=self.version.id,
            run_id=self.run_id,
        )
        self.rows_written += 1
        usage = reply.usage
        self.usage.update(
            input=usage.input_tokens,
            output=usage.output_tokens,
            cache_write=usage.cache_write,
            cache_read=usage.cache_read,
        )
        self.ledger.add(cost)
        if cost > reserve:
            # The reserve is meant to be the most a call can cost; the caps
            # cannot be trusted while it is not.
            self.reserve_exceeded += 1
            log.warning("a Claude call cost more than its reserve; no further call is made")
            self._stop(RESERVE_EXCEEDED, CAP_REACHED)

    def _failed(self, failure: ApiFailure) -> str:
        """Count a request the API did not answer, and return its posting's cause."""
        status = f" (HTTP {failure.http_status})" if failure.http_status is not None else ""
        log.warning("a Claude API request failed: %s%s", failure.kind.value, status)
        if failure.kind is ApiFailureKind.UNAVAILABLE:
            self.unavailable += 1
            self.unavailable_in_a_row += 1
            if self.unavailable_in_a_row >= UNAVAILABLE_LIMIT:
                self._stop(API_UNAVAILABLE, API_UNAVAILABLE)
            return API_UNAVAILABLE
        if failure.kind in REFUSALS:
            self.api_refused = True
        if failure.kind is ApiFailureKind.REQUEST_REJECTED:
            self.request_rejected = True
        cause = FAILURE_CAUSES[failure.kind]
        self._stop(failure.kind.value, cause)
        return cause

    def _stop(self, why: str, cause: str) -> None:
        if self.stop_cause is None:
            self.stopped, self.stop_cause = why, cause
            log.info("Claude calls stopped for the rest of the run: %s", why)

    # --- rows ------------------------------------------------------------------

    def _not_decided(self, candidate: Candidate, cause: str, tags: tuple[str, ...]) -> None:
        self.not_decided[cause] += 1
        row = self._free_row(candidate, cause, tags)
        if row is not None:
            self._add(row)

    def _free_row(
        self,
        candidate: Candidate,
        cause: str,
        tags: tuple[str, ...],
        *,
        api_call_id: int | None = None,
    ) -> DecisionRow | None:
        """A not-decided row for a cause that cost nothing, or None when nothing changed.

        A failed answer (refused, cut off or invalid) is kept as the current
        row when a limit defers the posting and nothing else changed, so the
        posting stays last in the queue (priority 3) instead of moving ahead
        of postings never decided. The run still counts the deferral.
        """
        current = candidate.current
        unchanged = (
            current is not None
            and current.outcome == "not_decided"
            and current.matcher_version == self.version.id
            and current.content_hash == candidate.content_hash
            and current.seen_event_id == candidate.seen_event_id
        )
        if unchanged and current is not None and current.cause in (cause, *RETRIED_LAST):
            return None
        return _row(
            candidate, outcome="not_decided", cause=cause, tags=tags, api_call_id=api_call_id
        )

    def _add(self, row: DecisionRow) -> None:
        self.pending.append(row)
        if len(self.pending) >= BATCH_SIZE:
            self.flush()

    def flush(self) -> None:
        if self.pending:
            self.store.record_decisions(self.run_id, self.now(), self.version.id, self.pending)
            self.rows_written += len(self.pending)
            self.pending = []

    # --- the transport ---------------------------------------------------------

    def _transport(self) -> ClaudeTransport:
        if self.transport is None:
            self.transport = self.transport_factory(check_api_key(self.settings.api_key))
        return self.transport

    def close(self) -> None:
        close = getattr(self.transport, "close", None)
        if callable(close):
            close()

    # --- the summary -----------------------------------------------------------

    def summary(
        self,
        before: SpendTotals,
        window_from: datetime,
        month_from: datetime,
        outcomes: OpenOutcomes,
    ) -> DecisionSummary:
        limits = self.settings.limits
        spent = self.ledger.run_spent
        receipt = SpendingReceipt(
            model=self.settings.model,
            prices_checked=PRICES_CHECKED,
            run_cap=limits.run_cap,
            budget=limits.budget,
            share=limits.share,
            share_clamped=limits.share_clamped,
            kept_for_new=limits.kept_for_new,
            token_counts=self.token_counts,
            calls=self.calls,
            input_tokens=self.usage["input"],
            output_tokens=self.usage["output"],
            cache_write_tokens=self.usage["cache_write"],
            cache_read_tokens=self.usage["cache_read"],
            cost=spent,
            deferred_by_cap=self.not_decided[CAP_REACHED],
            refusals=self.not_decided[MODEL_REFUSED],
            cut_off=self.not_decided[OUTPUT_CUT_OFF],
            invalid=self.not_decided[OUTPUT_INVALID],
            unavailable=self.unavailable,
            reserve_exceeded=self.reserve_exceeded,
            stopped=self.stopped,
            window_from=window_from,
            window_to=self.now(),
            window_calls=before.window_calls + self.calls,
            window_total=before.window_all + spent,
            window_matching=before.window_matching + spent,
            month_from=month_from,
            month_total=before.month_all + spent,
        )
        return DecisionSummary(
            matcher_version=self.version.id,
            profile_fingerprint=self.settings.profile_fp,
            candidates=self.candidates,
            by_rule={rule.value: self.by_rule[rule.value] for rule in RuleName},
            match=self.model_outcomes["match"],
            no_match=self.model_outcomes["no_match"],
            not_decided={cause: self.not_decided[cause] for cause in NOT_DECIDED_CAUSES},
            rows_written=self.rows_written,
            open_total=outcomes.open_total,
            open_with_outcome=outcomes.open_with_outcome,
            waiting_after_run={
                cause: outcomes.waiting.get(cause, 0) for cause in NOT_DECIDED_CAUSES
            },
            spending=receipt,
            api_refused=self.api_refused and limits.budget > 0,
            request_rejected=self.request_rejected,
        )


def _row(
    candidate: Candidate,
    *,
    outcome: str,
    decided_by: str | None = None,
    rule_name: str | None = None,
    reason_category: str | None = None,
    reason: str | None = None,
    cause: str | None = None,
    tags: tuple[str, ...] = (),
    api_call_id: int | None = None,
) -> DecisionRow:
    return DecisionRow(
        posting_id=candidate.posting_id,
        content_hash=candidate.content_hash,
        seen_event_id=candidate.seen_event_id,
        outcome=outcome,
        decided_by=decided_by,
        rule_name=rule_name,
        reason_category=reason_category,
        reason=reason,
        cause=cause,
        tags=tags,
        api_call_id=api_call_id,
    )
