"""Drafting applications the owner asked for, within the spending limits (SPEC.md 2.5).

This runs inside a discovery run, after prep and before the decisions, while
the run holds its lock (``discover --decide --draft``), so every Claude call
counts against the same 31-day window (SPEC.md A48).

An application answers one request of the owner. It is finished in one go:
the questions are read from the posting's public form or taken from the
owner's paste, one Claude call chooses the resume lines and drafts the
answers, code rejects what the profile's lines do not hold, and a fresh call
checks the sentences that are left. Only a finished application is stored, in
one transaction. One that meets a limit, or an API that does not answer,
waits for the next run.

Nothing here can submit an application: the form is read with a GET, and the
client sends nothing else. Log lines hold counts only: never a title, a
posting ID, a question, an answer, the profile or an API message.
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

from job_ledger.applying import application as asks
from job_ledger.applying.forms import FormSource
from job_ledger.applying.questions import CATEGORIES, DRAFT, Question, pasted_questions
from job_ledger.claude import causes
from job_ledger.claude.budget import (
    WINDOW,
    Ledger,
    Limits,
    SpendTotals,
    apply_run_cap_from_env,
    month_start,
)
from job_ledger.claude.causes import CAP_REACHED, MODEL_REFUSED, OUTPUT_CUT_OFF, OUTPUT_INVALID
from job_ledger.claude.messages import ClaudeTransport
from job_ledger.claude.metered import WAITING_CAUSES, CallSpending, CallStore, MeteredRun, Waits
from job_ledger.claude.pricing import lower_bound_usd, reserve_usd
from job_ledger.matching.profile import profile_fingerprint
from job_ledger.matching.rules import PostingText
from job_ledger.matching.settings import MatchSettings
from job_ledger.models import ErrorKind, FetchError
from job_ledger.text import squash

log = logging.getLogger(__name__)

PURPOSE = "applying"
# No application is started after this long. The job has 60 minutes; prep may
# start packets for 8 before this, and decisions may take 20 after it.
TIME_LIMIT = timedelta(minutes=5)

# Why a finished application holds nothing. Each is final for its request.
POSTING_CLOSED = "posting_closed"
NO_POSTING_TEXT = "no_posting_text"
NOT_MADE_CAUSES = (
    POSTING_CLOSED,
    NO_POSTING_TEXT,
    CAP_REACHED,
    MODEL_REFUSED,
    OUTPUT_CUT_OFF,
    OUTPUT_INVALID,
)
FROM_FORM, FROM_OWNER, FROM_NOWHERE = "greenhouse", "owner", "none"
NO_PUBLIC_FORM = "no_public_form"
# Why a form gave no question: the client's own kinds that a form can meet.
FORM_ERRORS = (
    NO_PUBLIC_FORM,
    "robots",
    "blocked",
    "not_found",
    "redirect",
    "http_error",
    "network",
    "timeout",
    "rate_limited",
    "too_large",
    "invalid_response",
    "request_cap",
    "host_paused",
)
# How a question came out. "rejected" means that no sentence passed the checks.
DRAFTED, REJECTED, LEFT = "drafted", "rejected", "left"
OUTCOMES = (DRAFTED, REJECTED, asks.NO_FACT, asks.LEFT_SENSITIVE, LEFT)


@dataclass(frozen=True)
class ApplicationRequest:
    """What the owner asked for, and what is stored for its posting."""

    request_id: int
    posting_id: str
    content_hash: str
    ats: str
    token: str = field(repr=False)
    external_id: str = field(repr=False)
    is_open: bool
    text: PostingText = field(repr=False)
    # The questions the owner pasted, or None to read the posting's form.
    pasted: tuple[str, ...] | None = field(default=None, repr=False)
    is_finished: bool = False


@dataclass(frozen=True)
class QuestionRow:
    """One row of ``job_ledger.application_questions``."""

    position: int
    question: Question
    outcome: str
    sentences: tuple[asks.Sentence, ...] = field(default=(), repr=False)


class RowRefused(Exception):
    """The database refused an application's rows for what they hold. Names no value."""


@dataclass(frozen=True)
class ApplicationRow:
    """A finished application: a row of ``job_ledger.application_packets`` with its questions."""

    request_id: int
    posting_id: str
    content_hash: str
    profile_fp: str
    apply_version: str
    model: str
    made_at: datetime
    questions_from: str = FROM_NOWHERE
    questions_error: str | None = None
    not_made_cause: str | None = None
    calls: int = 0
    cost: Decimal = Decimal(0)
    bullets: tuple[int, ...] | None = field(default=None, repr=False)
    check_cause: str | None = None
    questions: tuple[QuestionRow, ...] = ()

    @property
    def status(self) -> str:
        return "made" if self.not_made_cause is None else "not_made"


@dataclass(frozen=True)
class DraftSettings:
    """What drafting needs from the environment. The secrets are left out of the repr."""

    model: str
    limits: Limits
    profile_text: str = field(repr=False)
    api_key: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class DraftSummary:
    """The applications of one run, as counts."""

    skipped_because: str | None = None
    requests: int = 0
    already_made: int = 0
    made: int = 0
    not_made: Mapping[str, int] = field(default_factory=dict)
    waiting: Mapping[str, int] = field(default_factory=dict)
    # Over the applications stored in this run.
    forms_read: int = 0
    forms_failed: int = 0
    questions: Mapping[str, int] = field(default_factory=dict)
    outcomes: Mapping[str, int] = field(default_factory=dict)
    bullets: int = 0
    sentences: int = 0
    kept: int = 0
    rejected: Mapping[str, int] = field(default_factory=dict)
    spending: CallSpending | None = None
    api_refused: bool = False
    request_rejected: bool = False

    @classmethod
    def skipped(cls, reason: str) -> DraftSummary:
        return cls(skipped_because=reason)


class DraftStore(CallStore, Protocol):
    """What drafting needs from storage."""

    def application_requests(self) -> Sequence[ApplicationRequest]:
        """The latest request of each posting still shortlisted or applied, oldest first."""
        ...

    def record_application(self, run_id: int, application: ApplicationRow) -> int:
        """Store a finished application with its questions, in one transaction.

        Raises ``RowRefused`` when a value breaks one of the database's rules.
        """
        ...


def draft_settings(match: MatchSettings, environ: Mapping[str, str]) -> DraftSettings:
    """Drafting's settings: matching's model, budget, key and profile, with its own run cap."""
    budget = match.limits.budget
    return DraftSettings(
        model=match.model,
        limits=Limits(apply_run_cap_from_env(environ), budget, share=budget, share_clamped=False),
        profile_text=match.profile_text,
        api_key=match.api_key,
    )


def run_drafts(
    *,
    store: DraftStore,
    run_id: int,
    settings: DraftSettings,
    transport_factory: Callable[[str], ClaudeTransport],
    form_factory: Callable[[], FormSource],
    now: Callable[[], datetime],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> DraftSummary:
    """Make every application that is asked for and fits. Without one, nothing is read or sent."""
    started = now()
    before = store.spending(since=started - WINDOW, month_start=month_start(started))
    run = _Run(
        purpose=PURPOSE,
        store=store,
        run_id=run_id,
        settings=settings,
        ledger=Ledger(settings.limits, before.window_all, before.window_matching, matching=False),
        transport_factory=transport_factory,
        form_factory=form_factory,
        now=now,
        clock=clock,
        sleep=sleep,
    )
    try:
        for request in store.application_requests():
            run.make(request)
    finally:
        run.close()
    summary = run.summary(before)
    log.info(
        "applications: %d requests, %d already answered, %d made, %d not made, %d waiting; "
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
    """The state of one run's applications."""

    store: DraftStore
    settings: DraftSettings

    def __init__(self, *, form_factory: Callable[[], FormSource], **calls: Any) -> None:
        super().__init__(**calls)
        self.form_factory = form_factory
        self.forms: FormSource | None = None
        self.facts = asks.profile_facts(self.settings.profile_text)
        self.profile_fp = profile_fingerprint(self.settings.profile_text)
        self.version = asks.apply_version(self.settings.model)
        self.lower = lower_bound_usd(self.settings.model, asks.DRAFT_MAX_TOKENS)
        self.check_bound = reserve_usd(
            self.settings.model, asks.CHECK_INPUT_BOUND, asks.CHECK_MAX_TOKENS
        )
        self.requests = 0
        self.already_made = 0
        self.stored: list[ApplicationRow] = []
        self.waiting: Counter[str] = Counter()

    def make(self, request: ApplicationRequest) -> None:
        self.requests += 1
        if request.is_finished:
            self.already_made += 1
            return
        try:
            application = self._application(request)
        except Waits as waits:
            self.waiting[waits.cause] += 1
            return
        try:
            self.store.record_application(self.run_id, application)
        except RowRefused as refused:
            # It is paid for and would be refused again: finished without its
            # rows, it neither costs again tomorrow nor holds up the others.
            log.error("an application could not be stored: %s", refused)
            application = replace(
                application,
                not_made_cause=causes.OUTPUT_INVALID,
                bullets=None,
                check_cause=None,
                questions=(),
            )
            self.store.record_application(self.run_id, application)
        self.stored.append(application)

    def _application(self, request: ApplicationRequest) -> ApplicationRow:
        calls, spent = self.calls, self.ledger.run_spent
        application = ApplicationRow(
            request_id=request.request_id,
            posting_id=request.posting_id,
            content_hash=request.content_hash,
            profile_fp=self.profile_fp,
            apply_version=self.version,
            model=self.settings.model,
            made_at=self.now(),
        )
        if not request.is_open:
            return replace(application, not_made_cause=POSTING_CLOSED)
        if not squash(request.text.description or ""):
            return replace(application, not_made_cause=NO_POSTING_TEXT)
        self._check_can_start(self.lower, TIME_LIMIT.total_seconds())

        origin, error, questions = self._questions(request)
        application = replace(application, questions_from=origin, questions_error=error)

        def finished(**changes: Any) -> ApplicationRow:
            return replace(
                application,
                made_at=self.now(),
                calls=self.calls - calls,
                cost=self.ledger.run_spent - spent,
                **changes,
            )

        drafting = asks.draft_request(self.settings.model, self.facts, request.text, questions)
        reserve = self._reserve(drafting)
        asked = any(question.category == DRAFT for question in questions)
        # The most the whole application can cost, so one that starts can finish.
        whole = reserve + (self.check_bound if asked else Decimal(0))
        if whole > self.settings.limits.run_cap:
            return finished(not_made_cause=CAP_REACHED)
        self._check_limits(whole)
        reply, _ = self._call(drafting, reserve)
        draft = asks.read_draft(reply, self.facts, questions)
        if isinstance(draft, str):
            self.answers[draft] += 1
            return finished(not_made_cause=draft)
        answers, check_cause = self._checked(draft.answers)
        rows = tuple(
            _question_row(number, question, answers.get(number))
            for number, question in enumerate(questions, start=1)
        )
        return finished(bullets=draft.bullets, check_cause=check_cause, questions=rows)

    def _questions(
        self, request: ApplicationRequest
    ) -> tuple[str, str | None, tuple[Question, ...]]:
        """The questions, where they came from, and why there are none."""
        if request.pasted is not None:
            return FROM_OWNER, None, pasted_questions(request.pasted)
        if request.ats != "greenhouse":
            return FROM_NOWHERE, NO_PUBLIC_FORM, ()
        if self.forms is None:
            self.forms = self.form_factory()
        try:
            return FROM_FORM, None, self.forms.read(request.token, request.external_id)
        except FetchError as error:
            # The resume is still tailored: the owner can paste the questions.
            kind = error.kind.value
            log.warning("an application form could not be read: %s", kind)
            return (
                FROM_NOWHERE,
                kind if kind in FORM_ERRORS else ErrorKind.INVALID_RESPONSE.value,
                (),
            )

    def _checked(
        self, answers: Mapping[int, asks.Answer]
    ) -> tuple[dict[int, asks.Answer], str | None]:
        """The second pass over every sentence that code let through."""
        places = [
            (number, place)
            for number, answer in answers.items()
            for place, sentence in enumerate(answer.sentences)
            if sentence.rejected is None
        ]
        verdicts: dict[int, tuple[str, str]] = {}
        cause = None
        checked = places[: asks.MAX_CHECKED]
        if checked:
            request = asks.check_request(
                self.settings.model,
                self.facts,
                [answers[number].sentences[place] for number, place in checked],
            )
            reply, _ = self._call(request, self._reserve(request))
            found = asks.read_check(reply, len(checked))
            if isinstance(found, str):
                self.answers[found] += 1
                cause = found
            else:
                verdicts = found
        sentences = {number: list(answer.sentences) for number, answer in answers.items()}
        for index, (number, place) in enumerate(places, start=1):
            verdict, note = verdicts.get(index, (None, None))
            if verdict != asks.SUPPORTED:
                reason = asks.NOT_CHECKED if verdict is None else asks.NOT_SUPPORTED
                sentences[number][place] = replace(
                    sentences[number][place], rejected=reason, note=note
                )
        return {
            number: asks.Answer(answer.outcome, tuple(sentences[number]))
            for number, answer in answers.items()
        }, cause

    def close(self) -> None:
        self._close(self.forms)

    def summary(self, before: SpendTotals) -> DraftSummary:
        rows = [row for application in self.stored for row in application.questions]
        sentences = [sentence for row in rows for sentence in row.sentences]
        not_made = Counter(application.not_made_cause for application in self.stored)
        categories = Counter(row.question.category for row in rows)
        outcomes = Counter(row.outcome for row in rows)
        rejected = Counter(sentence.rejected for sentence in sentences)
        origins = Counter(application.questions_from for application in self.stored)
        return DraftSummary(
            requests=self.requests,
            already_made=self.already_made,
            made=not_made[None],
            not_made={cause: not_made[cause] for cause in NOT_MADE_CAUSES},
            waiting={cause: self.waiting[cause] for cause in WAITING_CAUSES},
            forms_read=origins[FROM_FORM],
            forms_failed=sum(
                application.questions_error not in (None, NO_PUBLIC_FORM)
                for application in self.stored
            ),
            questions={name: categories[name] for name in CATEGORIES},
            outcomes={name: outcomes[name] for name in OUTCOMES},
            bullets=sum(len(application.bullets or ()) for application in self.stored),
            sentences=len(sentences),
            kept=rejected[None],
            rejected={reason: rejected[reason] for reason in asks.REJECT_REASONS},
            spending=self.spending_receipt(before),
            api_refused=self.api_refused and self.settings.limits.budget > 0,
            request_rejected=self.request_rejected,
        )


def _question_row(number: int, question: Question, answer: asks.Answer | None) -> QuestionRow:
    if answer is None:
        return QuestionRow(number, question, LEFT)
    if not answer.sentences:
        return QuestionRow(number, question, answer.outcome)
    kept = any(sentence.rejected is None for sentence in answer.sentences)
    return QuestionRow(number, question, DRAFTED if kept else REJECTED, answer.sentences)
