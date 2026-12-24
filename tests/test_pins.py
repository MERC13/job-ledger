"""Values that cost money, or lose work, when they change by accident.

Moving code must leave every one of them alone. When a test here fails after a
deliberate change, read what the change costs before updating the value:

- ``matcher_version``: every open posting is decided again (SPEC.md, A17), unless
  only the profile's fingerprint changed (A139).
- ``rater_version``: every open match is rated again (A126), unless only the
  profile's fingerprint changed (A139).
- ``rough_version``: every job of the public list is scored again (A141), unless
  only the profile's fingerprint changed (A139).
- ``sources_key``: every shortlisted posting gets a new prep packet (A93).
- ``store_rule``: every board that the public list revealed counts as new.
- the profile's text and fingerprint: applications already drafted no longer match
  the resume they were drafted from. Nothing is decided or rated again (A139).
- the rubric: a part-finished set of labels is refused.

The values below come from invented inputs.
"""

from __future__ import annotations

import hashlib

from job_ledger.applying.application import apply_version
from job_ledger.boards.common import READ_VERSION
from job_ledger.matching.matcher import matcher_version
from job_ledger.matching.preferences import parse_preferences, preferences_fingerprint
from job_ledger.matching.profile import build_profile, profile_fingerprint
from job_ledger.matching.rating import rater_version
from job_ledger.matching.rough import rough_version
from job_ledger.owner.labels import rubric_fingerprint
from job_ledger.prep.packet import prep_version, sources_key
from job_ledger.public_list.revealed import store_rule
from test_profile import resume

MODEL = "claude-opus-5-5"
PREFERENCES = """
[search]
employment_types = ["internship"]
seasons = ["Summer 2000"]
[roles]
families = ["Example work"]
title_words = ["example"]
[locations]
country = "Example Land"
[work_authorization]
statement = "Example statement"
authorized_to_work_in_us = true
"""


def test_what_decides_a_posting_again() -> None:
    assert matcher_version(MODEL, "p1:abc", "f1:def").id == (
        "m1:85f75a45f7044ddf5628f7050ce8691912deddcfc1ce61ca88fe915383f11d7a"
    )


def test_what_rates_a_match_again() -> None:
    assert rater_version(MODEL, "p1:abc", "f1:def") == (
        "r1:5dbbd71d8303d4f8e9d1b64379c5bab710c530f0f23b1b3b390ae7eb7b56172d"
    )


def test_what_scores_the_lists_jobs_again() -> None:
    assert rough_version(MODEL, "p1:abc", "f1:def") == (
        "g1:a990a369cb0adf16ac21e6a23ce1b6a606f43b29959f420d40f2ad85c8c580ee"
    )


def test_what_prepares_a_packet_again() -> None:
    assert sources_key(["https://b.example.com/", "https://a.example.com/"]) == (
        "1a9888a270f0d184a9192cc5ac8fb77abf9a320ea4380951747dfb205cd2fd01"
    )


def test_what_a_stored_packet_or_application_says_it_was_made_by() -> None:
    assert prep_version(MODEL) == (
        "p1:b364aec03e3f2399b316ab3519134ec423a580d389a125360caf322abcbb6cd1"
    )
    assert apply_version(MODEL) == (
        "a1:e7a04f234ada0f72265fded653c2eaef5fcd2a5a51a83cb455ed75f360fa1dca"
    )


def test_what_reads_a_board_as_new() -> None:
    assert READ_VERSION == "1.1"
    assert store_rule(parse_preferences(PREFERENCES)).fingerprint == (
        "5a69c4c1ce3f2f82acfd5fed0b73c86b74570c0c118237c454be9e50f1493f21"
    )


def test_the_owners_words_are_read_as_before() -> None:
    assert preferences_fingerprint(parse_preferences(PREFERENCES)) == (
        "f1:d5da2a98fc9ba522f39b3cfb2c0d342ed252311be1f963af4a07734aed8162f7"
    )
    text = build_profile(resume()).text
    assert hashlib.sha256(text.encode()).hexdigest() == (
        "1b9cfab59e832824c06a2b23d4f40acb8f1b3596a913987cc818d1a519717264"
    )
    assert profile_fingerprint(text) == (
        "p1:1b9cfab59e832824c06a2b23d4f40acb8f1b3596a913987cc818d1a519717264"
    )


def test_what_the_labels_were_given_against() -> None:
    assert rubric_fingerprint() == (
        "54451534b4291507bc53681dc8fd57d3b058227377656782e53a24c2e157772d"
    )
