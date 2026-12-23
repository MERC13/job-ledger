"""An application on the laptop: its files, how it is shown, and its approval (SPEC.md 2.5).

``application ID`` writes three files the owner works with, under
``profile/applications/``, and prints what each sentence rests on.
``approve ID`` records the SHA-256 of those files as they are. What is
printed and written holds the profile, so it never goes to a log or a report.
Nothing here submits anything.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from job_ledger.applying.application import Fact
from job_ledger.applying.questions import (
    CHOICE,
    CONTACT,
    DRAFT,
    SENSITIVE,
    UPLOAD,
    WORK_AUTHORIZATION,
)
from job_ledger.claude.pricing import usd
from job_ledger.errors import ConfigError
from job_ledger.matching.preferences import Preferences
from job_ledger.owner.owner import Posting, name_of, when
from job_ledger.owner.packet_view import _line
from job_ledger.owner.tailor import Tailored

RESUME_FILE, PDF_FILE, ANSWERS_FILE = "resume.yaml", "resume.pdf", "answers.md"
FILES = (RESUME_FILE, PDF_FILE, ANSWERS_FILE)
# The hashes of the resume and the PDF made from it, to tell a stale or
# replaced PDF from the one the owner should look at.
RENDERED_FILE = "rendered.json"
# Marks text the owner still has to write or choose.
YOURS = "[YOURS]"
POLICY_LINE = 'Employer\'s rules on AI-assisted applications (link, or "none found"):'

_REQUEST = """
select r.request_id, r.requested_at, r.questions,
    exists (select 1 from job_ledger.application_packets k where k.request_id = r.request_id)
from job_ledger.application_requests r
where r.posting_id = %s
order by r.request_id desc
limit 1
"""
_INSERT_REQUEST = """
insert into job_ledger.application_requests (posting_id, questions) values (%s, %s)
"""
_APPLICATIONS = """
select application_id, made_at, profile_fp, model, status, not_made_cause, calls, cost_usd,
    questions_from, questions_error, bullets, check_cause
from job_ledger.application_packets
where posting_id = %s
order by application_id desc
"""
_QUESTIONS = """
select position, label, required, field_type, options, category, outcome, sentences
from job_ledger.application_questions
where application_id = %s
order by position
"""
_APPROVALS = """
select sha256, approved_at from job_ledger.application_approvals
where application_id = %s
order by approval_id
"""
_INSERT_APPROVAL = """
insert into job_ledger.application_approvals (application_id, sha256) values (%s, %s)
returning approved_at
"""

CAUSES = {
    "posting_closed": "the posting had closed",
    "no_posting_text": "the posting has no stored description",
    "cap_reached": "it alone could cost more than APPLY_RUN_CAP_USD allows for one run",
    "model_refused": "the model refused",
    "output_cut_off": "the model's answer was cut off",
    "output_invalid": "the model's answer could not be read",
}
REASONS = {
    "without_fact": "it names no line of your profile",
    "unknown_fact": "it names a line your profile does not have",
    "number_not_in_facts": "a number, date or amount in it is not in the lines it names",
    "name_not_in_facts": "a name or tool in it is not in the lines it names",
    "too_long": "it is longer than a sentence may be",
    "not_supported": "the second pass found it not supported",
    "not_checked": "the second pass gave no usable answer for it",
}
_LEFT = {
    SENSITIVE: "a pay, demographic, health or legal question, never drafted",
    CONTACT: "a contact detail or link",
    UPLOAD: "an upload",
    CHOICE: "a choice from a list",
}


@dataclass(frozen=True)
class StoredApplication:
    """One application as its rows hold it."""

    row: Mapping[str, Any] = field(repr=False)
    questions: Sequence[Mapping[str, Any]] = field(repr=False)
    approvals: Sequence[tuple[str, datetime]]

    @property
    def application_id(self) -> int:
        return int(self.row["application_id"])


@dataclass(frozen=True)
class ApplicationState:
    # The latest application that was made.
    shown: StoredApplication | None
    # A later one that was not, or the latest when none was made: (when, cause).
    failure: tuple[datetime, str] | None
    queued: bool


def queued_request(conn: psycopg.Connection, posting_id: str) -> tuple[Any, ...] | None:
    """The latest request, if the daily run has still to answer it."""
    row = conn.execute(_REQUEST, (posting_id,)).fetchone()
    return None if row is None or row[3] else tuple(row)


def ask(conn: psycopg.Connection, posting_id: str, questions: Sequence[str] | None) -> None:
    conn.execute(
        _INSERT_REQUEST, (posting_id, None if questions is None else Jsonb(list(questions)))
    )


def load(conn: psycopg.Connection, posting_id: str) -> ApplicationState:
    queued = queued_request(conn, posting_id) is not None
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_APPLICATIONS, (posting_id,)).fetchall()
        made = next((row for row in rows if row["status"] == "made"), None)
        failure = None
        if rows and rows[0]["status"] != "made":
            failure = (rows[0]["made_at"], rows[0]["not_made_cause"])
        if made is None:
            return ApplicationState(None, failure, queued)
        number = made["application_id"]
        questions = cursor.execute(_QUESTIONS, (number,)).fetchall()
    approvals = [(row[0], row[1]) for row in conn.execute(_APPROVALS, (number,)).fetchall()]
    return ApplicationState(StoredApplication(made, questions, approvals), failure, queued)


def record_approval(conn: psycopg.Connection, application_id: int, sha256: str) -> datetime:
    row = conn.execute(_INSERT_APPROVAL, (application_id, sha256)).fetchone()
    assert row is not None
    return row[0]


def folder_for(base: Path, posting_id: str, application_id: int) -> Path:
    """Each application's own folder, so a new one never touches an edited file."""
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", posting_id).strip("-")[:80]
    return base / f"{name}-{application_id}"


# --- the answers file ------------------------------------------------------------


def kept_text(question: Mapping[str, Any]) -> str:
    return " ".join(item["text"] for item in question["sentences"] if item["rejected"] is None)


def answers_text(
    posting: Posting, stored: StoredApplication, preferences: Preferences | None
) -> str:
    """The file the owner edits: every question, with a checked draft or a mark to fill in."""
    lines = [
        f"# Answers: {_line(posting.title)}, {_line(posting.company)}",
        "",
        f"Drafts of application {stored.application_id}, {when(stored.row['made_at'])}. Edit them, "
        "then run the approve command. You submit the application yourself.",
        "",
        f"{POLICY_LINE} {YOURS}",
    ]
    if not stored.questions:
        lines += ["", _no_questions(stored.row)]
    for question in stored.questions:
        need = " (required)" if question["required"] else ""
        lines += ["", f"## {question['position']}. {_line(question['label'])}{need}", ""]
        lines += _answer(question, preferences)
    return "\n".join(lines) + "\n"


def _answer(question: Mapping[str, Any], preferences: Preferences | None) -> list[str]:
    category = question["category"]
    if category == DRAFT:
        text = kept_text(question)
        if text:
            return [text]
        if question["outcome"] == SENSITIVE:
            return [f"{YOURS} the model left it as a sensitive question"]
        if question["outcome"] == "rejected":
            return [f"{YOURS} no drafted sentence passed the checks"]
        return [f"{YOURS} your profile holds no fact that answers it"]
    lines = [f"{YOURS} {_LEFT.get(category, 'work authorization, copied from your preferences')}"]
    if category == WORK_AUTHORIZATION:
        lines += _work_authorization(preferences)
    lines += [f"- option: {_line(option)}" for option in question["options"]]
    return lines


def _work_authorization(preferences: Preferences | None) -> list[str]:
    """The preferences' own words, copied and never generated (A26)."""
    stated = {} if preferences is None else preferences.data.get("work_authorization", {})
    if not stated:
        return ["(your preferences state nothing about it)"]
    lines = []
    if "statement" in stated:
        lines.append(stated["statement"])
    for key, value in stated.items():
        if key != "statement":
            lines.append(f"- {key} = {'true' if value else 'false'}")
    return lines


def _no_questions(row: Mapping[str, Any]) -> str:
    error = row["questions_error"]
    if error is None:
        return "The form asks no question."
    if error == "no_public_form":
        why = "This job board does not publish its form."
    else:
        why = f"The form could not be read ({error.replace('_', ' ')})."
    return (
        f"{why} To have answers drafted, put the form's questions in a text file, one a line, "
        "and run draft ID --questions FILE."
    )


# --- the approval ----------------------------------------------------------------


def files_digest(folder: Path) -> tuple[str, dict[str, str]]:
    """The SHA-256 of the application's files as they are, and of each one.

    The first is the hash of a list of "<hash>  <name>" lines, as sha256sum
    writes them, so the owner can check it with standard tools.
    """
    hashes = {}
    for name in FILES:
        path = folder / name
        try:
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            raise ConfigError(
                f"{path.as_posix()} is missing or cannot be read; run the application command first"
            ) from None
    listing = "".join(f"{digest}  {name}\n" for name, digest in hashes.items())
    return hashlib.sha256(listing.encode("utf-8")).hexdigest(), hashes


def record_rendered(folder: Path, hashes: Mapping[str, str]) -> None:
    (folder / RENDERED_FILE).write_text(
        json.dumps(dict(hashes), indent=2) + "\n", encoding="utf-8", newline="\n"
    )


@dataclass(frozen=True)
class PdfState:
    exists: bool
    # The PDF is the one this tool made, untouched since.
    is_ours: bool
    # It was made from the resume as it is now.
    is_current: bool


def pdf_state(folder: Path) -> PdfState:
    """Whether the PDF was made from ``resume.yaml`` as it is, by hash and not by time."""
    try:
        made = json.loads((folder / RENDERED_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        made = {}
    if not isinstance(made, dict):
        made = {}

    def same(name: str) -> bool:
        try:
            digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        except OSError:
            return False
        return digest == made.get(name)

    ours = same(PDF_FILE)
    return PdfState((folder / PDF_FILE).exists(), ours, ours and same(RESUME_FILE))


def marks_left(answers: str) -> int:
    """How many places in the answers file still wait for the owner."""
    return answers.count(YOURS)


# --- what is printed ---------------------------------------------------------------


def render(posting: Posting, state: ApplicationState) -> str:
    """Whether there is an application, and what is still to come."""
    lines = [name_of(posting)]
    if state.shown is None:
        lines.append("no application yet")
    if state.queued:
        lines.append(
            "a newer request is queued: the next daily run answers it"
            if state.shown
            else "it is queued: the next daily run makes it, if it fits the limits"
        )
    elif state.shown is None and state.failure is None:
        lines.append("none is queued: ask for one with the draft command")
    if state.failure is not None:
        moment, cause = state.failure
        lines.append(
            f"the latest one was not made ({when(moment)}): {CAUSES[cause]}. To try again, use "
            "the draft command"
        )
    return "\n".join(lines) + "\n"


def details(
    stored: StoredApplication,
    facts: Sequence[Fact] | None,
    tailored: Tailored | None,
    folder: Path,
) -> str:
    """Every line kept, every sentence with the lines it rests on, and the receipt.

    Without the resume the application was made from, its lines are only numbers.
    """
    row = stored.row
    lines = [
        "",
        f"Application {stored.application_id}, {when(row['made_at'])}, model {row['model']}",
        f"Files: {folder.as_posix()}",
        "",
    ]
    if tailored is None:
        lines += [
            "RESUME: your resume has changed since this application was made, so the lines below",
            "are numbers of the older version, and the files in the folder are used as they are",
        ]
    else:
        chosen = "" if row["bullets"] else "; no line was chosen, so it is your whole resume"
        lines += [
            f"RESUME: {len(tailored.kept)} lines kept, copied word for word{chosen}",
            *(_fact(facts, number) for number in tailored.kept),
            "",
            f"LEFT OUT ({len(tailored.left_out)})",
            *([_fact(facts, number) for number in tailored.left_out] or ["none"]),
        ]
    drafted = [item for item in stored.questions if item["outcome"] == "drafted"]
    lines += ["", f"DRAFTED ANSWERS ({len(drafted)})"]
    for question in drafted:
        lines.append(f"{question['position']}. {_line(question['label'])}")
        for sentence in question["sentences"]:
            if sentence["rejected"] is None:
                lines.append(f"   {_line(sentence['text'])}")
                lines += [f"     rests on {_fact(facts, number)}" for number in sentence["facts"]]
    if not drafted:
        lines.append("none")
    yours = [item for item in stored.questions if item["outcome"] != "drafted"]
    lines += ["", f"YOURS TO ANSWER ({len(yours)})"]
    lines += [f"{item['position']}. {_line(item['label'])}: {_why(item)}" for item in yours]
    if not stored.questions:
        lines.append(_no_questions(row))
    elif not yours:
        lines.append("none")
    rejected = [
        (item["position"], sentence)
        for item in stored.questions
        for sentence in item["sentences"]
        if sentence["rejected"] is not None
    ]
    lines += ["", f"REJECTED SENTENCES ({len(rejected)}), not in the answers file"]
    for position, sentence in rejected:
        note = f" ({_line(sentence['note'])})" if sentence["note"] else ""
        lines.append(f"- question {position}, {REASONS[sentence['rejected']]}{note}:")
        lines.append(f"  {_line(sentence['text'])}")
    if not rejected:
        lines.append("none")
    lines += ["", "RECEIPT", *_receipt(stored)]
    lines += [
        "",
        "Before you apply: check this employer's rules on AI-assisted applications, and put the",
        f"link in {ANSWERS_FILE}. Read and edit the files, then run approve. Nothing was submitted:",
        "you do that yourself, and then run applied.",
    ]
    return "\n".join(lines) + "\n"


def _fact(facts: Sequence[Fact] | None, number: int) -> str:
    if facts is None:
        return f"line {number}"
    fact = facts[number - 1]
    return f"{'  ' if fact.entry is not None else ''}{number}. {_line(fact.text)}"


def _why(question: Mapping[str, Any]) -> str:
    if question["category"] == WORK_AUTHORIZATION:
        return "work authorization, copied from your preferences for you to choose"
    if question["category"] == DRAFT:
        return {
            "no_fact": "your profile holds no fact that answers it",
            "sensitive": "the model left it as a sensitive question",
            "rejected": "no drafted sentence passed the checks",
        }[question["outcome"]]
    return _LEFT[question["category"]]


def _receipt(stored: StoredApplication) -> list[str]:
    row = stored.row
    sentences = [sentence for item in stored.questions for sentence in item["sentences"]]
    rejected = Counter(sentence["rejected"] for sentence in sentences)
    reasons = ", ".join(
        f"{count} {name.replace('_', ' ')}" for name, count in rejected.items() if name is not None
    )
    source = {
        "greenhouse": "the posting's public form",
        "owner": "your questions file",
        "none": "none",
    }[row["questions_from"]]
    lines = [
        f"Questions: {len(stored.questions)}, from {source}",
        f"Sentences written by the model: {len(sentences)}, {rejected[None]} kept, "
        f"{len(sentences) - rejected[None]} rejected" + (f" ({reasons})" if reasons else ""),
        f"Claude: {row['calls']} calls, ${usd(Decimal(row['cost_usd']))}, {row['model']}",
    ]
    if row["check_cause"] is not None:
        lines.append(f"Second pass: not usable, because {CAUSES[row['check_cause']]}")
    lines += [f"Approved {when(moment)}: {digest}" for digest, moment in stored.approvals]
    return lines
