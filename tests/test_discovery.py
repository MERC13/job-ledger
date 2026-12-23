from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest

import scenario
from fakes import START, CountingClient, FakeSource, MemoryStore, board, not_found, posting
from job_ledger.boards import Adapter, Validator
from job_ledger.discovery.discovery import PAUSE_AFTER, READ_FLOOR, run_discovery
from job_ledger.discovery.results import RunReport, company_coverage
from job_ledger.models import BoardConfig, BoardRecord, ErrorKind, FetchError, Outcome
from job_ledger.web.host_rules import MAX_CRAWL_DELAY_S
from job_ledger.web.http import RobotsFile


def run(
    boards: list[BoardConfig],
    adapters: dict[str, Adapter],
    store: MemoryStore | None = None,
    *,
    client: CountingClient | None = None,
    now: datetime = START,
    on_record: Callable[[BoardRecord], None] | None = None,
    read_floor: timedelta = timedelta(0),
) -> RunReport:
    # No floor unless a test asks for one: most tests run twice at one moment.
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
        read_floor=read_floor,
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


# --- The floor: a board is requested at most once every 6 hours ----------------


def test_the_floor_is_six_hours() -> None:
    # SPEC.md, section 2.1: change both together.
    assert timedelta(hours=6) == READ_FLOOR


def test_a_board_requested_less_than_the_floor_ago_is_not_requested_again() -> None:
    source = FakeSource()
    boards = boards_on(source, 2)
    store = MemoryStore()
    floor = timedelta(hours=6)
    run(boards, {"greenhouse": source.adapter()}, store, read_floor=floor)
    client = CountingClient()
    again = run(
        boards,
        {"greenhouse": source.adapter()},
        store,
        client=client,
        now=START + timedelta(hours=5, minutes=57),
        read_floor=floor,
    )
    assert [record.outcome for record in again.records] == [Outcome.RECENT, Outcome.RECENT]
    assert again.records[0].error_detail.startswith("read 5.9 hours ago, and that read stands")
    assert (client.requests_sent, client.robots_asked) == (0, [])
    assert again.status == "complete"
    assert again.succeeded(0.0)
    assert again.unread_share == 0.0
    assert again.total("postings_seen") is None, "a recent board's counts stand in the earlier run"
    assert again.company_coverage() == {"Example Co": "covered"}


@pytest.mark.parametrize(
    "failure",
    [
        error(ErrorKind.NETWORK),
        error(ErrorKind.HTTP_ERROR, 503),
        not_found(),
        error(ErrorKind.REQUEST_CAP),
    ],
)
def test_a_board_whose_last_request_failed_is_held_back_but_not_counted_as_read(
    failure: FetchError,
) -> None:
    # The floor protects the host whatever came of the request, but there is
    # no read to stand in for this run, so the board counts as not read.
    source = FakeSource()
    (item,) = boards_on(source, 1)
    store = MemoryStore()
    source.boards["co1"] = failure
    floor = timedelta(hours=6)
    run([item], {"greenhouse": source.adapter()}, store, read_floor=floor)
    client = CountingClient()
    later = run(
        [item],
        {"greenhouse": source.adapter()},
        store,
        client=client,
        now=START + timedelta(hours=1),
        read_floor=floor,
    )
    record = later.records[0]
    assert (record.outcome, record.error_kind) == (Outcome.SKIPPED, ErrorKind.TOO_SOON)
    assert record.error_detail.startswith("not requested: its last request, 1.0 hours ago,")
    assert client.requests_sent == 0
    assert later.status == "failed"
    assert later.company_coverage() == {"Example Co": "not_read"}
    assert not later.succeeded(1.0)


def test_a_failed_request_after_a_good_read_is_what_the_floor_looks_at() -> None:
    source = FakeSource()
    (item,) = boards_on(source, 1)
    store = MemoryStore()
    run([item], {"greenhouse": source.adapter()}, store, read_floor=timedelta(hours=6))
    source.boards["co1"] = error(ErrorKind.NETWORK)
    run(
        [item],
        {"greenhouse": source.adapter()},
        store,
        now=START + timedelta(hours=7),
        read_floor=timedelta(hours=6),
    )
    later = run(
        [item],
        {"greenhouse": source.adapter()},
        store,
        now=START + timedelta(hours=8),
        read_floor=timedelta(hours=6),
    )
    assert later.records[0].error_kind is ErrorKind.TOO_SOON


def test_a_recent_board_is_not_reported_as_paused_by_failures_before_it() -> None:
    source = FakeSource()
    old = board("greenhouse", "old", index=4)
    source.boards["old"] = [posting(old, "1")]
    store = MemoryStore()
    run([old], {"greenhouse": source.adapter()}, store, read_floor=timedelta(hours=6))
    failing = [board("greenhouse", f"new{n}", index=n) for n in range(1, 4)]
    for item in failing:
        source.boards[item.token] = error(ErrorKind.NETWORK)
    later = run(
        [*failing, old],
        {"greenhouse": source.adapter()},
        store,
        now=START + timedelta(hours=1),
        read_floor=timedelta(hours=6),
    )
    assert later.records[-1].outcome is Outcome.RECENT


def test_a_board_never_requested_is_not_held_back_by_the_floor() -> None:
    source = FakeSource()
    boards = boards_on(source, 2)
    boards[1] = board("icims", "co2", index=2)
    store = MemoryStore()
    run(boards, {"greenhouse": source.adapter()}, store, read_floor=timedelta(hours=6))
    # The unsupported board had no request, so nothing holds the next run back.
    later = run(
        [boards[0], board("greenhouse", "co3", index=3)],
        {"greenhouse": FakeSource(boards={"co1": [], "co3": []}).adapter()},
        store,
        now=START + timedelta(hours=1),
        read_floor=timedelta(hours=6),
    )
    assert [record.outcome for record in later.records] == [Outcome.RECENT, Outcome.OK_EMPTY]


def test_a_dry_run_has_no_floor() -> None:
    source = FakeSource()
    boards = boards_on(source, 1)
    run(boards, {"greenhouse": source.adapter()}, read_floor=timedelta(hours=6))
    again = run(boards, {"greenhouse": source.adapter()}, read_floor=timedelta(hours=6))
    assert again.records[0].outcome is Outcome.OK


# --- robots.txt ----------------------------------------------------------------


def robots_client(text: str | None = None, status: int = 200, **more: Any) -> CountingClient:
    return CountingClient({"boards.test": RobotsFile(status, text)}, **more)


def test_robots_txt_is_read_once_per_host_per_run() -> None:
    source = FakeSource()
    boards = boards_on(source, 3)
    client = robots_client("User-agent: *\nAllow: /\n", count_robots=True)
    result = run(boards, {"greenhouse": source.adapter()}, client=client)
    assert client.robots_asked == ["boards.test"]
    assert result.boards_checked == 3
    assert result.requests_sent == 4, "the robots.txt request counts against the cap"
    assert [record.requests_sent for record in result.records] == [1, 1, 1]


def test_a_board_that_robots_txt_disallows_is_skipped_and_never_requested() -> None:
    source = FakeSource(path="/boards/")
    boards = boards_on(source, 2)
    client = robots_client("User-agent: *\nDisallow: /boards/co2\n")
    result = run(boards, {"greenhouse": source.adapter()}, client=client)
    allowed, refused = result.records
    assert allowed.outcome is Outcome.OK
    assert (refused.outcome, refused.error_kind, refused.requests_sent) == (
        Outcome.SKIPPED,
        ErrorKind.ROBOTS,
        0,
    )
    assert "robots.txt disallows" in refused.error_detail
    assert client.requests_sent == 1
    assert result.status == "complete_with_errors"


def test_a_group_for_this_client_is_honoured() -> None:
    source = FakeSource()
    boards = boards_on(source, 1)
    client = robots_client("User-agent: job-board-reader\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
    result = run(boards, {"greenhouse": source.adapter()}, client=client)
    assert result.records[0].error_kind is ErrorKind.ROBOTS


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_host_without_robots_txt_is_read(status: int) -> None:
    source = FakeSource()
    boards = boards_on(source, 1)
    result = run(boards, {"greenhouse": source.adapter()}, client=robots_client(None, status))
    assert result.records[0].outcome is Outcome.OK


def test_a_host_whose_robots_txt_cannot_be_read_is_skipped_for_the_run() -> None:
    source = FakeSource()
    boards = boards_on(source, 3)
    client = CountingClient(
        {"boards.test": FetchError(ErrorKind.HTTP_ERROR, "HTTP 503 after every attempt", 503)}
    )
    result = run(boards, {"greenhouse": source.adapter()}, client=client)
    assert [record.outcome for record in result.records] == [Outcome.SKIPPED] * 3
    assert {record.error_kind for record in result.records} == {ErrorKind.ROBOTS}
    assert result.records[0].http_status == 503
    assert "could not be read (HTTP 503" in result.records[0].error_detail
    assert client.robots_asked == ["boards.test"], "asked once, not once per board"
    assert result.status == "failed"


def test_a_cap_that_stops_the_robots_request_is_not_taken_as_the_hosts_answer() -> None:
    source = FakeSource()
    boards = boards_on(source, 2)
    capped = FetchError(ErrorKind.REQUEST_CAP, "the run's request cap was reached")

    class OnceCapped(CountingClient):
        def get_robots_txt(self, host: str) -> RobotsFile:
            if not self.robots_asked:
                self.robots_asked.append(host)
                raise capped
            return super().get_robots_txt(host)

    client = OnceCapped()
    result = run(boards, {"greenhouse": source.adapter()}, client=client)
    first, second = result.records
    assert (first.outcome, first.error_kind) == (Outcome.SKIPPED, ErrorKind.REQUEST_CAP)
    assert second.outcome is Outcome.OK
    assert client.robots_asked == ["boards.test", "boards.test"]


def test_a_crawl_delay_spaces_requests_to_its_host() -> None:
    source = FakeSource()
    boards = boards_on(source, 1)
    client = robots_client("User-agent: *\nCrawl-delay: 4\n")
    run(boards, {"greenhouse": source.adapter()}, client=client)
    assert client.intervals == {"boards.test": 4.0}


def test_a_crawl_delay_too_long_for_one_run_skips_the_host() -> None:
    source = FakeSource()
    boards = boards_on(source, 2)
    client = robots_client(f"User-agent: *\nCrawl-delay: {MAX_CRAWL_DELAY_S + 1:g}\n")
    result = run(boards, {"greenhouse": source.adapter()}, client=client)
    assert {record.error_kind for record in result.records} == {ErrorKind.ROBOTS}
    assert client.requests_sent == 0
    assert client.intervals == {}


def test_robots_txt_is_not_asked_for_a_board_that_is_not_read() -> None:
    source = FakeSource()
    store = MemoryStore()
    boards = boards_on(source, 1)
    run(boards, {"greenhouse": source.adapter()}, store)
    client = CountingClient()
    run(
        [*boards, board("workday", "w1", index=2)],
        {"greenhouse": source.adapter()},
        store,
        client=client,
        now=START + timedelta(hours=1),
        read_floor=timedelta(hours=6),
    )
    assert client.robots_asked == []


# --- Conditional reads ------------------------------------------------------------


def test_an_unchanged_board_counts_every_open_posting_as_seen() -> None:
    source = FakeSource(etags={"co1": '"v1"'})
    (item,) = boards_on(source, 1)
    source.boards["co1"] = [posting(item, "1"), posting(item, "2")]
    store = MemoryStore()
    run([item], {"greenhouse": source.adapter()}, store)
    later = run([item], {"greenhouse": source.adapter()}, store, now=START + timedelta(days=1))
    (record,) = later.records
    assert record.not_modified
    assert record.outcome is Outcome.OK
    assert (record.postings_seen, record.postings_new, record.postings_closed) == (2, 0, 0)
    assert later.boards_not_modified == 1
    assert store.open_ids() == {"greenhouse:co1:1", "greenhouse:co1:2"}


def test_an_unchanged_empty_board_is_ok_empty() -> None:
    source = FakeSource(boards={"co1": []}, etags={"co1": '"v1"'})
    item = board("greenhouse", "co1")
    store = MemoryStore()
    run([item], {"greenhouse": source.adapter()}, store)
    later = run([item], {"greenhouse": source.adapter()}, store, now=START + timedelta(days=1))
    assert (later.records[0].outcome, later.records[0].not_modified) == (Outcome.OK_EMPTY, True)


def test_a_board_on_its_first_read_sends_no_etag() -> None:
    sent: list[Validator | None] = []
    source = FakeSource(boards={"co1": []}, etags={"co1": '"v1"'})
    inner = source.adapter()

    def fetch(client: Any, of: BoardConfig, validator: Validator | None = None) -> Any:
        sent.append(validator)
        return inner.fetch(client, of, validator)

    adapter = Adapter("greenhouse", inner.api_host, fetch, inner.board_path)
    item = board("greenhouse", "co1")
    store = MemoryStore()
    run([item], {"greenhouse": adapter}, store)
    run([item], {"greenhouse": adapter}, store, now=START + timedelta(days=1))
    assert sent == [None, Validator('"v1"')]
    # A dry run has nothing to compare with, so it never asks.
    run([item], {"greenhouse": adapter})
    assert sent[-1] is None


def test_a_not_modified_answer_without_a_stored_read_is_an_internal_error() -> None:
    def fetch(client: Any, of: BoardConfig, validator: Validator | None = None) -> Any:
        from job_ledger.boards import FetchResult

        return FetchResult((), not_modified=True)

    item = board("greenhouse", "co1")
    result = run([item], {"greenhouse": Adapter("greenhouse", lambda of: "boards.test", fetch)})
    record = result.records[0]
    assert (record.outcome, record.error_kind) == (Outcome.ERROR, ErrorKind.INTERNAL)


# --- Company coverage ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("outcomes", "state"),
    [
        ([Outcome.OK], "covered"),
        ([Outcome.OK_EMPTY, Outcome.RECENT], "covered"),
        ([Outcome.OK, Outcome.ERROR], "partial"),
        ([Outcome.OK, Outcome.UNSUPPORTED], "partial"),
        ([Outcome.RECENT, Outcome.SKIPPED], "partial"),
        ([Outcome.ERROR, Outcome.NOT_FOUND], "not_read"),
        ([Outcome.SKIPPED, Outcome.UNSUPPORTED], "not_read"),
        ([Outcome.UNSUPPORTED, Outcome.UNSUPPORTED], "not_covered"),
    ],
)
def test_company_coverage_states(outcomes: list[Outcome], state: str) -> None:
    records = [
        BoardRecord(board("greenhouse", f"co{n}", index=n), outcome, START)
        for n, outcome in enumerate(outcomes, 1)
    ]
    assert company_coverage(records) == {"Example Co": state}


def test_company_coverage_keeps_list_order() -> None:
    records = [
        BoardRecord(board("greenhouse", "b", company="Beta", index=1), Outcome.OK, START),
        BoardRecord(board("greenhouse", "a", company="Alpha", index=2), Outcome.ERROR, START),
        BoardRecord(board("greenhouse", "c", company="Beta", index=3), Outcome.OK, START),
    ]
    assert list(company_coverage(records).items()) == [("Beta", "covered"), ("Alpha", "not_read")]


def test_the_robots_rules_are_handed_to_the_client_for_every_further_request() -> None:
    source = FakeSource()
    boards = boards_on(source, 1)
    client = robots_client("User-agent: *\nDisallow: /private\n")
    run(boards, {"greenhouse": source.adapter()}, client=client)
    policy = client.policies["boards.test"]
    assert not policy.allows("/private/1")
    assert policy.allows("/co1")


def test_a_read_stopped_by_robots_rules_partway_is_skipped_and_closes_nothing() -> None:
    source = FakeSource()
    (item,) = boards_on(source, 1)
    store = MemoryStore()
    run([item], {"greenhouse": source.adapter()}, store)
    source.boards["co1"] = FetchError(
        ErrorKind.ROBOTS, "not requested: the host's robots.txt disallows this address"
    )
    later = run([item], {"greenhouse": source.adapter()}, store, now=START + timedelta(days=1))
    record = later.records[0]
    assert (record.outcome, record.error_kind) == (Outcome.SKIPPED, ErrorKind.ROBOTS)
    assert store.open_ids() == {"greenhouse:co1:1"}


# --- A feed that cannot show a read is complete (Ashby) -----------------------


def unproven(source: FakeSource) -> dict[str, Adapter]:
    return {"greenhouse": source.adapter(proves_complete=False)}


def test_an_unproven_read_that_empties_a_board_waits_for_the_next_read() -> None:
    store = MemoryStore()
    of = board("greenhouse", "co1")
    source = FakeSource(boards={"co1": [posting(of, "1"), posting(of, "2")]})
    run([of], unproven(source), store)
    source.boards["co1"] = []
    [held] = run([of], unproven(source), store).records
    assert (held.outcome, held.error_kind) == (Outcome.ERROR, ErrorKind.UNCONFIRMED)
    assert held.error_detail is not None
    assert held.error_detail.startswith("not applied: this read would close 2 of 2 open postings")
    assert held.requests_sent == 1
    assert store.open_ids() == {"greenhouse:co1:1", "greenhouse:co1:2"}
    assert store.events_of("greenhouse:co1:1") == ["first_seen"]
    [confirmed] = run([of], unproven(source), store).records
    assert (confirmed.outcome, confirmed.postings_closed) == (Outcome.OK_EMPTY, 2)
    assert store.open_ids() == set()


def test_an_unproven_board_that_recovers_closes_nothing() -> None:
    store = MemoryStore()
    of = board("greenhouse", "co1")
    everything = [posting(of, str(n)) for n in range(1, 7)]
    source = FakeSource(boards={"co1": everything})
    run([of], unproven(source), store)
    source.boards["co1"] = everything[:1]
    [held] = run([of], unproven(source), store).records
    assert held.error_kind is ErrorKind.UNCONFIRMED
    assert held.error_detail is not None and "close 5 of 6 open postings" in held.error_detail
    source.boards["co1"] = everything
    [back] = run([of], unproven(source), store).records
    assert (back.outcome, back.postings_seen, back.postings_closed) == (Outcome.OK, 6, 0)
    assert all(store.events_of(item.posting_id) == ["first_seen"] for item in everything)


def test_an_unproven_board_closes_a_few_postings_at_once() -> None:
    store = MemoryStore()
    of = board("greenhouse", "co1")
    source = FakeSource(boards={"co1": [posting(of, "1"), posting(of, "2"), posting(of, "3")]})
    run([of], unproven(source), store)
    source.boards["co1"] = [posting(of, "1"), posting(of, "2")]
    [record] = run([of], unproven(source), store).records
    assert (record.outcome, record.postings_closed) == (Outcome.OK, 1)


def test_a_board_whose_feed_proves_a_read_complete_is_emptied_at_once() -> None:
    store = MemoryStore()
    of = board("greenhouse", "co1")
    source = FakeSource(boards={"co1": [posting(of, "1"), posting(of, "2")]})
    run([of], {"greenhouse": source.adapter()}, store)
    source.boards["co1"] = []
    [record] = run([of], {"greenhouse": source.adapter()}, store).records
    assert (record.outcome, record.postings_closed) == (Outcome.OK_EMPTY, 2)


def test_a_dry_run_of_an_unproven_board_holds_nothing_back() -> None:
    of = board("greenhouse", "co1")
    source = FakeSource(boards={"co1": []})
    [record] = run([of], unproven(source), store=None).records
    assert record.outcome is Outcome.OK_EMPTY


# --- Boards that leave the list -----------------------------------------------


def test_a_board_that_leaves_the_list_no_longer_counts_as_open() -> None:
    store = MemoryStore()
    source = FakeSource()
    first, second = boards_on(source, 2)
    adapters = {"greenhouse": source.adapter()}
    run([first, second], adapters, store)
    run([first], adapters, store)
    assert store.listed_open_ids() == {"greenhouse:co1:1"}
    # The posting itself stays as its last read left it.
    assert store.open_ids() == {"greenhouse:co1:1", "greenhouse:co2:1"}
    run([first, second], adapters, store)
    assert store.listed_open_ids() == {"greenhouse:co1:1", "greenhouse:co2:1"}


def test_a_run_that_stops_early_leaves_the_list_marks_alone() -> None:
    store = MemoryStore()
    source = FakeSource()
    first, second = boards_on(source, 2)
    adapters = {"greenhouse": source.adapter()}
    run([first, second], adapters, store)
    store.fail_on_record = lambda record: True
    with pytest.raises(RuntimeError):
        run([first], adapters, store)
    assert store.listed_open_ids() == {"greenhouse:co1:1", "greenhouse:co2:1"}


def test_only_ashby_cannot_show_a_read_is_complete() -> None:
    from job_ledger.boards import ADAPTERS

    assert {name: adapter.proves_complete for name, adapter in ADAPTERS.items()} == {
        "greenhouse": True,
        "lever": True,
        "ashby": False,
    }


def test_a_held_read_waits_out_the_floor_and_the_next_read_applies() -> None:
    store = MemoryStore()
    of = board("greenhouse", "co1")
    source = FakeSource(boards={"co1": [posting(of, "1"), posting(of, "2")]})
    floor = timedelta(hours=6)
    run([of], unproven(source), store, read_floor=floor)
    source.boards["co1"] = []
    later = START + timedelta(days=1)
    [held] = run([of], unproven(source), store, now=later, read_floor=floor).records
    assert held.error_kind is ErrorKind.UNCONFIRMED
    [soon] = run(
        [of], unproven(source), store, now=later + timedelta(hours=1), read_floor=floor
    ).records
    assert (soon.outcome, soon.error_kind) == (Outcome.SKIPPED, ErrorKind.TOO_SOON)
    [applied] = run(
        [of], unproven(source), store, now=later + timedelta(hours=7), read_floor=floor
    ).records
    assert (applied.outcome, applied.postings_closed) == (Outcome.OK_EMPTY, 2)


def test_a_failed_request_after_a_held_read_does_not_hold_the_next_read() -> None:
    store = MemoryStore()
    of = board("greenhouse", "co1")
    source = FakeSource(boards={"co1": [posting(of, "1"), posting(of, "2")]})
    run([of], unproven(source), store)
    source.boards["co1"] = []
    [held] = run([of], unproven(source), store).records
    assert held.error_kind is ErrorKind.UNCONFIRMED
    source.boards["co1"] = error(ErrorKind.NETWORK)
    [failed] = run([of], unproven(source), store).records
    assert (failed.error_kind, failed.requests_sent) == (ErrorKind.NETWORK, 1)
    source.boards["co1"] = []
    [applied] = run([of], unproven(source), store).records
    assert (applied.outcome, applied.postings_closed) == (Outcome.OK_EMPTY, 2)


def test_a_board_that_recovers_answers_not_modified_and_closes_nothing() -> None:
    store = MemoryStore()
    of = board("greenhouse", "co1")
    everything = [posting(of, "1"), posting(of, "2")]
    source = FakeSource(boards={"co1": everything}, etags={"co1": "first"})
    run([of], unproven(source), store)
    source.boards["co1"] = []
    source.etags["co1"] = "faulty"
    [held] = run([of], unproven(source), store).records
    assert held.error_kind is ErrorKind.UNCONFIRMED
    # The held read stored no validator, so the stored one still names the last applied read.
    source.boards["co1"] = everything
    source.etags["co1"] = "first"
    [back] = run([of], unproven(source), store).records
    assert (back.outcome, back.not_modified, back.postings_closed) == (Outcome.OK, True, 0)
    assert store.open_ids() == {"greenhouse:co1:1", "greenhouse:co1:2"}


def test_a_held_read_keeps_its_warnings() -> None:
    store = MemoryStore()
    of = board("greenhouse", "co1")
    source = FakeSource(boards={"co1": [posting(of, str(n)) for n in range(1, 7)]})
    run([of], unproven(source), store)
    source.boards["co1"] = [posting(of, "1"), posting(of, "1")]
    [held] = run([of], unproven(source), store).records
    assert held.error_kind is ErrorKind.UNCONFIRMED
    assert held.warnings == ("1 duplicate posting IDs in the feed",)


def test_a_board_back_in_the_list_counts_as_open_only_once_a_read_is_applied() -> None:
    store = MemoryStore()
    of = board("greenhouse", "co1", index=1)
    other = board("greenhouse", "co2", index=2)
    stale = [posting(of, str(n)) for n in range(1, 7)]
    source = FakeSource(boards={"co1": stale, "co2": [posting(other, "1")]})
    run([of, other], unproven(source), store)
    run([other], unproven(source), store)
    assert store.listed_open_ids() == {"greenhouse:co2:1"}
    source.boards["co1"] = [posting(of, "9")]
    [held, _] = run([of, other], unproven(source), store).records
    assert held.error_kind is ErrorKind.UNCONFIRMED
    assert store.listed_open_ids() == {"greenhouse:co2:1"}
    run([of, other], unproven(source), store)
    assert store.listed_open_ids() == {"greenhouse:co1:9", "greenhouse:co2:1"}


# --- A misspelt system name ---------------------------------------------------


@pytest.mark.parametrize(
    ("ats", "meant"), [("greenhose", "greenhouse"), ("levr", "lever"), ("ashbyhq", "ashby")]
)
def test_a_misspelt_system_name_is_not_covered_with_a_warning(ats: str, meant: str) -> None:
    from job_ledger.boards import ADAPTERS

    [record] = run([board(ats, "co1")], dict(ADAPTERS), MemoryStore()).records
    assert record.outcome is Outcome.UNSUPPORTED
    assert record.warnings == (
        f"the system name looks like a misspelling of {meant}, which is read",
    )


@pytest.mark.parametrize("ats", ["workday", "greenhouse-eu", "own", "other"])
def test_other_system_names_get_no_misspelling_warning(ats: str) -> None:
    from job_ledger.boards import ADAPTERS

    [record] = run([board(ats, "co1")], dict(ADAPTERS), MemoryStore()).records
    assert (record.outcome, record.warnings) == (Outcome.UNSUPPORTED, ())
