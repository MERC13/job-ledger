"""Removing old posting text (SPEC.md A32) against a real PostgreSQL server: the
same stories as test_retention.py, the trigger of migration 0005 and the command.

These tests need TEST_DATABASE_URL and are skipped without it.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from fakes import FakeSource, MemoryStore
from job_ledger import cli
from job_ledger.database import connect
from job_ledger.maintenance import retention
from job_ledger.maintenance.retention import TEXT_KEPT_FOR, prune_text
from job_ledger.migrate import load_migrations, migrate
from job_ledger.storage.connection import RunInProgress
from job_ledger.storage.decisions import RemovedTextError
from job_ledger.storage.store import PgStore
from retention_story import (
    GONE,
    KEEP,
    cap_story,
    day,
    hold_story,
    job,
    memory_state,
    posting_id,
    read,
    story,
    unsupported_story,
)

pytestmark = pytest.mark.postgres

K1, K2, K3 = (posting_id(KEEP, name) for name in ("k1", "k2", "k3"))
G1 = posting_id(GONE, "g1")


def scalar(conn: Any, query: str, *params: Any) -> Any:
    row = conn.execute(query, params).fetchone()
    return row[0]


def pg_state(conn: Any) -> dict[str, Any]:
    """The rows the stories look at, read from PostgreSQL as memory_state reads them."""
    postings = conn.execute(
        "select posting_id, status, description_text, text_cleared_at "
        "from job_ledger.postings order by posting_id"
    ).fetchall()
    boards = conn.execute(
        "select token, listed, unlisted_at, etag is not null from job_ledger.boards order by token"
    ).fetchall()
    events: dict[str, list[str]] = {row[0]: [] for row in postings}
    for key, event_type in conn.execute(
        "select posting_id, event_type from job_ledger.posting_events order by event_id"
    ):
        events[key].append(event_type)
    return {
        "postings": {key: (status, text, cleared) for key, status, text, cleared in postings},
        "boards": {token: (listed, since, etag) for token, listed, since, etag in boards},
        "events": events,
        "decisions": scalar(conn, "select count(*) from job_ledger.decisions"),
    }


def hold_in_pg(conn: Any) -> Any:
    def hold(key: str) -> None:
        conn.execute(
            "create or replace view job_ledger.text_holds with (security_invoker = true) as "
            f"select '{key}'::text as posting_id"
        )

    return hold


# --- Both stores alike --------------------------------------------------------


def test_both_stores_remove_text_alike(pg_conn: Any) -> None:
    migrate(pg_conn)
    memory = MemoryStore()
    pg_seen = story(PgStore(pg_conn), lambda: pg_state(pg_conn))
    memory_seen = story(memory, lambda: memory_state(memory))
    assert pg_seen.keys() == memory_seen.keys()
    for key in pg_seen:
        assert pg_seen[key] == memory_seen[key], key
    # The story did what it says: two removals at 90 days, two the day after.
    assert pg_seen["90 days"]["removed"] == 2
    assert pg_seen["day 92"]["removed"] == 2


def test_both_stores_cap_a_run_alike(pg_conn: Any) -> None:
    migrate(pg_conn)
    memory = MemoryStore()
    pg_days = cap_story(PgStore(pg_conn), lambda: pg_state(pg_conn))
    assert pg_days == cap_story(memory, lambda: memory_state(memory))
    # Zed before alpha, as "C" sorts them.
    assert pg_days[1] == sorted([posting_id(KEEP, "1"), posting_id(KEEP, "Zed")])


def test_both_stores_keep_held_text_alike(pg_conn: Any) -> None:
    migrate(pg_conn)
    memory = MemoryStore()
    pg_result = hold_story(PgStore(pg_conn), lambda: pg_state(pg_conn), hold_in_pg(pg_conn))
    assert pg_result == hold_story(memory, lambda: memory_state(memory), memory.text_holds.add)
    # The held k1 closed a day before the free k2, and only k2 sets the next date.
    assert pg_result[0]["next_eligible_at"] == day(2) + TEXT_KEPT_FOR
    assert pg_result[2] == [K2]


def test_both_stores_put_a_board_back_alike_on_a_system_not_read(pg_conn: Any) -> None:
    migrate(pg_conn)
    memory = MemoryStore()
    pg_seen = unsupported_story(PgStore(pg_conn), lambda: pg_state(pg_conn))
    memory_seen = unsupported_story(memory, lambda: memory_state(memory))
    assert pg_seen.keys() == memory_seen.keys()
    for key in pg_seen:
        assert pg_seen[key] == memory_seen[key], key
    # Gone Co, with its open g1, stays unlisted; Drop Co, with none open, is listed again.
    assert pg_seen["day 30"]["boards"]["goneco"] == (False, day(1), False)
    assert pg_seen["day 30"]["boards"]["dropco"] == (True, None, False)
    assert pg_seen["day 91"]["removed"] == 2
    assert pg_seen["candidates on day 92"] == [K1]


# --- The trigger: the database refuses what A32 forbids ------------------------


def _closed_on_day_1(conn: Any) -> PgStore:
    """k1 and k2 close on day 1; k3 stays open on Keep Co, which stays listed.
    g1 is open on Gone Co, which leaves the list on day 1."""
    migrate(conn)
    store = PgStore(conn)
    source = FakeSource(
        boards={
            "keepco": [job(KEEP, "k1"), job(KEEP, "k2"), job(KEEP, "k3")],
            "goneco": [job(GONE, "g1")],
        },
        etags={"keepco": '"k-1"', "goneco": '"g-1"'},
    )
    read(store, 0, [KEEP, GONE], source)
    # A new ETag, or the read would be answered "not changed".
    source.boards["keepco"] = [job(KEEP, "k3")]
    source.etags["keepco"] = '"k-2"'
    read(store, 1, [KEEP], source)
    assert scalar(conn, "select unlisted_at from job_ledger.boards where token = 'goneco'") == day(
        1
    )
    return store


def clear(conn: Any, key: str, at: Any, **changes: Any) -> None:
    sets = "".join(f", {column} = %({column})s" for column in changes)
    conn.execute(
        f"update job_ledger.postings set description_text = '', text_cleared_at = %(at)s{sets} "
        "where posting_id = %(key)s",
        {"at": at, "key": key, **changes},
    )


def refused(conn: Any, message: str, key: str, at: Any, **changes: Any) -> None:
    with pytest.raises(psycopg.errors.CheckViolation, match=message):
        clear(conn, key, at, **changes)
    assert (
        scalar(conn, "select text_cleared_at from job_ledger.postings where posting_id = %s", key)
        is None
    )


def test_the_trigger_allows_a_closed_posting_at_90_days_and_not_before(pg_conn: Any) -> None:
    _closed_on_day_1(pg_conn)
    # Day 1 to day 91 spans the change to summer time here: in this zone 90
    # days by the wall clock are 89 days and 23 hours. The trigger counts in UTC.
    pg_conn.execute("set timezone = 'America/New_York'")
    almost = day(1) + timedelta(days=89, hours=23, minutes=59, seconds=59)
    refused(pg_conn, "closed less than 90 days ago", K1, almost)
    clear(pg_conn, K1, day(91))
    assert (
        scalar(
            pg_conn, "select description_text from job_ledger.postings where posting_id = %s", K1
        )
        == ""
    )


def test_the_trigger_allows_an_open_posting_90_days_after_its_board_left(pg_conn: Any) -> None:
    _closed_on_day_1(pg_conn)
    refused(pg_conn, "board listed less than 90 days ago", G1, day(91) - timedelta(seconds=1))
    clear(pg_conn, G1, day(91))


def test_the_trigger_refuses_an_open_posting_on_a_listed_board_at_any_age(pg_conn: Any) -> None:
    _closed_on_day_1(pg_conn)
    refused(pg_conn, "board listed less than 90 days ago", K3, day(300))


def test_the_trigger_refuses_a_removal_dated_in_the_future(pg_conn: Any) -> None:
    _closed_on_day_1(pg_conn)
    future = scalar(pg_conn, "select now() + interval '1 hour'")
    refused(pg_conn, "text_cleared_at is in the future", K1, future)


def test_the_trigger_judges_the_row_as_it_was_not_as_the_removal_would_leave_it(
    pg_conn: Any,
) -> None:
    _closed_on_day_1(pg_conn)
    gone = scalar(pg_conn, "select board_id from job_ledger.boards where token = 'goneco'")
    # k1 closed on day 1, so on day 10 its text is kept, even when the same
    # update dates the close 100 days earlier.
    refused(pg_conn, "removing text must change nothing else", K1, day(10), closed_at=day(-100))
    # k3 is open on Keep Co, which is listed, so its text is kept, even when the
    # same update moves it to Gone Co, which left the list 90 days earlier.
    refused(pg_conn, "removing text must change nothing else", K3, day(91), board_id=gone)
    refused(
        pg_conn,
        "removing text must change nothing else",
        K1,
        day(91),
        status="open",
        closed_at=None,
    )


# A change to each other column of postings, as SQL on the row ``p``. A column
# added later must be added here: the test after this one fails until it is.
_CHANGED = {
    "posting_id": "p.posting_id || '-moved'",
    "board_id": "(select b.board_id from job_ledger.boards b where b.token = 'goneco')",
    "external_id": "p.external_id || '-moved'",
    "group_key": "coalesce(p.group_key, '') || '-other'",
    "title": "p.title || ' (edited)'",
    "url": "coalesce(p.url, '') || '?other'",
    "apply_url": "coalesce(p.apply_url, '') || '?other'",
    "location": "coalesce(p.location, '') || ' and elsewhere'",
    "locations": "p.locations || '[\"Elsewhere\"]'::jsonb",
    "country": "coalesce(p.country, '') || 'X'",
    "workplace_type": "case when p.workplace_type = 'remote' then 'onsite' else 'remote' end",
    "employment_type": "coalesce(p.employment_type, '') || ' (edited)'",
    "department": "coalesce(p.department, '') || ' (edited)'",
    "team": "coalesce(p.team, '') || ' (edited)'",
    "compensation": "coalesce(p.compensation, '') || ' (edited)'",
    "is_listed": "not p.is_listed",
    "vendor_date": "coalesce(p.vendor_date, p.first_seen_at) - interval '1 day'",
    "content_hash": "p.content_hash || '0'",
    "meta_hash": "p.meta_hash || '0'",
    "status": "case when p.status = 'open' then 'closed' else 'open' end",
    "first_seen_at": "p.first_seen_at - interval '1 day'",
    "last_seen_at": "p.last_seen_at + interval '1 second'",
    "closed_at": "p.closed_at - interval '100 days'",
    "first_seen_run_id": (
        "(select min(r.run_id) from job_ledger.runs r where r.run_id <> p.first_seen_run_id)"
    ),
    "last_seen_run_id": (
        "(select min(r.run_id) from job_ledger.runs r where r.run_id <> p.last_seen_run_id)"
    ),
}


def test_every_other_column_of_postings_has_a_change_to_try(pg_conn: Any) -> None:
    migrate(pg_conn)
    columns = {
        row[0]
        for row in pg_conn.execute(
            "select column_name from information_schema.columns "
            "where table_schema = 'job_ledger' and table_name = 'postings'"
        )
    }
    assert columns - {"description_text", "text_cleared_at"} == set(_CHANGED)


@pytest.mark.parametrize("column", sorted(_CHANGED))
def test_the_trigger_refuses_a_removal_that_changes_any_other_column(
    pg_conn: Any, column: str
) -> None:
    _closed_on_day_1(pg_conn)
    change = _CHANGED[column]
    # The change is a real one: it gives the column another value.
    assert scalar(
        pg_conn,
        f"select ({change}) is distinct from p.{column} "
        "from job_ledger.postings p where p.posting_id = %s",
        K1,
    )
    # At 90 days k1 may lose its text, but only its text.
    with pytest.raises(psycopg.errors.CheckViolation, match="removing text must change nothing"):
        pg_conn.execute(
            "update job_ledger.postings p set description_text = '', text_cleared_at = %s, "
            f"{column} = {change} where p.posting_id = %s",
            (day(91), K1),
        )
    assert (
        scalar(pg_conn, "select text_cleared_at from job_ledger.postings where posting_id = %s", K1)
        is None
    )


def test_the_trigger_refuses_a_held_posting(pg_conn: Any) -> None:
    _closed_on_day_1(pg_conn)
    hold_in_pg(pg_conn)(K1)
    refused(pg_conn, "a hold keeps this posting's text", K1, day(91))
    clear(pg_conn, K2, day(91))


def test_text_can_be_brought_back_and_a_removed_posting_changed(pg_conn: Any) -> None:
    # Only the moment text is removed is checked: not a later change to a
    # row whose text is already gone, nor bringing the text back.
    _closed_on_day_1(pg_conn)
    clear(pg_conn, G1, day(91))
    clear(pg_conn, K1, day(91))
    pg_conn.execute(
        "update job_ledger.postings set last_seen_at = %s where posting_id = %s", (day(92), G1)
    )
    pg_conn.execute(
        "update job_ledger.postings set title = 'A later title' where posting_id = %s", (K1,)
    )
    # Brought back with new content, as a changed posting is.
    pg_conn.execute(
        "update job_ledger.postings set description_text = 'Back.', text_cleared_at = null, "
        "content_hash = %s where posting_id = %s",
        ("1:" + "c" * 64, G1),
    )
    assert (
        scalar(
            pg_conn, "select count(*) from job_ledger.postings where text_cleared_at is not null"
        )
        == 1
    )


def test_a_removed_text_must_be_empty(pg_conn: Any) -> None:
    _closed_on_day_1(pg_conn)
    with pytest.raises(psycopg.errors.CheckViolation, match="postings_text_cleared_check"):
        pg_conn.execute(
            "update job_ledger.postings set text_cleared_at = %s where posting_id = %s",
            (day(91), K1),
        )


@pytest.mark.parametrize(
    "update",
    [
        "update job_ledger.boards set unlisted_at = null where token = 'goneco'",
        "update job_ledger.boards set listed = true where token = 'goneco'",
        "update job_ledger.boards set unlisted_at = now() where token = 'keepco'",
        "update job_ledger.boards set listed = false where token = 'keepco'",
    ],
)
def test_a_board_is_unlisted_exactly_when_it_has_an_unlisted_date(
    pg_conn: Any, update: str
) -> None:
    _closed_on_day_1(pg_conn)
    with pytest.raises(psycopg.errors.CheckViolation, match="boards_unlisted_check"):
        pg_conn.execute(update)


def test_the_code_and_the_trigger_agree_on_90_days(
    pg_conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _closed_on_day_1(pg_conn)
    assert timedelta(days=90) == TEXT_KEPT_FOR
    # A shorter window in the code is refused by the database, and nothing changes.
    monkeypatch.setattr(retention, "TEXT_KEPT_FOR", timedelta(days=89))
    with pytest.raises(psycopg.errors.CheckViolation):
        prune_text(store, now=day(91) - timedelta(hours=1))
    assert (
        scalar(
            pg_conn, "select count(*) from job_ledger.postings where text_cleared_at is not null"
        )
        == 0
    )
    assert scalar(pg_conn, "select count(*) from pg_locks where locktype = 'advisory'") == 0
    monkeypatch.setattr(retention, "TEXT_KEPT_FOR", timedelta(days=90))
    assert prune_text(store, now=day(91) - timedelta(hours=1)).removed.postings == 0
    assert prune_text(store, now=day(91)).removed.postings == 3


# --- Guards in the store ------------------------------------------------------


def _emptied_and_relisted(conn: Any) -> PgStore:
    """g1's text is removed, then Gone Co counts as listed without a read: a fault."""
    store = _closed_on_day_1(conn)
    assert prune_text(store, now=day(91)).removed.postings == 3
    conn.execute(
        "update job_ledger.boards set listed = true, unlisted_at = null, etag = %s, "
        "etag_version = %s where token = 'goneco'",
        ('"g-2"', 1),
    )
    return store


def test_an_emptied_description_never_reaches_a_decision(pg_conn: Any) -> None:
    store = _emptied_and_relisted(pg_conn)
    run_id = scalar(pg_conn, "select max(run_id) from job_ledger.runs")
    with pytest.raises(RemovedTextError, match="has had its description removed"):
        list(store.decision_candidates(run_id, "any-version"))


def test_a_board_with_an_emptied_open_posting_is_never_sent_its_etag(pg_conn: Any) -> None:
    store = _emptied_and_relisted(pg_conn)
    assert store.ensure_board(GONE, "boards.test").validator is None
    kept = store.ensure_board(KEEP, "boards.test").validator
    assert kept is not None
    assert kept.etag == '"k-2"'


def test_removing_open_text_forgets_the_boards_etag(pg_conn: Any) -> None:
    store = _closed_on_day_1(pg_conn)
    removed = prune_text(store, now=day(91)).removed
    assert (removed.postings, removed.boards_etag_cleared) == (3, 1)
    etags = dict(pg_conn.execute("select token, etag from job_ledger.boards").fetchall())
    # Keep Co's emptied postings are closed, so its ETag stays.
    assert etags == {"goneco": None, "keepco": '"k-2"'}
    assert scalar(
        pg_conn,
        "select etag_items is null and etag_version is null from job_ledger.boards "
        "where token = 'goneco'",
    )


def test_a_batch_whose_etags_cannot_be_forgotten_removes_nothing(pg_conn: Any) -> None:
    # Removing a batch and forgetting its boards' ETags is one transaction: an
    # emptied open posting never stays on a board that keeps its ETag.
    store = _closed_on_day_1(pg_conn)
    pg_conn.execute(
        "create function job_ledger.fail_board_update() returns trigger language plpgsql as "
        "$$ begin raise exception 'the board update failed'; end $$"
    )
    pg_conn.execute(
        "create trigger boards_fail before update on job_ledger.boards "
        "for each row execute function job_ledger.fail_board_update()"
    )
    with pytest.raises(psycopg.errors.RaiseException, match="the board update failed"):
        prune_text(store, now=day(91))
    assert (
        scalar(
            pg_conn, "select count(*) from job_ledger.postings where text_cleared_at is not null"
        )
        == 0
    )
    assert (
        scalar(pg_conn, "select count(*) from job_ledger.postings where description_text = ''") == 0
    )
    assert scalar(pg_conn, "select etag from job_ledger.boards where token = 'goneco'") == '"g-1"'
    assert scalar(pg_conn, "select count(*) from pg_locks where locktype = 'advisory'") == 0
    pg_conn.execute("drop trigger boards_fail on job_ledger.boards")
    assert prune_text(store, now=day(91)).removed.postings == 3


def test_a_run_holding_the_lock_stops_the_removal(pg_conn: Any) -> None:
    store = _closed_on_day_1(pg_conn)
    url = os.environ["TEST_DATABASE_URL"]
    with connect(url) as other:
        PgStore(other).take_run_lock()
        with pytest.raises(RunInProgress):
            prune_text(store, now=day(91))
    assert (
        scalar(
            pg_conn, "select count(*) from job_ledger.postings where text_cleared_at is not null"
        )
        == 0
    )


# --- VACUUM and sizes ---------------------------------------------------------


def test_vacuum_runs_outside_a_transaction_and_resets_the_timeout(pg_conn: Any) -> None:
    store = _closed_on_day_1(pg_conn)
    before = scalar(pg_conn, "show statement_timeout")
    summary = prune_text(store, now=day(91))
    assert summary.vacuumed
    assert scalar(pg_conn, "show statement_timeout") == before
    pg_conn.execute("select pg_stat_clear_snapshot()")
    assert scalar(
        pg_conn,
        "select last_vacuum is not null and last_analyze is not null "
        "from pg_stat_user_tables where schemaname = 'job_ledger' and relname = 'postings'",
    )


def test_the_sizes_are_supabases_measure(pg_conn: Any) -> None:
    store = _closed_on_day_1(pg_conn)
    everything = "select sum(pg_database_size(datname)) from pg_database"
    # The server's own housekeeping can change a size between two readings, so
    # compare within a moment in which nothing moved.
    for _ in range(100):
        before, sizes, after = (
            scalar(pg_conn, everything),
            store.storage_sizes(),
            scalar(pg_conn, everything),
        )
        if before == after:
            break
    assert sizes.database_bytes == before == after
    assert sizes.database_bytes > scalar(pg_conn, "select pg_database_size(current_database())")
    assert 0 < sizes.postings_toast_bytes < sizes.postings_bytes


# --- The migration ------------------------------------------------------------


def test_a_board_already_unlisted_counts_from_the_migration(pg_conn: Any) -> None:
    before = load_migrations()[:4]
    migrate(pg_conn, before)
    company = scalar(
        pg_conn, "insert into job_ledger.companies (name) values ('A Co') returning company_id"
    )
    pg_conn.execute(
        "insert into job_ledger.boards (ats, region, token, token_key, api_host, company_name, "
        "company_id, listed) values "
        "('greenhouse', 'global', 'a', 'a', 'boards.test', 'A Co', %(id)s, true), "
        "('greenhouse', 'global', 'b', 'b', 'boards.test', 'A Co', %(id)s, false)",
        {"id": company},
    )
    started = scalar(pg_conn, "select now()")
    migrate(pg_conn)
    rows = pg_conn.execute(
        "select token, listed, unlisted_at >= %s from job_ledger.boards order by token",
        (started,),
    ).fetchall()
    assert rows == [("a", True, None), ("b", False, True)]


def test_the_holds_view_is_empty_and_has_its_column(pg_conn: Any) -> None:
    migrate(pg_conn)
    assert scalar(pg_conn, "select count(*) from job_ledger.text_holds") == 0
    assert (
        scalar(
            pg_conn,
            "select string_agg(column_name || ' ' || data_type, ', ') "
            "from information_schema.columns where table_schema = 'job_ledger' "
            "and table_name = 'text_holds'",
        )
        == "posting_id text"
    )


# --- The command against PostgreSQL -------------------------------------------


def test_prune_text_against_postgresql(
    pg_conn: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    # A database behind the code is refused.
    assert cli.main(["prune-text"]) == cli.EXIT_DATABASE
    assert f"{len(load_migrations())} migration(s) behind the code" in capsys.readouterr().err
    _closed_on_day_1(pg_conn)
    report_path = tmp_path / "report.json"
    assert cli.main(["prune-text", "--dry-run", "--report-json", str(report_path)]) == 0
    dry = json.loads(report_path.read_text(encoding="utf-8"))
    assert (dry["eligible"], dry["would_remove"], dry["removed"]) == (3, 3, 0)
    assert (
        scalar(
            pg_conn, "select count(*) from job_ledger.postings where text_cleared_at is not null"
        )
        == 0
    )
    # The database's clock, today, is long past day 91.
    assert cli.main(["prune-text", "--report-json", str(report_path)]) == 0
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert (data["removed"], data["removed_in_all"], data["vacuumed"]) == (3, 3, True)
    assert data["sizes"]["database_bytes"] > 0
    assert data["sizes"]["status"] == "ok"
    assert (
        scalar(pg_conn, "select count(*) from job_ledger.postings where description_text = ''") == 3
    )
    assert cli.main(["prune-text"]) == 0
    assert "Removed: 0 (0.0 MB stored)" in capsys.readouterr().out
