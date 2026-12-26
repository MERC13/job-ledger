"""Deciding open postings: the free rules, then Claude within the limits (SPEC.md 2.2 and 6.5).

The store is the in-memory one and Claude is a FakeClaude: nothing reaches the
network. Every posting, profile, preference, key and answer here is invented.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

import scenario
from fakes import (
    EXAMPLE_USAGE,
    START,
    CountingClient,
    FakeClaude,
    FakeSource,
    FakeTime,
    MemoryStore,
    model_reply,
)
from job_ledger.claude.budget import month_start
from job_ledger.claude.messages import ApiFailure, ApiFailureKind, ModelReply, ModelRequest, Usage
from job_ledger.discovery.discovery import run_discovery
from job_ledger.discovery.results import RunReport
from job_ledger.errors import ConfigError
from job_ledger.matching.decide import NOT_DECIDED_CAUSES, DecisionSummary, run_decisions
from job_ledger.matching.matcher import MAX_DESCRIPTION_CHARS, PREFERRED_LOCATION
from job_ledger.matching.settings import MatchSettings, settings_from_env
from job_ledger.models import Posting
from job_ledger.report import report

ID = scenario.STORY_ID
intern = scenario.intern
story_settings = scenario.story_settings

# SPEC.md 6.5's worked example: the usage of its three calls.
SECOND_USAGE = Usage(input_tokens=2_200, cache_read=3_000, output_tokens=450)
CUT_OFF_USAGE = Usage(input_tokens=1_500, cache_read=3_000, output_tokens=4_000)


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class Desk:
    """One board in a store, read and decided once a day."""

    def __init__(self, postings: Sequence[Posting] = (), *, store: Any = None) -> None:
        self.store = MemoryStore() if store is None else store
        self.source = FakeSource(boards={"storyco": list(postings)})
        self.day = 0
        # The key each transport was built with.
        self.keys: list[str] = []
        self.report: RunReport | None = None

    def set_postings(self, postings: Sequence[Posting]) -> None:
        self.source.boards["storyco"] = list(postings)

    def run(
        self,
        settings: MatchSettings,
        claude: Any = None,
        *,
        triggered_by: str = "schedule",
        clock: Any = None,
    ) -> DecisionSummary:
        claude = FakeClaude() if claude is None else claude
        moment = START + timedelta(days=self.day)
        self.day += 1
        summaries: list[DecisionSummary] = []

        def factory(key: str) -> Any:
            self.keys.append(key)
            return claude

        def decide(run_id: int) -> None:
            options = {} if clock is None else {"clock": clock}
            summaries.append(
                run_decisions(
                    store=self.store,
                    run_id=run_id,
                    settings=settings,
                    transport_factory=factory,
                    now=lambda: moment,
                    **options,
                )
            )

        self.report = run_discovery(
            [scenario.DECIDED],
            client=CountingClient(),
            store=self.store,
            now=lambda: moment,
            triggered_by=triggered_by,
            code_version="test",
            request_cap=22,
            adapters={"greenhouse": self.source.adapter()},
            read_floor=timedelta(0),
            before_finish=decide,
        )
        (summary,) = summaries
        return summary

    def current(self, number: int) -> dict[str, Any]:
        return self.store.current_decisions()[ID[number]]

    def outcome(self, number: int) -> tuple[str, str | None]:
        row = self.current(number)
        return row["outcome"], row["cause"] or row["rule_name"] or row["decided_by"]

    def rows(self, number: int) -> int:
        return len(self.store.decisions_of(ID[number]))


def interns(*numbers: int) -> list[Posting]:
    return [intern(number) for number in numbers]


def seed_call(
    store: MemoryStore, cost: str, *, purpose: str = "matching", days_ago: float = 10
) -> None:
    """A finished call stored before the first run, at START less ``days_ago``."""
    call_id = store.start_api_call(
        0,
        purpose=purpose,
        model="claude-opus-5-5",
        started_at=START - timedelta(days=days_ago),
        reserved_usd=Decimal(cost),
    )
    store.finish_api_call(
        call_id,
        finished_at=START - timedelta(days=days_ago),
        cost_usd=Decimal(cost),
        usage=None,
        stop_reason="end_turn",
        refusal_category=None,
        error_kind=None,
        http_status=None,
        request_id=None,
        decision=None,
        matcher_version="",
        run_id=0,
    )


def failure(kind: ApiFailureKind, status: int | None = None) -> ApiFailure:
    return ApiFailure(kind, http_status=status, request_id="req_test", error_type="TestError")


# --- One outcome for every open posting ------------------------------------------


def test_every_open_posting_ends_the_run_with_exactly_one_current_outcome() -> None:
    desk = Desk(
        [
            intern(1),
            intern(2, title="Senior Software Engineer", description_text="Build things."),
            intern(3, description_text=""),
            intern(4, location="London, UK", locations=("London, UK",)),
            intern(5),
            intern(6),
        ]
    )
    claude = FakeClaude([model_reply("match"), model_reply("no_match", "level")])
    summary = desk.run(story_settings(MATCH_RUN_CAP_USD="0.15"), claude)

    assert {row["posting_id"] for row in desk.store.decisions} == desk.store.listed_open_ids()
    assert [desk.outcome(n) for n in range(1, 7)] == [
        ("match", "model"),
        ("no_match", "not_a_student_role"),
        ("not_decided", "no_description"),
        ("no_match", "outside_country"),
        ("no_match", "model"),
        ("not_decided", "cap_reached"),
    ]
    assert (summary.open_total, summary.open_with_outcome) == (6, 6)
    assert summary.candidates == 6
    assert summary.by_rule == {
        "not_a_student_role": 1,
        "title_outside_roles": 0,
        "outside_country": 1,
    }
    assert (summary.match, summary.no_match) == (1, 1)
    assert {k: v for k, v in summary.not_decided.items() if v} == {
        "cap_reached": 1,
        "no_description": 1,
    }
    assert list(summary.not_decided) == list(NOT_DECIDED_CAUSES)
    assert summary.candidates == (
        sum(summary.by_rule.values())
        + summary.match
        + summary.no_match
        + sum(summary.not_decided.values())
    )
    assert summary.rows_written == 6
    assert summary.waiting_after_run["cap_reached"] == 1
    # The model's answer and the code's own tag; the rules' fixed reason.
    assert desk.current(1)["tags"] == [PREFERRED_LOCATION]
    assert desk.current(1)["reason_category"] == "fits"
    assert desk.current(2)["reason"].startswith("Not a student role")
    assert desk.current(4)["tags"] == []
    # Two calls, each stored with its reserve and completed from its usage.
    calls = list(desk.store.api_calls.values())
    assert [(c["reserved_usd"], c["cost_usd"]) for c in calls] == [
        (Decimal("0.115"), Decimal("0.0342")),
    ] * 2
    assert [desk.current(n)["api_call_id"] for n in (1, 5)] == [1, 2]
    assert len(claude.count_calls) == 3, "the sixth posting was counted, then deferred"


def test_the_free_rules_make_no_call_and_build_no_client() -> None:
    desk = Desk(
        [
            intern(1, title="Senior Software Engineer", description_text="Build things."),
            intern(2, location="Paris, France", locations=("Paris, France",)),
            intern(3, description_text="\n"),
        ]
    )
    claude = FakeClaude()
    summary = desk.run(story_settings(), claude)
    assert claude.calls == []
    assert desk.keys == [], "no client is built without a call to make"
    assert sum(summary.by_rule.values()) == 2
    assert summary.not_decided["no_description"] == 1
    assert summary.spending is not None and summary.spending.calls == 0


def test_the_key_reaches_the_transport_and_the_transport_is_closed() -> None:
    class ClosingClaude(FakeClaude):
        closed = False

        def close(self) -> None:
            self.closed = True

    desk = Desk(interns(1))
    claude = ClosingClaude([model_reply()])
    desk.run(story_settings(ANTHROPIC_API_KEY="  test-key-2  "), claude)
    assert desk.keys == ["test-key-2"]
    assert claude.closed


# --- Order (A16) ------------------------------------------------------------------


def test_the_queue_puts_this_runs_events_first_and_failed_answers_last() -> None:
    store = MemoryStore()
    queues = scenario.decision_story(store)
    assert [scenario.queue_of(queue) for queue in queues] == scenario.EXPECTED_QUEUES
    # Posting 4 matched on day 1 and did not change, so it is not decided again.
    assert len(store.decisions_of(ID[4])) == 1
    # Every model call wrote its own row; posting 7 kept its one free row.
    assert [len(store.decisions_of(ID[n])) for n in (1, 2, 3, 5, 7)] == [2, 2, 2, 1, 1]


# --- The run cap ------------------------------------------------------------------


def test_the_worked_example_of_spec_6_5() -> None:
    desk = Desk(interns(*range(1, 8)))
    claude = FakeClaude(
        [
            model_reply("match", usage=EXAMPLE_USAGE),
            model_reply("no_match", "term", usage=SECOND_USAGE),
            model_reply(stop_reason="max_tokens", usage=CUT_OFF_USAGE),
        ]
    )
    summary = desk.run(story_settings(MATCH_RUN_CAP_USD="0.20"), claude)
    receipt = summary.spending
    assert receipt is not None
    assert (receipt.calls, receipt.token_counts) == (3, 3)
    assert (
        receipt.input_tokens,
        receipt.output_tokens,
        receipt.cache_write_tokens,
        receipt.cache_read_tokens,
    ) == (5_500, 5_050, 3_000, 6_000)
    assert receipt.cost == Decimal("0.1392")
    assert receipt.run_cap == Decimal("0.20")
    assert (receipt.deferred_by_cap, receipt.refusals, receipt.cut_off) == (4, 0, 1)
    assert (receipt.reserve_exceeded, receipt.stopped) == (0, "cap_reached")
    costs = [call["cost_usd"] for call in desk.store.api_calls.values()]
    assert costs == [Decimal("0.0342"), Decimal("0.0184"), Decimal("0.0866")]
    assert [desk.outcome(n)[1] for n in range(3, 8)] == ["output_cut_off"] + ["cap_reached"] * 4


def test_an_oversized_posting_is_skipped_and_the_run_goes_on() -> None:
    huge = "Build the example service. " + "x" * MAX_DESCRIPTION_CHARS
    desk = Desk([intern(1, description_text=huge), intern(2)])
    claude = FakeClaude([model_reply()])
    summary = desk.run(story_settings(), claude)
    assert desk.outcome(1) == ("not_decided", "cap_reached")
    assert desk.outcome(2) == ("match", "model")
    assert len(claude.calls) == 2, "the oversized posting was not even counted"
    assert summary.spending is not None and summary.spending.stopped is None


def test_a_posting_whose_reserve_alone_is_over_the_cap_is_skipped() -> None:
    desk = Desk(interns(1, 2))
    # 50,000 counted tokens reserve $0.34 on Opus, more than a $0.20 run may spend.
    claude = FakeClaude([model_reply()], counts=[50_000, 5_000])
    summary = desk.run(story_settings(MATCH_RUN_CAP_USD="0.20"), claude)
    assert [desk.outcome(n) for n in (1, 2)] == [("not_decided", "cap_reached"), ("match", "model")]
    assert summary.spending is not None and summary.spending.stopped is None


@pytest.mark.parametrize(
    ("environ", "cause"),
    [
        ({"CLAUDE_MONTHLY_BUDGET_USD": ""}, "monthly_budget_reached"),
        ({"CLAUDE_MONTHLY_BUDGET_USD": "0"}, "monthly_budget_reached"),
        ({"MATCH_RUN_CAP_USD": "0.00"}, "cap_reached"),
    ],
)
def test_no_budget_or_a_zero_cap_makes_no_request_at_all(
    environ: dict[str, str], cause: str
) -> None:
    desk = Desk(
        [*interns(1, 2, 3), intern(4, title="Account Manager", description_text="Sell things.")]
    )
    claude = FakeClaude()
    summary = desk.run(story_settings(**environ), claude)
    assert claude.calls == [], "not even a token count"
    assert desk.keys == []
    assert [desk.outcome(n) for n in (1, 2, 3)] == [("not_decided", cause)] * 3
    assert desk.outcome(4) == ("no_match", "not_a_student_role"), "the rules still run"
    assert summary.spending is not None and summary.spending.stopped == cause


def test_an_unset_budget_needs_no_key() -> None:
    settings = story_settings(CLAUDE_MONTHLY_BUDGET_USD="", ANTHROPIC_API_KEY="")
    assert settings.api_key is None
    assert settings.limits.budget == 0


# --- The 31-day budget and the matching share --------------------------------------


def test_the_matching_share_stops_matching_before_the_budget_does() -> None:
    desk = Desk(interns(1, 2))
    seed_call(desk.store, "16.58")
    seed_call(desk.store, "0.05", purpose="prep")
    claude = FakeClaude()
    summary = desk.run(story_settings(), claude)
    # 16.63 + 0.115 is within the $35 budget. Both postings were there on the first
    # read, so they may use $16.67 of the $25 share, and 16.58 + 0.115 is over it.
    assert len(claude.count_calls) == 1 and claude.create_calls == []
    assert [desk.outcome(n)[1] for n in (1, 2)] == ["matching_share_reached"] * 2
    receipt = summary.spending
    assert receipt is not None
    assert (receipt.window_total, receipt.window_matching) == (Decimal("16.63"), Decimal("16.58"))
    assert receipt.window_calls == 2
    assert (receipt.share, receipt.kept_for_new) == (Decimal("25"), Decimal("8.33"))


def test_calls_before_the_budgets_start_date_are_not_counted() -> None:
    desk = Desk(interns(1))
    seed_call(desk.store, "34.95")
    (call,) = desk.store.api_calls.values()
    # The start itself is not counted, as with the 31 days' own.
    since = call["started_at"].isoformat()
    claude = FakeClaude([model_reply()])
    summary = desk.run(story_settings(CLAUDE_BUDGET_SINCE=since), claude)
    assert len(claude.create_calls) == 1
    receipt = summary.spending
    assert receipt is not None
    assert (receipt.window_from, receipt.window_calls) == (call["started_at"], 1)
    assert receipt.window_total == receipt.cost


def test_new_postings_are_judged_when_the_backlog_has_used_its_part() -> None:
    desk = Desk(interns(1, 2))
    seed_call(desk.store, "16.60")
    claude = FakeClaude()
    desk.run(story_settings(), claude)
    # 16.60 + 0.08 is over $16.67 already, so not even the tokens are counted.
    assert claude.calls == []
    assert [desk.outcome(n)[1] for n in (1, 2)] == ["matching_share_reached"] * 2
    # 3 and 4 are new the next day: they may use the third that was kept.
    desk.set_postings(interns(1, 2, 3, 4))
    claude = FakeClaude([model_reply(), model_reply("no_match", "level")])
    summary = desk.run(story_settings(), claude)
    assert len(claude.create_calls) == 2
    assert {desk.outcome(n)[0] for n in (3, 4)} == {"match", "no_match"}
    assert [desk.outcome(n)[1] for n in (1, 2)] == ["matching_share_reached"] * 2
    assert summary.spending is not None
    assert summary.spending.stopped == "matching_share_reached"


def test_the_whole_share_binds_new_postings_too() -> None:
    desk = Desk(interns(1))
    seed_call(desk.store, "24.90")
    desk.run(story_settings(), FakeClaude())
    desk.set_postings(interns(1, 2))
    claude = FakeClaude()
    desk.run(story_settings(), claude)
    # 24.90 + 0.08 fits, so the tokens are counted; 24.90 + 0.115 does not.
    assert len(claude.count_calls) == 1 and claude.create_calls == []
    assert desk.outcome(2) == ("not_decided", "matching_share_reached")


def test_a_new_posting_that_was_not_judged_stays_new() -> None:
    desk = Desk(interns(1))
    seed_call(desk.store, "16.60")
    desk.run(story_settings(), FakeClaude())
    desk.set_postings(interns(1, 2))
    down = [ApiFailure(ApiFailureKind.UNAVAILABLE, http_status=529)]
    desk.run(story_settings(), FakeClaude(down))
    assert desk.outcome(2) == ("not_decided", "api_unavailable")
    # The day after, no event names it, and it still may use what is kept.
    claude = FakeClaude([model_reply()])
    desk.run(story_settings(), claude)
    assert desk.outcome(2) == ("match", "model")
    assert desk.outcome(1) == ("not_decided", "matching_share_reached")


def test_the_budget_is_checked_before_the_share() -> None:
    desk = Desk(interns(1, 2))
    seed_call(desk.store, "34.90", purpose="prep")
    claude = FakeClaude()
    desk.run(story_settings(), claude)
    assert [desk.outcome(n)[1] for n in (1, 2)] == ["monthly_budget_reached"] * 2


def test_spending_older_than_31_days_no_longer_counts() -> None:
    desk = Desk(interns(1))
    seed_call(desk.store, "34.90", days_ago=31)
    summary = desk.run(story_settings(), FakeClaude([model_reply()]))
    assert desk.outcome(1) == ("match", "model")
    assert summary.spending is not None
    assert summary.spending.window_total == Decimal("0.0342")
    assert summary.spending.month_from == START.replace(day=1, hour=0, minute=0)


def test_a_second_run_started_by_hand_sees_the_first_runs_spending() -> None:
    desk = Desk(interns(1, 2))
    budget = story_settings(CLAUDE_MONTHLY_BUDGET_USD="0.18")
    first = FakeClaude([model_reply()])
    desk.run(budget, first)
    assert desk.outcome(1) == ("match", "model")
    assert desk.outcome(2) == ("not_decided", "matching_share_reached")
    second = FakeClaude()
    summary = desk.run(budget, second, triggered_by="manual")
    # 0.0342 already spent: a second reserve of 0.115 would cross $0.12, the two
    # thirds of $0.18 that a waiting posting may use.
    assert second.create_calls == []
    assert summary.spending is not None
    assert summary.spending.window_total == Decimal("0.0342")


def test_a_call_that_died_counts_at_its_reserve_in_the_next_run() -> None:
    desk = Desk(interns(1))
    with pytest.raises(RuntimeError):
        desk.run(story_settings(), FakeClaude([RuntimeError("the process died")]))
    (call,) = desk.store.api_calls.values()
    assert (call["finished_at"], call["cost_usd"], call["reserved_usd"]) == (
        None,
        None,
        Decimal("0.115"),
    )
    assert desk.store.runs[1]["status"] == "failed"
    claude = FakeClaude()
    summary = desk.run(story_settings(CLAUDE_MONTHLY_BUDGET_USD="0.12"), claude)
    assert claude.calls == [], "0.115 is counted, so not even 0.08 more fits in $0.12"
    assert summary.spending is not None
    assert summary.spending.window_total == Decimal("0.115")


# --- API answers (plan 3.7) ---------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "status", "cause", "refused", "rejected"),
    [
        (ApiFailureKind.NO_API_CREDIT, 402, "no_api_credit", True, False),
        (ApiFailureKind.CONSOLE_LIMIT_REACHED, 400, "console_limit_reached", True, False),
        (ApiFailureKind.CONSOLE_LIMIT_REACHED, 429, "console_limit_reached", True, False),
        (ApiFailureKind.KEY_REFUSED, 401, "api_unavailable", True, False),
        (ApiFailureKind.REQUEST_REJECTED, 400, "api_unavailable", False, True),
    ],
)
def test_a_refused_call_stops_every_later_call(
    kind: ApiFailureKind, status: int, cause: str, refused: bool, rejected: bool
) -> None:
    desk = Desk(interns(1, 2, 3, 4))
    claude = FakeClaude([model_reply(), failure(kind, status)])
    summary = desk.run(story_settings(), claude)
    assert len(claude.create_calls) == 2 and len(claude.count_calls) == 2
    assert desk.outcome(1) == ("match", "model")
    assert [desk.outcome(n) for n in (2, 3, 4)] == [("not_decided", cause)] * 3
    assert (summary.api_refused, summary.request_rejected) == (refused, rejected)
    assert summary.spending is not None and summary.spending.stopped == kind.value
    failed = desk.store.api_calls[2]
    assert (failed["error_kind"], failed["http_status"], failed["cost_usd"]) == (
        kind.value,
        status,
        Decimal(0),
    )
    assert failed["stop_reason"] is None
    assert desk.current(2)["api_call_id"] == 2


def test_a_failed_token_count_is_treated_like_a_failed_call() -> None:
    desk = Desk(interns(1, 2))
    claude = FakeClaude(counts=[failure(ApiFailureKind.NO_API_CREDIT, 402)])
    summary = desk.run(story_settings(), claude)
    assert len(claude.calls) == 1
    assert desk.store.api_calls == {}, "a count is free and stores no call"
    assert [desk.outcome(n)[1] for n in (1, 2)] == ["no_api_credit"] * 2
    assert summary.api_refused


def test_three_unavailable_answers_in_a_row_stop_the_calls() -> None:
    desk = Desk(interns(1, 2, 3, 4, 5))
    unavailable = ApiFailureKind.UNAVAILABLE
    claude = FakeClaude(
        [failure(unavailable, 529), failure(unavailable, 500), failure(unavailable)]
    )
    summary = desk.run(story_settings(), claude)
    assert len(claude.create_calls) == 3
    assert [desk.outcome(n)[1] for n in range(1, 6)] == ["api_unavailable"] * 5
    assert not summary.api_refused and not summary.request_rejected
    receipt = summary.spending
    assert receipt is not None
    assert (receipt.unavailable, receipt.stopped) == (3, "api_unavailable")
    # An answer with a status was not billed; a request with no answer may have been.
    assert [call["cost_usd"] for call in desk.store.api_calls.values()] == [
        Decimal(0),
        Decimal(0),
        Decimal("0.115"),
    ]
    assert receipt.cost == Decimal("0.115")


def test_an_answer_between_unavailable_ones_starts_the_count_again() -> None:
    desk = Desk(interns(1, 2, 3, 4, 5))
    unavailable = failure(ApiFailureKind.UNAVAILABLE, 529)
    claude = FakeClaude([unavailable, unavailable, model_reply(), unavailable, unavailable])
    summary = desk.run(story_settings(), claude)
    assert len(claude.create_calls) == 5
    assert summary.spending is not None and summary.spending.stopped is None


def test_a_call_that_costs_more_than_its_reserve_stops_the_calls() -> None:
    desk = Desk(interns(1, 2))
    # One counted token reserves $0.090005; this answer costs $0.12.
    costly = Usage(input_tokens=10_000, output_tokens=4_000)
    claude = FakeClaude([model_reply(usage=costly)], counts=1)
    summary = desk.run(story_settings(), claude)
    assert desk.outcome(1) == ("match", "model")
    assert desk.outcome(2) == ("not_decided", "cap_reached")
    receipt = summary.spending
    assert receipt is not None
    assert (receipt.reserve_exceeded, receipt.stopped) == (1, "reserve_exceeded")


@pytest.mark.parametrize(
    ("reply", "cause"),
    [
        (model_reply(stop_reason="refusal", refusal_category="cyber"), "model_refused"),
        (model_reply(stop_reason="max_tokens"), "output_cut_off"),
        (model_reply(text='{"outcome": "match"}'), "output_invalid"),
    ],
)
def test_an_answer_that_decides_nothing_is_stored_with_its_call(
    reply: ModelReply, cause: str
) -> None:
    desk = Desk(interns(1))
    summary = desk.run(story_settings(), FakeClaude([reply]))
    assert desk.outcome(1) == ("not_decided", cause)
    (call,) = desk.store.api_calls.values()
    assert call["stop_reason"] == reply.stop_reason
    assert call["refusal_category"] == reply.refusal_category
    assert call["error_kind"] is None
    assert summary.not_decided[cause] == 1
    # Every model call writes its own row, even with the same cause.
    desk.run(story_settings(), FakeClaude([reply]))
    assert desk.rows(1) == 2


def test_the_time_limit_stops_the_calls() -> None:
    time = FakeTime()

    class SlowClaude(FakeClaude):
        def create(self, request: ModelRequest) -> ModelReply:
            time.advance(11 * 60)
            return super().create(request)

    desk = Desk(interns(1, 2, 3))
    claude = SlowClaude([model_reply(), model_reply()])
    summary = desk.run(story_settings(), claude, clock=time.clock)
    assert [desk.outcome(n)[1] for n in (1, 2, 3)] == ["model", "model", "time_limit_reached"]
    assert summary.spending is not None and summary.spending.stopped == "time_limit_reached"


# --- When a posting is decided again ------------------------------------------------


def test_a_repeated_free_cause_writes_no_new_row_but_a_new_cause_does() -> None:
    desk = Desk(interns(1, 2))
    no_budget = story_settings(CLAUDE_MONTHLY_BUDGET_USD="0")
    first = desk.run(no_budget)
    assert first.rows_written == 2
    again = desk.run(no_budget)
    assert again.rows_written == 0
    assert again.not_decided["monthly_budget_reached"] == 2, "repeats are still counted"
    assert again.waiting_after_run["monthly_budget_reached"] == 2
    assert [desk.rows(n) for n in (1, 2)] == [1, 1]
    capped = desk.run(story_settings(MATCH_RUN_CAP_USD="0"))
    assert capped.rows_written == 2
    assert [desk.outcome(n)[1] for n in (1, 2)] == ["cap_reached"] * 2
    # The same cause under a new matcher version: a new row for each, naming it.
    sonnet = {"CLAUDE_MODEL": "claude-sonnet-5-5", "MATCH_RUN_CAP_USD": "0"}
    desk.run(story_settings(**sonnet))
    assert [desk.rows(n) for n in (1, 2)] == [3, 3]
    assert len({desk.current(n)["matcher_version"] for n in (1, 2)}) == 1
    assert (
        desk.current(1)["matcher_version"] != desk.store.decisions_of(ID[1])[-2]["matcher_version"]
    )
    # The same cause after a change: a new row that points at the change.
    before = desk.current(2)["seen_event_id"]
    desk.set_postings([intern(1), intern(2, description_text="Rewritten for summer 2027.")])
    changed = desk.run(story_settings(**sonnet))
    assert changed.rows_written == 1
    assert [desk.rows(n) for n in (1, 2)] == [3, 4]
    assert desk.current(2)["seen_event_id"] > before
    # The same cause after a fingerprint refresh, which records no event: a new
    # row with the new fingerprint.
    old_hash = "0:" + desk.store.postings[ID[1]]["content_hash"].partition(":")[2]
    desk.store.postings[ID[1]]["content_hash"] = old_hash
    desk.store.decisions_of(ID[1])[-1]["content_hash"] = old_hash
    refreshed = desk.run(story_settings(**sonnet))
    assert refreshed.rows_written == 1
    assert desk.store.events_of(ID[1]) == ["first_seen"]
    assert desk.current(1)["content_hash"] == desk.store.postings[ID[1]]["content_hash"]
    assert desk.current(1)["content_hash"].startswith("1:")
    # The same cause after a close and a reopen with the same text: a new row
    # that points at the reopening.
    rewritten = intern(2, description_text="Rewritten for summer 2027.")
    desk.set_postings([intern(1)])
    desk.run(story_settings(**sonnet))
    closed_at = desk.rows(2)
    desk.set_postings([intern(1), rewritten])
    reopened = desk.run(story_settings(**sonnet))
    assert desk.store.events_of(ID[2])[-1] == "reopened"
    assert reopened.rows_written == 1
    assert desk.rows(2) == closed_at + 1
    assert desk.current(2)["seen_event_id"] > desk.store.decisions_of(ID[2])[-2]["seen_event_id"]
    assert desk.current(2)["content_hash"] == desk.store.decisions_of(ID[2])[-2]["content_hash"]


class CutsOffOne(FakeClaude):
    """Cuts off every answer about posting 1 and matches the rest."""

    def create(self, request: ModelRequest) -> ModelReply:
        self.calls.append(("create", request))
        if "SENTINEL-CUT-OFF" in json.dumps([dict(message) for message in request.messages]):
            return model_reply(stop_reason="max_tokens", usage=CUT_OFF_USAGE)
        return model_reply("match")


def test_a_failed_answer_stays_last_while_a_limit_defers_it() -> None:
    # Plan 3.5: a posting whose answer keeps failing does not take each run's
    # cap first. A deferral by the cap must not hide the failure.
    desk = Desk(
        [
            intern(
                1, description_text="Build the example service in summer 2027. SENTINEL-CUT-OFF"
            ),
            *(intern(n, vendor_date=START - timedelta(days=n)) for n in (2, 3, 4, 5)),
        ]
    )
    # A 0.115 reserve fits a 0.12 cap once: one call per run.
    one_call = story_settings(MATCH_RUN_CAP_USD="0.12")
    first = desk.run(one_call, CutsOffOne())
    assert desk.outcome(1) == ("not_decided", "output_cut_off")
    assert first.not_decided["cap_reached"] == 4
    for day, number in enumerate((2, 3, 4, 5), start=1):
        summary = desk.run(one_call, CutsOffOne())
        assert desk.outcome(number) == ("match", "model"), day
        # Posting 1 was deferred too, and its failure is still its current row.
        assert summary.not_decided["cap_reached"] == 4 - day + 1
        assert desk.outcome(1) == ("not_decided", "output_cut_off")
        assert summary.waiting_after_run["output_cut_off"] == 1
    assert [row["cause"] for row in desk.store.decisions_of(ID[1])] == ["output_cut_off"]
    # With nothing else waiting, it is tried again.
    claude = CutsOffOne()
    desk.run(one_call, claude)
    assert len(claude.create_calls) == 1
    assert [row["cause"] for row in desk.store.decisions_of(ID[1])] == ["output_cut_off"] * 2


def test_a_new_matcher_version_decides_open_postings_again_but_not_closed_ones() -> None:
    desk = Desk(interns(1, 2))
    desk.run(story_settings(), FakeClaude([model_reply(), model_reply()]))
    desk.set_postings(interns(1))
    # Same settings: posting 2 closes, posting 1 stays decided.
    claude = FakeClaude()
    desk.run(story_settings(), claude)
    assert claude.calls == []
    # A new model is a new matcher version.
    sonnet = story_settings(CLAUDE_MODEL="claude-sonnet-5-5")
    claude = FakeClaude([model_reply()])
    summary = desk.run(sonnet, claude)
    assert summary.candidates == 1
    assert [desk.rows(n) for n in (1, 2)] == [2, 1]
    assert desk.store.postings[ID[2]]["status"] == "closed"
    versions = {row["matcher_version"] for row in desk.store.decisions_of(ID[1])}
    assert len(versions) == 2


def new_resume(**environ: str) -> Any:
    """The story's settings with another resume, and nothing else changed."""
    return story_settings(**scenario.NEW_RESUME, **environ)


def test_a_new_resume_judges_only_what_was_not_judged_yet() -> None:
    desk = Desk(interns(1, 2))
    desk.run(story_settings(), FakeClaude([model_reply(), model_reply("no_match", "level")]))
    # Posting 2 is rewritten and posting 3 is new; posting 1 stands as it was.
    desk.set_postings(
        [intern(1), intern(2, description_text="Rewritten for summer 2027."), intern(3)]
    )
    claude = FakeClaude([model_reply(), model_reply()])
    summary = desk.run(new_resume(), claude)
    assert summary.candidates == 2
    assert [desk.rows(n) for n in (1, 2, 3)] == [1, 2, 1]
    # What is judged is judged with the new resume, and says so.
    assert all("SENTINEL-NEW-RESUME" in str(request.system) for request in claude.create_calls)
    old, new = (desk.current(n)["matcher_version"] for n in (1, 3))
    assert old != new == desk.current(2)["matcher_version"]
    # And back again: nothing to do either way.
    for settings in (story_settings(), new_resume()):
        claude = FakeClaude()
        assert desk.run(settings, claude).candidates == 0
        assert claude.calls == []


def test_a_new_resume_leaves_the_queue_as_it_was() -> None:
    desk = Desk(
        [
            intern(1, description_text="Build it in summer 2027. SENTINEL-CUT-OFF"),
            intern(2, vendor_date=START - timedelta(days=2)),
            intern(3, vendor_date=START - timedelta(days=3)),
        ]
    )
    one_call = {"MATCH_RUN_CAP_USD": "0.12"}
    desk.run(story_settings(**one_call), CutsOffOne())
    assert desk.outcome(1) == ("not_decided", "output_cut_off")
    # The failed answer stays last and the waiting rows are not written again.
    summary = desk.run(new_resume(**one_call), CutsOffOne())
    assert desk.outcome(2) == ("match", "model")
    assert summary.rows_written == 1
    assert [desk.rows(n) for n in (1, 2, 3)] == [1, 2, 1]


def test_a_changed_posting_is_decided_again_but_a_refreshed_fingerprint_is_not() -> None:
    desk = Desk(interns(1, 2))
    desk.run(story_settings(), FakeClaude([model_reply(), model_reply()]))
    # Posting 1's fingerprint was stored under an older fingerprint version,
    # and decided under it: the next read refreshes it without an event.
    old_hash = "0:" + desk.store.postings[ID[1]]["content_hash"].partition(":")[2]
    desk.store.postings[ID[1]]["content_hash"] = old_hash
    desk.store.decisions_of(ID[1])[-1]["content_hash"] = old_hash
    desk.set_postings([intern(1), intern(2, description_text="Rewritten for summer 2027.")])
    claude = FakeClaude([model_reply("no_match", "term")])
    summary = desk.run(story_settings(), claude)
    assert summary.candidates == 1
    assert desk.store.events_of(ID[1]) == ["first_seen"]
    assert desk.store.postings[ID[1]]["content_hash"].startswith("1:")
    assert [desk.rows(n) for n in (1, 2)] == [1, 2]
    assert desk.outcome(2) == ("no_match", "model")
    assert desk.current(2)["seen_event_id"] > desk.store.decisions_of(ID[2])[0]["seen_event_id"]


def test_a_board_that_left_the_list_is_not_decided() -> None:
    desk = Desk(interns(1))
    desk.run(story_settings(CLAUDE_MONTHLY_BUDGET_USD="0"))
    other = scenario.DECIDED
    # A run whose list no longer holds the board marks it before deciding.
    store = desk.store
    run_id = store.start_run(
        started_at=START + timedelta(days=5), triggered_by="test", code_version="t", boards_listed=0
    )
    run_decisions(
        store=store,
        run_id=run_id,
        settings=story_settings(),
        transport_factory=lambda key: FakeClaude(),
        now=lambda: START + timedelta(days=5),
    )
    assert not next(row for row in store.boards.values() if row["token"] == other.token)["listed"]
    assert store.open_outcomes().open_total == 0
    assert desk.rows(1) == 1


# --- Settings -----------------------------------------------------------------------


def test_decisions_are_skipped_when_a_secret_is_empty() -> None:
    complete = {"PROFILE_TEXT": b64("profile"), "PREFERENCES_TOML": b64("x = 1")}
    for empty in ({"PROFILE_TEXT": ""}, {"PREFERENCES_TOML": "  "}, {"PROFILE_TEXT": "\n"}):
        assert settings_from_env({**complete, **empty}) is None
    assert settings_from_env({}) is None


@pytest.mark.parametrize(
    ("environ", "message"),
    [
        ({"CLAUDE_MODEL": "claude-unknown-1"}, "CLAUDE_MODEL must be a model"),
        ({"MATCH_RUN_CAP_USD": "one"}, "MATCH_RUN_CAP_USD"),
        ({"CLAUDE_MONTHLY_BUDGET_USD": "41"}, "CLAUDE_MONTHLY_BUDGET_USD"),
        ({"PROFILE_TEXT": "not-base64!"}, "PROFILE_TEXT is not valid base64"),
        ({"PROFILE_TEXT": "two lines"}, "PROFILE_TEXT is not one line of base64"),
        ({"PREFERENCES_TOML": b64("[search\n")}, "PREFERENCES_TOML: the preferences are not"),
        ({"PREFERENCES_TOML": b64("[roles]\n")}, "PREFERENCES_TOML: the preferences need"),
        ({"ANTHROPIC_API_KEY": ""}, "ANTHROPIC_API_KEY is empty"),
        ({"ANTHROPIC_API_KEY": "two words"}, "ANTHROPIC_API_KEY must be one line"),
        ({"ANTHROPIC_CUSTOM_HEADERS": "x-api-key: other"}, "ANTHROPIC_CUSTOM_HEADERS"),
    ],
)
def test_a_setting_that_cannot_work_is_refused_without_its_value(
    environ: dict[str, str], message: str
) -> None:
    with pytest.raises(ConfigError, match=message) as caught:
        story_settings(**environ)
    for value in environ.values():
        if len(value) > 3:
            assert value not in str(caught.value)


def test_an_unknown_model_is_refused_even_when_decisions_are_skipped() -> None:
    with pytest.raises(ConfigError, match="CLAUDE_MODEL"):
        settings_from_env({"CLAUDE_MODEL": "claude-unknown-1"})


def test_the_settings_keep_their_secrets_out_of_their_repr() -> None:
    settings = story_settings(ANTHROPIC_API_KEY="SENTINEL-KEY")
    shown = repr(settings)
    assert "SENTINEL-KEY" not in shown
    assert "Example Studies" not in shown
    assert "Harbor City" not in shown
    assert "claude-opus-5-5" in shown


def test_the_month_starts_on_the_first_in_utc() -> None:
    assert month_start(START + timedelta(days=40)) == START.replace(
        month=2, day=1, hour=0, minute=0
    )


# --- Privacy (plan 3.8) -------------------------------------------------------------

SENTINELS = (
    "SENTINEL-PROFILE",
    "SENTINEL-PREFS",
    "SENTINEL-STATEMENT",
    "SENTINEL-KEY",
    "SENTINEL-TITLE",
    "SENTINEL-DESCRIPTION",
    "SENTINEL-REASON",
    "storyco",
)


def test_no_secret_or_posting_text_reaches_logs_or_reports(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = "# Profile for matching\n\n- SENTINEL-PROFILE in Example Studies\n"
    preferences = (
        scenario.STORY_PREFERENCES.replace(
            'families = ["Software engineering"]',
            'families = ["Software engineering SENTINEL-PREFS"]',
        )
        + '[work_authorization]\nstatement = "SENTINEL-STATEMENT"\n'
    )
    settings = story_settings(
        PROFILE_TEXT=b64(profile),
        PREFERENCES_TOML=b64(preferences),
        ANTHROPIC_API_KEY="sk-test-SENTINEL-KEY",
    )
    desk = Desk(
        [
            intern(n, title="SENTINEL-TITLE Intern", description_text="SENTINEL-DESCRIPTION")
            for n in range(1, 6)
        ]
    )
    claude = FakeClaude(
        [
            model_reply("match", reason="SENTINEL-REASON is in Harbor City."),
            model_reply(stop_reason="refusal", refusal_category="cyber"),
            failure(ApiFailureKind.UNAVAILABLE, 529),
            failure(ApiFailureKind.NO_API_CREDIT, 402),
        ]
    )
    with caplog.at_level(logging.DEBUG):
        summary = desk.run(settings, claude)
    assert desk.keys == ["sk-test-SENTINEL-KEY"]
    assert desk.report is not None
    outputs = [
        caplog.text,
        *capsys.readouterr(),
        repr(summary),
        json.dumps(report.to_dict(desk.report, decisions=summary)),
        report.to_markdown(desk.report, decisions=summary),
        report.to_text(desk.report, decisions=summary),
    ]
    assert "decisions: 5 candidates" in caplog.text
    assert "a Claude API request failed: no_api_credit (HTTP 402)" in caplog.text
    for output in outputs:
        for sentinel in SENTINELS:
            assert sentinel not in output
    # The secrets did reach the model, and the reason the database.
    prompt = json.dumps(claude.create_calls[0].create_params())
    assert all(part in prompt for part in ("SENTINEL-PROFILE", "SENTINEL-PREFS", "SENTINEL-TITLE"))
    assert "SENTINEL-STATEMENT" not in prompt
    assert desk.current(1)["reason"] == "SENTINEL-REASON is in Harbor City."
