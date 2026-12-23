"""Sorting an application's questions (SPEC.md A26 and A27). Every question is invented."""

from __future__ import annotations

import pytest

from job_ledger.applying.questions import (
    CATEGORIES,
    CHOICE,
    CONTACT,
    DRAFT,
    FILE,
    LONG_TEXT,
    MAX_LABEL_CHARS,
    MAX_PASTED,
    NO_LABEL,
    PASTED,
    SELECT,
    SENSITIVE,
    TEXT,
    UPLOAD,
    WORK_AUTHORIZATION,
    category_of,
    make_question,
    pasted_questions,
    read_pasted,
)
from job_ledger.errors import ConfigError


@pytest.mark.parametrize(
    "label",
    [
        "What are your salary expectations?",
        "Desired compensation",
        "Expected hourly rate (USD)",
        "What gender do you identify with?",
        "Are you a protected veteran?",
        "Do you have a disability?",
        "How old are you?",
        "Have you ever been convicted of a felony?",
        "I certify that the information above is true.",
        "Do you agree to our privacy notice?",
        "Did you use AI tools to write this application?",
        "Have you used ChatGPT for this form?",
        "Are you bound by a non-compete?",
        "Please list two references.",
        "\u00bfCu\u00e1l es su salario deseado?",
        "What are your comp expectations?",
        "What is your expected CTC?",
        "What is your day rate?",
        "What is your minimum package?",
        "How much would you like to make?",
        "Are you at least 18 years old?",
        "Are you over 18?",
        "Are you 18 or older?",
        "How do you identify?",
        "Do you identify as a woman?",
        "Are you a member of a minority group?",
        "Self-identification survey",
        "Do you require any adjustments for the interview process?",
        "Do you have any special needs?",
        "Have you ever been charged with a crime?",
        "Are you bound by a restrictive covenant?",
        "Do you have a non\u2011solicitation clause?",
        "Are you related to anyone who works here?",
        "I confirm that the information provided is accurate and complete.",
        "Please enter your initials.",
        "Did you write these answers with the assistance of AI?",
        "Did ChatGPT write any part of this application?",
        "Was this answer AI-generated?",
        # A character that does not show, inside the word.
        "What sal\u200bary do you expect?",
        "What is your birth_date?",
        # Nothing to read, so nothing to guess an answer to.
        "",
        "???",
        "\x01",
        # Full-width letters read as the plain ones.
        "\uff33\uff41\uff4c\uff41\uff52\uff59",
    ],
)
def test_pay_demographic_and_legal_questions_are_never_drafted(label: str) -> None:
    for field_type in (TEXT, LONG_TEXT, SELECT, PASTED):
        assert category_of(label, field_type, required=True) == SENSITIVE


def test_a_question_in_a_script_the_rules_cannot_read_is_left_to_the_owner() -> None:
    label = "\u5e0c\u671b\u5e74\u53ce\u3092\u6559\u3048\u3066\u304f\u3060\u3055\u3044"
    assert category_of(label, TEXT) == category_of(label, PASTED) == SENSITIVE
    assert category_of(label, SELECT) == CHOICE


@pytest.mark.parametrize(
    "label",
    [
        "Are you legally authorized to work in the United States?",
        "Will you now or in the future require sponsorship?",
        "What is your visa type?",
        "Are you a U.S. citizen or permanent resident?",
        "Are you eligible to work in Canada?",
        "Are you legally eligible for employment in the United States?",
        "Are you authorized for employment in the United States?",
        "Do you have authorization to be lawfully employed here?",
        "Do you have the right-to-work in the UK?",
        "Do you have unrestricted work rights in Australia?",
        "Are you a U.S. person?",
        "Are you a US national?",
        "Which passport(s) do you hold?",
        "Can you legally work in this country?",
        "Can you work in the US without restrictions?",
        "Do you have a valid EAD?",
        "Are you on a J-1?",
        "Will you use OPT/CPT?",
        "Are you a refugee?",
    ],
)
def test_work_authorization_is_copied_and_never_drafted(label: str) -> None:
    for field_type in (TEXT, SELECT, PASTED):
        assert category_of(label, field_type) == WORK_AUTHORIZATION


@pytest.mark.parametrize(
    ("label", "field_type", "names", "required", "category"),
    [
        ("Describe a project you are proud of.", LONG_TEXT, (), True, DRAFT),
        ("Which programming languages have you used?", TEXT, (), False, DRAFT),
        (
            "Tell us about a website you built and what you learned from it.",
            PASTED,
            (),
            False,
            DRAFT,
        ),
        # Words that look like the owner's questions and are not.
        ("Where do you see yourself in five years?", LONG_TEXT, (), False, DRAFT),
        ("Why do you want to work in healthcare?", LONG_TEXT, (), False, DRAFT),
        ("Why did you opt for computer science?", LONG_TEXT, (), False, DRAFT),
        ("Describe an AI project you built.", LONG_TEXT, (), False, DRAFT),
        ("Please state why you want this role.", LONG_TEXT, (), False, DRAFT),
        ("LinkedIn profile", TEXT, (), False, CONTACT),
        ("Where do you currently live?", TEXT, (), False, CONTACT),
        ("First Name", TEXT, ("first_name",), True, CONTACT),
        ("Where are you based?", TEXT, ("location",), True, CONTACT),
        ("Resume/CV", FILE, ("resume", "resume_text"), True, UPLOAD),
        ("Transcript", FILE, (), False, UPLOAD),
        ("Cover Letter", FILE, ("cover_letter", "cover_letter_text"), False, UPLOAD),
        # A form that insists on a letter gets a draft (SPEC.md, section 3).
        ("Cover Letter", LONG_TEXT, ("cover_letter_text",), True, DRAFT),
        ("Cover letter", PASTED, (), False, DRAFT),
        ("Which office do you prefer?", SELECT, (), True, CHOICE),
    ],
)
def test_the_other_questions(
    label: str, field_type: str, names: tuple[str, ...], required: bool, category: str
) -> None:
    assert category_of(label, field_type, names=names, required=required) == category
    assert category in CATEGORIES


def test_a_long_label_is_cut_but_all_of_it_is_sorted() -> None:
    question = make_question("Tell us more. " * 200 + "What is your salary?", TEXT, required=False)
    assert len(question.label) == MAX_LABEL_CHARS
    assert question.category == SENSITIVE


def test_help_text_is_sorted_and_shown_with_the_label() -> None:
    asked = make_question(
        "Additional information",
        LONG_TEXT,
        required=False,
        detail="State your salary expectations\nand visa status.",
    )
    assert asked.category == SENSITIVE
    assert asked.label == (
        "Additional information (State your salary expectations and visa status.)"
    )
    plain = make_question("Anything else?", LONG_TEXT, required=False, detail=" ")
    assert (plain.label, plain.category) == ("Anything else?", DRAFT)


@pytest.mark.parametrize("label", ["", "\x01", "\ud800", " \n"])
def test_a_label_with_nothing_to_show_can_be_stored_and_is_the_owners(label: str) -> None:
    question = make_question(label, TEXT, required=True)
    assert (question.label, question.category) == (NO_LABEL, SENSITIVE)


def test_labels_are_one_line_that_the_database_can_store() -> None:
    question = make_question("A\x00 b\ud800\n c", SELECT, required=True, options=["x\x07", "y\nz"])
    assert (question.label, question.options) == ("A b c", ("x", "y z"))
    assert "A b c" not in repr(question)


def test_the_pasted_file_holds_one_question_a_line() -> None:
    labels = read_pasted("1. Why us?\n\n- What did you build?\r\n* Why us?\n12) 3 tools you know\n")
    assert labels == ("Why us?", "What did you build?", "3 tools you know")
    assert [item.field_type for item in pasted_questions(labels)] == [PASTED] * 3


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("\n \n", "has no question"),
        ("\n".join(f"Question {n}?" for n in range(MAX_PASTED + 1)), f"at most {MAX_PASTED}"),
        ("ok?\n" + "x" * (MAX_LABEL_CHARS + 1), "line 2 of the questions has more than"),
    ],
)
def test_a_pasted_file_that_cannot_be_used_says_why(text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        read_pasted(text)
