"""Drafting applications within the limits (SPEC.md 2.5, 6.5 and 6.6).

The store is the in-memory one, Claude a FakeClaude and the forms scripted:
nothing reaches the network. Every posting, resume line and answer is invented.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

import scenario
from fakes import FakeClaude, MemoryStore, model_reply
from job_ledger.applying import application as asks
from job_ledger.applying import drafts
from job_ledger.applying.drafts import ApplicationRow, DraftSummary
from job_ledger.applying.questions import make_question
from job_ledger.claude.messages import ApiFailure, ApiFailureKind, Usage
from job_ledger.claude.pricing import reserve_usd
from job_ledger.models import ErrorKind, FetchError
from scenario import (
    CUT,
    LABS,
    MAPPED,
    NIGHTLY,
    PASTED,
    PREP_DESCRIPTION,
    FakeForms,
    apply_settings,
    draft_once,
    draft_reply,
    verdicts_reply,
)

ID = scenario.STORY_ID
GOOD = (1, "drafted", [("I built a nightly job in Python.", (NIGHTLY,))])
PROJECT = make_question("Describe a project.", "textarea", required=True)
SALARY = make_question("Expected salary?", "input_text", required=True)


def asked(*numbers: int, questions: Any = PASTED[:1]) -> MemoryStore:
    """A store in which the postings are shortlisted and asked about, in this order."""
    store = MemoryStore()
    for number in numbers:
        store.mark(ID[number], "shortlisted")
        store.ask(ID[number], questions)
    return store


def answers() -> list[Any]:
    return [draft_reply(answers=[GOOD]), verdicts_reply("supported")]


def only(store: MemoryStore) -> ApplicationRow:
    ((_, stored),) = store.applications
    return stored


def waiting(summary: DraftSummary) -> dict[str, int]:
    return {cause: count for cause, count in summary.waiting.items() if count}


def not_made(summary: DraftSummary) -> dict[str, int]:
    return {cause: count for cause, count in summary.not_made.items() if count}


# --- a whole application -------------------------------------------------------------


def test_an_application_keeps_what_passed_and_the_reason_for_what_did_not() -> None:
    store = MemoryStore()
    summary = scenario.application_story(store, store.mark, store.ask)
    made = only(store)
    assert (made.status, made.bullets, made.calls) == ("made", (CUT, NIGHTLY, MAPPED), 2)
    assert made.questions_from == "owner" and made.questions_error is None
    assert [(row.question.category, row.outcome) for row in made.questions] == [
        ("draft", "drafted"),
        ("sensitive", "left"),
        ("work_authorization", "left"),
        ("draft", "no_fact"),
    ]
    assert [item.rejected for item in made.questions[0].sentences] == [
        None,
        "number_not_in_facts",
        "name_not_in_facts",
        "without_fact",
        "not_supported",
    ]
    assert [row.sentences for row in made.questions[1:]] == [(), (), ()]
    assert (summary.sentences, summary.kept, summary.bullets) == (5, 1, 3)
    assert sum(summary.rejected.values()) == 4
    assert {call["purpose"] for call in store.api_calls.values()} == {"applying"}
    assert made.cost == sum(call["cost_usd"] for call in store.api_calls.values())


def test_a_sensitive_question_reaches_no_request() -> None:
    store = asked(1, questions=PASTED)
    claude = FakeClaude([draft_reply(answers=[GOOD]), verdicts_reply("supported")])
    draft_once(store, claude)
    sent = "".join(str((call.system, call.messages)) for _, call in claude.calls)
    assert "Describe a project" in sent
    for private in ("salary", "sponsorship"):
        assert private not in sent


def test_only_sentences_that_code_let_through_are_checked() -> None:
    store = asked(1)
    claude = FakeClaude(
        [
            draft_reply(answers=[(1, "drafted", scenario.STORY_SENTENCES)]),
            verdicts_reply("supported", "supported"),
        ]
    )
    draft_once(store, claude)
    content = claude.create_calls[1].messages[0]["content"]
    assert content.count("<sentence>") == 2
    assert "Kubernetes" not in content and "60%" not in content


def test_a_sentence_without_a_verdict_is_not_kept() -> None:
    store = asked(1)
    two = (1, "drafted", [("I built a nightly job.", (NIGHTLY,)), ("I cut report time.", (CUT,))])
    claude = FakeClaude([draft_reply(answers=[two]), verdicts_reply("supported")])
    summary = draft_once(store, claude)
    assert [item.rejected for item in only(store).questions[0].sentences] == [None, "not_checked"]
    assert only(store).check_cause is None
    assert (summary.kept, summary.rejected["not_checked"]) == (1, 1)


@pytest.mark.parametrize(
    ("reply", "cause"),
    [
        (model_reply(stop_reason="refusal"), "model_refused"),
        (model_reply(stop_reason="max_tokens", text="{"), "output_cut_off"),
        (model_reply(text="{}"), "output_invalid"),
    ],
)
def test_a_second_pass_that_cannot_be_read_rejects_every_sentence(reply: Any, cause: str) -> None:
    store = asked(1)
    summary = draft_once(store, FakeClaude([draft_reply(answers=[GOOD]), reply]))
    made = only(store)
    assert (made.status, made.check_cause) == ("made", cause)
    assert made.questions[0].outcome == "rejected"
    assert made.questions[0].sentences[0].rejected == "not_checked"
    assert summary.kept == 0
    assert made.bullets == (NIGHTLY, CUT), "the resume needs no second pass"


@pytest.mark.parametrize(
    ("reply", "cause"),
    [
        (model_reply(stop_reason="refusal"), "model_refused"),
        (model_reply(stop_reason="max_tokens", text="{"), "output_cut_off"),
        (model_reply(text="{}"), "output_invalid"),
    ],
)
def test_a_draft_that_cannot_be_read_ends_the_application(reply: Any, cause: str) -> None:
    store = asked(1)
    summary = draft_once(store, FakeClaude([reply]))
    made = only(store)
    assert (made.not_made_cause, made.bullets, made.questions, made.calls) == (cause, None, (), 1)
    assert not_made(summary) == {cause: 1}
    assert made.cost > 0


# --- where the questions come from -----------------------------------------------------


def test_the_form_is_read_when_the_owner_pasted_nothing() -> None:
    store = asked(1, questions=None)
    forms = FakeForms({"1": (PROJECT, SALARY)})
    summary = draft_once(store, FakeClaude(answers()), forms)
    assert forms.reads == [("storyco", "1")]
    assert (only(store).questions_from, summary.forms_read, summary.forms_failed) == (
        "greenhouse",
        1,
        0,
    )
    assert [row.outcome for row in only(store).questions] == ["drafted", "left"]
    assert forms.closed


def test_pasted_questions_replace_the_form() -> None:
    forms = FakeForms()
    draft_once(asked(1), FakeClaude(answers()), forms)
    assert (forms.built, forms.reads) == (0, [])


def test_a_form_that_cannot_be_read_still_gets_a_resume() -> None:
    store = asked(1, questions=None)
    forms = FakeForms({"1": FetchError(ErrorKind.NOT_FOUND, "SENTINEL", 404)})
    claude = FakeClaude([draft_reply()])
    summary = draft_once(store, claude, forms)
    made = only(store)
    assert (made.status, made.questions_from, made.questions_error) == ("made", "none", "not_found")
    assert (made.questions, len(claude.create_calls)) == ((), 1), "nothing to check"
    assert (summary.forms_read, summary.forms_failed) == (0, 1)


def test_a_board_that_publishes_no_form_is_not_asked() -> None:
    store = asked(1, questions=None)
    forms = FakeForms()

    def move_to_lever() -> None:
        ((key, row),) = store.boards.items()
        store.boards = {("lever", *key[1:]): row}

    draft_once(store, FakeClaude([draft_reply()]), forms, before=move_to_lever)
    assert only(store).questions_error == "no_public_form"
    assert forms.built == 0


def test_every_error_kind_is_stored_as_one_the_database_knows() -> None:
    for kind in ErrorKind:
        store = asked(1, questions=None)
        forms = FakeForms({"1": FetchError(kind, "Invented.")})
        draft_once(store, FakeClaude([draft_reply()]), forms)
        assert only(store).questions_error in drafts.FORM_ERRORS


# --- which requests are answered -------------------------------------------------------


def test_nothing_is_read_or_sent_without_a_request() -> None:
    store, claude, forms = MemoryStore(), FakeClaude(), FakeForms()
    store.mark(ID[1], "shortlisted")
    summary = draft_once(store, claude, forms)
    assert (summary.requests, claude.calls, forms.built) == (0, [], 0)


def test_a_request_counts_while_interested_and_not_once_the_stage_moves_on() -> None:
    store = asked(1, 2, 3)
    store.mark(ID[1], "oa_todo")
    store.mark(ID[2], "interested")
    store.mark(ID[3], "rejected")
    draft_once(store, FakeClaude(answers()))
    assert only(store).posting_id == ID[2]


def test_a_request_counts_only_while_the_posting_is_shortlisted_or_applied() -> None:
    store = asked(1, 2, 3)
    store.mark(ID[1], "dismissed")
    store.mark(ID[2], "applied")
    store.mark(ID[3], "cleared")
    draft_once(store, FakeClaude(answers()))
    assert only(store).posting_id == ID[2]


def test_a_request_is_answered_once_and_asking_again_makes_a_new_one() -> None:
    store = asked(1)
    draft_once(store, FakeClaude(answers()))
    summary = draft_once(store, FakeClaude(), day=1)
    assert (summary.requests, summary.already_made, summary.made) == (1, 1, 0)
    store.ask(ID[1], PASTED[:1])
    store.ask(ID[1], ("Which tools do you know?",))
    draft_once(store, FakeClaude(answers()), day=2)
    # Only the latest request counts.
    assert [row.request_id for _, row in store.applications] == [1, 3]
    assert store.applications[1][1].questions[0].question.label == "Which tools do you know?"


def test_an_application_the_database_refuses_is_paid_for_once_and_holds_up_no_other(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = asked(1, 2)
    record = store.record_application

    def refuse(run_id: int, application: ApplicationRow) -> int:
        if application.posting_id == ID[1] and application.questions:
            raise drafts.RowRefused("CheckViolation")
        return record(run_id, application)

    monkeypatch.setattr(store, "record_application", refuse)
    with caplog.at_level(logging.INFO):
        summary = draft_once(store, FakeClaude(answers() * 2))
    assert (summary.made, not_made(summary)) == (1, {"output_invalid": 1})
    first, second = (application for _, application in store.applications)
    assert (first.posting_id, first.status, first.questions) == (ID[1], "not_made", ())
    assert first.calls == 2 and first.cost > 0, "what it cost is still told"
    assert (second.posting_id, second.status) == (ID[2], "made")
    assert "an application could not be stored: CheckViolation" in caplog.text
    # The next day neither is asked for again.
    again = draft_once(store, FakeClaude(), day=1)
    assert (again.already_made, again.made) == (2, 0)


def test_the_oldest_request_goes_first_and_one_reader_serves_the_run() -> None:
    store = asked(3, 1, questions=None)
    forms = FakeForms({"1": (PROJECT,), "3": (PROJECT,)})
    draft_once(store, FakeClaude(answers() * 2), forms)
    assert [row.posting_id for _, row in store.applications] == [ID[3], ID[1]]
    assert forms.built == 1


def test_a_closed_posting_and_one_without_text_get_no_call() -> None:
    store = asked(1, 2)
    empty = scenario.intern(2, description_text="  ")
    claude, forms = FakeClaude(), FakeForms()
    # Posting 1 is read once, before it is asked about, and is then gone.
    held = MemoryStore()
    listed = scenario.intern(1, description_text=PREP_DESCRIPTION)
    draft_once(held, claude, forms, postings=[listed, empty])
    held.owner_statuses, held.asked = store.owner_statuses, store.asked
    summary = draft_once(held, claude, forms, postings=[empty], day=1)
    assert not_made(summary) == {"posting_closed": 1, "no_posting_text": 1}
    assert (claude.calls, forms.built) == ([], 0)


# --- the limits ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "cause"),
    [
        ("CLAUDE_MONTHLY_BUDGET_USD", "monthly_budget_reached"),
        ("APPLY_RUN_CAP_USD", "cap_reached"),
    ],
)
def test_a_budget_or_cap_of_zero_reads_and_sends_nothing(name: str, cause: str) -> None:
    claude, forms = FakeClaude(), FakeForms()
    store = asked(1, 2, questions=None)
    summary = draft_once(store, claude, forms, settings=apply_settings(**{name: "0"}))
    assert waiting(summary) == {cause: 2}
    assert (claude.calls, forms.built, store.applications) == ([], 0, [])


def whole(count: int = 5_000) -> Decimal:
    """The most one application can cost, at FakeClaude's count."""
    model = "claude-opus-5-5"
    return reserve_usd(model, count, asks.DRAFT_MAX_TOKENS) + reserve_usd(
        model, asks.CHECK_INPUT_BOUND, asks.CHECK_MAX_TOKENS
    )


def test_an_application_starts_only_if_all_of_it_fits() -> None:
    # The worked example of SPEC.md, section 6.6.
    assert whole() == Decimal("0.555")
    settings = apply_settings()
    fits = replace(settings, limits=replace(settings.limits, run_cap=whole()))
    store = asked(1)
    draft_once(store, FakeClaude(answers()), settings=fits)
    assert only(store).status == "made"
    short = replace(
        settings, limits=replace(settings.limits, run_cap=whole() - Decimal("0.000001"))
    )
    store, claude = asked(1), FakeClaude()
    summary = draft_once(store, claude, settings=short)
    # No run could afford it, so its request is answered with the reason.
    assert not_made(summary) == {"cap_reached": 1}
    assert (claude.create_calls, only(store).cost) == ([], 0)


def test_an_application_past_what_is_left_waits_for_the_next_run() -> None:
    settings = apply_settings()
    cap = replace(settings, limits=replace(settings.limits, run_cap=whole() + Decimal("0.01")))
    store = asked(1, 2)
    summary = draft_once(store, FakeClaude(answers()), settings=cap)
    assert (summary.made, waiting(summary)) == (1, {"cap_reached": 1})
    draft_once(store, FakeClaude(answers()), settings=cap, day=1)
    assert [row.posting_id for _, row in store.applications] == [ID[1], ID[2]]


def test_a_form_without_a_question_to_draft_reserves_the_draft_alone() -> None:
    settings = apply_settings()
    alone = reserve_usd("claude-opus-5-5", 5_000, asks.DRAFT_MAX_TOKENS)
    cap = replace(settings, limits=replace(settings.limits, run_cap=alone))
    store = asked(1, questions=PASTED[1:2])
    claude = FakeClaude([draft_reply()])
    draft_once(store, claude, settings=cap)
    assert only(store).status == "made"
    assert [row.outcome for row in only(store).questions] == ["left"]


def test_what_the_run_already_spent_counts_against_the_budget() -> None:
    store = asked(1)
    draft_once(store, FakeClaude(answers()))
    spent = sum(call["cost_usd"] for call in store.api_calls.values())
    store.ask(ID[1], PASTED[:1])
    settings = apply_settings()
    budget = replace(settings.limits, budget=spent + whole() - Decimal("0.000001"))
    summary = draft_once(store, FakeClaude(), settings=replace(settings, limits=budget), day=1)
    assert waiting(summary) == {"monthly_budget_reached": 1}


def test_no_application_starts_after_the_time_limit() -> None:
    ticks = iter([0.0, 1.0, drafts.TIME_LIMIT.total_seconds()])
    store = asked(1, 2)
    summary = draft_once(store, FakeClaude(answers()), clock=lambda: next(ticks))
    assert (summary.made, waiting(summary)) == (1, {"time_limit_reached": 1})


# --- the API's failures ----------------------------------------------------------------------


def unavailable() -> ApiFailure:
    return ApiFailure(ApiFailureKind.UNAVAILABLE, http_status=529)


def test_a_call_the_api_did_not_answer_is_made_again() -> None:
    pauses: list[float] = []
    store = asked(1)
    draft, check = answers()
    claude = FakeClaude([unavailable(), draft, unavailable(), check])
    summary = draft_once(store, claude, sleep=pauses.append)
    assert (summary.made, pauses, only(store).calls) == (1, [5.0, 5.0], 4)


def test_three_failures_in_a_row_leave_every_application_waiting() -> None:
    store = asked(1, 2)
    summary = draft_once(store, FakeClaude([unavailable()] * 3))
    assert waiting(summary) == {"api_unavailable": 2}
    assert store.applications == []


@pytest.mark.parametrize("kind", ["no_api_credit", "request_rejected"])
def test_a_refused_call_stops_the_run_and_stores_nothing(kind: str) -> None:
    store = asked(1, 2)
    claude = FakeClaude([ApiFailure(ApiFailureKind(kind), http_status=400)])
    summary = draft_once(store, claude)
    assert sum(waiting(summary).values()) == 2
    assert (store.applications, len(claude.create_calls)) == ([], 1)
    assert summary.request_rejected == (kind == "request_rejected")
    assert summary.api_refused == (kind == "no_api_credit")


def test_a_call_over_its_reserve_stops_every_later_call() -> None:
    store = asked(1, 2)
    huge = replace(draft_reply(answers=[GOOD]), usage=Usage(output_tokens=100_000))
    claude = FakeClaude([huge])
    summary = draft_once(store, claude)
    assert (len(claude.create_calls), store.applications) == (1, [])
    assert summary.spending is not None and summary.spending.reserve_exceeded == 1


def test_the_form_reader_is_closed_when_the_store_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    store, forms = asked(1, questions=None), FakeForms({"1": (PROJECT,)})

    def fail(run_id: int, application: Any) -> int:
        raise RuntimeError("invented")

    monkeypatch.setattr(store, "record_application", fail)
    with pytest.raises(RuntimeError, match="invented"):
        draft_once(store, FakeClaude(answers()), forms)
    assert forms.closed


# --- privacy ------------------------------------------------------------------------------------


def test_logs_and_reprs_hold_no_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    store = MemoryStore()
    summary = scenario.application_story(store, store.mark, store.ask)
    store.ask(ID[1], None)
    (request,) = store.application_requests()
    draft_once(
        store,
        FakeClaude([draft_reply()]),
        FakeForms({"1": FetchError(ErrorKind.NETWORK, "SENTINEL")}),
        day=1,
    )
    seen = caplog.text + repr((summary, only_first(store), request, apply_settings()))
    for private in (
        "Sample Labs",
        "nightly",
        "salary",
        "Describe",
        "hikers",
        "storyco/",
        "SENTINEL",
    ):
        assert private not in seen
    assert "test-key" not in seen
    assert LABS


def only_first(store: MemoryStore) -> ApplicationRow:
    return store.applications[0][1]
