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

import base64
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from fakes import START, CountingClient, FakeSource, board, not_found, posting
from job_ledger.discovery.discovery import READ_FLOOR, run_discovery
from job_ledger.discovery.results import RunReport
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
# The settings of a run after the owner uploaded another resume.
NEW_RESUME = {
    "PROFILE_TEXT": base64.b64encode(
        f"{STORY_PROFILE}- Added since: SENTINEL-NEW-RESUME\n".encode()
    ).decode()
}
DECIDED = board("greenhouse", "storyco", company="Story Co", index=1)
STORY_ID = {n: f"greenhouse:storyco:{n}" for n in range(1, 8)}


def story_settings(**environ: str) -> Any:
    """Match settings for invented secrets, with a $35 budget unless ``environ`` says otherwise."""
    from job_ledger.matching.settings import settings_from_env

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
    from job_ledger.matching.decide import run_decisions
    from job_ledger.matching.matcher import matcher_version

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
    from job_ledger.owner.owner import Mark, record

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
    from job_ledger.matching.decide import run_decisions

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
    from job_ledger.claude.messages import Usage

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


# --- Prep packets (milestone 7) ------------------------------------------------

ABOUT_URL = "https://www.example.com/about"
GONE_URL = "https://www.example.org/news"
PREP_DESCRIPTION = (
    "Story Co builds maps for hikers. You will write Python.\nThe team has five engineers."
)
# Non-ASCII and uneven spacing, as a real page's text has.
ABOUT_TEXT = (
    "About Story Co\nStory Co was founded in 2011 in Harbor City.\n"
    "Its caf\u00e9 maps cover\u00a0 40 countries. It is profitable."
)
PREP_NOW = START + timedelta(minutes=5)


def prep_settings(**environ: str) -> Any:
    from job_ledger.prep.prep import prep_settings as from_match

    return from_match(story_settings(**environ), environ)


def page(url: str = ABOUT_URL, text: str = ABOUT_TEXT, title: str | None = "About us") -> Any:
    """A page as the reader returns it."""
    from job_ledger.prep.packet import text_sha256
    from job_ledger.prep.sources import FetchedPage

    return FetchedPage(
        url=url,
        title=title,
        text=text,
        truncated=False,
        sha256=text_sha256(text),
        fetched_at=PREP_NOW,
        http_status=200,
        content_type="text/html",
    )


def blocked_page(url: str = GONE_URL) -> Any:
    from job_ledger.prep.sources import SourceFailure

    return SourceFailure(
        url=url,
        outcome="blocked",
        error_kind="robots",
        detail="robots.txt disallows this page",
        http_status=None,
        fetched_at=PREP_NOW,
    )


class FakeReader:
    """Stands in for ``sources.PageReader``: gives each address its scripted answer."""

    def __init__(self, *pages: Any) -> None:
        self.pages = {answer.url: answer for answer in pages}
        self.built: list[list[str]] = []
        self.read_urls: list[str] = []
        self.closed = False

    def __call__(self, urls: Any) -> FakeReader:
        """The factory prep is given: records the addresses it was built with."""
        self.built.append(list(urls))
        return self

    def read(self, url: str) -> Any:
        self.read_urls.append(url)
        return self.pages[url]

    def close(self) -> None:
        self.closed = True


def cite(document: int, quote: str, text: str) -> Any:
    """A citation of ``quote`` as the API places it in a document's ``text``."""
    from job_ledger.claude.messages import Citation

    start = max(text.find(quote), 0)
    return Citation(document, quote, start, start + len(quote))


def cited_reply(*lines: tuple[str, Any], **changes: Any) -> Any:
    """An extraction's answer: each line a text block after an uncited list mark."""
    from fakes import EXAMPLE_USAGE
    from job_ledger.claude.messages import ModelReply, TextPiece

    pieces = []
    for text, citations in lines:
        pieces += [TextPiece("- "), TextPiece(text, tuple(citations)), TextPiece("\n")]
    values: dict[str, Any] = {
        "stop_reason": "end_turn",
        "text": "".join(piece.text for piece in pieces),
        "usage": EXAMPLE_USAGE,
        "request_id": "req_extract",
        "refusal_category": None,
        "pieces": tuple(pieces),
    }
    return ModelReply(**{**values, **changes})


def check_reply(verdict: str = "supported", note: str = "The excerpt says so.") -> Any:
    from fakes import model_reply

    return model_reply(text=json.dumps({"verdict": verdict, "note": note}))


def suggest_reply(*suggestions: str) -> Any:
    from fakes import model_reply

    return model_reply(text=json.dumps({"suggestions": list(suggestions)}))


# One line for each way a line can end: shown, flagged, and dropped four ways.
STORY_EXTRACTION = (
    (
        "Story Co builds maps for hikers.",
        [cite(0, "Story Co builds maps for hikers.", PREP_DESCRIPTION)],
    ),
    (
        "Story Co\u2019s caf\u00e9 maps cover 40 countries and grow every year.",
        [cite(1, "Its caf\u00e9 maps cover\u00a0 40 countries.", ABOUT_TEXT)],
    ),
    ("Story Co is a great place to work.", []),
    ("Story Co covers 50 countries.", [cite(1, "maps cover 50 countries", ABOUT_TEXT)]),
    ("Story Co has five offices.", [cite(0, "The team has five engineers.", PREP_DESCRIPTION)]),
    ("Story Co makes money.", [cite(1, "It is profitable.", ABOUT_TEXT)]),
)
STORY_ANSWERS = (
    check_reply("supported"),
    check_reply("partly_supported", "The excerpt gives the count, not the growth."),
    check_reply("not_supported", "The excerpt counts engineers, not offices."),
    check_reply("not_checkable", "The excerpt is too short."),
    suggest_reply("The posting asks for Python; the profile lists a Python project."),
)


def prep_once(
    store: Any,
    claude: Any,
    reader: Any = None,
    *,
    settings: Any = None,
    day: int = 0,
    postings: list[Any] | None = None,
    before: Any = None,
    sleep: Any = lambda seconds: None,
    **options: Any,
) -> Any:
    """Read the story board once and make its prep packets; return the PrepSummary.

    ``before`` is called once the board is stored: it can mark a posting.
    """
    from job_ledger.prep.prep import run_prep

    moment = PREP_NOW + timedelta(days=day)
    summaries: list[Any] = []

    def make(run_id: int) -> None:
        if before is not None:
            before()
        summaries.append(
            run_prep(
                store=store,
                run_id=run_id,
                settings=prep_settings() if settings is None else settings,
                transport_factory=lambda key: claude,
                reader_factory=FakeReader() if reader is None else reader,
                now=lambda: moment,
                sleep=sleep,
                **options,
            )
        )

    if postings is None:
        postings = [intern(n, description_text=PREP_DESCRIPTION) for n in (1, 2, 3)]
    run_discovery(
        [DECIDED],
        client=CountingClient(),
        store=store,
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={"greenhouse": FakeSource(boards={"storyco": postings}).adapter()},
        read_floor=timedelta(0),
        before_finish=make,
    )
    (summary,) = summaries
    return summary


def prep_story(store: Any, mark: Any, add_source: Any) -> Any:
    """One packet with every kind of source and claim, for posting 1 (SPEC.md 6.4)."""
    from fakes import FakeClaude

    def before() -> None:
        mark(STORY_ID[1], "shortlisted")
        add_source(STORY_ID[1], ABOUT_URL)
        add_source(STORY_ID[1], GONE_URL)

    claude = FakeClaude([cited_reply(*STORY_EXTRACTION), *STORY_ANSWERS])
    summary = prep_once(store, claude, FakeReader(page(), blocked_page()), before=before)
    assert not claude.replies, "every scripted answer was used"
    return summary


def packet_story(conn: Any) -> int:
    """Store one address and one packet for the posting ``mark_story`` shortlisted.

    Run after ``mark_story``, so every table of the schema has rows. The packet
    is ``prep_story``'s, moved to that posting.
    """
    import dataclasses

    from fakes import MemoryStore
    from job_ledger.owner.owner import add_source
    from job_ledger.storage.store import PgStore

    made = MemoryStore()
    prep_story(made, made.mark, made.add_source)
    ((_, packet),) = made.packets
    add_source(conn, STORY_ID[2], ABOUT_URL)
    shortlist_id, run_id = conn.execute(
        "select (select owner_status_id from job_ledger.owner_status where posting_id = %s),"
        " (select max(run_id) from job_ledger.runs)",
        (STORY_ID[2],),
    ).fetchone()
    return PgStore(conn).record_packet(
        run_id,
        dataclasses.replace(
            packet,
            posting_id=STORY_ID[2],
            shortlist_id=shortlist_id,
            # Its calls were made in memory, so there is no row to name.
            claims=tuple(dataclasses.replace(c, api_call_id=None) for c in packet.claims),
        ),
    )


# --- Applications (milestone 8) --------------------------------------------------

# An invented resume, in RenderCV's format.
APPLY_RESUME: dict[str, Any] = {
    "cv": {
        "name": "Alex Example",
        "email": "alex@example.com",
        "phone": "+1 415 555 0134",
        "sections": {
            "Education": [
                {
                    "institution": "Example State University",
                    "area": "Statistics",
                    "degree": "BA",
                    "date": "Expected May 2029",
                    "highlights": ["Dean's list"],
                }
            ],
            "Experience": [
                {
                    "company": "Sample Labs",
                    "position": "Data Intern",
                    "start_date": "2026-05",
                    "end_date": "2026-08",
                    "summary": "Internal tools",
                    "highlights": [
                        "Built a *nightly* job in Python that read 12 tables",
                        "Cut report time by 40%",
                        "Wrote a guide for new interns",
                    ],
                },
                {
                    "company": "Placeholder Cafe",
                    "position": "Barista",
                    "start_date": "2025-06",
                    "end_date": "2025-09",
                    "highlights": ["Trained two new staff"],
                },
            ],
            "Projects": [
                {
                    "name": "Trail Finder (w/ Robin)",
                    "date": "2025-11",
                    "highlights": ["Mapped 30 trails with PostgreSQL", "Wrote the tests"],
                }
            ],
            "Skills": [{"label": "Languages", "details": "Python, SQL"}],
        },
    }
}
# The numbers of that resume's lines, as profile_facts gives them.
EDUCATION, LABS, NIGHTLY, CUT, GUIDE = 1, 3, 5, 6, 7
CAFE, TRAINED, TRAIL, MAPPED, TESTS, SKILLS = 8, 9, 10, 11, 12, 13
PASTED = (
    "Describe a project you are proud of.",
    "What is your expected salary?",
    "Will you now or in the future require sponsorship?",
    "Why do you want to work here?",
)


def apply_settings(**environ: str) -> Any:
    """Drafting's settings, with the profile that ``APPLY_RESUME`` gives."""
    from job_ledger.applying.drafts import draft_settings
    from job_ledger.matching.profile import build_profile

    text = build_profile(APPLY_RESUME).text
    environ = {"PROFILE_TEXT": base64.b64encode(text.encode()).decode(), **environ}
    return draft_settings(story_settings(**environ), environ)


class FakeForms:
    """Stands in for ``forms.FormReader``: gives each posting its scripted form."""

    def __init__(self, forms: dict[str, Any] | None = None) -> None:
        self.forms = forms or {}
        self.built = 0
        self.reads: list[tuple[str, str]] = []
        self.closed = False

    def __call__(self) -> FakeForms:
        self.built += 1
        return self

    def read(self, token: str, job_id: str) -> Any:
        self.reads.append((token, job_id))
        answer = self.forms.get(job_id, ())
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def close(self) -> None:
        self.closed = True


def draft_reply(bullets: Any = (NIGHTLY, CUT), answers: Any = (), **changes: Any) -> Any:
    """The draft's answer. Each of ``answers`` is (question, outcome, [(text, facts), ...])."""
    from fakes import model_reply

    body = {
        "bullets": list(bullets),
        "answers": [
            {
                "question": number,
                "outcome": outcome,
                "sentences": [{"text": text, "facts": list(facts)} for text, facts in sentences],
            }
            for number, outcome, sentences in answers
        ],
    }
    return model_reply(text=json.dumps(body), **changes)


def verdicts_reply(*verdicts: str, **changes: Any) -> Any:
    from fakes import model_reply

    body = [
        {"sentence": number, "verdict": verdict, "note": f"Invented note {number}."}
        for number, verdict in enumerate(verdicts, start=1)
    ]
    return model_reply(text=json.dumps({"verdicts": body}), **changes)


# One sentence for each way a sentence can end, for the first pasted question.
STORY_SENTENCES = (
    ("At Sample Labs, I built a nightly job in Python that read 12 tables.", (LABS, NIGHTLY)),
    ("I cut report time by 60%.", (CUT,)),
    ("I ran it all on Kubernetes.", (NIGHTLY,)),
    ("I enjoy building tools.", ()),
    ("I led the reporting work.", (CUT,)),
)


def draft_once(
    store: Any,
    claude: Any,
    forms: Any = None,
    *,
    settings: Any = None,
    day: int = 0,
    postings: list[Any] | None = None,
    before: Any = None,
    sleep: Any = lambda seconds: None,
    **options: Any,
) -> Any:
    """Read the story board once and draft its applications; return the DraftSummary."""
    from job_ledger.applying.drafts import run_drafts

    moment = PREP_NOW + timedelta(days=day)
    summaries: list[Any] = []

    def make(run_id: int) -> None:
        if before is not None:
            before()
        summaries.append(
            run_drafts(
                store=store,
                run_id=run_id,
                settings=apply_settings() if settings is None else settings,
                transport_factory=lambda key: claude,
                form_factory=FakeForms() if forms is None else forms,
                now=lambda: moment,
                sleep=sleep,
                **options,
            )
        )

    if postings is None:
        postings = [intern(n, description_text=PREP_DESCRIPTION) for n in (1, 2, 3)]
    run_discovery(
        [DECIDED],
        client=CountingClient(),
        store=store,
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={"greenhouse": FakeSource(boards={"storyco": postings}).adapter()},
        read_floor=timedelta(0),
        before_finish=make,
    )
    (summary,) = summaries
    return summary


def application_story(store: Any, mark: Any, ask: Any) -> Any:
    """One application with every kind of question and sentence, for posting 1."""
    from fakes import FakeClaude

    def before() -> None:
        mark(STORY_ID[1], "shortlisted")
        ask(STORY_ID[1], PASTED)

    claude = FakeClaude(
        [
            draft_reply(
                (CUT, NIGHTLY, MAPPED), [(1, "drafted", STORY_SENTENCES), (4, "no_fact", [])]
            ),
            verdicts_reply("supported", "not_supported"),
        ]
    )
    summary = draft_once(store, claude, before=before)
    assert not claude.replies, "every scripted answer was used"
    return summary


def stored_application(conn: Any) -> int:
    """Store a request, an application and an approval for the posting ``mark_story``
    shortlisted. Run after ``mark_story``, so every table of the schema has rows."""
    import dataclasses

    from fakes import MemoryStore
    from job_ledger.owner import application_view
    from job_ledger.storage.store import PgStore

    made = MemoryStore()
    application_story(made, made.mark, made.ask)
    ((_, application),) = made.applications
    application_view.ask(conn, STORY_ID[2], PASTED)
    request_id, run_id = conn.execute(
        "select (select max(request_id) from job_ledger.application_requests),"
        " (select max(run_id) from job_ledger.runs)"
    ).fetchone()
    number = PgStore(conn).record_application(
        run_id, dataclasses.replace(application, posting_id=STORY_ID[2], request_id=request_id)
    )
    application_view.record_approval(conn, number, "ab" * 32)
    return number


# --- Ratings of the matches -------------------------------------------------


def rate_settings(**environ: str) -> Any:
    from job_ledger.matching import rating

    return rating.rate_settings(story_settings(**environ), environ)


def rating_reply(experience: int = 4, chance: int = 3, **changes: Any) -> Any:
    """A rating as the API would send it. ``text`` replaces the JSON answer when given."""
    import json

    from fakes import model_reply

    answer = {
        "experience_reason": "Builds the example service from the ground up.",
        "experience": experience,
        "chance_reason": "Asks for one language the profile shows.",
        "chance": chance,
    }
    return model_reply(**{"text": json.dumps(answer), **changes})


def rate_once(
    store: Any,
    claude: Any,
    *,
    environ: Mapping[str, str] | None = None,
    settings: Any = None,
    day: int = 0,
    postings: list[Any] | None = None,
    outcomes: Any = ("match",) * 20,
    before: Any = None,
    sleep: Any = lambda seconds: None,
    **options: Any,
) -> Any:
    """Read the story board once, decide it with ``outcomes`` and rate the matches.

    Returns the RatingSummary. ``environ`` changes the settings of both steps, and
    ``settings`` the rating's alone. ``before`` is called between the two: it can
    mark a posting.
    """
    from fakes import FakeClaude, model_reply
    from job_ledger.matching.decide import run_decisions
    from job_ledger.matching.rating import run_ratings

    moment = PREP_NOW + timedelta(days=day)
    summaries: list[Any] = []

    def finish(run_id: int) -> None:
        run_decisions(
            store=store,
            run_id=run_id,
            settings=story_settings(**(environ or {})),
            transport_factory=lambda key: FakeClaude([model_reply(each) for each in outcomes]),
            now=lambda: moment,
        )
        if before is not None:
            before()
        summaries.append(
            run_ratings(
                store=store,
                run_id=run_id,
                settings=rate_settings(**(environ or {})) if settings is None else settings,
                transport_factory=lambda key: claude,
                now=lambda: moment,
                sleep=sleep,
                **options,
            )
        )

    if postings is None:
        # Posted 40 days, 2 days and 10 days before the run, so 2 comes first.
        ages = {1: 40, 2: 2, 3: 10}
        postings = [intern(n, vendor_date=START - timedelta(days=age)) for n, age in ages.items()]
    run_discovery(
        [DECIDED],
        client=CountingClient(),
        store=store,
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={"greenhouse": FakeSource(boards={"storyco": postings}).adapter()},
        read_floor=timedelta(0),
        before_finish=finish,
    )
    return summaries[0]


def rating_story(conn: Any) -> Any:
    """Rate the matches stored so far that the owner has not applied to. Run after
    ``mark_story``, so that every table of the schema has rows."""
    from fakes import FakeClaude
    from job_ledger.matching.rating import run_ratings
    from job_ledger.storage.store import PgStore

    (run_id,) = conn.execute("select max(run_id) from job_ledger.runs").fetchone()
    return run_ratings(
        store=PgStore(conn),
        run_id=run_id,
        settings=rate_settings(),
        transport_factory=lambda key: FakeClaude([rating_reply(5, 4)] * 20),
        now=lambda: START + timedelta(days=1, minutes=5),
    )


# --- Rough scores of the public list's jobs ---------------------------------


def rough_settings(**environ: str) -> Any:
    from job_ledger.matching import rough

    return rough.rough_settings(story_settings(**environ), environ)


def rough_item(number: int, fits: bool = True, experience: int = 4, chance: int = 3) -> Any:
    """One job of a rough answer."""
    return {
        "number": number,
        "reason": "An invented reason: the title names the work.",
        "fits": fits,
        "experience": experience,
        "chance": chance,
    }


def rough_reply(*items: Any, **changes: Any) -> Any:
    """An answer about several jobs: each a number, for ``rough_item``, or the item itself.

    ``text`` replaces the JSON answer when given.
    """
    from fakes import model_reply

    jobs = [rough_item(item) if isinstance(item, int) else item for item in items]
    return model_reply(**{"text": json.dumps({"jobs": jobs}), **changes})


def store_with_list(conn: Any) -> Any:
    """The PostgreSQL store, with what the list's step, the owner and the site write.

    The names are the in-memory store's, so one story can be told to both.
    """
    from job_ledger.owner import owner
    from job_ledger.public_list.entries import TRACKER_LINK
    from job_ledger.storage.store import PgStore

    class ListStore(PgStore):
        def keep_list(self, run_id: int, jobs: Any, at: datetime) -> None:
            for job in jobs:
                url = f"https://jobs.example.com/{job.entry_id}"
                values = (job.entry_id, url, job.company, job.title, job.posted_at, at, at, run_id)
                conn.execute(
                    "insert into job_ledger.listed_jobs (entry_id, url, company_name, title,"
                    " posted_at, first_listed_at, last_listed_at, last_run_id, locations, kind,"
                    " preferred_location) values (%s, %s, %s, %s, %s, %s, %s, %s, '[]', %s, false)"
                    " on conflict (entry_id) do update set last_run_id = excluded.last_run_id,"
                    " last_listed_at = excluded.last_listed_at",
                    (*values, job.kind),
                )
                if job.posting_id is not None:
                    conn.execute(
                        "insert into job_ledger.second_source_entries (entry_id, url, company_name,"
                        " title, posted_at, first_listed_at, last_listed_at, last_run_id, locations,"
                        " ats, region, external_id, posting_id) values"
                        " (%s, %s, %s, %s, %s, %s, %s, %s, '[]', 'greenhouse', 'global', '1', %s)"
                        " on conflict (entry_id) do update set last_run_id = excluded.last_run_id",
                        (*values, job.posting_id),
                    )

        def mark(self, posting_id: str, status: str) -> None:
            applied_on = START.date() if status == "applied" else None
            owner.record(conn, posting_id, owner.Mark(status, applied_on))

        def track(self, entry_id: str, status: str, posting_id: str | None = None) -> None:
            conn.execute(
                "with tracked as (insert into job_ledger.outside_jobs"
                " (source, source_key, company, title, posting_id)"
                " values ('simplify', %s, 'Listed Co', 'Intern', %s) returning outside_job_id)"
                " insert into job_ledger.outside_status (outside_job_id, status)"
                " select outside_job_id, %s from tracked",
                (TRACKER_LINK + entry_id, posting_id, status),
            )

    return ListStore(conn)


def rough_once(
    store: Any,
    claude: Any,
    jobs: Any = None,
    *,
    environ: Mapping[str, str] | None = None,
    settings: Any = None,
    day: int = 0,
    postings: Any = (),
    outcomes: Any = None,
    before: Any = None,
    sleep: Any = lambda seconds: None,
    **options: Any,
) -> Any:
    """One daily run: read the story board, the list, decide, and score the list's jobs.

    Returns the RoughSummary. ``jobs`` are what the list names, or None when it
    could not be read. Without ``outcomes`` no posting is judged, as when the
    matching cap is spent. ``environ`` changes the settings of both steps, and
    ``settings`` the scores' alone. ``before`` is called just before the scores.
    """
    from fakes import FakeClaude, model_reply
    from job_ledger.matching.decide import run_decisions
    from job_ledger.matching.rough import run_roughs

    moment = PREP_NOW + timedelta(days=day)
    judged = dict(environ or {}) if outcomes else {**(environ or {}), "MATCH_RUN_CAP_USD": "0"}
    summaries: list[Any] = []

    def finish(run_id: int) -> None:
        if jobs is not None:
            store.keep_list(run_id, jobs, moment)
        run_decisions(
            store=store,
            run_id=run_id,
            settings=story_settings(**judged),
            transport_factory=lambda key: FakeClaude([model_reply(each) for each in outcomes]),
            now=lambda: moment,
        )
        if before is not None:
            before()
        summaries.append(
            run_roughs(
                store=store,
                run_id=run_id,
                settings=rough_settings(**(environ or {})) if settings is None else settings,
                transport_factory=lambda key: claude,
                now=lambda: moment,
                sleep=sleep,
                **options,
            )
        )

    run_discovery(
        [DECIDED],
        client=CountingClient(),
        store=store,
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={"greenhouse": FakeSource(boards={"storyco": list(postings)}).adapter()},
        read_floor=timedelta(0),
        before_finish=finish,
    )
    return summaries[0]


def rough_story(conn: Any) -> Any:
    """Score the jobs of the list stored so far. Run after ``miss_story``, so that every
    table of the schema has rows."""
    from fakes import FakeClaude
    from job_ledger.matching.rough import run_roughs
    from job_ledger.storage.store import PgStore

    (run_id,) = conn.execute("select max(run_id) from job_ledger.runs").fetchone()
    return run_roughs(
        store=PgStore(conn),
        run_id=run_id,
        settings=rough_settings(),
        transport_factory=lambda key: FakeClaude([rough_reply(1)] * 20),
        now=lambda: LIST_START + timedelta(minutes=10),
    )


# --- Jobs from the owner's own lists ------------------------------------------


def outside_story(conn: Any) -> None:
    """One job the tool does not hold, applied to and then rejected, and one it
    holds as a posting. The dashboard writes these rows; here they are plain."""
    conn.execute(
        "insert into job_ledger.outside_jobs"
        " (source, source_key, company, title, location, url, note, posting_id) values"
        " ('simplify', 'https://jobs.example.com/1', 'Example Beta', 'Robotics Intern',"
        "  'Example City', 'https://jobs.example.com/1', null, null),"
        " ('spreadsheet', 'Story Co | Intern', 'Story Co', 'Intern', null, null,"
        f"  'An invented note', '{STORY_ID[4]}')"
    )
    conn.execute(
        "insert into job_ledger.outside_status (outside_job_id, status, applied_on)"
        " select outside_job_id, each.status, each.applied_on from job_ledger.outside_jobs,"
        " (values (1, 'applied', date '2026-01-05'), (2, 'oa_todo', null), (3, 'rejected', null))"
        " as each (position, status, applied_on) where source = 'simplify' order by each.position"
    )
    # A note on the first, and one on a posting, taken away again.
    conn.execute(
        "insert into job_ledger.job_notes (outside_job_id, note)"
        " select outside_job_id, 'An invented' || chr(10) || 'note' from job_ledger.outside_jobs"
        " where source = 'simplify'"
    )
    for note in ("Another invented note", ""):
        conn.execute(
            "insert into job_ledger.job_notes (posting_id, note) values (%s, %s)",
            (STORY_ID[4], note),
        )


# --- Hand labels ------------------------------------------------------------


def label_story(conn: Any) -> Any:
    """Draw a sample from the decisions stored so far and answer yes to all of it."""
    import random
    from dataclasses import replace

    from job_ledger.owner import labels

    drawn = labels.draw_set(conn, anyway=True, rng=random.Random(1))
    for item in labels.items_of(conn, drawn):
        labels.save(conn, replace(item, is_match=True))
    stored = labels.newest_set(conn)
    assert stored is not None and stored.is_finished
    return stored


# --- The public list --------------------------------------------------------
#
# One board whose feed is compared with an invented public list. The IDs have
# the length of real ones, because the list is matched on them alone.

LISTED = board("greenhouse", "listco", company="List Co", index=1)
LIST_URL = "https://raw.githubusercontent.com/example/openings/main/listings.json"
LIST_START = START + timedelta(days=400)


def number(of: int) -> str:
    return str(4_000_000 + of)


def on_board(of: int, token: str = "listco") -> str:
    """The address the list gives for one posting of a Greenhouse board."""
    return f"https://job-boards.greenhouse.io/{token}/jobs/{number(of)}"


def list_entry(url: str, **changes: Any) -> dict[str, Any]:
    """One entry as the public list writes it, for an internship in the wanted country."""
    entry = {
        "id": str(uuid5(NAMESPACE_URL, url)),
        "url": url,
        "company_name": "Listed Co",
        "title": "Software Engineering Intern",
        "locations": ["Harbor City, CA"],
        "active": True,
        "is_visible": True,
        "date_posted": 1_790_000_000,
        "date_updated": 1_790_000_000,
        "terms": ["Summer 2027"],
    }
    entry.update(changes)
    return entry


class FakeList(CountingClient):
    """Stands in for the client that reads the public list."""

    def __init__(self, content: Any, **more: Any) -> None:
        super().__init__(count_robots=True, **more)
        self.content = content
        self.asked: list[str] = []
        self.closed = False

    def get_json(self, url: str, params: Any = None) -> Any:
        self.requests_sent += 1
        self.asked.append(url)
        if isinstance(self.content, Exception):
            raise self.content
        return self.content

    def close(self) -> None:
        self.closed = True


def listed_intern(of: int, **changes: Any) -> Any:
    values = {"title": "Software Engineering Intern", "location": "Harbor City, CA"}
    values["locations"] = ("Harbor City, CA",)
    return posting(LISTED, number(of), **{**values, **changes})


def compare_once(
    conn: Any, postings: Any, content: Any, *, days: float = 0, boards: Any = (LISTED,), **more: Any
) -> Any:
    """Read the board, then compare it with the list, as the daily run does. Returns the summary."""
    from job_ledger.public_list.second_source import run_miss_rate
    from job_ledger.storage.store import PgStore

    moment = LIST_START + timedelta(days=days)
    content_of_board = postings if isinstance(postings, Exception) else list(postings)
    client = FakeList(content, **more)
    result: list[Any] = []

    def check(run_id: int) -> None:
        result.append(
            run_miss_rate(
                conn=conn,
                run_id=run_id,
                url=LIST_URL,
                prefs=story_settings().preferences,
                client_factory=lambda: client,
                user_agent="example-reader/1.0",
                now=lambda: moment + timedelta(minutes=5),
            )
        )

    run_discovery(
        list(boards),
        client=CountingClient(),
        store=PgStore(conn),
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=22,
        adapters={"greenhouse": FakeSource(boards={"listco": content_of_board}).adapter()},
        before_finish=check,
    )
    assert client.closed
    return result[0]


def miss_story(conn: Any) -> Any:
    """Nine jobs in the feed, eight of them on the list, which has two more of a board not read."""
    feed = [listed_intern(n) for n in range(1, 10)]
    entries = [list_entry(on_board(n)) for n in range(1, 9)]
    entries += [list_entry(on_board(n, "newco"), date_posted=1_790_000_000 + n) for n in (21, 22)]
    return compare_once(conn, feed, entries)
