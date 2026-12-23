"""Turning a job-board link into a company-list entry. Every link here is invented."""

from __future__ import annotations

import tomllib

import pytest

from job_ledger.boards.company_list import parse_boards
from job_ledger.boards.links import BoardLink, LinkError, board_from_link, entry_text
from job_ledger.errors import ConfigError


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        # Greenhouse: the board, a posting, the embed and the API itself.
        ("https://boards.greenhouse.io/exampleco", BoardLink("greenhouse", "exampleco")),
        ("boards.greenhouse.io/exampleco/jobs/4000001", BoardLink("greenhouse", "exampleco")),
        (
            "https://job-boards.greenhouse.io/exampleco/jobs/4000001?gh_src=abc",
            BoardLink("greenhouse", "exampleco"),
        ),
        (
            "https://boards.greenhouse.io/embed/job_board?for=exampleco&b=https://example.com",
            BoardLink("greenhouse", "exampleco"),
        ),
        (
            "https://boards.greenhouse.io/embed/job_app?for=exampleco&token=4000001",
            BoardLink("greenhouse", "exampleco"),
        ),
        (
            "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs?content=true",
            BoardLink("greenhouse", "exampleco"),
        ),
        # Lever, global and EU.
        ("https://jobs.lever.co/ExampleCo", BoardLink("lever", "ExampleCo")),
        (
            "https://jobs.lever.co/exampleco/11111111-aaaa-4bbb-8ccc-000000000001/apply",
            BoardLink("lever", "exampleco"),
        ),
        ("https://jobs.eu.lever.co/exampleco", BoardLink("lever", "exampleco", "eu")),
        (
            "https://api.eu.lever.co/v0/postings/exampleco?mode=json",
            BoardLink("lever", "exampleco", "eu"),
        ),
        # Ashby.
        ("https://jobs.ashbyhq.com/Example%20Co", BoardLink("ashby", "Example Co")),
        (
            "https://jobs.ashbyhq.com/exampleco/22222222-aaaa-4bbb-8ccc-000000000001/application",
            BoardLink("ashby", "exampleco"),
        ),
        (
            "https://api.ashbyhq.com/posting-api/job-board/exampleco?includeCompensation=true",
            BoardLink("ashby", "exampleco"),
        ),
        # Odd spellings of the address.
        ("  HTTPS://Boards.Greenhouse.IO./exampleco  ", BoardLink("greenhouse", "exampleco")),
        ("http://jobs.lever.co/exampleco", BoardLink("lever", "exampleco")),
    ],
)
def test_links_to_systems_that_are_read(link: str, expected: BoardLink) -> None:
    found = board_from_link(link)
    assert found == expected
    assert found.supported


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        (
            "https://exampleco.wd5.myworkdayjobs.com/en-US/External/job/Springfield/Engineer_R1",
            BoardLink("workday", "exampleco"),
        ),
        (
            "https://wd3.myworkdaysite.com/recruiting/exampleco/Careers",
            BoardLink("workday", "exampleco"),
        ),
        (
            "https://jobs.smartrecruiters.com/ExampleCo/743999-engineer",
            BoardLink("smartrecruiters", "ExampleCo"),
        ),
        ("https://apply.workable.com/exampleco/j/ABC123/", BoardLink("workable", "exampleco")),
        ("https://exampleco.bamboohr.com/careers/12", BoardLink("bamboohr", "exampleco")),
        ("https://careers-exampleco.icims.com/jobs/1/job", BoardLink("icims", "careers-exampleco")),
        ("https://jobs.gem.com/exampleco", BoardLink("gem", "exampleco")),
        (
            "https://career4.successfactors.com/career?company=ExampleCo&career_job_req_id=1",
            BoardLink("successfactors", "ExampleCo"),
        ),
    ],
)
def test_links_to_systems_not_read_yet_still_give_an_entry(link: str, expected: BoardLink) -> None:
    found = board_from_link(link)
    assert found == expected
    assert not found.supported


@pytest.mark.parametrize(
    "link",
    [
        "https://www.linkedin.com/jobs/view/1",
        "https://careers.example.com/jobs",
        "https://boards.greenhouse.io/",
        "https://boards.greenhouse.io/embed/job_board",
        "https://jobs.lever.co",
        "https://api.lever.co/v1/postings/exampleco",
        "https://www.myworkdayjobs.com/",
        "https://wd5.myworkdayjobs.com/en-US/External",
        "https://apply.workable.com/j/ABC123DEF0",
        "https://jobs.smartrecruiters.com/oneclick-ui/company/",
        "not a link at all",
        "https://[::1",
    ],
)
def test_links_that_do_not_name_a_board_are_refused(link: str) -> None:
    with pytest.raises(LinkError):
        board_from_link(link)


def test_a_company_page_that_embeds_a_board_is_explained() -> None:
    with pytest.raises(LinkError, match="application form"):
        board_from_link("https://careers.example.com/open-roles?gh_jid=4000001")


def test_greenhouse_eu_boards_are_refused_for_now() -> None:
    with pytest.raises(LinkError, match="EU"):
        board_from_link("https://job-boards.eu.greenhouse.io/exampleco")


def test_an_entry_is_valid_toml_that_the_company_list_accepts() -> None:
    company = 'Odd "Name" \\ Co, Ltd'
    text = entry_text(BoardLink("lever", "odd-name.co", "eu"), company)
    data = tomllib.loads(text)
    assert data == {
        "board": [{"company": company, "ats": "lever", "token": "odd-name.co", "region": "eu"}]
    }
    (board,) = parse_boards(data)
    assert (board.company, board.region) == (company, "eu")


def test_a_token_the_company_list_would_refuse_is_refused_now() -> None:
    with pytest.raises(ConfigError, match="token"):
        entry_text(board_from_link("https://jobs.lever.co/a%22b"), "Example Co")


def test_an_entry_for_a_system_not_read_yet_says_so() -> None:
    text = entry_text(BoardLink("workday", "exampleco"), "Example Co")
    assert text.startswith('# workday is not read yet: reported every run as "not covered".\n')
    assert "region" not in text
    assert tomllib.loads(text)["board"][0]["ats"] == "workday"


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        (
            "https://jobs.smartrecruiters.com/oneclick-ui/company/ExampleCo/publication/abc",
            BoardLink("smartrecruiters", "ExampleCo"),
        ),
        (
            "https://jobs.jobvite.com/careers/exampleco/job/oAbC123",
            BoardLink("jobvite", "exampleco"),
        ),
        ("https://jobs.jobvite.com/exampleco/job/oAbC123", BoardLink("jobvite", "exampleco")),
    ],
)
def test_fixed_address_parts_before_the_name_are_skipped(link: str, expected: BoardLink) -> None:
    assert board_from_link(link) == expected


@pytest.mark.parametrize(
    "link",
    [
        "boards.greenhouse.io/embed/job_board?for=exampleco&b=https://example.com",
        "jobs.lever.co/exampleco?lever-source=https://example.com",
        "boards.greenhouse.io/exampleco/jobs/1?gh_src=https://example.com",
    ],
)
def test_a_link_without_a_scheme_may_carry_a_url_in_its_query(link: str) -> None:
    assert board_from_link(link).token == "exampleco"
