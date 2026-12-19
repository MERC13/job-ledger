from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_ledger import cli
from job_ledger.http import DEFAULT_USER_AGENT, PoliteClient

LIST = """
[[board]]
company = "Example Co"
ats = "greenhouse"
token = "exampleco"

[[board]]
company = "Sample Ltd"
ats = "lever"
token = "sampleltd"

[[board]]
company = "Third Inc"
ats = "ashby"
token = "ThirdInc"

[[board]]
company = "Fourth GmbH"
ats = "workday"
token = "fourth"
"""

Handler = Callable[[httpx.Request], httpx.Response]


def healthy(request: httpx.Request) -> httpx.Response:
    """Answer like three small, healthy boards."""
    if request.url.host == "boards-api.greenhouse.io":
        job = {"id": 1, "title": "Software Engineer", "content": "&lt;p&gt;Build.&lt;/p&gt;"}
        return httpx.Response(200, json={"jobs": [job], "meta": {"total": 1}})
    if request.url.host == "api.lever.co":
        if "skip" in request.url.params:
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=[{"id": "a-1", "text": "Analyst"}])
    return httpx.Response(200, json={"jobs": [{"id": "b-1", "title": "Designer"}]})


@pytest.fixture
def companies(tmp_path: Path) -> Path:
    path = tmp_path / "companies.toml"
    path.write_text(LIST, encoding="utf-8")
    return path


class Wire:
    """The fake network behind the command: what was asked, and how it answers."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.handler: Handler = healthy

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    """Route the command's HTTP client to a fake transport and record requests."""
    fake = Wire()

    def fake_client(**options: Any) -> PoliteClient:
        return PoliteClient(
            transport=httpx.MockTransport(fake.handle), sleep=lambda seconds: None, **options
        )

    monkeypatch.setattr(cli, "PoliteClient", fake_client)
    for name in ("DATABASE_URL", "JOB_LEDGER_USER_AGENT", "GITHUB_SHA"):
        monkeypatch.delenv(name, raising=False)
    return fake


def test_dry_run_reads_every_board_and_reports(
    companies: Path,
    wire: Wire,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report_path = tmp_path / "report.json"
    summary_path = tmp_path / "summary.md"
    summary_path.write_text("earlier text\n", encoding="utf-8")
    code = cli.main(
        [
            "discover",
            "--companies",
            str(companies),
            "--dry-run",
            "--report-json",
            str(report_path),
            "--summary-file",
            str(summary_path),
        ]
    )
    assert code == cli.EXIT_OK
    assert {request.method for request in wire.requests} == {"GET"}
    assert len(wire.requests) == 4, "one read each, plus the Lever follow-up"

    captured = capsys.readouterr()
    assert "Boards:   4 listed, 3 checked, 0 failed, 0 skipped, 1 not covered" in captured.out
    assert "Postings: 3 seen" in captured.out
    assert "[1/4] greenhouse #1: ok, 1 postings" in captured.err

    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["dry_run"] is True
    assert data["boards"]["checked"] == 3
    assert data["requests"] == {"sent": 4, "cap": 28}
    summary = summary_path.read_text(encoding="utf-8")
    assert summary.startswith("earlier text\n## Discovery dry run")


def test_names_stay_out_of_output_by_default(
    companies: Path,
    wire: Wire,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report_path = tmp_path / "report.json"
    cli.main(
        ["discover", "--companies", str(companies), "--dry-run", "--report-json", str(report_path)]
    )
    captured = capsys.readouterr()
    everything = captured.out + captured.err + report_path.read_text(encoding="utf-8")
    for secret in ("Example Co", "exampleco", "Sample Ltd", "sampleltd", "ThirdInc", "Fourth"):
        assert secret not in everything


def test_show_names_puts_names_in_output(
    companies: Path, wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(["discover", "--companies", str(companies), "--dry-run", "--show-names"])
    assert "Example Co (greenhouse:exampleco)" in capsys.readouterr().err


def test_request_logging_of_the_http_library_is_silenced(companies: Path, wire: Wire) -> None:
    # httpx logs every address at INFO, which would name private boards.
    cli.main(["discover", "--companies", str(companies), "--dry-run"])
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


def test_exit_code_when_too_many_boards_fail(
    companies: Path, wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    def one_missing(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.ashbyhq.com":
            return httpx.Response(404)
        return healthy(request)

    wire.handler = one_missing
    arguments = ["discover", "--companies", str(companies), "--dry-run"]
    assert cli.main(arguments) == cli.EXIT_RUN_FAILED, "1 of 3 readable boards is over a fifth"
    assert "Error:    ashby #3: not_found" in capsys.readouterr().out
    assert cli.main([*arguments, "--max-unread-share", "0.5"]) == cli.EXIT_OK


def test_exit_code_when_nothing_can_be_read(companies: Path, wire: Wire) -> None:
    wire.handler = lambda request: httpx.Response(403)
    code = cli.main(
        ["discover", "--companies", str(companies), "--dry-run", "--max-unread-share", "1"]
    )
    assert code == cli.EXIT_RUN_FAILED


def test_without_dry_run_a_database_address_is_required(
    companies: Path, wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["discover", "--companies", str(companies)]) == cli.EXIT_USAGE
    assert "DATABASE_URL is not set" in capsys.readouterr().err
    assert wire.requests == []


def test_a_bad_company_list_is_a_usage_error(
    tmp_path: Path, wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "companies.toml"
    path.write_text('[[board]]\ncompany = "Secret Startup"\nats = "lever"\n', encoding="utf-8")
    assert cli.main(["discover", "--companies", str(path), "--dry-run"]) == cli.EXIT_USAGE
    error = capsys.readouterr().err
    assert "board entry 1: token" in error
    assert "Secret" not in error
    assert wire.requests == []


def test_user_agent_can_be_replaced_from_the_environment(
    companies: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli.main(["discover", "--companies", str(companies), "--dry-run"])
    assert wire.requests[0].headers["user-agent"] == DEFAULT_USER_AGENT
    wire.requests.clear()
    monkeypatch.setenv(
        "JOB_LEDGER_USER_AGENT", "example-reader/1.0 (contact: jobs-bot at example.org)"
    )
    cli.main(["discover", "--companies", str(companies), "--dry-run"])
    assert wire.requests[0].headers["user-agent"].startswith("example-reader/1.0")


@pytest.mark.parametrize("value", ["two\nlines", "caf\u00e9-reader", "x" * 201])
def test_an_unusable_user_agent_is_refused(
    value: str,
    companies: Path,
    wire: Wire,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JOB_LEDGER_USER_AGENT", value)
    assert cli.main(["discover", "--companies", str(companies), "--dry-run"]) == cli.EXIT_USAGE
    assert wire.requests == []


def test_migrate_needs_a_database_address(wire: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["migrate"]) == cli.EXIT_USAGE
    assert "DATABASE_URL is not set" in capsys.readouterr().err


def test_a_database_error_does_not_print_the_address(
    companies: Path,
    wire: Wire,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import psycopg

    def refuse(url: str) -> Any:
        raise psycopg.OperationalError(f"connection to {url} failed")

    monkeypatch.setenv("DATABASE_URL", "postgresql://owner:hunter2@db.example.net:5432/ledger")
    monkeypatch.setattr(cli, "connect", refuse)
    assert cli.main(["discover", "--companies", str(companies)]) == cli.EXIT_DATABASE
    error = capsys.readouterr().err
    assert "database failure: OperationalError" in error
    assert "hunter2" not in error
    assert "db.example.net" not in error
    assert wire.requests == []


def test_code_version_includes_the_commit_when_known(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    assert cli._code_version() == "0.1.0"
    monkeypatch.setenv("GITHUB_SHA", "0123456789abcdef0123456789abcdef01234567")
    assert cli._code_version() == "0.1.0+0123456789ab"
