"""The hand labels against a real PostgreSQL, logged in as the owner's role (SPEC.md, 6.3)."""

from __future__ import annotations

import io
import random
import re
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

import scenario
from job_ledger import cli
from job_ledger.errors import ConfigError
from job_ledger.migrate import migrate
from job_ledger.owner import labels, owner
from job_ledger.storage.store import PgStore
from test_owner_pg import OWNER, login_allowed, scalar
from test_prep_pg import rows, run

pytestmark = pytest.mark.postgres
S = scenario.STORY_ID


@pytest.fixture
def conn(pg_conn: Any) -> Any:
    migrate(pg_conn)
    scenario.decision_story(PgStore(pg_conn))
    return pg_conn


def current(conn: Any) -> dict[str, tuple[str, str | None]]:
    return {
        row[0]: (row[1], row[2])
        for row in conn.execute(
            "select posting_id, outcome, decided_by from job_ledger.current_decisions"
        ).fetchall()
    }


def test_the_population_is_the_open_postings_with_a_current_decision(conn: Any) -> None:
    found = labels.population(conn)
    decisions = current(conn)
    decided = {name for name, (outcome, _) in decisions.items() if outcome != "not_decided"}
    assert {each.posting_id for each in found.decided} == decided
    assert found.size("match") == sum(outcome == "match" for outcome, _ in decisions.values())
    assert found.not_decided == len(decisions) - len(decided) > 0
    # A changed text or a closed posting leaves it.
    first, second = sorted(decided)[:2]
    conn.execute(
        "update job_ledger.postings set content_hash = 'x' where posting_id = %s", (first,)
    )
    assert first not in {each.posting_id for each in labels.population(conn).decided}
    assert labels.population(conn).not_decided == found.not_decided + 1
    conn.execute(
        "update job_ledger.postings set status = 'closed', closed_at = now() where posting_id = %s",
        (second,),
    )
    after = labels.population(conn)
    assert second not in {each.posting_id for each in after.decided}
    assert after.not_decided == found.not_decided + 1


def test_the_groups_follow_the_decisions(conn: Any) -> None:
    """A rule's reject, a model's reject and a match, and nothing of an older version."""
    row = conn.execute(
        "select decision_id, posting_id from job_ledger.current_decisions where outcome = 'match'"
        " order by posting_id"
    ).fetchall()
    copy = (
        "insert into job_ledger.decisions (posting_id, run_id, decided_at, content_hash,"
        " seen_event_id, matcher_version, outcome, decided_by, rule_name, reason_category, reason,"
        " api_call_id) select posting_id, run_id, decided_at, content_hash, seen_event_id,"
        " matcher_version, 'no_match', {by}, {rule}, 'other', 'Invented.', api_call_id"
        " from job_ledger.decisions where decision_id = %s"
    )
    conn.execute(copy.format(by="'rule'", rule="'outside_country'"), (row[0][0],))
    conn.execute(copy.format(by="'model'", rule="null"), (row[1][0],))
    groups = {each.posting_id: each.stratum for each in labels.population(conn).decided}
    assert groups[row[0][1]] == "rule_reject" and groups[row[1][1]] == "model_reject"
    assert set(groups.values()) == {"rule_reject", "model_reject", "match"}


def test_a_sample_keeps_what_the_matcher_read(conn: Any) -> None:
    drawn = labels.draw_set(conn, anyway=True, rng=random.Random(3))
    stored = rows(conn, "label_items", "position")
    assert len(stored) == drawn.items == drawn.matches + drawn.model_rejects + drawn.rule_rejects
    assert [row["position"] for row in stored] == list(range(1, drawn.items + 1))
    conn.execute("update job_ledger.postings set title = 'Changed later'")
    for each in labels.items_of(conn, drawn):
        assert set(each.shown) == {
            "company", "title", "location", "locations", "workplace_type", "employment_type",
            "description",
        }  # fmt: skip
        assert each.shown["title"] == "Software Engineering Intern"
        assert each.shown["locations"] == ["Harbor City, CA"]
        assert each.is_match is None
    assert conn.isolation_level is None


def test_a_draw_that_would_waste_labels_or_be_weak_needs_anyway(conn: Any) -> None:
    with pytest.raises(ConfigError, match=r"only \d open posting\(s\) are matches so far"):
        labels.draw_set(conn)
    assert scalar(conn, "select count(*) from job_ledger.label_sets") == 0
    scenario.label_story(conn)
    with pytest.raises(ConfigError, match=r"sample 1 has \d label\(s\)"):
        labels.draw_set(conn)
    again = labels.draw_set(conn, anyway=True)
    assert (again.label_set_id, again.labeled) == (2, 0)


def test_there_is_nothing_to_draw_before_the_first_decision(pg_conn: Any) -> None:
    migrate(pg_conn)
    with pytest.raises(ConfigError, match="no decisions to draw from"):
        labels.draw_set(pg_conn, anyway=True)


def test_other_rules_than_the_first_labels_are_refused(
    conn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = labels.draw_set(conn, anyway=True)
    first = labels.items_of(conn, drawn)[0]
    labels.save(conn, labels.replace(first, is_match=True))
    monkeypatch.setattr(labels, "RUBRIC", labels.RUBRIC + " Changed.")
    with pytest.raises(ConfigError, match="the labeling rules have changed"):
        labels.items_of(conn, drawn)


@pytest.mark.parametrize("table", ["label_sets", "label_items", "labels"])
def test_rows_are_never_changed_or_removed(conn: Any, table: str) -> None:
    scenario.label_story(conn)
    for statement in (
        f"update job_ledger.{table} set {table[:-1]}_id = default",
        f"delete from job_ledger.{table}",
        f"truncate job_ledger.{table} cascade",
    ):
        with pytest.raises(psycopg.errors.RestrictViolation, match="append-only"):
            conn.execute(statement)


def test_a_sample_and_its_labels_must_make_sense(conn: Any) -> None:
    drawn = labels.draw_set(conn, anyway=True)
    copy = (
        "insert into job_ledger.label_items (label_set_id, position, posting_id, decision_id,"
        " stratum, shown) select {set}, {position}, posting_id, decision_id, {stratum}, shown"
        " from job_ledger.label_items where position = 1"
    )
    for values, error in (
        # The same posting, or the same place, twice in one sample.
        (("label_set_id", "99", "stratum"), psycopg.errors.UniqueViolation),
        (("label_set_id", "0", "stratum"), psycopg.errors.CheckViolation),
        (("label_set_id", "99", "'maybe'"), psycopg.errors.CheckViolation),
    ):
        statement = copy.format(set=values[0], position=values[1], stratum=values[2])
        with pytest.raises(error):
            conn.execute(statement)
    first = labels.items_of(conn, drawn)[0].label_item_id
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "insert into job_ledger.labels (label_item_id, is_match, unsure, rubric_fp)"
            " values (%s, true, false, 'not a fingerprint')",
            (first,),
        )


def test_the_latest_answer_is_the_one_shown_again(conn: Any) -> None:
    drawn = labels.draw_set(conn, anyway=True)
    first = labels.items_of(conn, drawn)[0]
    for is_match, unsure in ((True, False), (False, True)):
        labels.save(conn, labels.replace(first, is_match=is_match, unsure=unsure))
    again = labels.items_of(conn, drawn)[0]
    assert (again.is_match, again.unsure) == (False, True)


# --- the commands, logged in as the owner's role ------------------------------------------


@pytest.fixture
def tool(conn: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with login_allowed(conn, OWNER) as url:
        monkeypatch.setenv(owner.URL_NAME, url)
        yield conn


def typed(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(text))


def test_from_the_draw_to_the_figures(
    tool: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code, _, err = run(capsys, "label")
    assert code == cli.EXIT_USAGE and "no sample is drawn yet: run label-sample first" in err
    code, _, err = run(capsys, "label-sample")
    assert code == cli.EXIT_USAGE and "add --anyway to draw a weaker sample" in err
    code, out, err = run(capsys, "label-sample", "--anyway")
    assert (code, err) == (cli.EXIT_OK, "")
    size = scalar(tool, "select count(*) from job_ledger.label_items")
    assert out.startswith(f"sample 1: {size} postings drawn from {size} matches, 0 rejected")

    typed(monkeypatch, "y\nq\n")
    code, out, err = run(capsys, "label")
    assert (code, err) == (cli.EXIT_OK, "")
    assert out.startswith("HOW TO LABEL")
    assert f"{size - 1} of {size} still to label: run label again to go on." in out
    # No decision, group, reason or figure is shown while labels are missing.
    reasons = [row["reason"] for row in rows(tool, "decisions", "decision_id") if row["reason"]]
    assert reasons
    code, waiting, _ = run(capsys, "accuracy")
    assert code == cli.EXIT_OK and waiting.startswith(f"1 of {size} postings are labeled.")
    for text in (out, waiting):
        assert not any(reason in text for reason in reasons)
        assert not re.search(r"model_reject|rule_reject|it said|Precision|Recall|\d%", text)

    typed(monkeypatch, "n?\n" * (size - 1))
    code, out, _ = run(capsys, "label")
    assert code == cli.EXIT_OK and f"All {size} postings are labeled: run accuracy." in out
    code, out, _ = run(capsys, "label")
    assert out == f"all {size} postings are labeled: run accuracy\n"
    code, out, err = run(capsys, "accuracy")
    assert (code, err) == (cli.EXIT_OK, "")
    assert f"1 of {size} labeled" in out and f"DISAGREE ({size - 1})" in out
    assert "you said no, unsure; it said match: " in out
    assert "OUT OF DATE" not in out


def test_ctrl_c_stops_like_q(
    tool: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(capsys, "label-sample", "--anyway")[0] == cli.EXIT_OK

    class Keys(io.StringIO):
        def readline(self, *args: Any) -> str:
            line = super().readline(*args)
            if not line:
                raise KeyboardInterrupt
            return line

    monkeypatch.setattr("sys.stdin", Keys("y\n"))
    code, out, err = run(capsys, "label")
    assert (code, err) == (cli.EXIT_OK, "") and "still to label" in out
    assert scalar(tool, "select count(*) from job_ledger.labels") == 1


def test_the_latest_answer_counts(
    tool: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(capsys, "label-sample", "--anyway")[0] == cli.EXIT_OK
    size = scalar(tool, "select count(*) from job_ledger.label_items")
    typed(monkeypatch, "n\nb\n" + "y\n" * size)
    assert run(capsys, "label")[0] == cli.EXIT_OK
    assert scalar(tool, "select count(*) from job_ledger.labels") == size + 1
    stored = labels.newest_set(tool)
    assert stored is not None and stored.is_finished
    assert all(each.is_match for each in labels.labeled_of(tool, stored))
    assert "DISAGREE (0)" in run(capsys, "accuracy")[1]


def test_labels_beside_decisions_are_refused_until_the_sample_is_finished(conn: Any) -> None:
    drawn = labels.draw_set(conn, anyway=True)
    with pytest.raises(ConfigError, match="its decisions stay hidden"):
        labels.labeled_of(conn, drawn)


def newer_version(conn: Any, **changed: str) -> None:
    """The newest decision's version again, but for one part, and a decision made with it."""
    parts = (
        "model", "effort", "instructions_hash", "rules_hash", "schema_hash",
        "profile_fingerprint", "preferences_fingerprint",
    )  # fmt: skip
    assert set(changed) < set(parts)
    values = ", ".join(f"'{changed[part]}'" if part in changed else part for part in parts)
    conn.execute(
        f"insert into job_ledger.matcher_versions select 'm1:newer', {values}, first_used_at"
        " from job_ledger.matcher_versions limit 1"
    )
    conn.execute(
        "insert into job_ledger.decisions (posting_id, run_id, decided_at, content_hash,"
        " seen_event_id, matcher_version, outcome, not_decided_cause)"
        " select posting_id, run_id, decided_at, content_hash, seen_event_id, 'm1:newer',"
        " 'not_decided', 'cap_reached' from job_ledger.decisions limit 1"
    )


def test_a_new_matcher_version_marks_the_figures(
    tool: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.label_story(tool)
    newer_version(tool, preferences_fingerprint="other")
    assert "OUT OF DATE" in run(capsys, "accuracy")[1]


def test_a_new_resume_does_not_mark_the_figures(
    tool: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.label_story(tool)
    newer_version(tool, profile_fingerprint="other")
    code, out, _ = run(capsys, "accuracy")
    assert code == cli.EXIT_OK and "HOW GOOD THE MATCHING IS" in out
    assert "OUT OF DATE" not in out


@pytest.mark.parametrize("part, kept", [("profile_fingerprint", True), ("rules_hash", False)])
def test_a_sample_draws_on_decisions_made_with_an_earlier_resume(
    conn: Any, part: str, kept: bool
) -> None:
    before = labels.population(conn)
    newer_version(conn, **{part: "other"})
    after = labels.population(conn)
    assert after.matcher_version == "m1:newer"
    # The posting of the new row is not decided by it; the rest keep what they had.
    assert len(before.decided) > 1
    assert len(after.decided) == (len(before.decided) - 1 if kept else 0)
