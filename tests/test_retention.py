"""Removing old posting text (SPEC.md A32) with the in-memory store, and the prune-text
command. The same stories run against PostgreSQL in test_retention_pg.py."""

from __future__ import annotations

import contextlib
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from fakes import FakeSource, MemoryStore
from job_ledger import cli
from job_ledger.boards import Validator
from job_ledger.cli import database as cli_database
from job_ledger.cli import wiring
from job_ledger.maintenance import retention
from job_ledger.maintenance.retention import (
    MB,
    PRUNE_CAP,
    TEXT_KEPT_FOR,
    RemovedTexts,
    StorageSizes,
    prune_text,
)
from job_ledger.storage.connection import RunInProgress
from job_ledger.storage.decisions import RemovedTextError
from retention_story import (
    DROP,
    GONE,
    KEEP,
    NAMES,
    cap_story,
    day,
    hold_story,
    job,
    memory_state,
    posting_id,
    read,
    story,
    unsupported_story,
)

K1, K2, K3 = (posting_id(KEEP, name) for name in ("k1", "k2", "k3"))
D1, D2, D3 = (posting_id(DROP, name) for name in ("d1", "d2", "d3"))
G1 = posting_id(GONE, "g1")


def text_of(name: str) -> str:
    return f"Build the example service in summer 2027 ({name})."


def counted(**values: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "removed": 0,
        "would_remove": None,
        "waiting_for_cap": 0,
        "held": 0,
        "within_window": 0,
        "next_eligible_at": None,
        "removed_in_all": 0,
        "boards_etag_cleared": 0,
        "vacuumed": False,
    }
    return base | values


@pytest.fixture(scope="module")
def seen() -> dict[str, Any]:
    store = MemoryStore()
    return story(store, lambda: memory_state(store))


def test_the_window_counts_from_the_close_and_from_the_board_leaving_the_list(
    seen: dict[str, Any],
) -> None:
    # Gone Co left with day 1's run and Drop Co with day 2's, each from the run's start.
    assert seen["day 2"]["boards"] == {
        "dropco": (False, day(2), True),
        "goneco": (False, day(1), True),
        "keepco": (True, None, True),
    }
    # k3 closed and g1's board left on day 1; d1 and d2's board on day 2.
    assert seen["89 days 23 hours"] == counted(within_window=4, next_eligible_at=day(91))
    assert seen["after 89 days 23 hours"] == seen["day 2"]


def test_a_dry_run_counts_and_changes_nothing(seen: dict[str, Any]) -> None:
    assert seen["dry run at 90 days"] == counted(
        would_remove=2, within_window=2, next_eligible_at=day(92)
    )
    assert seen["after the dry run"] == seen["day 2"]


def test_at_90_days_only_the_description_goes(seen: dict[str, Any]) -> None:
    # k3 closed, and g1 open on a board the list dropped. Gone Co forgets its
    # ETag; Keep Co keeps its own, because its only emptied posting is closed.
    assert seen["90 days"] == counted(
        removed=2,
        within_window=2,
        next_eligible_at=day(92),
        removed_in_all=2,
        boards_etag_cleared=1,
        vacuumed=True,
    )
    before, after = seen["day 2"], seen["after 90 days"]
    assert after["postings"][K3] == ("closed", "", day(91))
    assert after["postings"][G1] == ("open", "", day(91))
    untouched = {key: row for key, row in after["postings"].items() if key not in (K3, G1)}
    assert untouched == {key: row for key, row in before["postings"].items() if key in untouched}
    assert all(row[1] for row in untouched.values())
    assert after["boards"]["goneco"] == (False, day(1), False)
    assert after["boards"]["keepco"] == (True, None, True)
    # Rows, events and decisions stay.
    assert after["events"] == before["events"]
    assert after["decisions"] == before["decisions"] == 6


def test_a_second_removal_at_the_same_moment_removes_nothing(seen: dict[str, Any]) -> None:
    assert seen["again at 90 days"] == counted(
        within_window=2, next_eligible_at=day(92), removed_in_all=2
    )


def test_open_postings_on_a_board_that_left_the_list_go_90_days_after_it_left(
    seen: dict[str, Any],
) -> None:
    assert seen["day 92"] == counted(
        removed=2, removed_in_all=4, boards_etag_cleared=1, vacuumed=True
    )
    after = seen["after day 92"]
    assert after["postings"][D1] == ("open", "", day(92))
    assert after["postings"][D2] == ("open", "", day(92))
    assert after["boards"]["dropco"] == (False, day(2), False)


def test_a_board_back_in_the_list_is_read_in_full_and_gets_its_text_back(
    seen: dict[str, Any],
) -> None:
    # Drop Co's read sends no ETag, so it cannot be answered "not changed".
    assert seen["etags sent on day 93"] == [("dropco", None), ("keepco", '"k-2"')]
    after = seen["after day 93"]
    # d1 has the same fingerprints: its text is back, with no event. d2 is
    # gone, so it closes and its text stays removed. k3 reopened with its text.
    assert after["postings"][D1] == ("open", text_of("d1"), None)
    assert after["events"][D1] == ["first_seen"]
    assert after["postings"][D2] == ("closed", "", day(92))
    assert after["postings"][K3] == ("open", text_of("k3"), None)
    assert after["events"][K3] == ["first_seen", "closed", "reopened"]
    assert after["boards"]["dropco"] == (True, None, True)
    # Only k3 (reopened) and d3 (new) were decided again, from their whole text;
    # d1's refresh asked for no new decision.
    assert after["decisions"] == 8
    assert [[key for key, _ in queue] for queue in seen["queues"][1:2]] == [[D3, K3]]
    read_by_model = seen["descriptions the model read on day 93"]
    assert len(read_by_model) == 2
    assert text_of("d3") in read_by_model[0]
    assert text_of("k3") in read_by_model[1]
    assert seen["day 93"] == counted(removed_in_all=2)


def test_a_new_matcher_version_decides_only_open_postings_and_each_has_its_text(
    seen: dict[str, Any],
) -> None:
    queue = seen["queues"][2]
    assert sorted(key for key, _ in queue) == [D1, D3, K1, K2, K3]
    assert all(description for _, description in queue)


def test_open_postings_on_a_listed_board_keep_their_text_through_failed_reads(
    seen: dict[str, Any],
) -> None:
    assert seen["day 200"] == counted(removed_in_all=2)
    postings = seen["after day 200"]["postings"]
    for key, name in ((K1, "k1"), (K2, "k2"), (K3, "k3"), (D1, "d1"), (D3, "d3")):
        assert postings[key] == ("open", text_of(name), None)


def test_the_cap_takes_the_oldest_first_and_leaves_the_rest_waiting() -> None:
    store = MemoryStore()
    first, after_first, second, after_second = cap_story(store, lambda: memory_state(store))
    one, two, zed, alpha = (posting_id(KEEP, name) for name in ("1", "2", "Zed", "alpha"))
    assert first == counted(removed=2, waiting_for_cap=2, removed_in_all=2, vacuumed=True)
    assert after_first == sorted([one, zed])
    assert second == counted(removed=2, removed_in_all=4, vacuumed=True)
    assert after_second == sorted([one, two, zed, alpha])


def test_a_hold_keeps_a_postings_text_past_the_window() -> None:
    store = MemoryStore()
    early, summary, cleared = hold_story(store, lambda: memory_state(store), store.text_holds.add)
    # The held k1 closed on day 1, the free k2 on day 2: only k2 sets the next date.
    assert early == counted(
        would_remove=0, held=1, within_window=1, next_eligible_at=day(2) + TEXT_KEPT_FOR
    )
    assert summary == counted(removed=1, held=1, removed_in_all=1, vacuumed=True)
    assert cleared == [K2]


def test_a_board_back_in_the_list_on_a_system_not_read_is_listed_only_without_open_postings() -> (
    None
):
    store = MemoryStore()
    seen = unsupported_story(store, lambda: memory_state(store))
    assert seen["day 2"]["boards"] == {
        "dropco": (False, day(2), False),
        "goneco": (False, day(1), False),
        "keepco": (True, None, False),
    }
    # Drop Co has only the closed d1, so it is listed again. Gone Co's open g1
    # would count as open without anything keeping it up to date: Gone Co
    # stays unlisted from day 1.
    assert seen["day 30"]["boards"] == {
        "dropco": (True, None, False),
        "goneco": (False, day(1), False),
        "keepco": (True, None, False),
    }
    assert seen["day 30"]["postings"] == seen["day 2"]["postings"]
    # So g1's text goes 90 days after Gone Co left, as d1's 90 days after it closed.
    assert seen["day 91"] == counted(removed=2, removed_in_all=2, vacuumed=True)
    after = seen["after day 91"]
    assert after["postings"][G1] == ("open", "", day(91))
    assert after["postings"][D1] == ("closed", "", day(91))
    assert after["postings"][K1] == ("open", text_of("k1"), None)
    assert seen["after day 92"] == after
    # g1 never reaches a decision: only k1 is an open posting on a listed board.
    assert seen["candidates on day 92"] == [K1]


def test_a_run_removes_in_batches_up_to_the_cap() -> None:
    store = MemoryStore()
    source = FakeSource(boards={"keepco": [job(KEEP, str(n)) for n in range(7)]})
    read(store, 0, [KEEP], source)
    source.boards["keepco"] = []
    read(store, 1, [KEEP], source)
    limits: list[int] = []
    remove = store.remove_texts

    def counting(**options: Any) -> RemovedTexts:
        limits.append(options["limit"])
        return remove(**options)

    store.remove_texts = counting  # type: ignore[method-assign]
    assert prune_text(store, now=day(91), cap=5, batch=2).removed.postings == 5
    assert limits == [2, 2, 1]
    limits.clear()
    assert prune_text(store, now=day(91), cap=5, batch=2).removed.postings == 2
    # The second batch found less than it asked for, so the run stopped.
    assert limits == [2, 2]
    assert store.vacuums == 2


def test_the_window_is_counted_in_utc_whatever_zone_the_clock_gives() -> None:
    # Day 1 to day 91 spans the change to summer time in New York, where 90
    # days by the wall clock are 89 days and 23 hours.
    from zoneinfo import ZoneInfo

    store = MemoryStore()
    source = FakeSource(boards={"keepco": [job(KEEP, "k1"), job(KEEP, "k2")]})
    read(store, 0, [KEEP], source)
    source.boards["keepco"] = [job(KEEP, "k2")]
    read(store, 1, [KEEP], source)
    new_york = ZoneInfo("America/New_York")
    early = prune_text(store, now=(day(91) - timedelta(minutes=30)).astimezone(new_york))
    assert early.removed.postings == 0
    assert early.at == day(91) - timedelta(minutes=30)
    assert early.next_eligible_at == day(91)
    assert prune_text(store, now=day(91).astimezone(new_york)).removed.postings == 1


@pytest.mark.parametrize(("cap", "batch"), [(0, 1), (PRUNE_CAP + 1, 1), (5, 0)])
def test_a_cap_or_batch_out_of_range_is_refused(cap: int, batch: int) -> None:
    store = MemoryStore()
    with pytest.raises(ValueError):
        prune_text(store, now=day(91), cap=cap, batch=batch)
    assert not store.run_lock_held


def test_another_run_holding_the_lock_stops_the_removal() -> None:
    store = MemoryStore()
    store.run_lock_held = True
    with pytest.raises(RunInProgress):
        prune_text(store, now=day(91))


def test_the_lock_is_released_when_a_removal_fails() -> None:
    store = MemoryStore()

    def fail(**options: Any) -> RemovedTexts:
        raise RuntimeError("the store failed")

    store.remove_texts = fail  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        prune_text(store, now=day(91))
    assert not store.run_lock_held


def _emptied_open_posting_back_in_open_postings() -> MemoryStore:
    """g1's text is removed, then its board counts as listed without a read (a fault)."""
    store = MemoryStore()
    source = FakeSource(boards={"goneco": [job(GONE, "g1")], "keepco": [job(KEEP, "k1")]})
    read(store, 0, [GONE, KEEP], source)
    read(store, 1, [KEEP], source)
    assert prune_text(store, now=day(91)).removed.postings == 1
    for row in store.boards.values():
        row.update(listed=True, unlisted_at=None)
    return store


def test_an_emptied_description_never_reaches_a_decision() -> None:
    store = _emptied_open_posting_back_in_open_postings()
    with pytest.raises(RemovedTextError, match=r"has had its description removed"):
        store.decision_candidates(max(store.runs), "any-version")


def test_a_board_with_an_emptied_open_posting_is_never_sent_its_etag() -> None:
    store = _emptied_open_posting_back_in_open_postings()
    # Even if its ETag were stored again, the board is read in full.
    for row in store.boards.values():
        row["validator"] = Validator('"x"')
    assert store.ensure_board(GONE, "boards.test").validator is None
    assert store.ensure_board(KEEP, "boards.test").validator == Validator('"x"')


# --- The command --------------------------------------------------------------


@pytest.fixture
def memory_cli(monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    """prune-text with its database in memory: no server, no network."""
    store = MemoryStore()
    source = FakeSource(boards={"keepco": [job(KEEP, "k1"), job(KEEP, "k2"), job(KEEP, "k3")]})
    read(store, 0, [KEEP], source)
    source.boards["keepco"] = [job(KEEP, "k3")]
    read(store, 1, [KEEP], source)
    store.now = day(91)
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/unused_test")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(wiring, "connect", lambda url: contextlib.nullcontext(object()))
    monkeypatch.setattr(wiring, "pending_migrations", lambda conn: [])
    monkeypatch.setattr(wiring, "PgStore", lambda conn: store)
    return store


def prune_command(*extra: str) -> int:
    return cli.main(["prune-text", *extra])


def test_prune_text_removes_and_writes_its_report(
    memory_cli: MemoryStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report_path = tmp_path / "text-retention-report.json"
    summary_path = tmp_path / "summary.md"
    summary_path.write_text("## Discovery run\n\n", encoding="utf-8")
    code = prune_command("--report-json", str(report_path), "--summary-file", str(summary_path))
    assert code == cli.EXIT_OK
    assert sorted(
        key for key, row in memory_cli.postings.items() if row["text_cleared_at"]
    ) == sorted([K1, K2])
    data = json.loads(report_path.read_text(encoding="utf-8"))
    assert data["report_version"] == 1
    assert (data["dry_run"], data["window_days"], data["cap"]) == (False, 90, PRUNE_CAP)
    assert (data["eligible"], data["removed"], data["waiting_for_cap"]) == (2, 2, 0)
    assert data["removed_in_all"] == 2
    assert data["at"] == day(91).isoformat()
    assert data["cutoff"] == day(1).isoformat()
    assert data["sizes"]["status"] == "ok"
    summary = summary_path.read_text(encoding="utf-8")
    # Appended after the discovery run's own summary.
    assert summary.startswith("## Discovery run\n\n## Text retention (SPEC.md A32)\n")
    assert "| Descriptions removed this run | 2 (0.0 MB stored) |" in summary
    assert "| VACUUM | ran |" in summary
    out = capsys.readouterr().out
    assert out.startswith("Text retention: 90 days, cutoff 2026-01-06 13:17 UTC\n")
    assert "Removed: 2 (0.0 MB stored); 0 waiting for the cap of 5000" in out


def test_a_dry_run_of_the_command_changes_nothing(
    memory_cli: MemoryStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert prune_command("--dry-run") == cli.EXIT_OK
    assert not any(row["text_cleared_at"] for row in memory_cli.postings.values())
    assert memory_cli.vacuums == 0
    out = capsys.readouterr().out
    assert out.startswith("Text retention dry run:")
    assert "would remove 2 of 2 (0.0 MB stored); nothing changed" in out


def test_the_command_removes_at_most_max_postings(memory_cli: MemoryStore) -> None:
    assert prune_command("--max-postings", "1") == cli.EXIT_OK
    assert [key for key, row in memory_cli.postings.items() if row["text_cleared_at"]] == [K1]


@pytest.mark.parametrize("value", ["0", "5001", "-1"])
def test_max_postings_out_of_range_is_a_usage_error(
    memory_cli: MemoryStore, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert prune_command("--max-postings", value) == cli.EXIT_USAGE
    assert "--max-postings must be between 1 and 5000" in capsys.readouterr().err
    assert not any(row["text_cleared_at"] for row in memory_cli.postings.values())


def test_an_output_that_cannot_be_written_stops_the_command_first(
    memory_cli: MemoryStore, tmp_path: Path
) -> None:
    missing = tmp_path / "no-such-folder" / "report.json"
    assert prune_command("--report-json", str(missing)) == cli.EXIT_USAGE
    assert not any(row["text_cleared_at"] for row in memory_cli.postings.values())


def test_the_command_needs_the_database_even_for_a_dry_run(
    memory_cli: MemoryStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DATABASE_URL")
    assert prune_command("--dry-run") == cli.EXIT_USAGE
    assert capsys.readouterr().err == (
        "error: DATABASE_URL is not set. prune-text needs the database, with --dry-run too.\n"
    )


def test_the_command_stops_when_another_run_holds_the_lock(
    memory_cli: MemoryStore, capsys: pytest.CaptureFixture[str]
) -> None:
    memory_cli.run_lock_held = True
    assert prune_command() == cli.EXIT_DATABASE
    assert "another run is writing to this database" in capsys.readouterr().err
    assert not any(row["text_cleared_at"] for row in memory_cli.postings.values())


def test_the_command_refuses_a_database_behind_the_code(
    memory_cli: MemoryStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(wiring, "pending_migrations", lambda conn: ["0005_text_retention"])
    assert prune_command() == cli.EXIT_DATABASE
    assert "1 migration(s) behind the code" in capsys.readouterr().err
    assert not any(row["text_cleared_at"] for row in memory_cli.postings.values())


@pytest.mark.parametrize(
    ("megabytes", "code", "annotation"),
    [
        (400, cli.EXIT_OK, None),
        (400.1, cli.EXIT_OK, "::warning::The database is 400.1 MB, above 400 MB"),
        (450, cli.EXIT_OK, "::warning::The database is 450.0 MB, above 400 MB"),
        (450.1, cli.EXIT_RUN_FAILED, "::error::The database is 450.1 MB, above 450 MB"),
    ],
)
def test_a_database_near_the_free_plans_limit_warns_then_fails(
    memory_cli: MemoryStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    megabytes: float,
    code: int,
    annotation: str | None,
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    memory_cli.sizes = StorageSizes(database_bytes=round(megabytes * MB))
    summary_path = tmp_path / "summary.md"
    assert prune_command("--summary-file", str(summary_path)) == code
    captured = capsys.readouterr()
    summary = summary_path.read_text(encoding="utf-8")
    if annotation is None:
        assert "::" not in captured.out
        assert "The database is" not in summary
    else:
        assert annotation in captured.out
        assert annotation.split("::")[2] in summary
    assert ("this step fails, so GitHub emails the owner" in summary) == (
        code == cli.EXIT_RUN_FAILED
    )
    # The removal itself happened either way.
    assert sum(bool(row["text_cleared_at"]) for row in memory_cli.postings.values()) == 2


def test_the_annotations_are_only_for_github_actions(
    memory_cli: MemoryStore, capsys: pytest.CaptureFixture[str]
) -> None:
    memory_cli.sizes = StorageSizes(database_bytes=451 * MB)
    assert prune_command() == cli.EXIT_RUN_FAILED
    captured = capsys.readouterr()
    assert "::" not in captured.out
    assert "error: The database is 451.0 MB" in captured.err


def test_the_report_names_no_posting_board_or_company(
    memory_cli: MemoryStore, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report_path = tmp_path / "report.json"
    summary_path = tmp_path / "summary.md"
    code = prune_command(
        "--verbose", "--report-json", str(report_path), "--summary-file", str(summary_path)
    )
    assert code == cli.EXIT_OK
    captured = capsys.readouterr()
    everything = "\n".join(
        [
            captured.out,
            captured.err,
            report_path.read_text(encoding="utf-8"),
            summary_path.read_text(encoding="utf-8"),
        ]
    )
    for text in (*NAMES, K1, K2, K3, "summer 2027", "Harbor City"):
        assert text not in everything


def test_a_removed_description_that_reaches_a_decision_is_a_fault(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fault(args: Any) -> int:
        raise RemovedTextError

    monkeypatch.setattr(cli_database, "_prune_text", fault)
    assert prune_command() == cli.EXIT_INTERNAL
    assert "has had its description removed (SPEC.md A32)" in capsys.readouterr().err


def test_the_markdown_reads_well_for_a_dry_run_with_a_backlog() -> None:
    summary = retention.RetentionSummary(
        at=day(100),
        dry_run=True,
        cap=2,
        before=retention.TextCounts(
            eligible=5, eligible_bytes=3 * MB, held=1, within_window=4, next_since=day(20)
        ),
        after=retention.TextCounts(
            eligible=5,
            eligible_bytes=3 * MB,
            held=1,
            within_window=4,
            next_since=day(20),
            removed_in_all=7,
        ),
        removed=RemovedTexts(),
        vacuumed=False,
        sizes=StorageSizes(
            database_bytes=150 * MB, postings_bytes=110 * MB, postings_toast_bytes=90 * MB
        ),
    )
    markdown = retention.to_markdown(summary)
    assert markdown.startswith("## Text retention dry run (SPEC.md A32)\n")
    for line in (
        "| Descriptions removed this run | would remove 2 of 5 (3.0 MB stored); nothing changed |",
        "| Past the window, waiting for a later run (cap 2) | 3 |",
        "| Kept by a hold | 1 |",
        "| No longer listed, still within 90 days | 4; the next is due 2026-04-25 |",
        "| Removed in all | 7 |",
        "| VACUUM | not needed |",
        "| Postings table | 110.0 MB, 90.0 MB of it TOAST |",
        "| Database, as Supabase counts it | 150.0 MB of the Free plan's 500 MB |",
    ):
        assert line in markdown
    assert summary.next_eligible_at == day(20) + TEXT_KEPT_FOR
    assert summary.cutoff == day(10)
    assert retention.to_dict(summary)["would_remove"] == 2


def test_the_window_is_90_days() -> None:
    # The trigger of migration 0005 says the same; test_retention_pg.py checks it.
    assert timedelta(days=90) == TEXT_KEPT_FOR
