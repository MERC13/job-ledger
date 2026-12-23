"""The code check of a sentence against the lines it names (SPEC.md A25). Every line is invented."""

from __future__ import annotations

import pytest

from job_ledger.applying.grounding import Missing, missing_from

LINES = [
    "Data Intern, Sample Labs, 2026-05 to 2026-08",
    "Built a nightly job in Python that read 12 tables",
    "Cut report time by 40%",
    "Mapped thirty trails with PostgreSQL and C++",
]
MORE = [
    "BA Statistics, Example State University, Expected May 2029",
    "Won 2nd place of 45 teams at a campus hackathon, 2026-05-14",
    "Built a chatbot with GPT-4 on Python 3, stored in S3 and served by Node.js",
    "Reduced latency from 1.2s to 300ms and raised $2.5k",
    "Processed 10,000 rows a day for two years",
    "Doubled the test coverage of a full-stack CI/CD pipeline",
    "Graded homework for CS 61A",
]


@pytest.mark.parametrize(
    "sentence",
    [
        "At Sample Labs, I built a nightly job in Python that read 12 tables.",
        "I cut report time by 40 percent.",
        "I cut report time by forty percent.",
        "In May 2026 I started at Sample Labs.",
        "I worked there from 2026-05 to 2026-08.",
        "In the summer of 2026 I worked at Sample Labs, from May to Aug 2026.",
        "I read twelve tables and mapped 30 trails.",
        "My Python-based job read the tables.",
        "I'm the person who built Sample Labs' nightly job.",
        "I may use Postgres and C++ again.",
        "Built a nightly job.",
        "While I was a data intern, I cut report time.",
        "I built one of the jobs. It read 12 tables.",
        "Currently, I excel at Python and react to a failed job at once.",
    ],
)
def test_a_sentence_that_its_lines_hold_passes(sentence: str) -> None:
    assert missing_from(sentence, LINES) == Missing()


@pytest.mark.parametrize(
    "sentence",
    [
        "I study for a bachelor's degree in Statistics at Example State University.",
        "My team placed second out of 45 teams.",
        "On May 14, 2026, my team won second place.",
        "I built a chatbot with GPT-4, and stored it in S3.",
        "I used Python 3 and Node.",
        "I reduced latency from 1.2 seconds to 300 milliseconds.",
        "I raised $2,500.",
        "I processed 10k rows a day for 2 years.",
        "I processed ten thousand rows a day.",
        "I made the coverage of a full-stack pipeline twice as high.",
        "I worked on CI and CD.",
    ],
)
def test_the_same_amount_or_name_in_other_words_passes(sentence: str) -> None:
    assert missing_from(sentence, MORE) == Missing()


@pytest.mark.parametrize(
    ("sentence", "found"),
    [
        ("I cut report time by 60%.", "60%"),
        ("I cut report time in half.", "half"),
        ("I doubled the speed.", "doubled"),
        ("I read 12,000 tables.", "12,000"),
        ("I read 1.2 tables.", "1.2"),
        ("I read thirteen tables.", "thirteen"),
        ("I read dozens of tables.", "dozens"),
        # The 5 of 2026-05 is a month, not a count.
        ("I led 5 people.", "5"),
        ("I started in 2025-05.", "2025-05"),
        ("I started there in June.", "June"),
        ("I started there in june.", "june"),
        ("I built it over the winter.", "winter"),
        ("I placed third.", "third"),
        # Joined words, one amount a part.
        ("I led a five-person team.", "five"),
        ("I worked there for twenty-five weeks.", "twenty-five weeks"),
        ("I made it a 3-day job.", "3-day"),
        ("I cut report time by a quarter.", "quarter"),
        ("I brought a tenfold speedup.", "tenfold"),
        ("I read a trillion tables.", "trillion"),
        ("I read one hundred tables.", "one hundred"),
        # The right number with the wrong unit.
        ("I cut report time by 40.", "40"),
        ("I saved $40.", "$40"),
        ("I made it 40x faster.", "40x"),
        ("I mapped 30% of the trails.", "30%"),
        ("I have 12 years of experience.", "12 years"),
        ("I have thirty months of experience.", "thirty months"),
        ("I read 12 million tables.", "12 million"),
        ("I read 12k tables.", "12k"),
    ],
)
def test_an_amount_or_date_that_is_not_in_the_lines_is_found(sentence: str, found: str) -> None:
    assert missing_from(sentence, LINES).amounts == (found,)


@pytest.mark.parametrize(
    ("sentence", "found"),
    [
        # Digits of a name, a version or a day count nothing.
        ("I built four chatbots.", "four"),
        ("I led a team of three.", "three"),
        ("I led 3 people.", "3"),
        ("I trained 14 people.", "14"),
        ("I came in first place.", "first"),
        ("I led two people.", "two"),
        ("I built it in 300 days.", "300 days"),
        ("I tripled the test coverage.", "tripled"),
        ("I had a 2.5 average.", "2.5"),
        ("I led 61 people.", "61"),
    ],
)
def test_a_number_that_is_part_of_something_else_is_no_count(sentence: str, found: str) -> None:
    assert missing_from(sentence, MORE).amounts == (found,)


@pytest.mark.parametrize(
    ("sentence", "found"),
    [
        ("I built it at Google.", "Google"),
        ("I built it at google.", "google"),
        ("I built a job in python and docker.", "docker"),
        ("Kubernetes ran my job.", "Kubernetes"),
        ("Leading the team, I cut report time.", "Leading"),
        ("I wrote it in C#.", "C#"),
        ("I used an s3 bucket.", "s3"),
        ("I used GPT-4.", "GPT-4"),
        # Written with full-width letters.
        ("I built it at \uff27\uff4f\uff4f\uff47\uff4c\uff45.", "Google"),
        ("I built it with Node.js.", "Node.js"),
        ("I built a docker-based job.", "docker-based"),
        ("I built a typescript/python job.", "typescript/python"),
        ("I wrote it in Python/React.", "Python/React"),
        ("I have a master's degree.", "master"),
        ("I have an MBA.", "MBA"),
        ("I made reports in excel.", "excel"),
    ],
)
def test_a_name_or_tool_that_is_not_in_the_lines_is_found(sentence: str, found: str) -> None:
    assert missing_from(sentence, LINES) == Missing((), (found,))


def test_a_model_name_with_another_number_is_another_model() -> None:
    assert missing_from("I built a chatbot with GPT-5.", MORE).names == ("GPT-5",)
    assert missing_from("I used Python 4.", MORE).amounts == ("4",)


def test_a_first_word_in_small_letters_is_checked_too() -> None:
    line = ["Built a nightly job in Python"]
    assert missing_from("nightly job built in Python", line) == Missing()
    assert missing_from("helmfile ran a nightly job", line).names == ("helmfile",)


def test_a_text_without_a_word_holds_nothing() -> None:
    assert missing_from("...", ["-", ""]) == missing_from("", []) == Missing()


def test_an_amount_does_not_join_the_next_line() -> None:
    assert missing_from("I waited 12 days.", ["Read 12", "days of work"]).amounts == ("12 days",)


def test_every_amount_and_name_is_named_once() -> None:
    sentence = "I cut it by 60%, then 60%, at Google and Google."
    assert missing_from(sentence, LINES) == Missing(("60%",), ("Google",))
