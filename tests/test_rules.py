"""The free rules that run before the model (SPEC.md A14 and A49). Postings are invented."""

from __future__ import annotations

import json

import pytest

from job_ledger.matching.preferences import Preferences, parse_preferences
from job_ledger.matching.rules import (
    PostingText,
    RuleName,
    country_of,
    first_failing_rule,
    in_preferred_area,
    rule_status,
    rules_hash,
)


def prefs(
    *,
    kinds: tuple[str, ...] = ("internship", "co-op"),
    seasons: tuple[str, ...] = ("Summer 2027", "Fall 2027"),
    title_words: tuple[str, ...] = (),
    country: str = "US",
) -> Preferences:
    roles = f"families = {json.dumps(['Software engineering'])}\n"
    if title_words:
        roles += f"title_words = {json.dumps(list(title_words))}\n"
    return parse_preferences(
        f"[search]\nemployment_types = {json.dumps(list(kinds))}\n"
        f"seasons = {json.dumps(list(seasons))}\n"
        f"[roles]\n{roles}"
        f"[locations]\ncountry = {json.dumps(country)}\n"
        '[locations.areas]\n"Example Bay" = ["Harbor City", "Port Example"]\n'
    )


STUDENT = prefs()


def rule(posting: PostingText, preferences: Preferences = STUDENT, **options: bool) -> str | None:
    hit = first_failing_rule(posting, preferences, **options)
    return None if hit is None else hit.rule


@pytest.mark.parametrize(
    "title",
    [
        "Software Engineering Intern", "Interns - Data", "Internship, Machine Learning",
        "Co-op: Platform", "Co op Analyst", "Coop Engineer", "Co\u2011op Engineer",
        "Apprentice Developer", "Student Researcher", "Undergraduate Researcher",
        "Undergrad Analyst", "University Recruiting: Engineer", "Campus Hire", "Summer Analyst",
        "Analyst, Fall 2027", "Fall Analyst", "Analyst (Summer  2027)", "PhD Research Scientist",
        "Ph.D. Researcher", "Ph D Fellow", "New Grad Engineer", "New-Grad Engineer",
        "New Graduate, Software", "Graduate Engineer", "AI Residency", "Research Fellow",
        "Fellowship Program", "Intern_Software Engineering", "SWE Intern_Summer 2027",
        "Intern2027", "Co\u2014op Engineer", "Co\u2212op Engineer",
    ],
)  # fmt: skip
def test_a_title_with_a_student_word_passes(title: str) -> None:
    assert rule(PostingText(title=title)) is None


@pytest.mark.parametrize(
    "title",
    [
        "Software Engineer", "Internal Tools Engineer", "International Sales Lead",
        "Graph Database Engineer", "Cooperative Systems Lead", "Summers Group Analyst",
        "Senior Staff Engineer", "Alpha Delta Analyst",
    ],
)  # fmt: skip
def test_a_title_without_one_is_not_a_student_role(title: str) -> None:
    assert rule(PostingText(title=title)) == RuleName.NOT_A_STUDENT_ROLE


def test_the_employment_type_and_the_description_can_let_a_posting_through() -> None:
    assert rule(PostingText(title="Engineer", employment_type="Internship")) is None
    assert rule(PostingText(title="Engineer", employment_type="Full-time")) == (
        RuleName.NOT_A_STUDENT_ROLE
    )
    for description in ("Join as an intern.", "This internship runs 12 weeks.", "A co-op term."):
        assert rule(PostingText(title="Engineer", description=description)) is None
    for description in (
        "Build internal tools.",
        "An international team.",
        "Co-operate with other teams; we never co-opt credit.",
        "Open to recent graduates and students.",
        "You will mentor interns.",
        "Ask us about our internships and co-ops.",
    ):
        posting = PostingText(title="Engineer", description=description)
        assert rule(posting) == RuleName.NOT_A_STUDENT_ROLE, description


def test_title_only_mode_reads_the_title_alone() -> None:
    posting = PostingText(
        title="Engineer", employment_type="Internship", description="An intern role.",
        location="London, UK",
    )  # fmt: skip
    assert rule(posting) == RuleName.OUTSIDE_COUNTRY
    assert rule(posting, title_only=True) == RuleName.NOT_A_STUDENT_ROLE
    # Only the A49 filter reads the title alone; the location rule still runs (SPEC.md 6.2).
    abroad = PostingText(title="Engineering Intern", location="London, UK")
    assert rule(abroad, title_only=True) == RuleName.OUTSIDE_COUNTRY
    assert (
        rule(PostingText(title="Engineering Intern", location="Austin, TX"), title_only=True)
        is None
    )


def test_the_filter_is_off_unless_every_employment_type_is_a_student_role() -> None:
    mixed = prefs(kinds=("internship", "full-time"))
    assert rule(PostingText(title="Software Engineer"), mixed) is None
    assert dict(rule_status(mixed))[RuleName.NOT_A_STUDENT_ROLE] is not None
    assert dict(rule_status(STUDENT))[RuleName.NOT_A_STUDENT_ROLE] is None


def test_the_terms_in_the_preferences_are_title_words() -> None:
    winter = prefs(seasons=("Winter 2028",))
    assert rule(PostingText(title="Analyst, Winter 2028"), winter) is None
    assert rule(PostingText(title="Winter Analyst"), winter) is None
    assert rule(PostingText(title="Analyst, Fall 2027"), winter) == RuleName.NOT_A_STUDENT_ROLE


def test_the_title_rule_needs_one_of_the_title_words_when_they_are_set() -> None:
    words = prefs(title_words=("engineer", "data scientist"))
    assert rule(PostingText(title="Software Engineer Intern"), words) is None
    assert rule(PostingText(title="Engineers Internship"), words) is None
    assert rule(PostingText(title="Data  Scientist Intern"), words) is None
    assert rule(PostingText(title="Product Manager Intern"), words) == (
        RuleName.TITLE_OUTSIDE_ROLES
    )
    assert rule(PostingText(title="Product Manager Intern")) is None
    # A title word also matches a longer word it begins.
    assert rule(PostingText(title="Engineering Intern"), words) is None
    assert dict(rule_status(STUDENT))[RuleName.TITLE_OUTSIDE_ROLES] == (
        "roles.title_words is not set"
    )


@pytest.mark.parametrize(
    ("locations", "outside"),
    [
        (("London, UK",), True),
        (("London, United Kingdom", "Toronto, Ontario, Canada"), True),
        (("Mexico City, Mexico",), True),
        (("Bengaluru, Karnataka, India",), True),
        (("Remote (Canada)",), True),
        (("Berlin, Germany", "Zurich, Switzerland"), True),
        (("London, UK", "New York, NY"), False),
        (("Remote",), False),
        ((), False),
        (("",), False),
        (("Albuquerque, New Mexico",), False),
        (("Atlanta, Georgia",), False),
        (("Tbilisi, Georgia",), False),
        (("Indianapolis, Indiana",), False),
        (("Manchester, New England",), False),
        (("US-Remote",), False),
        (("Remote - US or Canada",), False),
        (("Toronto, Canada; U.S.A.",), False),
        (("Paris, TX",), False),
        (("Berlin, DE",), False),
        (("London, uk",), False),
        (("Harbor City, Australia",), False),
        (("Mexico, NY",), False),
        # Shapes seen in real feeds on 2026-12-19 (place names only).
        (("Hong Kong, Hong Kong",), True),
        (("Remote - Ireland",), True),
        (("Amsterdam, North Holland, Netherlands",), True),
        (("Canada", "United Kingdom", "United States"), False),
        (("Amsterdam, NH",), False),
        (("Toronto, ON, CA",), False),
        (("US-CA-Menlo Park",), False),
        (("London - UK2",), False),
        (("Arkansas", "Louisiana", "Mississippi"), False),
        (("Costa Mesa, California, United States",), False),
        # One text that lists a place abroad and a place that is not.
        (("London, UK | SF",), False),
        (("London, UK or San Francisco",), False),
        (("Toronto, Canada or Seattle",), False),
        (("Berlin, Germany; Boston",), False),
        (("Remote (Canada / North America)",), False),
        (("London, UK / Paris, France",), True),
        # Names that only look like a country.
        (("New Britain",), False),
        (("La Canada Flintridge",), False),
        (("Poland OH",), False),
        (("Santa Fe, New-Mexico",), False),
    ],
)
def test_the_location_rule_fires_only_when_every_location_is_abroad(
    locations: tuple[str, ...], outside: bool
) -> None:
    posting = PostingText(title="Software Intern", locations=locations)
    assert (rule(posting) == RuleName.OUTSIDE_COUNTRY) is outside
    if len(locations) == 1:
        # The single location field is read the same way as the list.
        single = PostingText(title="Software Intern", location=locations[0])
        assert (rule(single) == RuleName.OUTSIDE_COUNTRY) is outside


def test_the_location_rule_is_off_for_a_country_it_does_not_know() -> None:
    narnia = prefs(country="Narnia")
    assert rule(PostingText(title="Intern", location="London, UK"), narnia) is None
    assert dict(rule_status(narnia))[RuleName.OUTSIDE_COUNTRY] is not None


def test_new_south_wales_is_not_wales() -> None:
    australia = prefs(country="Australia")
    assert rule(PostingText(title="Intern", location="Sydney, New South Wales"), australia) is None
    assert rule(PostingText(title="Intern", location="Cardiff, Wales"), australia) == (
        RuleName.OUTSIDE_COUNTRY
    )


def test_a_country_in_the_preferences_is_read_by_any_of_its_names() -> None:
    for name in ("US", "us", "USA", "United States", "United States of America", "U.S."):
        assert country_of(name) == "United States", name
    assert country_of("UK") == "United Kingdom"
    assert country_of("Canada") == "Canada"
    assert country_of("Narnia") is None
    uk = prefs(country="United Kingdom")
    assert rule(PostingText(title="Intern", location="London, UK"), uk) is None
    assert rule(PostingText(title="Intern", location="Austin, US"), uk) == (
        RuleName.OUTSIDE_COUNTRY
    )


def test_the_first_failing_rule_wins_in_a_fixed_order() -> None:
    words = prefs(title_words=("engineer",))
    posting = PostingText(title="Sales Lead", location="London, UK")
    assert rule(posting, words) == RuleName.NOT_A_STUDENT_ROLE
    assert rule(PostingText(title="Sales Intern", location="London, UK"), words) == (
        RuleName.TITLE_OUTSIDE_ROLES
    )
    hit = first_failing_rule(posting, words)
    assert hit is not None and hit.reason_category == "level" and len(hit.reason) < 200


def test_a_preferred_area_is_found_by_its_name_or_a_place_in_it() -> None:
    assert in_preferred_area(PostingText(title="Intern", location="Harbor City, CA"), STUDENT)
    assert in_preferred_area(
        PostingText(title="Intern", locations=("Remote", "Example Bay")), STUDENT
    )
    assert in_preferred_area(PostingText(title="Intern", location="port  example"), STUDENT)
    assert not in_preferred_area(PostingText(title="Intern", location="Harbor"), STUDENT)
    assert not in_preferred_area(PostingText(title="Intern"), STUDENT)
    # The same place name abroad is not the preferred area.
    assert not in_preferred_area(
        PostingText(title="Intern", location="Harbor City, Australia"), STUDENT
    )
    assert in_preferred_area(
        PostingText(title="Intern", location="Harbor City, Australia; Port Example, US"), STUDENT
    )


def test_the_rules_hash_changes_only_when_a_rule_does() -> None:
    # A deliberate change to a word list or reason updates this value, and
    # with it the matcher version: every open posting is decided again (A17).
    assert rules_hash() == rules_hash()
    assert rules_hash() == PINNED_RULES_HASH


PINNED_RULES_HASH = "r1:ca353656bb568cfc78e0e402ebe0565ead5e965d9234b4b1728b4739aef74c7c"
