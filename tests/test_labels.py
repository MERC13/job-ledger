"""Drawing the sample, asking for labels and showing the figures, without a database."""

from __future__ import annotations

import random
from collections import Counter
from datetime import UTC, datetime
from typing import Any

import pytest

from job_ledger.owner import labels
from job_ledger.owner.accuracy import MATCH, MODEL_REJECT, RULE_REJECT
from job_ledger.owner.labels import Decided, Item, Labeled, LabelSet, Population


def people(matches: int, rejects: int, ruled: int) -> Population:
    decided = [
        Decided(f"{name}:{n}", n, name)
        for name, size in ((MATCH, matches), (MODEL_REJECT, rejects), (RULE_REJECT, ruled))
        for n in range(size)
    ]
    return Population("m1:test", tuple(decided), 7)


@pytest.mark.parametrize(
    ("sizes", "drawn"),
    [
        ((300, 700, 9_000), (40, 40, 20)),
        # What the matches cannot fill goes to the model's rejects.
        ((12, 700, 9_000), (12, 68, 20)),
        ((12, 50, 5), (12, 50, 5)),
        ((300, 10, 9_000), (40, 10, 20)),
        ((0, 0, 0), (0, 0, 0)),
    ],
)
def test_the_groups_are_drawn_by_their_shares(
    sizes: tuple[int, int, int], drawn: tuple[int, int, int]
) -> None:
    found = labels.draw(people(*sizes), random.Random(1))
    counts = Counter(each.stratum for each in found)
    assert (counts[MATCH], counts[MODEL_REJECT], counts[RULE_REJECT]) == drawn
    assert len({each.posting_id for each in found}) == len(found)


def test_the_draw_is_random_and_shuffled() -> None:
    population = people(300, 700, 900)
    first, second = (labels.draw(population, random.Random(seed)) for seed in (1, 2))
    assert first != second
    # The order says nothing about the group: no long run of one kind.
    order = [each.stratum for each in first]
    assert len(set(order[:15])) == 3 and order != sorted(order)
    # Every member of a group can be drawn.
    seen = {
        each.posting_id
        for seed in range(80)
        for each in labels.draw(people(60, 0, 0), random.Random(seed))
    }
    assert len(seen) == 60


# --- asking ------------------------------------------------------------------------------


def item(number: int, **changes: Any) -> Item:
    shown = {
        "company": "Example Co",
        "title": f"Intern {number}",
        "location": "Harbor City",
        "locations": ["Harbor City", "Springfield"],
        "workplace_type": None,
        "employment_type": "Internship",
        "description": "Build it.\n\nIn summer.",
    }
    return Item(number * 10, number, {**shown, **changes})


class Desk:
    def __init__(self, *typed: str) -> None:
        self.typed = list(typed)
        self.saved: list[tuple[int, bool | None, bool]] = []
        self.printed: list[str] = []

    def ask(self, items: list[Item]) -> int:
        return labels.ask(
            items,
            store=lambda each: self.saved.append((each.label_item_id, each.is_match, each.unsure)),
            read=lambda: self.typed.pop(0) if self.typed else "",
            write=self.printed.append,
        )


def test_answers_are_saved_one_by_one() -> None:
    desk = Desk("y\n", " N \n", "y?\n", "n ?\n")
    assert desk.ask([item(n) for n in (1, 2, 3, 4)]) == 0
    assert desk.saved == [
        (10, True, False),
        (20, False, False),
        (30, True, True),
        (40, False, True),
    ]


def test_a_wrong_key_saves_nothing_and_asks_again() -> None:
    desk = Desk("\n", "yes\n", "?\n", "b\n", "y\n")
    assert desk.ask([item(1)]) == 0
    assert desk.saved == [(10, True, False)]
    assert desk.printed.count("Not saved: type one of the keys, then Enter.") == 3
    assert "This is the first posting." in desk.printed


@pytest.mark.parametrize("last", ["q\n", ""])
def test_stopping_or_the_end_of_input_keeps_what_was_saved(last: str) -> None:
    desk = Desk("y\n", last)
    assert desk.ask([item(n) for n in (1, 2, 3)]) == 2
    assert desk.saved == [(10, True, False)]


def test_going_back_corrects_an_answer_and_then_goes_on() -> None:
    desk = Desk("y\n", "b\n", "n\n", "y\n")
    assert desk.ask([item(1), item(2)]) == 0
    assert desk.saved == [(10, True, False), (10, False, False), (20, True, False)]
    screens = [text for text in desk.printed if text.startswith("=")]
    assert [text.splitlines()[1] for text in screens] == [
        "Posting 1 of 2",
        "Posting 2 of 2",
        "Posting 1 of 2",
        "Posting 2 of 2",
    ]
    assert "Your answer so far: yes" in screens[2] and "Your answer" not in screens[0]


def test_labeling_goes_on_at_the_first_missing_answer() -> None:
    done = Item(10, 1, item(1).shown, is_match=False)
    desk = Desk("y\n")
    assert desk.ask([done, item(2)]) == 0
    assert desk.saved == [(20, True, False)]


def test_the_screen_shows_the_posting_and_cannot_drive_the_terminal() -> None:
    text = labels.screen(
        item(
            3, title="Intern\x1b[2J\nTwo", description="a\x1b[31mb\r\n\tc", workplace_type="hybrid"
        ),
        9,
    )
    assert "\x1b" not in text and "\r" not in text
    assert "Intern?[2J Two, Example Co" in text
    assert "All locations: Harbor City; Springfield" in text
    assert "Workplace: hybrid" in text
    assert "a?[31mb?\n\tc" in text
    # The title stands next to the question, below a long description.
    assert text.splitlines()[-1] == "3 of 9: Intern?[2J Two, Example Co (Harbor City)"
    empty = labels.screen(Item(1, 1, {"title": "Intern"}), 1)
    assert "(no description is stored)" in empty and "Location: not stated" in empty


# --- the figures --------------------------------------------------------------------------


def label_set(**changes: Any) -> LabelSet:
    values: dict[str, Any] = {
        "label_set_id": 1,
        "drawn_at": datetime(2026, 1, 5, 13, 0, tzinfo=UTC),
        "matcher_version": "m1:test",
        "matches": 300,
        "model_rejects": 700,
        "rule_rejects": 9_000,
        "not_decided": 12,
        "items": 100,
        "labeled": 100,
    }
    return LabelSet(**{**values, **changes})


def labeled(stratum: str, size: int, yes: int, unsure: int = 0) -> list[Labeled]:
    return [
        Labeled(f"{stratum}:{n}", "Intern", "Example Co", stratum, "A reason.", n < yes, n < unsure)
        for n in range(size)
    ]


def test_the_report_of_a_finished_sample() -> None:
    found = (
        labeled(MATCH, 40, 36, unsure=4)
        + labeled(MODEL_REJECT, 40, 2)
        + labeled(RULE_REJECT, 20, 0)
    )
    text = labels.report(label_set(), found, current=True)
    assert "is one: 90% (77% to 96%), 36 of 40 labeled" in text
    assert "it judged it found: about 89% (72% to 97%); 2 of 40 labeled among" in text
    assert "0 matches in 20 audited, so at most 13.9% of rule rejects are matches (95%)" in text
    assert "Not decided when drawn, so in no figure: 12" in text
    assert "WITHOUT THE 4 LABEL(S) MARKED UNSURE" in text and "32 of 36 labeled" in text
    assert "OUT OF DATE" not in text
    assert "DISAGREE (6)" in text
    assert text.count("you said no; it said match: A reason.") == 4
    assert text.count("you said yes; the model said no match: A reason.") == 2


def test_a_changed_matcher_puts_the_figures_out_of_date() -> None:
    assert "OUT OF DATE" in labels.report(label_set(), labeled(MATCH, 4, 4), current=False)


def test_too_few_labels_give_no_percentage_of_recall() -> None:
    text = labels.report(label_set(), labeled(MATCH, 9, 9), current=True)
    assert "it judged it found: insufficient data, 9 true match(es) labeled" in text
    assert "Rule rejects: none were labeled" in text
    none = labels.report(label_set(), labeled(RULE_REJECT, 1, 1), current=True)
    assert "is one: insufficient data" in none
    assert "you said yes; a rule said no match (a fault in the rule)" in none


def test_a_sample_is_finished_only_when_every_posting_is_labeled() -> None:
    assert label_set().is_finished
    assert not label_set(labeled=99).is_finished
    assert not label_set(items=0, labeled=0).is_finished
