"""Applications in a real PostgreSQL: what is stored, and the owner's three commands.

The same story runs against the in-memory store (test_drafts.py), so the two
cannot drift apart. These tests need TEST_DATABASE_URL. Every posting, resume
line and answer here is invented.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
import yaml

import job_ledger
import scenario
from fakes import FakeClaude, MemoryStore
from job_ledger import cli
from job_ledger.applying import application as asks
from job_ledger.applying import drafts
from job_ledger.applying import questions as sorting
from job_ledger.applying.drafts import ApplicationRow
from job_ledger.models import FetchError
from job_ledger.owner import application_view as view
from job_ledger.owner import owner, tailor
from job_ledger.storage.connection import row_fields
from job_ledger.storage.store import PgStore
from scenario import PASTED, FakeForms, draft_once, draft_reply
from test_owner_pg import OWNER, login_allowed, scalar
from test_prep_pg import Desk, desk, rows, run

pytestmark = pytest.mark.postgres
S = scenario.STORY_ID
__all__ = ["desk"]


def ask(told: Desk, posting_id: str, questions: Any = None) -> None:
    view.ask(told.conn, posting_id, questions)


@pytest.fixture
def told(desk: Desk) -> Desk:
    """The application story, stored."""
    scenario.application_story(desk.store, desk.mark, lambda *asked: ask(desk, *asked))
    return desk


def in_memory() -> ApplicationRow:
    store = MemoryStore()
    scenario.application_story(store, store.mark, store.ask)
    ((_, application),) = store.applications
    return application


# --- storage -------------------------------------------------------------------------


def test_postgresql_stores_the_application_the_memory_store_was_given(told: Desk) -> None:
    expected = in_memory()
    (packet,) = rows(told.conn, "application_packets", "application_id")
    for name, value in row_fields(expected).items():
        if name not in ("questions", "bullets"):
            assert packet["cost_usd" if name == "cost" else name] == value, name
    assert (packet["status"], packet["run_id"]) == ("made", 1)
    assert tuple(packet["bullets"]) == expected.bullets
    stored = rows(told.conn, "application_questions", "position")
    assert len(stored) == len(expected.questions) == len(PASTED)
    for row, item in zip(stored, expected.questions, strict=True):
        assert (row["position"], row["outcome"]) == (item.position, item.outcome)
        for name in ("label", "required", "field_type", "category"):
            assert row[name] == getattr(item.question, name), name
        assert row["sentences"] == [
            {**row_fields(sentence), "facts": list(sentence.facts)} for sentence in item.sentences
        ]
    purposes = "select array_agg(distinct purpose) from job_ledger.api_calls"
    assert scalar(told.conn, purposes) == ["applying"]
    assert scalar(told.conn, "select sum(cost_usd) from job_ledger.api_calls") == expected.cost


def test_the_requests_are_the_same_in_both_stores(desk: Desk) -> None:
    def script(store: Any, mark: Any, request: Any) -> list[Any]:
        seen: list[Any] = []

        def look(*steps: Any) -> Any:
            def before() -> None:
                for step, *values in steps:
                    step(*values)
                seen.append(store.application_requests())

            return before

        days = (
            ((mark, S[1], "shortlisted"), (request, S[1], None)),
            ((mark, S[2], "shortlisted"), (request, S[2], PASTED[:1]), (request, S[3], None)),
            ((request, S[1], PASTED[:1]), (mark, S[2], "dismissed"), (mark, S[3], "applied")),
            ((mark, S[1], "interested"), (mark, S[3], "oa_todo")),
        )
        for day, steps in enumerate(days):
            draft_once(
                store,
                FakeClaude([draft_reply()] * 3),
                FakeForms(),
                day=day,
                before=look(*steps),
                postings=[scenario.intern(n) for n in (1, 2, 3)],
            )
        return seen

    memory = MemoryStore()
    expected = script(memory, memory.mark, memory.ask)
    found = script(desk.store, desk.mark, lambda *asked: ask(desk, *asked))
    assert found == expected
    assert [[item.posting_id for item in day] for day in expected] == [
        [S[1]],
        [S[1], S[2]],
        [S[3], S[1]],
        [S[1]],
    ]


def test_an_application_is_stored_whole_or_not_at_all(told: Desk) -> None:
    import dataclasses

    ask(told, S[1])
    good = in_memory()
    twice = dataclasses.replace(good, request_id=2, questions=(good.questions[0],) * 2)
    with pytest.raises(drafts.RowRefused, match=r"^UniqueViolation$"):
        told.store.record_application(1, twice)
    assert scalar(told.conn, "select count(*) from job_ledger.application_packets") == 1
    # One request, one answer.
    with pytest.raises(drafts.RowRefused, match=r"^UniqueViolation$"):
        told.store.record_application(1, good)


def test_a_resume_kept_whole_and_the_oddest_labels_can_be_stored(told: Desk) -> None:
    import dataclasses

    ask(told, S[1])
    labels = ("", "\x01", "\ud800", "x" * 3_000, "\U0001f600" * 1_500)
    odd = tuple(
        drafts.QuestionRow(number, sorting.make_question(label, "textarea", required=False), "left")
        for number, label in enumerate(labels, start=1)
        if sorting.make_question(label, "textarea", required=False).category != "draft"
    )
    assert len(odd) >= 3
    row = dataclasses.replace(in_memory(), request_id=2, bullets=(), questions=odd)
    told.store.record_application(1, row)
    stored = rows(told.conn, "application_packets", "application_id")[-1]
    assert (stored["status"], stored["bullets"]) == ("made", [])


def test_a_refused_row_says_only_what_kind_of_error_it_was(told: Desk) -> None:
    import dataclasses

    ask(told, S[1])
    good = in_memory()
    unstorable = dataclasses.replace(good.questions[0].question, label="SENTINEL\x00")
    row = dataclasses.replace(
        good,
        request_id=2,
        questions=(dataclasses.replace(good.questions[0], question=unstorable),),
    )
    with pytest.raises(drafts.RowRefused) as caught:
        told.store.record_application(1, row)
    assert "SENTINEL" not in str(caught.value) and caught.value.__cause__ is None
    # The connection still works, and nothing of the row was kept.
    assert scalar(told.conn, "select count(*) from job_ledger.application_packets") == 1


def _allowed(conn: Any, table: str, column: str) -> set[str]:
    """The texts a column's CHECK lists."""
    (definition,) = conn.execute(
        "select string_agg(pg_get_constraintdef(oid), ' ') from pg_constraint"
        " where conrelid = %s::regclass and contype = 'c'"
        " and conkey = (select array_agg(attnum) from pg_attribute"
        "  where attrelid = conrelid and attname = %s)",
        (f"job_ledger.{table}", column),
    ).fetchone()
    return set(re.findall(r"'([a-z_]+)'::text", definition))


def test_the_database_allows_exactly_the_codes_the_code_writes(told: Desk) -> None:
    packets, items = "application_packets", "application_questions"
    assert _allowed(told.conn, packets, "not_made_cause") == set(drafts.NOT_MADE_CAUSES)
    assert _allowed(told.conn, packets, "questions_error") == set(drafts.FORM_ERRORS)
    assert _allowed(told.conn, packets, "questions_from") == {
        drafts.FROM_FORM,
        drafts.FROM_OWNER,
        drafts.FROM_NOWHERE,
    }
    assert _allowed(told.conn, items, "category") == set(sorting.CATEGORIES)
    assert _allowed(told.conn, items, "field_type") == set(sorting.FIELD_TYPES)
    assert _allowed(told.conn, items, "outcome") == set(drafts.OUTCOMES)
    # Every code has words for the owner.
    assert set(view.CAUSES) == set(drafts.NOT_MADE_CAUSES)
    assert set(view.REASONS) == set(asks.REJECT_REASONS)


def test_rows_are_never_changed_or_removed(told: Desk) -> None:
    view.record_approval(told.conn, 1, "ab" * 32)
    for table, column in (
        ("application_requests", "posting_id"),
        ("application_packets", "model"),
        ("application_questions", "label"),
        ("application_approvals", "sha256"),
    ):
        for statement in (
            f"update job_ledger.{table} set {column} = {column}",
            f"delete from job_ledger.{table}",
            f"truncate job_ledger.{table} cascade",
        ):
            with pytest.raises(psycopg.errors.RestrictViolation, match="append-only"):
                told.conn.execute(statement)


_ANSWER = """'[{"text": "I am paid well.", "facts": [1], "rejected": null, "note": null}]'"""


@pytest.mark.parametrize(
    ("category", "outcome", "sentences"),
    [
        *[(name, "drafted", _ANSWER) for name in sorting.CATEGORIES if name != "draft"],
        ("sensitive", "left", _ANSWER),
        ("sensitive", "no_fact", "'[]'"),
        ("draft", "left", "'[]'"),
        ("draft", "drafted", "'[]'"),
        ("draft", "no_fact", _ANSWER),
    ],
)
def test_the_database_refuses_an_answer_to_a_question_that_is_the_owners(
    told: Desk, category: str, outcome: str, sentences: str
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        told.conn.execute(
            "insert into job_ledger.application_questions (application_id, position, label,"
            " required, field_type, category, outcome, sentences)"
            f" values (1, 9, 'Invented?', false, 'pasted', %s, %s, {sentences})",
            (category, outcome),
        )


@pytest.mark.parametrize(
    "questions", ["[]", "{}", '["ok", 3]', '"one"', "[" + ",".join(['"q"'] * 31) + "]"]
)
def test_the_database_refuses_pasted_questions_the_tool_would_not_send(
    told: Desk, questions: str
) -> None:
    with pytest.raises(psycopg.Error):
        told.conn.execute(
            "insert into job_ledger.application_requests (posting_id, questions) values (%s, %s)",
            (S[1], questions),
        )


# --- The owner's commands, logged in as the owner role ----------------------------------


@pytest.fixture
def tool(told: Desk, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Desk]:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "profile").mkdir()
    write_resume(scenario.APPLY_RESUME)
    preferences = scenario.STORY_PREFERENCES + (
        '[work_authorization]\nstatement = "I am an invented citizen."\n'
        "authorized_to_work_in_us = true\n"
    )
    Path("profile/preferences.toml").write_text(preferences, encoding="utf-8")
    with login_allowed(told.conn, OWNER) as url:
        monkeypatch.setenv(owner.URL_NAME, url)
        yield told


@pytest.fixture
def rendered(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Stand in for RenderCV, which test_tailor.py runs for real."""
    made: list[Path] = []

    def render(source: Path, target: Path, photos: Path | None = None) -> dict[str, str]:
        assert photos == Path("profile")
        made.append(target)
        target.write_bytes(b"%PDF-" + hashlib.sha256(source.read_bytes()).digest())
        return {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (source, target)
        }

    monkeypatch.setattr(tailor, "render_pdf", render)
    return made


def write_resume(data: Any, path: str = "profile/resume.yaml") -> None:
    Path(path).write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


FOLDER = Path("profile/applications/greenhouse-storyco-1-1")


def test_draft_queues_a_request_once(
    tool: Desk, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    count = "select count(*) from job_ledger.application_requests"
    code, out, err = run(capsys, "draft", S[2])
    assert (code, scalar(tool.conn, count)) == (cli.EXIT_USAGE, 1)
    assert "shortlist this posting first" in err
    tool.mark(S[2], "shortlisted")
    code, out, err = run(capsys, "draft", S[2])
    assert (code, err, scalar(tool.conn, count)) == (cli.EXIT_OK, "", 2)
    assert "asked for: the next daily run" in out
    code, out, _ = run(capsys, "draft", S[2])
    assert (code, scalar(tool.conn, count)) == (cli.EXIT_OK, 2)
    assert "already asked for" in out and "nothing was written" in out
    # Other questions are another request.
    file = tmp_path / "questions.txt"
    file.write_text("1. Why us?\n2. What did you build?\n", encoding="utf-8")
    code, out, _ = run(capsys, "draft", S[2], "--questions", str(file))
    assert (code, scalar(tool.conn, count)) == (cli.EXIT_OK, 3)
    assert "with the 2 question(s) of your file" in out
    assert tool.store.application_requests()[-1].pasted == ("Why us?", "What did you build?")
    # An answered request may be made again.
    code, _, _ = run(capsys, "draft", S[1])
    assert (code, scalar(tool.conn, count)) == (cli.EXIT_OK, 4)


def test_draft_refuses_a_questions_file_it_cannot_use(
    tool: Desk, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    empty = tmp_path / "empty.txt"
    empty.write_text("\n", encoding="utf-8")
    for path, message in ((empty, "has no question"), (tmp_path / "none.txt", "does not exist")):
        code, _, err = run(capsys, "draft", S[1], "--questions", str(path))
        assert code == cli.EXIT_USAGE and message in err


def test_application_writes_the_files_and_shows_what_each_sentence_rests_on(
    tool: Desk, capsys: pytest.CaptureFixture[str], rendered: list[Path]
) -> None:
    code, out, err = run(capsys, "application", S[1])
    assert (code, err) == (cli.EXIT_OK, "")
    assert sorted(path.name for path in FOLDER.iterdir()) == sorted(
        [*view.FILES, view.RENDERED_FILE]
    )
    made = yaml.safe_load((FOLDER / "resume.yaml").read_text(encoding="utf-8"))
    assert made["cv"]["sections"]["Experience"][0]["highlights"] == [
        "Cut report time by 40%",
        "Built a *nightly* job in Python that read 12 tables",
    ]
    answers = (FOLDER / "answers.md").read_text(encoding="utf-8")
    kept = "At Sample Labs, I built a nightly job in Python that read 12 tables."
    assert kept in answers and kept in out
    assert "I am an invented citizen." in answers
    assert "- authorized_to_work_in_us = true" in answers
    # Every other question is marked for the owner, and so is the employer's policy.
    assert answers.count(view.YOURS) == 4
    for rejected in ("60%", "Kubernetes", "I led the reporting work."):
        assert rejected not in answers and rejected in out
    for line in (
        "     rests on   5. Built a nightly job in Python that read 12 tables",
        "LEFT OUT (4)",
        "REJECTED SENTENCES (4), not in the answers file",
        "Sentences written by the model: 5, 1 kept, 4 rejected (",
        "2. What is your expected salary?: a pay, demographic, health or legal question, never "
        "drafted",
        "Nothing was submitted:",
        "rendered profile/applications/greenhouse-storyco-1-1/resume.pdf",
    ):
        assert line in out, line


def test_application_never_overwrites_an_edit_and_renders_a_newer_resume(
    tool: Desk, capsys: pytest.CaptureFixture[str], rendered: list[Path]
) -> None:
    run(capsys, "application", S[1])
    _, out, _ = run(capsys, "application", S[1])
    assert len(rendered) == 1 and "kept your edited" not in out
    (FOLDER / "answers.md").write_text("Mine.\n", encoding="utf-8")
    source = FOLDER / "resume.yaml"
    source.write_text(source.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
    # An old time does not hide an edit: the files are told apart by what they hold.
    os.utime(source, (1, 1))
    _, out, _ = run(capsys, "application", S[1])
    assert "kept your edited answers.md" in out and "kept your edited resume.yaml" in out
    assert (FOLDER / "answers.md").read_text(encoding="utf-8") == "Mine.\n"
    assert len(rendered) == 2
    # Nor is a PDF of the owner's own replaced.
    (FOLDER / "resume.pdf").write_bytes(b"%PDF-mine")
    _, out, _ = run(capsys, "application", S[1])
    assert "kept your own resume.pdf" in out and len(rendered) == 2
    assert (FOLDER / "resume.pdf").read_bytes() == b"%PDF-mine"
    (FOLDER / "resume.pdf").unlink()
    _, out, _ = run(capsys, "application", S[1])
    assert "rendered profile/applications" in out and len(rendered) == 3


def test_a_correction_in_both_resumes_can_be_approved(
    tool: Desk, capsys: pytest.CaptureFixture[str], rendered: list[Path]
) -> None:
    """What approve asks for is enough: no new draft has to be paid for."""
    run(capsys, "application", S[1])
    for path in (FOLDER / "resume.yaml", Path("profile/resume.yaml")):
        text = path.read_text(encoding="utf-8")
        assert text.count("by 40%") == 1
        path.write_text(text.replace("by 40%", "by 41%"), encoding="utf-8")
        code, _, err = run(capsys, "approve", S[1])
        assert code == cli.EXIT_USAGE
        assert ("not word for word" in err) == (path.parent == FOLDER)
        assert "was made before resume.yaml was changed: run the application command" in err
    code, out, err = run(capsys, "application", S[1])
    assert (code, err) == (cli.EXIT_OK, "")
    assert "your resume has changed since this application was made" in out
    assert "     rests on line 5" in out and "rendered profile/applications" in out
    code, out, _ = run(capsys, "approve", S[1])
    assert code == cli.EXIT_OK and "approved application 1" in out


def test_application_refuses_a_resume_that_changed_since(
    tool: Desk, capsys: pytest.CaptureFixture[str], rendered: list[Path]
) -> None:
    import copy

    changed = copy.deepcopy(scenario.APPLY_RESUME)
    changed["cv"]["sections"]["Projects"][0]["highlights"].insert(0, "New line")
    write_resume(changed)
    code, _, err = run(capsys, "application", S[1])
    assert code == cli.EXIT_USAGE and "another version of your resume" in err
    assert not FOLDER.exists() and rendered == []


def test_application_says_what_is_queued_and_what_was_not_made(
    tool: Desk, capsys: pytest.CaptureFixture[str], rendered: list[Path]
) -> None:
    code, out, _ = run(capsys, "application", S[2])
    assert code == cli.EXIT_OK and "none is queued: ask for one with the draft command" in out
    tool.mark(S[2], "shortlisted")
    ask(tool, S[2], PASTED[:1])
    _, out, _ = run(capsys, "application", S[2])
    assert "it is queued: the next daily run makes it" in out
    ask(tool, S[1])
    refused = FakeClaude([_refusal()] * 2)
    draft_once(tool.store, refused, day=1)
    _, out, _ = run(capsys, "application", S[2])
    assert "the latest one was not made" in out and "the model refused" in out
    # An earlier application is still shown, with the later failure.
    _, out, _ = run(capsys, "application", S[1])
    assert "the model refused" in out and "Application 1," in out


def _refusal() -> Any:
    from fakes import model_reply

    return model_reply(stop_reason="refusal")


def test_application_explains_a_form_that_was_not_read(
    tool: Desk, capsys: pytest.CaptureFixture[str], rendered: list[Path]
) -> None:
    from job_ledger.models import ErrorKind

    ask(tool, S[1])
    forms = FakeForms({"1": FetchError(ErrorKind.BLOCKED, "Invented.", 403)})
    draft_once(tool.store, FakeClaude([draft_reply()]), forms, day=1)
    code, out, _ = run(capsys, "application", S[1])
    assert code == cli.EXIT_OK
    assert "The form could not be read (blocked)." in out
    answers = Path("profile/applications/greenhouse-storyco-1-2/answers.md")
    assert "run draft ID --questions FILE" in answers.read_text(encoding="utf-8")


def test_approve_records_the_hash_of_the_files_as_they_are(
    tool: Desk, capsys: pytest.CaptureFixture[str], rendered: list[Path]
) -> None:
    code, _, err = run(capsys, "approve", S[1])
    assert code == cli.EXIT_USAGE and "run the application command first" in err
    run(capsys, "application", S[1])
    code, out, err = run(capsys, "approve", S[1])
    assert code == cli.EXIT_OK
    listing = "".join(
        f"{hashlib.sha256((FOLDER / name).read_bytes()).hexdigest()}  {name}\n"
        for name in view.FILES
    )
    digest = hashlib.sha256(listing.encode()).hexdigest()
    assert scalar(tool.conn, "select sha256 from job_ledger.application_approvals") == digest
    assert digest in out and "Nothing was submitted." in out
    assert "answers.md still has 4 place(s) marked [YOURS]" in err
    _, out, _ = run(capsys, "approve", S[1])
    assert "already approved" in out
    # An edited answer is another approval, and both are kept.
    (FOLDER / "answers.md").write_text("Mine.\n", encoding="utf-8")
    code, out, err = run(capsys, "approve", S[1])
    assert (code, err) == (cli.EXIT_OK, "")
    assert scalar(tool.conn, "select count(*) from job_ledger.application_approvals") == 2
    _, out, _ = run(capsys, "application", S[1])
    assert len(re.findall(r"^Approved .+: [0-9a-f]{64}$", out, re.M)) == 2


def test_approve_refuses_an_invented_line_and_a_stale_pdf(
    tool: Desk, capsys: pytest.CaptureFixture[str], rendered: list[Path]
) -> None:
    run(capsys, "application", S[1])
    source = FOLDER / "resume.yaml"
    honest = source.read_bytes()
    source.write_bytes(honest.replace(b"by 40%", b"by 90%"))
    code, _, err = run(capsys, "approve", S[1])
    assert code == cli.EXIT_USAGE
    assert "not word for word in profile/resume.yaml (section 2, entry 1)" in err
    source.write_bytes(honest + b"# edited\n")
    os.utime(source, (1, 1))
    code, _, err = run(capsys, "approve", S[1])
    assert code == cli.EXIT_USAGE and "was made before resume.yaml was changed" in err
    source.write_bytes(honest)
    pdf = (FOLDER / "resume.pdf").read_bytes()
    (FOLDER / "resume.pdf").write_bytes(b"%PDF-another")
    code, _, err = run(capsys, "approve", S[1])
    assert code == cli.EXIT_USAGE and "is not the one made from resume.yaml: delete it" in err
    (FOLDER / "resume.pdf").write_bytes(pdf)
    # A file that cannot be read stops it before anything is recorded.
    (FOLDER / "answers.md").write_text("Mine.\n", encoding="utf-16")
    code, _, err = run(capsys, "approve", S[1])
    assert code == cli.EXIT_USAGE and "answers" in err
    assert scalar(tool.conn, "select count(*) from job_ledger.application_approvals") == 0
    (FOLDER / "answers.md").write_text("Mine.\n", encoding="utf-8")
    assert run(capsys, "approve", S[1])[0] == cli.EXIT_OK


def test_no_command_can_submit(tool: Desk) -> None:
    """The owner role can write only the two new tables, and no code sends a form."""
    files = sorted(Path(job_ledger.__file__).parent.rglob("*.py"))
    assert len(files) > 50
    for file in files:
        text = file.read_text(encoding="utf-8")
        assert not re.search(r"\.(post|put|patch)\(|[\"']POST[\"']", text), file.name
    assert isinstance(tool.store, PgStore)
