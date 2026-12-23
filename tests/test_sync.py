from __future__ import annotations

import pytest

from fakes import board, posting
from job_ledger.discovery.sync import StoredPosting, SyncPlan, plan_sync
from job_ledger.models import Posting

BOARD = board()


def stored(*items: tuple[Posting, bool]) -> dict[str, StoredPosting]:
    return {
        item.posting_id: StoredPosting(item.posting_id, item.content_hash, item.meta_hash, is_open)
        for item, is_open in items
    }


def test_a_posting_not_stored_before_is_new() -> None:
    plan = plan_sync({}, [posting(BOARD, "1")], first_read=False)
    assert [item.external_id for item in plan.new] == ["1"]
    assert (plan.new_count, plan.backlog_count, plan.seen) == (1, 0, 1)


def test_the_first_read_of_a_board_is_backlog_not_new() -> None:
    plan = plan_sync({}, [posting(BOARD, "1"), posting(BOARD, "2")], first_read=True)
    assert (plan.new_count, plan.backlog_count, plan.seen) == (0, 2, 2)


def test_changed_content_is_a_change() -> None:
    before = posting(BOARD, "1")
    after = posting(BOARD, "1", description_text="A different role now.")
    plan = plan_sync(stored((before, True)), [after], first_read=False)
    assert plan.changed == (after,)
    assert not (plan.new or plan.closed or plan.reopened or plan.refreshed or plan.unchanged)


def test_identical_content_is_unchanged() -> None:
    item = posting(BOARD, "1")
    plan = plan_sync(stored((item, True)), [item], first_read=False)
    assert plan.unchanged == (item.posting_id,)
    assert plan == SyncPlan(first_read=False, unchanged=(item.posting_id,), open_before=1)


def test_a_new_link_refreshes_the_row_without_an_event() -> None:
    before = posting(BOARD, "1")
    after = posting(BOARD, "1", url="https://careers.example.com/1")
    plan = plan_sync(stored((before, True)), [after], first_read=False)
    assert plan.refreshed == (after,)
    assert not plan.changed


def test_an_open_posting_missing_from_the_read_is_closed() -> None:
    kept, gone = posting(BOARD, "1"), posting(BOARD, "2")
    plan = plan_sync(stored((kept, True), (gone, True)), [kept], first_read=False)
    assert plan.closed == (gone.posting_id,)
    assert plan.unchanged == (kept.posting_id,)
    assert plan.open_before == 2


def test_a_closed_posting_that_returns_is_reopened() -> None:
    item = posting(BOARD, "1")
    plan = plan_sync(stored((item, False)), [item], first_read=False)
    assert plan.reopened == (item,)
    assert not plan.new


def test_a_closed_posting_that_stays_away_is_left_alone() -> None:
    item = posting(BOARD, "1")
    plan = plan_sync(stored((item, False)), [], first_read=False)
    assert plan == SyncPlan(first_read=False)


def test_a_new_fingerprint_version_is_not_reported_as_an_edit() -> None:
    item = posting(BOARD, "1")
    old = {item.posting_id: StoredPosting(item.posting_id, "0:" + "f" * 64, item.meta_hash, True)}
    plan = plan_sync(old, [item], first_read=False)
    assert plan.refreshed == (item,)
    assert not plan.changed


def test_an_empty_read_closes_everything_that_was_open() -> None:
    items = [posting(BOARD, str(n)) for n in range(3)]
    plan = plan_sync(stored(*((item, True) for item in items)), [], first_read=False)
    assert len(plan.closed) == 3
    assert plan.seen == 0


def test_the_same_id_twice_in_one_read_is_refused() -> None:
    with pytest.raises(ValueError):
        plan_sync({}, [posting(BOARD, "1"), posting(BOARD, "1")], first_read=False)


@pytest.mark.parametrize(
    ("open_before", "closed", "expected"),
    [(10, 6, True), (10, 5, False), (8, 5, True), (6, 4, False), (4, 4, False), (100, 51, True)],
)
def test_mass_closure_needs_five_and_more_than_half(
    open_before: int, closed: int, expected: bool
) -> None:
    items = [posting(BOARD, str(n)) for n in range(open_before)]
    plan = plan_sync(stored(*((item, True) for item in items)), items[closed:], first_read=False)
    assert len(plan.closed) == closed
    assert plan.mass_closure is expected


@pytest.mark.parametrize(
    ("open_before", "changed", "expected"),
    [
        (10, 6, True),
        (10, 5, False),  # five, but not more than half
        (20, 5, False),
        (8, 5, True),
        (6, 4, False),
        (3, 2, False),  # more than half, but fewer than five
        (4, 4, False),
        (100, 51, True),
    ],
)
def test_mass_change_needs_five_and_more_than_half(
    open_before: int, changed: int, expected: bool
) -> None:
    items = [posting(BOARD, str(n)) for n in range(open_before)]
    rewritten = [
        posting(BOARD, str(n), description_text="Rewritten.") if n < changed else item
        for n, item in enumerate(items)
    ]
    plan = plan_sync(stored(*((item, True) for item in items)), rewritten, first_read=False)
    assert len(plan.changed) == changed
    assert plan.mass_change is expected


def test_a_read_that_lists_nothing_empties_a_board_that_had_open_postings() -> None:
    item = posting(BOARD, "1")
    assert plan_sync(stored((item, True)), [], first_read=False).empties_board
    assert not plan_sync({}, [], first_read=True).empties_board
    assert not plan_sync(stored((item, False)), [], first_read=False).empties_board
    assert not plan_sync(stored((item, True)), [item], first_read=False).empties_board


# --- Postings whose text was removed (SPEC.md, A32) ------------------------------


def cleared(item: Posting, *, is_open: bool = True) -> dict[str, StoredPosting]:
    """What the store holds for a posting whose description was removed."""
    known = StoredPosting(item.posting_id, item.content_hash, item.meta_hash, is_open, True)
    return {item.posting_id: known}


def test_the_same_posting_read_after_its_text_was_removed_is_refreshed() -> None:
    # Refreshed: its text comes back, with no event and no new decision.
    item = posting(BOARD, "1")
    plan = plan_sync(cleared(item), [item], first_read=False)
    assert plan.refreshed == (item,)
    assert not (plan.unchanged or plan.changed or plan.reopened or plan.new or plan.closed)


def test_a_new_link_on_a_posting_whose_text_was_removed_still_only_refreshes() -> None:
    item = posting(BOARD, "1")
    moved = posting(BOARD, "1", url="https://careers.example.com/1")
    plan = plan_sync(cleared(item), [moved], first_read=False)
    assert plan.refreshed == (moved,)


def test_new_content_on_a_posting_whose_text_was_removed_is_a_change() -> None:
    item = posting(BOARD, "1")
    after = posting(BOARD, "1", description_text="A different role now.")
    plan = plan_sync(cleared(item), [after], first_read=False)
    assert plan.changed == (after,)
    assert not plan.refreshed


def test_a_closed_posting_whose_text_was_removed_reopens_when_it_returns() -> None:
    item = posting(BOARD, "1")
    plan = plan_sync(cleared(item, is_open=False), [item], first_read=False)
    assert plan.reopened == (item,)
    assert not plan.refreshed


def test_a_posting_whose_text_was_removed_still_closes_when_it_is_gone() -> None:
    item = posting(BOARD, "1")
    plan = plan_sync(cleared(item), [], first_read=False)
    assert plan.closed == (item.posting_id,)
