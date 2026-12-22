"""Plain data types shared by the adapters, the sync rules, the store and the report."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from job_ledger.text import content_hash, meta_hash

# Job-board systems that may be named in output without --show-names. The
# ``ats`` value of the private list is free text, and for a company with its
# own careers site the natural value is the company's name, so anything not
# on this list is shown as "other".
PUBLIC_SYSTEMS = frozenset(
    {
        "ashby", "bamboohr", "breezy", "dover", "gem", "greenhouse", "icims", "jazzhr",
        "jobvite", "lever", "oracle", "personio", "pinpoint", "recruitee", "rippling",
        "smartrecruiters", "successfactors", "taleo", "teamtailor", "workable", "workday",
    }
)  # fmt: skip


def public_system(ats: str) -> str:
    """The system's name if it may be shown without --show-names, else "other"."""
    return ats if ats in PUBLIC_SYSTEMS else "other"


class Outcome(StrEnum):
    """How one board ended a run. Every board gets exactly one."""

    OK = "ok"
    OK_EMPTY = "ok_empty"
    # Not requested: an earlier run requested it less than 6 hours ago, and
    # what that run found stands.
    RECENT = "recent"
    NOT_FOUND = "not_found"
    ERROR = "error"
    SKIPPED = "skipped"
    UNSUPPORTED = "unsupported"


# A board with one of these outcomes has a complete read this run.
READ_OUTCOMES = frozenset({Outcome.OK, Outcome.OK_EMPTY})


class ErrorKind(StrEnum):
    """Why a board could not be read."""

    NOT_FOUND = "not_found"
    HTTP_ERROR = "http_error"
    NETWORK = "network"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    BLOCKED = "blocked"
    INCOMPLETE = "incomplete"
    INVALID_RESPONSE = "invalid_response"
    TOO_LARGE = "too_large"
    REDIRECT = "redirect"
    REQUEST_CAP = "request_cap"
    HOST_PAUSED = "host_paused"
    # The host's robots.txt disallows the board, or could not be read.
    ROBOTS = "robots"
    # Requested less than 6 hours earlier, and that request did not end in a
    # complete read, so there is no read to stand in for this run.
    TOO_SOON = "too_soon"
    # The read would empty the board, or close at least 5 and more than half
    # of its open postings, and the system's feed has no total to check it
    # against (Ashby). Nothing from it is stored; the next read is applied
    # whatever it finds.
    UNCONFIRMED = "unconfirmed"
    INTERNAL = "internal"


class FetchError(Exception):
    """A board could not be read, or its read could not be shown to be complete.

    ``detail`` must never contain a URL, a board token or a company name: it is
    written to logs and reports that may be shown without names.
    """

    def __init__(self, kind: ErrorKind, detail: str, http_status: int | None = None) -> None:
        super().__init__(f"{kind.value}: {detail}")
        self.kind = kind
        self.detail = detail
        self.http_status = http_status
        # Where a redirect of robots.txt points. Kept out of ``detail`` and
        # the message, because it is an address.
        self.location: str | None = None


@dataclass(frozen=True)
class BoardConfig:
    """One entry of the company list: a company's board on one system."""

    company: str
    ats: str
    token: str
    region: str = "global"
    index: int = 0
    # Set on a board that the public list revealed and the owner does not
    # list: the fingerprint of the rules that choose which of its postings are
    # stored (SPEC.md, A118). None for the owner's boards, which store all.
    stored_by: str | None = None

    @property
    def token_key(self) -> str:
        """The token in lower case, as used in stable IDs."""
        return self.token.lower()

    @property
    def key(self) -> tuple[str, str, str]:
        """What makes it one board, however its token is written."""
        return self.ats, self.region, self.token_key

    @property
    def revealed(self) -> bool:
        """Read because the public list revealed it, not because the owner lists it."""
        return self.stored_by is not None

    @property
    def source(self) -> str:
        """The system part of a stable ID. A non-default region is part of it."""
        return self.ats if self.region == "global" else f"{self.ats}.{self.region}"

    @property
    def ref(self) -> str:
        """A name-free label for logs and reports, for example ``greenhouse #3``."""
        return f"{public_system(self.ats)} {'revealed ' if self.revealed else ''}#{self.index}"


@dataclass(frozen=True)
class Posting:
    """One posting as read from a board, already cleaned."""

    posting_id: str
    external_id: str
    title: str
    url: str | None
    apply_url: str | None
    location: str | None
    locations: tuple[str, ...]
    country: str | None
    workplace_type: str | None
    employment_type: str | None
    department: str | None
    team: str | None
    compensation: str | None
    description_text: str
    is_listed: bool
    group_key: str | None
    vendor_date: datetime | None
    content_hash: str
    meta_hash: str


@dataclass(frozen=True)
class BoardRecord:
    """What happened to one board in one run. Counts are None when not computed."""

    board: BoardConfig
    outcome: Outcome
    fetched_at: datetime
    requests_sent: int = 0
    error_kind: ErrorKind | None = None
    error_detail: str | None = None
    http_status: int | None = None
    first_read: bool | None = None
    postings_seen: int | None = None
    postings_new: int | None = None
    postings_backlog: int | None = None
    postings_changed: int | None = None
    postings_closed: int | None = None
    postings_reopened: int | None = None
    # Of a revealed board read in full: the postings the free rules reject.
    postings_not_stored: int | None = None
    warnings: tuple[str, ...] = ()
    vendor_company_name: str | None = None
    # True when the server said the board had not changed (HTTP 304): the
    # stored postings were confirmed without being sent again.
    not_modified: bool = False


def make_posting(
    board: BoardConfig,
    *,
    external_id: str,
    title: str,
    url: str | None = None,
    apply_url: str | None = None,
    location: str | None = None,
    locations: tuple[str, ...] = (),
    country: str | None = None,
    workplace_type: str | None = None,
    employment_type: str | None = None,
    department: str | None = None,
    team: str | None = None,
    compensation: str | None = None,
    description_text: str = "",
    is_listed: bool = True,
    group_key: str | None = None,
    vendor_date: datetime | None = None,
) -> Posting:
    """Build a posting with its stable ID and content fingerprint filled in."""
    return Posting(
        posting_id=f"{board.source}:{board.token_key}:{external_id}",
        external_id=external_id,
        title=title,
        url=url,
        apply_url=apply_url,
        location=location,
        locations=locations,
        country=country,
        workplace_type=workplace_type,
        employment_type=employment_type,
        department=department,
        team=team,
        compensation=compensation,
        description_text=description_text,
        is_listed=is_listed,
        group_key=group_key,
        vendor_date=vendor_date,
        content_hash=content_hash(
            title=title,
            location=location,
            locations=locations,
            workplace_type=workplace_type,
            employment_type=employment_type,
            description_text=description_text,
        ),
        meta_hash=meta_hash(
            url,
            apply_url,
            country,
            department,
            team,
            compensation,
            is_listed,
            group_key,
            vendor_date.isoformat() if vendor_date else None,
        ),
    )
