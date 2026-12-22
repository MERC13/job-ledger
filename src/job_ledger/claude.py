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

import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

import anthropic
import httpx2

from job_ledger.config import ConfigError

API_BASE_URL = "https://api.anthropic.com"
# The variable the key is read from.
API_KEY_NAME = "ANTHROPIC_API_KEY"
# Token counts: free, so a failed one is retried by the SDK.
DEFAULT_TIMEOUT_S = 120.0
DEFAULT_MAX_RETRIES = 2
# Model calls: sent once, and given longer, since a call abandoned at its
# timeout may still be billed.
CREATE_TIMEOUT_S = 300.0
# At DEBUG these log every request's options, prompt included.
SDK_LOGGERS = ("anthropic", "httpx2", "httpcore2")

# How the API says that the organization has no credit left. The status of
# that answer is not documented, so three signs are checked.
_NO_CREDIT_TEXT = "credit balance is too low"
# A spend limit set in the Console for the workspace or the organization
# (HTTP 400; docs checked 2026-12-19).
_CONSOLE_LIMIT_PREFIX = "You have reached your specified"
# Spend limits that waiting a few seconds does not lift (HTTP 429).
_SPEND_LIMIT_CODES = frozenset({"enforced_spend_limit_reached", "contract_spend_limit_reached"})
_SPEND_LIMIT_ERRORS = (
    anthropic.EnforcedSpendLimitReachedError,
    anthropic.ContractSpendLimitReachedError,
)
# Answers that pass: a later request may well succeed.
_PASSING_STATUSES = frozenset({408, 409, 429})
# An error code is kept only when it is a plain word like the API's own.
_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")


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


def quiet_sdk_loggers() -> None:
    """Keep the SDK's loggers at WARNING, whatever ANTHROPIC_LOG asked for at import."""
    for name in SDK_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


class AnthropicTransport:
    """The Claude API itself, reached with one API key."""

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_S,
        count_retries: int = DEFAULT_MAX_RETRIES,
        create_timeout: float = CREATE_TIMEOUT_S,
        http_client: Any = None,
    ) -> None:
        key = check_api_key(api_key)
        check_sdk_environment()
        quiet_sdk_loggers()
        # Every setting that the SDK would otherwise take from the environment
        # is given: the key, the address, and no tracing (an environment
        # variable can make traces carry the prompt).
        # The model-call client never retries; the counting client is a copy
        # of it (same key, address and connection pool) that may.
        self._client = anthropic.Anthropic(
            api_key=key,
            base_url=API_BASE_URL,
            timeout=create_timeout,
            max_retries=0,
            http_client=http_client,
            open_telemetry=False,
        )
        self._counter = self._client.with_options(timeout=timeout, max_retries=count_retries)

    def count_tokens(self, request: ModelRequest) -> int:
        try:
            counted = self._counter.messages.count_tokens(**request.count_params())
        except Exception as error:
            # "from None": the SDK's own error text quotes the API's message.
            raise classify(error) from None
        return int(counted.input_tokens)

    def create(self, request: ModelRequest) -> ModelReply:
        try:
            message = self._client.messages.create(**request.create_params())
        except Exception as error:
            raise classify(error) from None
        return reply_from(message)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> AnthropicTransport:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def classify(error: BaseException) -> ApiFailure:
    """Turn whatever a request raised into an ``ApiFailure``, checking SPEC.md 6.5's table in order."""
    if isinstance(error, ApiFailure):
        return error
    error_type = type(error).__name__
    if isinstance(error, anthropic.APIStatusError):
        message = error.api_message if isinstance(error.api_message, str) else ""
        code = error.error_code if isinstance(error.error_code, str) else None
        return ApiFailure(
            _status_kind(error, message),
            http_status=error.status_code,
            request_id=error.request_id,
            error_type=error_type,
            error_code=code if code and _ERROR_CODE.fullmatch(code) else None,
        )
    # A timeout is a connection error too, and both come after the SDK's retries.
    if isinstance(error, (anthropic.APIConnectionError, httpx2.TransportError)):
        return ApiFailure(ApiFailureKind.UNAVAILABLE, error_type=error_type)
    return ApiFailure(ApiFailureKind.REQUEST_REJECTED, error_type=error_type)


def _status_kind(error: anthropic.APIStatusError, message: str) -> ApiFailureKind:
    status = error.status_code
    if status == 402 or error.type == "billing_error" or _NO_CREDIT_TEXT in message.lower():
        return ApiFailureKind.NO_API_CREDIT
    if status == 400 and message.lstrip().startswith(_CONSOLE_LIMIT_PREFIX):
        return ApiFailureKind.CONSOLE_LIMIT_REACHED
    # Before any other 429: these limits stay until the month or the limit changes.
    if isinstance(error, _SPEND_LIMIT_ERRORS) or error.error_code in _SPEND_LIMIT_CODES:
        return ApiFailureKind.CONSOLE_LIMIT_REACHED
    if status in (401, 403):
        return ApiFailureKind.KEY_REFUSED
    # 529 (overloaded) and every other 5xx.
    if status in _PASSING_STATUSES or status >= 500:
        return ApiFailureKind.UNAVAILABLE
    return ApiFailureKind.REQUEST_REJECTED


def reply_from(message: Any) -> ModelReply:
    """Read a Messages API response: thinking blocks are skipped, text blocks joined."""
    blocks = [block for block in message.content if getattr(block, "type", None) == "text"]
    stop_reason = message.stop_reason
    category = None
    if stop_reason == "refusal":
        details = getattr(message, "stop_details", None)
        category = getattr(details, "category", None)
    return ModelReply(
        stop_reason=stop_reason,
        text="".join(block.text for block in blocks) if blocks else None,
        usage=usage_from(message.usage),
        request_id=getattr(message, "_request_id", None),
        refusal_category=category,
        pieces=tuple(
            TextPiece(block.text, _citations(getattr(block, "citations", None))) for block in blocks
        ),
    )


def _citations(citations: Any) -> tuple[Citation, ...]:
    """The plain-text citations of a text block; any other kind is left out."""
    found = []
    for citation in citations or ():
        if getattr(citation, "type", None) != "char_location":
            continue
        index, start, end = (
            getattr(citation, "document_index", None),
            getattr(citation, "start_char_index", None),
            getattr(citation, "end_char_index", None),
        )
        quoted = getattr(citation, "cited_text", None)
        if not all(isinstance(value, int) for value in (index, start, end)):
            continue
        if not isinstance(quoted, str):
            continue
        found.append(Citation(index, quoted, start, end))
    return tuple(found)


def usage_from(usage: Any) -> Usage:
    """Read the API's usage; a cache write it does not split by lifetime is counted as unsplit."""
    written = usage.cache_creation_input_tokens or 0
    split = usage.cache_creation
    write_5m = (split.ephemeral_5m_input_tokens or 0) if split is not None else 0
    write_1h = (split.ephemeral_1h_input_tokens or 0) if split is not None else 0
    return Usage(
        input_tokens=usage.input_tokens or 0,
        output_tokens=usage.output_tokens or 0,
        cache_write_5m=write_5m,
        cache_write_1h=write_1h,
        cache_write_unsplit=max(0, written - write_5m - write_1h),
        cache_read=usage.cache_read_input_tokens or 0,
        inference_geo=getattr(usage, "inference_geo", None) or None,
    )


def _plain(value: Any) -> Any:
    """A copy made of dicts and lists only, as the SDK sends it."""
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value
