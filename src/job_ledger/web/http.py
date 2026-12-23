"""A deliberately limited HTTP client for public job-board APIs.

It sends GET requests only, over HTTPS only, and only to the hosts in
``ALLOWED_HOSTS``. It spaces requests to one host, retries a small set of
failures with growing waits, honours ``Retry-After``, caps the requests of a
run and the size of a response, and never follows a redirect. It ignores
proxy and certificate settings in the environment, so its connections go
straight to those hosts. It can ask whether a response has changed since an
earlier one (``If-None-Match``), and it reads each host's robots.txt.

With hosts of its caller's choosing, it also reads web pages (``get_document``)
under the same rules: the prep sources of milestone 7 use this.

There is no way to send a POST with it: an application can only be submitted
by the owner, by hand.
"""

from __future__ import annotations

import json
import math
import random
import re
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, NoReturn

import httpx

from job_ledger import __version__
from job_ledger.models import ErrorKind, FetchError
from job_ledger.web.robots import RobotsPolicy

ALLOWED_HOSTS = frozenset(
    {
        "boards-api.greenhouse.io",
        "api.lever.co",
        "api.eu.lever.co",
        "api.ashbyhq.com",
    }
)

# Generic on purpose: no name, address or project identifier is sent to other
# companies' servers. JOB_LEDGER_USER_AGENT replaces it (SPEC.md, assumption A7).
DEFAULT_USER_AGENT = (
    f"job-board-reader/{__version__} (personal job search; reads public job-board APIs)"
)

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
BLOCKED_STATUSES = frozenset({401, 403})

# RFC 9309 asks crawlers to read at least 500 KiB of a robots.txt; the rest
# may be ignored.
MAX_ROBOTS_BYTES = 512 * 1024

# An entity tag as RFC 9110 writes it, strong or weak, kept short. Anything
# else in an ETag header is ignored rather than sent back.
_ETAG = re.compile(r'^(?:W/)?"[\x21\x23-\x7e]{0,200}"$')

# What a web page is asked for: HTML first, plain text as a fallback.
DOCUMENT_ACCEPT = "text/html, application/xhtml+xml;q=0.9, text/plain;q=0.8"

# A media type such as text/html, and a charset name such as iso-8859-1, in
# lower case. Anything else in a Content-Type header is ignored.
_MEDIA_TYPE = re.compile(r"[a-z0-9!#$&^_.+-]{1,64}/[a-z0-9!#$&^_.+-]{1,64}")
_CHARSET = re.compile(r"[a-z0-9_.:()+-]{1,40}")


class PolicyError(Exception):
    """The client was asked to send a request it never sends."""


@dataclass(frozen=True)
class Page:
    """One JSON response, or a note that it has not changed.

    ``not_modified`` is true when the server answered 304 to a request that
    named an earlier response's ETag; ``data`` is then None.
    """

    data: Any
    etag: str | None = None
    not_modified: bool = False


@dataclass(frozen=True)
class RobotsFile:
    """A host's robots.txt. ``text`` is None when the server has none for us (HTTP 4xx)."""

    status: int
    text: str | None


@dataclass(frozen=True)
class Document:
    """A web page's answer.

    ``content_type`` is the media type in lower case, such as ``text/html``,
    or "" when the server sent none that can be read. ``body`` is empty unless
    the status is 200. ``location`` is a redirect's ``Location`` header as
    sent, and None for any other answer.
    """

    status: int
    content_type: str
    charset: str | None
    body: bytes = field(repr=False)
    location: str | None = field(default=None, repr=False)


def parse_content_type(value: str | None) -> tuple[str, str | None]:
    """Return a Content-Type header's media type and charset, both in lower case.

    A part that is missing or not a plain name comes back as "" or None.
    """
    if not value:
        return "", None
    media, *params = value.split(";")
    media = media.strip().lower()
    charset = None
    for param in params:
        key, _, raw = param.partition("=")
        if key.strip().lower() == "charset":
            name = raw.strip().strip("\"'").lower()
            charset = name if _CHARSET.fullmatch(name) else None
            break
    return (media if _MEDIA_TYPE.fullmatch(media) else ""), charset


def _target(url: str, params: Mapping[str, str] | None) -> str:
    """The path and query of a request, as robots.txt rules are matched against them."""
    # Built as the request itself is: httpx.URL(url, params=None) would drop
    # a query that is part of the address.
    return httpx.Request("GET", url, params=params).url.raw_path.decode("ascii")


def usable_etag(value: str | None) -> str | None:
    """Return an ETag that may be sent back to the server, or None."""
    if not value:
        return None
    value = value.strip()
    return value if _ETAG.match(value) else None


@dataclass(frozen=True)
class Limits:
    """The politeness and safety limits of one run."""

    min_interval_s: float = 2.0
    max_attempts: int = 3
    backoff_base_s: float = 2.0
    backoff_cap_s: float = 60.0
    max_retry_after_s: float = 60.0
    max_requests: int = 60
    max_requests_per_host: int = 200
    # The largest boards seen, about 3,600 postings on Greenhouse, sent 34 and
    # 38 MiB on 2026-12-19 (SPEC.md, A45).
    max_response_bytes: int = 128 * 1024 * 1024
    connect_timeout_s: float = 10.0
    read_timeout_s: float = 30.0
    total_timeout_s: float = 120.0


def request_cap_for(board_count: int) -> int:
    """Return the most requests a run over ``board_count`` boards may send."""
    return 2 * board_count + 20


def check_request(method: str, url: httpx.URL, allowed_hosts: frozenset[str]) -> str:
    """Return the host of a request the client may send, or raise ``PolicyError``."""
    if method.upper() != "GET":
        raise PolicyError(f"only GET requests are sent, not {method}")
    if url.scheme != "https":
        raise PolicyError("only https addresses are requested")
    if url.userinfo:
        raise PolicyError("addresses with credentials are not requested")
    if url.port not in (None, 443):
        raise PolicyError("only the default https port is used")
    host = url.host.lower()
    if host not in allowed_hosts:
        raise PolicyError("the host is not on the list of job-board API hosts")
    return host


# Where a redirect's Location waits while httpx handles the response.
_HELD_LOCATION = "job_ledger.location"


def _hold_location(response: httpx.Response) -> None:
    """Keep a redirect's Location away from httpx, which parses it to prepare the redirect.

    The client never follows one, and a Location that httpx cannot parse
    would fail the whole request. ``_attempt`` puts the value back.
    """
    if response.has_redirect_location:
        location = response.headers.pop("location")
        response.extensions = {**response.extensions, _HELD_LOCATION: location}


class _Retry(Exception):
    """An attempt failed in a way that may be tried again after ``wait`` seconds."""

    def __init__(self, error: FetchError, wait: float | None = None) -> None:
        super().__init__(str(error))
        self.error = error
        self.wait = wait


class PoliteClient:
    """Reads JSON from the allowed job-board API hosts, or web pages from a caller's hosts, politely."""

    def __init__(
        self,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        limits: Limits | None = None,
        allowed_hosts: frozenset[str] = ALLOWED_HOSTS,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        rng: Callable[[], float] = random.random,
    ) -> None:
        self.limits = limits or Limits()
        self._allowed_hosts = allowed_hosts
        self._clock = clock
        self._sleep = sleep
        self._now = now
        self._rng = rng
        self._requests_by_host: Counter[str] = Counter()
        self._next_allowed: dict[str, float] = {}
        # When the last request to each host ended, for a gap set afterwards.
        self._last_end: dict[str, float] = {}
        self._intervals: dict[str, float] = {}
        self._robots: dict[str, RobotsPolicy] = {}
        self._paused: set[str] = set()
        # The request hook runs before every request the underlying client
        # sends, so the GET-only and host rules hold even if a later change
        # reaches for another method of the httpx client.
        self._client = httpx.Client(
            transport=transport,
            # Proxy settings, .netrc credentials and certificate overrides in
            # the environment would change where requests go, what they
            # carry and which certificates are trusted.
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(
                self.limits.read_timeout_s, connect=self.limits.connect_timeout_s
            ),
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            event_hooks={"request": [self._guard], "response": [_hold_location]},
        )

    def __enter__(self) -> PoliteClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    @property
    def requests_sent(self) -> int:
        """Requests sent so far in this run, retries included."""
        return sum(self._requests_by_host.values())

    def requests_to(self, host: str) -> int:
        return self._requests_by_host[host]

    def set_min_interval(self, host: str, seconds: float) -> None:
        """Space requests to ``host`` by ``seconds``, if that is longer than the usual gap.

        The gap holds from the end of the last request already sent, such as
        the robots.txt request that asked for it.
        """
        interval = max(self.limits.min_interval_s, seconds)
        self._intervals[host] = interval
        if host in self._last_end:
            self._not_before(host, self._last_end[host] + interval)

    def set_robots_policy(self, host: str, policy: RobotsPolicy) -> None:
        """Refuse, from now on, every request to ``host`` that ``policy`` disallows."""
        self._robots[host] = policy

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        """GET ``url`` and return its JSON body, or raise ``FetchError``."""
        return self.get_page(url, params).data

    def get_page(
        self, url: str, params: Mapping[str, str] | None = None, *, etag: str | None = None
    ) -> Page:
        """GET ``url`` and return its JSON body with its ETag, or raise ``FetchError``.

        With ``etag``, the server is asked to answer 304 if the response has
        not changed since the one that carried that ETag.
        """
        etag = usable_etag(etag)
        headers = {"If-None-Match": etag} if etag else {}

        def interpret(host: str, status: int, response_headers: httpx.Headers, body: bytes) -> Page:
            returned = usable_etag(response_headers.get("etag"))
            if status == 304 and etag:
                self._check_challenge(status, response_headers)
                return Page(None, returned or etag, not_modified=True)
            return Page(self._interpret(host, status, response_headers, body), returned)

        return self._send(url, params, headers, interpret, body_wanted=lambda status: status == 200)

    def get_robots_txt(self, host: str) -> RobotsFile:
        """Read ``host``'s robots.txt, or raise ``FetchError`` if it cannot be read.

        As RFC 9309 says, HTTP 4xx means the host has no robots.txt for us. A
        server error, a network failure or a redirect raises: the cautious
        reading is that the host asks for nothing to be read.
        """

        def interpret(
            host: str, status: int, response_headers: httpx.Headers, body: bytes
        ) -> RobotsFile:
            self._check_challenge(status, response_headers)
            if 200 <= status < 300:
                return RobotsFile(status, body.decode("utf-8", errors="replace"))
            if 400 <= status < 500 and status not in RETRY_STATUSES:
                return RobotsFile(status, None)
            try:
                self._raise_for_status(host, status, response_headers)
            except FetchError as error:
                if error.kind is ErrorKind.REDIRECT:
                    error.location = response_headers.get("location")
                raise

        return self._send(
            f"https://{host}/robots.txt",
            None,
            {"Accept": "text/plain"},
            interpret,
            body_wanted=lambda status: 200 <= status < 300,
            body_cap=MAX_ROBOTS_BYTES,
            truncate=True,
        )

    def get_document(self, url: str) -> Document:
        """GET a web page and return its answer, or raise ``FetchError``.

        Redirects are not followed: a 3xx answer comes back with its
        ``Location`` for the caller to report. So does every other status
        except 429, 500, 502, 503 and 504, which are retried as for JSON. A
        challenge page raises ``BLOCKED``. Only a 200 answer's body is read,
        up to the size cap.
        """

        def interpret(
            host: str, status: int, response_headers: httpx.Headers, body: bytes
        ) -> Document:
            self._check_challenge(status, response_headers)
            if status in RETRY_STATUSES:
                self._raise_for_status(host, status, response_headers)
            content_type, charset = parse_content_type(response_headers.get("content-type"))
            location = response_headers.get("location") if 300 <= status < 400 else None
            return Document(status, content_type, charset, body, location)

        return self._send(
            url,
            None,
            {"Accept": DOCUMENT_ACCEPT},
            interpret,
            body_wanted=lambda status: status == 200,
        )

    # --- internals ---------------------------------------------------------

    def _send[T](
        self,
        url: str,
        params: Mapping[str, str] | None,
        headers: Mapping[str, str],
        interpret: Callable[[str, int, httpx.Headers, bytes], T],
        *,
        body_wanted: Callable[[int], bool],
        body_cap: int | None = None,
        truncate: bool = False,
    ) -> T:
        """Send one GET, with the caps, spacing and retries, and interpret its answer."""
        host = check_request("GET", httpx.URL(url), self._allowed_hosts)
        policy = self._robots.get(host)
        # Every address is checked, not only a board's first: a follow-up
        # request has its own query.
        if policy is not None and not policy.allows(_target(url, params)):
            raise FetchError(
                ErrorKind.ROBOTS, "not requested: the host's robots.txt disallows this address"
            )
        cap = self.limits.max_response_bytes if body_cap is None else body_cap
        error: FetchError | None = None
        for attempt in range(1, self.limits.max_attempts + 1):
            try:
                self._check_caps(host)
            except FetchError:
                if error is None:
                    raise
                # A cap stopped the retry: report the failure that needed it.
                raise error from None
            self._wait_for_turn(host)
            self._requests_by_host[host] += 1
            try:
                status, response_headers, body = self._attempt(
                    url, params, headers, body_wanted, cap, truncate
                )
                return interpret(host, status, response_headers, body)
            except _Retry as retry:
                error = retry.error
                wait = self._backoff(attempt) if retry.wait is None else retry.wait
                self._not_before(host, self._clock() + wait)
            finally:
                self._last_end[host] = self._clock()
                interval = self._intervals.get(host, self.limits.min_interval_s)
                self._not_before(host, self._last_end[host] + interval)
                self._client.cookies.clear()
        assert error is not None
        raise error

    def _guard(self, request: httpx.Request) -> None:
        check_request(request.method, request.url, self._allowed_hosts)

    def _check_caps(self, host: str) -> None:
        if host in self._paused:
            raise FetchError(
                ErrorKind.HOST_PAUSED,
                "not requested: the host asked for a wait too long for this run",
            )
        if self.requests_sent >= self.limits.max_requests:
            raise FetchError(
                ErrorKind.REQUEST_CAP,
                f"the run's cap of {self.limits.max_requests} requests was reached",
            )
        if self._requests_by_host[host] >= self.limits.max_requests_per_host:
            raise FetchError(
                ErrorKind.REQUEST_CAP,
                f"the cap of {self.limits.max_requests_per_host} requests to one host was reached",
            )

    def _wait_for_turn(self, host: str) -> None:
        delay = self._next_allowed.get(host, 0.0) - self._clock()
        if delay > 0:
            self._sleep(delay)

    def _not_before(self, host: str, when: float) -> None:
        self._next_allowed[host] = max(self._next_allowed.get(host, 0.0), when)

    def _backoff(self, attempt: int) -> float:
        """Wait longer after each failed attempt, with jitter: 2-4 s, then 4-8 s."""
        ceiling = min(self.limits.backoff_cap_s, self.limits.backoff_base_s * 2**attempt)
        return ceiling / 2 + self._rng() * ceiling / 2

    def _attempt(
        self,
        url: str,
        params: Mapping[str, str] | None,
        headers: Mapping[str, str],
        body_wanted: Callable[[int], bool],
        cap: int,
        truncate: bool,
    ) -> tuple[int, httpx.Headers, bytes]:
        started = self._clock()
        try:
            with self._client.stream("GET", url, params=params, headers=headers) as response:
                status = response.status_code
                response_headers = response.headers
                if _HELD_LOCATION in response.extensions:
                    response_headers["location"] = response.extensions[_HELD_LOCATION]
                body = (
                    self._read_body(response, started, cap, truncate)
                    if body_wanted(status)
                    else b""
                )
        except httpx.TimeoutException:
            raise _Retry(FetchError(ErrorKind.TIMEOUT, "the request timed out")) from None
        except httpx.TransportError:
            raise _Retry(FetchError(ErrorKind.NETWORK, "the connection failed")) from None
        except httpx.RequestError:
            raise FetchError(
                ErrorKind.INVALID_RESPONSE, "the response could not be decoded"
            ) from None
        return status, response_headers, body

    def _read_body(
        self, response: httpx.Response, started: float, cap: int, truncate: bool = False
    ) -> bytes:
        """Read a response body of at most ``cap`` bytes, or only its first ``cap`` bytes."""
        too_large = FetchError(
            ErrorKind.TOO_LARGE, f"the response is larger than {cap} bytes", response.status_code
        )
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > cap and not truncate:
            raise too_large
        codings = [
            coding.strip().lower()
            for coding in response.headers.get("content-encoding", "").split(",")
            if coding.strip().lower() not in ("", "identity")
        ]
        if len(codings) > 1:
            # Each layer multiplies what one chunk inflates to before the size
            # cap is checked, so only one is accepted.
            raise FetchError(
                ErrorKind.INVALID_RESPONSE,
                "the response is compressed more than once",
                response.status_code,
            )
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            if size + len(chunk) > cap:
                if truncate:
                    chunks.append(chunk[: cap - size])
                    break
                raise too_large
            size += len(chunk)
            if self._clock() - started > self.limits.total_timeout_s:
                raise _Retry(FetchError(ErrorKind.TIMEOUT, "the response took too long"))
            chunks.append(chunk)
        return b"".join(chunks)

    def _check_challenge(self, status: int, headers: httpx.Headers) -> None:
        if headers.get("cf-mitigated", "").lower() == "challenge":
            raise FetchError(ErrorKind.BLOCKED, "the server answered with a challenge page", status)

    def _interpret(self, host: str, status: int, headers: httpx.Headers, body: bytes) -> Any:
        self._check_challenge(status, headers)
        if status == 200:
            try:
                return json.loads(body)
            except (ValueError, RecursionError):
                raise FetchError(
                    ErrorKind.INVALID_RESPONSE, "the response is not valid JSON", status
                ) from None
        self._raise_for_status(host, status, headers)

    def _raise_for_status(self, host: str, status: int, headers: httpx.Headers) -> NoReturn:
        """Raise the error, or the retry, that an unwanted status calls for."""
        if status in RETRY_STATUSES:
            kind = ErrorKind.RATE_LIMITED if status == 429 else ErrorKind.HTTP_ERROR
            retry_after = self._retry_after(headers)
            if retry_after is not None and retry_after > self.limits.max_retry_after_s:
                # Honour the request for the whole host: nothing more is sent
                # to it in this run.
                self._paused.add(host)
                wait = (
                    f"a wait of {round(retry_after)} seconds"
                    if math.isfinite(retry_after)
                    else "a wait it did not state clearly"
                )
                raise FetchError(
                    kind,
                    f"HTTP {status}; the server asked for {wait}, so the board is left for the next run",
                    status,
                )
            raise _Retry(
                FetchError(kind, f"HTTP {status} after every attempt", status), retry_after
            )
        if status == 404:
            raise FetchError(ErrorKind.NOT_FOUND, "no board exists at this address", status)
        if status in BLOCKED_STATUSES:
            raise FetchError(
                ErrorKind.BLOCKED, f"the server refused the request (HTTP {status})", status
            )
        if status == 304:
            raise FetchError(
                ErrorKind.INVALID_RESPONSE,
                "HTTP 304 to a request that named no earlier response",
                status,
            )
        if 300 <= status < 400:
            raise FetchError(
                ErrorKind.REDIRECT, f"HTTP {status}: redirects are not followed", status
            )
        raise FetchError(ErrorKind.HTTP_ERROR, f"unexpected HTTP status {status}", status)

    def _retry_after(self, headers: httpx.Headers) -> float | None:
        """Return the wait a ``Retry-After`` header asks for, in seconds.

        A header that is present but cannot be read counts as a wait too long
        for this run: the cautious reading of a server that asked for one.
        """
        value = headers.get("retry-after", "").strip()
        if not value:
            return None
        if value.isascii() and value.replace(".", "", 1).isdigit():
            seconds = float(value)
        else:
            try:
                when = parsedate_to_datetime(value)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=UTC)
                seconds = (when - self._now()).total_seconds()
            except (TypeError, ValueError, OverflowError, IndexError):
                return math.inf
        return max(0.0, seconds) if math.isfinite(seconds) else math.inf
