from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

import scenario
from fakes import (
    CountingClient,
    FakeClaude,
    FakeSource,
    ListJob,
    MemoryStore,
    board,
    model_reply,
    posting,
)
from job_ledger.boards import Adapter, FetchResult, Validator
from job_ledger.claude import pricing
from job_ledger.claude.messages import ApiFailure, ApiFailureKind
from job_ledger.discovery.discovery import run_discovery
from job_ledger.discovery.results import RunReport
from job_ledger.matching.decide import DecisionSummary
from job_ledger.models import BoardConfig, ErrorKind, FetchError
from job_ledger.public_list.estimate import estimate
from job_ledger.public_list.second_source import MissRateSummary
from job_ledger.report import report
from job_ledger.report.boards import board_line
from job_ledger.report.decisions import SHARE_CLAMPED_NOTE

SECRETS = ("Example Co", "Missing Co", "Sample Co", "exampleco", "nosuchboard", "sampleco")


def stored_report() -> RunReport:
    return scenario.run_days(MemoryStore(), days=2)[1]


def dry_report() -> RunReport:
    return scenario.run_day(None, 1)


def test_totals_come_from_the_board_records() -> None:
    data = report.to_dict(stored_report())
    assert data["boards"] == {
        "listed": 3,
        "checked": 1,
        "recent": 0,
        "failed": 1,
        "skipped": 0,
        "not_covered": 1,
    }
    assert sum(data["boards"].values()) - data["boards"]["listed"] == 3
    assert data["companies"] == {
        "listed": 3,
        "covered": 1,
        "partial": 0,
        "not_read": 1,
        "not_covered": 1,
    }
    assert data["postings"] == {
        "seen": 3,
        "new": 1,
        "backlog": 0,
        "changed": 1,
        "closed": 1,
        "reopened": 0,
    }
    assert data["status"] == "complete_with_errors"
    assert data["dry_run"] is False
    assert len(data["board_results"]) == 3


def test_a_dry_run_says_what_it_did_not_compute() -> None:
    result = dry_report()
    data = report.to_dict(result)
    assert data["dry_run"] is True
    assert data["postings"] == {
        "seen": 3,
        "new": None,
        "backlog": None,
        "changed": None,
        "closed": None,
        "reopened": None,
    }
    assert "not computed: new, backlog, changed, closed, reopened" in report.to_text(result)
    assert "| New | not computed |" in report.to_markdown(result)


def test_names_are_hidden_unless_asked_for() -> None:
    result = stored_report()
    outputs = [
        json.dumps(report.to_dict(result)),
        report.to_markdown(result),
        report.to_text(result),
        *(board_line(record, 1, 3) for record in result.records),
    ]
    for output in outputs:
        for secret in SECRETS:
            assert secret not in output
    assert "greenhouse #1" in outputs[0]
    assert "workday #3" in outputs[1]


def test_names_are_shown_when_asked_for() -> None:
    result = stored_report()
    data = report.to_dict(result, show_names=True)
    assert data["board_results"][0]["board"] == "Example Co (greenhouse:exampleco)"
    assert data["not_covered"] == ["Sample Co (workday:sampleco)"]
    assert "Missing Co (greenhouse:nosuchboard)" in report.to_markdown(result, show_names=True)
    assert "Example Co" in board_line(result.records[0], 1, 3, show_names=True)


def test_errors_warnings_and_uncovered_boards_are_listed() -> None:
    item = board("greenhouse", "co1")
    store = MemoryStore()
    source = FakeSource(boards={"co1": [posting(item, str(n)) for n in range(10)]})
    adapters = {"greenhouse": source.adapter()}

    def run() -> RunReport:
        return run_discovery(
            [item, board("greenhouse", "co2", index=2), board("icims", "co3", index=3)],
            client=CountingClient(),
            store=store,
            now=lambda: scenario.START,
            triggered_by="test",
            code_version="test",
            request_cap=26,
            adapters=adapters,
            read_floor=timedelta(0),
        )

    source.boards["co2"] = FetchError(
        ErrorKind.BLOCKED, "the server refused the request (HTTP 403)", 403
    )
    run()
    source.boards["co1"] = []
    data = report.to_dict(run())
    assert data["errors"] == [
        {"board": "greenhouse #2", "reason": "blocked: the server refused the request (HTTP 403)"}
    ]
    assert data["not_covered"] == ["icims #3"]
    assert data["warnings"] == [
        {"board": "greenhouse #1", "warning": "10 of 10 open postings are no longer listed"}
    ]
    markdown = report.to_markdown(run())
    assert "### Errors" in markdown
    assert "### Not covered" in markdown
    text = report.to_text(run())
    assert "Error:    greenhouse #2: blocked" in text


def test_the_report_holds_counts_only_never_posting_text() -> None:
    result = stored_report()
    everything = json.dumps(report.to_dict(result, show_names=True)) + report.to_markdown(
        result, show_names=True
    )
    for text in ("Data Engineer", "Account Manager", "The role has been rewritten"):
        assert text not in everything


def test_markdown_is_a_valid_table_even_with_odd_names() -> None:
    item = board("greenhouse", "co1", company="A | B\nC")
    source = FakeSource(boards={"co1": [posting(item, "1")]})
    result = run_discovery(
        [item],
        client=CountingClient(),
        store=None,
        now=lambda: scenario.START,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={"greenhouse": source.adapter()},
    )
    row = next(
        line for line in report.to_markdown(result, show_names=True).splitlines() if "co1" in line
    )
    assert row.startswith("| A \\| B C (greenhouse:co1) | ok | 1 |")


def test_json_report_can_be_written_and_read_back() -> None:
    data = json.loads(json.dumps(report.to_dict(stored_report())))
    assert data["report_version"] == 10
    assert data["requests"] == {"sent": 2, "cap": 26}
    assert data["started_at"].startswith("2026-01-06T13:17:00")


def test_progress_lines() -> None:
    result = stored_report()
    ok, missing, unsupported = result.records
    assert board_line(ok, 1, 3) == (
        "[1/3] greenhouse #1: ok, 3 postings (1 new, 0 backlog, 1 changed, 1 closed, 0 reopened)"
    )
    assert board_line(missing, 2, 3) == (
        "[2/3] greenhouse #2: not_found, not_found: no board exists at this address"
    )
    assert board_line(unsupported, 3, 3) == (
        "[3/3] workday #3: unsupported, this system is not read yet"
    )


def test_a_system_name_outside_the_public_list_is_shown_as_other() -> None:
    # For a company with its own careers site, the natural "ats" value is the
    # company's own name.
    item = board("secretstartup", "jobs", company="Secret Startup", index=1)
    result = run_discovery(
        [item],
        client=CountingClient(),
        store=None,
        now=lambda: scenario.START,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={},
    )
    hidden = report.to_dict(result)
    assert hidden["board_results"][0]["board"] == "other #1"
    assert hidden["board_results"][0]["ats"] == "other"
    assert hidden["not_covered"] == ["other #1"]
    everything = (
        json.dumps(hidden)
        + report.to_markdown(result)
        + report.to_text(result)
        + board_line(result.records[0], 1, 1)
    )
    assert "secret" not in everything.lower()
    shown = report.to_dict(result, show_names=True)
    assert shown["board_results"][0]["ats"] == "secretstartup"
    assert shown["not_covered"] == ["Secret Startup (secretstartup:jobs)"]


def test_the_vendors_name_for_a_company_is_shown_only_with_names() -> None:
    item = board("greenhouse", "co1")

    def fetch(client: Any, of: BoardConfig, validator: Validator | None) -> FetchResult:
        return FetchResult(postings=(posting(of, "1"),), company_name="Vendor Named Co")

    result = run_discovery(
        [item],
        client=CountingClient(),
        store=None,
        now=lambda: scenario.START,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={"greenhouse": Adapter("greenhouse", lambda of: "boards.test", fetch)},
    )
    hidden = (
        json.dumps(report.to_dict(result))
        + report.to_markdown(result)
        + report.to_text(result)
        + board_line(result.records[0], 1, 1)
    )
    assert "Vendor Named" not in hidden
    shown = report.to_dict(result, show_names=True)
    assert shown["board_results"][0]["vendor_company_name"] == "Vendor Named Co"
    assert "Vendor Named Co" in board_line(result.records[0], 1, 1, show_names=True)


def floor_report() -> RunReport:
    """A run with a board unchanged since its last read (HTTP 304), one read
    an hour earlier, and one whose request an hour earlier failed."""
    unchanged = board("greenhouse", "co1", company="A | B", index=1)
    recent = board("greenhouse", "co2", company="Recent Co", index=2)
    failing = board("greenhouse", "co3", company="Failing Co", index=3)
    source = FakeSource(
        boards={
            "co1": [posting(unchanged, "1")],
            "co2": [posting(recent, "2")],
            "co3": FetchError(ErrorKind.NETWORK, "the connection failed"),
        },
        etags={"co1": '"v1"'},
    )
    store = MemoryStore()

    def run(boards: list[BoardConfig], hours: float) -> RunReport:
        return run_discovery(
            boards,
            client=CountingClient(),
            store=store,
            now=lambda: scenario.START + timedelta(hours=hours),
            triggered_by="test",
            code_version="test",
            request_cap=22,
            adapters={"greenhouse": source.adapter()},
            read_floor=timedelta(hours=6),
        )

    run([unchanged], 0)
    run([recent, failing], 7)
    return run([unchanged, recent, failing], 8)


def test_unchanged_recent_and_held_back_boards_are_reported() -> None:
    result = floor_report()
    first, second, third = result.records
    assert board_line(first, 1, 3) == (
        "[1/3] greenhouse #1: ok, 1 postings, unchanged since the last read (HTTP 304)"
    )
    assert board_line(second, 2, 3) == (
        "[2/3] greenhouse #2: recent, read 1.0 hours ago, and that read stands; "
        "a board is requested at most once every 6 hours"
    )
    assert board_line(third, 3, 3) == (
        "[3/3] greenhouse #3: skipped, too_soon: not requested: its last request, "
        "1.0 hours ago, did not end in a complete read, and a board is requested at "
        "most once every 6 hours"
    )
    text = report.to_text(result)
    assert "3 listed, 1 checked (1 unchanged), 1 recently read, 0 failed, 1 skipped" in text
    assert "2 covered, 0 partly covered, 1 not read" in text
    markdown = report.to_markdown(result)
    assert "| greenhouse #1 | ok (unchanged) | 1 |" in markdown
    assert "| greenhouse #2 | recent |" in markdown
    assert result.status == "complete_with_errors"


def test_the_companies_table_appears_only_with_names_and_escapes_them() -> None:
    result = floor_report()
    hidden = report.to_markdown(result)
    assert "### Companies" not in hidden
    for name in ("A | B", "A \\| B", "Recent Co", "Failing Co"):
        assert name not in hidden
    shown = report.to_markdown(result, show_names=True)
    table = shown.split("### Companies", 1)[1].strip().splitlines()
    assert table[2:] == [
        "| A \\| B | covered |",
        "| Recent Co | covered |",
        "| Failing Co | not read |",
    ]
    data = report.to_dict(result, show_names=True)
    assert [row["company"] for row in data["board_results"]] == ["A | B", "Recent Co", "Failing Co"]


def test_a_partly_covered_company_is_named_as_the_counts_table_names_it() -> None:
    read = board("greenhouse", "co1", company="Example Co", index=1)
    missing = board("greenhouse", "co2", company="Example Co", index=2)
    source = FakeSource(boards={"co1": [posting(read, "1")]})
    result = run_discovery(
        [read, missing],
        client=CountingClient(),
        store=MemoryStore(),
        now=lambda: scenario.START,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={"greenhouse": source.adapter()},
    )
    shown = report.to_markdown(result, show_names=True)
    assert "| Partly covered | 1 |" in shown
    assert "| Example Co | partly covered |" in shown


# --- Decisions and the spending receipt (SPEC.md 6.5) ----------------------------


def test_without_decide_the_decisions_are_not_computed() -> None:
    for result, reason in (
        (stored_report(), "--decide was not given"),
        (dry_report(), "a dry run stores nothing"),
    ):
        data = report.to_dict(result)
        assert data["decisions"] == {"computed": False, "skipped_because": reason}
        assert data["spending"] is None
        markdown = report.to_markdown(result)
        assert f"### Decisions\n\nNot computed: {reason}.\n" in markdown
        assert "Spending receipt" not in markdown
        assert f"Decisions: not computed ({reason})" in report.to_text(result)


def test_skipped_decisions_say_why() -> None:
    skipped = DecisionSummary.skipped("PREFERENCES_TOML is empty")
    data = report.to_dict(stored_report(), decisions=skipped)
    assert data["decisions"] == {"computed": False, "skipped_because": "PREFERENCES_TOML is empty"}
    assert data["spending"] is None


def test_the_worked_example_of_spec_6_5_in_every_format() -> None:
    result, summary = scenario.worked_example()
    data = report.to_dict(result, decisions=summary)
    assert data["report_version"] == 10
    decisions = data["decisions"]
    assert decisions["computed"] is True
    assert decisions["candidates"] == 7
    assert decisions["model"] == {"match": 1, "no_match": 1}
    assert {k: v for k, v in decisions["not_decided"].items() if v} == {
        "cap_reached": 4,
        "output_cut_off": 1,
    }
    assert len(decisions["matcher_version"]) == len(decisions["profile_fingerprint"]) == 12
    spending = data["spending"]
    assert spending["tokens"] == {
        "input": 5_500,
        "output": 5_050,
        "cache_write": 3_000,
        "cache_read": 6_000,
    }
    assert spending["average_per_call"] == {
        "input": 1_833,
        "output": 1_683,
        "cache_write": 1_000,
        "cache_read": 2_000,
    }
    assert (spending["cost_usd"], spending["run_cap_usd"]) == ("0.1392", "0.20")
    assert (spending["deferred_by_cap"], spending["cut_off"]) == (4, 1)
    assert spending["stopped"] == "cap_reached"
    assert spending["window_31_days"]["budget_usd"] == "35.00"
    assert spending["window_31_days"]["share_usd"] == "25.00"
    assert spending["window_31_days"]["kept_for_new_usd"] == "8.33"
    assert spending["window_31_days"]["note"] is None
    assert spending["month_to_date"]["from"] == "2026-01-01T00:00:00+00:00"
    assert json.loads(json.dumps(data)) == data

    markdown = report.to_markdown(result, decisions=summary)
    for line in (
        "| Candidates | 7 |",
        "| Not decided: cap reached | 4 |",
        "| Not decided: output cut off | 1 |",
        "| Open postings with a current outcome | 7 |",
        "| Calls | 3, after 3 token counts |",
        "| Input tokens | 5500 (1833 per call) |",
        "| Output tokens, thinking included | 5050 (1683 per call) |",
        "| Cost | $0.1392 of a $0.20 cap |",
        "| Deferred by the cap | 4 |",
        "| Calls stopped | cap reached |",
        "| Last 31 days | $0.1392 of the $35.00 budget; matching $0.1392 of the $25.00 share, "
        "$8.33 of it kept for new postings; 3 calls since 2025-12-05 13:17 UTC |",
        "| Month to date | $0.1392 since 2026-01-01 00:00 UTC; compare with the Console's "
        "spend limit |",
    ):
        assert f"\n{line}\n" in markdown
    # Causes that did not happen are left out of the table.
    assert "Not decided: no API credit" not in markdown
    text = report.to_text(result, decisions=summary)
    assert (
        "Decisions: 7 candidates: 0 no match by rule, 1 match, 1 no match by the model,"
        " 5 not decided (cap reached 4, output cut off 1); 7 of 7 open postings have an outcome"
    ) in text
    assert (
        "Spending: 3 calls, $0.1392 of a $0.20 cap; last 31 days $0.1392 of $35.00"
        " (matching $0.1392 of $25.00, $8.33 of it kept for new postings);"
        " calls stopped: cap reached"
    ) in text


def test_a_budget_with_a_start_date_is_not_called_31_days() -> None:
    settings = scenario.story_settings(CLAUDE_BUDGET_SINCE="2026-01-04T02:37:00Z")
    result, summary = scenario.decide_once(
        MemoryStore(), [scenario.intern(1)], settings, FakeClaude([model_reply()])
    )
    markdown = report.to_markdown(result, decisions=summary)
    assert "\n| Since the budget's start date | $" in markdown
    assert " calls since 2026-01-04 02:37 UTC |" in markdown
    assert "31 days" not in markdown
    assert " cap; since the budget's start date $" in report.to_text(result, decisions=summary)


def test_a_clamped_share_and_a_refused_call_are_explained() -> None:
    claude = FakeClaude([ApiFailure(ApiFailureKind.NO_API_CREDIT, http_status=402)])
    settings = scenario.story_settings(CLAUDE_MONTHLY_BUDGET_USD="10", MATCH_MONTHLY_CAP_USD="25")
    result, summary = scenario.decide_once(MemoryStore(), [scenario.intern(1)], settings, claude)
    data = report.to_dict(result, decisions=summary)
    window = data["spending"]["window_31_days"]
    assert (window["share_usd"], window["share_clamped"]) == ("10.00", True)
    assert data["spending"]["api_refused"] is True
    assert data["decisions"]["not_decided"]["no_api_credit"] == 1
    markdown = report.to_markdown(result, decisions=summary)
    assert f"\n{SHARE_CLAMPED_NOTE}.\n" in markdown
    assert "\nThe Claude API refused calls, so the run exits 5.\n" in markdown
    assert "| Not decided: no API credit | 1 |" in markdown
    assert "| Calls stopped | no API credit |" in markdown


@pytest.mark.parametrize(
    ("amount", "shown"),
    [
        ("0", "0.00"),
        ("35", "35.00"),
        ("0.1", "0.10"),
        ("0.1392", "0.1392"),
        ("0.115000", "0.115"),
        ("0.0000004", "0.00"),
        ("0.0000006", "0.000001"),
        ("1234.5", "1234.50"),
    ],
)
def test_money_is_shown_with_two_to_six_places(amount: str, shown: str) -> None:
    assert pricing.usd(Decimal(amount)) == shown


# --- Prep packets (SPEC.md 6.4) ----------------------------------------------------


def miss_rate(n1: int, n2: int, m: int) -> MissRateSummary:
    return MissRateSummary(
        requests_sent=2,
        listed=60,
        in_reach=40,
        outside=18,
        outside_in_scope=11,
        unlinked=2,
        malformed=1,
        window_start=scenario.START,
        window_end=scenario.START + timedelta(days=28),
        not_on_board=3,
        missed=n2 - m,
        missed_boards=4,
        estimate=estimate(n1, n2, m),
    )


def test_without_the_list_the_miss_rate_is_not_computed() -> None:
    unread = MissRateSummary(list_error="timeout: no answer | in time", requests_sent=2)
    for result, found, reason in (
        (stored_report(), None, "--miss-rate was not given"),
        (dry_report(), None, "a dry run stores nothing"),
        (stored_report(), MissRateSummary.skipped("no address"), "no address"),
    ):
        data = report.to_dict(result, miss_rate=found)["miss_rate"]
        assert data == {"computed": False, "skipped_because": reason, "list_error": None}
        markdown = report.to_markdown(result, miss_rate=found)
        assert f"### Miss rate\n\nNot computed: {reason}.\n" in markdown
        assert f"Missed:   not computed ({reason})" in report.to_text(result, miss_rate=found)
    data = report.to_dict(stored_report(), miss_rate=unread)["miss_rate"]
    assert data["list_error"] == "timeout: no answer | in time"
    assert "the public list could not be read (timeout: no answer \\| in time)" in (
        report.to_markdown(stored_report(), miss_rate=unread)
    )


def test_the_worked_example_of_spec_6_2_in_every_format() -> None:
    found = miss_rate(40, 25, 20)
    data = report.to_dict(stored_report(), miss_rate=found)["miss_rate"]
    assert data["computed"] is True
    assert (data["total"], data["total_range"]) == (49.8, [46.0, 65.3])
    assert data["missed_by_feeds"] == pytest.approx(0.196, abs=0.001)
    assert (data["missed"], data["missed_boards"], data["not_on_board"]) == (5, 4, 3)
    assert data["window"] == {
        "from": "2026-01-05T13:17:00+00:00",
        "to": "2026-02-02T13:17:00+00:00",
    }
    markdown = report.to_markdown(stored_report(), miss_rate=found)
    assert "| Missed by the feeds | at least about 20% (range 13% to 39%) |" in markdown
    assert "| Missed by the feeds and the list | about 10% |" in markdown
    assert "| Jobs in scope, estimated | 50 (46 to 65) |" in markdown
    assert "| On the list only | 5, on 4 boards not read |" in markdown
    assert "| Outside reach | 11 in scope on systems not read |" in markdown
    assert (
        "Missed:   at least about 20% (range 13% to 39%); found by the feeds 40, by the public "
        "list 25, by both 20; 11 more on systems not read"
    ) in report.to_text(stored_report(), miss_rate=found)


@pytest.mark.parametrize(
    ("m", "words"),
    [
        (6, "not enough data: 6 found both ways, and 7 are needed"),
        (0, "not estimable: no job was found both ways"),
    ],
)
def test_no_share_is_shown_without_enough_data(m: int, words: str) -> None:
    found = miss_rate(40, 25, m)
    data = report.to_dict(stored_report(), miss_rate=found)["miss_rate"]
    assert data["missed_by_feeds"] is None and data["total_range"] is None
    for text in (
        report.to_markdown(stored_report(), miss_rate=found),
        report.to_text(stored_report(), miss_rate=found),
    ):
        assert words in text and "%" not in text.split("iss", 1)[1].split("Prep", 1)[0]


def test_without_prep_the_packets_are_not_computed() -> None:
    from job_ledger.prep.prep import PrepSummary

    for result, prep, reason in (
        (stored_report(), None, "--prep was not given"),
        (dry_report(), None, "a dry run stores nothing"),
        (stored_report(), PrepSummary.skipped("PROFILE_TEXT is empty"), "PROFILE_TEXT is empty"),
    ):
        data = report.to_dict(result, prep=prep)
        assert data["prep"] == {"computed": False, "skipped_because": reason}
        markdown = report.to_markdown(result, prep=prep)
        assert f"### Prep packets\n\nNot computed: {reason}.\n" in markdown
        assert f"Prep:     not computed ({reason})" in report.to_text(result, prep=prep)


def test_the_prep_story_in_every_format() -> None:
    store = MemoryStore()
    summary = scenario.prep_story(store, store.mark, store.add_source)
    ((_, packet),) = store.packets
    cost = pricing.usd(packet.cost)
    result = stored_report()
    data = report.to_dict(result, prep=summary)
    prep = data["prep"]
    assert (prep["requests"], prep["already_made"], prep["made"]) == (1, 0, 1)
    assert prep["sources"] == {"attempted": 3, "fetched": 2, "blocked": 1, "failed": 0}
    assert (prep["lines"], prep["quote_checks"]) == (6, {"passed": 4, "failed": 1})
    assert prep["second_pass"] == {
        "supported": 1,
        "partly_supported": 1,
        "not_supported": 1,
        "not_checkable": 1,
    }
    assert prep["claims"] == {"shown": 1, "flagged": 1, "dropped": 4}
    assert {k: v for k, v in prep["dropped"].items() if v} == {
        "no_citation": 1,
        "quote_not_found": 1,
        "not_supported": 1,
        "not_checkable": 1,
    }
    # Every line is shown, flagged or dropped, and every dropped one has one reason.
    assert sum(prep["claims"].values()) == prep["lines"]
    assert sum(prep["dropped"].values()) == prep["claims"]["dropped"]
    assert (prep["spending"]["calls"], prep["spending"]["cost_usd"]) == (6, cost)
    assert json.loads(json.dumps(data)) == data
    markdown = report.to_markdown(result, prep=summary)
    for line in (
        "| Shortlisted postings | 1 |",
        "| Packets made | 1 |",
        "| Not made | none |",
        "| Waiting for a later run | none |",
        "| Sources | attempted 3, fetched 2, blocked 1 |",
        "| Quote checks | passed 4, failed 1 |",
        "| Claims | shown 1, flagged 1, dropped 4 |",
        f"| Cost | ${cost} of a $3.00 cap |",
        "| Calls stopped | no |",
    ):
        assert f"\n{line}\n" in markdown
    text = report.to_text(result, prep=summary)
    assert (
        "Prep:     1 shortlisted, 0 with a packet already, 1 made, not made: none, "
        f"waiting: none; 6 calls, ${cost} of a $3.00 cap\n"
    ) in text
    for output in (json.dumps(data), markdown, text):
        for private in ("Story Co", "storyco", "example.com/about", "hikers", "Python"):
            assert private not in output


def test_a_refused_prep_call_is_explained() -> None:
    store = MemoryStore()
    summary = scenario.prep_once(
        store,
        FakeClaude([ApiFailure(ApiFailureKind.NO_API_CREDIT, http_status=402)]),
        before=lambda: store.mark(scenario.STORY_ID[1], "shortlisted"),
    )
    markdown = report.to_markdown(stored_report(), prep=summary)
    assert "| Waiting for a later run | no API credit 1 |" in markdown
    assert "| Calls stopped | no API credit |" in markdown
    assert "\nThe Claude API refused calls, so the run exits 5.\n" in markdown


# --- Applications (SPEC.md 6.6) ------------------------------------------------------


def test_without_drafting_the_applications_are_not_computed() -> None:
    from job_ledger.applying.drafts import DraftSummary

    for result, drafts, reason in (
        (stored_report(), None, "--draft was not given"),
        (dry_report(), None, "a dry run stores nothing"),
        (stored_report(), DraftSummary.skipped("PROFILE_TEXT is empty"), "PROFILE_TEXT is empty"),
    ):
        data = report.to_dict(result, drafts=drafts)
        assert data["applying"] == {"computed": False, "skipped_because": reason}
        markdown = report.to_markdown(result, drafts=drafts)
        assert f"### Applications\n\nNot computed: {reason}.\n" in markdown
        assert f"Applying: not computed ({reason})" in report.to_text(result, drafts=drafts)


def test_the_application_story_in_every_format() -> None:
    store = MemoryStore()
    summary = scenario.application_story(store, store.mark, store.ask)
    ((_, application),) = store.applications
    cost = pricing.usd(application.cost)
    result = stored_report()
    data = report.to_dict(result, drafts=summary)
    applying = data["applying"]
    assert (applying["requests"], applying["already_made"], applying["made"]) == (1, 0, 1)
    assert {k: v for k, v in applying["questions"].items() if v} == {
        "draft": 2,
        "work_authorization": 1,
        "sensitive": 1,
    }
    assert {k: v for k, v in applying["outcomes"].items() if v} == {
        "drafted": 1,
        "no_fact": 1,
        "left": 2,
    }
    # Every sentence is kept or rejected, and every rejected one has one reason.
    assert applying["sentences"] == {"written": 5, "kept": 1}
    assert sum(applying["rejected"].values()) == 4
    assert (applying["spending"]["purpose"], applying["spending"]["cost_usd"]) == ("applying", cost)
    assert applying["submitted"] == 0
    assert json.loads(json.dumps(data)) == data
    markdown = report.to_markdown(result, drafts=summary)
    for line in (
        "| Asked for by the owner | 1 |",
        "| Applications made | 1 |",
        "| Not made | none |",
        "| Resume lines chosen | 3 |",
        "| Sentences | written 5, kept 1 |",
        "| Submitted | 0: the owner submits every application |",
        f"| Cost | ${cost} of a $1.00 cap |",
    ):
        assert f"\n{line}\n" in markdown
    text = report.to_text(result, drafts=summary)
    assert (
        "Applying: 1 asked for, 0 answered already, 1 made, not made: none, waiting: none; "
        f"2 calls, ${cost} of a $1.00 cap; none submitted\n"
    ) in text
    for output in (json.dumps(data), markdown, text):
        for private in ("Story Co", "storyco", "Sample Labs", "nightly", "salary", "project"):
            assert private not in output


# --- Ratings of the matches ----------------------------------------------------------


def test_without_rating_the_ratings_are_not_computed() -> None:
    from job_ledger.matching.rating import RatingSummary

    for result, ratings, reason in (
        (stored_report(), None, "--rate was not given"),
        (dry_report(), None, "a dry run stores nothing"),
        (stored_report(), RatingSummary.skipped("PROFILE_TEXT is empty"), "PROFILE_TEXT is empty"),
    ):
        data = report.to_dict(result, ratings=ratings)
        assert data["rating"] == {"computed": False, "skipped_because": reason}
        markdown = report.to_markdown(result, ratings=ratings)
        assert f"### Ratings of the matches\n\nNot computed: {reason}.\n" in markdown
        assert f"Rating:   not computed ({reason})" in report.to_text(result, ratings=ratings)


def test_the_ratings_in_every_format() -> None:
    store = MemoryStore()
    claude = FakeClaude(
        [
            scenario.rating_reply(5, 4),
            scenario.rating_reply(3, 4),
            scenario.rating_reply(text="not an answer"),
        ]
    )
    summary = scenario.rate_once(store, claude)
    cost = pricing.usd(
        sum(call["cost_usd"] for call in store.api_calls.values() if call["purpose"] == "rating")
    )
    result = stored_report()
    data = report.to_dict(result, ratings=summary)
    rating = data["rating"]
    assert (rating["matches_to_rate"], rating["rated"]) == (3, 2)
    assert rating["not_rated"] == {"model_refused": 0, "output_cut_off": 0, "output_invalid": 1}
    assert rating["experience"] == {"1": 0, "2": 0, "3": 1, "4": 0, "5": 1}
    assert rating["chance"] == {"1": 0, "2": 0, "3": 0, "4": 2, "5": 0}
    assert (rating["spending"]["purpose"], rating["spending"]["cost_usd"]) == ("rating", cost)
    assert json.loads(json.dumps(data)) == data
    markdown = report.to_markdown(result, ratings=summary)
    for line in (
        "| Open matches to rate | 3 |",
        "| Rated | 2 |",
        "| Not rated | output invalid 1 |",
        "| Waiting for a later run | none |",
        "| Experience, by score | 5: 1, 3: 1 |",
        "| Chance of an interview, by score | 4: 2 |",
        f"| Cost | ${cost} of a $2.00 cap |",
    ):
        assert f"\n{line}\n" in markdown
    text = report.to_text(result, ratings=summary)
    assert (
        "Rating:   3 matches to rate, 2 rated, not rated: output invalid 1, waiting: none; "
        f"3 calls, ${cost} of a $2.00 cap\n"
    ) in text
    for output in (json.dumps(data), markdown, text):
        for private in ("Story Co", "storyco", "example service", "one language"):
            assert private not in output


# --- Rough scores of the list's jobs --------------------------------------------------


def test_without_rough_scores_they_are_not_computed() -> None:
    from job_ledger.matching.rough import RoughSummary

    unset = "SECOND_SOURCE_URL is not set"
    for result, roughs, reason in (
        (stored_report(), None, "--rough was not given"),
        (dry_report(), None, "a dry run stores nothing"),
        (stored_report(), RoughSummary.skipped(unset), unset),
    ):
        data = report.to_dict(result, roughs=roughs)
        assert data["rough"] == {"computed": False, "skipped_because": reason}
        markdown = report.to_markdown(result, roughs=roughs)
        assert f"### Rough scores of the list's jobs\n\nNot computed: {reason}.\n" in markdown
        assert f"Rough:    not computed ({reason})" in report.to_text(result, roughs=roughs)


def test_the_rough_scores_in_every_format(monkeypatch: pytest.MonkeyPatch) -> None:
    from job_ledger.matching import rough

    monkeypatch.setattr(rough, "BATCH", 3)
    store = MemoryStore()
    claude = FakeClaude(
        [
            scenario.rough_reply(1, scenario.rough_item(2, False, 1, 3), 3),
            scenario.rough_reply(text="not an answer"),
        ]
    )
    jobs = [ListJob(f"entry-{n}", title=f"SENTINEL-TITLE {n}") for n in range(1, 5)]
    summary = scenario.rough_once(store, claude, jobs)
    cost = pricing.usd(
        sum(
            call["cost_usd"]
            for call in store.api_calls.values()
            if call["purpose"] == "rough_rating"
        )
    )
    result = stored_report()
    data = report.to_dict(result, roughs=summary)
    found = data["rough"]
    assert (found["jobs_to_score"], found["scored"]) == (4, 3)
    assert (found["fits"], found["other"]) == (2, 1)
    assert found["not_scored"] == {"model_refused": 0, "output_cut_off": 0, "output_invalid": 1}
    assert not any(found["waiting"].values())
    assert found["experience"] == {"1": 1, "2": 0, "3": 0, "4": 2, "5": 0}
    assert found["chance"] == {"1": 0, "2": 0, "3": 3, "4": 0, "5": 0}
    spending = found["spending"]
    assert (spending["purpose"], spending["cost_usd"]) == ("rough_rating", cost)
    assert spending["run_cap_usd"] == "5.00"
    assert json.loads(json.dumps(data)) == data
    # After the ratings, and nothing else of the report changes.
    keys = list(data)
    assert keys.index("rough") == keys.index("rating") + 1
    without = report.to_dict(result)
    assert {key for key in data if data[key] != without[key]} == {"rough"}
    markdown = report.to_markdown(result, roughs=summary)
    assert markdown.index("### Ratings of the matches") < markdown.index("### Rough scores")
    for line in (
        "| Listed jobs to score | 4 |",
        "| Scored | 3 |",
        "| Of the owner's kinds of role | 2 |",
        "| Other work | 1 |",
        "| Not scored | output invalid 1 |",
        "| Waiting for a later run | none |",
        "| Experience, by score | 4: 2, 1: 1 |",
        "| Chance of an interview, by score | 3: 3 |",
        f"| Cost | ${cost} of a $5.00 cap |",
    ):
        assert f"\n{line}\n" in markdown
    text = report.to_text(result, roughs=summary)
    assert (
        "Rough:    4 listed jobs to score, 3 scored (2 of the owner's kinds of role, 1 other "
        "work), not scored: output invalid 1, waiting: none; "
        f"2 calls, ${cost} of a $5.00 cap\n"
    ) in text
    for output in (json.dumps(data), markdown, text):
        for private in ("Listed Co", "SENTINEL-TITLE", "invented reason"):
            assert private not in output


def test_the_decisions_report_holds_no_reason_title_or_posting_id() -> None:
    claude = FakeClaude([model_reply("match", reason="SENTINEL-REASON fits the profile.")])
    result, summary = scenario.decide_once(
        MemoryStore(),
        [scenario.intern(1, title="SENTINEL-TITLE Intern")],
        scenario.story_settings(),
        claude,
    )
    for output in (
        json.dumps(report.to_dict(result, decisions=summary)),
        report.to_markdown(result, decisions=summary),
        report.to_text(result, decisions=summary),
    ):
        for secret in ("SENTINEL", "storyco", "Story Co", "Example Studies", "Harbor City"):
            assert secret not in output
