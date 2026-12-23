"""The preferences file: what it may hold, and what its fingerprint depends on.

All values are invented.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from job_ledger.errors import ConfigError
from job_ledger.matching.preferences import (
    parse_preferences,
    preferences_fingerprint,
    prompt_view,
    read_preferences,
)

FULL = """
# Invented preferences for tests.
[search]
employment_types = ["internship", "co-op"]
seasons = ["Summer 2027", "Fall 2027"]

[roles]
families = ["Software engineering", "Data science"]

[education]
degree_level = "bachelor's"
degree = "B.S. in Example Studies"
expected_graduation = "May 2029"

[locations]
country = "US"
preferred = ["Example Bay"]
anywhere_in_country_ok = true
remote_ok = true
hybrid_ok = false

[locations.areas]
"Example Bay" = ["Harbor City", "Port Example"]

[work_authorization]
statement = "Invented statement"
authorized_to_work_in_us = true
requires_sponsorship_now_or_in_future = false
us_citizen = false
"""


def test_a_full_file_parses() -> None:
    prefs = parse_preferences(FULL)
    assert prefs.employment_types == ("internship", "co-op")
    assert prefs.seasons == ("Summer 2027", "Fall 2027")
    assert prefs.families == ("Software engineering", "Data science")
    assert prefs.title_words == ()
    assert prefs.country == "US"
    assert prefs.preferred == ("Example Bay",)
    assert prefs.areas == {"Example Bay": ("Harbor City", "Port Example")}
    assert prefs.student_only
    assert "Invented statement" not in repr(prefs)


def test_reading_a_file_strips_a_byte_order_mark(tmp_path: Path) -> None:
    path = tmp_path / "preferences.toml"
    path.write_bytes(b"\xef\xbb\xbf" + FULL.encode("utf-8"))
    assert read_preferences(path).country == "US"


@pytest.mark.parametrize(
    ("kinds", "student_only"),
    [
        (["internship", "co-op"], True),
        (["Intern", "Co_op", "apprenticeship", "CO OP"], True),
        (["internship", "full-time"], False),
        (["new grad"], False),
    ],
)
def test_student_only_means_every_employment_type_is_a_student_role(
    kinds: list[str], student_only: bool
) -> None:
    text = FULL.replace(
        'employment_types = ["internship", "co-op"]', f"employment_types = {json.dumps(kinds)}"
    )
    assert parse_preferences(text).student_only is student_only


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (("[search]", "[serch]"), "does not know: serch"),
        (("hybrid_ok = false", "hybrid_ok = false\nnearby_ok = true"), "locations.nearby_ok"),
        (("hybrid_ok = false", 'hybrid_ok = "no"'), "locations.hybrid_ok must be true or false"),
        (('country = "US"', "country = 1"), "locations.country must be text"),
        (('country = "US"', 'country = " "'), "locations.country must be text"),
        (('preferred = ["Example Bay"]', 'preferred = "Example Bay"'), "locations.preferred"),
        (('"Example Bay" = ["Harbor City", "Port Example"]', '"Example Bay" = "Harbor City"'),
         "locations.areas"),
        (('employment_types = ["internship", "co-op"]', "employment_types = []"), "is empty"),
        (('families = ["Software engineering", "Data science"]', ""), "need roles.families"),
        (('families = ["Software engineering", "Data science"]', "families = []"),
         "roles.families is empty"),
        (("[roles]", "[other_roles]"), "does not know: other_roles"),
        (("seasons = [", "seasons = = ["), r"not valid TOML \(at line \d+, column \d+\)"),
    ],
)  # fmt: skip
def test_wrong_files_are_refused_naming_the_key_only(change: tuple[str, str], message: str) -> None:
    old, new = change
    assert old in FULL
    with pytest.raises(ConfigError, match=message) as caught:
        parse_preferences(FULL.replace(old, new, 1))
    for value in ("Example Bay", "Harbor City", "Summer 2027", "internship"):
        assert value not in str(caught.value)


def test_a_table_that_is_a_value_is_refused() -> None:
    with pytest.raises(ConfigError, match="search must be a table"):
        parse_preferences('search = "internship"\n')


def test_the_fingerprint_ignores_comments_and_order_and_follows_every_value() -> None:
    base = preferences_fingerprint(parse_preferences(FULL))
    assert base.startswith("f1:")
    reordered = FULL.replace(
        "remote_ok = true\nhybrid_ok = false", "hybrid_ok = false  # moved\nremote_ok = true"
    )
    assert preferences_fingerprint(parse_preferences(reordered)) == base
    for old, new in (
        ("Fall 2027", "Spring 2028"),
        ("us_citizen = false", "us_citizen = true"),
        ("Port Example", "Port Sample"),
    ):
        assert preferences_fingerprint(parse_preferences(FULL.replace(old, new))) != base


def test_the_model_reads_every_value_but_the_title_words_and_the_statement() -> None:
    text = FULL.replace("[education]", 'title_words = ["engineer"]\n\n[education]')
    view = json.loads(prompt_view(parse_preferences(text)))
    assert "title_words" not in view["roles"]
    assert "statement" not in view["work_authorization"]
    assert view["work_authorization"]["us_citizen"] is False
    assert view["locations"]["areas"] == {"Example Bay": ["Harbor City", "Port Example"]}
    assert view["search"]["seasons"] == ["Summer 2027", "Fall 2027"]
    assert prompt_view(parse_preferences(text)) == prompt_view(parse_preferences(text))
