"""Reading the public list: its entries, and the posting each one links to.

Entries are linked by the posting's ID in the address alone, never by title.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from job_ledger.boards.links import LinkError, board_from_link
from job_ledger.matching.preferences import Preferences
from job_ledger.matching.rules import PostingText, first_failing_rule
from job_ledger.models import ErrorKind, FetchError
from job_ledger.text import squash

# The list is a file in a public GitHub repository, read from this host alone.
LIST_HOST = "raw.githubusercontent.com"
# What the address of a job in Simplify's own tracker starts with: it ends in
# the list's ID of the job. The site stores a job tracked from the list under
# this address, so it is also TRACKER_LINK in
# dashboard/src/rules/public-list.ts, and a test compares the two.
TRACKER_LINK = "https://simplify.jobs/jobs/click/"
# A list with more unreadable entries than this has changed its format.
MAX_MALFORMED_SHARE = 0.1
# Longer texts in an entry are cut, and a longer address makes it unreadable.
MAX_TEXT = 300
MAX_URL = 2_000
MAX_LOCATIONS = 50

# The list's sections, by the first word of the name each entry gives.
_KINDS = {
    "software": "software",
    "ai": "data",
    "data": "data",
    "quant": "quant",
    "quantitative": "quant",
    "hardware": "hardware",
    "product": "product",
}
OTHER_KIND = "other"
# Every section: a role that the list files under several counts as the first of
# them. The main ones hold most of the owner's kinds of role (A140).
SECTIONS = ("software", "data", "quant", "hardware", "product", OTHER_KIND)
MAIN_SECTIONS = SECTIONS[:3]
# What the list calls the degree a preference names.
_DEGREES = (
    ("bachelor", ("bachelor", "undergraduate")),
    ("master", ("master",)),
    ("phd", ("phd", "ph.d", "doctor")),
)

_REGIONAL_GREENHOUSE = re.compile(r"(?:job-)?boards\.[a-z]+\.greenhouse\.io")
_WEB = re.compile(r"https?://", re.IGNORECASE)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_NUMBER = re.compile(r"[0-9]{4,20}")
_ID_SHAPES = {"greenhouse": _NUMBER, "lever": _UUID, "ashby": _UUID}
# Company pages that show a board's posting name it in one of these.
_ID_PARAMETERS = {"gh_jid": "greenhouse", "ashby_jid": "ashby"}


@dataclass(frozen=True)
class PostingLink:
    """The posting an address names. ``token`` is None when it does not say whose board."""

    ats: str
    region: str
    token: str | None
    external_id: str


@dataclass(frozen=True)
class Entry:
    """One entry of the list, cleaned."""

    entry_id: str
    url: str = field(repr=False)
    company: str = field(repr=False)
    title: str = field(repr=False)
    locations: tuple[str, ...] = field(repr=False)
    listed: bool
    posted_at: datetime | None
    # What the list says besides; empty where it says nothing.
    category: str = ""
    terms: tuple[str, ...] = ()
    degrees: tuple[str, ...] = ()

    def in_scope(self, prefs: Preferences) -> bool:
        return in_scope(self.title, None, self.locations, prefs)

    @property
    def kind(self) -> str:
        words = re.findall(r"[a-z]+", self.category.lower())
        return _KINDS.get(words[0], OTHER_KIND) if words else OTHER_KIND

    def suits(self, prefs: Preferences) -> bool:
        """Whether the owner should see it: in scope, and for their season and degree.

        An entry that names no season or no degree is kept, as a wrong guess
        would hide it.
        """
        return (
            self.in_scope(prefs)
            and _names_one_of(self.terms, prefs.seasons)
            and _names_one_of(self.degrees, _degree_words(prefs))
        )


@dataclass(frozen=True)
class PublicList:
    """One read of the list: the entries it lists now, sorted by where they lead."""

    in_reach: tuple[tuple[Entry, PostingLink], ...]
    # On a system that is not read, or on a company's own site.
    outside: tuple[Entry, ...]
    # On a system that is read, with an address that names no posting.
    unlinked: tuple[Entry, ...]
    malformed: int

    @property
    def listed(self) -> int:
        return len(self.in_reach) + len(self.outside) + len(self.unlinked)


def _names_one_of(stated: Sequence[str], wanted: Sequence[str]) -> bool:
    said = [
        text.lower() for text in stated if re.sub(r"[^a-z]", "", text.lower()) not in ("", "na")
    ]
    return not said or not wanted or any(want.lower() in text for want in wanted for text in said)


def _degree_words(prefs: Preferences) -> tuple[str, ...]:
    level = str(prefs.data.get("education", {}).get("degree_level", "")).lower()
    return tuple(listed for listed, names in _DEGREES if any(name in level for name in names))


# --- the list ---------------------------------------------------------------------


def posting_from_link(link: str) -> PostingLink | None:
    """The posting an address names, or None when it leads outside the systems that are read.

    Raises ``LinkError`` for an address on one of those systems that names no
    posting. A company's own page that shows a board's posting names its ID
    (``gh_jid``, ``ashby_jid``) but not the board; the ID alone is enough,
    because these systems never give one ID to two postings.
    """
    try:
        parts = urlsplit(link)
        host = (parts.hostname or "").lower().rstrip(".")
        path = [unquote(part) for part in parts.path.split("/") if part]
        query = parse_qs(parts.query)
    except ValueError:
        return None
    if _REGIONAL_GREENHOUSE.fullmatch(host):
        return None  # Greenhouse's regional hosts, such as the EU's, are not read yet.
    try:
        board = board_from_link(link)
    except LinkError:
        for name, ats in _ID_PARAMETERS.items():
            if name in query:
                return PostingLink(ats, "global", None, _shaped(ats, query[name][:1]))
        if host.endswith(".greenhouse.io") and path[:1] == ["embed"]:
            # An application form's own address, without the board's name.
            return PostingLink(
                "greenhouse", "global", None, _shaped("greenhouse", query.get("token", []))
            )
        if host.endswith((".greenhouse.io", ".lever.co", ".ashbyhq.com")):
            raise
        return None
    if not board.supported:
        return None
    # The board's name can look like an ID too, so the ID is looked for after it.
    names = [part for part in path if part.lower() != board.token.lower()]
    values = [*names, *query.get("token", []), *query.get("gh_jid", [])]
    # An address can hide a character, such as %00, that the database refuses.
    token = squash(board.token).lower()
    if not token:
        raise LinkError("this address names no board")
    return PostingLink(board.ats, board.region, token, _shaped(board.ats, values))


def _shaped(ats: str, values: Iterable[str]) -> str:
    """The first value that has the shape of the system's posting IDs."""
    for value in values:
        if _ID_SHAPES[ats].fullmatch(value.strip().lower()):
            return value.strip().lower()
    raise LinkError("this address names no posting")


def parse_list(data: Any) -> PublicList:
    """Check and sort the list's entries, or raise ``FetchError`` when it is not one."""
    if not isinstance(data, list) or not data:
        raise FetchError(ErrorKind.INVALID_RESPONSE, "the list is not a list of entries")
    entries: dict[str, Entry] = {}
    malformed = 0
    for item in data:
        entry = _entry(item)
        if entry is None or entry.entry_id in entries:
            malformed += 1
        else:
            entries[entry.entry_id] = entry
    if malformed > MAX_MALFORMED_SHARE * len(data):
        raise FetchError(
            ErrorKind.INVALID_RESPONSE,
            f"{malformed} of the list's {len(data)} entries cannot be read, so its format "
            "has probably changed",
        )
    in_reach, outside, unlinked = [], [], []
    for entry in entries.values():
        if not entry.listed:
            continue
        try:
            link = posting_from_link(entry.url)
        except LinkError:
            unlinked.append(entry)
            continue
        if link is None:
            outside.append(entry)
        else:
            in_reach.append((entry, link))
    return PublicList(tuple(in_reach), tuple(outside), tuple(unlinked), malformed)


def _entry(item: Any) -> Entry | None:
    if not isinstance(item, dict):
        return None
    texts = [item.get(name) for name in ("id", "url", "company_name", "title")]
    flags = [item.get(name) for name in ("active", "is_visible")]
    locations = item.get("locations")
    if (
        not all(isinstance(text, str) and squash(text) for text in texts)
        or not all(isinstance(flag, bool) for flag in flags)
        or not isinstance(locations, list)
        or not all(isinstance(place, str) for place in locations)
    ):
        return None
    entry_id, url, company, title = (squash(text) for text in texts)
    if len(entry_id) > MAX_TEXT or len(url) > MAX_URL or not _WEB.match(url):
        return None
    return Entry(
        entry_id=entry_id,
        url=url,
        company=company[:MAX_TEXT],
        title=title[:MAX_TEXT],
        locations=tuple(squash(place)[:MAX_TEXT] for place in locations[:MAX_LOCATIONS]),
        # What the list no longer shows is not listed, whatever else it says.
        listed=all(flags),
        posted_at=_moment(item.get("date_posted")),
        category=_words([item.get("category")])[0],
        terms=_words(item.get("terms")),
        degrees=_words(item.get("degrees")),
    )


def _words(values: Any) -> tuple[str, ...]:
    """Short texts the list may leave out or change: anything else reads as empty."""
    if not isinstance(values, list):
        return ()
    return tuple(squash(v)[:MAX_TEXT] if isinstance(v, str) else "" for v in values[:MAX_LOCATIONS])


def _moment(seconds: Any) -> datetime | None:
    if isinstance(seconds, bool) or not isinstance(seconds, int | float):
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (ValueError, OverflowError, OSError):
        return None


# --- the scope rule ---------------------------------------------------------------


def in_scope(
    title: str, location: str | None, locations: Sequence[str], prefs: Preferences
) -> bool:
    """The scope rule of both ways of looking: the free rules, reading no more than the list has."""
    text = PostingText(title=title, location=location, locations=tuple(locations))
    return first_failing_rule(text, prefs, title_only=True) is None
