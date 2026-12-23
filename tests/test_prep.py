"""Making prep packets within the limits (SPEC.md 2.4, 6.4 and 6.5).

The store is the in-memory one, Claude a FakeClaude and the pages scripted:
nothing reaches the network. Every posting, page and answer here is invented.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

import scenario
from fakes import EXAMPLE_USAGE, START, FakeClaude, MemoryStore, model_reply
from job_ledger.claude.messages import ApiFailure, ApiFailureKind, Citation, Usage
from job_ledger.claude.pricing import reserve_usd
from job_ledger.prep import packet, prep
from job_ledger.prep.prep import PacketRow, PrepSummary
from job_ledger.stages import ENDS_PREP, STAGE_LABELS
from scenario import (
    ABOUT_TEXT,
    ABOUT_URL,
    PREP_DESCRIPTION,
    FakeReader,
    check_reply,
    cite,
    cited_reply,
    page,
    prep_once,
    prep_settings,
    suggest_reply,
)

ID = scenario.STORY_ID
CLAIM = ("Story Co builds maps.", [cite(0, "Story Co builds maps for hikers.", PREP_DESCRIPTION)])


def answers(claims: int = 1) -> list[Any]:
    """One packet's replies: the extraction, a verdict per claim and the suggestions."""
    return [cited_reply(*[CLAIM] * claims), *[check_reply()] * claims, suggest_reply("Point.")]


def unavailable(status: int | None = 529) -> ApiFailure:
    return ApiFailure(ApiFailureKind.UNAVAILABLE, http_status=status)


def marked(*numbers: int) -> MemoryStore:
    """A store in which the postings are shortlisted, in this order, once they are stored."""
    store = MemoryStore()
    for number in numbers:
        store.mark(ID[number], "shortlisted")
    return store


def only(store: MemoryStore) -> PacketRow:
    ((_, stored),) = store.packets
    return stored


def waiting(summary: PrepSummary) -> dict[str, int]:
    return {cause: count for cause, count in summary.waiting.items() if count}


# --- a whole packet --------------------------------------------------------------


def test_a_packet_shows_flags_and_drops_claims_with_their_reasons() -> None:
    store = MemoryStore()
    summary = scenario.prep_story(store, store.mark, store.add_source)
    stored = only(store)
    assert (stored.status, stored.posting_id, stored.shortlist_id) == ("made", ID[1], 1)
    assert [(c.status, c.drop_reason or c.verdict) for c in stored.claims] == [
        ("shown", "supported"),
        ("flagged", "partly_supported"),
        ("dropped", "no_citation"),
        ("dropped", "quote_not_found"),
        ("dropped", "not_supported"),
        ("dropped", "not_checkable"),
    ]
    # Each quote names its source and says whether code found it there.
    assert stored.claims[1].quotes == (
        {
            "source": 1,
            "text": "Its caf\u00e9 maps cover\u00a0 40 countries.",
            "start": ABOUT_TEXT.index("Its"),
            "end": ABOUT_TEXT.index(" It is"),
            "found": True,
        },
    )
    assert stored.claims[3].quotes[0]["found"] is False
    assert stored.claims[3].api_call_id is None
    assert [(s.kind, s.outcome, s.error_kind) for s in stored.sources] == [
        ("posting", "fetched", None),
        ("owner", "fetched", None),
        ("owner", "blocked", "robots"),
    ]
    posting = stored.sources[0]
    assert (posting.text, posting.fetched_at) == (PREP_DESCRIPTION, scenario.PREP_NOW)
    assert posting.sha256 == packet.text_sha256(PREP_DESCRIPTION)
    assert stored.suggestions == (
        "The posting asks for Python; the profile lists a Python project.",
    )
    # Six calls: the extraction, four claims checked, the suggestions.
    assert stored.calls == 6
    assert stored.cost == sum(call["cost_usd"] for call in store.api_calls.values())
    assert {call["purpose"] for call in store.api_calls.values()} == {"prep"}

    assert (summary.requests, summary.already_made, summary.made) == (1, 0, 1)
    assert summary.sources == {"attempted": 3, "fetched": 2, "blocked": 1, "failed": 0}
    assert (summary.lines, summary.quotes_passed, summary.quotes_failed) == (6, 4, 1)
    assert summary.verdicts == dict.fromkeys(packet.VERDICTS, 1)
    assert summary.claims == {"shown": 1, "flagged": 1, "dropped": 4}
    assert summary.dropped == {
        "no_citation": 1,
        "quote_not_found": 1,
        "not_supported": 1,
        "not_checkable": 1,
        "not_checked": 0,
        "over_limit": 0,
    }


def test_the_requests_hold_what_each_step_may_see() -> None:
    store = MemoryStore()
    store.mark(ID[1], "shortlisted")
    store.add_source(ID[1], ABOUT_URL)
    claude = FakeClaude(answers())
    prep_once(store, claude, FakeReader(page()))
    extraction, check, suggest = claude.create_calls
    documents = extraction.messages[0]["content"][:-1]
    assert [each["source"]["data"] for each in documents] == [PREP_DESCRIPTION, ABOUT_TEXT]
    assert documents[0]["title"] == "Job posting at Story Co: Software Engineering Intern"
    # Neither the extraction nor the second pass sees the profile.
    profile = scenario.STORY_PROFILE.strip().splitlines()[-1]
    assert profile in repr(suggest.system)
    assert profile not in repr(extraction.system) + repr(extraction.messages)
    assert profile not in repr(check.system) + repr(check.messages)
    assert "You will write Python." in check.messages[0]["content"]
    assert ABOUT_TEXT.splitlines()[0] not in suggest.messages[0]["content"]


def test_a_citation_of_no_known_document_is_not_a_quote_found() -> None:
    store = marked(1)
    line = ("Story Co is old.", [Citation(7, "Story Co builds maps for hikers.", 0, 32)])
    prep_once(store, FakeClaude([cited_reply(line), suggest_reply()]))
    (claim,) = only(store).claims
    assert claim.drop_reason == "quote_not_found"
    assert claim.quotes[0]["source"] is None


def test_every_quote_of_a_claim_must_be_in_the_stored_copy() -> None:
    store = marked(1)
    found = scenario.cite(0, "You will write Python.", PREP_DESCRIPTION)
    absent = scenario.cite(0, "You will write Rust.", PREP_DESCRIPTION)
    claude = FakeClaude([cited_reply(("The team writes code.", [found, absent])), suggest_reply()])
    prep_once(store, claude)
    (claim,) = only(store).claims
    assert (claim.status, claim.drop_reason) == ("dropped", "quote_not_found")
    assert [quote["found"] for quote in claim.quotes] == [True, False]


def test_every_call_is_counted_first_and_reserved_at_its_own_count() -> None:
    store = marked(1)
    claude = FakeClaude(answers(), counts=[5_000, 4_000, 700])
    prep_once(store, claude)
    assert [kind for kind, _ in claude.calls] == [
        # The whole packet's reserve needs the first two counts.
        *("count_tokens", "count_tokens", "create"),
        *("count_tokens", "create"),
        "create",
    ]
    model = "claude-opus-5-5"
    assert [call["reserved_usd"] for call in store.api_calls.values()] == [
        reserve_usd(model, 5_000, packet.EXTRACT_MAX_TOKENS),
        reserve_usd(model, 700, packet.CHECK_MAX_TOKENS),
        reserve_usd(model, 4_000, packet.SUGGEST_MAX_TOKENS),
    ]


def test_a_packet_reads_the_first_five_addresses_only() -> None:
    # The command refuses a sixth; a row stored some other way is not read.
    store = marked(1)
    urls = [f"https://www.example.com/{number}" for number in range(6)]
    for url in urls:
        store.add_source(ID[1], url)
    reader = FakeReader(*(page(url) for url in urls))
    prep_once(store, FakeClaude([cited_reply(), suggest_reply()]), reader)
    assert reader.read_urls == urls[:5]
    assert len(only(store).sources) == 6
    assert store.prep_requests()[0].is_finished


def test_claims_past_the_limit_are_dropped_without_a_call() -> None:
    store = marked(1)
    replies = answers(packet.MAX_CLAIMS + 2)
    del replies[1:3]
    claude = FakeClaude(replies)
    summary = prep_once(store, claude)
    assert not claude.replies
    assert summary.claims["shown"] == packet.MAX_CLAIMS
    assert summary.dropped["over_limit"] == 2


# --- which postings get one ------------------------------------------------------


def test_nothing_is_fetched_or_sent_without_a_shortlisted_posting() -> None:
    store = MemoryStore()
    store.mark(ID[1], "applied")
    store.mark(ID[2], "shortlisted")
    store.mark(ID[2], "dismissed")
    store.mark(ID[3], "shortlisted")
    store.mark(ID[3], "cleared")
    claude, reader = FakeClaude(), FakeReader()
    summary = prep_once(store, claude, reader)
    assert (summary.requests, summary.made, claude.calls, reader.built) == (0, 0, [], [])


def test_the_stages_of_the_dashboard_never_ask_for_a_packet() -> None:
    for status in STAGE_LABELS:
        store = MemoryStore()
        store.mark(ID[1], status)
        assert prep_once(store, FakeClaude()).requests == 0, status


def test_a_shortlist_counts_until_the_application_is_over() -> None:
    for status in STAGE_LABELS:
        store = marked(1)
        store.mark(ID[1], status)
        summary = prep_once(store, FakeClaude(answers()))
        assert summary.requests == (0 if status in ENDS_PREP else 1), status


def test_a_finished_packet_is_not_made_again_until_something_changes() -> None:
    store = marked(1)
    assert prep_once(store, FakeClaude(answers())).made == 1
    # Marking it applied keeps the packet's request as it was.
    store.mark(ID[1], "applied")
    summary = prep_once(store, FakeClaude(), day=1)
    assert (summary.requests, summary.already_made, summary.made) == (1, 1, 0)
    # A new address, new content and a new shortlist each ask for a new packet.
    store.add_source(ID[1], ABOUT_URL)
    assert prep_once(store, FakeClaude(answers()), FakeReader(page()), day=2).made == 1
    changed = [scenario.intern(1, description_text=PREP_DESCRIPTION + " New.")]
    again = prep_once(store, FakeClaude(answers()), FakeReader(page()), day=3, postings=changed)
    assert again.made == 1
    store.mark(ID[1], "cleared")
    store.mark(ID[1], "shortlisted")
    last = prep_once(store, FakeClaude(answers()), FakeReader(page()), day=4, postings=changed)
    assert last.made == 1
    assert len(store.packets) == 4


def test_the_oldest_shortlist_goes_first_and_one_reader_serves_the_run() -> None:
    store = marked(3, 1)
    store.add_source(ID[1], ABOUT_URL)
    store.add_source(ID[3], scenario.GONE_URL)
    reader = FakeReader(page(), scenario.blocked_page())
    prep_once(store, FakeClaude(answers() * 2), reader)
    assert [stored.posting_id for _, stored in store.packets] == [ID[3], ID[1]]
    assert reader.built == [[scenario.GONE_URL, ABOUT_URL]]
    assert reader.closed


# --- packets that cannot be made ---------------------------------------------------


def test_a_posting_with_nothing_to_read_gets_no_call() -> None:
    store = marked(1)
    store.add_source(ID[1], scenario.GONE_URL)
    claude = FakeClaude()
    empty = [scenario.intern(1, description_text=" ")]
    summary = prep_once(store, claude, FakeReader(scenario.blocked_page()), postings=empty)
    stored = only(store)
    assert (stored.status, stored.not_made_cause, stored.calls) == ("not_made", "no_sources", 0)
    assert [source.error_kind for source in stored.sources] == ["no_text", "robots"]
    assert (summary.not_made["no_sources"], claude.calls) == (1, [])
    # It is final for this request.
    assert prep_once(store, claude, day=1, postings=empty).already_made == 1


def test_a_posting_link_too_long_to_store_is_left_out() -> None:
    for length, kept in ((2_000, True), (2_001, False)):
        link = "https://jobs.example.com/".ljust(length, "a")
        store = MemoryStore()
        prep_once(
            store,
            FakeClaude([cited_reply(), suggest_reply()]),
            postings=[scenario.intern(1, description_text=scenario.PREP_DESCRIPTION, url=link)],
            before=lambda store=store: store.mark(scenario.STORY_ID[1], "shortlisted"),
        )
        ((_, stored),) = store.packets
        assert stored.sources[0].url == (link if kept else None)


def test_a_page_alone_makes_a_packet_without_suggestions() -> None:
    store = marked(1)
    store.add_source(ID[1], ABOUT_URL)
    line = ("Story Co is profitable.", [cite(0, "It is profitable.", ABOUT_TEXT)])
    claude = FakeClaude([cited_reply(line), check_reply()])
    empty = [scenario.intern(1, description_text="")]
    prep_once(store, claude, FakeReader(page()), postings=empty)
    stored = only(store)
    assert (stored.status, stored.suggestions, stored.suggestions_cause) == ("made", None, None)
    # The first document is the packet's second source.
    assert stored.claims[0].quotes[0]["source"] == 1


@pytest.mark.parametrize(
    ("changes", "cause"),
    [
        ({"stop_reason": "refusal", "refusal_category": "general_harms"}, "model_refused"),
        ({"stop_reason": "max_tokens"}, "output_cut_off"),
        ({"stop_reason": "pause_turn"}, "output_invalid"),
    ],
)
def test_an_extraction_that_cannot_be_used_ends_the_packet(
    changes: dict[str, Any], cause: str
) -> None:
    store = marked(1)
    summary = prep_once(store, FakeClaude([cited_reply(CLAIM, **changes)]))
    stored = only(store)
    assert (stored.not_made_cause, stored.claims, stored.calls) == (cause, (), 1)
    assert stored.cost > 0
    assert summary.not_made[cause] == 1


def test_unusable_answers_after_the_extraction_cost_only_their_part() -> None:
    store = marked(1)
    replies = [
        cited_reply(CLAIM, CLAIM),
        model_reply(text="no JSON"),
        check_reply(),
        model_reply(stop_reason="refusal"),
    ]
    summary = prep_once(store, FakeClaude(replies))
    stored = only(store)
    assert [(c.status, c.not_checked_cause) for c in stored.claims] == [
        ("dropped", "output_invalid"),
        ("shown", None),
    ]
    assert (stored.suggestions, stored.suggestions_cause) == (None, "model_refused")
    assert summary.dropped["not_checked"] == 1
    assert summary.spending is not None
    assert (summary.spending.invalid, summary.spending.refusals) == (1, 1)


@pytest.mark.parametrize("on_count", [True, False])
def test_sources_the_api_finds_too_long_end_the_packet(on_count: bool) -> None:
    failure = ApiFailure(
        ApiFailureKind.REQUEST_REJECTED,
        http_status=400,
        error_code="document_text_limit_exceeded",
    )
    claude = FakeClaude(counts=[failure]) if on_count else FakeClaude([failure])
    store = marked(1)
    summary = prep_once(store, claude)
    assert only(store).not_made_cause == "sources_too_long"
    # Not a fault of this program's requests, so the run does not fail.
    assert not summary.request_rejected
    assert summary.spending is not None and summary.spending.stopped is None


# --- limits ----------------------------------------------------------------------


def test_a_budget_or_cap_of_zero_fetches_and_sends_nothing() -> None:
    for environ, cause in (
        ({"CLAUDE_MONTHLY_BUDGET_USD": "0", "ANTHROPIC_API_KEY": ""}, "monthly_budget_reached"),
        ({"PREP_RUN_CAP_USD": "0"}, "cap_reached"),
    ):
        store = marked(1, 2)
        store.add_source(ID[1], ABOUT_URL)
        claude, reader = FakeClaude(), FakeReader(page())
        summary = prep_once(store, claude, reader, settings=prep_settings(**environ))
        assert waiting(summary) == {cause: 2}
        assert (claude.calls, reader.read_urls, store.packets) == ([], [], [])


def test_a_packet_starts_only_if_all_of_it_fits() -> None:
    # $1.34 at 5,000 counted tokens: (7,000 x $5 + 8,000 x $20) + 15 x (8,000 x $5 +
    # 1,500 x $20) + (7,000 x $5 + 3,000 x $20), per million.
    store = marked(1)
    summary = prep_once(
        store, FakeClaude(), settings=prep_settings(CLAUDE_MONTHLY_BUDGET_USD="1.33")
    )
    assert waiting(summary) == {"monthly_budget_reached": 1}
    assert store.api_calls == {}
    summary = prep_once(
        store,
        FakeClaude(answers()),
        settings=prep_settings(CLAUDE_MONTHLY_BUDGET_USD="1.34"),
        day=1,
    )
    assert summary.made == 1


def test_packets_past_the_run_cap_wait_and_go_first_in_the_next_run() -> None:
    settings = prep_settings(PREP_RUN_CAP_USD="1.40")
    store = marked(2, 1)
    summary = prep_once(store, FakeClaude(answers()), settings=settings)
    assert (summary.made, waiting(summary)) == (1, {"cap_reached": 1})
    assert summary.spending is not None and summary.spending.stopped == "cap_reached"
    store.mark(ID[3], "shortlisted")
    prep_once(store, FakeClaude(answers()), settings=settings, day=1)
    assert [stored.posting_id for _, stored in store.packets] == [ID[2], ID[1]]


def test_a_packet_that_no_run_could_afford_says_so_and_the_next_one_goes_on() -> None:
    store = marked(1, 2)
    # The first packet's two counts, then the second's and its one check.
    claude = FakeClaude(answers(), counts=[900_000, 5_000, 5_000, 5_000, 500])
    summary = prep_once(store, claude)
    assert [stored.not_made_cause for _, stored in store.packets] == ["cap_reached", None]
    assert (summary.made, summary.not_made["cap_reached"]) == (1, 1)


def test_what_matching_spent_counts_against_the_budget_but_not_its_share() -> None:
    store = marked(1)
    call = store.start_api_call(
        0, purpose="matching", model="claude-opus-5-5", started_at=START, reserved_usd=Decimal(33)
    )
    assert store.api_calls[call]["cost_usd"] is None
    # $33 of $35 is spent: past matching's $25 share, with room for one packet.
    summary = prep_once(store, FakeClaude(answers()))
    assert summary.made == 1
    assert summary.spending is not None
    assert summary.spending.window_total == Decimal(33) + summary.spending.cost


def test_no_packet_starts_after_the_time_limit() -> None:
    store = marked(1, 2)
    ticks = iter([0.0, 0.0, prep.TIME_LIMIT.total_seconds()])
    summary = prep_once(store, FakeClaude(answers()), clock=lambda: next(ticks))
    assert (summary.made, waiting(summary)) == (1, {"time_limit_reached": 1})


# --- failures ----------------------------------------------------------------------


def test_a_call_the_api_did_not_answer_is_made_again() -> None:
    store = marked(1)
    extraction, check, suggest = answers()
    claude = FakeClaude(
        [unavailable(), extraction, unavailable(None), unavailable(), check, suggest]
    )
    pauses: list[float] = []
    summary = prep_once(store, claude, sleep=pauses.append)
    assert summary.made == 1
    assert pauses == [5.0, 5.0, 10.0]
    assert summary.spending is not None
    assert (summary.spending.calls, summary.spending.unavailable) == (6, 3)
    # An attempt with no status may have been billed, so it counts at its reserve.
    costs = [call["cost_usd"] for call in store.api_calls.values()]
    reserves = [call["reserved_usd"] for call in store.api_calls.values()]
    assert (costs[0], costs[2], costs[3]) == (0, reserves[2], 0)


def test_a_token_count_the_api_did_not_answer_is_asked_for_again() -> None:
    store = marked(1)
    counts = [unavailable(), 5_000, 5_000, unavailable(), unavailable(None), 700]
    pauses: list[float] = []
    summary = prep_once(store, FakeClaude(answers(), counts=counts), sleep=pauses.append)
    assert (summary.made, waiting(summary)) == (1, {})
    assert pauses == [5.0, 5.0, 10.0]
    assert summary.spending is not None
    assert (summary.spending.token_counts, summary.spending.unavailable) == (6, 3)
    # Counting is free, so a failed count stores no call.
    assert len(store.api_calls) == 3


def test_any_answer_ends_a_row_of_failures() -> None:
    lost = [unavailable()] * 2
    extraction, check, suggest = answers()
    # Two lost counts, then an answered one, then a lost call.
    store = marked(1)
    claude = FakeClaude([lost[0], extraction, check, suggest], counts=[*lost, 5_000, 5_000, 700])
    assert prep_once(store, claude).made == 1
    # Two lost calls, then an answered one, then a lost call with no count between.
    store = marked(1)
    claude = FakeClaude([extraction, *lost, check, lost[0], suggest])
    assert prep_once(store, claude).made == 1


def test_three_failed_counts_in_a_row_stop_prep() -> None:
    store = marked(1, 2)
    claude = FakeClaude([], counts=[unavailable()] * 3)
    summary = prep_once(store, claude)
    assert waiting(summary) == {"api_unavailable": 2}
    assert (store.packets, claude.create_calls) == ([], [])


@pytest.mark.parametrize(
    ("limit", "cause"),
    [
        ("PREP_RUN_CAP_USD", "cap_reached"),
        ("CLAUDE_MONTHLY_BUDGET_USD", "monthly_budget_reached"),
    ],
)
def test_attempts_that_used_up_the_room_leave_no_call_past_the_limit(
    limit: str, cause: str
) -> None:
    # Unanswered attempts count at their whole reserve. Two before each reply
    # leave less than the suggestions' $0.095 of the $1.40.
    store = marked(1)
    small = Usage(input_tokens=250, output_tokens=100)  # $0.003
    replies = [replace(reply, usage=small) for reply in answers(7)]
    lost = [each for reply in replies[:-1] for each in (*[unavailable(None)] * 2, reply)]
    claude = FakeClaude([*lost, replies[-1]])
    summary = prep_once(store, claude, settings=prep_settings(**{limit: "1.40"}))
    assert waiting(summary) == {cause: 1}
    assert len(claude.create_calls) == len(lost)
    assert summary.spending is not None
    # 2 x $0.195 + 14 x $0.065 + 8 x $0.003
    assert summary.spending.cost == Decimal("1.324")


def test_three_failures_in_a_row_leave_every_packet_waiting() -> None:
    store = marked(1, 2)
    claude = FakeClaude([answers()[0], *[unavailable()] * 3])
    summary = prep_once(store, claude)
    assert waiting(summary) == {"api_unavailable": 2}
    assert store.packets == []
    # Nothing of the packet is stored, but what it cost is.
    assert summary.spending is not None and summary.spending.cost > 0
    assert len(store.api_calls) == 4


@pytest.mark.parametrize(
    ("kind", "cause", "refused", "rejected"),
    [
        (ApiFailureKind.NO_API_CREDIT, "no_api_credit", True, False),
        (ApiFailureKind.CONSOLE_LIMIT_REACHED, "console_limit_reached", True, False),
        (ApiFailureKind.KEY_REFUSED, "api_unavailable", True, False),
        (ApiFailureKind.REQUEST_REJECTED, "api_unavailable", False, True),
    ],
)
def test_a_refused_call_stops_prep_for_the_run(
    kind: ApiFailureKind, cause: str, refused: bool, rejected: bool
) -> None:
    store = marked(1, 2)
    claude = FakeClaude([ApiFailure(kind, http_status=400)])
    summary = prep_once(store, claude)
    assert waiting(summary) == {cause: 2}
    assert (summary.api_refused, summary.request_rejected) == (refused, rejected)
    assert len(claude.create_calls) == 1


def test_a_call_over_its_reserve_stops_every_later_call() -> None:
    store = marked(1)
    dear = Usage(input_tokens=1_000_000, output_tokens=8_000)
    summary = prep_once(store, FakeClaude([cited_reply(CLAIM, usage=dear)]))
    assert waiting(summary) == {"cap_reached": 1}
    assert summary.spending is not None
    assert (summary.spending.reserve_exceeded, summary.spending.stopped) == (1, "reserve_exceeded")


def test_the_reader_is_closed_when_the_store_fails() -> None:
    store = marked(1)
    store.add_source(ID[1], ABOUT_URL)
    reader = FakeReader(page())

    def fail(run_id: int, stored: PacketRow) -> int:
        raise RuntimeError("the store failed")

    store.record_packet = fail  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        prep_once(store, FakeClaude(answers()), reader)
    assert reader.closed


# --- privacy -----------------------------------------------------------------------


def test_logs_and_reprs_hold_no_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    store = MemoryStore()
    summary = scenario.prep_story(store, store.mark, store.add_source)
    shown = caplog.text + repr(summary) + repr(only(store)) + repr(store.prep_requests())
    for private in ("hikers", "caf\u00e9", "example.com", "example.org", "Python", "Story Co"):
        assert private not in shown
    assert "prep: 1 requests, 0 already answered, 1 packets made" in caplog.text
    assert EXAMPLE_USAGE.input_tokens * 6 == summary.spending.input_tokens
