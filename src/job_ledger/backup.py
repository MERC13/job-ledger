"""Weekly backups: an encrypted dump of the ``job_ledger`` schema, tested by a restore.

SPEC.md, A33 and A55 to A59. Four commands share this module:

- ``backup-dump`` opens one read-only snapshot, takes each table's row count and
  digest in it, then has pg_dump read the same snapshot (``--snapshot``), so
  ``counts.json`` describes exactly what the dump holds.
- ``backup-encrypt`` encrypts the dump with gpg, deletes the plaintext, writes
  ``SHA256SUMS`` and, when the encrypted file is over the size limit, deletes
  everything and fails.
- ``backup-decrypt`` checks ``SHA256SUMS`` and decrypts.
- ``backup-check`` restores the dump into an empty throwaway database and
  compares it with ``counts.json``.

pg_dump and pg_restore run from a PostgreSQL image pinned by digest, with
``docker run``. The connection settings reach them as libpq environment
variables, named on the command line without their values, so no password,
host or user appears in any process's arguments. Their error output is
printed only after :func:`sanitize` has removed the address, the user, the
password, every quoted string and the lines that can quote rows.
``counts.json`` holds table and sequence names, numbers and digests, never
row content.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import psycopg
from psycopg import sql

from job_ledger import store
from job_ledger.config import ConfigError
from job_ledger.migrate import MigrationError, pending_migrations
from job_ledger.store import DatabaseUrlError, parse_database_url

SCHEMA = "job_ledger"
DUMP_NAME = "job_ledger.dump"
ENCRYPTED_NAME = "job_ledger.dump.gpg"
COUNTS_NAME = "counts.json"
SUMS_NAME = "SHA256SUMS"
FORMAT_VERSION = 1

# pg_dump 17's custom format with zstd at its highest level and long-distance
# matching: descriptions repeat within a board, far apart in the table.
COMPRESSION = "zstd:level=19,long"
LOCK_WAIT = "60s"

PASSPHRASE_NAME = "BACKUP_PASSPHRASE"
MIN_PASSPHRASE_LENGTH = 24
MAX_MB_NAME = "BACKUP_MAX_MB"
DEFAULT_MAX_MB = 30
# A megabyte here is 1,000,000 bytes: the smaller unit, so the limit errs early.
MEGABYTE = 1_000_000
HIGHEST_MAX_MB = 500
RESTORE_URL_NAME = "RESTORE_DATABASE_URL"

# The tables whose triggers reject every update, delete and truncate.
APPEND_ONLY_TABLES = frozenset(
    {
        "posting_events",
        "decisions",
        "matcher_versions",
        "owner_status",
        "owner_sources",
        "prep_packets",
        "sources",
        "claims",
        "application_requests",
        "application_packets",
        "application_questions",
        "application_approvals",
        "label_sets",
        "label_items",
        "labels",
        "miss_rate_snapshots",
        "ratings",
        "outside_jobs",
        "outside_status",
    }
)

# Symmetric AES-256 with the strongest key derivation gpg offers, no
# compression (the dump is compressed already). The passphrase comes on
# standard input (``--passphrase-fd 0``), never as an argument.
GPG_OPTIONS = (
    "--batch",
    "--yes",
    "--no-tty",
    "--no-symkey-cache",
    "--pinentry-mode",
    "loopback",
    "--passphrase-fd",
    "0",
)
GPG_ENCRYPT = (
    "--symmetric",
    "--cipher-algo",
    "AES256",
    "--s2k-mode",
    "3",
    "--s2k-digest-algo",
    "SHA512",
    "--s2k-count",
    "65011712",
    "--compress-algo",
    "none",
)

_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}$")
_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_DIGEST = re.compile(r"^[0-9a-f]{32}$")
_DATABASE_NAME = re.compile(r"^[A-Za-z0-9_]+_test$")
_MOUNT = "/backup"

# Connection settings and the libpq environment variables that carry them.
# Anything else in an address (a certificate file, for one) cannot reach the
# container, so it is refused.
_LIBPQ = {
    "host": "PGHOST",
    "hostaddr": "PGHOSTADDR",
    "port": "PGPORT",
    "dbname": "PGDATABASE",
    "user": "PGUSER",
    "password": "PGPASSWORD",
    "sslmode": "PGSSLMODE",
    "connect_timeout": "PGCONNECT_TIMEOUT",
    "application_name": "PGAPPNAME",
    "options": "PGOPTIONS",
    "target_session_attrs": "PGTARGETSESSIONATTRS",
    "channel_binding": "PGCHANNELBINDING",
    "gssencmode": "PGGSSENCMODE",
}

# Every setting that changes how a value is written as text is fixed, so a
# row gives the same digest on the server and in the restored copy.
# row_security = off makes a query fail rather than skip rows it may not see.
_SESSION = (
    "set local statement_timeout = '5min'",
    "set local idle_in_transaction_session_timeout = '30min'",
    "set local timezone = 'UTC'",
    "set local datestyle = 'ISO, YMD'",
    "set local intervalstyle = 'postgres'",
    "set local extra_float_digits = 1",
    "set local bytea_output = 'hex'",
    "set local row_security = off",
    "set local search_path = ''",
)

# Each table with whether row-level security is on, a digest of its trigger
# definitions, and whether it has both append-only triggers, enabled: one
# before update or delete for each row (row 1, before 2, delete 8, update 16)
# and one before truncate (before 2, truncate 32).
_TABLES = """
select
    c.relname,
    c.relrowsecurity,
    md5(coalesce(string_agg(pg_get_triggerdef(t.oid) || ' ' || t.tgenabled::text, E'\\n'
        order by t.tgname collate "C"), '')),
    coalesce(bool_or(t.tgfoid = f.oid and t.tgenabled in ('O', 'A') and (t.tgtype::int & 27) = 27), false)
    and coalesce(bool_or(t.tgfoid = f.oid and t.tgenabled in ('O', 'A') and (t.tgtype::int & 34) = 34), false)
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
left join pg_trigger t on t.tgrelid = c.oid and not t.tgisinternal
cross join (select to_regprocedure('job_ledger.reject_change()')::oid as oid) f
where n.nspname = %s and c.relkind in ('r', 'p')
group by c.relname, c.relrowsecurity
order by c.relname collate "C"
"""

_SEQUENCES = """
select c.relname
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
where n.nspname = %s and c.relkind = 'S'
order by c.relname collate "C"
"""

# A digest of every row's text, in an order that does not depend on where the
# rows sit on disk, so a restored copy gives the same digest.
_TABLE_DIGEST = """
select count(*), md5(coalesce(string_agg(h, '' order by h collate "C"), ''))
from (select md5(whole_row::text) as h from {table} as whole_row) as hashed
"""


class BackupError(Exception):
    """A backup step failed. The message never holds a secret or row content."""


@dataclass(frozen=True)
class TableFacts:
    rows: int
    digest: str
    row_security: bool
    append_only: bool
    triggers: str


@dataclass(frozen=True)
class SequenceFacts:
    last_value: int
    is_called: bool


@dataclass(frozen=True)
class Facts:
    """What a backup is checked against: names, numbers and digests only."""

    tables: dict[str, TableFacts]
    sequences: dict[str, SequenceFacts]

    @property
    def rows(self) -> int:
        return sum(table.rows for table in self.tables.values())


@dataclass(frozen=True)
class Counts:
    """The contents of counts.json."""

    taken_at: str
    server_version: int
    pg_dump: str
    snapshot: str
    archive_entries: int
    facts: Facts


@dataclass(frozen=True)
class Line:
    text: str
    ok: bool


@dataclass
class Outcome:
    """What a command prints, line by line, and adds to the step summary."""

    lines: list[str] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --- Connection settings ------------------------------------------------------


@dataclass(frozen=True)
class Connection:
    """A database address split into libpq environment variables."""

    url: str
    environment: dict[str, str]
    secrets: tuple[tuple[str, str], ...]

    @property
    def params(self) -> dict[str, Any]:
        return parse_database_url(self.url)


def connection_from(url: str, name: str = "DATABASE_URL") -> Connection:
    """Split ``url`` into libpq environment variables, or fail without echoing it."""
    params = parse_database_url(url, name)
    unknown = sorted(set(params) - set(_LIBPQ))
    if unknown:
        raise DatabaseUrlError(
            f"{name} has the setting {unknown[0]!r}, which cannot be handed to pg_dump"
        )
    environment = {_LIBPQ[key]: str(value) for key, value in params.items() if value != ""}
    if "PGSSLMODE" not in environment:
        host = str(params.get("host") or "")
        hostaddr = str(params.get("hostaddr") or "")
        if not (store._is_local(host) and store._is_local(hostaddr)):
            environment["PGSSLMODE"] = "require"
    environment.setdefault("PGCONNECT_TIMEOUT", "15")
    environment.setdefault("PGAPPNAME", "job-ledger-backup")
    return Connection(url, environment, _secrets_of(params))


def _secrets_of(params: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """The parts of an address that must not reach a log, with what replaces each."""
    found: list[tuple[str, str]] = []
    for key, label in (
        ("password", "[password]"),
        ("host", "[host]"),
        ("hostaddr", "[host]"),
        ("user", "[user]"),
        ("dbname", "[database]"),
    ):
        for part in str(params.get(key) or "").split(","):
            part = part.strip()
            if part:
                found.append((part, label))
    user = str(params.get("user") or "")
    if "." in user:
        # Supabase's pooler names the project in the user: postgres.<project>.
        found.append((user.split(".", 1)[1], "[project]"))
    # One label for each value, the first that applies, then the longest
    # first, so a value inside another is not replaced in part.
    labels = dict(reversed(found))
    return tuple(sorted(labels.items(), key=lambda item: (-len(item[0]), item[0])))


def require_pinned(image: str) -> str:
    if not _IMAGE.match(image):
        raise ConfigError("--image must name a PostgreSQL image pinned by digest (NAME@sha256:...)")
    return image


# --- Output that may quote the database -----------------------------------------

# Lines that start a message from pg_dump, pg_restore, gpg, docker or the server.
_MESSAGE = re.compile(
    r"^(?:(?:pg_dump|pg_restore|gpg|docker|psql): "
    r"|(?:ERROR|FATAL|PANIC|WARNING|NOTICE|HINT):"
    r"|Error response from daemon: )"
)
# Detail and context can quote a row, a key or a statement.
_DETAIL = re.compile(
    r"^(?:(?:pg_dump|pg_restore|psql): )?(?:detail|context|command was|query was|query)\b",
    re.IGNORECASE,
)
_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_IPV6 = re.compile(r"\((?=[0-9A-Fa-f:.]*:)[0-9A-Fa-f:.]+\)")
# A double-quoted string, or a quote left open at the end of a line.
_QUOTED = re.compile(r'"([^"]*)(?:"|$)')
# What this filter puts in place of a secret: "[host]" says more than "[value]".
_LABEL = re.compile(r"\[[a-z]+\]")
MAX_LINE = 300
MAX_LINES = 30


def _hide_quoted(match: re.Match[str]) -> str:
    return match[0] if _LABEL.fullmatch(match[1]) else '"[value]"'


def sanitize(text: str, secrets: Sequence[tuple[str, str]] = ()) -> str:
    """Keep the message lines of a tool's error output, without secrets or row content.

    Only lines that start a message are kept: DETAIL and CONTEXT lines, the
    statements a tool echoes, and any line that continues another (a quoted
    value with a line break) are dropped. On a kept line the address, the
    user, the password and the database name are replaced, then IP addresses,
    then every double-quoted string, wherever it sits in the line, and a quote
    left open runs to the end of the line. The server quotes names and input
    values alike, so a table name goes too; only a label put in here, such as
    "[host]", stays.
    """
    kept: list[str] = []
    dropped = 0
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        if not _MESSAGE.match(line) or _DETAIL.match(line):
            dropped += 1
            continue
        for value, label in secrets:
            line = re.sub(re.escape(value), label, line, flags=re.IGNORECASE)
        line = _IPV4.sub("[address]", line)
        line = _IPV6.sub("([address])", line)
        line = _QUOTED.sub(_hide_quoted, line)
        if len(line) > MAX_LINE:
            line = line[: MAX_LINE - 3] + "..."
        kept.append(line)
    if len(kept) > MAX_LINES:
        dropped += len(kept) - MAX_LINES
        kept = kept[:MAX_LINES]
    if dropped:
        kept.append(f"({dropped} line(s) of detail left out)")
    return "\n".join(kept)


# --- The tools ------------------------------------------------------------------


class Tools(Protocol):
    """Where pg_dump and pg_restore run."""

    def prepare(self) -> None: ...

    def run(
        self, args: Sequence[str], *, folder: Path, env: Mapping[str, str], writable: bool
    ) -> subprocess.CompletedProcess[bytes]: ...

    def file(self, name: str) -> str:
        """The path of a file in ``folder`` as the tools see it."""
        ...


@dataclass(frozen=True)
class DockerTools:
    """pg_dump and pg_restore from a PostgreSQL image pinned by digest."""

    image: str

    def prepare(self) -> None:
        result = _run_program(["docker", "pull", "--quiet", self.image], env=None)
        if result.returncode != 0:
            raise BackupError(
                "docker could not pull the PostgreSQL image:\n" + sanitize(_text(result.stderr))
            )

    def command(
        self, args: Sequence[str], *, folder: Path, names: Sequence[str], writable: bool
    ) -> list[str]:
        """The docker command line: variables by name only, the folder mounted."""
        command = ["docker", "run", "--rm", "--pull=never", "--network=host"]
        if hasattr(os, "getuid"):
            # Files the tools write belong to this user, not to root.
            command += ["--user", f"{os.getuid()}:{os.getgid()}"]
        for name in sorted(names):
            command += ["--env", name]
        mount = f"type=bind,source={folder.resolve()},target={_MOUNT}"
        command += ["--mount", mount if writable else mount + ",readonly"]
        return [*command, self.image, *args]

    def run(
        self, args: Sequence[str], *, folder: Path, env: Mapping[str, str], writable: bool
    ) -> subprocess.CompletedProcess[bytes]:
        command = self.command(args, folder=folder, names=list(env), writable=writable)
        return _run_program(command, env={**os.environ, **env})

    def file(self, name: str) -> str:
        return f"{_MOUNT}/{name}"


def _run_program(
    command: Sequence[str], *, env: Mapping[str, str] | None, stdin: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            list(command),
            env=None if env is None else dict(env),
            input=stdin,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        raise BackupError(f"{command[0]} is not installed or not on PATH") from None


def _text(data: bytes | str | None) -> str:
    if data is None:
        return ""
    return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data


def pg_dump_args(tools: Tools, snapshot: str | None) -> list[str]:
    args = [
        "pg_dump",
        "--format=custom",
        f"--compress={COMPRESSION}",
        f"--schema={SCHEMA}",
        f"--lock-wait-timeout={LOCK_WAIT}",
    ]
    if snapshot:
        args.append(f"--snapshot={snapshot}")
    return [*args, f"--file={tools.file(DUMP_NAME)}"]


def pg_restore_args(tools: Tools, database: str) -> list[str]:
    # --dbname always: without it pg_restore writes the whole dump to its output.
    return [
        "pg_restore",
        "--no-owner",
        "--no-privileges",
        "--exit-on-error",
        "--single-transaction",
        f"--dbname={database}",
        tools.file(DUMP_NAME),
    ]


# --- Facts from a database ------------------------------------------------------


@contextlib.contextmanager
def consistent_read(conn: psycopg.Connection) -> Iterator[None]:
    """One read-only transaction in which every query sees the same rows."""
    with conn.transaction():
        conn.execute("set transaction isolation level repeatable read, read only")
        for statement in _SESSION:
            conn.execute(statement)
        yield


def export_snapshot(conn: psycopg.Connection) -> str:
    row = conn.execute("select pg_export_snapshot()").fetchone()
    assert row is not None
    return str(row[0])


def take_facts(conn: psycopg.Connection) -> Facts:
    """Row counts, digests and settings of every table and sequence in the schema.

    Run inside :func:`consistent_read`. Sequence values are not part of a
    snapshot: they are read as they are at that moment.
    """
    tables: dict[str, TableFacts] = {}
    for name, row_security, triggers, append_only in conn.execute(_TABLES, (SCHEMA,)):
        query = sql.SQL(_TABLE_DIGEST).format(table=sql.Identifier(SCHEMA, name))
        row = conn.execute(query).fetchone()
        assert row is not None
        tables[name] = TableFacts(
            rows=int(row[0]),
            digest=str(row[1]),
            row_security=bool(row_security),
            append_only=bool(append_only),
            triggers=str(triggers),
        )
    sequences: dict[str, SequenceFacts] = {}
    for (name,) in conn.execute(_SEQUENCES, (SCHEMA,)).fetchall():
        query = sql.SQL("select last_value, is_called from {}").format(sql.Identifier(SCHEMA, name))
        row = conn.execute(query).fetchone()
        assert row is not None
        sequences[name] = SequenceFacts(last_value=int(row[0]), is_called=bool(row[1]))
    return Facts(tables, sequences)


# --- counts.json ----------------------------------------------------------------


def counts_to_dict(counts: Counts) -> dict[str, Any]:
    return {
        "format": FORMAT_VERSION,
        "taken_at": counts.taken_at,
        "server_version": counts.server_version,
        "pg_dump": counts.pg_dump,
        "snapshot": counts.snapshot,
        "archive_entries": counts.archive_entries,
        "tables": {
            name: {
                "rows": table.rows,
                "digest": table.digest,
                "row_security": table.row_security,
                "append_only": table.append_only,
                "triggers": table.triggers,
            }
            for name, table in sorted(counts.facts.tables.items())
        },
        "sequences": {
            name: {"last_value": sequence.last_value, "is_called": sequence.is_called}
            for name, sequence in sorted(counts.facts.sequences.items())
        },
    }


def counts_text(counts: Counts) -> str:
    return json.dumps(counts_to_dict(counts), indent=2) + "\n"


def _field(data: Mapping[str, Any], key: str, kind: type, where: str) -> Any:
    if key not in data:
        raise BackupError(f"counts.json: {where} has no {key!r}")
    value = data[key]
    # bool is an int in Python, so each is checked apart.
    if kind is int and (isinstance(value, bool) or not isinstance(value, int)):
        raise BackupError(f"counts.json: {where}.{key} is not a whole number")
    if kind is not int and not isinstance(value, kind):
        raise BackupError(f"counts.json: {where}.{key} is not a {kind.__name__}")
    return value


def _exact_keys(data: Any, keys: set[str], where: str) -> Mapping[str, Any]:
    if not isinstance(data, dict):
        raise BackupError(f"counts.json: {where} is not an object")
    if set(data) != keys:
        raise BackupError(f"counts.json: {where} has unexpected or missing keys")
    return data


def _named(data: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(data, dict):
        raise BackupError(f"counts.json: {where} is not an object")
    for name in data:
        if not _NAME.match(name):
            raise BackupError(f"counts.json: {where} has a name that is not a plain identifier")
    return data


def parse_counts(text: str) -> Counts:
    """Read counts.json, refusing anything but names, numbers and digests."""
    try:
        data = json.loads(text)
    except ValueError:
        raise BackupError("counts.json is not valid JSON") from None
    top = {
        "format",
        "taken_at",
        "server_version",
        "pg_dump",
        "snapshot",
        "archive_entries",
        "tables",
        "sequences",
    }
    data = _exact_keys(data, top, "the file")
    if data["format"] != FORMAT_VERSION:
        raise BackupError(f"counts.json has format {data['format']!r}, not {FORMAT_VERSION}")
    if data["snapshot"] not in ("shared", "separate"):
        raise BackupError("counts.json: snapshot is neither 'shared' nor 'separate'")
    tables: dict[str, TableFacts] = {}
    for name, entry in _named(data["tables"], "tables").items():
        where = f"tables.{name}"
        entry = _exact_keys(
            entry, {"rows", "digest", "row_security", "append_only", "triggers"}, where
        )
        digests = (_field(entry, "digest", str, where), _field(entry, "triggers", str, where))
        if not all(_DIGEST.match(digest) for digest in digests):
            raise BackupError(f"counts.json: {where} has a digest that is not 32 hex digits")
        tables[name] = TableFacts(
            rows=_field(entry, "rows", int, where),
            digest=digests[0],
            row_security=_field(entry, "row_security", bool, where),
            append_only=_field(entry, "append_only", bool, where),
            triggers=digests[1],
        )
    sequences: dict[str, SequenceFacts] = {}
    for name, entry in _named(data["sequences"], "sequences").items():
        where = f"sequences.{name}"
        entry = _exact_keys(entry, {"last_value", "is_called"}, where)
        sequences[name] = SequenceFacts(
            last_value=_field(entry, "last_value", int, where),
            is_called=_field(entry, "is_called", bool, where),
        )
    if not tables:
        raise BackupError("counts.json lists no table")
    return Counts(
        taken_at=_field(data, "taken_at", str, "the file"),
        server_version=_field(data, "server_version", int, "the file"),
        pg_dump=_field(data, "pg_dump", str, "the file"),
        snapshot=data["snapshot"],
        archive_entries=_field(data, "archive_entries", int, "the file"),
        facts=Facts(tables, sequences),
    )


# --- The archive's table of contents --------------------------------------------


@dataclass(frozen=True)
class Contents:
    entries: int
    pg_dump: str
    table_data: frozenset[str]
    sequence_values: frozenset[str]


def read_contents(listing: str) -> Contents:
    """Count the entries of ``pg_restore --list`` and note which tables have data."""
    entries = [line for line in listing.splitlines() if line.strip() and not line.startswith(";")]
    version = re.search(r"^;\s+Dumped by pg_dump version: (\d+(?:\.\d+)*)", listing, re.MULTILINE)
    data = re.findall(rf"^\d+; \d+ \d+ TABLE DATA {SCHEMA} (\S+)", listing, re.MULTILINE)
    values = re.findall(rf"^\d+; \d+ \d+ SEQUENCE SET {SCHEMA} (\S+)", listing, re.MULTILINE)
    return Contents(
        entries=len(entries),
        pg_dump=version[1] if version else "unknown",
        table_data=frozenset(data),
        sequence_values=frozenset(values),
    )


def missing_from(contents: Contents, facts: Facts) -> list[str]:
    """Tables and sequences the archive holds no data for."""
    missing = [f"table {name}" for name in sorted(set(facts.tables) - contents.table_data)]
    missing += [
        f"sequence {name}" for name in sorted(set(facts.sequences) - contents.sequence_values)
    ]
    return missing


# --- The dump side --------------------------------------------------------------


def _refused_snapshot(stderr: str) -> bool:
    """Whether pg_dump failed because it could not import the exported snapshot."""
    return "snapshot" in stderr.lower()


def _megabytes(size: int) -> str:
    return f"{size / MEGABYTE:.1f} MB"


def _remove(*paths: Path) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


def dump(url: str, out: Path, tools: Tools) -> Outcome:
    """Dump the schema into ``out`` and write counts.json beside it."""
    connection = connection_from(url)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    plain, counts_path = out / DUMP_NAME, out / COUNTS_NAME
    _remove(plain, counts_path, out / ENCRYPTED_NAME, out / SUMS_NAME)
    tools.prepare()
    outcome = Outcome()
    with store.connect(url) as conn:
        server_version = int(_scalar(conn, "show server_version_num"))
        with consistent_read(conn):
            snapshot = export_snapshot(conn)
            taken_at = str(_scalar(conn, 'select to_char(now(), \'YYYY-MM-DD"T"HH24:MI:SS"Z"\')'))
            facts = take_facts(conn)
            mode = "shared"
            result = tools.run(
                pg_dump_args(tools, snapshot),
                folder=out,
                env=connection.environment,
                writable=True,
            )
            stderr = _text(result.stderr)
            if result.returncode != 0 and _refused_snapshot(stderr):
                # The documented fallback: the counts stand as taken just
                # before, and the database concurrency group keeps the daily
                # run and migrations from writing in between.
                outcome.warnings.append(
                    "pg_dump could not use the exported snapshot, so it read the database "
                    "again; the counts were taken just before the dump"
                )
                _remove(plain)
                mode = "separate"
                result = tools.run(
                    pg_dump_args(tools, None),
                    folder=out,
                    env=connection.environment,
                    writable=True,
                )
                stderr = _text(result.stderr)
            if result.returncode != 0:
                _remove(plain)
                raise BackupError("pg_dump failed:\n" + sanitize(stderr, connection.secrets))
    if not plain.is_file():
        raise BackupError("pg_dump reported success but wrote no dump")
    listing = tools.run(
        ["pg_restore", "--list", tools.file(DUMP_NAME)], folder=out, env={}, writable=False
    )
    if listing.returncode != 0:
        raise BackupError("pg_restore could not read the dump:\n" + sanitize(_text(listing.stderr)))
    contents = read_contents(_text(listing.stdout))
    missing = missing_from(contents, facts)
    if missing:
        raise BackupError("the dump holds no data for " + ", ".join(missing))
    counts = Counts(
        taken_at=taken_at,
        server_version=server_version,
        pg_dump=contents.pg_dump,
        snapshot=mode,
        archive_entries=contents.entries,
        facts=facts,
    )
    counts_path.write_text(counts_text(counts), encoding="utf-8", newline="\n")
    where = "in the dump's own snapshot" if mode == "shared" else "just before the dump"
    size = _megabytes(plain.stat().st_size)
    outcome.lines += [
        f"counts taken {where}: {len(facts.tables)} tables, {facts.rows} rows, "
        f"{len(facts.sequences)} sequences",
        f"pg_dump {contents.pg_dump} wrote {contents.entries} archive entries, {size}",
    ]
    outcome.summary += [
        "### Backup",
        "",
        f"- Counts taken {where}: {len(facts.tables)} tables, {facts.rows} rows, "
        f"{len(facts.sequences)} sequences",
        f"- pg_dump {contents.pg_dump}: {contents.entries} archive entries, {size} before encryption",
    ]
    return outcome


def _scalar(conn: psycopg.Connection, query: str, *params: Any) -> Any:
    row = conn.execute(query, params or None).fetchone()
    assert row is not None
    return row[0]


# --- Encryption -----------------------------------------------------------------


def read_passphrase(environ: Mapping[str, str]) -> str:
    """The passphrase, with one trailing line break removed, or a refusal.

    ``gh secret set NAME < FILE`` drops trailing line breaks, but a secret set
    another way may keep one. gpg reads only the first line, so a line break
    inside would quietly shorten the passphrase: it is refused.
    """
    value = environ.get(PASSPHRASE_NAME, "")
    if value.endswith("\r\n"):
        value = value[:-2]
    elif value.endswith("\n"):
        value = value[:-1]
    if not value:
        raise ConfigError(f"{PASSPHRASE_NAME} is not set: see NEXT_STEPS.md")
    if "\n" in value or "\r" in value:
        raise ConfigError(
            f"{PASSPHRASE_NAME} has a line break inside it, and gpg would read only its "
            "first line: set it again as one line"
        )
    if len(value) < MIN_PASSPHRASE_LENGTH:
        raise ConfigError(
            f"{PASSPHRASE_NAME} is shorter than {MIN_PASSPHRASE_LENGTH} characters: "
            "make a new one as NEXT_STEPS.md says"
        )
    return value


def read_max_mb(environ: Mapping[str, str]) -> int:
    text = environ.get(MAX_MB_NAME, "").strip()
    if not text:
        return DEFAULT_MAX_MB
    if not text.isdigit() or not 1 <= int(text) <= HIGHEST_MAX_MB:
        raise ConfigError(f"{MAX_MB_NAME} must be a whole number of MB from 1 to {HIGHEST_MAX_MB}")
    return int(text)


def _gpg(args: Sequence[str], passphrase: str) -> subprocess.CompletedProcess[bytes]:
    return _run_program(
        ["gpg", *GPG_OPTIONS, *args], env=None, stdin=(passphrase + "\n").encode("utf-8")
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def encrypt(folder: Path, environ: Mapping[str, str]) -> tuple[Outcome, bool]:
    """Encrypt the dump, delete the plaintext, write SHA256SUMS and check the size.

    Returns what to print and whether the encrypted file is within the limit.
    Over the limit, the encrypted dump, counts.json and SHA256SUMS are deleted
    too, so the folder holds nothing a later step could upload (SPEC.md, A55).
    """
    passphrase = read_passphrase(environ)
    limit = read_max_mb(environ)
    plain, encrypted = folder / DUMP_NAME, folder / ENCRYPTED_NAME
    if not plain.is_file() or not (folder / COUNTS_NAME).is_file():
        raise BackupError(f"{folder.as_posix()} holds no dump and counts.json to encrypt")
    _remove(encrypted, folder / SUMS_NAME)
    result = _gpg([*GPG_ENCRYPT, "--output", str(encrypted), str(plain)], passphrase)
    if result.returncode != 0 or not encrypted.is_file():
        _remove(encrypted)
        raise BackupError("gpg could not encrypt the dump:\n" + sanitize(_text(result.stderr)))
    _remove(plain)
    sums = "".join(f"{_sha256(folder / name)}  {name}\n" for name in (ENCRYPTED_NAME, COUNTS_NAME))
    (folder / SUMS_NAME).write_text(sums, encoding="ascii", newline="\n")
    size = encrypted.stat().st_size
    shown = f"{_megabytes(size)} of the {limit} MB limit ({MAX_MB_NAME})"
    outcome = Outcome(
        lines=[f"encrypted the dump: {shown}; the unencrypted dump is deleted"],
        summary=[f"- Encrypted dump: {shown}"],
    )
    if size > limit * MEGABYTE:
        _remove(encrypted, folder / COUNTS_NAME, folder / SUMS_NAME)
        outcome.lines.append("over the limit: nothing is kept; the options are in SPEC.md, A59")
        outcome.summary.append(
            "- **Over the limit: nothing is kept.** The options are in SPEC.md, A59."
        )
        return outcome, False
    return outcome, True


def verify_sums(folder: Path) -> None:
    """Check SHA256SUMS: exactly the encrypted dump and counts.json, both unchanged."""
    path = folder / SUMS_NAME
    if not path.is_file():
        raise BackupError(f"{SUMS_NAME} is missing")
    listed: dict[str, str] = {}
    for line in path.read_text(encoding="ascii", errors="replace").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](\S+)", line)
        if match is None or match[2] in listed:
            raise BackupError(f"{SUMS_NAME} has a line it cannot read")
        listed[match[2]] = match[1]
    if set(listed) != {ENCRYPTED_NAME, COUNTS_NAME}:
        raise BackupError(f"{SUMS_NAME} does not list exactly {ENCRYPTED_NAME} and {COUNTS_NAME}")
    for name, expected in sorted(listed.items()):
        if not (folder / name).is_file():
            raise BackupError(f"{name} is missing")
        if _sha256(folder / name) != expected:
            raise BackupError(f"{name} does not match {SUMS_NAME}: the backup was changed")


def decrypt(folder: Path, environ: Mapping[str, str]) -> Outcome:
    verify_sums(folder)
    passphrase = read_passphrase(environ)
    plain = folder / DUMP_NAME
    _remove(plain)
    result = _gpg(["--decrypt", "--output", str(plain), str(folder / ENCRYPTED_NAME)], passphrase)
    if result.returncode != 0:
        # gpg writes what it decrypted before it finds a changed file.
        _remove(plain)
        raise BackupError(
            "gpg could not decrypt the backup (a wrong passphrase, or a changed file):\n"
            + sanitize(_text(result.stderr))
        )
    return Outcome(lines=[f"{SUMS_NAME} matches, and the dump is decrypted"])


# --- The check side -------------------------------------------------------------


def compare(dumped: Facts, restored: Facts) -> list[Line]:
    """One line per table and per sequence, with numbers only."""
    lines: list[Line] = []
    for name in sorted(dumped.tables.keys() | restored.tables.keys()):
        before, after = dumped.tables.get(name), restored.tables.get(name)
        if after is None:
            assert before is not None
            lines.append(
                Line(f"{name}: {before.rows} rows at dump, missing from the restore", False)
            )
            continue
        if before is None:
            lines.append(Line(f"{name}: not in the dump, {after.rows} rows restored", False))
            continue
        problems: list[str] = []
        if before.rows != after.rows:
            problems.append("different row count")
        elif before.digest != after.digest:
            problems.append("different content")
        if before.row_security != after.row_security:
            problems.append("row-level security differs")
        if before.triggers != after.triggers or before.append_only != after.append_only:
            problems.append("triggers differ")
        verdict = ", ".join(problems) if problems else "same"
        lines.append(
            Line(
                f"{name}: {before.rows} rows at dump, {after.rows} restored, {verdict}",
                not problems,
            )
        )
    for name in sorted(dumped.sequences.keys() | restored.sequences.keys()):
        was, now = dumped.sequences.get(name), restored.sequences.get(name)
        if now is None or was is None:
            where = "missing from the restore" if now is None else "not in the dump"
            lines.append(Line(f"sequence {name}: {where}", False))
            continue
        same = was == now
        lines.append(
            Line(
                f"sequence {name}: {was.last_value} at dump, {now.last_value} restored, "
                + ("same" if same else "different"),
                same,
            )
        )
    return lines


def properties(restored: Facts) -> list[Line]:
    """What every restored copy must have, whatever the dump said."""
    tables = restored.tables
    secured = sum(table.row_security for table in tables.values())
    lines = [
        Line(
            f"row-level security: on for {secured} of {len(tables)} tables",
            bool(tables) and secured == len(tables),
        )
    ]
    guarded = sorted(
        name for name in APPEND_ONLY_TABLES if name in tables and tables[name].append_only
    )
    lines.append(
        Line(
            f"append-only triggers: in place on {len(guarded)} of {len(APPEND_ONLY_TABLES)} tables",
            len(guarded) == len(APPEND_ONLY_TABLES),
        )
    )
    return lines


def migration_line(conn: psycopg.Connection) -> Line:
    """Whether the restored migrations' checksums match this code's files."""
    try:
        waiting = pending_migrations(conn)
    except MigrationError as error:
        return Line(f"migrations: {error}", False)
    applied = _scalar(conn, "select count(*) from job_ledger.schema_migrations")
    text = f"migrations: {applied} applied, each checksum matches the code"
    if waiting:
        text += f"; {len(waiting)} not applied at dump time"
    return Line(text, True)


def _restore_target(url: str) -> Connection:
    connection = connection_from(url, RESTORE_URL_NAME)
    params = connection.params
    host = str(params.get("host") or "")
    hostaddr = str(params.get("hostaddr") or "")
    database = str(params.get("dbname") or "")
    if not (store._is_local(host) and store._is_local(hostaddr)):
        raise ConfigError(f"{RESTORE_URL_NAME} must name a database on this machine")
    if not _DATABASE_NAME.match(database):
        raise ConfigError(
            f"{RESTORE_URL_NAME} must name a throwaway database whose name ends in _test"
        )
    return connection


def check(folder: Path, url: str, tools: Tools) -> tuple[Outcome, bool]:
    """Restore the dump into an empty throwaway database and compare it with counts.json."""
    connection = _restore_target(url)
    counts_path = folder / COUNTS_NAME
    if not counts_path.is_file() or not (folder / DUMP_NAME).is_file():
        raise BackupError(f"{folder.as_posix()} holds no decrypted dump and counts.json")
    counts = parse_counts(counts_path.read_text(encoding="utf-8"))
    with store.connect(url) as conn:
        if _scalar(conn, "select to_regnamespace(%s) is not null", SCHEMA):
            raise BackupError(
                f"the restore database already has a {SCHEMA} schema: use an empty one"
            )
    tools.prepare()
    database = str(connection.params["dbname"])
    result = tools.run(
        pg_restore_args(tools, database), folder=folder, env=connection.environment, writable=False
    )
    if result.returncode != 0:
        raise BackupError(
            "pg_restore failed:\n" + sanitize(_text(result.stderr), connection.secrets)
        )
    with store.connect(url) as conn, consistent_read(conn):
        restored = take_facts(conn)
        checked = [*compare(counts.facts, restored), *properties(restored), migration_line(conn)]
    failed = [line for line in checked if not line.ok]
    verdict = (
        "result: the backup restores, and it matches what was dumped"
        if not failed
        else f"result: {len(failed)} difference(s)"
    )
    outcome = Outcome(lines=[line.text for line in checked] + [verdict])
    outcome.summary = [
        "### Restore test",
        "",
        f"Backup taken {counts.taken_at} by pg_dump {counts.pg_dump}, "
        f"counts taken {'in its own snapshot' if counts.snapshot == 'shared' else 'just before it'}.",
        "",
        *[f"- {'ok' if line.ok else '**differs**'}: {line.text}" for line in checked],
        "",
        f"**{verdict}**",
    ]
    return outcome, not failed
