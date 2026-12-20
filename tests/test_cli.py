from __future__ import annotations

import io
import json
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from job_ledger import cli
from job_ledger.config import load_boards
from job_ledger.http import DEFAULT_USER_AGENT, PoliteClient
from job_ledger.store import RUN_LOCK_KEY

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
    monkeypatch.setattr(cli, "_check_output", lambda path, option: None)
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

    monkeypatch.setattr(cli, "run_discovery", broken)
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
    monkeypatch.setattr(cli, "connect", refuse)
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
    assert capsys.readouterr().out == (
        "applied 0001_discovery\napplied 0002_daily_run\napplied 0003_listed_boards\n"
    )
    assert cli.main(["migrate"]) == cli.EXIT_OK
    assert capsys.readouterr().out == "nothing to apply: the database is up to date\n"


@pytest.mark.postgres
def test_discover_before_migrate_stops_before_any_request(
    database: Any, companies: Path, wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["discover", "--companies", str(companies)]) == cli.EXIT_DATABASE
    assert (
        "3 migration(s) behind the code: run the migrate command first" in capsys.readouterr().err
    )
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
    assert cli._code_version() == "0.1.0"
    monkeypatch.setenv("GITHUB_SHA", "0123456789abcdef0123456789abcdef01234567")
    assert cli._code_version() == "0.1.0+0123456789ab"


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
