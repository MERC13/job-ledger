from __future__ import annotations

import gzip
from collections.abc import Callable, Iterator
from datetime import timedelta
from email.utils import format_datetime

import httpx
import pytest

from fakes import FakeTime
from job_ledger.models import ErrorKind, FetchError
from job_ledger.web.http import (
    ALLOWED_HOSTS,
    DEFAULT_USER_AGENT,
    DOCUMENT_ACCEPT,
    MAX_ROBOTS_BYTES,
    Document,
    Limits,
    PolicyError,
    PoliteClient,
    RobotsFile,
    parse_content_type,
    request_cap_for,
    usable_etag,
)
from job_ledger.web.robots import parse_robots

URL = "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs"
OTHER_HOST_URL = "https://api.ashbyhq.com/posting-api/job-board/exampleco"

Handler = Callable[[httpx.Request], httpx.Response]


def make_client(
    handler: Handler,
    *,
    limits: Limits | None = None,
    time: FakeTime | None = None,
    jitter: float = 0.0,
    allowed_hosts: frozenset[str] = ALLOWED_HOSTS,
) -> tuple[PoliteClient, FakeTime, list[httpx.Request]]:
    """A client whose transport is ``handler`` and whose clock never really waits."""
    time = time or FakeTime()
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = PoliteClient(
        limits=limits,
        allowed_hosts=allowed_hosts,
        transport=httpx.MockTransport(recording),
        clock=time.clock,
        sleep=time.sleep,
        now=time.now,
        rng=lambda: jitter,
    )
    return client, time, seen


def answers(*responses: httpx.Response | Exception) -> Handler:
    """Answer successive requests with the given responses, repeating the last."""
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return handler


def error_of(client: PoliteClient, url: str = URL) -> FetchError:
    with pytest.raises(FetchError) as caught:
        client.get_json(url)
    return caught.value


def test_returns_json_and_identifies_itself() -> None:
    client, _, seen = make_client(answers(httpx.Response(200, json={"jobs": []})))
    assert client.get_json(URL, {"content": "true"}) == {"jobs": []}
    (request,) = seen
    assert request.method == "GET"
    assert request.url.params["content"] == "true"
    assert request.headers["user-agent"] == DEFAULT_USER_AGENT
    assert request.headers["accept"] == "application/json"


def test_default_user_agent_names_nobody() -> None:
    assert "@" not in DEFAULT_USER_AGENT
    assert "http" not in DEFAULT_USER_AGENT.lower()
    assert "ledger" not in DEFAULT_USER_AGENT.lower()


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/jobs/view/1",
        "https://jobs.lever.co/exampleco",
        "http://api.lever.co/v0/postings/exampleco",
        "https://api.lever.co:8443/v0/postings/exampleco",
        "https://someone:secret@api.lever.co/v0/postings/exampleco",
        "https://api.lever.co.example.net/v0/postings/exampleco",
    ],
)
def test_refuses_addresses_off_the_allow_list(url: str) -> None:
    client, _, seen = make_client(answers(httpx.Response(200, json=[])))
    with pytest.raises(PolicyError):
        client.get_json(url)
    assert seen == []
    assert client.requests_sent == 0


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "HEAD"])
def test_nothing_but_get_can_be_sent(method: str) -> None:
    # Even the wrapped httpx client refuses: applications are never submitted.
    client, _, seen = make_client(answers(httpx.Response(200, json=[])))
    with pytest.raises(PolicyError):
        client._client.request(method, "https://api.lever.co/v0/postings/exampleco/abc")
    assert seen == []


def test_the_client_offers_no_sending_method_other_than_get() -> None:
    public = {name for name in dir(PoliteClient) if not name.startswith("_")}
    assert public == {
        "close",
        "get_document",
        "get_json",
        "get_page",
        "get_robots_txt",
        "requests_sent",
        "requests_to",
        "set_min_interval",
        "set_robots_policy",
    }


def test_requests_to_one_host_are_spaced() -> None:
    client, time, _ = make_client(answers(httpx.Response(200, json=[])))
    client.get_json(URL)
    client.get_json(URL)
    assert time.sleeps == [2.0]
    client.get_json(OTHER_HOST_URL)
    assert time.sleeps == [2.0], "another host does not have to wait"


@pytest.mark.parametrize(
    "first",
    [
        httpx.Response(404),
        httpx.Response(403),
        httpx.Response(200, content=b"not json"),
        httpx.Response(302, headers={"location": "https://elsewhere.example.net/"}),
    ],
)
def test_the_spacing_holds_after_a_failure_and_across_addresses(first: httpx.Response) -> None:
    client, time, seen = make_client(answers(first, httpx.Response(200, json=[])))
    with pytest.raises(FetchError):
        client.get_json(URL)
    client.get_json(URL.replace("exampleco", "otherco"))
    assert (len(seen), time.sleeps) == (2, [2.0])


def test_the_spacing_holds_after_a_network_failure() -> None:
    client, time, _ = make_client(
        answers(httpx.ConnectError("refused"), httpx.Response(200, json=[]))
    )
    client.get_json(URL)
    client.get_json(URL.replace("exampleco", "otherco"))
    assert time.sleeps == [2.0, 2.0], "the wait before the retry, then the usual spacing"


def test_the_default_limits_are_the_documented_ones() -> None:
    # SPEC.md, section 2.1 (Politeness), states the spacing, the attempts, the
    # Retry-After limit, the per-host cap, the size and the total time: change
    # both together. The others are this code's own: the backoff ceiling, the
    # timeouts, and max_requests, which every run replaces with its own cap.
    assert Limits() == Limits(
        min_interval_s=2.0,
        max_attempts=3,
        backoff_base_s=2.0,
        backoff_cap_s=60.0,
        max_retry_after_s=60.0,
        max_requests=60,
        max_requests_per_host=200,
        max_response_bytes=128 * 1024 * 1024,
        connect_timeout_s=10.0,
        read_timeout_s=30.0,
        total_timeout_s=120.0,
    )


def test_settings_in_the_environment_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    # A proxy, .netrc credentials or another certificate store would change
    # where requests go and what they carry.
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.net:3128")
    with PoliteClient() as client:
        assert client._client.trust_env is False


def test_no_wait_when_enough_time_has_passed() -> None:
    client, time, _ = make_client(answers(httpx.Response(200, json=[])))
    client.get_json(URL)
    time.advance(5)
    client.get_json(URL)
    assert time.sleeps == []


def test_retries_a_server_error_with_growing_waits() -> None:
    client, time, seen = make_client(
        answers(httpx.Response(503), httpx.Response(502), httpx.Response(200, json=[1]))
    )
    assert client.get_json(URL) == [1]
    assert len(seen) == 3
    assert time.sleeps == [2.0, 4.0]
    assert client.requests_sent == 3


def test_waits_between_attempts_stay_within_their_ranges() -> None:
    # The longest waits the jitter allows: 2-4 s, then 4-8 s.
    client, time, seen = make_client(answers(httpx.Response(503)), jitter=1.0)
    assert error_of(client).kind is ErrorKind.HTTP_ERROR
    assert (len(seen), time.sleeps) == (3, [4.0, 8.0])


@pytest.mark.parametrize(
    ("status", "kind"),
    [(429, ErrorKind.RATE_LIMITED), (500, ErrorKind.HTTP_ERROR), (504, ErrorKind.HTTP_ERROR)],
)
def test_gives_up_after_three_attempts(status: int, kind: ErrorKind) -> None:
    client, _, seen = make_client(answers(httpx.Response(status)))
    error = error_of(client)
    assert (error.kind, error.http_status) == (kind, status)
    assert len(seen) == 3


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (404, ErrorKind.NOT_FOUND),
        (401, ErrorKind.BLOCKED),
        (403, ErrorKind.BLOCKED),
        (400, ErrorKind.HTTP_ERROR),
        (410, ErrorKind.HTTP_ERROR),
        (501, ErrorKind.HTTP_ERROR),
        (204, ErrorKind.HTTP_ERROR),
    ],
)
def test_other_statuses_are_never_retried(status: int, kind: ErrorKind) -> None:
    client, _, seen = make_client(answers(httpx.Response(status)))
    error = error_of(client)
    assert (error.kind, error.http_status) == (kind, status)
    assert len(seen) == 1


def test_a_redirect_is_reported_and_not_followed() -> None:
    redirect = httpx.Response(302, headers={"location": "https://elsewhere.example.net/"})
    client, _, seen = make_client(answers(redirect))
    assert error_of(client).kind is ErrorKind.REDIRECT
    assert len(seen) == 1


def test_a_challenge_page_is_a_block_and_is_not_retried() -> None:
    challenge = httpx.Response(503, headers={"cf-mitigated": "challenge"}, html="<html></html>")
    client, _, seen = make_client(answers(challenge))
    assert error_of(client).kind is ErrorKind.BLOCKED
    assert len(seen) == 1


def test_retry_after_in_seconds_is_honoured() -> None:
    client, time, _ = make_client(
        answers(httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(200, json=[]))
    )
    assert client.get_json(URL) == []
    assert time.sleeps == [7.0]


def test_retry_after_as_a_date_is_honoured() -> None:
    time = FakeTime()
    when = format_datetime(time.now() + timedelta(seconds=30), usegmt=True)
    client, time, _ = make_client(
        answers(httpx.Response(503, headers={"retry-after": when}), httpx.Response(200, json=[])),
        time=time,
    )
    assert client.get_json(URL) == []
    assert time.sleeps == [30.0]


def test_a_long_retry_after_leaves_the_whole_host_for_the_next_run() -> None:
    client, time, seen = make_client(
        answers(httpx.Response(429, headers={"retry-after": "3600"}), httpx.Response(200, json=[]))
    )
    first = error_of(client)
    assert first.kind is ErrorKind.RATE_LIMITED
    assert "3600" in first.detail
    assert len(seen) == 1, "no retry"
    time.advance(7200)
    assert error_of(client).kind is ErrorKind.HOST_PAUSED
    assert len(seen) == 1, "nothing more is sent to that host, however long the run lasts"
    assert client.get_json(OTHER_HOST_URL) == []
    assert time.sleeps == []


def test_retry_after_may_hold_a_fraction() -> None:
    client, time, _ = make_client(
        answers(httpx.Response(429, headers={"retry-after": "7.5"}), httpx.Response(200, json=[]))
    )
    assert client.get_json(URL) == []
    assert time.sleeps == [7.5]


@pytest.mark.parametrize(
    "value",
    [
        b"soon",
        b"-5",
        b"inf",
        b"1" * 400,
        b"Fri, 31 Dec 99999 23:59:59 GMT",
        # A digit, but not an ASCII one.
        "\u0663".encode(),
    ],
)
def test_a_retry_after_that_cannot_be_read_leaves_the_host_alone(value: bytes) -> None:
    # The cautious reading: the server asked for a wait, and this run cannot
    # tell how long.
    limited = httpx.Response(429, headers=[(b"retry-after", value)])
    client, time, seen = make_client(answers(limited, httpx.Response(200, json=[])))
    first = error_of(client)
    assert first.kind is ErrorKind.RATE_LIMITED
    assert "a wait it did not state clearly" in first.detail
    assert error_of(client).kind is ErrorKind.HOST_PAUSED
    assert (len(seen), time.sleeps) == (1, [])


def test_the_longest_wait_honoured_within_a_run_is_one_minute() -> None:
    client, time, seen = make_client(
        answers(httpx.Response(429, headers={"retry-after": "60"}), httpx.Response(200, json=[]))
    )
    assert client.get_json(URL) == []
    assert time.sleeps == [60.0]

    client, time, seen = make_client(
        answers(httpx.Response(429, headers={"retry-after": "61"}), httpx.Response(200, json=[]))
    )
    assert error_of(client).kind is ErrorKind.RATE_LIMITED
    assert (len(seen), time.sleeps) == (1, [])


@pytest.mark.parametrize(
    ("failure", "kind"),
    [
        (httpx.ConnectError("refused"), ErrorKind.NETWORK),
        (httpx.ReadError("reset"), ErrorKind.NETWORK),
        (httpx.ReadTimeout("slow"), ErrorKind.TIMEOUT),
        (httpx.ConnectTimeout("slow"), ErrorKind.TIMEOUT),
    ],
)
def test_network_failures_are_retried_then_reported(failure: Exception, kind: ErrorKind) -> None:
    client, _, seen = make_client(answers(failure))
    assert error_of(client).kind is kind
    assert len(seen) == 3


def test_a_network_failure_can_recover() -> None:
    client, _, seen = make_client(
        answers(httpx.ConnectError("refused"), httpx.Response(200, json={"ok": True}))
    )
    assert client.get_json(URL) == {"ok": True}
    assert len(seen) == 2


def test_the_run_cap_stops_requests_before_they_are_sent() -> None:
    client, _, seen = make_client(
        answers(httpx.Response(200, json=[])), limits=Limits(max_requests=2)
    )
    client.get_json(URL)
    client.get_json(OTHER_HOST_URL)
    assert error_of(client).kind is ErrorKind.REQUEST_CAP
    assert len(seen) == 2


def test_the_per_host_cap_leaves_other_hosts_alone() -> None:
    client, _, seen = make_client(
        answers(httpx.Response(200, json=[])), limits=Limits(max_requests_per_host=1)
    )
    client.get_json(URL)
    assert error_of(client).kind is ErrorKind.REQUEST_CAP
    assert client.get_json(OTHER_HOST_URL) == []
    assert len(seen) == 2
    assert client.requests_to("boards-api.greenhouse.io") == 1


def test_retries_count_toward_the_cap_and_the_real_failure_is_reported() -> None:
    client, _, seen = make_client(answers(httpx.Response(503)), limits=Limits(max_requests=2))
    error = error_of(client)
    assert (error.kind, error.http_status) == (ErrorKind.HTTP_ERROR, 503)
    assert len(seen) == 2


def test_request_cap_is_twice_the_boards_plus_twenty() -> None:
    assert request_cap_for(5) == 30
    assert request_cap_for(150) == 320


def test_a_declared_size_over_the_limit_is_refused() -> None:
    big = httpx.Response(200, headers={"content-length": "999"}, content=b"[]")
    client, _, seen = make_client(answers(big), limits=Limits(max_response_bytes=100))
    assert error_of(client).kind is ErrorKind.TOO_LARGE
    assert len(seen) == 1


def test_a_body_over_the_limit_is_refused_while_reading() -> None:
    def chunks() -> object:
        for _ in range(10):
            yield b"x" * 40

    big = httpx.Response(200, content=chunks())
    client, _, _ = make_client(answers(big), limits=Limits(max_response_bytes=100))
    assert error_of(client).kind is ErrorKind.TOO_LARGE


def test_a_body_that_takes_too_long_is_a_timeout() -> None:
    time = FakeTime()

    def slow(request: httpx.Request) -> httpx.Response:
        def chunks() -> Iterator[bytes]:
            for _ in range(3):
                time.advance(50)
                yield b" "

        return httpx.Response(200, content=chunks())

    client, _, seen = make_client(slow, time=time)
    assert error_of(client).kind is ErrorKind.TIMEOUT
    assert len(seen) == 3, "a timeout is tried again"


def test_a_response_compressed_once_is_read() -> None:
    body = gzip.compress(b'{"jobs": []}')
    compressed = httpx.Response(200, headers={"content-encoding": "gzip"}, content=body)
    client, _, _ = make_client(answers(compressed))
    assert client.get_json(URL) == {"jobs": []}


@pytest.mark.parametrize("coding", ["gzip, gzip", "gzip, deflate", "deflate,gzip"])
def test_a_response_compressed_more_than_once_is_refused(coding: str) -> None:
    # Each layer multiplies how much one chunk can inflate to. A streamed body,
    # because httpx decodes one given as bytes while building the response.
    body = gzip.compress(gzip.compress(b"[]"))
    layered = httpx.Response(200, headers={"content-encoding": coding}, content=iter([body]))
    client, _, seen = make_client(answers(layered))
    error = error_of(client)
    assert (error.kind, error.detail) == (
        ErrorKind.INVALID_RESPONSE,
        "the response is compressed more than once",
    )
    assert len(seen) == 1


@pytest.mark.parametrize("body", [b"<html>not json</html>", b"", b"\xff\xfe", b"[" * 100_000])
def test_a_body_that_is_not_json_is_an_invalid_response(body: bytes) -> None:
    client, _, seen = make_client(answers(httpx.Response(200, content=body)))
    assert error_of(client).kind is ErrorKind.INVALID_RESPONSE
    assert len(seen) == 1


def test_cookies_are_not_carried_between_requests() -> None:
    client, _, seen = make_client(
        answers(httpx.Response(200, headers={"set-cookie": "visitor=abc; Path=/"}, json=[]))
    )
    client.get_json(URL)
    client.get_json(URL)
    assert "cookie" not in seen[1].headers


def test_error_text_never_holds_the_address() -> None:
    # Error text reaches logs and reports that must not name private boards.
    for response in (
        httpx.Response(404),
        httpx.Response(403),
        httpx.Response(500),
        httpx.Response(302, headers={"location": "https://elsewhere.example.net/exampleco"}),
        httpx.Response(200, content=b"nope"),
        httpx.ConnectError("could not reach https://boards-api.greenhouse.io/v1/boards/exampleco"),
    ):
        client, _, _ = make_client(answers(response))
        error = error_of(client)
        assert "exampleco" not in str(error)
        assert "greenhouse" not in str(error)


# --- Conditional reads ----------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "usable"),
    [
        ('"abc"', '"abc"'),
        ('W/"145e6-xyz"', 'W/"145e6-xyz"'),
        ('  W/"a"  ', 'W/"a"'),
        ('""', '""'),
        ("abc", None),
        ('"a"b"', None),
        ('"a\nb"', None),
        ('"' + "x" * 201 + '"', None),
        ("", None),
        (None, None),
    ],
)
def test_only_well_formed_etags_are_sent_back(value: str | None, usable: str | None) -> None:
    assert usable_etag(value) == usable


def test_a_page_carries_its_etag_and_sends_none_unasked() -> None:
    client, _, seen = make_client(answers(httpx.Response(200, headers={"etag": 'W/"v1"'}, json=[])))
    page = client.get_page(URL)
    assert (page.data, page.etag, page.not_modified) == ([], 'W/"v1"', False)
    assert "if-none-match" not in seen[0].headers


def test_an_unchanged_response_is_a_304_with_no_body() -> None:
    client, _, seen = make_client(answers(httpx.Response(304, headers={"etag": 'W/"v1"'})))
    page = client.get_page(URL, etag='W/"v1"')
    assert (page.data, page.etag, page.not_modified) == (None, 'W/"v1"', True)
    assert seen[0].headers["if-none-match"] == 'W/"v1"'
    assert client.requests_sent == 1


def test_a_304_without_an_etag_keeps_the_one_sent() -> None:
    client, _, _ = make_client(answers(httpx.Response(304)))
    assert client.get_page(URL, etag='"v1"').etag == '"v1"'


def test_a_changed_response_comes_back_whole_with_its_new_etag() -> None:
    client, _, _ = make_client(answers(httpx.Response(200, headers={"etag": '"v2"'}, json=[1])))
    page = client.get_page(URL, etag='"v1"')
    assert (page.data, page.etag, page.not_modified) == ([1], '"v2"', False)


def test_a_malformed_etag_is_neither_sent_nor_kept() -> None:
    client, _, seen = make_client(
        answers(httpx.Response(200, headers={"etag": "no quotes"}, json=[]))
    )
    assert client.get_page(URL, etag="no quotes").etag is None
    assert "if-none-match" not in seen[0].headers


def test_a_304_to_a_request_that_named_no_etag_is_invalid() -> None:
    client, _, _ = make_client(answers(httpx.Response(304)))
    error = error_of(client)
    assert (error.kind, error.http_status) == (ErrorKind.INVALID_RESPONSE, 304)


# --- robots.txt --------------------------------------------------------------------

HOST = "api.lever.co"


def test_robots_txt_is_read_as_text() -> None:
    client, _, seen = make_client(answers(httpx.Response(200, text="User-agent: *\nAllow: /\n")))
    assert client.get_robots_txt(HOST) == RobotsFile(200, "User-agent: *\nAllow: /\n")
    (request,) = seen
    assert str(request.url) == "https://api.lever.co/robots.txt"
    assert request.headers["accept"] == "text/plain"
    assert client.requests_to(HOST) == 1


@pytest.mark.parametrize("status", [401, 403, 404, 410])
def test_a_missing_or_refused_robots_txt_restricts_nothing(status: int) -> None:
    # RFC 9309, section 2.3.1.3: "unavailable" means no rules.
    client, _, seen = make_client(answers(httpx.Response(status)))
    assert client.get_robots_txt(HOST) == RobotsFile(status, None)
    assert len(seen) == 1


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (httpx.Response(503), ErrorKind.HTTP_ERROR),
        (httpx.Response(429), ErrorKind.RATE_LIMITED),
        (httpx.Response(301, headers={"location": "https://elsewhere.example.net/"}), None),
        (httpx.ConnectError("refused"), ErrorKind.NETWORK),
    ],
)
def test_an_unreachable_robots_txt_raises(
    response: httpx.Response | Exception, kind: ErrorKind | None
) -> None:
    client, _, _ = make_client(answers(response))
    with pytest.raises(FetchError) as caught:
        client.get_robots_txt(HOST)
    if kind is not None:
        assert caught.value.kind is kind


def test_a_huge_robots_txt_is_cut_at_its_cap() -> None:
    body = b"User-agent: *\n" + b"# padding\n" * (MAX_ROBOTS_BYTES // 5)
    client, _, _ = make_client(answers(httpx.Response(200, content=body)))
    robots = client.get_robots_txt(HOST)
    assert robots.text is not None
    assert len(robots.text.encode()) == MAX_ROBOTS_BYTES
    assert robots.text.startswith("User-agent: *")


def test_a_challenge_page_for_robots_txt_is_a_block() -> None:
    client, _, _ = make_client(
        answers(httpx.Response(403, headers={"cf-mitigated": "challenge"}, text="<html/>"))
    )
    with pytest.raises(FetchError) as caught:
        client.get_robots_txt(HOST)
    assert caught.value.kind is ErrorKind.BLOCKED


def test_a_crawl_delay_widens_the_gap_for_its_host_only() -> None:
    client, time, _ = make_client(answers(httpx.Response(200, json=[])))
    client.set_min_interval("boards-api.greenhouse.io", 5.0)
    client.set_min_interval("api.ashbyhq.com", 0.5)
    client.get_json(URL)
    client.get_json(URL)
    client.get_json(OTHER_HOST_URL)
    client.get_json(OTHER_HOST_URL)
    assert time.sleeps == [5.0, 2.0], "a shorter delay never shortens the usual gap"


def test_a_crawl_delay_holds_from_the_robots_request_that_asked_for_it() -> None:
    client, time, seen = make_client(answers(httpx.Response(200, json=[])))
    client.get_robots_txt("boards-api.greenhouse.io")
    client.set_min_interval("boards-api.greenhouse.io", 30.0)
    client.get_json(URL)
    client.get_json(URL)
    assert time.sleeps == [30.0, 30.0]
    assert len(seen) == 3


def test_every_request_is_checked_against_the_hosts_robots_rules() -> None:
    # A board's first address may be allowed while its follow-ups are not.
    client, _, seen = make_client(answers(httpx.Response(200, json=[])))
    policy = parse_robots("User-agent: *\nDisallow: /*skip=\n", "job-board-reader")
    client.set_robots_policy("api.lever.co", policy)
    lever = "https://api.lever.co/v0/postings/exampleco"
    assert client.get_json(lever, {"mode": "json"}) == []
    with pytest.raises(FetchError) as caught:
        client.get_json(lever, {"mode": "json", "skip": "1"})
    assert caught.value.kind is ErrorKind.ROBOTS
    assert "exampleco" not in str(caught.value)
    assert len(seen) == 1, "the disallowed request was never sent"
    assert client.requests_sent == 1
    # Other hosts are not affected.
    client.get_json(URL)
    assert len(seen) == 2


def test_robots_rules_see_the_query_as_it_is_sent() -> None:
    client, _, seen = make_client(answers(httpx.Response(200, json=[])))
    policy = parse_robots("User-agent: *\nDisallow: /v1/boards/*?content=true$\n", "x")
    client.set_robots_policy("boards-api.greenhouse.io", policy)
    with pytest.raises(FetchError):
        client.get_json(URL, {"content": "true"})
    assert client.get_json(URL, {"content": "false"}) == []
    assert str(seen[0].url).endswith("?content=false")


# --- Web pages ---------------------------------------------------------------------

PAGE_HOST = "www.example.com"
PAGE = "https://www.example.com/about"


def page_client(
    handler: Handler, *, limits: Limits | None = None
) -> tuple[PoliteClient, FakeTime, list[httpx.Request]]:
    return make_client(handler, limits=limits, allowed_hosts=frozenset({PAGE_HOST}))


def document_error(client: PoliteClient, url: str = PAGE) -> FetchError:
    with pytest.raises(FetchError) as caught:
        client.get_document(url)
    return caught.value


def test_a_document_comes_back_with_its_type_charset_and_body() -> None:
    body = b"<p>Caf\xe9</p>"
    client, _, seen = page_client(
        answers(
            httpx.Response(
                200, headers={"content-type": "text/html; charset=ISO-8859-1"}, content=body
            )
        )
    )
    assert client.get_document(PAGE) == Document(200, "text/html", "iso-8859-1", body)
    (request,) = seen
    assert request.method == "GET"
    assert request.headers["accept"] == DOCUMENT_ACCEPT
    assert request.headers["user-agent"] == DEFAULT_USER_AGENT


def test_a_redirect_comes_back_with_its_location_and_is_not_followed() -> None:
    moved = httpx.Response(
        301, headers={"location": "https://www.example.com/about-us"}, text="<p>moved</p>"
    )
    client, _, seen = page_client(answers(moved))
    document = client.get_document(PAGE)
    assert (document.status, document.location, document.body) == (
        301,
        "https://www.example.com/about-us",
        b"",
    )
    assert len(seen) == 1


@pytest.mark.parametrize("status", [204, 400, 401, 403, 404, 410, 501])
def test_other_answers_come_back_once_without_a_body(status: int) -> None:
    client, _, seen = page_client(answers(httpx.Response(status, text="<p>no</p>")))
    document = client.get_document(PAGE)
    assert (document.status, document.body, document.location) == (status, b"", None)
    assert len(seen) == 1


def test_a_document_is_retried_as_json_is() -> None:
    client, time, seen = page_client(answers(httpx.Response(503), httpx.Response(200, text="ok")))
    assert client.get_document(PAGE).body == b"ok"
    assert (len(seen), time.sleeps) == (2, [2.0])

    client, time, _ = page_client(
        answers(httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(200, text="ok"))
    )
    assert client.get_document(PAGE).status == 200
    assert time.sleeps == [7.0]

    client, _, seen = page_client(answers(httpx.Response(502)))
    error = document_error(client)
    assert (error.kind, error.http_status, len(seen)) == (ErrorKind.HTTP_ERROR, 502, 3)


def test_a_long_retry_after_leaves_the_page_host_alone() -> None:
    client, _, seen = page_client(
        answers(httpx.Response(429, headers={"retry-after": "3600"}), httpx.Response(200))
    )
    assert document_error(client).kind is ErrorKind.RATE_LIMITED
    assert document_error(client).kind is ErrorKind.HOST_PAUSED
    assert len(seen) == 1


@pytest.mark.parametrize("status", [200, 403, 503])
def test_a_challenge_page_is_a_block_for_a_document(status: int) -> None:
    challenge = httpx.Response(status, headers={"cf-mitigated": "challenge"}, text="<html/>")
    client, _, seen = page_client(answers(challenge))
    error = document_error(client)
    assert (error.kind, error.http_status, len(seen)) == (ErrorKind.BLOCKED, status, 1)


def test_a_document_over_the_size_cap_is_refused() -> None:
    declared = httpx.Response(200, headers={"content-length": "999"}, content=b"<p></p>")
    client, _, _ = page_client(answers(declared), limits=Limits(max_response_bytes=100))
    assert document_error(client).kind is ErrorKind.TOO_LARGE

    streamed = httpx.Response(200, content=iter([b"x" * 60, b"x" * 60]))
    client, _, _ = page_client(answers(streamed), limits=Limits(max_response_bytes=100))
    assert document_error(client).kind is ErrorKind.TOO_LARGE


def test_a_compressed_document_is_read() -> None:
    body = gzip.compress(b"<p>Hello</p>")
    compressed = httpx.Response(
        200, headers={"content-encoding": "gzip", "content-type": "text/html"}, content=body
    )
    client, _, _ = page_client(answers(compressed))
    assert client.get_document(PAGE).body == b"<p>Hello</p>"


def test_a_document_keeps_to_the_hosts_robots_rules() -> None:
    client, _, seen = page_client(answers(httpx.Response(200, text="ok")))
    client.set_robots_policy(PAGE_HOST, parse_robots("User-agent: *\nDisallow: /about\n", "x"))
    error = document_error(client)
    assert error.kind is ErrorKind.ROBOTS
    assert "example" not in str(error)
    assert seen == []


def test_a_document_is_only_read_from_the_given_hosts_and_only_with_get() -> None:
    client, _, seen = page_client(answers(httpx.Response(200, text="ok")))
    with pytest.raises(PolicyError):
        client.get_document("https://www.example.org/about")
    with pytest.raises(PolicyError):
        client._client.request("POST", PAGE)
    assert seen == []


@pytest.mark.parametrize(
    ("header", "parsed"),
    [
        ("text/html; charset=UTF-8", ("text/html", "utf-8")),
        ('Text/HTML;Charset="ISO-8859-1"', ("text/html", "iso-8859-1")),
        ("text/html; boundary=x; charset=windows-1252", ("text/html", "windows-1252")),
        ("text/plain", ("text/plain", None)),
        ("application/xhtml+xml", ("application/xhtml+xml", None)),
        ("text/html; charset=<bad name>", ("text/html", None)),
        ("nonsense", ("", None)),
        ("", ("", None)),
        (None, ("", None)),
    ],
)
def test_a_content_type_is_split_into_type_and_charset(
    header: str | None, parsed: tuple[str, str | None]
) -> None:
    assert parse_content_type(header) == parsed


@pytest.mark.parametrize("location", ["javascript:void(0)", "https://[::1", "https://a b/"])
def test_a_location_httpx_cannot_parse_is_still_a_redirect(location: str) -> None:
    # httpx parses a Location to prepare the redirect even when it is not
    # followed; a malformed one must not turn into a network failure.
    moved = httpx.Response(302, headers={"location": location})
    client, _, seen = make_client(answers(moved))
    assert error_of(client).kind is ErrorKind.REDIRECT
    assert len(seen) == 1

    client, _, seen = page_client(answers(moved))
    document = client.get_document(PAGE)
    assert (document.status, document.location, len(seen)) == (302, location, 1)
