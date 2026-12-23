"""Reading the public list and comparing it with the feeds, without a database (SPEC.md, 6.2)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

import scenario
from fakes import FakeTime
from job_ledger.boards.links import LinkError
from job_ledger.cli import wiring
from job_ledger.errors import ConfigError
from job_ledger.models import ErrorKind, FetchError
from job_ledger.public_list.compare import FeedJob, ListedJob, compare
from job_ledger.public_list.entries import (
    LIST_HOST,
    MAX_TEXT,
    PostingLink,
    parse_list,
    posting_from_link,
)
from job_ledger.public_list.second_source import read_list, url_from_env
from job_ledger.web.http import PoliteClient, RobotsFile
from scenario import LIST_URL, FakeList, list_entry, on_board

UUID = "22222222-aaaa-4bbb-8ccc-000000000001"
AGENT = "example-reader/1.0"
PREFS = scenario.story_settings().preferences


# --- The address ----------------------------------------------------------------


def test_the_address_is_a_json_file_on_one_host() -> None:
    assert url_from_env({}) is None
    assert url_from_env({"SECOND_SOURCE_URL": "  "}) is None
    assert url_from_env({"SECOND_SOURCE_URL": f" {LIST_URL} "}) == LIST_URL


@pytest.mark.parametrize(
    "url",
    [
        "http://raw.githubusercontent.com/example/openings/main/listings.json",
        "https://example.com/listings.json",
        "https://raw.githubusercontent.com.example.com/listings.json",
        "https://someone" + "@" + "raw.githubusercontent.com/example/listings.json",
        "https://raw.githubusercontent.com:8443/example/listings.json",
        "https://raw.githubusercontent.com/example/README.md",
        "https://raw.githubusercontent.com/example/listings.json?token=SENTINEL",
        "https://raw.githubusercontent.com/example/listings.json#top",
        "https://[raw/listings.json",
    ],
)
def test_any_other_address_is_refused_without_repeating_it(url: str) -> None:
    with pytest.raises(ConfigError, match="SECOND_SOURCE_URL must be the address") as caught:
        url_from_env({"SECOND_SOURCE_URL": url})
    assert "SENTINEL" not in str(caught.value) and "example" not in str(caught.value)


# --- Which posting a link names ---------------------------------------------------


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://job-boards.greenhouse.io/ExampleCo/jobs/4000001",
         ("greenhouse", "global", "exampleco", "4000001")),
        ("https://boards.greenhouse.io/exampleco/jobs/4000001?gh_jid=4000001",
         ("greenhouse", "global", "exampleco", "4000001")),
        ("https://boards.greenhouse.io/embed/job_app?for=exampleco&token=4000001",
         ("greenhouse", "global", "exampleco", "4000001")),
        # A board whose name is a number is not mistaken for the posting.
        ("https://boards.greenhouse.io/20202020/jobs/4000001",
         ("greenhouse", "global", "20202020", "4000001")),
        (f"https://jobs.lever.co/exampleco/{UUID}/apply", ("lever", "global", "exampleco", UUID)),
        (f"https://jobs.eu.lever.co/exampleco/{UUID}", ("lever", "eu", "exampleco", UUID)),
        (f"https://jobs.ashbyhq.com/Example%20Co/{UUID.upper()}/application?embed=true",
         ("ashby", "global", "example co", UUID)),
        # The posting's ID without the board's name.
        ("https://boards.greenhouse.io/embed/job_app?token=4000001",
         ("greenhouse", "global", None, "4000001")),
        ("https://careers.example.com/open-roles?gh_jid=4000001&utm_source=list",
         ("greenhouse", "global", None, "4000001")),
        (f"https://example.com/jobs?ashby_jid={UUID}", ("ashby", "global", None, UUID)),
    ],
)  # fmt: skip
def test_a_link_names_a_posting(link: str, expected: tuple[Any, ...]) -> None:
    assert posting_from_link(link) == PostingLink(*expected)


@pytest.mark.parametrize(
    "link",
    [
        "https://exampleco.wd1.myworkdayjobs.com/External/job/Intern_R1",
        "https://jobs.example.com/roles/4000001",
        "https://job-boards.eu.greenhouse.io/exampleco/jobs/4000001",
        "https://job-boards.anz.greenhouse.io/exampleco/jobs/4000001",
        "https://apply.workable.com/j/ABCDEF",
        "https://[broken/jobs/4000001",
    ],
)
def test_other_systems_are_outside_reach(link: str) -> None:
    assert posting_from_link(link) is None


@pytest.mark.parametrize(
    "link",
    [
        "https://boards.greenhouse.io/exampleco",
        "https://boards.greenhouse.io/embed/job_app",
        "https://boards.greenhouse.io/exampleco/jobs/intern",
        "https://jobs.lever.co/exampleco/not-an-id",
        "https://jobs.ashbyhq.com/exampleco",
        f"https://jobs.ashbyhq.com/%00/{UUID}",
        "https://careers.example.com/?gh_jid=soon",
    ],
)
def test_a_link_on_a_system_that_is_read_must_name_a_posting(link: str) -> None:
    with pytest.raises(LinkError):
        posting_from_link(link)


# --- The list -----------------------------------------------------------------------


def test_the_entries_are_sorted_by_where_they_lead() -> None:
    found = parse_list(
        [
            list_entry(on_board(1), title="  Software\n Intern\x00 ", company_name="A" * 999),
            list_entry(on_board(2), active=False),
            list_entry(on_board(3), is_visible=False),
            list_entry("https://jobs.example.com/roles/1"),
            list_entry("http://jobs.example.com/roles/2"),
            list_entry("https://jobs.ashbyhq.com/exampleco"),
        ]
    )
    assert (len(found.in_reach), len(found.outside), len(found.unlinked)) == (1, 2, 1)
    assert (found.listed, found.malformed) == (4, 0)
    entry, link = found.in_reach[0]
    assert (entry.title, len(entry.company)) == ("Software Intern", MAX_TEXT)
    assert entry.posted_at == datetime.fromtimestamp(1_790_000_000, UTC)
    assert link == PostingLink("greenhouse", "global", "listco", scenario.number(1))
    # Nothing of an entry shows in a log line or an error by accident.
    assert "Software" not in repr(entry) and "greenhouse.io" not in repr(entry)


@pytest.mark.parametrize(
    "broken",
    [
        "text", {}, list_entry(on_board(1), title=None), list_entry(on_board(1), title=" "),
        list_entry(on_board(1), active="yes"), list_entry(on_board(1), locations="Harbor City"),
        list_entry(on_board(1), locations=[1]), list_entry("ftp://jobs.example.com/1"),
        list_entry("https://jobs.example.com/" + "a" * 2_000), list_entry(on_board(2)),
    ],
)  # fmt: skip
def test_a_few_broken_or_repeated_entries_are_counted(broken: Any) -> None:
    good = [list_entry(on_board(n)) for n in range(2, 12)]
    found = parse_list([*good, broken])
    assert (found.malformed, len(found.in_reach)) == (1, 10)


@pytest.mark.parametrize("date", [None, "soon", True, 1e40, float("nan")])
def test_a_date_that_cannot_be_read_is_left_empty(date: Any) -> None:
    found = parse_list([list_entry(on_board(1), date_posted=date)])
    assert found.in_reach[0][0].posted_at is None


# --- Which entries the owner reads ----------------------------------------------------


def seeking(level: str) -> Any:
    return replace(PREFS, data={**PREFS.data, "education": {"degree_level": level}})


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, True),
        # The list has no word for "not stated" but leaves the field out, empty or N/A.
        ({"terms": None}, True), ({"terms": []}, True), ({"terms": ["N/A"]}, True),
        ({"terms": ["Fall 2026"]}, False), ({"terms": ["Summer 2026", "summer 2027"]}, True),
        ({"degrees": []}, True), ({"degrees": "Master's"}, True),
        ({"degrees": ["Master's", "PhD"]}, False), ({"degrees": ["Bachelor's", "PhD"]}, True),
        ({"title": "Software Engineer"}, False), ({"locations": ["Paris, France"]}, False),
    ],
)  # fmt: skip
def test_an_entry_suits_by_title_place_season_and_degree(
    changes: dict[str, Any], expected: bool
) -> None:
    (entry,) = parse_list([list_entry("https://jobs.example.com/1", **changes)]).outside
    assert entry.suits(seeking("bachelor's")) is expected


def test_the_degree_is_the_one_in_the_preferences() -> None:
    (entry,) = parse_list([list_entry("https://jobs.example.com/1", degrees=["PhD"])]).outside
    for level, expected in (("PhD candidate", True), ("undergraduate", False), ("", True)):
        assert entry.suits(seeking(level)) is expected, level
    assert entry.suits(PREFS)


@pytest.mark.parametrize(
    ("category", "kind"),
    [
        ("Software", "software"), ("Software Engineering", "software"),
        ("AI/ML/Data", "data"), ("Data Science, AI & Machine Learning", "data"),
        ("Quant", "quant"), ("Quantitative Finance", "quant"), ("Hardware", "hardware"),
        ("Product Management", "product"), ("Other", "other"), ("", "other"),
        (None, "other"), (7, "other"),
    ],
)  # fmt: skip
def test_the_lists_sections(category: Any, kind: str) -> None:
    (entry,) = parse_list([list_entry("https://jobs.example.com/1", category=category)]).outside
    assert entry.kind == kind


@pytest.mark.parametrize("data", [{}, [], None, "text", {"entries": []}])
def test_anything_but_a_list_of_entries_is_an_invalid_response(data: Any) -> None:
    with pytest.raises(FetchError, match="not a list of entries") as caught:
        parse_list(data)
    assert caught.value.kind is ErrorKind.INVALID_RESPONSE


def test_a_list_that_changed_its_format_is_refused() -> None:
    good = [list_entry(on_board(n)) for n in range(1, 10)]
    assert parse_list([*good, {}]).malformed == 1
    with pytest.raises(FetchError, match="2 of the list's 11 entries cannot be read"):
        parse_list([*good, {}, {}])


# --- Reading it ----------------------------------------------------------------------


def test_the_list_is_read_once_after_the_hosts_robots_txt() -> None:
    client = FakeList([list_entry(on_board(1))])
    assert len(read_list(client, LIST_URL, user_agent=AGENT).in_reach) == 1
    assert (client.robots_asked, client.asked) == ([LIST_HOST], [LIST_URL])


def test_a_host_whose_robots_txt_cannot_be_read_is_left_alone() -> None:
    refusal = FetchError(ErrorKind.HTTP_ERROR, "HTTP 503 after every attempt", 503)
    client = FakeList([], robots={LIST_HOST: refusal})
    with pytest.raises(FetchError, match=r"robots\.txt could not be read"):
        read_list(client, LIST_URL, user_agent=AGENT)
    assert client.asked == []


def test_a_disallowed_address_is_never_requested() -> None:
    sent: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        return httpx.Response(200, text="User-agent: *\nDisallow: /example/")

    time = FakeTime()
    client = PoliteClient(
        allowed_hosts=frozenset({LIST_HOST}),
        transport=httpx.MockTransport(answer),
        clock=time.clock,
        sleep=time.sleep,
    )
    with pytest.raises(FetchError, match=r"robots\.txt disallows"):
        read_list(client, LIST_URL, user_agent=AGENT)
    assert sent == ["/robots.txt"]


def test_the_commands_client_reaches_the_lists_host_alone() -> None:
    client = wiring.make_list_client(user_agent=AGENT)
    try:
        assert client._allowed_hosts == {LIST_HOST}  # type: ignore[attr-defined]
    finally:
        client.close()
    assert RobotsFile(404, None).text is None


# --- The comparison --------------------------------------------------------------------


def feed_job(number: int, *, title: str = "Software Engineering Intern", **changes: Any) -> FeedJob:
    values: dict[str, Any] = {
        "posting_id": f"greenhouse:listco:{number}",
        "job": ("posting", number),
        "location": "Harbor City, CA",
        "locations": (),
        "own": True,
    }
    return FeedJob(title=title, **{**values, **changes})


def listed_job(number: int, *, stored: bool = True, **changes: Any) -> ListedJob:
    values: dict[str, Any] = {
        "entry_id": f"entry-{number}",
        "link": PostingLink("greenhouse", "global", "listco", str(number)),
        "title": "Software Engineering Intern",
        "locations": ("Harbor City, CA",),
        "posting_id": f"greenhouse:listco:{number}" if stored else None,
        "board_read": stored,
    }
    return ListedJob(**{**values, **changes})


def test_each_job_is_counted_once_for_each_way_of_looking() -> None:
    copies = [feed_job(n, job=("board", 1, "group")) for n in (1, 2)]
    feed = [*copies, feed_job(3), feed_job(4, title="Software Engineer")]
    newco = PostingLink("greenhouse", "global", "newco", "9")
    unnamed = PostingLink("greenhouse", "global", None, "9")
    result = compare(
        feed,
        [
            listed_job(1),
            listed_job(2),
            listed_job(9, stored=False, link=newco),
            # The same posting again, through the company's own page.
            listed_job(10, stored=False, link=unnamed),
            listed_job(11, stored=False, link=PostingLink("lever", "global", None, UUID)),
        ],
        PREFS,
    )
    # Two jobs in the feeds, three on the list, one in both.
    assert (result.estimate.n1, result.estimate.n2, result.estimate.m) == (2, 3, 1)
    assert (result.missed, result.missed_boards, result.not_on_board) == (2, 1, 0)
    assert set(result.states.values()) == {"found", "missed"}


def test_a_stored_posting_is_judged_by_its_own_title_for_both_ways() -> None:
    feed = [feed_job(1, title="Software Engineer"), feed_job(2)]
    listed = [
        listed_job(1),
        # The list's title would fail the scope rule; the posting's own passes.
        listed_job(2, title="Software Engineer"),
        listed_job(3, stored=False, title="Software Engineer"),
        listed_job(4, stored=False, locations=("London, UK",)),
    ]
    result = compare(feed, listed, PREFS)
    assert (result.estimate.n1, result.estimate.n2, result.estimate.m) == (1, 1, 1)
    assert result.states == {
        "entry-1": "out_of_scope",
        "entry-2": "found",
        "entry-3": "out_of_scope",
        "entry-4": "out_of_scope",
    }


def test_entries_that_were_not_open_in_the_window_are_left_out() -> None:
    result = compare(
        [feed_job(1)],
        [
            listed_job(1),
            listed_job(2),  # Stored, and closed before the window: not among the feed's.
            listed_job(3, stored=False, board_read=True),
        ],
        PREFS,
    )
    assert (result.estimate.n2, result.estimate.m, result.missed) == (1, 1, 0)
    assert result.not_on_board == 1
    assert result.states["entry-2"] == "closed_before"
    assert result.states["entry-3"] == "not_on_board"


def test_a_board_the_list_revealed_counts_for_the_list_alone() -> None:
    result = compare([feed_job(1), feed_job(2, own=False)], [listed_job(1), listed_job(2)], PREFS)
    assert (result.estimate.n1, result.estimate.n2, result.estimate.m) == (1, 2, 1)
    # It is stored, so it is no longer a concrete miss.
    assert (result.missed, result.states["entry-2"]) == (0, "found")
