"""The owner's hand labels: drawing the sample, asking, and showing the figures (SPEC.md, 6.3).

It runs on the laptop, as the owner's role, like the rest of the owner's
tool. The sample is drawn once from the decisions on open postings made by the
newest matcher version, or by one that differs only in the resume (A139), and
each sampled posting keeps a copy of what the matcher read. While labels are
missing, nothing here prints a decision, a group or a figure, so no label is
steered by one (A20, A108 to A111).
"""

from __future__ import annotations

import hashlib
import random
import secrets
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import psycopg

from job_ledger.errors import ConfigError
from job_ledger.owner.accuracy import (
    MATCH,
    MODEL_REJECT,
    RULE_REJECT,
    STRATA,
    Figures,
    Range,
    Share,
    figures,
)
from job_ledger.owner.owner import when
from job_ledger.storage.decisions import JUDGES_ALIKE

# How many are drawn from each group (A20). What a small group cannot fill
# goes to the model's rejects.
SHARES: Mapping[str, int] = {MATCH: 40, MODEL_REJECT: 40, RULE_REJECT: 20}

RUBRIC = """\
HOW TO LABEL
Say what the posting is, not whether you would apply.
Yes, if all four hold:
  1. The work is one of the role types in your preferences, at the level you want.
  2. A location it offers is one you accept, or it is remote or hybrid where you allow that.
  3. The term is one you want, or no term is stated.
  4. Nothing it requires rules you out: degree, level, graduation date, work authorization.
No, if any one of them clearly fails.
If the text does not settle it, give the likelier answer and mark it unsure.
Use only the text shown here. Do not look the posting up on the dashboard or in the daily list."""

KEYS = "y = yes, n = no, y? or n? = the same but unsure, b = back one, q = stop for now"
_ANSWERS = {"y": (True, False), "n": (False, False), "y?": (True, True), "n?": (False, True)}


def rubric_fingerprint() -> str:
    return hashlib.sha256(RUBRIC.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Decided:
    """One open posting with a current decision, before the draw."""

    posting_id: str
    decision_id: int
    stratum: str


@dataclass(frozen=True)
class Population:
    matcher_version: str
    decided: tuple[Decided, ...]
    not_decided: int

    def size(self, stratum: str) -> int:
        return sum(each.stratum == stratum for each in self.decided)


@dataclass(frozen=True)
class LabelSet:
    label_set_id: int
    drawn_at: datetime
    matcher_version: str
    matches: int
    model_rejects: int
    rule_rejects: int
    not_decided: int
    items: int
    labeled: int

    @property
    def is_finished(self) -> bool:
        return self.items > 0 and self.labeled == self.items


@dataclass(frozen=True)
class Item:
    """A sampled posting as the labeler sees it: no decision and no group."""

    label_item_id: int
    position: int
    shown: Mapping[str, Any]
    is_match: bool | None = None
    unsure: bool = False


@dataclass(frozen=True)
class Labeled:
    """A finished label beside the decision, read only once every label is saved."""

    posting_id: str
    title: str
    company: str
    stratum: str
    reason: str
    is_match: bool
    unsure: bool

    @property
    def disagrees(self) -> bool:
        return self.is_match != (self.stratum == MATCH)


# --- the draw --------------------------------------------------------------------------


def draw(population: Population, rng: random.Random) -> list[Decided]:
    """The sample, shuffled. A group smaller than its share is taken whole."""
    groups = {
        name: [each for each in population.decided if each.stratum == name] for name in STRATA
    }
    take = {name: min(SHARES[name], len(groups[name])) for name in STRATA}
    spare = sum(SHARES.values()) - sum(take.values())
    take[MODEL_REJECT] = min(len(groups[MODEL_REJECT]), take[MODEL_REJECT] + spare)
    chosen = [each for name in STRATA for each in rng.sample(groups[name], take[name])]
    rng.shuffle(chosen)
    return chosen


_NEWEST_VERSION = """
select matcher_version from job_ledger.decisions order by decision_id desc limit 1
"""

# A posting whose text changed after its decision waits for a new one, so its
# decision was not made from the text a label would be given for.
_POPULATION = f"""
with alike as ({JUDGES_ALIKE})
select p.posting_id, d.decision_id,
    case when d.posting_id is null
            or d.matcher_version not in (select matcher_version from alike)
            or d.content_hash is distinct from p.content_hash
            or d.outcome = 'not_decided' then null
        when d.outcome = 'match' then 'match'
        when d.decided_by = 'rule' then 'rule_reject'
        else 'model_reject' end
from job_ledger.open_postings p
left join job_ledger.current_decisions d on d.posting_id = p.posting_id
order by p.posting_id
"""

_INSERT_SET = """
insert into job_ledger.label_sets
    (matcher_version, matches, model_rejects, rule_rejects, not_decided)
values (%s, %s, %s, %s, %s)
returning label_set_id
"""

# What the matcher reads (matcher.posting_message), with the company's name.
_INSERT_ITEMS = """
insert into job_ledger.label_items
    (label_set_id, position, posting_id, decision_id, stratum, shown)
select %s, x.position, p.posting_id, x.decision_id, x.stratum,
    jsonb_build_object('company', b.company_name, 'title', p.title, 'location', p.location,
        'locations', p.locations, 'workplace_type', p.workplace_type,
        'employment_type', p.employment_type, 'description', p.description_text)
from unnest(%s::text[], %s::bigint[], %s::text[]) with ordinality
    as x(posting_id, decision_id, stratum, position)
join job_ledger.postings p on p.posting_id = x.posting_id
join job_ledger.boards b on b.board_id = p.board_id
"""

_NEWEST_SET = """
select s.label_set_id, s.drawn_at, s.matcher_version, s.matches, s.model_rejects,
    s.rule_rejects, s.not_decided,
    (select count(*) from job_ledger.label_items i where i.label_set_id = s.label_set_id),
    (select count(distinct l.label_item_id) from job_ledger.labels l
        join job_ledger.label_items i on i.label_item_id = l.label_item_id
        where i.label_set_id = s.label_set_id)
from job_ledger.label_sets s
order by s.label_set_id desc
limit 1
"""

_ITEMS = """
select i.label_item_id, i.position, i.shown, l.is_match, coalesce(l.unsure, false)
from job_ledger.label_items i
left join lateral (
    select is_match, unsure from job_ledger.labels
    where label_item_id = i.label_item_id
    order by label_id desc
    limit 1
) l on true
where i.label_set_id = %s
order by i.position
"""

_RUBRICS = """
select distinct l.rubric_fp
from job_ledger.labels l
join job_ledger.label_items i on i.label_item_id = l.label_item_id
where i.label_set_id = %s
"""

_INSERT_LABEL = """
insert into job_ledger.labels (label_item_id, is_match, unsure, rubric_fp)
values (%s, %s, %s, %s)
"""

_LABELED = """
select distinct on (i.position) i.posting_id, i.shown ->> 'title', i.shown ->> 'company',
    i.stratum, d.reason, l.is_match, l.unsure
from job_ledger.label_items i
join job_ledger.labels l on l.label_item_id = i.label_item_id
join job_ledger.decisions d on d.decision_id = i.decision_id
where i.label_set_id = %s
order by i.position, l.label_id desc
"""


def newest_version(conn: psycopg.Connection) -> str | None:
    row = conn.execute(_NEWEST_VERSION).fetchone()
    return None if row is None else row[0]


def is_current(conn: psycopg.Connection, label_set: LabelSet) -> bool:
    """Whether the matching still judges as it did when the sample was drawn."""
    rows = conn.execute(JUDGES_ALIKE, {"version": newest_version(conn)}).fetchall()
    return label_set.matcher_version in {row[0] for row in rows}


def newest_set(conn: psycopg.Connection) -> LabelSet | None:
    row = conn.execute(_NEWEST_SET).fetchone()
    return None if row is None else LabelSet(*row)


def population(conn: psycopg.Connection) -> Population:
    version = newest_version(conn)
    if version is None:
        raise ConfigError("there are no decisions to draw from yet; nothing was written")
    rows = conn.execute(_POPULATION, {"version": version}).fetchall()
    decided = tuple(Decided(*row) for row in rows if row[2] is not None)
    return Population(version, decided, len(rows) - len(decided))


def draw_set(
    conn: psycopg.Connection, *, anyway: bool = False, rng: random.Random | None = None
) -> LabelSet:
    """Draw and store a sample, or say why not. Everything is read at one moment."""
    before, conn.isolation_level = conn.isolation_level, psycopg.IsolationLevel.REPEATABLE_READ
    try:
        return _draw_set(conn, anyway, rng or secrets.SystemRandom())
    finally:
        conn.isolation_level = before


def _draw_set(conn: psycopg.Connection, anyway: bool, rng: random.Random) -> LabelSet:
    with conn.transaction():
        found = population(conn)
        if not anyway:
            _check_can_draw(newest_set(conn), found)
        chosen = draw(found, rng)
        if not chosen:
            raise ConfigError("there is no decided open posting to draw; nothing was written")
        sizes = [found.size(name) for name in STRATA]
        row = conn.execute(
            _INSERT_SET, (found.matcher_version, *sizes, found.not_decided)
        ).fetchone()
        assert row is not None
        conn.execute(
            _INSERT_ITEMS,
            (
                row[0],
                [each.posting_id for each in chosen],
                [each.decision_id for each in chosen],
                [each.stratum for each in chosen],
            ),
        )
        stored = newest_set(conn)
    assert stored is not None and stored.items == len(chosen)
    return stored


def _check_can_draw(current: LabelSet | None, found: Population) -> None:
    if current is not None and current.labeled:
        raise ConfigError(
            f"sample {current.label_set_id} has {current.labeled} label(s). A new sample would "
            "start again from none. Add --anyway to draw one; nothing was written"
        )
    matches = found.size(MATCH)
    if matches < SHARES[MATCH]:
        raise ConfigError(
            f"only {matches} open posting(s) are matches so far, and the sample wants "
            f"{SHARES[MATCH]}; {found.not_decided} are not decided yet. Wait for more daily runs, "
            "or add --anyway to draw a weaker sample now; nothing was written"
        )


# --- labeling --------------------------------------------------------------------------


def items_of(conn: psycopg.Connection, label_set: LabelSet) -> list[Item]:
    """The sample in its shown order. The query names no decision and no group."""
    rubrics = {row[0] for row in conn.execute(_RUBRICS, (label_set.label_set_id,)).fetchall()}
    if rubrics - {rubric_fingerprint()}:
        raise ConfigError(
            "the labeling rules have changed since this sample's first label, so its labels would "
            "not mean the same thing. Draw a new sample with --anyway; nothing was written"
        )
    return [Item(*row) for row in conn.execute(_ITEMS, (label_set.label_set_id,)).fetchall()]


def save(conn: psycopg.Connection, item: Item) -> None:
    conn.execute(
        _INSERT_LABEL, (item.label_item_id, item.is_match, item.unsure, rubric_fingerprint())
    )


def _clean(text: object) -> str:
    """A job board's text for a terminal: line breaks and tabs stay, other controls are '?'."""
    return "".join(
        ch if ch in "\n\t" or unicodedata.category(ch) != "Cc" else "?" for ch in str(text)
    )


def _one_line(value: object) -> str:
    return " ".join(_clean(value).split()) if value else "not stated"


def screen(item: Item, total: int) -> str:
    """One posting as text, its title repeated at the end, next to the question."""
    shown = item.shown
    places = "; ".join(_one_line(place) for place in shown.get("locations") or [])
    title = f"{_one_line(shown.get('title'))}, {_one_line(shown.get('company'))}"
    where = _one_line(shown.get("location"))
    head = [
        "=" * 72,
        f"Posting {item.position} of {total}",
        title,
        f"Location: {where}",
        f"All locations: {places or 'not stated'}",
        f"Workplace: {_one_line(shown.get('workplace_type'))}",
        f"Employment type: {_one_line(shown.get('employment_type'))}",
        "",
        _clean(shown.get("description") or "").strip() or "(no description is stored)",
        "",
        "-" * 72,
        f"{item.position} of {total}: {title} ({where})",
    ]
    if item.is_match is not None:
        answer = ("yes" if item.is_match else "no") + (", unsure" if item.unsure else "")
        head.append(f"Your answer so far: {answer}")
    return "\n".join(head)


def ask(
    items: Sequence[Item],
    *,
    store: Callable[[Item], None],
    read: Callable[[], str],
    write: Callable[[str], None],
) -> int:
    """Ask for the missing labels, saving each at once; how many are still missing.

    ``read`` gives one typed line, or "" when the input has ended.
    """
    known = list(items)
    at = _next_missing(known)
    while at is not None:
        write(screen(known[at], len(known)))
        while True:
            write(f"Match? {KEYS}")
            line = read()
            typed = "q" if line == "" else line.strip().lower().replace(" ", "")
            if typed == "q":
                return sum(item.is_match is None for item in known)
            if typed == "b" and at > 0:
                at -= 1
                break
            if typed == "b":
                write("This is the first posting.")
            elif typed in _ANSWERS:
                is_match, unsure = _ANSWERS[typed]
                answered = replace(known[at], is_match=is_match, unsure=unsure)
                store(answered)
                known[at] = answered
                at = _next_missing(known)
                break
            else:
                write("Not saved: type one of the keys, then Enter.")
    return 0


def _next_missing(items: Sequence[Item]) -> int | None:
    return next((at for at, item in enumerate(items) if item.is_match is None), None)


# --- the figures -----------------------------------------------------------------------


def labeled_of(conn: psycopg.Connection, label_set: LabelSet) -> list[Labeled]:
    """Every label beside its decision; refused until the sample is finished."""
    if not label_set.is_finished:
        raise ConfigError("the sample is not finished, so its decisions stay hidden")
    return [Labeled(*row) for row in conn.execute(_LABELED, (label_set.label_set_id,)).fetchall()]


def _percent(value: float) -> str:
    return f"{value * 100:.0f}%"


def _range(limits: Range | None) -> str:
    return "" if limits is None else f" ({_percent(limits.low)} to {_percent(limits.high)})"


def _count(share: Share) -> str:
    return f"{share.yes} of {share.labeled} labeled"


def _figure_lines(found: Figures) -> list[str]:
    precision, recall = found.matches.value, found.recall
    lines = [
        "Precision, how much of what it calls a match is one: "
        + (
            "insufficient data"
            if precision is None
            else f"{_percent(precision)}{_range(found.precision_range)}, {_count(found.matches)}"
        ),
        "Recall, how many of the true matches it judged it found: "
        + (
            f"insufficient data, {found.true_matches} true match(es) labeled"
            if recall is None
            else f"about {_percent(recall.value)}{_range(recall.range)}; "
            f"{_count(found.model_rejects)} among the postings it rejected"
        ),
    ]
    if found.rule_rejects_at_most is None:
        lines.append("Rule rejects: none were labeled")
    else:
        lines.append(
            f"Rule rejects, not part of recall: {found.rule_rejects.yes} matches in "
            f"{found.rule_rejects.labeled} audited, so at most "
            f"{found.rule_rejects_at_most * 100:.1f}% of rule rejects are matches (95%)"
        )
    return lines


def report(label_set: LabelSet, labeled: Sequence[Labeled], *, current: bool) -> str:
    """The figures of a finished sample, and every label that disagrees with the matching."""
    sizes = {"match_size": label_set.matches, "reject_size": label_set.model_rejects}
    sure = [each for each in labeled if not each.unsure]
    lines = [
        "HOW GOOD THE MATCHING IS",
        f"Sample {label_set.label_set_id}, drawn {when(label_set.drawn_at)}: {len(labeled)} open "
        f"postings, from {label_set.matches} matches, {label_set.model_rejects} rejected by the "
        f"model and {label_set.rule_rejects} rejected by rules",
        f"Matcher version {label_set.matcher_version}, labeling rules {rubric_fingerprint()[:12]}",
    ]
    if not current:
        lines.append(
            "OUT OF DATE: the matching has changed since (its model, instructions, rules or "
            "your preferences), so these figures describe the older version"
        )
    lines += ["", *_figure_lines(figures(((e.stratum, e.is_match) for e in labeled), **sizes))]
    lines.append(f"Not decided when drawn, so in no figure: {label_set.not_decided}")
    if len(sure) < len(labeled):
        lines += ["", f"WITHOUT THE {len(labeled) - len(sure)} LABEL(S) MARKED UNSURE"]
        lines += _figure_lines(figures(((e.stratum, e.is_match) for e in sure), **sizes))
    lines += [
        "",
        "The ranges cover the luck of the draw only, not mistakes in the labels.",
        "",
    ]
    wrong = [each for each in labeled if each.disagrees]
    lines.append(f"WHERE YOU AND THE MATCHING DISAGREE ({len(wrong)})")
    said = {
        MATCH: "it said match",
        MODEL_REJECT: "the model said no match",
        RULE_REJECT: "a rule said no match (a fault in the rule)",
    }
    for each in wrong:
        yours = ("yes" if each.is_match else "no") + (", unsure" if each.unsure else "")
        lines.append(f"- {each.posting_id}: {_one_line(each.title)}, {_one_line(each.company)}")
        lines.append(f"  you said {yours}; {said[each.stratum]}: {_one_line(each.reason)}")
    return "\n".join(lines) + "\n"
