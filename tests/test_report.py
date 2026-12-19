from __future__ import annotations

import json
from typing import Any

import scenario
from fakes import CountingClient, FakeSource, MemoryStore, board, posting
from job_ledger import report
from job_ledger.boards import Adapter, FetchResult
from job_ledger.discovery import RunReport, run_discovery
from job_ledger.models import BoardConfig, ErrorKind, FetchError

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
        "failed": 1,
        "skipped": 0,
        "not_covered": 1,
    }
    assert sum(data["boards"][key] for key in ("checked", "failed", "skipped", "not_covered")) == 3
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
        *(report.board_line(record, 1, 3) for record in result.records),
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
    assert "Example Co" in report.board_line(result.records[0], 1, 3, show_names=True)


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
    assert data["report_version"] == 1
    assert data["requests"] == {"sent": 2, "cap": 26}
    assert data["started_at"].startswith("2026-01-06T13:17:00")


def test_progress_lines() -> None:
    result = stored_report()
    ok, missing, unsupported = result.records
    assert report.board_line(ok, 1, 3) == (
        "[1/3] greenhouse #1: ok, 3 postings (1 new, 0 backlog, 1 changed, 1 closed, 0 reopened)"
    )
    assert report.board_line(missing, 2, 3) == (
        "[2/3] greenhouse #2: not_found, not_found: no board exists at this address"
    )
    assert report.board_line(unsupported, 3, 3) == (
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
        + report.board_line(result.records[0], 1, 1)
    )
    assert "secret" not in everything.lower()
    shown = report.to_dict(result, show_names=True)
    assert shown["board_results"][0]["ats"] == "secretstartup"
    assert shown["not_covered"] == ["Secret Startup (secretstartup:jobs)"]


def test_the_vendors_name_for_a_company_is_shown_only_with_names() -> None:
    item = board("greenhouse", "co1")

    def fetch(client: Any, of: BoardConfig) -> FetchResult:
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
        + report.board_line(result.records[0], 1, 1)
    )
    assert "Vendor Named" not in hidden
    shown = report.to_dict(result, show_names=True)
    assert shown["board_results"][0]["vendor_company_name"] == "Vendor Named Co"
    assert "Vendor Named Co" in report.board_line(result.records[0], 1, 1, show_names=True)
