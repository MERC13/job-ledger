"""Shared pieces of the job-board adapters.

Rule for every adapter: a response that is not shaped as documented fails the
whole read. Skipping one odd posting would make it look absent from the board,
and an absent posting is closed.

The same goes for optional fields. A missing or null field is read as absent,
but a field of the wrong type fails the read: it means the vendor changed the
response, and reading it as absent would quietly erase what is stored and
report every posting as changed.

Undocumented fields are the exception: they are optional extras, never used
for identity or completeness (SPEC.md, section 2.1). A vendor can change one
without notice, so a value of an unexpected type is left out, through
``extra``, instead of failing the read.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import quote

from job_ledger.models import BoardConfig, ErrorKind, FetchError, Posting
from job_ledger.text import HASH_VERSION, squash
from job_ledger.web.http import Page

MAX_ID_LENGTH = 200

# Raise this whenever an adapter starts reading a response differently. A
# stored ETag is only sent back when it was stored under the same version, so
# an unchanged board cannot keep postings read the old way.
PARSE_VERSION = 1
READ_VERSION = f"{HASH_VERSION}.{PARSE_VERSION}"


class JsonClient(Protocol):
    """What an adapter needs from the HTTP client."""

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any: ...

    def get_page(
        self, url: str, params: Mapping[str, str] | None = None, *, etag: str | None = None
    ) -> Page: ...


@dataclass(frozen=True)
class Validator:
    """What lets the next read of a board ask "has this changed?" (HTTP 304).

    It belongs to the board's latest complete read: ``etag`` is the ETag of
    that read's first response, and ``items`` is how many postings that
    response held, where the system needs it to prove a read complete.
    """

    etag: str
    items: int | None = None
    version: str = READ_VERSION


@dataclass(frozen=True)
class FetchResult:
    """One complete read of a board, or a note that it has not changed since the last one."""

    postings: tuple[Posting, ...]
    # The company's name as the vendor reports it, where the feed has one.
    company_name: str | None = None
    # True when the server said the board is as it was at the latest complete
    # read; ``postings`` is then empty and the stored postings stand.
    not_modified: bool = False
    # What the next read can send back; None when the server gave no ETag.
    validator: Validator | None = None


def _whole_board(board: BoardConfig) -> str:
    return "/"


@dataclass(frozen=True)
class Adapter:
    """How one job-board system is read."""

    name: str
    api_host: Callable[[BoardConfig], str]
    fetch: Callable[[JsonClient, BoardConfig, Validator | None], FetchResult]
    # The address of a board's main request, path and query, as robots.txt rules see it.
    board_path: Callable[[BoardConfig], str] = _whole_board
    # False when nothing in the feed shows that a read holds the whole board,
    # so a read that would empty it, or close most of it, waits for the next
    # read to confirm it (SPEC.md, A46).
    proves_complete: bool = True


def etag_of(validator: Validator | None) -> str | None:
    """The ETag to send back, if the validator was made by this version of the adapters."""
    if validator is None or validator.version != READ_VERSION:
        return None
    return validator.etag


def invalid(detail: str) -> FetchError:
    return FetchError(ErrorKind.INVALID_RESPONSE, detail)


def path_part(token: str) -> str:
    """Quote a board token for use as one path segment."""
    return quote(token, safe="")


def as_dict(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise invalid(f"{what} is not an object")
    return value


def as_list(value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise invalid(f"{what} is not a list")
    return value


def dict_or_none(value: Any, what: str) -> dict[str, Any] | None:
    """Return an optional object, or None when it is missing."""
    if value is None:
        return None
    return as_dict(value, what)


def list_or_empty(value: Any, what: str) -> list[Any]:
    """Return an optional list, or an empty one when it is missing."""
    if value is None:
        return []
    return as_list(value, what)


def text_or_none(value: Any, what: str) -> str | None:
    """Return a one-line string, or None for a missing or empty value."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid(f"{what} is not text")
    return squash(value) or None


def extra(value: Any, *kinds: type) -> Any:
    """An undocumented field's value, or None when it is not of the given kinds."""
    if isinstance(value, bool) and bool not in kinds:
        return None
    return value if isinstance(value, kinds) else None


def bool_or_none(value: Any, what: str) -> bool | None:
    """Return an optional true or false, or None when it is missing."""
    if value is None or isinstance(value, bool):
        return value
    raise invalid(f"{what} is not true or false")


def required_text(value: Any, what: str) -> str:
    text = text_or_none(value, f"a posting's {what}")
    if text is None:
        raise invalid(f"a posting has no {what}")
    return text


def external_id(value: Any) -> str:
    """Return a vendor posting ID as a string, or fail the read."""
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise invalid("a posting has no usable ID")
    text = str(value).strip()
    if (
        not text
        or len(text) > MAX_ID_LENGTH
        or any(ch.isspace() for ch in text)
        # Control characters, lone surrogates and the like cannot be stored.
        or not text.isprintable()
    ):
        raise invalid("a posting has no usable ID")
    return text


def optional_id(value: Any) -> str | None:
    """Return an optional vendor ID as a string, or None when it is absent or odd."""
    try:
        return external_id(value)
    except FetchError:
        return None


def unique(items: list[str | None]) -> tuple[str, ...]:
    """Drop empty and repeated entries, keeping the order."""
    seen: dict[str, None] = {}
    for item in items:
        if item:
            seen.setdefault(item, None)
    return tuple(seen)


def parse_iso(value: Any, what: str) -> datetime | None:
    """Parse an ISO 8601 date-time. A date that cannot be read is left out."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid(f"{what} is not text")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_epoch_ms(value: Any, what: str) -> datetime | None:
    """Parse milliseconds since 1970. A date that cannot be read is left out."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise invalid(f"{what} is not a number")
    try:
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None
