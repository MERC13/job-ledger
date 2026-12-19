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
from job_ledger.text import squash

MAX_ID_LENGTH = 200


class JsonClient(Protocol):
    """What an adapter needs from the HTTP client."""

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any: ...


@dataclass(frozen=True)
class FetchResult:
    """One complete read of a board."""

    postings: tuple[Posting, ...]
    # The company's name as the vendor reports it, where the feed has one.
    company_name: str | None = None


@dataclass(frozen=True)
class Adapter:
    """How one job-board system is read."""

    name: str
    api_host: Callable[[BoardConfig], str]
    fetch: Callable[[JsonClient, BoardConfig], FetchResult]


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
