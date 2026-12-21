"""A four-day story used to test a store: the same script runs against the
in-memory store and against PostgreSQL, so the two cannot drift apart.

Day 1  The board is read for the first time: postings 1, 2 and 3 are backlog.
       A second board does not exist (404).
Day 2  Posting 1 has new content, posting 2 has a new link only, posting 3 is
       gone and posting 4 appears.
Day 3  The read fails, so nothing changes.
Day 4  Posting 3 is back, posting 4 is gone and posting 1 is as it was.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from fakes import START, CountingClient, FakeSource, board, not_found, posting
from job_ledger.discovery import READ_FLOOR, RunReport, run_discovery
from job_ledger.models import ErrorKind, FetchError

MAIN = board("greenhouse", "exampleco", company="Example Co", index=1)
MISSING = board("greenhouse", "nosuchboard", company="Missing Co", index=2)
UNSUPPORTED = board("workday", "sampleco", company="Sample Co", index=3)
BOARDS = [MAIN, MISSING, UNSUPPORTED]

ID = {n: f"greenhouse:exampleco:{n}" for n in range(1, 5)}


def _day(number: int) -> dict[str, Any]:
    one = posting(MAIN, "1")
    two = posting(MAIN, "2", title="Data Engineer")
    three = posting(MAIN, "3", title="Product Designer")
    four = posting(MAIN, "4", title="Account Manager")
    content: dict[int, Any] = {
        1: [one, two, three],
        2: [
            posting(MAIN, "1", description_text="The role has been rewritten."),
            posting(MAIN, "2", title="Data Engineer", url="https://careers.example.com/2"),
            four,
        ],
        3: FetchError(ErrorKind.HTTP_ERROR, "HTTP 503 after every attempt", 503),
        4: [
            posting(MAIN, "1", description_text="The role has been rewritten."),
            posting(MAIN, "2", title="Data Engineer", url="https://careers.example.com/2"),
            three,
        ],
    }
    return {"exampleco": content[number], "nosuchboard": not_found()}


def run_day(
    store: Any, number: int, *, read_floor: timedelta = READ_FLOOR, hours: float = 0
) -> RunReport:
    """Run one day of the story against ``store``, ``hours`` after the usual time."""
    source = FakeSource(boards=_day(number))
    moment = START + timedelta(days=number - 1, hours=hours)
    return run_discovery(
        BOARDS,
        client=CountingClient(),
        store=store,
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=26,
        adapters={"greenhouse": source.adapter()},
        read_floor=read_floor,
    )


def run_days(store: Any, days: int = 4) -> list[RunReport]:
    """Run the story from day 1 and return one report per day."""
    return [run_day(store, number) for number in range(1, days + 1)]


def counts(report: RunReport) -> dict[str, int | None]:
    """The main board's posting counts in one report."""
    record = report.records[0]
    return {
        "seen": record.postings_seen,
        "new": record.postings_new,
        "backlog": record.postings_backlog,
        "changed": record.postings_changed,
        "closed": record.postings_closed,
        "reopened": record.postings_reopened,
    }


EXPECTED_COUNTS = [
    {"seen": 3, "new": 0, "backlog": 3, "changed": 0, "closed": 0, "reopened": 0},
    {"seen": 3, "new": 1, "backlog": 0, "changed": 1, "closed": 1, "reopened": 0},
    {"seen": None, "new": None, "backlog": None, "changed": None, "closed": None, "reopened": None},
    {"seen": 3, "new": 0, "backlog": 0, "changed": 0, "closed": 1, "reopened": 1},
]

EXPECTED_EVENTS = {
    ID[1]: ["first_seen", "changed"],
    ID[2]: ["first_seen"],
    ID[3]: ["first_seen", "closed", "reopened"],
    ID[4]: ["first_seen", "closed"],
}

EXPECTED_OPEN = {ID[1], ID[2], ID[3]}


# --- Decisions --------------------------------------------------------------
#
# A two-day story for the decision queue (plan 3.5), run the same way against
# both stores so their candidate order cannot drift apart.
#
# Day 1  The board is read for the first time: postings 1 to 4 and 7 are
#        backlog. 3 is refused, 2 and 4 match, 1 gets an invalid answer, and
#        7 has no description.
# Day 2  Posting 2 has new content and posting 5 appears. The queue is 5 and 2
#        (an event this run, newest first), then 7 (not decided), then 3 and 1
#        (the model's answer failed last time), newest first; 4 stays decided.

STORY_PROFILE = "# Profile for matching\n\n- B.S. in Example Studies\n"
STORY_PREFERENCES = """
[search]
employment_types = ["internship"]
seasons = ["Summer 2027"]
[roles]
families = ["Software engineering"]
[locations]
country = "US"
[locations.areas]
"Example Bay" = ["Harbor City"]
"""
DECIDED = board("greenhouse", "storyco", company="Story Co", index=1)
STORY_ID = {n: f"greenhouse:storyco:{n}" for n in range(1, 8)}


def story_settings(**environ: str) -> Any:
    """Match settings for invented secrets, with a $35 budget unless ``environ`` says otherwise."""
    import base64

    from job_ledger.decide import settings_from_env

    values = {
        "PROFILE_TEXT": base64.b64encode(STORY_PROFILE.encode()).decode(),
        "PREFERENCES_TOML": base64.b64encode(STORY_PREFERENCES.encode()).decode(),
        "CLAUDE_MONTHLY_BUDGET_USD": "35",
        "ANTHROPIC_API_KEY": "test-key",
        **environ,
    }
    settings = settings_from_env(values)
    assert settings is not None
    return settings


def intern(number: int | str, **changes: Any) -> Any:
    """An internship posting that passes the free rules."""
    values: dict[str, Any] = {
        "title": "Software Engineering Intern",
        "location": "Harbor City, CA",
        "locations": ("Harbor City, CA",),
        "description_text": "Build the example service in summer 2027.",
    }
    values.update(changes)
    return posting(DECIDED, str(number), **values)


def _story_day(number: int) -> list[Any]:
    old = START - timedelta(days=30)
    day_one = [
        intern(1, vendor_date=old),
        intern(2, vendor_date=START - timedelta(days=2)),
        intern(3),
        intern(4, vendor_date=START - timedelta(days=10)),
        intern(7, description_text="  "),
    ]
    if number == 1:
        return day_one
    changed = intern(2, vendor_date=START - timedelta(days=2), description_text="Rewritten.")
    return [day_one[0], changed, *day_one[2:], intern(5)]


def decision_story(store: Any) -> list[list[Any]]:
    """Run the two days, deciding each, and return each day's queue as the store gave it."""
    from fakes import FakeClaude, model_reply
    from job_ledger.decide import run_decisions
    from job_ledger.matcher import matcher_version

    settings = story_settings()
    version = matcher_version(settings.model, settings.profile_fp, settings.preferences_fp).id
    replies = {
        1: [
            model_reply(stop_reason="refusal", refusal_category="general_harms"),
            model_reply("match"),
            model_reply("match"),
            model_reply(text="not an answer"),
        ],
        2: [model_reply("match")] * 4,
    }
    queues: list[list[Any]] = []
    for number in (1, 2):
        moment = START + timedelta(days=number - 1)
        claude = FakeClaude(replies[number])

        def decide(run_id: int, moment: datetime = moment, claude: Any = claude) -> None:
            queues.append(list(store.decision_candidates(run_id, version)))
            run_decisions(
                store=store,
                run_id=run_id,
                settings=settings,
                transport_factory=lambda key: claude,
                now=lambda: moment,
            )

        source = FakeSource(boards={"storyco": _story_day(number)})
        run_discovery(
            [DECIDED],
            client=CountingClient(),
            store=store,
            now=lambda moment=moment: moment,
            triggered_by="test",
            code_version="test",
            request_cap=22,
            adapters={"greenhouse": source.adapter()},
            read_floor=timedelta(0),
            before_finish=decide,
        )
        assert not claude.replies, "every scripted answer was used"
    return queues


# The owner's statuses on the story's postings (SPEC.md, A69), written as the
# owner's command-line tool writes them: one posting shortlisted, one applied,
# and one dismissed and then unmarked.
EXPECTED_MARKS = {
    STORY_ID[2]: ["shortlisted"],
    STORY_ID[4]: ["applied"],
    STORY_ID[5]: ["dismissed", "cleared"],
}


def mark_story(conn: Any) -> None:
    """Store the owner's statuses of EXPECTED_MARKS. Run after ``decision_story``."""
    from job_ledger.owner import Mark, record

    record(conn, STORY_ID[2], Mark("shortlisted"))
    record(conn, STORY_ID[4], Mark("applied", applied_on=START.date()))
    record(conn, STORY_ID[5], Mark("dismissed", reason="Invented reason: the team is too far."))
    record(conn, STORY_ID[5], Mark("cleared"))


def queue_of(candidates: list[Any]) -> list[tuple[str, int]]:
    return [(item.posting_id, item.priority) for item in candidates]


EXPECTED_QUEUES = [
    # Day 1: all backlog, newest first by the vendor's date where it is earlier.
    [(STORY_ID[n], 2) for n in (3, 7, 2, 4, 1)],
    [
        (STORY_ID[5], 1),
        (STORY_ID[2], 1),
        (STORY_ID[7], 2),
        (STORY_ID[3], 3),
        (STORY_ID[1], 3),
    ],
]


def decide_once(
    store: Any, postings: list[Any], settings: Any, claude: Any, *, day: int = 0
) -> tuple[Any, Any]:
    """Read the story board once with ``postings`` and decide: (RunReport, DecisionSummary)."""
    from job_ledger.decide import run_decisions

    moment = START + timedelta(days=day)
    summaries: list[Any] = []

    def decide(run_id: int) -> None:
        summaries.append(
            run_decisions(
                store=store,
                run_id=run_id,
                settings=settings,
                transport_factory=lambda key: claude,
                now=lambda: moment,
            )
        )

    result = run_discovery(
        [DECIDED],
        client=CountingClient(),
        store=store,
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={"greenhouse": FakeSource(boards={"storyco": postings}).adapter()},
        read_floor=timedelta(0),
        before_finish=decide,
    )
    (summary,) = summaries
    return result, summary


def worked_example() -> tuple[Any, Any]:
    """SPEC.md 6.5's worked example: three calls, the third cut off, four postings deferred."""
    from fakes import EXAMPLE_USAGE, FakeClaude, MemoryStore, model_reply
    from job_ledger.claude import Usage

    claude = FakeClaude(
        [
            model_reply("match", usage=EXAMPLE_USAGE),
            model_reply(
                "no_match",
                "term",
                usage=Usage(input_tokens=2_200, cache_read=3_000, output_tokens=450),
            ),
            model_reply(
                stop_reason="max_tokens",
                usage=Usage(input_tokens=1_500, cache_read=3_000, output_tokens=4_000),
            ),
        ]
    )
    postings = [intern(n) for n in range(1, 8)]
    return decide_once(MemoryStore(), postings, story_settings(MATCH_RUN_CAP_USD="0.20"), claude)
