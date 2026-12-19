from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

import scenario
from fakes import START, CountingClient, FakeSource, MemoryStore, board, not_found, posting
from job_ledger.boards import Adapter
from job_ledger.discovery import PAUSE_AFTER, RunReport, run_discovery
from job_ledger.models import BoardConfig, BoardRecord, ErrorKind, FetchError, Outcome


def run(
    boards: list[BoardConfig],
    adapters: dict[str, Adapter],
    store: MemoryStore | None = None,
    *,
    client: CountingClient | None = None,
    now: datetime = START,
    on_record: Callable[[BoardRecord], None] | None = None,
) -> RunReport:
    return run_discovery(
        boards,
        client=client or CountingClient(),
        store=store,
        now=lambda: now,
        triggered_by="test",
        code_version="test",
        request_cap=2 * len(boards) + 20,
        adapters=adapters,
        on_record=on_record,
    )


def error(kind: ErrorKind, status: int | None = None) -> FetchError:
    return FetchError(kind, "it failed", status)


def boards_on(source: FakeSource, count: int) -> list[BoardConfig]:
    boards = [board("greenhouse", f"co{n}", index=n) for n in range(1, count + 1)]
    for item in boards:
        source.boards.setdefault(item.token, [posting(item, "1")])
    return boards


# --- The story of a board over several days -----------------------------------


def test_the_four_day_story_in_memory() -> None:
    store = MemoryStore()
    reports = scenario.run_days(store)
    assert [scenario.counts(report) for report in reports] == scenario.EXPECTED_COUNTS
    for posting_id, events in scenario.EXPECTED_EVENTS.items():
        assert store.events_of(posting_id) == events
    assert store.open_ids() == scenario.EXPECTED_OPEN
    backlog = [event["detail"] for event in store.events if event["event_type"] == "first_seen"]
    assert backlog == [{"backlog": True}] * 3 + [{}]
    assert [run["status"] for run in store.runs.values()] == [
        "complete_with_errors",
        "complete_with_errors",
        "failed",
        "complete_with_errors",
    ]


def test_every_board_gets_exactly_one_outcome_every_run() -> None:
    store = MemoryStore()
    reports = scenario.run_days(store)
    # (checked, failed, skipped, not covered); on day 3 the main board fails.
    expected = [(1, 1, 0, 1), (1, 1, 0, 1), (0, 2, 0, 1), (1, 1, 0, 1)]
    for report, totals in zip(reports, expected, strict=True):
        # Every listed board once, in list order: none dropped, none counted twice.
        assert [record.board for record in report.records] == scenario.BOARDS
        assert (
            report.boards_checked,
            report.boards_failed,
            report.boards_skipped,
            report.boards_not_covered,
        ) == totals
    assert [record.outcome for record in reports[0].records] == [
        Outcome.OK,
        Outcome.NOT_FOUND,
        Outcome.UNSUPPORTED,
    ]
    for run_id in store.runs:
        stored = sorted(fetch["board_id"] for fetch in store.fetches if fetch["run_id"] == run_id)
        assert stored == [1, 2, 3], "one stored result per board in every run"


def test_a_failed_read_changes_nothing() -> None:
    store = MemoryStore()
    scenario.run_days(store, days=2)
    open_before = store.open_ids()
    events_before = len(store.events)
    seen_before = {key: row["last_seen_at"] for key, row in store.postings.items()}

    report = scenario.run_day(store, 3)

    assert report.records[0].outcome is Outcome.ERROR
    assert report.records[0].http_status == 503
    assert store.open_ids() == open_before
    assert len(store.events) == events_before
    assert {key: row["last_seen_at"] for key, row in store.postings.items()} == seen_before


# --- One board never stops the others -----------------------------------------


def test_one_failing_board_does_not_stop_the_others() -> None:
    source = FakeSource()
    boards = boards_on(source, 3)
    source.boards["co2"] = error(ErrorKind.INVALID_RESPONSE)
    report = run(boards, {"greenhouse": source.adapter()}, MemoryStore())
    assert [record.outcome for record in report.records] == [Outcome.OK, Outcome.ERROR, Outcome.OK]
    assert report.status == "complete_with_errors"


def test_an_unexpected_fault_is_contained_and_its_message_is_not_kept() -> None:
    source = FakeSource()
    boards = boards_on(source, 2)
    source.boards["co1"] = KeyError("https://boards.test/secret-startup")
    store = MemoryStore()
    report = run(boards, {"greenhouse": source.adapter()}, store)
    first, second = report.records
    assert (first.outcome, first.error_kind) == (Outcome.ERROR, ErrorKind.INTERNAL)
    assert first.error_detail == "unexpected KeyError while reading the board"
    assert second.outcome is Outcome.OK
    assert [fetch["record"] for fetch in store.fetches] == [first, second], "both are stored"


def test_a_store_failure_stops_the_run() -> None:
    # A database that cannot record results is not something to continue past.
    source = FakeSource()
    boards = boards_on(source, 2)
    store = MemoryStore()
    store.fail_on_record = lambda record: True
    with pytest.raises(RuntimeError):
        run(boards, {"greenhouse": source.adapter()}, store)
    # The run is not left marked as running.
    (stored,) = store.runs.values()
    assert (stored["status"], stored["finished_at"], stored["requests_sent"]) == (
        "failed",
        START,
        1,
    )


def test_the_store_failure_is_raised_even_when_the_run_cannot_be_closed() -> None:
    class Gone(MemoryStore):
        def finish_run(self, run_id: int, **values: Any) -> None:
            raise ConnectionError("the connection is gone")

    source = FakeSource()
    store = Gone()
    store.fail_on_record = lambda record: True
    with pytest.raises(RuntimeError, match="the store failed"):
        run(boards_on(source, 1), {"greenhouse": source.adapter()}, store)


def test_a_failing_progress_callback_does_not_stop_the_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    source = FakeSource()
    boards = boards_on(source, 3)
    shown: list[BoardRecord] = []

    def progress(record: BoardRecord) -> None:
        shown.append(record)
        raise BrokenPipeError("the console went away")

    with caplog.at_level(logging.WARNING):
        report = run(boards, {"greenhouse": source.adapter()}, MemoryStore(), on_record=progress)
    assert [record.outcome for record in report.records] == [Outcome.OK] * 3
    assert len(shown) == 1, "not called again once it has failed"
    assert "progress output failed; the run continues without it" in caplog.text


def test_an_empty_board_is_ok_empty() -> None:
    source = FakeSource(boards={"co1": []})
    report = run(boards_on(source, 1), {"greenhouse": source.adapter()}, MemoryStore())
    assert report.records[0].outcome is Outcome.OK_EMPTY
    assert report.records[0].postings_seen == 0
    assert report.status == "complete"


def test_requests_are_counted_per_board() -> None:
    source = FakeSource(requests_per_read=2)
    client = CountingClient()
    report = run(boards_on(source, 3), {"greenhouse": source.adapter()}, client=client)
    assert [record.requests_sent for record in report.records] == [2, 2, 2]
    assert report.requests_sent == 6


# --- Dry run ------------------------------------------------------------------


def test_a_dry_run_computes_only_what_it_can() -> None:
    source = FakeSource()
    report = run(boards_on(source, 2), {"greenhouse": source.adapter()}, store=None)
    assert report.dry_run is True
    assert report.run_id is None
    assert report.total("postings_seen") == 2
    for field in ("postings_new", "postings_backlog", "postings_changed", "postings_closed"):
        assert report.total(field) is None
    assert report.records[0].first_read is None


# --- Warnings -----------------------------------------------------------------


def test_duplicate_ids_in_a_feed_are_counted_once_and_reported() -> None:
    item = board("greenhouse", "co1")
    source = FakeSource(
        boards={"co1": [posting(item, "1"), posting(item, "1"), posting(item, "2")]}
    )
    report = run([item], {"greenhouse": source.adapter()}, MemoryStore())
    (record,) = report.records
    assert record.postings_seen == 2
    assert record.warnings == ("1 duplicate posting IDs in the feed",)


def test_a_board_that_loses_most_of_its_postings_gets_a_warning() -> None:
    item = board("greenhouse", "co1")
    store = MemoryStore()
    source = FakeSource(boards={"co1": [posting(item, str(n)) for n in range(10)]})
    run([item], {"greenhouse": source.adapter()}, store)
    source.boards["co1"] = [posting(item, str(n)) for n in range(4)]
    report = run([item], {"greenhouse": source.adapter()}, store)
    (record,) = report.records
    assert record.postings_closed == 6
    assert record.warnings == ("6 of 10 open postings are no longer listed",)


def test_a_board_whose_postings_mostly_change_at_once_gets_a_warning() -> None:
    # Real when a company rewrites a shared paragraph; otherwise a sign that
    # the vendor changed its response.
    item = board("greenhouse", "co1")
    store = MemoryStore()
    source = FakeSource(boards={"co1": [posting(item, str(n)) for n in range(10)]})
    run([item], {"greenhouse": source.adapter()}, store)
    rewritten = [posting(item, str(n), description_text="Rewritten.") for n in range(6)]
    source.boards["co1"] = rewritten + [posting(item, str(n)) for n in range(6, 10)]
    (record,) = run([item], {"greenhouse": source.adapter()}, store).records
    assert record.postings_changed == 6
    assert record.warnings == ("6 of 10 open postings changed at once",)
    again = [posting(item, str(n), description_text="Again.") for n in range(4)]
    source.boards["co1"] = again + source.boards["co1"][4:]
    (fewer,) = run([item], {"greenhouse": source.adapter()}, store).records
    assert (fewer.postings_changed, fewer.warnings) == (4, ())


# --- Pausing a host -----------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        error(ErrorKind.NETWORK),
        error(ErrorKind.TIMEOUT),
        error(ErrorKind.RATE_LIMITED, 429),
        error(ErrorKind.BLOCKED, 403),
        error(ErrorKind.HTTP_ERROR, 503),
    ],
)
def test_a_host_is_paused_after_three_failures_in_a_row(failure: FetchError) -> None:
    source = FakeSource()
    boards = boards_on(source, 5)
    for item in boards[:PAUSE_AFTER]:
        source.boards[item.token] = failure
    store = MemoryStore()
    report = run(boards, {"greenhouse": source.adapter()}, store)
    outcomes = [record.outcome for record in report.records]
    assert outcomes == [Outcome.ERROR] * 3 + [Outcome.SKIPPED] * 2
    assert [fetch["record"].outcome for fetch in store.fetches] == outcomes, "skips are stored"
    skipped = report.records[-1]
    assert skipped.error_kind is ErrorKind.HOST_PAUSED
    assert skipped.requests_sent == 0
    assert report.status == "failed"


def test_a_pause_on_one_host_leaves_other_hosts_alone() -> None:
    failing = FakeSource(host="one.test")
    working = FakeSource(host="two.test")
    bad = [board("greenhouse", f"bad{n}", index=n) for n in range(1, 5)]
    good = [board("ashby", "good", index=5)]
    for item in bad:
        failing.boards[item.token] = error(ErrorKind.NETWORK)
    working.boards["good"] = [posting(good[0], "1")]
    adapters = {"greenhouse": failing.adapter(), "ashby": working.adapter("ashby")}
    report = run(bad + good, adapters, MemoryStore())
    assert [record.outcome for record in report.records] == [
        Outcome.ERROR,
        Outcome.ERROR,
        Outcome.ERROR,
        Outcome.SKIPPED,
        Outcome.OK,
    ]


@pytest.mark.parametrize(
    "interruption",
    [None, not_found(), error(ErrorKind.INVALID_RESPONSE), error(ErrorKind.HTTP_ERROR, 400)],
)
def test_the_count_starts_again_when_the_host_answers_normally(
    interruption: FetchError | None,
) -> None:
    source = FakeSource()
    boards = boards_on(source, 6)
    for position in (0, 1, 3, 4):
        source.boards[boards[position].token] = error(ErrorKind.NETWORK)
    if interruption is not None:
        source.boards[boards[2].token] = interruption
    report = run(boards, {"greenhouse": source.adapter()}, MemoryStore())
    assert Outcome.SKIPPED not in [record.outcome for record in report.records]
    assert report.records[5].outcome is Outcome.OK


def test_a_board_stopped_by_the_request_cap_is_skipped() -> None:
    source = FakeSource()
    boards = boards_on(source, 3)
    source.boards["co2"] = error(ErrorKind.REQUEST_CAP)
    source.boards["co3"] = error(ErrorKind.HOST_PAUSED)
    report = run(boards, {"greenhouse": source.adapter()}, MemoryStore())
    assert [record.outcome for record in report.records] == [
        Outcome.OK,
        Outcome.SKIPPED,
        Outcome.SKIPPED,
    ]
    assert report.boards_skipped == 2


# --- What counts as a successful run ------------------------------------------


def report_with(outcomes: list[Outcome]) -> RunReport:
    source = FakeSource()
    boards = []
    for number, outcome in enumerate(outcomes, start=1):
        ats = "workday" if outcome is Outcome.UNSUPPORTED else "greenhouse"
        item = board(ats, f"co{number}", index=number)
        boards.append(item)
        source.boards[item.token] = (
            [posting(item, "1")] if outcome is Outcome.OK else error(ErrorKind.INVALID_RESPONSE)
        )
    return run(boards, {"greenhouse": source.adapter()})


def test_a_run_that_reads_nothing_has_failed() -> None:
    report = report_with([Outcome.ERROR, Outcome.ERROR])
    assert report.status == "failed"
    assert report.succeeded(1.0) is False


def test_a_run_with_only_unsupported_boards_has_failed() -> None:
    report = report_with([Outcome.UNSUPPORTED])
    assert report.status == "failed"
    assert report.succeeded(1.0) is False


def test_unsupported_boards_do_not_count_as_failures() -> None:
    report = report_with([Outcome.OK, Outcome.UNSUPPORTED, Outcome.UNSUPPORTED])
    assert report.status == "complete"
    assert report.unread_share == 0
    assert report.succeeded(0.2) is True


def test_more_than_a_fifth_unread_fails_the_run() -> None:
    one_in_five = report_with([Outcome.OK] * 4 + [Outcome.ERROR])
    assert one_in_five.status == "complete_with_errors"
    assert one_in_five.succeeded(0.2) is True
    one_in_four = report_with([Outcome.OK] * 3 + [Outcome.ERROR])
    assert one_in_four.succeeded(0.2) is False
