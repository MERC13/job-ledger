"""Prep packets in a real PostgreSQL: what is stored, and the owner's two commands.

The same story runs against the in-memory store (test_prep.py), so the two
cannot drift apart. These tests need TEST_DATABASE_URL. Every posting, page
and answer here is invented.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import psycopg
import pytest

import scenario
from fakes import FakeClaude, MemoryStore
from job_ledger import cli
from job_ledger.migrate import migrate
from job_ledger.owner import owner
from job_ledger.prep import packet as packet_asks
from job_ledger.prep import prep
from job_ledger.prep.prep import PacketRow
from job_ledger.prep.sources import SOURCE_ERROR_KINDS
from job_ledger.storage.connection import row_fields
from job_ledger.storage.store import PgStore
from scenario import (
    ABOUT_URL,
    GONE_URL,
    FakeReader,
    check_reply,
    cited_reply,
    page,
    prep_once,
    suggest_reply,
)
from test_owner_pg import OWNER, login_allowed, scalar

pytestmark = pytest.mark.postgres
S = scenario.STORY_ID


class Desk:
    """The PostgreSQL store with the in-memory store's two owner shortcuts."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self.store = PgStore(conn)

    def mark(self, posting_id: str, status: str) -> None:
        applied = scenario.START.date() if status == "applied" else None
        reason = "Invented." if status == "dismissed" else None
        owner.record(self.conn, posting_id, owner.Mark(status, applied, reason))

    def add_source(self, posting_id: str, url: str) -> None:
        owner.add_source(self.conn, posting_id, url)


@pytest.fixture
def desk(pg_conn: Any) -> Desk:
    migrate(pg_conn)
    return Desk(pg_conn)


@pytest.fixture
def told(desk: Desk) -> Desk:
    """The prep story, stored."""
    scenario.prep_story(desk.store, desk.mark, desk.add_source)
    return desk


def rows(conn: Any, table: str, order: str) -> list[dict[str, Any]]:
    from psycopg.rows import dict_row

    with conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(f"select * from job_ledger.{table} order by {order}").fetchall()


def in_memory() -> PacketRow:
    store = MemoryStore()
    scenario.prep_story(store, store.mark, store.add_source)
    ((_, packet),) = store.packets
    return packet


# --- storage -------------------------------------------------------------------------


def test_postgresql_stores_the_packet_the_memory_store_was_given(told: Desk) -> None:
    expected = in_memory()
    (packet,) = rows(told.conn, "prep_packets", "packet_id")
    for name, value in row_fields(expected).items():
        if name not in ("sources", "claims", "suggestions"):
            assert packet["cost_usd" if name == "cost" else name] == value, name
    assert (packet["status"], packet["run_id"]) == ("made", 1)
    assert tuple(packet["suggestions"]) == expected.suggestions
    for table, items in (("sources", expected.sources), ("claims", expected.claims)):
        stored = rows(told.conn, table, "position")
        assert len(stored) == len(items)
        for row, item in zip(stored, items, strict=True):
            for name, value in row_fields(item).items():
                assert row[name] == (list(value) if name == "quotes" else value), (table, name)
    purposes = "select array_agg(distinct purpose) from job_ledger.api_calls"
    assert scalar(told.conn, purposes) == ["prep"]
    assert scalar(told.conn, "select sum(cost_usd) from job_ledger.api_calls") == expected.cost


def test_the_requests_are_the_same_in_both_stores(desk: Desk) -> None:
    def script(store: Any, marks: Any) -> list[Any]:
        """What each day's requests were, with the marks made before each."""
        steps = [
            [("mark", 3, "shortlisted"), ("mark", 1, "shortlisted"), ("add", 1, ABOUT_URL)],
            [("mark", 3, "applied"), ("add", 1, GONE_URL), ("mark", 2, "applied")],
            [("mark", 1, "dismissed"), ("mark", 3, "shortlisted")],
            [("mark", 1, "shortlisted"), ("mark", 3, "cleared")],
            # Stages set on the dashboard: an interview keeps a request, and
            # "interested" and "rejected" end it.
            [("mark", 1, "interview_upcoming"), ("mark", 2, "oa_todo")],
            [("mark", 1, "rejected"), ("mark", 3, "shortlisted")],
            [("mark", 3, "interested")],
        ]
        seen = []
        for day, step in enumerate(steps):

            def before(step: Any = step) -> None:
                for kind, number, value in step:
                    action = marks.mark if kind == "mark" else marks.add_source
                    action(S[number], value)
                seen.append(store.prep_requests())

            # Two packets fit in each day at most.
            claude = FakeClaude([cited_reply(), suggest_reply()] * 2)
            reader = FakeReader(page(), scenario.blocked_page())
            prep_once(store, claude, reader, day=day, before=before)
        seen.append(store.prep_requests())
        return seen

    memory = MemoryStore()
    expected = script(memory, memory)
    assert script(desk.store, desk) == expected
    assert [[S_number(each) for each in day] for day in expected] == [
        [3, 1],
        [3, 1],
        [3],
        [1],
        [1],
        [3],
        [],
        [],
    ]
    assert [each.is_finished for day in expected for each in day] == [
        *(False, False),
        *(True, False),
        False,
        # The new shortlist asks for a new packet, which that run made.
        *(False, True),
        False,
    ]


def S_number(request: Any) -> int:
    return next(number for number, each in S.items() if each == request.posting_id)


def test_a_packet_is_stored_whole_or_not_at_all(told: Desk) -> None:
    import dataclasses

    packet = in_memory()
    broken = dataclasses.replace(packet.claims[0], verdict="not_supported")
    with pytest.raises(psycopg.errors.CheckViolation):
        told.store.record_packet(1, dataclasses.replace(packet, claims=(broken,)))
    for table, count in (("prep_packets", 1), ("sources", 3), ("claims", 6)):
        assert scalar(told.conn, f"select count(*) from job_ledger.{table}") == count


@pytest.mark.parametrize(
    ("table", "column", "allowed"),
    [
        ("sources", "error_kind", {*SOURCE_ERROR_KINDS, "no_text"}),
        ("prep_packets", "not_made_cause", set(prep.NOT_MADE_CAUSES)),
        ("claims", "drop_reason", set(prep.DROP_REASONS)),
        ("claims", "verdict", set(packet_asks.VERDICTS)),
    ],
)
def test_the_database_allows_exactly_the_codes_the_code_writes(
    desk: Desk, table: str, column: str, allowed: set[str]
) -> None:
    definitions = [
        text
        for (text,) in desk.conn.execute(
            "select pg_get_constraintdef(oid) from pg_constraint"
            " where conrelid = %s::regclass and contype = 'c'",
            (f"job_ledger.{table}",),
        ).fetchall()
    ]
    (listed,) = [text for text in definitions if text.startswith(f"CHECK (({column} = ANY")]
    assert set(re.findall(r"'(\w+)'", listed)) == allowed


def test_rows_are_never_changed_or_removed(told: Desk) -> None:
    for table, column in (
        ("owner_sources", "url"),
        ("prep_packets", "model"),
        ("sources", "title"),
        ("claims", "text"),
    ):
        for statement in (
            f"update job_ledger.{table} set {column} = {column}",
            f"delete from job_ledger.{table}",
            f"truncate job_ledger.{table} cascade",
        ):
            with pytest.raises(psycopg.errors.RestrictViolation):
                told.conn.execute(statement)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.example.com/about",
        "https://www.example.com/a b",
        "https://www.example.com/\n",
        "https://" + "x" * 2_000,
        "https://a",
    ],
)
def test_the_database_refuses_an_address_the_tool_would(told: Desk, url: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.add_source(told.conn, S[1], url)


@pytest.mark.parametrize(
    "change",
    [
        "status = 'shown', drop_reason = null",
        "drop_reason = null",
        "drop_reason = 'not_checked'",
        "status = 'flagged', drop_reason = null",
        "status = 'flagged', drop_reason = null, verdict = 'supported'",
        "status = 'shown', drop_reason = null, verdict = 'partly_supported'",
        "status = 'shown', drop_reason = null, verdict = 'supported', "
        "not_checked_cause = 'output_invalid'",
    ],
)
def test_a_claim_is_shown_only_when_the_second_pass_supported_it(told: Desk, change: str) -> None:
    # On a copy without the trigger that refuses every update.
    told.conn.execute("create temp table copy (like job_ledger.claims including constraints)")
    told.conn.execute("insert into copy select * from job_ledger.claims where position = 2")
    with pytest.raises(psycopg.errors.CheckViolation):
        told.conn.execute(f"update copy set {change}")


# --- The owner's commands, logged in as the owner role ----------------------------------


@pytest.fixture
def tool(told: Desk, monkeypatch: pytest.MonkeyPatch) -> Iterator[Desk]:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with login_allowed(told.conn, OWNER) as url:
        monkeypatch.setenv(owner.URL_NAME, url)
        yield told


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_add_source_stores_an_address_once_and_at_most_five(
    tool: Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    address = "https://www.example.net/"
    code, out, err = run(capsys, "add-source", S[1], f"{address}team#people")
    assert (code, err) == (cli.EXIT_OK, "")
    assert out.splitlines()[1] == f"added {address}team (3 of at most 5 addresses)"
    assert "nothing was written" in run(capsys, "add-source", S[1], f"{address}team")[1]
    for number in (4, 5):
        assert run(capsys, "add-source", S[1], f"{address}{number}")[0] == cli.EXIT_OK
    code, _, err = run(capsys, "add-source", S[1], f"{address}6")
    assert code == cli.EXIT_USAGE and "has 5 addresses already" in err
    assert len(owner.sources_of(tool.conn, S[1])) == 5
    code, _, err = run(capsys, "add-source", S[2], address)
    assert code == cli.EXIT_OK
    warning = "warning: no packet is queued until you shortlist this posting\n"
    assert err == warning
    # Marked applied without a shortlist, and dismissed after one: "packet"
    # says that none is queued, so this command must too.
    tool.mark(S[2], "applied")
    assert run(capsys, "add-source", S[2], f"{address}applied")[2] == warning
    assert "none is queued" in run(capsys, "packet", S[2])[1]
    for status in ("shortlisted", "dismissed", "applied"):
        tool.mark(S[2], status)
        queued = status == "shortlisted"
        _, _, err = run(capsys, "add-source", S[2], f"{address}{status}-again")
        assert err == ("" if queued else warning)
    assert run(capsys, "add-source", "greenhouse:storyco:999", address)[0] == cli.EXIT_USAGE


def test_packet_prints_every_part_of_a_packet(
    tool: Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, "packet", S[1])
    assert (code, err) == (cli.EXIT_OK, "")
    cost = Decimal(scalar(tool.conn, "select cost_usd from job_ledger.prep_packets"))
    assert (
        out
        == f"""\
{S[1]}: Software Engineering Intern, Story Co

Packet 1, 2026-01-05 13:22 UTC, model claude-opus-5-5

SUPPORTED CLAIMS (1)
1. Story Co builds maps for hikers.
   "Story Co builds maps for hikers."
     source 1: https://jobs.example.com/1, fetched 2026-01-05 13:22 UTC

PARTLY SUPPORTED, CHECK BEFORE USING (1)
1. Story Co\u2019s caf\u00e9 maps cover 40 countries and grow every year.
   Second pass: The excerpt gives the count, not the growth.
   "Its caf\u00e9 maps cover 40 countries."
     source 2: {ABOUT_URL}, fetched 2026-01-05 13:22 UTC

SUGGESTIONS, NOT SOURCE-CHECKED
Drawn by the model from your profile and the posting only; check each against your resume.
- The posting asks for Python; the profile lists a Python project.

DROPPED (4)
- no citation: Story Co is a great place to work.
- its quote is not in the stored copy: Story Co covers 50 countries.
- the second pass found it not supported: Story Co has five offices. Second pass: The excerpt \
counts engineers, not offices.
- the second pass could not tell: Story Co makes money. Second pass: The excerpt is too short.

SOURCES (3)
1. fetched: Job posting at Story Co: Software Engineering Intern, \
https://jobs.example.com/1, fetched 2026-01-05 13:22 UTC
2. fetched: About us, {ABOUT_URL}, fetched 2026-01-05 13:22 UTC
3. blocked: {GONE_URL} (robots: robots.txt disallows this page)

RECEIPT
Sources: 3 attempted, 2 fetched, 1 blocked, 0 failed
Lines written by the model: 6, 1 without a citation
Quote checks: 4 passed, 1 failed
Second pass: 1 supported, 1 partly supported, 1 not supported, 1 not checkable
Claims: 1 shown, 1 flagged, 4 dropped (1 no citation, 1 quote not found, 1 not supported, \
1 not checkable)
Claude: 6 calls, ${cost.normalize():f}, claude-opus-5-5
"""
    )


def test_packet_says_what_is_queued_and_what_was_not_made(
    tool: Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    assert "no prep packet yet\nnone is queued: shortlist" in run(capsys, "packet", S[2])[1]
    tool.mark(S[2], "shortlisted")
    assert "it is queued: the next daily run makes it" in run(capsys, "packet", S[2])[1]
    tool.add_source(S[1], "https://www.example.net/team")
    assert "a new packet is queued" in run(capsys, "packet", S[1])[1]
    # Posting 1's new packet is refused; posting 2's has an unusable suggestion.
    claude = FakeClaude(
        [
            cited_reply(stop_reason="refusal"),
            cited_reply(scenario.STORY_EXTRACTION[0]),
            check_reply(),
            suggest_reply("x" * 400),
        ]
    )
    reader = FakeReader(page(), scenario.blocked_page(), page("https://www.example.net/team"))
    prep_once(tool.store, claude, reader, day=1)
    out = run(capsys, "packet", S[1])[1]
    assert "a later packet was not made (2026-01-06 13:22 UTC): the model refused" in out
    # The packet that was made is still the one shown.
    assert "Packet 1, " in out and "SUPPORTED CLAIMS (1)" in out
    out = run(capsys, "packet", S[2])[1]
    assert "queued" not in out
    assert "SUGGESTIONS, NOT SOURCE-CHECKED\nnone: the model's answer could not be read" in out


def test_a_packet_that_was_never_made_says_why(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = [scenario.intern(1, description_text="")]
    prep_once(
        desk.store,
        FakeClaude(),
        postings=empty,
        before=lambda: desk.mark(S[1], "shortlisted"),
    )
    with login_allowed(desk.conn, OWNER) as url:
        monkeypatch.setenv(owner.URL_NAME, url)
        out = run(capsys, "packet", S[1])[1]
    assert "Not made: no source could be read. To try again, unmark" in out
    assert "(no text: the posting has no description)" in out
    assert "Claude: 0 calls, $0.00" in out
