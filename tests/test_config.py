from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_ledger.boards import ADAPTERS
from job_ledger.config import ConfigError, load_boards, parse_boards

EXAMPLE_LIST = Path(__file__).resolve().parents[1] / "config" / "companies.example.toml"


def entry(**changes: Any) -> dict[str, Any]:
    values: dict[str, Any] = {"company": "Example Co", "ats": "greenhouse", "token": "exampleco"}
    values.update(changes)
    return {key: value for key, value in values.items() if value is not None}


def test_reads_boards_in_file_order(tmp_path: Path) -> None:
    path = tmp_path / "companies.toml"
    path.write_text(
        '[[board]]\ncompany = "Example Co"\nats = "Greenhouse"\ntoken = "ExampleCo"\n\n'
        '[[board]]\ncompany = "Sample Ltd"\nats = "lever"\ntoken = "sample"\nregion = "eu"\n',
        encoding="utf-8",
    )
    first, second = load_boards(path)
    assert (first.company, first.ats, first.token, first.token_key) == (
        "Example Co",
        "greenhouse",
        "ExampleCo",
        "exampleco",
    )
    assert (first.index, first.ref, first.source) == (1, "greenhouse #1", "greenhouse")
    assert (second.region, second.index, second.source) == ("eu", 2, "lever.eu")


def test_disabled_entries_are_left_out_but_keep_their_place() -> None:
    boards = parse_boards(
        {"board": [entry(enabled=False), entry(token="other"), entry(token="third")]}
    )
    assert [board.index for board in boards] == [2, 3]


def test_a_system_without_an_adapter_is_allowed() -> None:
    (board,) = parse_boards({"board": [entry(ats="workday", token="exampleco")]})
    assert board.ats == "workday"
    assert board.ats not in ADAPTERS


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "no enabled board"),
        ({"board": []}, "no enabled board"),
        ({"board": [entry(enabled=False)]}, "no enabled board"),
        ({"boards": [entry()]}, "unknown top-level key"),
        ({"board": {"company": "x"}}, "[[board]]"),
        ({"board": ["x"]}, "board entry 1: not a table"),
        ({"board": [entry(company=None)]}, "board entry 1: company"),
        ({"board": [entry(), entry(token=None)]}, "board entry 2: token"),
        ({"board": [entry(ats="")]}, "board entry 1: ats"),
        ({"board": [entry(ats="green house")]}, "board entry 1: ats must be one word"),
        ({"board": [entry(token=" exampleco")]}, "board entry 1: token"),
        ({"board": [entry(token="example/co")]}, "board entry 1: the token may hold only"),
        ({"board": [entry(token="..")]}, "board entry 1: the token may hold only"),
        ({"board": [entry(token="a?b=c")]}, "board entry 1: the token may hold only"),
        ({"board": [entry(token="x" * 101)]}, "board entry 1: the token may hold only"),
        ({"board": [entry(region="eu")]}, "board entry 1: region must be one of: global"),
        ({"board": [entry(ats="lever", region="mars")]}, "region must be one of: eu, global"),
        ({"board": [entry(ats="workday", region="eu")]}, "region must be one of: global"),
        ({"board": [entry(enabled="no")]}, "board entry 1: enabled"),
        ({"board": [entry(enable=False)]}, "board entry 1: unknown key 'enable'"),
        ({"board": [entry(), entry(token="EXAMPLECO")]}, "board entries 1 and 2 are the same"),
    ],
)
def test_bad_lists_are_refused(data: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError) as caught:
        parse_boards(data)
    assert message in str(caught.value)


def test_the_same_token_on_two_systems_or_regions_is_two_boards() -> None:
    boards = parse_boards(
        {
            "board": [
                entry(ats="lever"),
                entry(ats="lever", region="eu"),
                entry(ats="ashby"),
            ]
        }
    )
    assert len(boards) == 3


def test_errors_name_the_entry_not_the_company() -> None:
    # The real list is private and these messages reach logs.
    with pytest.raises(ConfigError) as caught:
        parse_boards({"board": [entry(company="Secret Startup", token="secret/startup")]})
    assert "Secret" not in str(caught.value)
    assert "secret" not in str(caught.value)


def test_missing_and_broken_files(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="does not exist"):
        load_boards(tmp_path / "missing.toml")
    broken = tmp_path / "broken.toml"
    broken.write_text("[[board]\ncompany = ", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_boards(broken)


def test_the_placeholder_list_is_usable() -> None:
    boards = load_boards(EXAMPLE_LIST)
    assert {board.ats for board in boards} == set(ADAPTERS), "one board or more per system"
    assert all(board.ats in ADAPTERS for board in boards)
    assert len(boards) <= 8, "a placeholder: small on purpose"
