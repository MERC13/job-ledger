"""The boards the public list reveals: what is stored, and how a run reads them (SPEC.md, A5)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from fakes import START, CountingClient, FakeSource, MemoryStore, board, posting
from job_ledger.boards.company_list import listed_keys
from job_ledger.discovery.discovery import run_discovery
from job_ledger.discovery.results import RunReport
from job_ledger.discovery.state import Sweep
from job_ledger.errors import ConfigError
from job_ledger.matching.preferences import parse_preferences
from job_ledger.models import BoardConfig, ErrorKind, FetchError, Outcome, Posting
from job_ledger.public_list.revealed import _spread, store_rule
from job_ledger.report import report
from scenario import STORY_PREFERENCES, story_settings

OWN = board("greenhouse", "ownco", company="Own Co", index=1)
FOUND = BoardConfig("Found Co", "greenhouse", "foundco", index=1, stored_by="rules-1")


def intern(of: BoardConfig, external_id: str, **changes: Any) -> Posting:
    values = {"title": "Data Intern", "location": "Harbor City, CA"}
    values["locations"] = ("Harbor City, CA",)
    return posting(of, external_id, **{**values, **changes})


def is_intern(item: Posting) -> bool:
    return "Intern" in item.title


def run(
    store: MemoryStore | None,
    source: FakeSource,
    *,
    day: int = 0,
    own: tuple[BoardConfig, ...] = (OWN,),
    found: tuple[BoardConfig, ...] | None = (FOUND,),
    wanted: Callable[[Posting], bool] = is_intern,
    **more: Any,
) -> RunReport:
    return run_discovery(
        own,
        client=CountingClient(),
        store=store,
        now=lambda: START + timedelta(days=day),
        triggered_by="test",
        code_version="test",
        request_cap=30,
        adapters={"greenhouse": source.adapter()},
        sweep=Sweep(found, wanted) if found is not None else None,
        **more,
    )


def two_boards() -> FakeSource:
    return FakeSource(
        boards={
            "ownco": [posting(OWN, "1"), intern(OWN, "2")],
            "foundco": [intern(FOUND, "1"), posting(FOUND, "2"), posting(FOUND, "3")],
        }
    )


# --- which postings are stored ----------------------------------------------------


def test_a_posting_that_matching_or_the_miss_rate_would_count_is_stored() -> None:
    wanted = store_rule(story_settings().preferences).wanted
    assert wanted(intern(FOUND, "1"))
    # Matching reads the description too, so a student role named only there passes.
    text = "This is an internship for students. Build the example service."
    assert wanted(intern(FOUND, "2", title="Data Analyst", description_text=text))
    assert not wanted(intern(FOUND, "3", title="Data Analyst", description_text="Build it."))
    # Another country fails both ways of reading.
    abroad = {"location": "Paris, France", "locations": ("Paris, France",)}
    assert not wanted(intern(FOUND, "4", **abroad))


def test_the_rule_changes_with_the_preferences_and_the_word_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefs = story_settings().preferences
    first = store_rule(prefs).fingerprint
    assert store_rule(prefs).fingerprint == first
    wider = STORY_PREFERENCES.replace("[roles]", '[roles]\ntitle_words = ["analyst"]')
    assert wider != STORY_PREFERENCES
    assert store_rule(parse_preferences(wider)).fingerprint != first
    monkeypatch.setattr("job_ledger.public_list.revealed.rules_hash", lambda: "other word lists")
    assert store_rule(prefs).fingerprint != first


# --- a run ------------------------------------------------------------------------


def test_only_the_wanted_postings_of_a_revealed_board_are_stored() -> None:
    store = MemoryStore()
    result = run(store, two_boards())
    assert set(store.postings) == {
        "greenhouse:ownco:1",
        "greenhouse:ownco:2",
        "greenhouse:foundco:1",
    }
    assert result.revealed is not None
    (record,) = result.revealed.records
    assert (record.postings_seen, record.postings_not_stored) == (1, 2)
    (own,) = result.records
    assert (own.postings_seen, own.postings_not_stored) == (2, None)


def test_the_owners_boards_are_read_first_and_counted_alone() -> None:
    order: list[str] = []
    result = run(MemoryStore(), two_boards(), on_record=lambda item: order.append(item.board.ref))
    assert order == ["greenhouse #1", "greenhouse revealed #1"]
    assert (result.boards_listed, result.boards_checked, result.total("postings_seen")) == (1, 1, 2)
    assert result.company_coverage() == {"Own Co": "covered"}
    assert result.revealed is not None and result.revealed.boards_checked == 1
    assert result.status == "complete"


def test_a_stored_posting_is_followed_after_it_stops_being_wanted() -> None:
    store, source = MemoryStore(), two_boards()
    run(store, source)
    source.boards["foundco"] = [intern(FOUND, "1", title="Data Analyst"), posting(FOUND, "2")]
    second = run(store, source, day=1)
    assert store.events_of("greenhouse:foundco:1") == ["first_seen", "changed"]
    assert second.revealed is not None
    (record,) = second.revealed.records
    assert (record.postings_changed, record.postings_not_stored) == (1, 1)
    source.boards["foundco"] = [posting(FOUND, "2")]
    third = run(store, source, day=2)
    assert store.events_of("greenhouse:foundco:1") == ["first_seen", "changed", "closed"]
    # The board is not empty; it only holds nothing that is stored.
    assert third.revealed is not None
    assert third.revealed.records[0].outcome is Outcome.OK


def test_a_posting_edited_into_a_wanted_one_is_new() -> None:
    store, source = MemoryStore(), two_boards()
    run(store, source)
    source.boards["foundco"][1] = intern(FOUND, "2")
    second = run(store, source, day=1)
    assert second.revealed is not None
    assert second.revealed.total("postings_new") == 1
    assert second.revealed.total("postings_backlog") == 0


def test_an_unchanged_revealed_board_is_confirmed_without_a_new_count() -> None:
    store, source = MemoryStore(), two_boards()
    source.etags["foundco"] = "v1"
    source.boards["foundco"] = [posting(FOUND, "2")]
    run(store, source)
    second = run(store, source, day=1)
    assert second.revealed is not None
    (record,) = second.revealed.records
    assert record.not_modified and record.outcome is Outcome.OK
    assert (record.postings_seen, record.postings_not_stored) == (0, None)


def test_other_rules_read_an_unchanged_board_again_and_add_backlog() -> None:
    """Without this, a wider preference would never reach a board that does not change."""
    store, source = MemoryStore(), two_boards()
    source.etags["foundco"] = "v1"
    run(store, source)
    wider = replace(FOUND, stored_by="rules-2")
    second = run(store, source, day=1, found=(wider,), wanted=lambda item: True)
    assert second.revealed is not None
    (record,) = second.revealed.records
    assert not record.not_modified
    assert (record.postings_new, record.postings_backlog) == (0, 2)
    third = run(store, source, day=2, found=(wider,), wanted=lambda item: True)
    assert third.revealed is not None and third.revealed.records[0].not_modified


def test_a_revealed_board_the_owner_lists_is_read_in_full_as_backlog() -> None:
    store, source = MemoryStore(), two_boards()
    source.etags["foundco"] = "v1"
    run(store, source)
    mine = board("greenhouse", "FoundCo", company="Found Co", index=2)
    source.boards["FoundCo"], source.etags["FoundCo"] = source.boards["foundco"], "v1"
    second = run(store, source, day=1, own=(OWN, mine), found=())
    record = second.records[1]
    assert (record.postings_seen, record.postings_backlog, record.postings_new) == (3, 2, 0)
    assert record.postings_not_stored is None
    assert store.boards[mine.key]["origin"] == "list"
    third = run(store, source, day=2, own=(OWN, mine), found=())
    assert third.records[1].not_modified


def test_one_revealed_board_is_unlisted_while_another_is_still_read() -> None:
    store, source = MemoryStore(), two_boards()
    other = replace(FOUND, token="otherco", company="Other Co", index=2)
    source.boards["otherco"] = [intern(other, "1")]
    run(store, source, found=(FOUND, other))
    run(store, source, day=1, found=(other,))
    listed = store.listed_open_ids()
    assert "greenhouse:otherco:1" in listed and "greenhouse:foundco:1" not in listed


@pytest.mark.parametrize("found", [None, ()])
def test_a_revealed_board_a_run_leaves_out_is_no_longer_listed(found: Any) -> None:
    store, source = MemoryStore(), two_boards()
    run(store, source)
    assert "greenhouse:foundco:1" in store.listed_open_ids()
    run(store, source, day=1, found=found)
    assert store.listed_open_ids() == {"greenhouse:ownco:1", "greenhouse:ownco:2"}
    run(store, source, day=2)
    assert "greenhouse:foundco:1" in store.listed_open_ids()


def test_a_failing_revealed_board_shows_in_the_status_and_never_fails_the_run() -> None:
    source = two_boards()
    source.boards["foundco"] = FetchError(ErrorKind.NOT_FOUND, "no board", http_status=404)
    result = run(MemoryStore(), source)
    assert result.status == "complete_with_errors"
    assert (result.unread_share, result.succeeded(0.0)) == (0.0, True)


def test_revealed_boards_never_hide_that_the_owners_were_not_read() -> None:
    source = two_boards()
    source.boards["ownco"] = FetchError(ErrorKind.NETWORK, "it failed")
    result = run(MemoryStore(), source)
    assert result.status == "failed"
    assert not result.succeeded(0.9)


# --- the list of companies, and the order of reading ------------------------------


def test_the_company_list_names_the_boards_switched_off_too() -> None:
    text = """
[[board]]
company = "On Co"
ats = "greenhouse"
token = "OnCo"

[[board]]
company = "Off Co"
ats = "lever"
region = "eu"
token = "offco"
enabled = false
"""
    assert listed_keys(text) == {("greenhouse", "global", "onco"), ("lever", "eu", "offco")}
    with pytest.raises(ConfigError):
        listed_keys(text + text)


def test_the_systems_are_mixed_so_no_host_is_asked_twice_in_a_row_for_long() -> None:
    boards = [BoardConfig("Co", "greenhouse", f"g{n}", stored_by="r") for n in range(6)]
    boards += [BoardConfig("Co", "ashby", f"a{n}", stored_by="r") for n in range(3)]
    order = _spread(boards)
    assert Counter(item.token for item in order) == Counter(item.token for item in boards)
    assert [item.index for item in order] == list(range(1, 10))
    assert all(item.stored_by == "r" for item in order)
    systems = "".join(item.ats[0] for item in order)
    assert "ggg" not in systems and "aa" not in systems
    # Within a system the order stays, so the boards named last still come first.
    assert [item.token for item in order if item.ats == "ashby"] == ["a0", "a1", "a2"]
    assert _spread([]) == ()


# --- the report -------------------------------------------------------------------


def test_the_report_counts_the_revealed_boards_apart_and_names_none() -> None:
    source = two_boards()
    gone = replace(FOUND, token="goneco", company="Gone Co", index=2)
    source.boards["goneco"] = FetchError(ErrorKind.NOT_FOUND, "no board has this name")
    result = run(MemoryStore(), source, found=(FOUND, gone))
    data = report.to_dict(result)
    assert data["boards"]["listed"] == data["companies"]["listed"] == 1
    assert data["postings"]["seen"] == 2
    assert data["errors"] == []
    assert len(data["board_results"]) == 1
    found = data["revealed"]
    assert found["boards"] == {"listed": 2, "checked": 1, "recent": 0, "failed": 1, "skipped": 0}
    assert found["postings"] == {
        "seen": 1,
        "new": 0,
        "backlog": 1,
        "changed": 0,
        "closed": 0,
        "reopened": 0,
        "not_stored": 2,
    }
    reason = "not_found: no board has this name"
    assert found["errors"] == [{"board": "greenhouse revealed #2", "reason": reason}]
    markdown, text = report.to_markdown(result), report.to_text(result)
    assert "| To read | 2 |" in markdown
    assert "| Postings stored and followed | 1 |" in markdown
    assert "| Not stored: the free rules reject them | 2 |" in markdown
    assert f"- greenhouse revealed #2: {reason}" in markdown
    assert "Revealed: 2 boards, 1 checked, 0 recently read, 1 failed, 0 skipped" in text
    assert "1 seen, 0 new, 1 backlog, 0 changed, 0 closed, 0 reopened, 2 not stored" in text
    assert f"Error:    greenhouse revealed #2: {reason}" in text
    for name in ("Found Co", "foundco", "Gone Co", "goneco"):
        assert name not in json.dumps(data) + markdown + text
    assert "Gone Co (greenhouse:goneco)" in report.to_text(result, show_names=True)


def test_a_run_without_revealed_boards_says_so() -> None:
    skipped = report.to_dict(run(MemoryStore(), two_boards(), found=None))["revealed"]
    assert skipped == {
        "computed": False,
        "skipped_because": "this run did not use the public list",
    }
    dry = report.to_dict(run(None, two_boards(), found=None))["revealed"]
    assert dry["skipped_because"] == "a dry run stores nothing"
