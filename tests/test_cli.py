from __future__ import annotations

import base64
import contextlib
import io
import json
import logging
import os
import sys
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

import scenario
from fakes import FakeClaude, ListJob, MemoryStore, model_reply
from job_ledger import cli
from job_ledger.applying.questions import make_question
from job_ledger.boards.company_list import load_boards
from job_ledger.claude.messages import ApiFailure, ApiFailureKind
from job_ledger.cli import discover, wiring
from job_ledger.cli.shared import code_version
from job_ledger.discovery.state import Sweep
from job_ledger.migrate import load_migrations
from job_ledger.models import BoardConfig
from job_ledger.public_list.estimate import estimate
from job_ledger.public_list.second_source import MissRateSummary
from job_ledger.storage.connection import RUN_LOCK_KEY
from job_ledger.web.http import DEFAULT_USER_AGENT, Limits, PoliteClient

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
    """Answer like three small, healthy boards, and like their hosts' robots.txt."""
    if request.url.path == "/robots.txt":
        if request.url.host == "api.lever.co":
            return httpx.Response(200, text="User-agent: *\nAllow: /\nCrawl-delay: 1\n")
        return httpx.Response(404)
    if request.url.host == "boards-api.greenhouse.io":
        job = {"id": 1, "title": "Software Engineer", "content": "&lt;p&gt;Build.&lt;/p&gt;"}
        return httpx.Response(200, json={"jobs": [job], "meta": {"total": 1}})
    if request.url.host == "api.lever.co":
        if "skip" in request.url.params:
            return httpx.Response(200, json=[])
        item = {"id": "a-1", "text": "Analyst", "descriptionPlain": "Count things."}
        return httpx.Response(200, json=[item])
    job = {"id": "b-1", "title": "Designer", "descriptionHtml": "<p>Draw.</p>"}
    return httpx.Response(200, json={"jobs": [job]})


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
        # What the command built its client with.
        self.options: dict[str, Any] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    """Route the command's HTTP client to a fake transport and record requests."""
    fake = Wire()

    def fake_client(**options: Any) -> PoliteClient:
        fake.options = options
        return PoliteClient(
            transport=httpx.MockTransport(fake.handle), sleep=lambda seconds: None, **options
        )

    monkeypatch.setattr(wiring, "PoliteClient", fake_client)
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
    assert len(wire.requests) == 7, "robots.txt per host, one read each, the Lever follow-up"
    assert [request.url.path for request in wire.requests].count("/robots.txt") == 3

    captured = capsys.readouterr()
    assert (
        "Boards:   4 listed, 3 checked, 0 recently read, 0 failed, 0 skipped, 1 not covered"
        in captured.out
    )
    assert "Postings: 3 seen" in captured.out
    assert "[1/4] greenhouse #1: ok, 1 postings" in captured.err

    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["dry_run"] is True
    assert data["boards"]["checked"] == 3
    assert data["requests"] == {"sent": 7, "cap": 28}
    # The cap in the report is the one the client enforced: 2 per board, plus 20.
    assert wire.options["limits"].max_requests == 28
    summary = summary_path.read_text(encoding="utf-8")
    assert summary.startswith("earlier text\n## Discovery dry run")


def test_a_missing_output_folder_is_refused_before_any_request(
    companies: Path, wire: Wire, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for option in ("--report-json", "--summary-file"):
        path = tmp_path / "no-such-folder" / "out.txt"
        code = cli.main(["discover", "--companies", str(companies), "--dry-run", option, str(path)])
        assert code == cli.EXIT_USAGE
        assert f"{option}: the folder for this file does not exist" in capsys.readouterr().err
    folder = cli.main(
        ["discover", "--companies", str(companies), "--dry-run", "--report-json", str(tmp_path)]
    )
    assert folder == cli.EXIT_USAGE
    assert wire.requests == []


def test_an_output_that_cannot_be_written_is_reported_after_the_run(
    companies: Path,
    wire: Wire,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The folder vanishes between the check and the write.
    monkeypatch.setattr(discover, "check_output", lambda path, option: None)
    report_path = tmp_path / "report.json"
    missing = tmp_path / "gone" / "summary.md"
    code = cli.main(
        [
            "discover",
            "--companies",
            str(companies),
            "--dry-run",
            "--summary-file",
            str(missing),
            "--report-json",
            str(report_path),
        ]
    )
    assert code == cli.EXIT_USAGE
    captured = capsys.readouterr()
    assert "Boards:   4 listed, 3 checked" in captured.out, "the report is still printed"
    assert "error: could not write the summary file:" in captured.err
    assert json.loads(report_path.read_text(encoding="utf-8"))["boards"]["checked"] == 3


def test_a_name_the_console_cannot_show_does_not_stop_the_report(
    tmp_path: Path, wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "companies.toml"
    path.write_text(LIST.replace("Third Inc", "Third \u4f8b Inc"), encoding="utf-8")

    def ashby_missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if request.url.host == "api.ashbyhq.com" else healthy(request)

    wire.handler = ashby_missing
    # A Windows console that cannot show every character.
    console = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", console)
    arguments = ["discover", "--companies", str(path), "--dry-run", "--show-names"]
    assert cli.main([*arguments, "--max-unread-share", "1"]) == cli.EXIT_OK
    console.flush()
    assert b"Third \\u4f8b Inc (ashby:ThirdInc): not_found" in console.buffer.getvalue()


def test_an_unexpected_error_has_its_own_exit_code(
    companies: Path,
    wire: Wire,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("a detail that could name a board")

    monkeypatch.setattr(discover, "run_discovery", broken)
    code = cli.main(["discover", "--companies", str(companies), "--dry-run"])
    assert code == cli.EXIT_INTERNAL
    error = capsys.readouterr().err
    assert "error: unexpected RuntimeError; run again with --verbose for details" in error
    assert "a detail that could name a board" not in error


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            'connection to server at "db.example.net" (192.0.2.1), port 5432 failed: '
            "Connection refused",
            "the database server refused the connection (OperationalError)",
        ),
        (
            'could not translate host name "db.example.net" to address',
            "the database host name could not be found (OperationalError)",
        ),
        (
            'connection to server at "db.example.net" failed: FATAL:  password '
            'authentication failed for user "owner"',
            "the database refused the user name or password (OperationalError)",
        ),
        (
            "connection failed: timeout expired",
            "the connection to the database timed out (OperationalError)",
        ),
        ("something new and unexpected", "OperationalError"),
    ],
)
def test_connection_failures_get_a_cause_without_the_address(message: str, expected: str) -> None:
    assert cli.database_failure(psycopg.OperationalError(message)) == expected


def test_server_errors_are_described_by_their_code() -> None:
    described = cli.database_failure(psycopg.errors.InvalidPassword("for user owner"))
    assert (
        described
        == "the database refused the user name or password (InvalidPassword, SQLSTATE 28P01)"
    )
    other = cli.database_failure(psycopg.errors.DiskFull("on the volume"))
    assert other == "DiskFull, SQLSTATE 53100"


def test_names_stay_out_of_output_by_default(
    companies: Path,
    wire: Wire,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report_path = tmp_path / "report.json"
    summary_path = tmp_path / "summary.md"
    cli.main(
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
    captured = capsys.readouterr()
    everything = (
        captured.out
        + captured.err
        + report_path.read_text(encoding="utf-8")
        + summary_path.read_text(encoding="utf-8")
    )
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


def test_the_unread_share_defaults_to_a_fifth() -> None:
    # SPEC.md, section 6.1.
    arguments = cli.build_parser().parse_args(["discover", "--companies", "list.toml"])
    assert arguments.max_unread_share == 0.2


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
    assert cli.main(["migrate", "--verbose"]) == cli.EXIT_USAGE


@pytest.mark.parametrize(
    "url",
    [
        # A password with an unescaped "@", ":" or "/" that libpq misreads.
        "postgresql://owner:hunt@er2@db.example.net:5432/ledger",
        "postgresql://owner:hunter2/x@db.example.net/ledger",
        "postgresql://owner:hunter2@db.example.net:5432/ledger?sslmode=%zz",
    ],
)
def test_an_unusable_database_address_is_never_echoed(
    url: str,
    companies: Path,
    wire: Wire,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("DATABASE_URL", url)
    # Under pytest the debug log goes to caplog, not to the captured stderr.
    with caplog.at_level(logging.DEBUG):
        discover = cli.main(["discover", "--companies", str(companies), "--verbose"])
        migrate = cli.main(["migrate", "--verbose"])
    assert (discover, migrate) == (cli.EXIT_USAGE, cli.EXIT_USAGE)
    error = capsys.readouterr().err
    assert error.startswith("error: DATABASE_URL")
    for part in ("hunt", "er2", "db.example", "owner"):
        assert part not in error
        assert part not in caplog.text
    assert wire.requests == []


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
    monkeypatch.setattr(wiring, "connect", refuse)
    assert cli.main(["discover", "--companies", str(companies)]) == cli.EXIT_DATABASE
    error = capsys.readouterr().err
    assert "database failure: OperationalError" in error
    assert "hunter2" not in error
    assert "db.example.net" not in error
    assert wire.requests == []


# --- Against PostgreSQL ---------------------------------------------------------


@pytest.fixture
def database(pg_conn: Any, wire: Wire, monkeypatch: pytest.MonkeyPatch) -> Any:
    """An empty test database that the command reaches through DATABASE_URL."""
    # After ``wire``, which clears DATABASE_URL.
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    return pg_conn


def _count(conn: Any, table: str) -> int:
    row = conn.execute(f"select count(*) from job_ledger.{table}").fetchone()
    return int(row[0])


@pytest.mark.postgres
def test_migrate_applies_once_then_has_nothing_to_do(
    database: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["migrate"]) == cli.EXIT_OK
    applied = "".join(f"applied {migration.name}\n" for migration in load_migrations())
    assert capsys.readouterr().out == applied
    assert cli.main(["migrate"]) == cli.EXIT_OK
    assert capsys.readouterr().out == "nothing to apply: the database is up to date\n"


@pytest.mark.postgres
def test_discover_before_migrate_stops_before_any_request(
    database: Any, companies: Path, wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["discover", "--companies", str(companies)]) == cli.EXIT_DATABASE
    waiting = (
        f"{len(load_migrations())} migration(s) behind the code: run the migrate command first"
    )
    assert waiting in capsys.readouterr().err
    assert wire.requests == []


@pytest.mark.postgres
def test_discover_stops_when_another_run_holds_the_lock(
    database: Any, companies: Path, wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["migrate"]) == cli.EXIT_OK
    database.execute("select pg_advisory_lock(%s)", (RUN_LOCK_KEY,))
    assert cli.main(["discover", "--companies", str(companies)]) == cli.EXIT_DATABASE
    assert "another discovery run is writing to this database" in capsys.readouterr().err
    assert wire.requests == []
    assert _count(database, "runs") == 0


@pytest.mark.postgres
def test_discover_stores_what_it_read(
    database: Any, companies: Path, wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["migrate"]) == cli.EXIT_OK
    code = cli.main(["discover", "--companies", str(companies), "--triggered-by", "test"])
    assert code == cli.EXIT_OK
    assert "Discovery run: complete" in capsys.readouterr().out
    assert (_count(database, "boards"), _count(database, "board_fetches")) == (4, 4)
    assert _count(database, "postings") == 3
    run = database.execute(
        "select status, triggered_by, requests_sent, finished_at is not null from job_ledger.runs"
    ).fetchall()
    assert run == [("complete", "test", 7, True)]


def test_code_version_includes_the_commit_when_known(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    assert code_version() == "0.1.0"
    monkeypatch.setenv("GITHUB_SHA", "0123456789abcdef0123456789abcdef01234567")
    assert code_version() == "0.1.0+0123456789ab"


# --- add-board ------------------------------------------------------------------


def test_add_board_prints_an_entry_and_requests_nothing(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(["add-board", "https://jobs.lever.co/exampleco/abc", "--company", "Example Co"])
    assert code == cli.EXIT_OK
    assert capsys.readouterr().out == (
        '[[board]]\ncompany = "Example Co"\nats = "lever"\ntoken = "exampleco"\n'
    )
    assert wire.requests == []


def test_add_board_names_the_company_after_the_board_by_default(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["add-board", "jobs.ashbyhq.com/exampleco"]) == cli.EXIT_OK
    assert 'company = "exampleco"' in capsys.readouterr().out


def test_add_board_appends_to_a_list_that_stays_valid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "companies.toml"
    path.write_bytes(
        b'\xef\xbb\xbf# my list\r\n[[board]]\r\ncompany = "Example Co"\r\n'
        b'ats = "greenhouse"\r\ntoken = "exampleco"'
    )
    arguments = ["add-board", "https://jobs.eu.lever.co/sampleco", "--company", "Sample Co"]
    assert cli.main([*arguments, "--to", str(path)]) == cli.EXIT_OK
    assert "now lists 2 enabled boards" in capsys.readouterr().err
    assert path.read_bytes().endswith(
        b'token = "exampleco"\r\n\r\n[[board]]\r\ncompany = "Sample Co"\r\nats = "lever"\r\n'
        b'token = "sampleco"\r\nregion = "eu"\r\n'
    )
    boards = load_boards(path)
    assert [(item.company, item.region) for item in boards] == [
        ("Example Co", "global"),
        ("Sample Co", "eu"),
    ]


def test_add_board_starts_a_list_that_does_not_exist(tmp_path: Path) -> None:
    path = tmp_path / "new.toml"
    assert cli.main(["add-board", "boards.greenhouse.io/exampleco", "--to", str(path)]) == 0
    assert path.read_text(encoding="utf-8").startswith("[[board]]\n")
    assert len(load_boards(path)) == 1


def test_add_board_refuses_a_board_already_listed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "companies.toml"
    path.write_text('[[board]]\ncompany = "X"\nats = "lever"\ntoken = "ExampleCo"\n', "utf-8")
    before = path.read_bytes()
    # Lever names are compared without regard to case.
    code = cli.main(["add-board", "jobs.lever.co/exampleco", "--to", str(path)])
    assert code == cli.EXIT_USAGE
    assert "nothing was added: board entries 1 and 2 are the same board" in capsys.readouterr().err
    assert path.read_bytes() == before


def test_add_board_explains_a_link_it_does_not_recognise(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["add-board", "https://careers.example.com/jobs"]) == cli.EXIT_USAGE
    error = capsys.readouterr().err
    assert error.startswith("error: this link does not show which job board it belongs to")


def test_add_board_marks_a_system_that_is_not_read_yet(
    capsys: pytest.CaptureFixture[str],
) -> None:
    link = "https://exampleco.wd1.myworkdayjobs.com/External"
    assert cli.main(["add-board", link, "--company", "Example Co"]) == cli.EXIT_OK
    assert "not read yet" in capsys.readouterr().out


# --- discover --decide ----------------------------------------------------------

DECIDE_VARIABLES = (
    "CLAUDE_MODEL",
    "MATCH_RUN_CAP_USD",
    "CLAUDE_MONTHLY_BUDGET_USD",
    "MATCH_MONTHLY_CAP_USD",
    "CLAUDE_BUDGET_SINCE",
    "PREP_RUN_CAP_USD",
    "RATE_RUN_CAP_USD",
    "ROUGH_RUN_CAP_USD",
    "SECOND_SOURCE_URL",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_CUSTOM_HEADERS",
    "PROFILE_TEXT",
    "PREFERENCES_TOML",
    "GITHUB_ACTIONS",
)
PROFILE = "# Profile for matching\n\n- SENTINEL-PROFILE in Example Studies\n"
# Full-time roles, so the healthy boards' three postings pass the free rules.
PREFERENCES = """
[search]
employment_types = ["full-time"]
[roles]
families = ["Example work SENTINEL-PREFS"]
[locations]
country = "US"
"""
KEY = "sk-test-SENTINEL-KEY"


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


@pytest.fixture
def decide_env(wire: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings for decisions with a $35 budget, and nothing else from the real environment."""
    for name in DECIDE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROFILE_TEXT", b64(PROFILE))
    monkeypatch.setenv("PREFERENCES_TOML", b64(PREFERENCES))
    monkeypatch.setenv("CLAUDE_MONTHLY_BUDGET_USD", "35")
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)


class MemoryDatabase:
    """The command's database and Claude, in memory: no server, no network."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store = MemoryStore()
        self.claude = FakeClaude()
        self.keys: list[str] = []
        monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/unused_test")
        monkeypatch.setattr(wiring, "connect", lambda url: contextlib.nullcontext(object()))
        monkeypatch.setattr(wiring, "pending_migrations", lambda conn: [])
        monkeypatch.setattr(wiring, "PgStore", lambda conn: self.store)
        monkeypatch.setattr(wiring, "make_transport", self.transport)

    def transport(self, key: str) -> FakeClaude:
        self.keys.append(key)
        return self.claude


@pytest.fixture
def memory_db(decide_env: None, monkeypatch: pytest.MonkeyPatch) -> MemoryDatabase:
    return MemoryDatabase(monkeypatch)


def decide(companies: Path, *extra: str) -> int:
    return cli.main(["discover", "--companies", str(companies), "--decide", *extra])


def test_decide_judges_the_open_postings_and_reports_the_spending(
    companies: Path, memory_db: MemoryDatabase, tmp_path: Path
) -> None:
    memory_db.claude.replies = [model_reply("match"), model_reply("no_match", "level")] * 2
    report_path = tmp_path / "report.json"
    summary_path = tmp_path / "summary.md"
    arguments = ["--report-json", str(report_path), "--summary-file", str(summary_path)]
    assert decide(companies, *arguments) == cli.EXIT_OK
    assert memory_db.keys == [KEY]
    assert len(memory_db.claude.create_calls) == 3
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["report_version"] == 10
    assert data["decisions"]["computed"] is True
    assert data["decisions"]["candidates"] == 3
    assert data["decisions"]["model"] == {"match": 2, "no_match": 1}
    assert (data["decisions"]["open_total"], data["decisions"]["open_with_outcome"]) == (3, 3)
    assert data["spending"]["calls"] == 3
    assert data["spending"]["cost_usd"] == "0.1026"
    summary = summary_path.read_text(encoding="utf-8")
    assert "### Decisions" in summary
    assert "| Cost | $0.1026 of a $1.00 cap |" in summary
    # Decided while the run still held its lock, then finished as usual.
    assert memory_db.store.runs[1]["status"] == "complete"


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("CLAUDE_MODEL", "claude-unknown-1", "CLAUDE_MODEL must be a model"),
        ("ANTHROPIC_API_KEY", "", "ANTHROPIC_API_KEY is empty"),
        ("PROFILE_TEXT", "@@@@", "PROFILE_TEXT is not valid base64"),
        ("MATCH_RUN_CAP_USD", "1.005", "MATCH_RUN_CAP_USD"),
        ("ANTHROPIC_CUSTOM_HEADERS", "x-api-key: other", "ANTHROPIC_CUSTOM_HEADERS"),
    ],
)
def test_decide_settings_that_cannot_work_stop_the_run_before_any_request(
    name: str,
    value: str,
    message: str,
    companies: Path,
    wire: Wire,
    memory_db: MemoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(name, value)
    assert decide(companies) == cli.EXIT_USAGE
    assert message in capsys.readouterr().err
    assert wire.requests == []
    assert memory_db.store.runs == {}


def test_prep_runs_before_the_decisions_and_reports_counts_only(
    companies: Path,
    memory_db: MemoryDatabase,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    memory_db.claude.replies = [model_reply("match")] * 3
    assert decide(companies) == cli.EXIT_OK
    shortlisted = min(memory_db.store.postings)
    text = memory_db.store.postings[shortlisted]["posting"].description_text
    memory_db.store.mark(shortlisted, "shortlisted")
    memory_db.store.add_source(shortlisted, scenario.ABOUT_URL)
    # The boards were read moments ago, so this run reads none and decides nothing new.
    monkeypatch.setattr(discover, "READ_FLOOR", timedelta(0))
    reader = scenario.FakeReader(scenario.page())
    agents: list[str] = []

    def make_reader(urls: Any, *, user_agent: str) -> Any:
        agents.append(user_agent)
        return reader(urls)

    monkeypatch.setattr(wiring, "make_reader", make_reader)
    line = ("SENTINEL-CLAIM.", [scenario.cite(0, text, text)])
    memory_db.claude.replies = [
        scenario.cited_reply(line),
        scenario.check_reply(note="SENTINEL-NOTE."),
        scenario.suggest_reply("SENTINEL-SUGGESTION."),
    ]
    report_path, summary_path = tmp_path / "report.json", tmp_path / "summary.md"
    capsys.readouterr()
    arguments = ["--report-json", str(report_path), "--summary-file", str(summary_path)]
    assert decide(companies, "--prep", *arguments) == cli.EXIT_OK
    assert agents == [DEFAULT_USER_AGENT]
    written = capsys.readouterr()
    report_text = report_path.read_text(encoding="utf-8")
    summary = summary_path.read_text(encoding="utf-8")
    data = json.loads(report_text)["prep"]
    assert (data["computed"], data["requests"], data["made"]) == (True, 1, 1)
    assert data["sources"] == {"attempted": 2, "fetched": 2, "blocked": 0, "failed": 0}
    assert data["spending"]["run_cap_usd"] == "3.00"
    assert "| Claims | shown 1 |" in summary
    assert "Prep:     1 shortlisted, 0 with a packet already, 1 made" in written.out
    # The packet's calls count in the window that decisions then read.
    window = json.loads(report_text)["spending"]["window_31_days"]
    assert Decimal(window["total_usd"]) > Decimal(window["matching_usd"])
    everything = report_text + summary + written.out + written.err
    for private in ("SENTINEL", "example.com/about", shortlisted, "About us"):
        assert private not in everything


def test_prep_needs_decide_and_a_cap_that_can_be_read(
    companies: Path,
    wire: Wire,
    memory_db: MemoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command = ["discover", "--companies", str(companies), "--prep"]
    assert cli.main(command) == cli.EXIT_USAGE
    assert "--prep uses the settings of --decide" in capsys.readouterr().err
    monkeypatch.setenv("PREP_RUN_CAP_USD", "lots")
    assert decide(companies, "--prep") == cli.EXIT_USAGE
    assert "PREP_RUN_CAP_USD" in capsys.readouterr().err
    assert wire.requests == []


def test_prep_is_skipped_with_the_decisions_when_the_profile_is_missing(
    companies: Path,
    memory_db: MemoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("PROFILE_TEXT", "")
    path = tmp_path / "report.json"
    assert decide(companies, "--prep", "--report-json", str(path)) == cli.EXIT_OK
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["prep"] == {"computed": False, "skipped_because": "PROFILE_TEXT is empty"}


def test_a_fault_in_prep_fails_the_run_after_the_decisions(
    companies: Path, memory_db: MemoryDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> Any:
        raise RuntimeError("invented")

    monkeypatch.setattr(memory_db.store, "prep_requests", fail)
    memory_db.claude.replies = [model_reply("match")] * 3
    assert decide(companies, "--prep") == cli.EXIT_INTERNAL
    assert len(memory_db.store.decisions) == 3
    assert memory_db.store.runs[1]["status"] == "failed"


@pytest.mark.parametrize(
    ("kind", "code"),
    [("no_api_credit", cli.EXIT_API_REFUSED), ("request_rejected", cli.EXIT_INTERNAL)],
)
def test_a_refusal_during_prep_sets_the_exit_code(
    kind: str,
    code: int,
    companies: Path,
    memory_db: MemoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory_db.claude.replies = [model_reply("match")] * 3
    assert decide(companies) == cli.EXIT_OK
    memory_db.store.mark(min(memory_db.store.postings), "shortlisted")
    monkeypatch.setattr(discover, "READ_FLOOR", timedelta(0))
    memory_db.claude.replies = [ApiFailure(ApiFailureKind(kind), http_status=400)]
    assert decide(companies, "--prep") == code


def test_drafts_come_after_prep_and_before_the_decisions_and_are_reported_as_counts(
    companies: Path,
    memory_db: MemoryDatabase,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import base64

    from job_ledger.matching.profile import build_profile

    text = build_profile(scenario.APPLY_RESUME).text
    monkeypatch.setenv("PROFILE_TEXT", base64.b64encode(text.encode()).decode())
    memory_db.claude.replies = [model_reply("match")] * 3
    assert decide(companies) == cli.EXIT_OK
    wanted = next(name for name in memory_db.store.postings if name.startswith("greenhouse:"))
    memory_db.store.mark(wanted, "shortlisted")
    memory_db.store.ask(wanted)
    monkeypatch.setattr(discover, "READ_FLOOR", timedelta(0))
    question = make_question("SENTINEL-QUESTION: what did you build?", "textarea", required=True)
    forms = scenario.FakeForms({wanted.rsplit(":", 1)[1]: (question,)})
    agents: list[str] = []

    def make_forms(*, user_agent: str) -> Any:
        agents.append(user_agent)
        return forms()

    monkeypatch.setattr(wiring, "make_forms", make_forms)
    order: list[str] = []
    for name in ("prep_requests", "application_requests", "decision_candidates"):
        real = getattr(memory_db.store, name, None)
        if real is not None:

            def noted(*args: Any, name: str = name, real: Any = real, **more: Any) -> Any:
                order.append(name)
                return real(*args, **more)

            monkeypatch.setattr(memory_db.store, name, noted)
    sentence = ("I built a nightly job in Python.", (scenario.NIGHTLY,))
    memory_db.claude.replies = [
        scenario.draft_reply(answers=[(1, "drafted", [sentence])]),
        scenario.verdicts_reply("supported"),
    ]
    memory_db.store.owner_statuses[-1] = (1, wanted, "applied")
    report_path, summary_path = tmp_path / "report.json", tmp_path / "summary.md"
    capsys.readouterr()
    arguments = ["--report-json", str(report_path), "--summary-file", str(summary_path)]
    assert decide(companies, "--prep", "--draft", *arguments) == cli.EXIT_OK
    assert order[:2] == ["prep_requests", "application_requests"]
    assert (agents, forms.closed) == ([DEFAULT_USER_AGENT], True)
    written = capsys.readouterr()
    report_text = report_path.read_text(encoding="utf-8")
    data = json.loads(report_text)["applying"]
    assert (data["computed"], data["requests"], data["made"], data["submitted"]) == (True, 1, 1, 0)
    assert data["sentences"] == {"written": 1, "kept": 1}
    assert data["spending"]["run_cap_usd"] == "1.00"
    assert "Applying: 1 asked for, 0 answered already, 1 made" in written.out
    everything = report_text + summary_path.read_text(encoding="utf-8") + written.out + written.err
    for private in ("SENTINEL", "nightly", "Sample Labs", wanted):
        assert private not in everything


def test_draft_needs_decide_and_a_cap_that_can_be_read(
    companies: Path,
    wire: Wire,
    memory_db: MemoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["discover", "--companies", str(companies), "--draft"]) == cli.EXIT_USAGE
    assert "--draft uses the settings of --decide" in capsys.readouterr().err
    monkeypatch.setenv("APPLY_RUN_CAP_USD", "lots")
    assert decide(companies, "--draft") == cli.EXIT_USAGE
    assert "APPLY_RUN_CAP_USD" in capsys.readouterr().err
    assert wire.requests == []


@pytest.mark.parametrize("broken", ["prep_requests", "application_requests"])
def test_a_fault_before_the_decisions_fails_the_run_after_every_other_step(
    broken: str, companies: Path, memory_db: MemoryDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    reached: list[str] = []

    def fail() -> Any:
        raise RuntimeError("invented")

    def reach() -> Any:
        reached.append("the other step")
        return []

    other = {"prep_requests": "application_requests", "application_requests": "prep_requests"}
    monkeypatch.setattr(memory_db.store, broken, fail)
    monkeypatch.setattr(memory_db.store, other[broken], reach)
    memory_db.claude.replies = [model_reply("match")] * 3
    assert decide(companies, "--prep", "--draft") == cli.EXIT_INTERNAL
    assert reached == ["the other step"]
    assert len(memory_db.store.decisions) == 3


@pytest.mark.parametrize("broken", ["prep_requests", "application_requests"])
def test_stopping_the_run_makes_no_further_call(
    broken: str, companies: Path, memory_db: MemoryDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop() -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(memory_db.store, broken, stop)
    with contextlib.suppress(KeyboardInterrupt):
        decide(companies, "--prep", "--draft")
    assert (memory_db.claude.calls, memory_db.store.decisions) == ([], [])


def test_a_refusal_while_drafting_sets_the_exit_code(
    companies: Path, memory_db: MemoryDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory_db.claude.replies = [model_reply("match")] * 3
    assert decide(companies) == cli.EXIT_OK
    wanted = min(memory_db.store.postings)
    memory_db.store.mark(wanted, "applied")
    memory_db.store.ask(wanted, ("What did you build?",))
    monkeypatch.setattr(discover, "READ_FLOOR", timedelta(0))
    memory_db.claude.replies = [ApiFailure(ApiFailureKind.NO_API_CREDIT, http_status=402)]
    assert decide(companies, "--draft") == cli.EXIT_API_REFUSED


# --- discover --rate ---------------------------------------------------------------


def test_the_ratings_come_last_and_are_reported_as_counts(
    companies: Path,
    memory_db: MemoryDatabase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = json.dumps(
        {
            "experience_reason": "SENTINEL-WHY builds a service.",
            "experience": 5,
            "chance_reason": "SENTINEL-WHY asks for one language.",
            "chance": 2,
        }
    )
    matched = [model_reply("match"), model_reply("match"), model_reply("no_match")]
    memory_db.claude.replies = [*matched, *[scenario.rating_reply(text=secret)] * 2]
    report_path, summary_path = tmp_path / "report.json", tmp_path / "summary.md"
    arguments = ["--report-json", str(report_path), "--summary-file", str(summary_path)]
    # The matches of this very run are rated: the ratings follow the decisions.
    assert decide(companies, "--rate", *arguments) == cli.EXIT_OK
    assert len(memory_db.store.ratings) == 2
    written = capsys.readouterr()
    report_text = report_path.read_text(encoding="utf-8")
    data = json.loads(report_text)["rating"]
    assert (data["computed"], data["matches_to_rate"], data["rated"]) == (True, 2, 2)
    assert data["spending"]["run_cap_usd"] == "2.00"
    assert "Rating:   2 matches to rate, 2 rated" in written.out
    everything = report_text + summary_path.read_text(encoding="utf-8") + written.out + written.err
    for private in ("SENTINEL", *memory_db.store.postings):
        assert private not in everything


def test_rate_needs_decide_and_a_cap_that_can_be_read(
    companies: Path,
    wire: Wire,
    memory_db: MemoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["discover", "--companies", str(companies), "--rate"]) == cli.EXIT_USAGE
    assert "--rate uses the settings of --decide" in capsys.readouterr().err
    monkeypatch.setenv("RATE_RUN_CAP_USD", "lots")
    assert decide(companies, "--rate") == cli.EXIT_USAGE
    assert "RATE_RUN_CAP_USD" in capsys.readouterr().err
    assert wire.requests == []


def test_a_refusal_while_rating_sets_the_exit_code(
    companies: Path, memory_db: MemoryDatabase
) -> None:
    refused = ApiFailure(ApiFailureKind.NO_API_CREDIT, http_status=402)
    memory_db.claude.replies = [*[model_reply("match")] * 3, refused]
    assert decide(companies, "--rate") == cli.EXIT_API_REFUSED
    assert len(memory_db.store.decisions) == 3


# --- discover --miss-rate ---------------------------------------------------------


def a_miss_rate() -> MissRateSummary:
    return MissRateSummary(
        requests_sent=2,
        listed=30,
        in_reach=25,
        outside=5,
        outside_in_scope=4,
        window_start=scenario.START,
        window_end=scenario.START + timedelta(days=28),
        not_on_board=1,
        missed=5,
        missed_boards=3,
        estimate=estimate(40, 25, 20),
    )


def no_revealed_board(*given: Any) -> Sweep:
    return Sweep((), lambda posting: True)


def test_the_list_is_checked_after_the_boards_and_before_any_claude_call(
    companies: Path,
    memory_db: MemoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked: list[dict[str, Any]] = []

    def check(**given: Any) -> MissRateSummary:
        assert len(memory_db.store.postings) == 3
        assert memory_db.claude.calls == []
        asked.append(given)
        return a_miss_rate()

    monkeypatch.setenv("SECOND_SOURCE_URL", scenario.LIST_URL)
    monkeypatch.setattr("job_ledger.public_list.second_source.run_miss_rate", check)
    monkeypatch.setattr("job_ledger.public_list.revealed.boards_to_read", no_revealed_board)
    monkeypatch.setattr(MemoryStore, "connection", "the run's connection", raising=False)
    memory_db.claude.replies = [model_reply("match")] * 3
    report_path, summary_path = tmp_path / "report.json", tmp_path / "summary.md"
    arguments = ["--report-json", str(report_path), "--summary-file", str(summary_path)]
    assert decide(companies, "--miss-rate", *arguments) == cli.EXIT_OK
    (given,) = asked
    assert (given["conn"], given["run_id"]) == ("the run's connection", 1)
    assert (given["url"], given["user_agent"]) == (scenario.LIST_URL, DEFAULT_USER_AGENT)
    assert len(memory_db.store.decisions) == 3
    data = json.loads(report_path.read_text(encoding="utf-8"))["miss_rate"]
    assert (data["found_by_feeds"], data["found_by_list"], data["found_by_both"]) == (40, 25, 20)
    assert "### Miss rate" in summary_path.read_text(encoding="utf-8")
    assert "Missed:   at least about 20% (range 13% to 39%)" in capsys.readouterr().out


def test_the_revealed_boards_are_read_after_the_owners_and_judged(
    companies: Path,
    memory_db: MemoryDatabase,
    wire: Wire,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    companies.write_text(
        companies.read_text(encoding="utf-8")
        + '\n[[board]]\ncompany = "Off Co"\nats = "lever"\ntoken = "OffCo"\nenabled = false\n',
        encoding="utf-8",
    )
    found = BoardConfig("Hidden Co", "greenhouse", "hiddenco", index=1, stored_by="rules")
    asked: list[Any] = []

    def sweep(conn: Any, listed: Any, prefs: Any, at: datetime) -> Sweep:
        asked.append((conn, listed))
        return Sweep((found,), lambda posting: False, gone=2, over_limit=3)

    monkeypatch.setenv("SECOND_SOURCE_URL", scenario.LIST_URL)
    monkeypatch.setattr(
        "job_ledger.public_list.second_source.run_miss_rate", lambda **given: a_miss_rate()
    )
    monkeypatch.setattr("job_ledger.public_list.revealed.boards_to_read", sweep)
    monkeypatch.setattr(MemoryStore, "connection", "the run's connection", raising=False)
    memory_db.claude.replies = [model_reply("match")] * 3
    report_path = tmp_path / "report.json"
    assert decide(companies, "--miss-rate", "--report-json", str(report_path)) == cli.EXIT_OK
    ((conn, listed),) = asked
    assert conn == "the run's connection"
    # A board the owner switched off is still one the list names.
    assert ("lever", "global", "offco") in listed
    assert len(listed) == len(load_boards(companies)) + 1
    boards = [request.url.path for request in wire.requests if "robots" not in request.url.path]
    assert "hiddenco" in boards[-1]
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["boards"]["listed"] == len(load_boards(companies))
    assert data["revealed"]["boards"]["checked"] == 1
    assert data["revealed"]["postings"]["seen"] == 0
    assert data["revealed"]["postings"]["not_stored"] > 0
    assert (data["revealed"]["boards_gone"], data["revealed"]["boards_over_limit"]) == (2, 3)
    assert data["requests"]["cap"] == 2 * (len(load_boards(companies)) + 1) + 20
    shown = capsys.readouterr()
    assert "Revealed: 1 boards, 1 checked" in shown.out
    assert "greenhouse revealed #1: ok, 0 postings" in shown.err
    assert "more not stored" in shown.err
    assert "hidden" not in (shown.out + shown.err + json.dumps(data)).lower()


def test_the_limit_for_one_host_grows_with_its_boards() -> None:
    few = [BoardConfig("Co", "greenhouse", f"co{n}") for n in range(50)]
    assert discover._limits(few).max_requests_per_host == Limits.max_requests_per_host == 200
    many = [BoardConfig("Co", "greenhouse", f"co{n}") for n in range(300)]
    more = [BoardConfig("Co", "ashby", f"co{n}") for n in range(100)]
    unread = [BoardConfig("Co", "workday", f"co{n}") for n in range(700)]
    limits = discover._limits([*many, *more, *unread])
    assert limits.max_requests_per_host == 620
    assert limits.max_requests == 2 * 1_100 + 20
    assert discover._limits([]).max_requests_per_host == 200


def test_without_an_address_the_list_is_skipped_and_the_postings_are_decided(
    companies: Path, memory_db: MemoryDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    memory_db.claude.replies = [model_reply("match")] * 3
    assert decide(companies, "--miss-rate") == cli.EXIT_OK
    shown = capsys.readouterr().out
    assert "Missed:   not computed (SECOND_SOURCE_URL is not set)" in shown
    assert "Revealed: not read (this run did not use the public list)" in shown
    assert len(memory_db.store.decisions) == 3


def test_miss_rate_needs_decide_and_an_address_on_the_lists_host(
    companies: Path,
    wire: Wire,
    memory_db: MemoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["discover", "--companies", str(companies), "--miss-rate"]) == cli.EXIT_USAGE
    assert "--miss-rate uses the settings of --decide" in capsys.readouterr().err
    monkeypatch.setenv("SECOND_SOURCE_URL", "https://example.com/SENTINEL.json")
    assert decide(companies, "--miss-rate") == cli.EXIT_USAGE
    error = capsys.readouterr().err
    assert "SECOND_SOURCE_URL must be the address of a .json file" in error
    assert "SENTINEL" not in error
    assert wire.requests == []


def test_without_the_preferences_the_list_is_skipped_too(
    companies: Path,
    memory_db: MemoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SECOND_SOURCE_URL", scenario.LIST_URL)
    monkeypatch.setenv("PREFERENCES_TOML", "")
    decide(companies, "--miss-rate")
    assert "Missed:   not computed (PREFERENCES_TOML is empty)" in capsys.readouterr().out


def test_a_fault_while_comparing_fails_the_run_after_the_decisions(
    companies: Path, memory_db: MemoryDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**given: Any) -> Any:
        raise RuntimeError("invented")

    monkeypatch.setenv("SECOND_SOURCE_URL", scenario.LIST_URL)
    monkeypatch.setattr("job_ledger.public_list.second_source.run_miss_rate", fail)
    monkeypatch.setattr("job_ledger.public_list.revealed.boards_to_read", no_revealed_board)
    monkeypatch.setattr(MemoryStore, "connection", None, raising=False)
    memory_db.claude.replies = [model_reply("match")] * 3
    assert decide(companies, "--miss-rate", "--prep", "--draft") == cli.EXIT_INTERNAL
    assert len(memory_db.store.decisions) == 3
    assert memory_db.store.runs[1]["status"] == "failed"


# --- discover --rough --------------------------------------------------------------

LISTED_JOBS = [
    ListJob("entry-1", company="SENTINEL-CO", title="SENTINEL-TITLE one"),
    ListJob("entry-2", company="SENTINEL-CO", title="SENTINEL-TITLE two", kind="hardware"),
]


@pytest.fixture
def the_list(memory_db: MemoryDatabase, monkeypatch: pytest.MonkeyPatch) -> list[ListJob]:
    """The jobs that the list's step stores in a run; tests change it in place."""
    jobs = list(LISTED_JOBS)

    def check(**given: Any) -> MissRateSummary:
        memory_db.store.keep_list(given["run_id"], jobs, scenario.START)
        return a_miss_rate()

    monkeypatch.setenv("SECOND_SOURCE_URL", scenario.LIST_URL)
    monkeypatch.setattr("job_ledger.public_list.second_source.run_miss_rate", check)
    monkeypatch.setattr("job_ledger.public_list.revealed.boards_to_read", no_revealed_board)
    monkeypatch.setattr(MemoryStore, "connection", None, raising=False)
    return jobs


def test_the_rough_scores_come_last_and_are_reported_as_counts(
    companies: Path,
    memory_db: MemoryDatabase,
    the_list: list[ListJob],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = {**scenario.rough_item(1), "reason": "SENTINEL-WHY builds a service."}
    memory_db.claude.replies = [
        *[model_reply("match")] * 3,
        *[scenario.rating_reply(4, 4)] * 3,
        scenario.rough_reply(first, scenario.rough_item(2, fits=False)),
    ]
    report_path, summary_path = tmp_path / "report.json", tmp_path / "summary.md"
    arguments = ["--report-json", str(report_path), "--summary-file", str(summary_path)]
    assert decide(companies, "--miss-rate", "--rate", "--rough", *arguments) == cli.EXIT_OK
    purposes = [call["purpose"] for call in memory_db.store.api_calls.values()]
    assert purposes == ["matching"] * 3 + ["rating"] * 3 + ["rough_rating"]
    assert [row.title for _, row in memory_db.store.roughs] == [job.title for job in the_list]
    written = capsys.readouterr()
    report_text = report_path.read_text(encoding="utf-8")
    data = json.loads(report_text)["rough"]
    assert (data["computed"], data["jobs_to_score"], data["scored"]) == (True, 2, 2)
    assert (data["fits"], data["other"]) == (1, 1)
    assert data["spending"]["run_cap_usd"] == "5.00"
    assert "Rough:    2 listed jobs to score, 2 scored" in written.out
    everything = report_text + summary_path.read_text(encoding="utf-8") + written.out + written.err
    for private in ("SENTINEL", *memory_db.store.postings):
        assert private not in everything


def test_rough_needs_decide_the_list_and_a_cap_that_can_be_read(
    companies: Path,
    wire: Wire,
    memory_db: MemoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    arguments = ["discover", "--companies", str(companies), "--rough"]
    assert cli.main(arguments) == cli.EXIT_USAGE
    assert "--rough uses the settings of --decide" in capsys.readouterr().err
    assert decide(companies, "--rough") == cli.EXIT_USAGE
    assert "--rough scores the jobs that --miss-rate stores" in capsys.readouterr().err
    monkeypatch.setenv("SECOND_SOURCE_URL", scenario.LIST_URL)
    monkeypatch.setenv("ROUGH_RUN_CAP_USD", "lots")
    assert decide(companies, "--miss-rate", "--rough") == cli.EXIT_USAGE
    assert "ROUGH_RUN_CAP_USD" in capsys.readouterr().err
    assert wire.requests == []


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("SECOND_SOURCE_URL", "SECOND_SOURCE_URL is not set"),
        ("PROFILE_TEXT", "PROFILE_TEXT is empty"),
    ],
)
def test_without_the_list_or_the_profile_nothing_is_scored(
    companies: Path,
    memory_db: MemoryDatabase,
    the_list: list[ListJob],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    reason: str,
) -> None:
    # Jobs that an earlier day stored are left alone too.
    memory_db.store.keep_list(0, the_list, scenario.START)
    monkeypatch.setenv(name, "")
    memory_db.claude.replies = [model_reply("match")] * 3
    assert decide(companies, "--miss-rate", "--rough") == cli.EXIT_OK
    assert f"Rough:    not computed ({reason})" in capsys.readouterr().out
    assert memory_db.store.roughs == []


def test_a_list_that_cannot_be_read_today_still_has_its_waiting_jobs_scored(
    companies: Path,
    memory_db: MemoryDatabase,
    the_list: list[ListJob],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unread = MissRateSummary.skipped("the list could not be read")
    monkeypatch.setattr(
        "job_ledger.public_list.second_source.run_miss_rate", lambda **given: unread
    )
    memory_db.store.keep_list(0, the_list, scenario.START)
    memory_db.claude.replies = [*[model_reply("match")] * 3, scenario.rough_reply(1, 2)]
    assert decide(companies, "--miss-rate", "--rough") == cli.EXIT_OK
    assert len(memory_db.store.roughs) == 2


def test_a_refusal_while_scoring_sets_the_exit_code(
    companies: Path, memory_db: MemoryDatabase, the_list: list[ListJob]
) -> None:
    refused = ApiFailure(ApiFailureKind.NO_API_CREDIT, http_status=402)
    memory_db.claude.replies = [*[model_reply("match")] * 3, refused]
    assert decide(companies, "--miss-rate", "--rough") == cli.EXIT_API_REFUSED
    assert len(memory_db.store.decisions) == 3
    assert memory_db.store.roughs == []


def test_decide_cannot_be_a_dry_run(
    companies: Path, wire: Wire, decide_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    assert decide(companies, "--dry-run") == cli.EXIT_USAGE
    assert "cannot be used with --dry-run" in capsys.readouterr().err
    assert wire.requests == []


@pytest.mark.parametrize("in_actions", [False, True])
def test_decisions_are_skipped_without_the_profile_and_the_exit_code_is_unchanged(
    in_actions: bool,
    companies: Path,
    memory_db: MemoryDatabase,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROFILE_TEXT", "")
    if in_actions:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
    report_path = tmp_path / "report.json"
    assert decide(companies, "--report-json", str(report_path)) == cli.EXIT_OK
    captured = capsys.readouterr()
    assert "decisions are skipped: PROFILE_TEXT is empty" in captured.err
    warning = "::warning::Decisions are skipped: PROFILE_TEXT is empty"
    assert (warning in captured.out) is in_actions
    assert "Decisions: not computed (PROFILE_TEXT is empty)" in captured.out
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["decisions"] == {"computed": False, "skipped_because": "PROFILE_TEXT is empty"}
    assert data["spending"] is None
    assert memory_db.claude.calls == []
    assert memory_db.store.decisions == []
    assert len(memory_db.store.postings) == 3, "discovery itself ran"


def test_without_decide_nothing_is_decided(
    companies: Path, memory_db: MemoryDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["discover", "--companies", str(companies)]) == cli.EXIT_OK
    assert "Decisions: not computed (--decide was not given)" in capsys.readouterr().out
    assert memory_db.store.decisions == []
    assert memory_db.keys == []


@pytest.mark.parametrize(
    ("kind", "status", "code"),
    [
        (ApiFailureKind.NO_API_CREDIT, 402, cli.EXIT_API_REFUSED),
        (ApiFailureKind.CONSOLE_LIMIT_REACHED, 400, cli.EXIT_API_REFUSED),
        (ApiFailureKind.KEY_REFUSED, 401, cli.EXIT_API_REFUSED),
        (ApiFailureKind.REQUEST_REJECTED, 400, cli.EXIT_INTERNAL),
        (ApiFailureKind.UNAVAILABLE, 529, cli.EXIT_OK),
    ],
)
def test_the_exit_code_tells_a_refused_call_from_a_rejected_request(
    kind: ApiFailureKind,
    status: int,
    code: int,
    companies: Path,
    memory_db: MemoryDatabase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    memory_db.claude.replies = [ApiFailure(kind, http_status=status), model_reply()] * 2
    report_path = tmp_path / "report.json"
    assert decide(companies, "--report-json", str(report_path)) == code
    captured = capsys.readouterr()
    assert "Discovery run: complete" in captured.out, "the report is still printed"
    assert json.loads(report_path.read_text(encoding="utf-8"))["decisions"]["computed"]
    if code == cli.EXIT_API_REFUSED:
        assert f"error: the Claude API refused calls ({kind.value})" in captured.err
        assert len(memory_db.claude.create_calls) == 1
    if code == cli.EXIT_INTERNAL:
        assert "error: the Claude API rejected a request as faulty" in captured.err


def test_too_many_unread_boards_win_over_a_refused_call(
    companies: Path, wire: Wire, memory_db: MemoryDatabase
) -> None:
    def two_missing(request: httpx.Request) -> httpx.Response:
        if request.url.host in ("api.ashbyhq.com", "api.lever.co"):
            return httpx.Response(404)
        return healthy(request)

    wire.handler = two_missing
    memory_db.claude.replies = [ApiFailure(ApiFailureKind.NO_API_CREDIT, http_status=402)]
    assert decide(companies) == cli.EXIT_RUN_FAILED
    assert len(memory_db.claude.create_calls) == 1


def test_the_claude_sdk_loggers_are_kept_at_warning(
    companies: Path, memory_db: MemoryDatabase
) -> None:
    memory_db.claude.replies = [model_reply()] * 3
    names = ("anthropic", "httpx2", "httpcore2", "httpx", "httpcore")
    for name in names:
        logging.getLogger(name).setLevel(logging.DEBUG)
    assert decide(companies, "--verbose") == cli.EXIT_OK
    assert {name: logging.getLogger(name).level for name in names} == dict.fromkeys(
        names, logging.WARNING
    )


def test_decide_keeps_secrets_and_posting_text_out_of_every_output(
    companies: Path,
    wire: Wire,
    memory_db: MemoryDatabase,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    def sentinel_board(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io":
            job = {"id": 7, "title": "SENTINEL-TITLE", "content": "SENTINEL-DESCRIPTION"}
            return httpx.Response(200, json={"jobs": [job], "meta": {"total": 1}})
        return healthy(request)

    wire.handler = sentinel_board
    memory_db.claude.replies = [
        model_reply(reason="SENTINEL-REASON is stated."),
        ApiFailure(ApiFailureKind.UNAVAILABLE, http_status=529),
        ApiFailure(ApiFailureKind.NO_API_CREDIT, http_status=402),
    ]
    report_path = tmp_path / "report.json"
    summary_path = tmp_path / "summary.md"
    with caplog.at_level(logging.DEBUG):
        code = decide(
            companies, "--verbose", "--report-json", str(report_path), "--summary-file",
            str(summary_path),
        )  # fmt: skip
    assert code == cli.EXIT_API_REFUSED
    captured = capsys.readouterr()
    everything = "\n".join(
        [
            captured.out,
            captured.err,
            caplog.text,
            report_path.read_text(encoding="utf-8"),
            summary_path.read_text(encoding="utf-8"),
        ]
    )
    for sentinel in (
        "SENTINEL-PROFILE",
        "SENTINEL-PREFS",
        "SENTINEL-KEY",
        "SENTINEL-TITLE",
        "SENTINEL-DESCRIPTION",
        "SENTINEL-REASON",
        "exampleco",
    ):
        assert sentinel not in everything
    assert "decisions: 3 candidates" in everything


@pytest.mark.postgres
def test_decide_stores_decisions_and_calls_in_postgres(
    database: Any,
    companies: Path,
    wire: Wire,
    decide_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claude = FakeClaude([model_reply("match"), model_reply("no_match", "level"), model_reply()])
    monkeypatch.setattr(wiring, "make_transport", lambda key: claude)
    assert cli.main(["migrate"]) == cli.EXIT_OK
    assert decide(companies, "--triggered-by", "test") == cli.EXIT_OK
    assert _count(database, "matcher_versions") == 1
    assert _count(database, "decisions") == 3
    calls = database.execute(
        "select reserved_usd, cost_usd, finished_at is not null from job_ledger.api_calls"
    ).fetchall()
    assert calls == [(Decimal("0.115000"), Decimal("0.034200"), True)] * 3
    outcomes = database.execute(
        "select outcome, count(*) from job_ledger.current_decisions group by 1 order by 1"
    ).fetchall()
    assert outcomes == [("match", 2), ("no_match", 1)]
    assert database.execute("select status from job_ledger.runs").fetchall() == [("complete",)]
    # Nothing changed, so the next run has nothing to decide.
    assert decide(companies, "--triggered-by", "test") == cli.EXIT_OK
    assert _count(database, "decisions") == 3
    assert len(claude.create_calls) == 3
