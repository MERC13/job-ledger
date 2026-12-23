"""A story of text retention (SPEC.md A32), run alike against the in-memory store and
PostgreSQL, so the two cannot drift apart. Every company and posting is invented.

Day 0    Three boards are read and their postings decided: Keep Co (k1, k2, k3),
         Drop Co (d1, d2) and Gone Co (g1). Each board hands out an ETag.
Day 1    Gone Co leaves the list. k3 closes.
Day 2    Drop Co leaves the list. Keep Co answers "not changed" (HTTP 304).
Day 91   89 days 23 hours after day 1 nothing goes; at 90 days k3 (closed) and
         g1 (open on Gone Co) lose their text, and Gone Co forgets its ETag.
         A second removal at the same moment removes nothing.
Day 92   d1 and d2 lose their text, and Drop Co forgets its ETag.
Day 93   Drop Co is back: it is read in full (no If-None-Match), d1 comes back
         with the same fingerprints and gets its text back without an event,
         d2 is gone and closes, d3 is new. k3 reopens with its text. k3 and d3
         are decided, and the model reads their whole descriptions.
Day 94   A new matcher version: only open postings on listed boards are
         candidates, each with its text.
Day 199  Keep Co's read fails. At day 200 its open postings keep their text.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from fakes import START, CountingClient, FakeClaude, FakeSource, board, model_reply, posting
from job_ledger.boards import Adapter, FetchResult, Validator
from job_ledger.discovery.discovery import run_discovery
from job_ledger.discovery.results import RunReport
from job_ledger.maintenance.retention import RetentionSummary, prune_text
from job_ledger.models import BoardConfig, ErrorKind, FetchError

KEEP = board("greenhouse", "keepco", company="Keep Co", index=1)
DROP = board("greenhouse", "dropco", company="Drop Co", index=2)
GONE = board("greenhouse", "goneco", company="Gone Co", index=3)
NAMES = ("keepco", "dropco", "goneco", "Keep Co", "Drop Co", "Gone Co", "Intern")


def day(number: float) -> datetime:
    return START + timedelta(days=number)


def job(of: BoardConfig, name: str, **changes: Any) -> Any:
    """An internship posting that passes the free rules, with a description of its own."""
    values: dict[str, Any] = {
        "title": "Software Engineering Intern",
        "location": "Harbor City, CA",
        "locations": ("Harbor City, CA",),
        "description_text": f"Build the example service in summer 2027 ({name}).",
    }
    values.update(changes)
    return posting(of, name, **values)


def posting_id(of: BoardConfig, name: str) -> str:
    return f"greenhouse:{of.token}:{name}"


class RecordingSource(FakeSource):
    """A FakeSource that records, per board token, the ETag each read sent back."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.sent: list[tuple[str, str | None]] = []

    def adapter(self, name: str = "greenhouse", *, proves_complete: bool = True) -> Adapter:
        inner = super().adapter(name, proves_complete=proves_complete)

        def fetch(client: Any, of: BoardConfig, validator: Validator | None = None) -> FetchResult:
            self.sent.append((of.token, validator.etag if validator else None))
            return inner.fetch(client, of, validator)

        return Adapter(
            inner.name, inner.api_host, fetch, inner.board_path, proves_complete=proves_complete
        )


def read(
    store: Any,
    number: float,
    boards: list[BoardConfig],
    source: FakeSource,
    before_finish: Callable[[int], None] | None = None,
) -> RunReport:
    moment = day(number)
    return run_discovery(
        boards,
        client=CountingClient(),
        store=store,
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=2 * len(boards) + 20,
        adapters={"greenhouse": source.adapter()},
        read_floor=timedelta(0),
        before_finish=before_finish,
    )


def not_read(store: Any, number: float, boards: list[BoardConfig]) -> RunReport:
    """A run in which no system reads the boards: each is recorded as unsupported."""
    moment = day(number)
    return run_discovery(
        boards,
        client=CountingClient(),
        store=store,
        now=lambda: moment,
        triggered_by="test",
        code_version="test",
        request_cap=20,
        adapters={},
        read_floor=timedelta(0),
    )


def decider(
    store: Any, number: float, settings: Any, claude: Any, queues: list[list[Any]]
) -> Callable[[int], None]:
    """A hook that records the run's queue, then decides it."""
    from job_ledger.matching.decide import run_decisions
    from job_ledger.matching.matcher import matcher_version

    moment = day(number)

    def hook(run_id: int) -> None:
        store.mark_unlisted(run_id)
        version = matcher_version(settings.model, settings.profile_fp, settings.preferences_fp)
        store.ensure_matcher_version(version, moment)
        queues.append(list(store.decision_candidates(run_id, version.id)))
        run_decisions(
            store=store,
            run_id=run_id,
            settings=settings,
            transport_factory=lambda key: claude,
            now=lambda: moment,
        )

    return hook


def prune(store: Any, at: datetime, **options: Any) -> RetentionSummary:
    return prune_text(store, now=at, **options)


def counts(summary: RetentionSummary) -> dict[str, Any]:
    """What both stores must report alike: counts and dates, not sizes in bytes."""
    return {
        "removed": summary.removed.postings,
        "would_remove": summary.would_remove if summary.dry_run else None,
        "waiting_for_cap": summary.waiting_for_cap,
        "held": summary.after.held,
        "within_window": summary.after.within_window,
        "next_eligible_at": summary.next_eligible_at,
        "removed_in_all": summary.after.removed_in_all,
        "boards_etag_cleared": summary.removed.boards_etag_cleared,
        "vacuumed": summary.vacuumed,
    }


def memory_state(store: Any) -> dict[str, Any]:
    """The rows the story looks at, from the in-memory store."""
    return {
        "postings": {
            key: (row["status"], row["posting"].description_text, row["text_cleared_at"])
            for key, row in sorted(store.postings.items())
        },
        "boards": {
            row["token"]: (row["listed"], row["unlisted_at"], row["validator"] is not None)
            for row in sorted(store.boards.values(), key=lambda row: row["token"])
        },
        "events": {key: store.events_of(key) for key in sorted(store.postings)},
        "decisions": len(store.decisions),
    }


def story(store: Any, look: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run the story against ``store``; ``look`` reads its rows. Returns what was seen."""
    from scenario import story_settings

    seen: dict[str, Any] = {}
    source = RecordingSource(
        boards={
            "keepco": [job(KEEP, "k1"), job(KEEP, "k2"), job(KEEP, "k3")],
            "dropco": [job(DROP, "d1"), job(DROP, "d2")],
            "goneco": [job(GONE, "g1")],
        },
        etags={"keepco": '"k-1"', "dropco": '"d-1"', "goneco": '"g-1"'},
    )
    settings = story_settings()
    queues: list[list[Any]] = []
    claude = FakeClaude([model_reply("match")] * 6)
    read(store, 0, [KEEP, DROP, GONE], source, decider(store, 0, settings, claude, queues))

    source.boards["keepco"] = [job(KEEP, "k1"), job(KEEP, "k2")]
    source.etags["keepco"] = '"k-2"'
    read(store, 1, [KEEP, DROP], source)
    read(store, 2, [KEEP], source)
    seen["day 2"] = look()

    almost = day(1) + timedelta(days=89, hours=23)
    seen["89 days 23 hours"] = counts(prune(store, almost))
    seen["after 89 days 23 hours"] = look()
    seen["dry run at 90 days"] = counts(prune(store, day(91), dry_run=True))
    seen["after the dry run"] = look()
    seen["90 days"] = counts(prune(store, day(91)))
    seen["after 90 days"] = look()
    seen["again at 90 days"] = counts(prune(store, day(91)))
    seen["day 92"] = counts(prune(store, day(92)))
    seen["after day 92"] = look()

    # Drop Co is back; its ETag would still match if it were sent.
    source.boards["dropco"] = [job(DROP, "d1"), job(DROP, "d3")]
    source.boards["keepco"] = [job(KEEP, "k1"), job(KEEP, "k2"), job(KEEP, "k3")]
    source.etags["keepco"] = '"k-3"'
    source.sent.clear()
    back = FakeClaude([model_reply("match")] * 2)
    read(store, 93, [KEEP, DROP], source, decider(store, 93, settings, back, queues))
    seen["etags sent on day 93"] = sorted(source.sent)
    seen["descriptions the model read on day 93"] = sorted(
        request.messages[0]["content"] for request in back.create_calls
    )
    seen["after day 93"] = look()
    seen["day 93"] = counts(prune(store, day(93)))

    no_budget = story_settings(CLAUDE_MODEL="claude-sonnet-5-5", CLAUDE_MONTHLY_BUDGET_USD="0")
    read(store, 94, [KEEP, DROP], source, decider(store, 94, no_budget, FakeClaude(), queues))
    seen["queues"] = [
        [(candidate.posting_id, candidate.text.description) for candidate in queue]
        for queue in queues
    ]

    source.boards["keepco"] = FetchError(ErrorKind.NETWORK, "the connection failed")
    read(store, 199, [KEEP, DROP], source)
    seen["day 200"] = counts(prune(store, day(200)))
    seen["after day 200"] = look()
    return seen


def cleared_ids(state: dict[str, Any]) -> list[str]:
    """The postings whose text is gone, in a state that ``look`` returned."""
    return sorted(key for key, row in state["postings"].items() if row[2] is not None)


def cap_story(store: Any, look: Callable[[], dict[str, Any]]) -> list[Any]:
    """Four postings close over three days, two of them together; the cap is 2.

    Oldest first, and between two that closed together the stable ID in the
    "C" collation's order: Zed before alpha.
    """
    names = ["1", "2", "3", "Zed", "alpha"]
    source = FakeSource(boards={"keepco": [job(KEEP, name) for name in names]})
    read(store, 0, [KEEP], source)
    for number, still_open in ((1, ("2", "3", "Zed", "alpha")), (2, ("2", "3")), (3, ("3",))):
        source.boards["keepco"] = [job(KEEP, name) for name in still_open]
        read(store, number, [KEEP], source)
    first = prune(store, day(93), cap=2, batch=1)
    after_first = cleared_ids(look())
    second = prune(store, day(93), cap=2)
    return [counts(first), after_first, counts(second), cleared_ids(look())]


def hold_story(
    store: Any, look: Callable[[], dict[str, Any]], hold: Callable[[str], None]
) -> list[Any]:
    """k1 closes on day 1 and k2 on day 2; a hold keeps k1's text past the window.

    A held posting counts as held, not as within the window or past it, and
    it does not set the date the next text is due: k1 closed first, yet the
    next is due 90 days after k2 closed.
    """
    source = FakeSource(boards={"keepco": [job(KEEP, "k1"), job(KEEP, "k2"), job(KEEP, "k3")]})
    read(store, 0, [KEEP], source)
    source.boards["keepco"] = [job(KEEP, "k2"), job(KEEP, "k3")]
    read(store, 1, [KEEP], source)
    source.boards["keepco"] = [job(KEEP, "k3")]
    read(store, 2, [KEEP], source)
    hold(posting_id(KEEP, "k1"))
    early = prune(store, day(50), dry_run=True)
    summary = prune(store, day(92))
    return [counts(early), counts(summary), cleared_ids(look())]


def unsupported_story(store: Any, look: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Boards back in the list on a system that is not read (A47, A61).

    Day 0    Keep Co (k1), Drop Co (d1) and Gone Co (g1) are read.
    Day 1    d1 closes. Gone Co leaves the list.
    Day 2    Drop Co leaves the list.
    Day 30   All three are back in the list, but no system reads them. Keep Co
             stays listed. Drop Co has no open posting and is listed again.
             Gone Co's g1 is open and nothing keeps it up to date, so Gone Co
             stays unlisted from day 1 and g1 stays out of the open postings.
    Day 91   g1 and d1 lose their text, 90 days after Gone Co left and d1 closed.
    Day 92   No system reads them again: nothing changes, and no posting to be
             decided has lost its text.
    """
    seen: dict[str, Any] = {}
    source = FakeSource(
        boards={
            "keepco": [job(KEEP, "k1")],
            "dropco": [job(DROP, "d1")],
            "goneco": [job(GONE, "g1")],
        }
    )
    read(store, 0, [KEEP, DROP, GONE], source)
    source.boards["dropco"] = []
    read(store, 1, [KEEP, DROP], source)
    read(store, 2, [KEEP], source)
    seen["day 2"] = look()
    not_read(store, 30, [KEEP, DROP, GONE])
    seen["day 30"] = look()
    seen["day 91"] = counts(prune(store, day(91)))
    seen["after day 91"] = look()
    run_id = not_read(store, 92, [KEEP, DROP, GONE]).run_id
    seen["after day 92"] = look()
    seen["candidates on day 92"] = sorted(
        candidate.posting_id for candidate in store.decision_candidates(run_id, "any-version")
    )
    return seen
