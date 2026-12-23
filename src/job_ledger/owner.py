"""The owner's command-line tool: shortlist, applied, dismiss, unmark, marked,
add-source, packet, draft, application, approve, label-sample, label and accuracy.

It runs on the laptop (SPEC.md, A28, A69 to A74, A92, A100 and A108). It reads the
database address from OWNER_DATABASE_URL only, logs in as the role
``job_ledger_owner`` and writes only the owner's own tables: ``owner_status``,
``owner_sources``, ``application_requests``, ``application_approvals`` and the
three of the hand labels, whose rows are never changed or removed: "unmark"
adds a ``cleared`` row. It
reaches no job board and no company page, never calls Claude, never submits
an application and takes no run lock.

What it prints names postings, titles and companies, for the owner's own
terminal; it never prints the database address.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime

import psycopg

from job_ledger.config import ConfigError

URL_NAME = "OWNER_DATABASE_URL"
ROLE = "job_ledger_owner"
# The commands that write a status, and the one that only reads.
WRITE_COMMANDS = ("shortlist", "applied", "dismiss", "unmark")
READ_COMMAND = "marked"
# The commands about prep packets: one adds an address, one prints a packet.
SOURCE_COMMAND = "add-source"
PACKET_COMMAND = "packet"
# The commands about applications: one asks for drafts, one writes and prints
# them, one records the owner's approval.
DRAFT_COMMAND = "draft"
APPLICATION_COMMAND = "application"
APPROVE_COMMAND = "approve"
# The commands about hand labels: one draws the sample, one asks for labels,
# one prints the figures. None takes a posting ID.
SAMPLE_COMMAND = "label-sample"
LABEL_COMMAND = "label"
ACCURACY_COMMAND = "accuracy"
LABEL_COMMANDS = (SAMPLE_COMMAND, LABEL_COMMAND, ACCURACY_COMMAND)
COMMANDS = (
    *WRITE_COMMANDS,
    READ_COMMAND,
    SOURCE_COMMAND,
    PACKET_COMMAND,
    DRAFT_COMMAND,
    APPLICATION_COMMAND,
    APPROVE_COMMAND,
    *LABEL_COMMANDS,
)
# The owner's addresses that one packet reads (A92).
MAX_SOURCES = 5
MAX_REASON = 199
# A posting ID is "<system>:<board>:<posting>" (SPEC.md, 2.1); this only
# keeps a pasted paragraph from being looked up.
MAX_ID = 1_000
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# The stages the owner picks on the dashboard, in its words (A123, A124). The
# dashboard's list is dashboard/src/rules/stages.ts, and a test compares them.
STAGE_LABELS = {
    "interested": "interested",
    "oa_todo": "OA to do",
    "oa_done": "OA complete",
    "interview_upcoming": "upcoming interview",
    "interview_1_done": "interview 1 complete",
    "interview_2_done": "interview 2 complete",
    "interview_3_done": "interview 3 complete",
    "offer_waiting": "waiting for an offer",
    "offer_given": "offer given",
    "offer_accepted": "offer accepted",
    "offer_declined": "offer declined",
    "rejected": "rejected",
    "withdrawn": "withdrawn",
}
# The statuses this tool writes that stay on the list "marked" prints.
MARKED_COUNTS = ("shortlisted", "applied", "dismissed")
# A later status that ends a shortlist's request for a prep packet (A93, A124).
ENDS_PREP = (
    "interested",
    "dismissed",
    "cleared",
    "rejected",
    "withdrawn",
    "offer_accepted",
    "offer_declined",
)
# The statuses in which an application may be drafted (A100, A124).
DRAFTABLE = ("shortlisted", "interested", "applied")
# The owner has neither applied nor put the posting aside, so where to apply
# next is still open: the matches worth rating (A126).
UNDECIDED_STAGES = ("cleared", "interested", "shortlisted")


@dataclass(frozen=True)
class Mark:
    """One status to record: what a command asks for."""

    status: str
    applied_on: date | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Posting:
    posting_id: str
    title: str
    company: str
    is_open: bool
    # The current decision's outcome, or None before any decision.
    outcome: str | None


@dataclass(frozen=True)
class Status:
    status: str
    applied_on: date | None
    reason: str | None
    recorded_at: datetime

    def same_as(self, mark: Mark) -> bool:
        return (self.status, self.applied_on, self.reason) == (
            mark.status,
            mark.applied_on,
            mark.reason,
        )


@dataclass(frozen=True)
class Marked:
    posting: Posting
    status: Status


def today() -> date:
    """The laptop's calendar day, the default for ``applied``. Tests replace it."""
    return date.today()


def posting_id_from(text: str) -> str:
    value = text.strip()
    if not value:
        raise ConfigError("the posting ID is empty")
    if len(value) > MAX_ID or any(unicodedata.category(ch) == "Cc" for ch in value):
        raise ConfigError("that is not a posting ID: it should look like system:board:posting")
    return value


def applied_on_from(text: str | None, on_this_day: date) -> date:
    """The day given with ``--on`` (YYYY-MM-DD), or today; never a day still to come."""
    if text is None:
        return on_this_day
    try:
        if not _DAY.fullmatch(text.strip()):
            raise ValueError
        day = date.fromisoformat(text.strip())
    except ValueError:
        raise ConfigError("--on must be a date written YYYY-MM-DD, such as 2027-01-15") from None
    if day > on_this_day:
        raise ConfigError(
            f"--on {day.isoformat()} is after today ({on_this_day.isoformat()} on this computer)"
        )
    return day


def reason_from(text: str) -> str:
    """A dismissal's reason: one line of 1 to 199 characters, kept as written."""
    reason = text.strip()
    if not reason:
        raise ConfigError("--reason is empty: say in a few words why the posting is dismissed")
    if any(unicodedata.category(ch) == "Cc" for ch in reason):
        raise ConfigError("--reason must be one line, with no tab or line break")
    if len(reason) > MAX_REASON:
        raise ConfigError(
            f"--reason has {len(reason)} characters; at most {MAX_REASON} are kept, so shorten it"
        )
    return reason


_CURRENT_USER = "select current_user"

_POSTING = """
select p.posting_id, p.title, b.company_name,
    exists (select 1 from job_ledger.open_postings o where o.posting_id = p.posting_id),
    d.outcome
from job_ledger.postings p
join job_ledger.boards b on b.board_id = p.board_id
left join job_ledger.current_decisions d on d.posting_id = p.posting_id
where p.posting_id = %s
"""

_CURRENT = """
select status, applied_on, reason, recorded_at
from job_ledger.current_owner_status
where posting_id = %s
"""

_HISTORY = """
select status, applied_on, reason, recorded_at
from job_ledger.owner_status
where posting_id = %s
order by owner_status_id
"""

_INSERT = """
insert into job_ledger.owner_status (posting_id, status, applied_on, reason)
values (%s, %s, %s, %s)
returning status, applied_on, reason, recorded_at
"""

_MARKED = """
select p.posting_id, p.title, b.company_name,
    exists (select 1 from job_ledger.open_postings o where o.posting_id = p.posting_id),
    d.outcome,
    s.status, s.applied_on, s.reason, s.recorded_at
from job_ledger.current_owner_status s
join job_ledger.postings p on p.posting_id = s.posting_id
join job_ledger.boards b on b.board_id = p.board_id
left join job_ledger.current_decisions d on d.posting_id = p.posting_id
where s.status <> 'cleared'
order by s.recorded_at desc, s.owner_status_id desc
"""


_SOURCES = """
select url from job_ledger.owner_sources where posting_id = %s order by owner_source_id
"""

_INSERT_SOURCE = "insert into job_ledger.owner_sources (posting_id, url) values (%s, %s)"


def check_role(conn: psycopg.Connection) -> None:
    """Refuse any login but the owner role, whose grants keep the tool to the owner's own rows."""
    row = conn.execute(_CURRENT_USER).fetchone()
    if row is None or row[0] != ROLE:
        raise ConfigError(
            f"{URL_NAME} must log in as {ROLE} (on Supabase's pooler, {ROLE}.<project ref>), "
            "whose rights are limited to the owner's own rows; nothing was read or written"
        )


def find_posting(conn: psycopg.Connection, posting_id: str) -> Posting | None:
    row = conn.execute(_POSTING, (posting_id,)).fetchone()
    return None if row is None else Posting(*row)


def current_status(conn: psycopg.Connection, posting_id: str) -> Status | None:
    row = conn.execute(_CURRENT, (posting_id,)).fetchone()
    return None if row is None else Status(*row)


def history(conn: psycopg.Connection, posting_id: str) -> list[Status]:
    return [Status(*row) for row in conn.execute(_HISTORY, (posting_id,)).fetchall()]


def record(conn: psycopg.Connection, posting_id: str, mark: Mark) -> Status:
    row = conn.execute(_INSERT, (posting_id, mark.status, mark.applied_on, mark.reason)).fetchone()
    assert row is not None
    return Status(*row)


def sources_of(conn: psycopg.Connection, posting_id: str) -> list[str]:
    return [row[0] for row in conn.execute(_SOURCES, (posting_id,)).fetchall()]


def add_source(conn: psycopg.Connection, posting_id: str, url: str) -> None:
    conn.execute(_INSERT_SOURCE, (posting_id, url))


def marked(conn: psycopg.Connection) -> list[Marked]:
    return [Marked(Posting(*row[:5]), Status(*row[5:])) for row in conn.execute(_MARKED).fetchall()]


def when(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def describe(status: Status) -> str:
    """A status in words, with its detail."""
    if status.status == "applied" and status.applied_on is not None:
        return f"applied on {status.applied_on.isoformat()}"
    if status.status == "dismissed":
        return "dismissed" if status.reason is None else f"dismissed: {status.reason}"
    if status.status == "cleared":
        return "unmarked"
    return STAGE_LABELS.get(status.status, status.status)


def _shown(text: str) -> str:
    """Text from a job board, with control characters, such as a terminal's escape, as '?'."""
    return "".join("?" if unicodedata.category(ch) == "Cc" else ch for ch in text)


def name_of(posting: Posting) -> str:
    return f"{posting.posting_id}: {_shown(posting.title)}, {_shown(posting.company)}"


def warnings_for(posting: Posting, mark: Mark) -> list[str]:
    """What the owner may want to know before relying on a mark (A69)."""
    if mark.status in ("cleared", "dismissed"):
        return []
    found: list[str] = []
    if not posting.is_open:
        found.append("this posting is no longer open: it closed, or its board left the list")
    if posting.outcome is None:
        found.append("this posting has no decision yet")
    elif posting.outcome == "not_decided":
        found.append("this posting is not decided yet")
    elif posting.outcome != "match":
        found.append("its current decision is a no-match")
    return found
