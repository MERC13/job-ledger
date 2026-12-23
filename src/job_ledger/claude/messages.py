"""Calling the Claude API. This is the only module that imports the ``anthropic`` SDK.

Requests go to ``API_BASE_URL`` with the key they are given, whatever
ANTHROPIC_BASE_URL, ANTHROPIC_AUTH_TOKEN, a profile or a stored sign-in
says: the key cannot be sent elsewhere, and no other account can be billed.
ANTHROPIC_CUSTOM_HEADERS, whose headers would replace the key's, must be
unset. The SDK sends the key as a bearer token.

A request sends only the model, the prompt, ``max_tokens`` and
``output_config``: no sampling settings, thinking settings, fallback models,
tool choice or inference region (SPEC.md 6.5).

A model call is sent once. The SDK's own retries would send it again after
a timeout or an overloaded answer, and every attempt can be billed while the
run records one call; a call that fails simply waits for a later run.
Token counts are free, so they keep the SDK's retries.

A failed request becomes an ``ApiFailure``: its kind, HTTP status and request
ID, never the API's own message, which is not stored or printed.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from job_ledger.errors import ConfigError

# The variable the key is read from.
API_KEY_NAME = "ANTHROPIC_API_KEY"


@dataclass(frozen=True)
class ModelRequest:
    """One Messages API request. The prompt holds the profile, so it is left out of the repr."""

    model: str
    system: tuple[Mapping[str, Any], ...] = field(repr=False)
    messages: tuple[Mapping[str, Any], ...] = field(repr=False)
    max_tokens: int
    output_config: Mapping[str, Any] = field(repr=False)

    def count_params(self) -> dict[str, Any]:
        """The body of a token count: the request without ``max_tokens``."""
        return {
            "model": self.model,
            "system": _plain(self.system),
            "messages": _plain(self.messages),
            "output_config": _plain(self.output_config),
        }

    def create_params(self) -> dict[str, Any]:
        return {**self.count_params(), "max_tokens": self.max_tokens}


@dataclass(frozen=True)
class Usage:
    """Tokens of each kind that one call was billed for. Output includes thinking."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    # Cache writes the API did not split by lifetime.
    cache_write_unsplit: int = 0
    cache_read: int = 0
    # Where the API says the call ran: None or "global" is the standard
    # price; "us" (a workspace's default can set it) costs more (pricing.py).
    inference_geo: str | None = None

    @property
    def cache_write(self) -> int:
        return self.cache_write_5m + self.cache_write_1h + self.cache_write_unsplit


@dataclass(frozen=True)
class Citation:
    """A passage of a plain-text document that a text block cites (``char_location``)."""

    document_index: int
    cited_text: str = field(repr=False)
    # Character positions in the document as sent, 0-indexed, end excluded.
    start: int
    end: int


@dataclass(frozen=True)
class TextPiece:
    """One text block of an answer, with the citations that support it."""

    text: str = field(repr=False)
    citations: tuple[Citation, ...] = ()


@dataclass(frozen=True)
class ModelReply:
    """What came back from one call. The answer's text is left out of the repr."""

    stop_reason: str | None
    text: str | None = field(repr=False)
    usage: Usage
    request_id: str | None
    # Set only when the stop reason is "refusal", and then only if the API named one.
    refusal_category: str | None
    # The text blocks one by one, for a request whose documents have
    # citations on (prep, SPEC.md 2.4). A citation of any other kind than
    # ``char_location`` is left out.
    pieces: tuple[TextPiece, ...] = field(default=(), repr=False)


class ApiFailureKind(StrEnum):
    """Why the API did not answer a request (SPEC.md 6.5)."""

    NO_API_CREDIT = "no_api_credit"
    CONSOLE_LIMIT_REACHED = "console_limit_reached"
    KEY_REFUSED = "key_refused"
    REQUEST_REJECTED = "request_rejected"
    UNAVAILABLE = "unavailable"


class ApiFailure(Exception):
    """A request the API did not answer. Its text never holds the API's own message."""

    def __init__(
        self,
        kind: ApiFailureKind,
        *,
        http_status: int | None = None,
        request_id: str | None = None,
        error_type: str | None = None,
        error_code: str | None = None,
    ) -> None:
        details = [f"HTTP {http_status}"] if http_status is not None else []
        details += [error_type] if error_type else []
        suffix = f" ({', '.join(details)})" if details else ""
        super().__init__(f"the Claude API request failed: {kind.value}{suffix}")
        self.kind = kind
        self.http_status = http_status
        self.request_id = request_id
        # The class name of what was raised, for logs: never its message.
        self.error_type = error_type
        # The API's code for the error, such as "document_text_limit_exceeded":
        # a fixed word, never its message.
        self.error_code = error_code


class ClaudeTransport(Protocol):
    """What a run needs from the Claude API. Both methods raise ``ApiFailure``."""

    def count_tokens(self, request: ModelRequest) -> int: ...

    def create(self, request: ModelRequest) -> ModelReply: ...


def check_api_key(api_key: str | None) -> str:
    """Return the key without surrounding whitespace, or refuse it without quoting it."""
    key = (api_key or "").strip()
    if not key:
        raise ConfigError(f"{API_KEY_NAME} is empty")
    if not all(33 <= ord(ch) < 127 for ch in key):
        raise ConfigError(f"{API_KEY_NAME} must be one line of printable ASCII without spaces")
    return key


def check_sdk_environment(environ: Mapping[str, str] | None = None) -> None:
    """Refuse a setting the SDK reads that could replace the key the requests carry.

    ANTHROPIC_CUSTOM_HEADERS adds headers after the key's own, so it could
    swap the key and bill another account. Call this before any request.
    """
    environ = os.environ if environ is None else environ
    if environ.get("ANTHROPIC_CUSTOM_HEADERS", "").strip():
        raise ConfigError(
            "ANTHROPIC_CUSTOM_HEADERS must not be set: its headers could replace the API key"
        )


def _plain(value: Any) -> Any:
    """A copy made of dicts and lists only, as the SDK sends it."""
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value
