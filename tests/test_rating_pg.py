"""Ratings in a real PostgreSQL. These tests need TEST_DATABASE_URL.

The same runs go against the in-memory store (test_rating.py), so the two
cannot drift apart. Every posting and answer is invented.
"""

from __future__ import annotations

import dataclasses
import re
from datetime import timedelta
from typing import Any

import psycopg
import pytest

import scenario
from fakes import FakeClaude, MemoryStore
from job_ledger.matching.rating import RatingRow
from job_ledger.migrate import migrate
from job_ledger.owner import owner
from job_ledger.stages import STAGE_LABELS
from job_ledger.storage.store import PgStore
from scenario import intern, rate_once, rating_reply
from test_owner_pg import scalar

pytestmark = pytest.mark.postgres
S = scenario.STORY_ID


@pytest.fixture
def conn(pg_conn: Any) -> Any:
    migrate(pg_conn)
    return pg_conn


def _story(store: Any, mark: Any) -> list[Any]:
    """Six days, returning what each day was asked to rate, in order."""
    asked: list[Any] = []
    real = store.rating_requests

    def noted(versions: Any) -> Any:
        found = real(versions)
        asked.append([(each.posting_id, each.content_hash, each.posted_at) for each in found])
        return found

    store.rating_requests = noted
    postings = [
        intern(n, vendor_date=scenario.START - timedelta(days=age))
        for n, age in ((1, 40), (2, 2), (3, 10), (4, 95))
    ]
    replies = [rating_reply(5, 4), rating_reply(3, 3), rating_reply(text="no"), rating_reply(1, 2)]
    rate_once(store, FakeClaude(replies), postings=postings)
    changed = [intern(1, description_text="Rewritten."), *postings[1:]]

    def move() -> None:
        mark(S[2], "applied")
        mark(S[3], "interested")

    rate_once(store, FakeClaude([rating_reply(2, 2)]), postings=changed, day=1, before=move)
    # Another model is another rater: everything not applied to is rated again.
    haiku = {"CLAUDE_MODEL": "claude-haiku-5-5"}
    again = FakeClaude([rating_reply(4, 4)] * 3)
    rate_once(store, again, postings=changed, day=2, environ=haiku)
    # Another resume is not: only the posting that is new is rated (A139), and
    # the first resume uploaded again finds nothing to do.
    with_new = [*changed, intern(5)]
    new_resume = FakeClaude([rating_reply(3, 2)])
    environ = {**haiku, **scenario.NEW_RESUME}
    rate_once(store, new_resume, postings=with_new, day=3, environ=environ)
    rate_once(store, FakeClaude(), postings=with_new, day=4, environ=haiku)
    # The first model again: its older ratings were replaced, so they do not stand.
    back = FakeClaude([rating_reply(4, 4)] * 4)
    rate_once(store, back, postings=with_new, day=5, environ=scenario.NEW_RESUME)
    return asked


def test_both_stores_ask_for_the_same_ratings_in_the_same_order(conn: Any) -> None:
    def mark(posting_id: str, status: str) -> None:
        applied = scenario.START.date() if status == "applied" else None
        owner.record(conn, posting_id, owner.Mark(status, applied))

    memory = MemoryStore()
    in_memory = _story(memory, memory.mark)
    in_database = _story(PgStore(conn), mark)
    assert in_database == in_memory
    assert [[posting_id for posting_id, _, _ in day] for day in in_database] == [
        # A posting from three months ago is asked about too, after the newer ones.
        [S[2], S[3], S[1], S[4]],
        [S[1]],
        [S[1], S[3], S[4]],
        [S[5]],
        [],
        [S[5], S[1], S[3], S[4]],
    ]


def test_the_database_asks_for_matches_only(conn: Any) -> None:
    postings = [intern(n) for n in (1, 2, 3)]
    outcomes = ("no_match", "match", "no_match")
    summary = rate_once(
        PgStore(conn), FakeClaude([rating_reply()]), postings=postings, outcomes=outcomes
    )
    assert (summary.requests, summary.rated) == (1, 1)
    rated = conn.execute(
        "select d.outcome from job_ledger.ratings r"
        " join job_ledger.current_decisions d using (posting_id)"
    ).fetchall()
    assert rated == [("match",)]


def test_a_rating_is_stored_with_its_call_and_the_newest_is_current(conn: Any) -> None:
    store = PgStore(conn)
    rate_once(store, FakeClaude([rating_reply(5, 4)]), postings=[intern(1)])
    changed = [intern(1, description_text="Rewritten.")]
    rate_once(store, FakeClaude([rating_reply(2, 3)]), postings=changed, day=1)
    # An answer that could not be used leaves the last usable rating current.
    third = [intern(1, description_text="Rewritten again.")]
    rate_once(store, FakeClaude([rating_reply(text="no")]), postings=third, day=2)
    rows = conn.execute(
        "select r.experience, r.chance, r.not_rated_cause, c.purpose, c.cost_usd > 0,"
        " r.run_id = c.run_id from job_ledger.ratings r"
        " join job_ledger.api_calls c using (api_call_id) order by r.rating_id"
    ).fetchall()
    assert rows == [
        (5, 4, None, "rating", True, True),
        (2, 3, None, "rating", True, True),
        (None, None, "output_invalid", "rating", True, True),
    ]
    current = conn.execute(
        "select posting_id, experience, chance, chance_reason from job_ledger.current_ratings"
    ).fetchall()
    assert current == [(S[1], 2, 3, "Asks for one language the profile shows.")]


def test_a_rating_is_never_changed_or_removed(conn: Any) -> None:
    rate_once(PgStore(conn), FakeClaude([rating_reply()]), postings=[intern(1)])
    for statement in (
        "update job_ledger.ratings set chance = 5",
        "delete from job_ledger.ratings",
        "truncate job_ledger.ratings",
    ):
        with pytest.raises(psycopg.errors.RestrictViolation, match="append-only"):
            conn.execute(statement)


@pytest.mark.parametrize(
    "values",
    [
        "0, 'a', 3, 'b', null",
        "6, 'a', 3, 'b', null",
        "3, 'a', null, 'b', null",
        "3, 'a', 3, null, null",
        "3, '', 3, 'b', null",
        "3, repeat('x', 200), 3, 'b', null",
        "3, 'a', 3, E'two\\nlines', null",
        "3, 'a', 3, 'b', 'model_refused'",
        "null, null, null, null, 'made_up'",
        "null, null, null, null, null",
    ],
)
def test_a_rating_has_both_scores_and_reasons_or_a_cause(conn: Any, values: str) -> None:
    rate_once(PgStore(conn), FakeClaude([rating_reply()]), postings=[intern(1)])
    insert = (
        "insert into job_ledger.ratings (posting_id, run_id, rated_at, content_hash, rater_version,"
        " model, api_call_id, experience, experience_reason, chance, chance_reason,"
        " not_rated_cause) select posting_id, run_id, rated_at, content_hash, 'r1:other', model,"
        " api_call_id, {} from job_ledger.ratings limit 1"
    )
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(insert.format(values))
    conn.execute(insert.format("1, repeat('x', 199), 5, 'b', null"))


def test_the_stages_the_code_names_are_the_ones_the_database_takes(conn: Any) -> None:
    definition = scalar(
        conn,
        "select pg_get_constraintdef(oid) from pg_constraint"
        " where conname = 'owner_status_status_check'",
    )
    named = set(re.findall(r"'([a-z0-9_]+)'", definition))
    assert named == {*STAGE_LABELS, "shortlisted", "applied", "dismissed", "cleared"}


def test_the_row_type_has_a_column_for_each_field(conn: Any) -> None:
    columns = {
        name
        for (name,) in conn.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'job_ledger' and table_name = 'ratings'"
        ).fetchall()
    }
    fields = {each.name for each in dataclasses.fields(RatingRow)} - {"scores"}
    scores = {"experience", "experience_reason", "chance", "chance_reason"}
    assert columns == fields | scores | {"rating_id", "run_id"}
