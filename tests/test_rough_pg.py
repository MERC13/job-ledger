"""Rough scores in a real PostgreSQL. These tests need TEST_DATABASE_URL.

The same runs go against the in-memory store (test_rough.py), so the two
cannot drift apart. Every company, title and answer is invented.
"""

from __future__ import annotations

import dataclasses
import re
from datetime import timedelta
from typing import Any

import psycopg
import pytest

import scenario
from fakes import START, FakeClaude, ListJob, MemoryStore
from job_ledger.matching.rough import RoughRow, RoughScores
from job_ledger.migrate import migrate
from job_ledger.public_list.entries import MAX_TEXT, SECTIONS
from job_ledger.storage.store import PgStore
from scenario import intern, rough_item, rough_once, rough_reply, store_with_list
from test_owner_pg import scalar

pytestmark = pytest.mark.postgres
S = scenario.STORY_ID
UNUSABLE = rough_reply(text="no")


@pytest.fixture
def conn(pg_conn: Any) -> Any:
    migrate(pg_conn)
    return pg_conn


def _job(entry: str, title: str, days: float | None = 1, **changes: Any) -> ListJob:
    posted = None if days is None else START - timedelta(days=days)
    return ListJob(entry, title=title, posted_at=posted, **changes)


def _story(store: Any) -> list[Any]:
    """Seven days, returning what each day was asked to score, in order."""
    asked: list[Any] = []
    real = store.rough_requests

    def noted(versions: Any) -> Any:
        found = real(versions)
        asked.append([(each.company, each.title, each.section) for each in found])
        return found

    store.rough_requests = noted
    postings = [intern(n) for n in (1, 2, 3, 4)]
    jobs = [
        _job("a", "Old"),
        _job("b", "Data", 9, kind="data"),
        _job("c", "Hardware", 0, kind="hardware"),
        # One role three times, under two sections and with three days.
        _job("d", "Twice", 30, kind="other"),
        _job("e", "Twice", 3, kind="other"),
        _job("f", "Twice", 20, kind="quant"),
        # Without a day of its own: it counts from when it was first listed.
        _job("g", "Undated", None),
        # The same title at companies that sort differently in "C" and in a locale.
        _job("h", "Same", 5, company="alpha Co"),
        _job("i", "Same", 5, company="Zed Co"),
        # Held as postings: one the site named, two the list links to.
        _job("j", "Held", 6, posting_id=S[1]),
        _job("k", "Applied", 7, posting_id=S[2]),
        _job("l", "Named by the owner", 8),
        # Only on the site: put aside, and one the owner is interested in.
        _job("m", "Put aside", 2),
        _job("n", "Interesting", 4),
    ]

    def before() -> None:
        store.mark(S[2], "applied")
        store.track("l", "interested", S[3])
        store.track("m", "dismissed")
        store.track("n", "interested")

    every = [rough_reply(*range(1, 11)), UNUSABLE]
    rough_once(store, FakeClaude(every), jobs, postings=postings, before=before)
    # Day 1: one job left the list, one is new, and posting 3 has closed. The one
    # without a score is not asked for again.
    jobs = [*jobs[1:], _job("o", "New", 0)]
    postings = [postings[0], postings[1], postings[3]]
    rough_once(store, FakeClaude([rough_reply(1)]), jobs, postings=postings, day=1)
    # Day 2, the list cannot be read and there is another resume: nothing to do.
    new = scenario.NEW_RESUME
    rough_once(store, FakeClaude(), None, postings=postings, day=2, environ=new)
    # Day 3, another model: everything again, but for posting 1, judged by now.
    haiku = {"CLAUDE_MODEL": "claude-haiku-5-5"}
    judged = ("match",) * 3
    again = FakeClaude([rough_reply(*range(1, 10))])
    rough_once(store, again, None, postings=postings, day=3, environ=haiku, outcomes=judged)
    rough_once(store, FakeClaude(), None, postings=postings, day=4, environ={**haiku, **new})
    # Day 5, the first model: its older scores were replaced, so they do not stand.
    back = FakeClaude([rough_reply(1, 3), rough_reply(*range(1, 8))])
    rough_once(store, back, None, postings=postings, day=5, environ=new)
    # Day 6: the list names one job only, which has its score.
    rough_once(store, FakeClaude(), jobs[:1], postings=postings, day=6)
    return asked


def test_both_stores_ask_for_the_same_scores_in_the_same_order(conn: Any) -> None:
    memory = MemoryStore()
    in_memory = _story(memory)
    in_database = _story(store_with_list(conn))
    assert in_database == in_memory
    listed = "Listed Co"
    whole = [
        (listed, "Undated", "software"),
        (listed, "Old", "software"),
        (listed, "Twice", "quant"),
        (listed, "Interesting", "software"),
        ("Zed Co", "Same", "software"),
        ("alpha Co", "Same", "software"),
        (listed, "Held", "software"),
        (listed, "Named by the owner", "software"),
        (listed, "Data", "data"),
        (listed, "Hardware", "hardware"),
    ]
    left = {(listed, title) for title in ("Old", "Held", "Named by the owner")}
    later = [(listed, "Undated", "software"), (listed, "New", "software")]
    later += [each for each in whole[1:] if each[:2] not in left]
    assert in_database == [whole, [later[1]], [], later, [], later, []]
    # What was stored is the same too, and in the same order.
    columns = ", ".join(each.name for each in dataclasses.fields(RoughRow) if each.name != "scores")
    rows = conn.execute(
        f"select run_id, {columns}, fits, experience, chance, reason"
        " from job_ledger.rough_ratings order by rough_rating_id"
    ).fetchall()
    assert rows == [
        (
            run_id,
            *(
                getattr(row, each.name)
                for each in dataclasses.fields(RoughRow)
                if each.name != "scores"
            ),
            *(dataclasses.astuple(row.scores) if row.scores else (None,) * 4),
        )
        for run_id, row in memory.roughs
    ]


def test_a_score_is_stored_with_its_call_and_the_newest_usable_is_current(conn: Any) -> None:
    store = store_with_list(conn)
    jobs = [_job("a", "First"), _job("b", "Second", 2)]
    haiku = {"CLAUDE_MODEL": "claude-haiku-5-5"}
    rough_once(store, FakeClaude([rough_reply(1, rough_item(2, False, 1, 2))]), jobs)
    first, second = rough_reply(rough_item(1, True, 5, 5)), UNUSABLE
    rough_once(store, FakeClaude([first, second]), None, day=1, environ=haiku)
    rows = conn.execute(
        "select r.title, r.fits, r.experience, r.chance, r.not_rated_cause, r.model, c.purpose,"
        " c.cost_usd > 0, r.run_id = c.run_id from job_ledger.rough_ratings r"
        " join job_ledger.api_calls c using (api_call_id) order by r.rough_rating_id"
    ).fetchall()
    ending = ("rough_rating", True, True)
    assert rows == [
        ("First", True, 4, 3, None, "claude-opus-5-5", *ending),
        ("Second", False, 1, 2, None, "claude-opus-5-5", *ending),
        ("First", True, 5, 5, None, "claude-haiku-5-5", *ending),
        ("Second", None, None, None, "output_invalid", "claude-haiku-5-5", *ending),
    ]
    # An answer that could not be used leaves the last usable score current.
    current = conn.execute(
        "select title, fits, experience, chance, reason from job_ledger.current_rough_ratings"
        " order by title"
    ).fetchall()
    reason = "An invented reason: the title names the work."
    assert current == [("First", True, 5, 5, reason), ("Second", False, 1, 2, reason)]


def test_the_longest_texts_of_the_list_can_be_scored(conn: Any) -> None:
    # A title of the list's greatest length in the widest characters is more than
    # an index row holds, so the table has none on it.
    wide = "".join(chr(0x1F300 + n) for n in range(MAX_TEXT))
    store = store_with_list(conn)
    jobs = [ListJob("a", company=wide, title=wide)]
    assert rough_once(store, FakeClaude([rough_reply(1)]), jobs).scored == 1
    assert rough_once(store, FakeClaude(), jobs, day=1).requests == 0


def test_a_match_is_asked_for_only_once_its_board_is_no_longer_read(conn: Any) -> None:
    jobs = [_job("a", "Match", posting_id=S[1]), _job("b", "No match", posting_id=S[2])]
    judged = ("match", "no_match")
    memory = MemoryStore()
    for store in (store_with_list(conn), memory):
        rough_once(store, FakeClaude(), jobs, postings=[intern(1), intern(2)], outcomes=judged)
        assert store.rough_requests([]) == []
    conn.execute("update job_ledger.boards set listed = false, unlisted_at = now()")
    for row in memory.boards.values():
        row["listed"] = False
    for store in (store_with_list(conn), memory):
        assert [each.title for each in store.rough_requests([])] == ["Match"]


def test_the_scores_of_one_answer_are_stored_together_or_not_at_all(conn: Any) -> None:
    store = store_with_list(conn)
    rough_once(store, FakeClaude([rough_reply(1)]), [_job("a", "First")])
    scores = RoughScores(True, 3, 3, "Invented.")
    good = RoughRow("Listed Co", "Second", "g1:x", "claude-opus-5-5", START, 1, scores)
    bad = dataclasses.replace(good, scores=dataclasses.replace(scores, reason="two\nlines"))
    with pytest.raises(psycopg.errors.CheckViolation):
        store.record_roughs(1, [good, bad])
    assert scalar(conn, "select count(*) from job_ledger.rough_ratings") == 1
    store.record_roughs(1, [])
    store.record_roughs(1, [good])
    assert scalar(conn, "select count(*) from job_ledger.rough_ratings") == 2


def test_a_score_is_never_changed_or_removed(conn: Any) -> None:
    rough_once(store_with_list(conn), FakeClaude([rough_reply(1)]), [_job("a", "First")])
    for statement in (
        "update job_ledger.rough_ratings set chance = 5",
        "delete from job_ledger.rough_ratings",
        "truncate job_ledger.rough_ratings",
    ):
        with pytest.raises(psycopg.errors.RestrictViolation, match="append-only"):
            conn.execute(statement)


@pytest.mark.parametrize(
    "values",
    [
        "true, 0, 3, 'a', null",
        "true, 6, 3, 'a', null",
        "true, 3, 0, 'a', null",
        "true, 3, 6, 'a', null",
        "null, 3, 3, 'a', null",
        "true, null, 3, 'a', null",
        "true, 3, null, 'a', null",
        "true, 3, 3, null, null",
        "true, 3, 3, '', null",
        "true, 3, 3, repeat('x', 200), null",
        "true, 3, 3, E'two\\nlines', null",
        "true, 3, 3, 'a', 'model_refused'",
        "null, null, null, null, 'made_up'",
        "null, null, null, null, null",
    ],
)
def test_a_row_has_every_score_and_a_reason_or_a_cause(conn: Any, values: str) -> None:
    rough_once(store_with_list(conn), FakeClaude([rough_reply(1)]), [_job("a", "First")])
    insert = (
        "insert into job_ledger.rough_ratings (run_id, rated_at, company_name, title,"
        " rater_version, model, api_call_id, fits, experience, chance, reason, not_rated_cause)"
        " select run_id, rated_at, company_name, title, 'g1:other', model, api_call_id, {}"
        " from job_ledger.rough_ratings limit 1"
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(insert.format(values))
    conn.execute(insert.format("false, 1, 5, repeat('x', 199), null"))
    conn.execute(insert.format("null, null, null, null, 'output_cut_off'"))


def test_the_sections_the_code_names_are_the_ones_the_database_takes(conn: Any) -> None:
    definition = scalar(
        conn,
        "select pg_get_constraintdef(oid) from pg_constraint"
        " where conname = 'listed_jobs_kind_check'",
    )
    assert set(re.findall(r"'([a-z]+)'", definition)) == set(SECTIONS)


def test_the_row_type_has_a_column_for_each_field(conn: Any) -> None:
    columns = {
        name
        for (name,) in conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'job_ledger' and table_name = 'rough_ratings'"
        ).fetchall()
    }
    fields = {each.name for each in dataclasses.fields(RoughRow)} - {"scores"}
    scores = {each.name for each in dataclasses.fields(RoughScores)}
    assert columns == fields | scores | {"rough_rating_id", "run_id"}


def test_the_list_the_daily_run_stores_is_the_one_that_is_scored(conn: Any) -> None:
    # Through the list's own step: ten entries of one role, eight of them held.
    scenario.miss_story(conn)
    summary = scenario.rough_story(conn)
    assert (summary.requests, summary.scored, summary.fits) == (1, 1, 1)
    held, found = conn.execute(
        "select count(e.posting_id), count(*) from job_ledger.listed_jobs j"
        " left join job_ledger.second_source_entries e on e.entry_id = j.entry_id"
        " join job_ledger.current_rough_ratings r"
        " on r.company_name = j.company_name and r.title = j.title"
    ).fetchone()
    assert (held, found) == (8, 10)
    assert PgStore(conn).rough_requests([]) != []
