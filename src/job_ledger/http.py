"""A deliberately limited HTTP client for public job-board APIs.

It sends GET requests only, over HTTPS only, and only to the hosts in
``ALLOWED_HOSTS``. It spaces requests to one host, retries a small set of
failures with growing waits, honours ``Retry-After``, caps the requests of a
run and the size of a response, and never follows a redirect. It ignores
proxy and certificate settings in the environment, so its connections go
straight to those hosts.

There is no way to send a POST with it: an application can only be submitted
by the owner, by hand.
"""

from __future__ import annotations

import json
import math
import random
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from job_ledger import __version__
from job_ledger.models import ErrorKind, FetchError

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


class PolicyError(Exception):
    """The client was asked to send a request it never sends."""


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
    max_response_bytes: int = 32 * 1024 * 1024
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


class _Retry(Exception):
    """An attempt failed in a way that may be tried again after ``wait`` seconds."""

    def __init__(self, error: FetchError, wait: float | None = None) -> None:
        super().__init__(str(error))
        self.error = error
        self.wait = wait


class PoliteClient:
    """Reads JSON from the allowed job-board API hosts, politely."""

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
            event_hooks={"request": [self._guard]},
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

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        """GET ``url`` and return its JSON body, or raise ``FetchError``."""
        host = check_request("GET", httpx.URL(url), self._allowed_hosts)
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
                return self._attempt(host, url, params)
            except _Retry as retry:
                error = retry.error
                wait = self._backoff(attempt) if retry.wait is None else retry.wait
                self._not_before(host, self._clock() + wait)
            finally:
                self._not_before(host, self._clock() + self.limits.min_interval_s)
                self._client.cookies.clear()
        assert error is not None
        raise error

    # --- internals ---------------------------------------------------------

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

    def _attempt(self, host: str, url: str, params: Mapping[str, str] | None) -> Any:
        started = self._clock()
        try:
            with self._client.stream("GET", url, params=params) as response:
                status = response.status_code
                headers = response.headers
                body = self._read_body(response, started) if status == 200 else b""
        except httpx.TimeoutException:
            raise _Retry(FetchError(ErrorKind.TIMEOUT, "the request timed out")) from None
        except httpx.TransportError:
            raise _Retry(FetchError(ErrorKind.NETWORK, "the connection failed")) from None
        except httpx.RequestError:
            raise FetchError(
                ErrorKind.INVALID_RESPONSE, "the response could not be decoded"
            ) from None
        return self._interpret(host, status, headers, body)

    def _read_body(self, response: httpx.Response, started: float) -> bytes:
        cap = self.limits.max_response_bytes
        too_large = FetchError(
            ErrorKind.TOO_LARGE, f"the response is larger than {cap} bytes", response.status_code
        )
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > cap:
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
            size += len(chunk)
            if size > cap:
                raise too_large
            if self._clock() - started > self.limits.total_timeout_s:
                raise _Retry(FetchError(ErrorKind.TIMEOUT, "the response took too long"))
            chunks.append(chunk)
        return b"".join(chunks)

    def _interpret(self, host: str, status: int, headers: httpx.Headers, body: bytes) -> Any:
        if headers.get("cf-mitigated", "").lower() == "challenge":
            raise FetchError(ErrorKind.BLOCKED, "the server answered with a challenge page", status)
        if status == 200:
            try:
                return json.loads(body)
            except (ValueError, RecursionError):
                raise FetchError(
                    ErrorKind.INVALID_RESPONSE, "the response is not valid JSON", status
                ) from None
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
