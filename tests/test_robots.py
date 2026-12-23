"""robots.txt rules, checked against the examples and rules of RFC 9309.

Every robots.txt here is invented.
"""

from __future__ import annotations

import time

import pytest

from job_ledger.web.http import DEFAULT_USER_AGENT
from job_ledger.web.robots import ALLOW_ALL, RobotsPolicy, Rule, parse_robots, product_token

TOKEN = "job-board-reader"


def test_the_product_token_is_the_first_word_of_the_user_agent() -> None:
    assert product_token(DEFAULT_USER_AGENT) == TOKEN
    assert product_token("Example-Reader/2.1 (+notes)") == "example-reader"
    assert product_token("   ") == ""


def test_nothing_is_restricted_without_rules() -> None:
    assert ALLOW_ALL.allows("/anything")
    assert parse_robots("", TOKEN).allows("/v1/boards/x/jobs")
    assert parse_robots("# only a comment\n", TOKEN) == ALLOW_ALL


def test_the_star_group_applies_when_no_group_names_the_client() -> None:
    policy = parse_robots("User-agent: *\nDisallow: /private/\n", TOKEN)
    assert not policy.allows("/private/board")
    assert policy.allows("/v1/boards/x/jobs")


def test_a_group_that_names_the_client_replaces_the_star_group() -> None:
    text = (
        "User-agent: *\n"
        "Disallow: /\n"
        "\n"
        "User-agent: Job-Board-Reader/1.0\n"  # case and version do not matter
        "Disallow: /drafts/\n"
    )
    policy = parse_robots(text, TOKEN)
    assert policy.allows("/v1/boards/x/jobs")
    assert not policy.allows("/drafts/1")
    assert not parse_robots(text, "other-reader").allows("/v1/boards/x/jobs")


def test_groups_that_name_the_client_are_combined() -> None:
    # RFC 9309, section 2.2.1: groups for the same product token are merged.
    text = (
        "User-agent: job-board-reader\nDisallow: /a/\n\n"
        "User-agent: someone-else\nDisallow: /b/\n\n"
        "User-agent: job-board-reader\nDisallow: /c/\n"
    )
    policy = parse_robots(text, TOKEN)
    assert not policy.allows("/a/1")
    assert policy.allows("/b/1")
    assert not policy.allows("/c/1")


def test_consecutive_user_agent_lines_share_one_group() -> None:
    text = "User-agent: other\nUser-agent: job-board-reader\nDisallow: /x\n"
    assert not parse_robots(text, TOKEN).allows("/x")


def test_rules_before_any_user_agent_line_belong_to_no_group() -> None:
    assert parse_robots("Disallow: /\nUser-agent: *\nAllow: /\n", TOKEN).allows("/x")


def test_an_empty_disallow_allows_everything() -> None:
    assert parse_robots("User-agent: *\nDisallow:\n", TOKEN).allows("/x")


def test_the_longest_match_wins_and_allow_wins_a_tie() -> None:
    # RFC 9309, section 2.2.2.
    text = "User-agent: *\nDisallow: /v1/\nAllow: /v1/boards/\nDisallow: /v1/boards/secret\n"
    policy = parse_robots(text, TOKEN)
    assert not policy.allows("/v1/other")
    assert policy.allows("/v1/boards/x/jobs")
    assert not policy.allows("/v1/boards/secret-board")
    tie = parse_robots("User-agent: *\nDisallow: /page\nAllow: /page\n", TOKEN)
    assert tie.allows("/page")


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("/fish", "/fish.html", True),
        ("/fish", "/Fish.asp", False),
        ("/fish*", "/fishheads/yummy.html", True),
        ("/fish/", "/fish", False),
        ("/*.php", "/folder/filename.php?parameters", True),
        ("/*.php$", "/filename.php?parameters", False),
        ("/*.php$", "/folder/filename.php", True),
        ("/fish*.php", "/fishheads/catfish.php?parameters", True),
        ("/fish*.php", "/Fish.PHP", False),
        ("/v1/boards/*/jobs", "/v1/boards/exampleco/jobs?content=true", True),
    ],
)
def test_wildcards_and_end_anchors(pattern: str, path: str, matches: bool) -> None:
    assert Rule(False, pattern).matches(path) is matches


def test_escaped_and_plain_addresses_compare_equally() -> None:
    policy = RobotsPolicy((Rule(False, "/%7Ejoe/"), Rule(False, "/a%2fb")))
    assert not policy.allows("/~joe/index.html")
    assert not policy.allows("/a%2Fb"), "an escape for a reserved character stays one"
    assert policy.allows("/a/b")


def test_a_path_without_its_slash_is_read_from_the_root() -> None:
    assert not parse_robots("User-agent: *\nDisallow: /x\n", TOKEN).allows("x")


def test_the_longest_crawl_delay_of_the_chosen_groups_is_kept() -> None:
    text = (
        "User-agent: *\nCrawl-delay: 1\n\n"
        "User-agent: job-board-reader\nCrawl-delay: 3\nCrawl-delay: 2.5\nCrawl-delay: soon\n"
    )
    assert parse_robots(text, TOKEN).crawl_delay == 3.0
    assert parse_robots(text, "other").crawl_delay == 1.0
    assert parse_robots("User-agent: *\nCrawl-delay: -4\n", TOKEN).crawl_delay is None


def test_comments_spacing_and_odd_lines_are_tolerated() -> None:
    text = (
        "\ufeffUSER-AGENT : *   # every reader\r\n"
        "  disallow:/hidden # not this\r\n"
        "this line has no colon\r\n"
        "Sitemap: https://example.invalid/sitemap.xml\r\n"
    )
    policy = parse_robots(text, TOKEN)
    assert not policy.allows("/hidden/1")
    assert policy.allows("/shown")


def test_a_line_with_many_wildcards_is_matched_quickly() -> None:
    # A regular expression would backtrack for hours on this.
    rule = Rule(False, "/" + "*a" * 40 + "Z")
    started = time.perf_counter()
    assert not rule.matches("/" + "a" * 2000)
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("/a$", "/a", True),
        ("/a$", "/ab", False),
        ("/a$b", "/a$b", True),  # only a final $ is special
        ("*", "/anything", True),
        ("/a**b", "/a-x-b", True),
        ("/*/*/c", "/a/b/c/d", True),
        ("/*/*/c$", "/a/b/c/d", False),
        ("", "/x", True),
    ],
)
def test_wildcard_edge_cases(pattern: str, path: str, matches: bool) -> None:
    assert Rule(False, pattern).matches(path) is matches
