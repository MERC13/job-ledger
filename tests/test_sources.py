"""Reading prep sources. Every host, page and robots.txt here is invented."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence

import httpx
import pytest

from fakes import FakeTime
from job_ledger.errors import ConfigError
from job_ledger.prep import sources
from job_ledger.prep.sources import (
    MAX_DETAIL_CHARS,
    MAX_PAGE_BYTES,
    MAX_SOURCE_CHARS,
    MAX_SOURCE_URL_CHARS,
    MAX_TITLE_CHARS,
    SOURCE_ERROR_KINDS,
    FetchedPage,
    PageReader,
    SourceFailure,
    SourceUrlError,
    check_source_url,
    page_to_text,
)
from job_ledger.web.http import DOCUMENT_ACCEPT, PolicyError

AGENT = "page-reader/1.0 (invented agent for tests)"
ABOUT = "https://www.example.com/about"
TEAM = "https://www.example.com/team"
NEWS = "https://news.example.org/2026/launch"
ROBOTS = "https://www.example.com/robots.txt"
NEWS_ROBOTS = "https://news.example.org/robots.txt"

Answer = httpx.Response | Exception | Callable[[httpx.Request], httpx.Response]


def make_reader(
    routes: Mapping[str, Answer | list[Answer]],
    urls: Sequence[str] = (ABOUT, TEAM, NEWS),
    *,
    max_requests: int | None = None,
) -> tuple[PageReader, FakeTime, list[httpx.Request]]:
    """A reader over invented hosts. An address with no route, robots.txt included, answers 404."""
    time = FakeTime()
    seen: list[httpx.Request] = []
    queues = {
        url: list(answer) if isinstance(answer, list) else [answer]
        for url, answer in routes.items()
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        queue = queues.get(str(request.url)) or [httpx.Response(404)]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        return answer(request)

    reader = PageReader(
        urls,
        user_agent=AGENT,
        transport=httpx.MockTransport(handler),
        clock=time.clock,
        sleep=time.sleep,
        now=time.now,
        max_requests=max_requests,
    )
    return reader, time, seen


def html(markup: str, *, charset: str = "utf-8") -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": f"text/html; charset={charset}"},
        content=markup.encode(charset),
    )


def plain(text: str) -> httpx.Response:
    return httpx.Response(
        200, headers={"content-type": "text/plain; charset=utf-8"}, content=text.encode()
    )


def robots(text: str) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/plain"}, text=text)


def paths(seen: list[httpx.Request]) -> list[str]:
    return [str(request.url) for request in seen]


def read_one(answer: Answer | list[Answer]) -> FetchedPage | SourceFailure:
    reader, _, _ = make_reader({ABOUT: answer})
    return reader.read(ABOUT)


def page_of(answer: Answer | list[Answer]) -> FetchedPage:
    result = read_one(answer)
    assert isinstance(result, FetchedPage), result
    return result


def failure_of(answer: Answer | list[Answer]) -> SourceFailure:
    result = read_one(answer)
    assert isinstance(result, SourceFailure), result
    return result


# --- Addresses -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "address"),
    [
        ("https://www.example.com/about#team", "https://www.example.com/about"),
        ("https://WWW.Example.COM/About", "https://www.example.com/About"),
        ("HTTPS://www.example.com/about", "https://www.example.com/about"),
        ("https://www.example.com:443/about", "https://www.example.com/about"),
        (
            "https://www.example.com/a%20b?q=%C3%A4&x=1",
            "https://www.example.com/a%20b?q=%C3%A4&x=1",
        ),
        ("https://www.example.com/über?q=ä", "https://www.example.com/über?q=ä"),
        ("https://www.example.com", "https://www.example.com"),
        ("https://123.example.com/", "https://123.example.com/"),
        ("https://xn--bcher-kva.example.com/", "https://xn--bcher-kva.example.com/"),
    ],
)
def test_an_address_is_kept_as_given_but_for_its_fragment_and_host_case(
    text: str, address: str
) -> None:
    assert check_source_url(text) == address


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "empty"),
        ("http://www.example.com/about", "https://"),
        ("ftp://www.example.com/about", "https://"),
        ("www.example.com/about", "https://"),
        ("https:///about", "no host name"),
        ("https://someone:secret@www.example.com/", "user name or password"),
        ("https://someone@www.example.com/", "user name or password"),
        ("https://www.example.com:8443/", "port"),
        ("https://www.example.com:80/", "port"),
        ("https://127.0.0.1/", "IP address"),
        ("https://10.1.2.3/", "IP address"),
        ("https://127.1/", "IP address"),
        ("https://0177.0.0.1/", "IP address"),
        ("https://0x7f.1/", "IP address"),
        ("https://0x7f000001/", "IP address"),
        ("https://2130706433/", "IP address"),
        ("https://[::1]/", "IP address"),
        ("https://[2001:db8::1]:443/", "IP address"),
        ("https://[::ffff:127.0.0.1]/", "IP address"),
        ("https://localhost/", "local network"),
        ("https://LOCALHOST./", "local network"),
        ("https://app.localhost/", "local network"),
        ("https://printer.local/", "local network"),
        ("https://db.internal/", "local network"),
        ("https://nas.lan/", "local network"),
        ("https://router.home.arpa/", "local network"),
        ("https://1.0.0.127.in-addr.arpa/", "local network"),
        ("https://intranet/", "needs a dot"),
        ("https://www.example.com./", "not a valid DNS name"),
        ("https://www..example.com/", "not a valid DNS name"),
        ("https://-www.example.com/", "not a valid DNS name"),
        ("https://under_score.example.com/", "not a valid DNS name"),
        ("https://" + "a" * 64 + ".example.com/", "not a valid DNS name"),
        ("https://bücher.example.com/", "xn--"),
        ("https://xn--zz.example.com/", "cannot be read"),
        ("https://[::1/", "cannot be read"),
        ("https://www.example.com/a b", "space"),
        (" https://www.example.com/", "space"),
        ("https://www.example.com/about\n", "space"),
        ("https://www.example.com/\tabout", "space"),
        ("https://www.example.com/\x00", "control"),
        ("https://www.example.com/\x7f", "control"),
        ("https://www.example.com/\u200babout", "control"),
        ("https://www.example.com/\u202eabout", "control"),
        ("https://www.example.com/" + "a" * MAX_SOURCE_URL_CHARS, "longer than"),
    ],
)
def test_an_address_is_refused_with_a_plain_reason_that_never_repeats_it(
    text: str, reason: str
) -> None:
    with pytest.raises(SourceUrlError) as caught:
        check_source_url(text)
    message = str(caught.value)
    assert reason in message
    assert isinstance(caught.value, ConfigError)
    host = text.partition("://")[2].partition("/")[0]
    assert "example" not in message
    assert not host or host not in message


# --- A page and its receipt -------------------------------------------------------

PAGE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>
     About   Example Co
  </title>
  <link rel="stylesheet" href="/site.css">
  <style>body { color: red }</style>
  <script>var tracking = "not page text";</script>
</head>
<body>
  <nav><ul><li><a href="/">Home</a></li><li><a href="/team">Team</a></li></ul></nav>
  <noscript><p>Please turn on JavaScript.</p></noscript>
  <h1>About us</h1>
  <p>
     Example Co builds
     invented widgets
     for testing.
  </p>
  <template><p>Template text</p></template>
  <svg viewBox="0 0 10 10"><title>Logo</title><text>Logo text</text></svg>
  <iframe src="/frame"><p>Frame fallback</p></iframe>
  <ul>
    <li>Founded in 2001</li>
    <li>Offices in <b>three</b> invented cities</li>
  </ul>
  <script>document.write("not page text either")</script>
  <footer>Contact page</footer>
</body>
</html>
"""

PAGE_TEXT = (
    "- Home\n\n- Team\n\nAbout us\n\nExample Co builds invented widgets for testing.\n\n"
    "- Founded in 2001\n\n- Offices in three invented cities\n\nContact page"
)


def test_a_page_is_read_with_its_receipt() -> None:
    reader, time, seen = make_reader({ABOUT: html(PAGE_HTML)})
    page = reader.read(ABOUT + "#team")
    assert isinstance(page, FetchedPage)
    assert page.url == ABOUT
    assert page.title == "About Example Co"
    assert page.text == PAGE_TEXT
    assert (page.truncated, page.http_status, page.content_type) == (False, 200, "text/html")
    assert page.sha256 == hashlib.sha256(PAGE_TEXT.encode("utf-8")).hexdigest()
    assert page.fetched_at == time.now()
    assert paths(seen) == [ROBOTS, ABOUT], "robots.txt first; the fragment is not sent"
    assert {request.headers["user-agent"] for request in seen} == {AGENT}
    assert seen[1].headers["accept"] == DOCUMENT_ACCEPT
    assert time.sleeps == [2.0], "the usual gap after the robots.txt request"
    assert reader.requests_sent == 2


def test_the_hash_is_sha256_of_the_stored_text_as_utf8() -> None:
    assert page_of(plain("Hello")).sha256 == (
        "185f8db32271fe25f561a6fc938b2e264306ec304eda518007d1764826381969"
    )


def test_a_reader_closes_its_client() -> None:
    reader, _, _ = make_reader({})
    with reader as same:
        assert same is reader
    assert reader._client._client.is_closed


def test_a_refused_address_is_answered_without_any_request() -> None:
    refused = ["http://www.example.com/about", "https://127.0.0.1/about", ""]
    reader, _, seen = make_reader({}, urls=refused)
    for url in refused:
        failure = reader.read(url)
        assert isinstance(failure, SourceFailure)
        assert (failure.outcome, failure.error_kind, failure.http_status) == (
            "failed",
            "url_refused",
            None,
        )
        assert failure.url == url
    assert seen == []


def test_a_refused_address_is_kept_in_a_form_that_can_be_stored() -> None:
    typed = "https://www.example.com/\x00" + "a" * (2 * MAX_SOURCE_URL_CHARS)
    reader, _, seen = make_reader({}, urls=[typed])
    failure = reader.read(typed)
    assert isinstance(failure, SourceFailure)
    assert failure.error_kind == "url_refused"
    assert failure.url.startswith("https://www.example.com/aaa")
    assert "\x00" not in failure.url
    assert len(failure.url) == MAX_SOURCE_URL_CHARS
    assert seen == []


def test_only_the_hosts_the_reader_was_given_are_requested() -> None:
    reader, _, seen = make_reader({TEAM: html("<p>Team</p>")}, urls=[ABOUT])
    failure = reader.read("https://elsewhere.example.net/about")
    assert isinstance(failure, SourceFailure)
    assert (failure.outcome, failure.error_kind) == ("failed", "url_refused")
    assert seen == []
    assert isinstance(reader.read(TEAM), FetchedPage), "another page on a given host is read"


# --- robots.txt --------------------------------------------------------------------


def test_robots_txt_is_read_once_per_host_before_its_first_page() -> None:
    reader, _, seen = make_reader(
        {
            ROBOTS: robots("User-agent: *\nAllow: /\n"),
            ABOUT: html("<p>About</p>"),
            TEAM: html("<p>Team</p>"),
            NEWS: html("<p>News</p>"),
        }
    )
    for url in (ABOUT, TEAM, NEWS, ABOUT):
        assert isinstance(reader.read(url), FetchedPage)
    assert paths(seen) == [ROBOTS, ABOUT, TEAM, NEWS_ROBOTS, NEWS, ABOUT]


def test_a_page_the_rules_disallow_is_not_requested() -> None:
    reader, _, seen = make_reader(
        {
            ROBOTS: robots("User-agent: *\nDisallow: /team\n"),
            ABOUT: html("<p>About</p>"),
            TEAM: html("<p>Team</p>"),
        }
    )
    failure = reader.read(TEAM)
    assert isinstance(failure, SourceFailure)
    assert (failure.outcome, failure.error_kind, failure.http_status) == ("blocked", "robots", None)
    assert isinstance(reader.read(ABOUT), FetchedPage)
    assert paths(seen) == [ROBOTS, ABOUT]


def test_the_rules_for_the_readers_own_product_token_apply() -> None:
    text = "User-agent: page-reader\nDisallow: /team\n\nUser-agent: *\nDisallow: /\n"
    reader, _, seen = make_reader({ROBOTS: robots(text), ABOUT: html("<p>About</p>")})
    assert isinstance(reader.read(ABOUT), FetchedPage)
    failure = reader.read(TEAM)
    assert isinstance(failure, SourceFailure)
    assert failure.error_kind == "robots"
    assert paths(seen) == [ROBOTS, ABOUT]


@pytest.mark.parametrize("rule", ["/*?", "/news?id="])
def test_the_rules_see_an_addresss_own_query(rule: str) -> None:
    kept_out, allowed = "https://www.example.com/news?id=7", "https://www.example.com/news"
    reader, _, seen = make_reader(
        {ROBOTS: robots(f"User-agent: *\nDisallow: {rule}\n"), allowed: html("<p>News</p>")},
        [kept_out, allowed],
    )
    failure = reader.read(kept_out)
    assert isinstance(failure, SourceFailure)
    assert (failure.outcome, failure.error_kind) == ("blocked", "robots")
    assert isinstance(reader.read(allowed), FetchedPage)
    assert paths(seen) == [ROBOTS, allowed]


@pytest.mark.parametrize(
    ("location", "target"),
    [
        ("https://example.com/robots.txt", "https://example.com/robots.txt"),
        ("/rules.txt", "https://www.example.com/rules.txt"),
        ("http://example.com/robots.txt", None),
        ("https://[broken", None),
        (None, None),
    ],
)
def test_a_redirected_robots_txt_says_where_it_points(
    location: str | None, target: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    headers = {} if location is None else {"location": location}
    reader, _, seen = make_reader({ROBOTS: httpx.Response(301, headers=headers)})
    # A site that moved to another name redirects everything, so no page is
    # asked for, and each address there tells the owner where the site went.
    for url in (ABOUT, TEAM):
        failure = reader.read(url)
        assert isinstance(failure, SourceFailure)
        assert (failure.error_kind, failure.redirect_to) == ("robots", target)
        assert "example.com" not in failure.detail + repr(failure) + caplog.text
    assert paths(seen) == [ROBOTS]


@pytest.mark.parametrize("status", [401, 403, 404, 410])
def test_a_robots_txt_the_host_does_not_have_restricts_nothing(status: int) -> None:
    reader, _, seen = make_reader({ROBOTS: httpx.Response(status), ABOUT: html("<p>About</p>")})
    assert isinstance(reader.read(ABOUT), FetchedPage)
    assert paths(seen) == [ROBOTS, ABOUT]


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(503),
        httpx.Response(500),
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
        httpx.Response(301, headers={"location": "https://www.example.com/rules.txt"}),
        httpx.Response(403, headers={"cf-mitigated": "challenge"}),
        httpx.Response(429, headers={"retry-after": "3600"}),
    ],
)
def test_a_robots_txt_that_cannot_be_read_blocks_its_host_for_the_readers_life(
    answer: Answer,
) -> None:
    reader, _, seen = make_reader(
        {
            ROBOTS: answer,
            ABOUT: html("<p>About</p>"),
            TEAM: html("<p>Team</p>"),
            NEWS: html("<p>News</p>"),
        }
    )
    first = reader.read(ABOUT)
    sent = len(seen)
    second = reader.read(TEAM)
    for failure in (first, second):
        assert isinstance(failure, SourceFailure)
        assert (failure.outcome, failure.error_kind, failure.http_status) == (
            "blocked",
            "robots",
            None,
        )
        assert "robots.txt could not be read" in failure.detail
        assert "board" not in failure.detail
    assert len(seen) == sent, "robots.txt is not asked for again"
    assert set(paths(seen)) == {ROBOTS}
    assert isinstance(reader.read(NEWS), FetchedPage), "another host is not affected"


def test_a_crawl_delay_over_a_minute_blocks_the_host() -> None:
    reader, _, seen = make_reader(
        {ROBOTS: robots("User-agent: *\nCrawl-delay: 61\n"), ABOUT: html("<p>About</p>")}
    )
    for url in (ABOUT, TEAM):
        failure = reader.read(url)
        assert isinstance(failure, SourceFailure)
        assert (failure.outcome, failure.error_kind) == ("blocked", "robots")
        assert "61 seconds" in failure.detail
    assert paths(seen) == [ROBOTS]


@pytest.mark.parametrize("delay", [10.0, 60.0])
def test_a_crawl_delay_of_up_to_a_minute_widens_the_gap_for_its_host(delay: float) -> None:
    reader, time, _ = make_reader(
        {
            ROBOTS: robots(f"User-agent: *\nCrawl-delay: {delay:g}\n"),
            ABOUT: html("<p>About</p>"),
            TEAM: html("<p>Team</p>"),
            NEWS: html("<p>News</p>"),
        }
    )
    assert isinstance(reader.read(ABOUT), FetchedPage)
    assert isinstance(reader.read(TEAM), FetchedPage)
    assert time.sleeps == [delay, delay]
    assert isinstance(reader.read(NEWS), FetchedPage)
    assert time.sleeps == [delay, delay, 2.0], "another host keeps the usual gap"


def test_the_request_cap_counts_robots_txt_and_stops_before_sending() -> None:
    reader, _, seen = make_reader(
        {ABOUT: html("<p>About</p>"), TEAM: html("<p>Team</p>"), NEWS: html("<p>News</p>")},
        max_requests=2,
    )
    assert isinstance(reader.read(ABOUT), FetchedPage)
    for url in (TEAM, NEWS):
        failure = reader.read(url)
        assert isinstance(failure, SourceFailure)
        assert (failure.outcome, failure.error_kind) == ("failed", "request_cap")
    assert reader.requests_sent == 2
    assert paths(seen) == [ROBOTS, ABOUT]


def test_the_default_request_cap_leaves_no_address_out() -> None:
    # Thirty hosts, each answering its robots.txt and its page at the last try.
    urls = [f"https://www{number}.example.com/about" for number in range(30)]
    slow = [httpx.Response(500), httpx.Response(500)]
    routes: dict[str, Answer | list[Answer]] = {}
    for url in urls:
        routes[url] = [*slow, html("<p>About</p>")]
        routes[url.replace("/about", "/robots.txt")] = [*slow, robots("")]
    reader, _, _ = make_reader(routes, urls)
    assert all(isinstance(reader.read(url), FetchedPage) for url in urls)
    assert reader.requests_sent == reader._client.limits.max_requests == 180


def test_the_readers_other_limits() -> None:
    reader, _, _ = make_reader({})
    assert reader._client.limits.max_response_bytes == MAX_PAGE_BYTES
    assert reader._client.limits.min_interval_s == 2.0


# --- HTML to text --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        (
            "<p>Caf&eacute; in Z&uuml;rich &amp; 東京 &mdash; naïve</p><p>Cafe\u0301</p>",
            "Café in Zürich & 東京 — naïve\n\nCaf\u00e9",
        ),
        (
            "\n\n   <div>\n\t\t<p>\n   One\t\ttwo&nbsp;&nbsp;three   \n\n\n four\n</p>"
            "\n\n\n\n<p>   </p>\n<div>\n\n\n<span>Five</span>\n<span>six</span></div></div>\n\n",
            "One two three four\n\nFive six",
        ),
        ("<pre>line one\n    line two</pre><p>after</p>", "line one\nline two\n\nafter"),
        ("<p>one<br>two</p><table><tr><td>a</td><td>b</td></tr></table>", "one\ntwo\n\na\n\nb"),
        ("<ol><li>First</li><li>Second</li></ol>", "- First\n\n- Second"),
        ("<html><head><title>T</title><p>Body text", "Body text"),
        ("<head><title>T</title>Loose text", "Loose text"),
        ("<head><meta charset=utf-8><link rel=x></head><body><p>B</p></body>", "B"),
        ("<svg></svg></svg></svg><p>after stray end tags</p>", "after stray end tags"),
        ("<p>\x00nul&#0; and &#xD800; gone</p>", "nul\ufffd and \ufffd gone"),
    ],
)
def test_html_becomes_text_as_a_reader_sees_it(markup: str, expected: str) -> None:
    assert page_to_text(markup)[1] == expected


@pytest.mark.parametrize(
    ("markup", "title"),
    [
        ("<title>  Invented \n\t Title </title><p>x</p>", "Invented Title"),
        ("<head><title>In &amp; Out</title></head><p>x</p>", "In & Out"),
        ("<p>x</p>", None),
        ("<title> </title><p>x</p>", None),
        ("<svg><title>Logo</title></svg><p>x</p>", None),
        ("<title>First</title><p>x</p><title>Second</title>", "First"),
    ],
)
def test_the_title_is_kept_apart_from_the_text(markup: str, title: str | None) -> None:
    assert page_to_text(markup) == (title, "x")


def test_a_long_title_is_cut() -> None:
    title, _ = page_to_text("<title>" + "word " * 100 + "</title><p>x</p>")
    assert title is not None
    assert len(title) <= MAX_TITLE_CHARS
    assert title.startswith("word word") and not title.endswith(" ")


@pytest.mark.parametrize(
    "markup",
    [
        "<p>unclosed <b>bold <i>italic",
        "</p></div></li>stray end tags",
        "<<<>>> <p <a href='x' <b>",
        "<![CDATA[x]]><!DOCTYPE><?php echo 1 ?><!--unclosed comment",
        "<script>never closed",
        "<title>never closed",
        "&#0;&#xD800;&#x110000;&bogus; text",
        "<table><tr><td>a<td>b</table>",
        "<p>" * 10_000,
        "",
    ],
)
def test_malformed_html_does_not_raise(markup: str) -> None:
    title, text = page_to_text(markup)
    assert title is None or isinstance(title, str)
    assert isinstance(text, str)
    result = read_one(html(markup))
    assert isinstance(result, FetchedPage) or result.error_kind == "empty"


def test_a_parser_failure_keeps_the_text_read_so_far(monkeypatch: pytest.MonkeyPatch) -> None:
    original = sources._PageExtractor.handle_starttag

    def failing(
        self: sources._PageExtractor, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag == "b":
            raise AssertionError("an invented parser failure")
        original(self, tag, attrs)

    monkeypatch.setattr(sources._PageExtractor, "handle_starttag", failing)
    assert page_to_text("<p>Kept</p><b>lost") == (None, "Kept")


def test_xhtml_is_read_as_html() -> None:
    markup = "<html><head><title>X</title></head><body><p>Hello</p></body></html>"
    page = page_of(
        httpx.Response(
            200, headers={"content-type": "application/xhtml+xml"}, content=markup.encode()
        )
    )
    assert (page.title, page.text, page.content_type) == ("X", "Hello", "application/xhtml+xml")


def test_plain_text_is_cleaned_and_has_no_title() -> None:
    page = page_of(plain("  First line  \r\n\r\n\r\n\r\nSecond\x00 line\t\t end "))
    assert (page.title, page.text, page.content_type) == (
        None,
        "First line\n\nSecond line end",
        "text/plain",
    )


@pytest.mark.parametrize(
    ("content_type", "body", "text"),
    [
        ("text/plain; charset=ISO-8859-1", b"Caf\xe9 cr\xe8me", "Café crème"),
        (
            "text/html; charset=windows-1252",
            b"<p>\x93Quoted\x94 \x80 5</p>",
            "\u201cQuoted\u201d € 5",
        ),
        ("text/html; charset=utf-16", "<p>Grüße</p>".encode("utf-16"), "Grüße"),
        ("text/html", "<p>Grüße</p>".encode(), "Grüße"),
        ("text/plain; charset=x-invented", "Grüße".encode(), "Grüße"),
        ("text/plain; charset=rot13", b"Uryyb", "Uryyb"),
        ("text/plain; charset=base64", b"SGVsbG8=", "SGVsbG8="),
        ("text/plain; charset=idna", b"plain", "plain"),
        ("text/plain; charset=utf-8", b"bad \xff byte", "bad \ufffd byte"),
        ("text/plain", b"\xef\xbb\xbfWith a mark", "With a mark"),
    ],
)
def test_a_page_is_decoded_with_its_charset_or_as_utf8(
    content_type: str, body: bytes, text: str
) -> None:
    page = page_of(httpx.Response(200, headers={"content-type": content_type}, content=body))
    assert page.text == text


# --- Pages that are not read -----------------------------------------------------------


@pytest.mark.parametrize(
    ("content_type", "named"),
    [
        ("application/pdf", "application/pdf"),
        ("image/png", "image/png"),
        ("application/json; charset=utf-8", "application/json"),
        (None, "no stated type"),
    ],
)
def test_a_page_of_another_type_is_not_kept(content_type: str | None, named: str) -> None:
    headers = {"content-type": content_type} if content_type else {}
    failure = failure_of(httpx.Response(200, headers=headers, content=b"%invented bytes"))
    assert (failure.outcome, failure.error_kind, failure.http_status) == (
        "failed",
        "unsupported_type",
        200,
    )
    assert named in failure.detail


@pytest.mark.parametrize(
    ("answer", "outcome", "kind", "status"),
    [
        (httpx.Response(401), "blocked", "blocked", 401),
        (httpx.Response(403, html="<p>Sign in to continue</p>"), "blocked", "blocked", 403),
        (
            httpx.Response(200, headers={"cf-mitigated": "challenge"}, html="<p>Checking</p>"),
            "blocked",
            "blocked",
            200,
        ),
        (httpx.Response(403, headers={"cf-mitigated": "challenge"}), "blocked", "blocked", 403),
        (httpx.Response(404, html="<p>Not here</p>"), "failed", "not_found", 404),
        (httpx.Response(410), "failed", "not_found", 410),
        (httpx.Response(400), "failed", "http_error", 400),
        (httpx.Response(501), "failed", "http_error", 501),
        (httpx.Response(204), "failed", "http_error", 204),
        (httpx.Response(304), "failed", "http_error", 304),
        (httpx.Response(503), "failed", "http_error", 503),
        (httpx.Response(429), "failed", "rate_limited", 429),
        (httpx.ConnectError("refused"), "failed", "network", None),
        (httpx.ReadTimeout("slow"), "failed", "timeout", None),
    ],
)
def test_an_answer_that_is_not_a_page_is_reported(
    answer: Answer, outcome: str, kind: str, status: int | None
) -> None:
    failure = failure_of(answer)
    assert (failure.outcome, failure.error_kind, failure.http_status) == (outcome, kind, status)
    assert failure.error_kind in SOURCE_ERROR_KINDS
    assert failure.redirect_to is None


def test_a_server_error_is_retried_before_it_is_reported() -> None:
    reader, _, seen = make_reader({ABOUT: [httpx.Response(503), html("<p>Back</p>")]})
    page = reader.read(ABOUT)
    assert isinstance(page, FetchedPage)
    assert page.text == "Back"
    assert paths(seen) == [ROBOTS, ABOUT, ABOUT]


def test_a_long_wait_asked_for_leaves_the_host_alone() -> None:
    limited = httpx.Response(429, headers={"retry-after": "3600"})
    reader, _, seen = make_reader({ABOUT: limited, TEAM: html("<p>Team</p>")})
    first = reader.read(ABOUT)
    assert isinstance(first, SourceFailure)
    assert (first.error_kind, first.http_status) == ("rate_limited", 429)
    assert "not asked again" in first.detail and "board" not in first.detail
    second = reader.read(TEAM)
    assert isinstance(second, SourceFailure)
    assert (second.outcome, second.error_kind) == ("failed", "host_paused")
    assert paths(seen) == [ROBOTS, ABOUT]


def test_a_detail_is_never_longer_than_a_stored_detail() -> None:
    # A Retry-After of 300 digits is a finite wait, written out in the detail.
    limited = httpx.Response(429, headers={"retry-after": "1" * 300})
    failure = failure_of(limited)
    assert failure.error_kind == "rate_limited"
    assert len(failure.detail) == MAX_DETAIL_CHARS


@pytest.mark.parametrize(
    ("location", "target"),
    [
        ("https://www.example.com/about-us", "https://www.example.com/about-us"),
        ("/about-us", "https://www.example.com/about-us"),
        ("company/about", "https://www.example.com/company/about"),
        ("https://careers.example.net/jobs#top", "https://careers.example.net/jobs"),
        ("//careers.example.net/jobs", "https://careers.example.net/jobs"),
        ("http://www.example.com/about", None),
        ("https://127.0.0.1/about", None),
        ("https://intranet.local/about", None),
        ("https://someone@www.example.com/", None),
        ("javascript:alert(1)", None),
        ("https://[::1", None),
        (None, None),
    ],
)
def test_a_redirect_is_reported_with_its_target_only_if_that_could_be_read(
    location: str | None, target: str | None
) -> None:
    headers = {"location": location} if location else {}
    reader, _, seen = make_reader({ABOUT: httpx.Response(302, headers=headers)})
    failure = reader.read(ABOUT)
    assert isinstance(failure, SourceFailure)
    assert (failure.outcome, failure.error_kind, failure.http_status, failure.redirect_to) == (
        "failed",
        "redirect",
        302,
        target,
    )
    assert paths(seen) == [ROBOTS, ABOUT], "the redirect is not followed"


@pytest.mark.parametrize(
    "answer",
    [
        html(
            "<html><head><title>Only a title</title><script>render()</script></head>"
            "<body><div id='root'></div></body></html>"
        ),
        html("<p> &nbsp; </p>"),
        html(""),
        plain("  \r\n\t "),
    ],
)
def test_a_page_without_text_is_empty(answer: httpx.Response) -> None:
    failure = failure_of(answer)
    assert (failure.outcome, failure.error_kind, failure.http_status) == ("failed", "empty", 200)


def test_a_page_over_the_size_cap_is_not_kept() -> None:
    declared = httpx.Response(
        200,
        headers={"content-type": "text/html", "content-length": str(MAX_PAGE_BYTES + 1)},
        content=b"<p>small</p>",
    )
    failure = failure_of(declared)
    assert (failure.outcome, failure.error_kind, failure.http_status) == (
        "failed",
        "too_large",
        200,
    )

    def chunks() -> Iterator[bytes]:
        for _ in range(6):
            yield b"<p>" + b"x" * (1024 * 1024) + b"</p>"

    streamed = httpx.Response(200, headers={"content-type": "text/html"}, content=chunks())
    assert failure_of(streamed).error_kind == "too_large"


def test_a_long_page_is_cut_and_its_hash_is_of_the_cut_text() -> None:
    page = page_of(plain("a" * (MAX_SOURCE_CHARS + 10)))
    assert page.truncated is True
    assert page.text == "a" * MAX_SOURCE_CHARS
    assert page.sha256 == hashlib.sha256(page.text.encode("utf-8")).hexdigest()

    page = page_of(plain("é" * MAX_SOURCE_CHARS))
    assert page.truncated is False
    assert page.sha256 == hashlib.sha256(("é" * MAX_SOURCE_CHARS).encode("utf-8")).hexdigest()


# --- What is sent and what is said ------------------------------------------------------


def test_only_get_is_ever_sent() -> None:
    reader, _, seen = make_reader(
        {ABOUT: html("<p>About</p>"), TEAM: httpx.Response(302, headers={"location": "/x"})}
    )
    for url in (ABOUT, TEAM, NEWS):
        reader.read(url)
    assert len(seen) == 5
    assert {request.method for request in seen} == {"GET"}
    for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD"):
        with pytest.raises(PolicyError):
            reader._client._client.request(method, ABOUT)
    assert len(seen) == 5


def test_no_detail_log_or_repr_holds_an_address_or_page_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    unreadable = "https://private.example.net/plans"
    routes: dict[str, Answer | list[Answer]] = {
        "https://private.example.net/robots.txt": httpx.Response(503),
        ROBOTS: robots("User-agent: *\nDisallow: /hidden\n"),
        ABOUT: html("<title>Invented title words</title><p>Invented page words</p>"),
        "https://www.example.com/gone": httpx.Response(404),
        "https://www.example.com/moved": httpx.Response(
            302, headers={"location": "https://www.example.net/new-home"}
        ),
        "https://www.example.com/login": httpx.Response(401),
        "https://www.example.com/file": httpx.Response(
            200, headers={"content-type": "application/pdf"}, content=b"%invented"
        ),
        "https://www.example.com/broken": httpx.ConnectError(
            "could not reach https://www.example.com/broken"
        ),
        "https://www.example.com/blank": html("<p></p>"),
    }
    urls = [
        unreadable,
        ABOUT,
        "https://www.example.com/hidden",
        "https://www.example.com/gone",
        "https://www.example.com/moved",
        "https://www.example.com/login",
        "https://www.example.com/file",
        "https://www.example.com/broken",
        "https://www.example.com/blank",
        "http://www.example.com/refused",
        "https://elsewhere.example.org/not-given",
    ]
    reader, _, _ = make_reader(routes, urls=urls)
    results = [reader.read(url) for url in urls]
    kinds = {result.error_kind for result in results if isinstance(result, SourceFailure)}
    assert kinds == {
        "robots",
        "not_found",
        "redirect",
        "blocked",
        "unsupported_type",
        "network",
        "empty",
        "url_refused",
    }
    for result in results:
        shown = repr(result)
        assert "example" not in shown
        assert "Invented" not in shown
        if isinstance(result, SourceFailure):
            assert "example" not in result.detail
    own = [record.getMessage() for record in caplog.records if record.name.startswith("job_ledger")]
    assert own, "the unreadable robots.txt is logged"
    assert not any("example" in message for message in own)
