"""The owner's command-line tool and role-password, without a database (SPEC.md, A69 to A74).

The PostgreSQL side, the roles and what each may do, is in test_owner_pg.py.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import logging
import re
from datetime import date
from typing import Any

import pytest

from job_ledger import cli, stages
from job_ledger.cli import passwords, wiring
from job_ledger.errors import ConfigError
from job_ledger.maintenance import roles
from job_ledger.owner import owner

# Invented, and used only against throwaway local databases.
PASSWORD = "Invented0Password1For2Tests3Only4"
TODAY = date(2027, 1, 15)


@pytest.fixture(autouse=True)
def _no_connection(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Fail any test here that would open a database connection, and clear both addresses."""
    opened: list[str] = []

    def refuse(url: str, name: str = "DATABASE_URL") -> Any:
        opened.append(name)
        raise AssertionError("this test must not connect to a database")

    monkeypatch.setattr(wiring, "connect", refuse)
    monkeypatch.setattr(owner, "today", lambda: TODAY)
    for name in ("DATABASE_URL", owner.URL_NAME):
        monkeypatch.delenv(name, raising=False)
    return opened


# --- What a command asks for ---------------------------------------------------------


def test_a_posting_id_is_trimmed_and_must_be_one_short_line() -> None:
    assert owner.posting_id_from("  greenhouse:exampleco:12 \n") == "greenhouse:exampleco:12"
    for bad in ("", "   ", "greenhouse:exampleco:1\tx", "a" * (owner.MAX_ID + 1)):
        with pytest.raises(ConfigError):
            owner.posting_id_from(bad)


def test_applied_defaults_to_today_and_refuses_a_day_still_to_come() -> None:
    assert owner.applied_on_from(None, TODAY) == TODAY
    assert owner.applied_on_from("2027-01-15", TODAY) == TODAY
    assert owner.applied_on_from(" 2026-12-31 ", TODAY) == date(2026, 12, 31)
    with pytest.raises(ConfigError, match=r"after today \(2027-01-15 on this computer\)"):
        owner.applied_on_from("2027-01-16", TODAY)


@pytest.mark.parametrize("text", ["15/01/2027", "2027-1-5", "20270115", "2027-W03-1", "2027-02-30"])
def test_applied_takes_only_a_real_day_written_yyyy_mm_dd(text: str) -> None:
    with pytest.raises(ConfigError, match="YYYY-MM-DD"):
        owner.applied_on_from(text, TODAY)


def test_a_reason_is_one_line_of_at_most_199_characters() -> None:
    assert owner.reason_from("  Too far to commute.  ") == "Too far to commute."
    assert owner.reason_from("x" * 199) == "x" * 199
    with pytest.raises(ConfigError, match="200 characters"):
        owner.reason_from("x" * 200)
    for bad in ("", "   ", "two\nlines", "a\rb", "tab\there"):
        with pytest.raises(ConfigError):
            owner.reason_from(bad)


def test_a_mark_is_the_same_only_with_the_same_detail() -> None:
    from datetime import UTC, datetime

    moment = datetime(2027, 1, 2, 3, 4, tzinfo=UTC)
    applied = owner.Status("applied", TODAY, None, moment)
    assert applied.same_as(owner.Mark("applied", applied_on=TODAY))
    assert not applied.same_as(owner.Mark("applied", applied_on=date(2027, 1, 14)))
    assert not applied.same_as(owner.Mark("shortlisted"))
    assert owner.when(moment) == "2027-01-02 03:04 UTC"
    assert owner.describe(applied) == "applied on 2027-01-15"
    assert owner.describe(owner.Status("dismissed", None, "Too far.", moment)) == (
        "dismissed: Too far."
    )
    assert owner.describe(owner.Status("cleared", None, None, moment)) == "unmarked"
    # The dashboard's menu dismisses without a reason, and has stages of its own.
    assert owner.describe(owner.Status("dismissed", None, None, moment)) == "dismissed"
    assert owner.describe(owner.Status("oa_todo", None, None, moment)) == "OA to do"


def test_what_each_stage_does_to_a_prep_packet_a_draft_and_a_rating() -> None:
    every = {*stages.STAGE_LABELS, *stages.MARKED_COUNTS, "cleared"}
    for rule in (stages.ENDS_PREP, stages.DRAFTABLE, stages.UNDECIDED_STAGES):
        assert set(rule) < every
    # Only "shortlisted", which the dashboard never writes, asks for a packet.
    assert "shortlisted" not in stages.STAGE_LABELS
    going_on = every - set(stages.ENDS_PREP) - {"shortlisted"}
    assert going_on == {
        "applied",
        "oa_todo",
        "oa_done",
        "interview_upcoming",
        "interview_1_done",
        "interview_2_done",
        "interview_3_done",
        "offer_waiting",
        "offer_given",
    }


@pytest.mark.parametrize(
    ("is_open", "outcome", "expected"),
    [
        (True, "match", []),
        (True, "no_match", ["its current decision is a no-match"]),
        (True, "not_decided", ["this posting is not decided yet"]),
        (True, None, ["this posting has no decision yet"]),
        (
            False,
            "match",
            ["this posting is no longer open: it closed, or its board left the list"],
        ),
    ],
)
def test_a_mark_on_a_posting_that_is_not_an_open_match_gets_a_warning(
    is_open: bool, outcome: str | None, expected: list[str]
) -> None:
    posting = owner.Posting("greenhouse:exampleco:1", "Intern", "Example Co", is_open, outcome)
    assert owner.warnings_for(posting, owner.Mark("shortlisted")) == expected
    assert owner.warnings_for(posting, owner.Mark("applied", applied_on=TODAY)) == expected
    # Dismissing or unmarking needs no warning.
    assert owner.warnings_for(posting, owner.Mark("dismissed", reason="No.")) == []
    assert owner.warnings_for(posting, owner.Mark("cleared")) == []


def test_a_title_cannot_send_a_terminal_its_escape_sequences() -> None:
    posting = owner.Posting("lever:exampleco:1", "Intern\x1b]0;x\x07", "Example\nCo", True, "match")
    assert owner.name_of(posting) == "lever:exampleco:1: Intern?]0;x?, Example?Co"


# --- The command line, before any connection ------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["shortlist", "greenhouse:exampleco:1"],
        ["applied", "greenhouse:exampleco:1"],
        ["dismiss", "greenhouse:exampleco:1", "--reason", "Too far."],
        ["unmark", "greenhouse:exampleco:1"],
        ["marked"],
        ["marked", "greenhouse:exampleco:1"],
        ["add-source", "greenhouse:exampleco:1", "https://www.example.com/about"],
        ["packet", "greenhouse:exampleco:1"],
    ],
)
def test_the_owner_commands_read_only_owner_database_url(
    argv: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _no_connection: list[str],
) -> None:
    # The pipeline's address can write everything; it is never used instead.
    monkeypatch.setenv("DATABASE_URL", "postgresql://owner:hunter2@db.example.net:5432/ledger")
    assert cli.main(argv) == cli.EXIT_USAGE
    error = capsys.readouterr().err
    assert error.startswith("error: OWNER_DATABASE_URL is not set.")
    assert "hunter2" not in error and "db.example.net" not in error
    assert _no_connection == []


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["applied", "greenhouse:exampleco:1", "--on", "2027-01-16"], "after today"),
        (["applied", "greenhouse:exampleco:1", "--on", "01/15/2027"], "YYYY-MM-DD"),
        (["dismiss", "greenhouse:exampleco:1", "--reason", "  "], "--reason is empty"),
        (["dismiss", "greenhouse:exampleco:1", "--reason", "a\nb"], "one line"),
        (["dismiss", "greenhouse:exampleco:1", "--reason", "x" * 200], "200 characters"),
        (["shortlist", "  "], "the posting ID is empty"),
        (["add-source", "greenhouse:exampleco:1", "http://www.example.com/about"], "https"),
        (["add-source", "greenhouse:exampleco:1", "https://127.0.0.1/about"], "address"),
        (["packet", ""], "the posting ID is empty"),
    ],
)
def test_a_bad_request_is_refused_before_any_connection(
    argv: list[str],
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _no_connection: list[str],
) -> None:
    monkeypatch.setenv(owner.URL_NAME, "postgresql://u:p@db.example.net:5432/postgres")
    assert cli.main(argv) == cli.EXIT_USAGE
    assert message in capsys.readouterr().err
    assert _no_connection == []


def test_dismiss_needs_a_reason(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["dismiss", "greenhouse:exampleco:1"])
    assert exit_info.value.code == cli.EXIT_USAGE
    assert "--reason" in capsys.readouterr().err


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://job_ledger_owner.ref:hunt@er2@db.example.net:5432/postgres",
        "postgresql://job_ledger_owner.ref:hunter2/x@db.example.net/postgres",
    ],
)
def test_an_unusable_owner_address_is_named_and_never_echoed(
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:

    from job_ledger import database

    # The real connect, which refuses the address before reaching anything.
    monkeypatch.setattr(wiring, "connect", database.connect)
    monkeypatch.setenv(owner.URL_NAME, url)
    with caplog.at_level(logging.DEBUG):
        assert cli.main(["shortlist", "greenhouse:exampleco:1", "--verbose"]) == cli.EXIT_USAGE
    error = capsys.readouterr().err
    assert error.startswith("error: OWNER_DATABASE_URL has")
    for part in ("hunt", "er2", "db.example", "job_ledger_owner.ref"):
        assert part not in error
        assert part not in caplog.text


def test_a_database_failure_does_not_print_the_owner_address(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import psycopg

    def refuse(url: str, name: str = "DATABASE_URL") -> Any:
        raise psycopg.OperationalError(
            f"connection to {url} failed: password authentication failed"
        )

    monkeypatch.setattr(wiring, "connect", refuse)
    monkeypatch.setenv(owner.URL_NAME, "postgresql://u:hunter2@db.example.net:5432/postgres")
    assert cli.main(["marked"]) == cli.EXIT_DATABASE
    error = capsys.readouterr().err
    assert "the database refused the user name or password" in error
    assert "hunter2" not in error and "db.example.net" not in error


# --- role-password -------------------------------------------------------------------


def test_the_secret_answers_rfc_7677s_example_login() -> None:
    # RFC 7677, section 3: user "user", password "pencil". A server holding only
    # the secret accepts the client's proof and sends the expected signature.
    secret = roles.scram_secret("pencil", salt=base64.b64decode("W22ZaJ0SNY7soEsUEjb6gQ=="))
    found = roles.SECRET_PATTERN.fullmatch(secret)
    assert found is not None and found["iterations"] == "4096"
    stored_key = base64.b64decode(found["stored_key"])
    server_key = base64.b64decode(found["server_key"])
    nonce = "rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
    auth = (
        f"n=user,r=rOprNGfwEbeRWgbNEkqO,r={nonce},s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096,"
        f"c=biws,r={nonce}"
    ).encode()
    proof = base64.b64decode("dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ=")
    signature = hmac.new(stored_key, auth, hashlib.sha256).digest()
    client_key = bytes(a ^ b for a, b in zip(proof, signature, strict=True))
    assert hashlib.sha256(client_key).digest() == stored_key
    expected = base64.b64decode("6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4=")
    assert hmac.new(server_key, auth, hashlib.sha256).digest() == expected


def test_each_secret_has_its_own_salt_and_postgresqls_shape() -> None:
    first, second = roles.scram_secret(PASSWORD), roles.scram_secret(PASSWORD)
    assert first != second
    for secret in (first, second):
        assert roles.SECRET_PATTERN.fullmatch(secret)
        assert PASSWORD not in secret
        iterations, rest = secret.removeprefix("SCRAM-SHA-256$").split(":", 1)
        assert iterations == "4096"
        salt, keys = rest.split("$")
        assert len(base64.b64decode(salt)) == 16
        assert [len(base64.b64decode(key)) for key in keys.split(":")] == [32, 32]


@pytest.mark.parametrize(
    ("password", "message"),
    [
        ("", "no password was given"),
        ("a1B2c3D4e5F6g7H8i9J0k1L", "has 23 characters"),
        ("a1B2c3D4" * 16 + "x", "has 129 characters"),
        ("a1B2c3D4e5F6g7H8i9J0k1L2-", "only letters and digits"),
        ("a1B2c3D4e5F6 g7H8i9J0k1L2", "only letters and digits"),
        ("a1B2c3D4e5F6g7H8i9J0k1L2é", "only letters and digits"),
        ("abcabcabcabcabcabcabcabcabc", "fewer than 8 different"),
        ("0" * 48, "fewer than 8 different"),
    ],
)
def test_a_weak_password_is_refused_without_repeating_it(password: str, message: str) -> None:
    with pytest.raises(roles.PasswordError, match=message) as caught:
        roles.check_password(password)
    if password:
        assert password not in str(caught.value)


def test_openssls_hex_password_is_accepted() -> None:
    assert roles.check_password("9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822c") is not None
    assert roles.check_password(PASSWORD) == PASSWORD


class _Stdin(io.StringIO):
    def __init__(self, text: str, *, tty: bool = False) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def _role_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stdin: _Stdin, *args: str
) -> tuple[int, str, str]:
    monkeypatch.setattr("sys.stdin", stdin)
    code = cli.main(["role-password", *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.mark.parametrize("role", roles.ROLES)
def test_role_password_prints_one_alter_role_line_and_never_the_password(
    role: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _no_connection: list[str],
) -> None:
    code, out, err = _role_password(monkeypatch, capsys, _Stdin(PASSWORD + "\n"), role)
    assert code == cli.EXIT_OK
    assert out.count("\n") == 1 and err == ""
    prefix, secret, suffix = out.split("'")
    assert prefix == f"alter role {role} with login password "
    assert suffix == ";\n"
    assert roles.SECRET_PATTERN.fullmatch(secret)
    assert PASSWORD not in out + err
    assert _no_connection == []


def test_role_password_asks_at_a_hidden_prompt_on_a_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prompts: list[str] = []

    def hidden(prompt: str = "") -> str:
        prompts.append(prompt)
        return PASSWORD

    monkeypatch.setattr(passwords.getpass, "getpass", hidden)
    code, out, err = _role_password(
        monkeypatch, capsys, _Stdin("typed where it shows\n", tty=True), "job_ledger_owner"
    )
    assert code == cli.EXIT_OK
    assert prompts == ["New password for job_ledger_owner (not shown; paste it, then Enter): "]
    assert out.startswith("alter role job_ledger_owner with login password 'SCRAM-SHA-256$4096:")
    assert PASSWORD not in out + err


@pytest.mark.parametrize(
    ("stdin", "message"),
    [
        (_Stdin(""), "no password was given"),
        (_Stdin(PASSWORD + "\nsecond line\n"), "one line"),
        (_Stdin(PASSWORD[:20] + "\n"), "has 20 characters"),
    ],
)
def test_role_password_refuses_what_it_cannot_use_and_prints_nothing(
    stdin: _Stdin,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, err = _role_password(monkeypatch, capsys, stdin, "job_ledger_dashboard")
    assert code == cli.EXIT_USAGE
    assert out == ""
    assert message in err
    assert PASSWORD[:20] not in err


def test_role_password_stops_quietly_when_the_prompt_is_cancelled(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def cancelled(prompt: str = "") -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(passwords.getpass, "getpass", cancelled)
    code, out, err = _role_password(monkeypatch, capsys, _Stdin("", tty=True), "job_ledger_owner")
    assert (code, out) == (cli.EXIT_USAGE, "")
    assert "no password was given" in err


def test_role_password_is_only_for_the_two_roles(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["role-password", "postgres"])
    assert exit_info.value.code == cli.EXIT_USAGE
    with pytest.raises(ConfigError):
        roles.alter_role_line("postgres", roles.scram_secret(PASSWORD))
    with pytest.raises(ValueError):
        roles.alter_role_line("job_ledger_owner", "x'; drop role postgres; --")


def test_the_dashboard_offers_the_stages_the_code_names() -> None:
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "dashboard" / "src" / "rules" / "stages.ts"
    text = path.read_text(encoding="utf-8")
    body = text.split("export const STAGES = {", 1)[1].split("}", 1)[0]
    codes = set(re.findall(r"^  ([a-z0-9_]+):", body, flags=re.MULTILINE))
    assert codes == {*stages.STAGE_LABELS, "shortlisted", "applied", "dismissed", "cleared"}
    listed = text.split("TO_APPLY: readonly Stage[] = [", 1)[1].split("]", 1)[0]
    assert set(re.findall(r'"([a-z_]+)"', listed)) == set(stages.UNDECIDED_STAGES)
