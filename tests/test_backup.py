"""The weekly backup's pieces that need no database: addresses, tool command lines,
the passphrase, encryption, counts.json, the comparison and the log filter."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from job_ledger import cli
from job_ledger.database import DatabaseUrlError
from job_ledger.errors import ConfigError
from job_ledger.maintenance import backup
from job_ledger.maintenance.backup import (
    BackupError,
    Counts,
    DockerTools,
    Facts,
    SequenceFacts,
    TableFacts,
)

IMAGE = "postgres:17@sha256:" + "ab" * 32
# Invented, and long enough to pass: never a real passphrase.
PASSPHRASE = "invented-passphrase-for-tests-0123456789"
REMOTE = "postgresql://owner.projectref:s3cret-pw@pooler.example.net:5432/privatedb"

# --- Addresses -----------------------------------------------------------------


def test_an_address_becomes_libpq_variables() -> None:
    connection = backup.connection_from(REMOTE)
    assert connection.environment == {
        "PGHOST": "pooler.example.net",
        "PGPORT": "5432",
        "PGUSER": "owner.projectref",
        "PGPASSWORD": "s3cret-pw",
        "PGDATABASE": "privatedb",
        # A remote host must use TLS, as database.connect insists.
        "PGSSLMODE": "require",
        "PGCONNECT_TIMEOUT": "15",
        "PGAPPNAME": "job-ledger-backup",
    }


def test_a_local_address_keeps_libpqs_own_tls_choice() -> None:
    connection = backup.connection_from("postgresql://postgres:postgres@localhost:5433/x_test")
    assert "PGSSLMODE" not in connection.environment
    stricter = backup.connection_from(REMOTE + "?sslmode=verify-full")
    assert stricter.environment["PGSSLMODE"] == "verify-full"


def test_a_setting_the_container_cannot_use_is_refused_without_echoing_the_address() -> None:
    with pytest.raises(DatabaseUrlError) as caught:
        backup.connection_from(REMOTE + "?sslrootcert=/home/me/root.crt")
    assert "sslrootcert" in str(caught.value)
    assert "s3cret" not in str(caught.value)


def test_a_bad_restore_address_is_named_as_such() -> None:
    with pytest.raises(DatabaseUrlError) as caught:
        backup.connection_from("postgresql://user:p@ss@localhost/x_test", "RESTORE_DATABASE_URL")
    assert str(caught.value).startswith("RESTORE_DATABASE_URL")
    assert "p@ss" not in str(caught.value)


def test_every_part_of_the_address_is_a_secret_to_hide() -> None:
    hidden = dict(backup.connection_from(REMOTE).secrets)
    assert hidden == {
        "s3cret-pw": "[password]",
        "pooler.example.net": "[host]",
        "owner.projectref": "[user]",
        "projectref": "[project]",
        "privatedb": "[database]",
    }
    # The longest first, so "owner.projectref" is not half replaced.
    lengths = [len(value) for value, _ in backup.connection_from(REMOTE).secrets]
    assert lengths == sorted(lengths, reverse=True)


# --- The tools' command lines --------------------------------------------------


def test_docker_is_handed_variable_names_never_their_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(command: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append((command, options["env"]))
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    connection = backup.connection_from(REMOTE)
    tools = DockerTools(IMAGE)
    tools.run(
        backup.pg_dump_args(tools, "00000003-0000001B-1"),
        folder=tmp_path,
        env=connection.environment,
        writable=True,
    )
    ((command, env),) = seen
    words = " ".join(command)
    for value in ("s3cret-pw", "pooler.example.net", "owner.projectref", "privatedb"):
        assert value not in words
    assert "postgresql://" not in words
    names = [command[i + 1] for i, word in enumerate(command) if word == "--env"]
    assert names == sorted(connection.environment)
    assert all("=" not in name for name in names)
    # docker reads each named variable from its own environment.
    assert {name: env[name] for name in names} == connection.environment
    assert command[:5] == ["docker", "run", "--rm", "--pull=never", "--network=host"]
    assert command[command.index(IMAGE) + 1] == "pg_dump"
    mount = command[command.index("--mount") + 1]
    assert mount.endswith(",target=/backup") and "readonly" not in mount


def test_the_restore_mounts_the_backup_read_only(tmp_path: Path) -> None:
    tools = DockerTools(IMAGE)
    command = tools.command(["pg_restore"], folder=tmp_path, names=["PGHOST"], writable=False)
    assert command[command.index("--mount") + 1].endswith(",target=/backup,readonly")


def test_pg_dump_reads_the_exported_snapshot_of_the_one_schema() -> None:
    tools = DockerTools(IMAGE)
    assert backup.pg_dump_args(tools, "00000003-0000001B-1") == [
        "pg_dump",
        "--format=custom",
        "--compress=zstd:level=19,long",
        "--schema=job_ledger",
        "--lock-wait-timeout=60s",
        "--snapshot=00000003-0000001B-1",
        "--file=/backup/job_ledger.dump",
    ]
    assert not [arg for arg in backup.pg_dump_args(tools, None) if "snapshot" in arg]


def test_pg_restore_writes_into_the_named_database_in_one_transaction() -> None:
    assert backup.pg_restore_args(DockerTools(IMAGE), "restore_test") == [
        "pg_restore",
        "--no-owner",
        "--no-privileges",
        "--exit-on-error",
        "--single-transaction",
        "--dbname=restore_test",
        "/backup/job_ledger.dump",
    ]


@pytest.mark.parametrize(
    "image", ["postgres:17", "postgres:latest", "postgres:17@sha256:abc", "-v /:/x " + IMAGE]
)
def test_only_an_image_pinned_by_digest_is_used(image: str) -> None:
    with pytest.raises(ConfigError):
        backup.require_pinned(image)
    assert backup.require_pinned(IMAGE) == IMAGE


def test_a_missing_program_is_a_backup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*args: Any, **kwargs: Any) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(BackupError, match="docker is not installed"):
        DockerTools(IMAGE).prepare()


# --- The log filter -------------------------------------------------------------


SECRETS = backup.connection_from(REMOTE).secrets


def test_the_address_user_and_password_never_reach_the_log() -> None:
    text = (
        'pg_dump: error: connection to server at "pooler.example.net" (203.0.113.7), port 5432 '
        'failed: FATAL:  password authentication failed for user "owner.projectref"\n'
        "pg_dump: error: tenant projectref: password s3cret-pw is wrong for privatedb\n"
    )
    cleaned = backup.sanitize(text, SECRETS)
    for value in (
        "pooler.example.net",
        "203.0.113.7",
        "owner.projectref",
        "s3cret-pw",
        "privatedb",
    ):
        assert value not in cleaned
    assert "projectref" not in cleaned
    assert cleaned.splitlines() == [
        'pg_dump: error: connection to server at "[host]" ([address]), port 5432 failed: '
        'FATAL:  password authentication failed for user "[user]"',
        "pg_dump: error: tenant [project]: password [password] is wrong for [database]",
    ]


def test_detail_context_and_echoed_statements_are_dropped() -> None:
    text = (
        'pg_restore: error: COPY failed for table "postings": ERROR:  duplicate key value '
        'violates unique constraint "postings_pkey"\n'
        "DETAIL:  Key (posting_id)=(greenhouse:exampleco:1) already exists.\n"
        'CONTEXT:  COPY postings, line 1: "greenhouse:exampleco:1\tSecret Title"\n'
        "a continuation line of a value with a line break in it\n"
        "pg_restore: detail: Command was: COPY job_ledger.postings FROM stdin;\n"
        "Command was: INSERT INTO job_ledger.boards VALUES ('exampleco');\n"
        "pg_dump: detail: Query was: SELECT 'exampleco'\n"
        "\tIs the server running on that host and accepting TCP/IP connections?\n"
    )
    cleaned = backup.sanitize(text)
    assert cleaned.splitlines() == [
        'pg_restore: error: COPY failed for table "[value]": ERROR:  duplicate key value '
        'violates unique constraint "[value]"',
        "(7 line(s) of detail left out)",
    ]


def test_every_quoted_string_is_hidden_wherever_it_sits() -> None:
    cleaned = backup.sanitize(
        'pg_restore: error: ERROR:  invalid input syntax for type timestamp: "Example Co text"\n'
        "pg_restore: error: could not execute query: ERROR:  invalid input value for enum "
        'job_ledger.status: "exampleco-secret" at or near "x"\n'
        'pg_restore: error: ERROR:  value too long: "first line of an invented value\n'
        "ERROR:  invalid IPv6 (2001:db8::1) and (::1)\n"
    )
    assert cleaned.splitlines() == [
        'pg_restore: error: ERROR:  invalid input syntax for type timestamp: "[value]"',
        "pg_restore: error: could not execute query: ERROR:  invalid input value for enum "
        'job_ledger.status: "[value]" at or near "[value]"',
        'pg_restore: error: ERROR:  value too long: "[value]"',
        "ERROR:  invalid IPv6 ([address]) and ([address])",
    ]


def test_long_and_many_lines_are_cut() -> None:
    cleaned = backup.sanitize("pg_dump: " + "x" * 1_000 + "\n" + "pg_dump: y\n" * 40)
    lines = cleaned.splitlines()
    assert len(lines[0]) == backup.MAX_LINE and lines[0].endswith("...")
    assert len(lines) == backup.MAX_LINES + 1
    assert lines[-1] == "(11 line(s) of detail left out)"


# --- The passphrase and the size limit -------------------------------------------


@pytest.mark.parametrize("ending", ["", "\n", "\r\n"])
def test_one_trailing_line_break_is_removed_from_the_passphrase(ending: str) -> None:
    # gh secret set drops trailing line breaks; a secret set another way may keep one.
    assert backup.read_passphrase({"BACKUP_PASSPHRASE": PASSPHRASE + ending}) == PASSPHRASE


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("", "is not set"),
        ("\n", "is not set"),
        ("\r\n", "is not set"),
        ("x" * 23, "shorter than 24"),
        ("x" * 23 + "\n", "shorter than 24"),
        (PASSPHRASE + "\n\n", "line break inside"),
        ("first-line-of-the-passphrase\nsecond-line", "line break inside"),
        ("first-line-of-the-passphrase\rsecond-line", "line break inside"),
        (PASSPHRASE + "\r", "line break inside"),
    ],
)
def test_a_passphrase_gpg_would_misread_or_that_is_short_is_refused(
    value: str, reason: str
) -> None:
    with pytest.raises(ConfigError, match=reason) as caught:
        backup.read_passphrase({"BACKUP_PASSPHRASE": value})
    if value.strip():
        assert value.strip() not in str(caught.value)
        assert "first-line" not in str(caught.value)


def test_a_passphrase_of_exactly_24_characters_is_enough() -> None:
    assert backup.read_passphrase({"BACKUP_PASSPHRASE": "y" * 24}) == "y" * 24


@pytest.mark.parametrize(("value", "limit"), [(None, 30), ("", 30), (" 45 ", 45), ("500", 500)])
def test_the_size_limit_defaults_to_30_mb(value: str | None, limit: int) -> None:
    environ = {} if value is None else {"BACKUP_MAX_MB": value}
    assert backup.read_max_mb(environ) == limit


@pytest.mark.parametrize("value", ["abc", "0", "501", "1.5", "-3", "30MB"])
def test_a_size_limit_that_is_not_a_whole_number_of_mb_is_refused(value: str) -> None:
    with pytest.raises(ConfigError, match="BACKUP_MAX_MB"):
        backup.read_max_mb({"BACKUP_MAX_MB": value})


# --- Encryption with a stand-in gpg ----------------------------------------------


@pytest.fixture
def dumped(tmp_path: Path) -> Path:
    """A folder as backup-dump leaves it: an invented dump and counts.json."""
    (tmp_path / backup.DUMP_NAME).write_bytes(b"PGDMP invented archive bytes" * 100)
    (tmp_path / backup.COUNTS_NAME).write_text(backup.counts_text(COUNTS), encoding="utf-8")
    return tmp_path


def test_gpg_reads_the_passphrase_from_standard_input_only(
    monkeypatch: pytest.MonkeyPatch, dumped: Path
) -> None:
    calls: list[tuple[list[str], bytes]] = []

    def fake_run(command: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append((command, options["input"]))
        Path(command[command.index("--output") + 1]).write_bytes(b"encrypted")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    outcome, ok = backup.encrypt(dumped, {"BACKUP_PASSPHRASE": PASSPHRASE + "\r\n"})
    assert ok
    ((command, stdin),) = calls
    assert PASSPHRASE not in " ".join(command)
    assert stdin == (PASSPHRASE + "\n").encode()
    assert command[command.index("--passphrase-fd") + 1] == "0"
    assert not [
        word for word in command if word.startswith("--passphrase") and word != "--passphrase-fd"
    ]
    for option in ("--symmetric", "--batch", "--no-symkey-cache"):
        assert option in command
    assert command[command.index("--cipher-algo") + 1] == "AES256"
    assert command[command.index("--compress-algo") + 1] == "none"
    assert not (dumped / backup.DUMP_NAME).exists(), "the plaintext dump is deleted"
    assert "0.0 MB of the 30 MB limit" in outcome.summary[0]


def test_a_failed_encryption_keeps_no_partial_file(
    monkeypatch: pytest.MonkeyPatch, dumped: Path
) -> None:
    def failing(command: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        Path(command[command.index("--output") + 1]).write_bytes(b"partial")
        return subprocess.CompletedProcess(command, 2, b"", b"gpg: encryption failed\n")

    monkeypatch.setattr(subprocess, "run", failing)
    with pytest.raises(BackupError, match="gpg: encryption failed"):
        backup.encrypt(dumped, {"BACKUP_PASSPHRASE": PASSPHRASE})
    assert not (dumped / backup.ENCRYPTED_NAME).exists()
    assert not (dumped / backup.SUMS_NAME).exists()


def test_nothing_is_encrypted_with_a_bad_passphrase_or_limit(
    monkeypatch: pytest.MonkeyPatch, dumped: Path
) -> None:
    def never(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("gpg must not run")

    monkeypatch.setattr(subprocess, "run", never)
    with pytest.raises(ConfigError):
        backup.encrypt(dumped, {"BACKUP_PASSPHRASE": "short"})
    with pytest.raises(ConfigError):
        backup.encrypt(dumped, {"BACKUP_PASSPHRASE": PASSPHRASE, "BACKUP_MAX_MB": "lots"})
    assert (dumped / backup.DUMP_NAME).exists()


# --- Encryption with the real gpg ------------------------------------------------


def _gpg_home_value(path: Path) -> str:
    """GNUPGHOME as gpg reads it: Git for Windows' gpg wants /c/... paths."""
    text = path.as_posix()
    if os.name == "nt" and len(text) > 1 and text[1] == ":":
        return "/" + text[0].lower() + text[2:]
    return str(path)


@pytest.fixture
def real_gpg(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """gpg with a throwaway home of its own, or a skip where gpg cannot run.

    The home has a short path: gpg-agent's socket path has a length limit.
    """
    if shutil.which("gpg") is None:
        if os.environ.get("CI"):
            pytest.fail("CI must have gpg")
        pytest.skip("gpg is not installed")
    home = Path(tempfile.mkdtemp(prefix="g"))
    monkeypatch.setenv("GNUPGHOME", _gpg_home_value(home))
    try:
        sample = home / "probe.txt"
        sample.write_text("probe", encoding="ascii")
        probe = subprocess.run(
            ["gpg", *backup.GPG_OPTIONS, "--symmetric", "--output", f"{sample}.gpg", str(sample)],
            input=b"x" * 30 + b"\n",
            capture_output=True,
            check=False,
        )
        if probe.returncode != 0:
            if os.environ.get("CI"):
                pytest.fail("gpg cannot encrypt here")
            pytest.skip("gpg cannot run with a throwaway home here")
        yield
    finally:
        subprocess.run(["gpgconf", "--kill", "gpg-agent"], capture_output=True, check=False)
        shutil.rmtree(home, ignore_errors=True)


@pytest.mark.usefixtures("real_gpg")
def test_a_backup_decrypts_to_the_same_bytes(dumped: Path) -> None:
    original = (dumped / backup.DUMP_NAME).read_bytes()
    environ = {"BACKUP_PASSPHRASE": PASSPHRASE + "\n"}
    _, ok = backup.encrypt(dumped, environ)
    assert ok
    assert sorted(path.name for path in dumped.iterdir()) == [
        "SHA256SUMS",
        "counts.json",
        "job_ledger.dump.gpg",
    ]
    assert original not in (dumped / backup.ENCRYPTED_NAME).read_bytes()
    sums = (dumped / backup.SUMS_NAME).read_text(encoding="ascii").splitlines()
    assert [line.split("  ")[1] for line in sums] == ["job_ledger.dump.gpg", "counts.json"]
    # The passphrase without its line break decrypts it too: the same key.
    backup.decrypt(dumped, {"BACKUP_PASSPHRASE": PASSPHRASE})
    assert (dumped / backup.DUMP_NAME).read_bytes() == original


@pytest.mark.usefixtures("real_gpg")
def test_a_wrong_passphrase_leaves_no_plaintext(dumped: Path) -> None:
    backup.encrypt(dumped, {"BACKUP_PASSPHRASE": PASSPHRASE})
    with pytest.raises(BackupError, match="could not decrypt"):
        backup.decrypt(dumped, {"BACKUP_PASSPHRASE": PASSPHRASE[::-1]})
    assert not (dumped / backup.DUMP_NAME).exists()


@pytest.mark.usefixtures("real_gpg")
def test_a_changed_encrypted_file_is_refused_even_with_matching_sums(dumped: Path) -> None:
    backup.encrypt(dumped, {"BACKUP_PASSPHRASE": PASSPHRASE})
    encrypted = dumped / backup.ENCRYPTED_NAME
    data = bytearray(encrypted.read_bytes())
    data[-30] ^= 1
    encrypted.write_bytes(bytes(data))
    with pytest.raises(BackupError, match="was changed"):
        backup.decrypt(dumped, {"BACKUP_PASSPHRASE": PASSPHRASE})
    # Someone who can rewrite SHA256SUMS too still meets gpg's integrity check.
    sums = "".join(
        f"{backup._sha256(dumped / name)}  {name}\n"
        for name in (backup.ENCRYPTED_NAME, backup.COUNTS_NAME)
    )
    (dumped / backup.SUMS_NAME).write_text(sums, encoding="ascii")
    with pytest.raises(BackupError, match="could not decrypt"):
        backup.decrypt(dumped, {"BACKUP_PASSPHRASE": PASSPHRASE})
    assert not (dumped / backup.DUMP_NAME).exists(), "gpg's partial output is removed"


@pytest.mark.usefixtures("real_gpg")
def test_a_dump_over_the_limit_fails_and_leaves_nothing_to_upload(dumped: Path) -> None:
    (dumped / backup.DUMP_NAME).write_bytes(os.urandom(1_100_000))
    outcome, ok = backup.encrypt(dumped, {"BACKUP_PASSPHRASE": PASSPHRASE, "BACKUP_MAX_MB": "1"})
    assert not ok
    assert "1.1 MB of the 1 MB limit" in outcome.summary[0]
    assert "nothing is kept" in outcome.summary[1]
    # Even an upload step that ran anyway would find no file.
    assert list(dumped.iterdir()) == []


# --- SHA256SUMS -------------------------------------------------------------------


def _write_backup(folder: Path, sums: str | None = None) -> None:
    (folder / backup.ENCRYPTED_NAME).write_bytes(b"encrypted bytes")
    (folder / backup.COUNTS_NAME).write_text(backup.counts_text(COUNTS), encoding="utf-8")
    if sums is None:
        sums = "".join(
            f"{backup._sha256(folder / name)}  {name}\n"
            for name in (backup.ENCRYPTED_NAME, backup.COUNTS_NAME)
        )
    (folder / backup.SUMS_NAME).write_text(sums, encoding="ascii")


def test_matching_sums_pass(tmp_path: Path) -> None:
    _write_backup(tmp_path)
    backup.verify_sums(tmp_path)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("counts", r"counts\.json does not match SHA256SUMS"),
        ("sums missing", "SHA256SUMS is missing"),
        ("one line", "does not list exactly"),
        ("extra file", "does not list exactly"),
        ("repeated line", "a line it cannot read"),
        ("bad line", "a line it cannot read"),
    ],
)
def test_sums_that_do_not_cover_both_files_unchanged_are_refused(
    tmp_path: Path, change: str, message: str
) -> None:
    _write_backup(tmp_path)
    path = tmp_path / backup.SUMS_NAME
    lines = path.read_text(encoding="ascii").splitlines(keepends=True)
    if change == "counts":
        (tmp_path / backup.COUNTS_NAME).write_text("{}", encoding="utf-8")
    elif change == "sums missing":
        path.unlink()
    elif change == "one line":
        path.write_text(lines[0], encoding="ascii")
    elif change == "extra file":
        # A file that is there and matches is still one the backup never made.
        (tmp_path / "other.txt").write_text("invented\n", encoding="utf-8")
        extra = f"{backup._sha256(tmp_path / 'other.txt')}  other.txt\n"
        path.write_text("".join(lines) + extra, encoding="ascii")
    elif change == "repeated line":
        path.write_text(lines[0] + lines[0] + lines[1], encoding="ascii")
    else:
        path.write_text(lines[0] + "not a checksum line\n", encoding="ascii")
    with pytest.raises(BackupError, match=message):
        backup.verify_sums(tmp_path)


def test_nothing_is_decrypted_when_the_sums_do_not_match(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def never(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("gpg must not run")

    monkeypatch.setattr(subprocess, "run", never)
    _write_backup(tmp_path)
    (tmp_path / backup.ENCRYPTED_NAME).write_bytes(b"changed")
    with pytest.raises(BackupError, match="was changed"):
        backup.decrypt(tmp_path, {"BACKUP_PASSPHRASE": PASSPHRASE})


# --- counts.json --------------------------------------------------------------------


def _table(rows: int, digest: str = "a" * 32, **changes: Any) -> TableFacts:
    values: dict[str, Any] = {
        "rows": rows,
        "digest": digest,
        "row_security": True,
        "append_only": False,
        "triggers": "d41d8cd98f00b204e9800998ecf8427e",
        **changes,
    }
    return TableFacts(**values)


FACTS = Facts(
    tables={
        "boards": _table(3, "1" * 32),
        "decisions": _table(9, "2" * 32, append_only=True, triggers="3" * 32),
        "matcher_versions": _table(1, "4" * 32, append_only=True, triggers="5" * 32),
        "owner_status": _table(2, "a" * 32, append_only=True, triggers="b" * 32),
        "owner_sources": _table(1, "a" * 32, append_only=True, triggers="b" * 32),
        "prep_packets": _table(1, "a" * 32, append_only=True, triggers="b" * 32),
        "sources": _table(2, "a" * 32, append_only=True, triggers="b" * 32),
        "claims": _table(5, "a" * 32, append_only=True, triggers="b" * 32),
        "application_requests": _table(1, "a" * 32, append_only=True, triggers="b" * 32),
        "application_packets": _table(1, "a" * 32, append_only=True, triggers="b" * 32),
        "application_questions": _table(4, "a" * 32, append_only=True, triggers="b" * 32),
        "application_approvals": _table(1, "a" * 32, append_only=True, triggers="b" * 32),
        "label_sets": _table(1, "a" * 32, append_only=True, triggers="b" * 32),
        "label_items": _table(4, "a" * 32, append_only=True, triggers="b" * 32),
        "labels": _table(4, "a" * 32, append_only=True, triggers="b" * 32),
        "miss_rate_snapshots": _table(1, "a" * 32, append_only=True, triggers="b" * 32),
        "ratings": _table(2, "a" * 32, append_only=True, triggers="b" * 32),
        "rough_ratings": _table(2, "a" * 32, append_only=True, triggers="b" * 32),
        "outside_jobs": _table(2, "a" * 32, append_only=True, triggers="b" * 32),
        "outside_status": _table(3, "a" * 32, append_only=True, triggers="b" * 32),
        "job_notes": _table(3, "a" * 32, append_only=True, triggers="b" * 32),
        "posting_events": _table(12, "6" * 32, append_only=True, triggers="7" * 32),
        "postings": _table(10, "8" * 32),
    },
    sequences={
        "boards_board_id_seq": SequenceFacts(3, True),
        "decisions_decision_id_seq": SequenceFacts(9, True),
    },
)
COUNTS = Counts(
    taken_at="2026-01-05T13:17:00Z",
    server_version=170012,
    pg_dump="17.12",
    snapshot="shared",
    archive_entries=94,
    facts=FACTS,
)


def test_counts_json_holds_only_names_numbers_and_digests() -> None:
    text = backup.counts_text(COUNTS)
    assert backup.parse_counts(text) == COUNTS
    data = backup.counts_to_dict(COUNTS)
    assert data["tables"]["postings"] == {
        "rows": 10,
        "digest": "8" * 32,
        "row_security": True,
        "append_only": False,
        "triggers": "d41d8cd98f00b204e9800998ecf8427e",
    }
    assert data["sequences"]["boards_board_id_seq"] == {"last_value": 3, "is_called": True}


def _broken(change: str) -> dict[str, Any]:
    data = backup.counts_to_dict(COUNTS)
    table = data["tables"]["postings"]
    if change == "extra key":
        data["note"] = "Example Co"
    elif change == "missing key":
        del data["archive_entries"]
    elif change == "format":
        data["format"] = 2
    elif change == "snapshot":
        data["snapshot"] = "maybe"
    elif change == "row text":
        table["title"] = "Software Engineer"
    elif change == "bad digest":
        table["digest"] = "Example Co"
    elif change == "bad triggers digest":
        table["triggers"] = "Example Co"
    elif change == "rows as text":
        table["rows"] = "10"
    elif change == "rows as true":
        table["rows"] = True
    elif change == "flag as number":
        table["row_security"] = 1
    elif change == "odd name":
        data["tables"]["Example Co"] = data["tables"].pop("postings")
    elif change == "no tables":
        data["tables"] = {}
    elif change == "sequence value":
        data["sequences"]["boards_board_id_seq"]["last_value"] = 3.5
    return data


@pytest.mark.parametrize(
    "change",
    [
        "extra key",
        "missing key",
        "format",
        "snapshot",
        "row text",
        "bad digest",
        "bad triggers digest",
        "rows as text",
        "rows as true",
        "flag as number",
        "odd name",
        "no tables",
        "sequence value",
    ],
)
def test_counts_json_with_anything_else_is_refused(change: str) -> None:
    import json

    with pytest.raises(BackupError, match=r"counts\.json"):
        backup.parse_counts(json.dumps(_broken(change)))


def test_counts_json_that_is_not_json_is_refused() -> None:
    with pytest.raises(BackupError, match="not valid JSON"):
        backup.parse_counts("{")


# --- The archive's contents ---------------------------------------------------------

LISTING = """;
; Archive created at 2026-01-05 13:17:00 UTC
;     dbname: ledger
;     Dumped from database version: 17.12
;     Dumped by pg_dump version: 17.12 (Debian 17.12-1.pgdg13+1)
;
; Selected TOC Entries:
;
6; 2615 16389 SCHEMA - job_ledger postgres
220; 1259 16399 TABLE job_ledger boards postgres
3400; 0 16399 TABLE DATA job_ledger boards postgres
3401; 0 16410 TABLE DATA job_ledger decisions postgres
3402; 0 16420 TABLE DATA job_ledger matcher_versions postgres
3406; 0 16460 TABLE DATA job_ledger claims postgres
3410; 0 16500 TABLE DATA job_ledger application_approvals postgres
3411; 0 16510 TABLE DATA job_ledger application_packets postgres
3412; 0 16520 TABLE DATA job_ledger application_questions postgres
3413; 0 16530 TABLE DATA job_ledger application_requests postgres
3414; 0 16540 TABLE DATA job_ledger label_sets postgres
3415; 0 16550 TABLE DATA job_ledger label_items postgres
3416; 0 16560 TABLE DATA job_ledger labels postgres
3417; 0 16570 TABLE DATA job_ledger miss_rate_snapshots postgres
3418; 0 16580 TABLE DATA job_ledger ratings postgres
3421; 0 16610 TABLE DATA job_ledger rough_ratings postgres
3419; 0 16590 TABLE DATA job_ledger outside_jobs postgres
3420; 0 16600 TABLE DATA job_ledger outside_status postgres
3422; 0 16620 TABLE DATA job_ledger job_notes postgres
3407; 0 16470 TABLE DATA job_ledger owner_sources postgres
3408; 0 16480 TABLE DATA job_ledger prep_packets postgres
3409; 0 16490 TABLE DATA job_ledger sources postgres
3405; 0 16450 TABLE DATA job_ledger owner_status postgres
3403; 0 16430 TABLE DATA job_ledger posting_events postgres
3404; 0 16440 TABLE DATA job_ledger postings postgres
3410; 0 0 SEQUENCE SET job_ledger boards_board_id_seq postgres
3411; 0 0 SEQUENCE SET job_ledger decisions_decision_id_seq postgres
"""


def test_the_archive_listing_is_counted_not_printed() -> None:
    contents = backup.read_contents(LISTING)
    assert contents.entries == 27
    assert contents.pg_dump == "17.12"
    assert contents.table_data == set(FACTS.tables)
    assert contents.sequence_values == set(FACTS.sequences)
    assert backup.missing_from(contents, FACTS) == []


def test_a_table_or_sequence_without_data_in_the_archive_is_named() -> None:
    listing = LISTING.replace("TABLE DATA job_ledger postings", "TABLE job_ledger postings")
    listing = listing.replace("SEQUENCE SET job_ledger boards", "SEQUENCE job_ledger boards")
    assert backup.missing_from(backup.read_contents(listing), FACTS) == [
        "table postings",
        "sequence boards_board_id_seq",
    ]


# --- The comparison ---------------------------------------------------------------


def _with_table(facts: Facts, name: str, table: TableFacts | None) -> Facts:
    tables = dict(facts.tables)
    if table is None:
        del tables[name]
    else:
        tables[name] = table
    return Facts(tables, dict(facts.sequences))


def _failures(dumped: Facts, restored: Facts) -> list[str]:
    return [line.text for line in backup.compare(dumped, restored) if not line.ok]


def test_an_identical_restore_is_the_same_line_by_line() -> None:
    lines = backup.compare(FACTS, FACTS)
    assert all(line.ok for line in lines)
    assert [line.text for line in lines] == [
        "application_approvals: 1 rows at dump, 1 restored, same",
        "application_packets: 1 rows at dump, 1 restored, same",
        "application_questions: 4 rows at dump, 4 restored, same",
        "application_requests: 1 rows at dump, 1 restored, same",
        "boards: 3 rows at dump, 3 restored, same",
        "claims: 5 rows at dump, 5 restored, same",
        "decisions: 9 rows at dump, 9 restored, same",
        "job_notes: 3 rows at dump, 3 restored, same",
        "label_items: 4 rows at dump, 4 restored, same",
        "label_sets: 1 rows at dump, 1 restored, same",
        "labels: 4 rows at dump, 4 restored, same",
        "matcher_versions: 1 rows at dump, 1 restored, same",
        "miss_rate_snapshots: 1 rows at dump, 1 restored, same",
        "outside_jobs: 2 rows at dump, 2 restored, same",
        "outside_status: 3 rows at dump, 3 restored, same",
        "owner_sources: 1 rows at dump, 1 restored, same",
        "owner_status: 2 rows at dump, 2 restored, same",
        "posting_events: 12 rows at dump, 12 restored, same",
        "postings: 10 rows at dump, 10 restored, same",
        "prep_packets: 1 rows at dump, 1 restored, same",
        "ratings: 2 rows at dump, 2 restored, same",
        "rough_ratings: 2 rows at dump, 2 restored, same",
        "sources: 2 rows at dump, 2 restored, same",
        "sequence boards_board_id_seq: 3 at dump, 3 restored, same",
        "sequence decisions_decision_id_seq: 9 at dump, 9 restored, same",
    ]


@pytest.mark.parametrize("name", sorted(FACTS.tables))
def test_a_table_missing_from_the_restore_is_a_difference(name: str) -> None:
    restored = _with_table(FACTS, name, None)
    rows = FACTS.tables[name].rows
    assert _failures(FACTS, restored) == [f"{name}: {rows} rows at dump, missing from the restore"]


def test_a_table_the_dump_did_not_have_is_a_difference() -> None:
    restored = _with_table(FACTS, "surprise", _table(0))
    assert _failures(FACTS, restored) == ["surprise: not in the dump, 0 rows restored"]


def test_a_different_row_count_is_a_difference() -> None:
    restored = _with_table(FACTS, "postings", _table(9, "9" * 32))
    assert _failures(FACTS, restored) == [
        "postings: 10 rows at dump, 9 restored, different row count"
    ]


@pytest.mark.parametrize("name", sorted(FACTS.tables))
def test_the_same_count_with_different_content_is_a_difference(name: str) -> None:
    restored = _with_table(FACTS, name, replace(FACTS.tables[name], digest="f" * 32))
    rows = FACTS.tables[name].rows
    assert _failures(FACTS, restored) == [
        f"{name}: {rows} rows at dump, {rows} restored, different content"
    ]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"row_security": False}, "row-level security differs"),
        ({"triggers": "e" * 32}, "triggers differ"),
        ({"append_only": False}, "triggers differ"),
    ],
)
def test_lost_security_or_triggers_are_differences(change: dict[str, Any], problem: str) -> None:
    restored = _with_table(FACTS, "decisions", replace(FACTS.tables["decisions"], **change))
    assert _failures(FACTS, restored) == [f"decisions: 9 rows at dump, 9 restored, {problem}"]


@pytest.mark.parametrize(
    "restored",
    [SequenceFacts(2, True), SequenceFacts(3, False), None],
    ids=["value", "is_called", "missing"],
)
def test_a_sequence_that_differs_is_a_difference(restored: SequenceFacts | None) -> None:
    sequences = dict(FACTS.sequences)
    if restored is None:
        del sequences["boards_board_id_seq"]
    else:
        sequences["boards_board_id_seq"] = restored
    failures = _failures(FACTS, Facts(dict(FACTS.tables), sequences))
    assert len(failures) == 1
    assert failures[0].startswith("sequence boards_board_id_seq: ")


def test_a_sequence_the_dump_did_not_have_is_a_difference() -> None:
    sequences = {**FACTS.sequences, "extra_seq": SequenceFacts(1, False)}
    assert _failures(FACTS, Facts(dict(FACTS.tables), sequences)) == [
        "sequence extra_seq: not in the dump"
    ]


def test_every_restored_table_must_have_row_level_security_and_the_append_only_triggers() -> None:
    assert [line.ok for line in backup.properties(FACTS)] == [True, True]
    assert [line.text for line in backup.properties(FACTS)] == [
        "row-level security: on for 23 of 23 tables",
        "append-only triggers: in place on 21 of 21 tables",
    ]
    open_table = _with_table(FACTS, "boards", replace(FACTS.tables["boards"], row_security=False))
    assert [line.ok for line in backup.properties(open_table)] == [False, True]
    for name in sorted(backup.APPEND_ONLY_TABLES):
        unguarded = _with_table(FACTS, name, replace(FACTS.tables[name], append_only=False))
        assert [line.ok for line in backup.properties(unguarded)] == [True, False], name
        assert [line.ok for line in backup.properties(_with_table(FACTS, name, None))][1] is False
    assert not backup.properties(Facts({}, {}))[0].ok


# --- The command line -------------------------------------------------------------


def test_the_backup_commands_need_their_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("DATABASE_URL", "BACKUP_PASSPHRASE", "RESTORE_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    folder = str(tmp_path)
    assert cli.main(["backup-dump", "--image", IMAGE, "--out", folder]) == cli.EXIT_USAGE
    assert "DATABASE_URL is not set" in capsys.readouterr().err
    assert cli.main(["backup-encrypt", "--dir", folder]) == cli.EXIT_USAGE
    assert "BACKUP_PASSPHRASE is not set" in capsys.readouterr().err
    assert cli.main(["backup-check", "--dir", folder, "--image", IMAGE]) == cli.EXIT_USAGE
    assert "RESTORE_DATABASE_URL is not set" in capsys.readouterr().err


def test_an_unpinned_image_is_refused_before_anything_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", REMOTE)
    code = cli.main(["backup-dump", "--image", "postgres:17", "--out", str(tmp_path)])
    assert code == cli.EXIT_USAGE
    assert "pinned by digest" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        (REMOTE.replace("/privatedb", "/privatedb_test"), "on this machine"),
        # libpq connects to hostaddr; host is then only the name for TLS and the password file.
        (
            "postgresql://postgres:postgres@localhost:5432/x_test?hostaddr=203.0.113.7",
            "on this machine",
        ),
        ("postgresql://postgres:postgres@localhost:5432/job_ledger", "ends in _test"),
        ("postgresql://postgres:postgres@localhost:5432/a-b_test", "ends in _test"),
    ],
)
def test_the_restore_goes_only_into_a_local_throwaway_database(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    url: str,
    reason: str,
) -> None:
    monkeypatch.setenv("RESTORE_DATABASE_URL", url)
    assert cli.main(["backup-check", "--dir", str(tmp_path), "--image", IMAGE]) == cli.EXIT_USAGE
    err = capsys.readouterr().err
    assert reason in err
    assert "s3cret" not in err


def test_a_backup_step_that_fails_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BACKUP_PASSPHRASE", PASSPHRASE)
    assert cli.main(["backup-decrypt", "--dir", str(tmp_path)]) == cli.EXIT_RUN_FAILED
    assert "SHA256SUMS is missing" in capsys.readouterr().err


def test_encryption_over_the_limit_exits_1_after_writing_the_summary(
    monkeypatch: pytest.MonkeyPatch, dumped: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_gpg(command: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        Path(command[command.index("--output") + 1]).write_bytes(b"x" * 1_500_000)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_gpg)
    monkeypatch.setenv("BACKUP_PASSPHRASE", PASSPHRASE)
    monkeypatch.setenv("BACKUP_MAX_MB", "1")
    summary = dumped / "summary.md"
    code = cli.main(["backup-encrypt", "--dir", str(dumped), "--summary-file", str(summary)])
    assert code == cli.EXIT_RUN_FAILED
    assert "1.5 MB of the 1 MB limit" in summary.read_text(encoding="utf-8")
    assert "over the limit" in capsys.readouterr().out
    assert sorted(path.name for path in dumped.iterdir()) == ["summary.md"]
