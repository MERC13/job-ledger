"""Reading the web pages a prep packet cites, and keeping their text.

For a posting the owner shortlisted, the pipeline reads pages the owner named,
such as a company's About page, and stores its own plain-text copy (SPEC.md,
section 2.4 and A23). This module reads those pages and turns them into text.

It sends GET requests only, through the polite client, and only to the hosts
of the addresses it was given. It reads each host's robots.txt before the
first page there and keeps to it. It never follows a redirect, never signs in
and never works around a refusal: a login wall is reported as blocked.

An address is the owner's choice of research, so no log line, error or detail
here holds an address or any page text.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import logging
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from job_ledger.errors import ConfigError
from job_ledger.models import ErrorKind, FetchError
from job_ledger.text import _scrub, _TextExtractor, clean_text, squash
from job_ledger.web.http import Document, Limits, PoliteClient
from job_ledger.web.robots import parse_robots, product_token

log = logging.getLogger(__name__)

# The owner's addresses that one packet reads (A92).
MAX_SOURCES = 5

MAX_SOURCE_URL_CHARS = 2_000
# Stored text longer than this is cut to this length, and marked truncated.
MAX_SOURCE_CHARS = 100_000
MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_TITLE_CHARS = 300
MAX_DETAIL_CHARS = 300

# As in discovery: a robots.txt that asks for a longer gap between requests
# than this cannot be honoured, so the host is left alone.
MAX_CRAWL_DELAY_S = 60.0

SOURCE_ERROR_KINDS = (
    "robots",
    "blocked",
    "not_found",
    "redirect",
    "http_error",
    "network",
    "timeout",
    "rate_limited",
    "too_large",
    "invalid_response",
    "request_cap",
    "host_paused",
    "unsupported_type",
    "empty",
    "url_refused",
)

HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
PLAIN_TYPE = "text/plain"

# Names that only mean something on a local or private network.
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".arpa")
# Spaces, line breaks, control characters and invisible format characters.
_UNSEEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp", "Zs"})
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# A last label that resolvers read as part of an IPv4 address: 127.1,
# 2130706433 and 0x7f.1 all name 127.0.0.1.
_NUMBER = re.compile(r"[0-9]+|0x[0-9a-f]*")


class SourceUrlError(ConfigError):
    """An address cannot be read as a prep source. The message never repeats it."""


def check_source_url(text: str) -> str:
    """Return the address to fetch, without its #fragment, or raise SourceUrlError.

    Only public https addresses with a DNS name are read. The host is
    lower-cased and a :443 port is dropped; the path and query stay as given.
    """
    if not text:
        raise SourceUrlError("the address is empty")
    if len(text) > MAX_SOURCE_URL_CHARS:
        raise SourceUrlError(f"the address is longer than {MAX_SOURCE_URL_CHARS} characters")
    if any(char.isspace() or unicodedata.category(char) in _UNSEEN_CATEGORIES for char in text):
        raise SourceUrlError("the address holds a space or a control character")
    try:
        parts = urlsplit(text)
    except ValueError:
        raise SourceUrlError("the address cannot be read") from None
    if parts.scheme != "https":
        raise SourceUrlError("the address must start with https://")
    host = _check_host(parts.netloc)
    address = urlunsplit(("https", host, parts.path, parts.query, ""))
    # The client parses the address again: it must find the same host there.
    try:
        url = httpx.URL(address)
        # Decoding an xn-- name, as the client does, can fail.
        named = bool(url.host)
    except (httpx.InvalidURL, ValueError):
        raise SourceUrlError("the address cannot be read") from None
    if not named or url.raw_host != host.encode("ascii") or url.userinfo or url.port is not None:
        raise SourceUrlError("the address cannot be read")
    return address


def _check_host(netloc: str) -> str:
    """Return the lower-cased host of an address's authority, or raise SourceUrlError."""
    if "@" in netloc:
        raise SourceUrlError("the address holds a user name or password")
    if netloc.startswith("["):
        raise SourceUrlError("the host is an IP address; give the site's name")
    host, colon, port = netloc.partition(":")
    if colon and port and not (port.isascii() and port.isdigit() and int(port) == 443):
        raise SourceUrlError("only the default https port (443) is used")
    host = host.lower()
    if not host:
        raise SourceUrlError("the address has no host name")
    if not host.isascii():
        raise SourceUrlError("write an international host name in its xn-- form")
    bare = host.removesuffix(".")
    if _NUMBER.fullmatch(bare.rpartition(".")[2]) or _is_ip(bare):
        raise SourceUrlError("the host is an IP address; give the site's name")
    if bare == "localhost" or bare.endswith(_LOCAL_SUFFIXES):
        raise SourceUrlError("the host is a local network name")
    if "." not in bare:
        raise SourceUrlError("the host name needs a dot: give the site's full name")
    if len(host) > 253 or not all(_LABEL.fullmatch(label) for label in host.split(".")):
        raise SourceUrlError("the host name is not a valid DNS name")
    return host


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _client_host(address: str) -> str:
    """The host of a checked address as the polite client names it."""
    return httpx.URL(address).host.lower()


@dataclass(frozen=True)
class FetchedPage:
    """A page that was read, with the receipt of its stored copy.

    ``sha256`` is the hex SHA-256 of ``text`` as UTF-8: the stored text, cut
    to ``MAX_SOURCE_CHARS`` when ``truncated``.
    """

    url: str = field(repr=False)
    title: str | None = field(repr=False)
    text: str = field(repr=False)
    truncated: bool
    sha256: str
    fetched_at: datetime
    http_status: int
    content_type: str


@dataclass(frozen=True)
class SourceFailure:
    """A page that was not read, and why.

    ``outcome`` is "blocked" (by robots.txt, a login wall or a refusal) or
    "failed". ``detail`` is at most ``MAX_DETAIL_CHARS`` and never holds the
    address. ``url`` is the address as checked; a refused one is kept as given,
    less any NUL, and cut to ``MAX_SOURCE_URL_CHARS``, so that it can be
    stored. ``redirect_to`` is a redirect's target, kept only when it could
    itself be read as a source.
    """

    url: str = field(repr=False)
    outcome: str
    error_kind: str
    detail: str
    http_status: int | None
    fetched_at: datetime
    redirect_to: str | None = field(default=None, repr=False)


class PageReader:
    """Reads the pages a prep packet cites, politely, and returns their text.

    One reader serves one run. It requests only the hosts of the addresses it
    was given, and reads each host's robots.txt once, before the first page
    there. A robots.txt that cannot be read keeps the whole host from being
    read for the reader's life.
    """

    def __init__(
        self,
        urls: Iterable[str],
        *,
        user_agent: str,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_requests: int | None = None,
    ) -> None:
        urls = list(urls)
        if max_requests is None:
            # All that reading each address once can take: its host's
            # robots.txt and the page, each with every retry. A lower cap would
            # leave pages out of the last packets of a run for good.
            max_requests = 2 * Limits.max_attempts * len(urls)
        hosts: set[str] = set()
        for url in urls:
            # An address that is refused here is answered "url_refused" when read.
            with contextlib.suppress(SourceUrlError):
                hosts.add(_client_host(check_source_url(url)))
        self._hosts = frozenset(hosts)
        self._now = now
        self._token = product_token(user_agent)
        # Each host's robots.txt decision: None to read its pages, or why not
        # and, when it redirects, where to.
        self._robots: dict[str, tuple[str, str | None] | None] = {}
        self._client = PoliteClient(
            user_agent=user_agent,
            limits=Limits(max_requests=max_requests, max_response_bytes=MAX_PAGE_BYTES),
            allowed_hosts=self._hosts,
            transport=transport,
            clock=clock,
            sleep=sleep,
            now=now,
        )

    def __enter__(self) -> PageReader:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    @property
    def requests_sent(self) -> int:
        """Requests sent so far, robots.txt requests and retries included."""
        return self._client.requests_sent

    def read(self, url: str) -> FetchedPage | SourceFailure:
        """Read one page and return its text, or why it was not read."""
        try:
            address = check_source_url(url)
        except SourceUrlError as error:
            kept = _scrub(url)[:MAX_SOURCE_URL_CHARS]
            return self._failure(kept, "failed", "url_refused", str(error))
        host = _client_host(address)
        if host not in self._hosts:
            return self._failure(
                address, "failed", "url_refused", "the host is not one the reader was given"
            )
        if host not in self._robots:
            try:
                self._robots[host] = self._read_robots(host)
            except FetchError as error:
                # A cap is not the host's answer: robots.txt is asked for
                # again before the next page there.
                return self._from_error(address, error)
        refusal = self._robots[host]
        if refusal is not None:
            why, redirect_to = refusal
            return self._failure(address, "blocked", "robots", why, redirect_to=redirect_to)
        try:
            document = self._client.get_document(address)
        except FetchError as error:
            return self._from_error(address, error)
        return self._from_document(address, document)

    # --- internals ---------------------------------------------------------

    def _read_robots(self, host: str) -> tuple[str, str | None] | None:
        """Read a host's robots.txt; return why its pages are not read, or None.

        With the reason comes the address a redirected robots.txt points to:
        a site that has moved to another name redirects that file too.

        Raises ``FetchError`` only when a cap stopped the request.
        """
        try:
            robots = self._client.get_robots_txt(host)
        except FetchError as error:
            if error.kind in (ErrorKind.REQUEST_CAP, ErrorKind.HOST_PAUSED):
                raise
            log.warning("a host's robots.txt could not be read; its pages are not read")
            return (
                f"not requested: the host's robots.txt could not be read ({_plain(error.detail)})",
                _redirect_target(f"https://{host}/robots.txt", error.location),
            )
        if robots.text is None:
            # RFC 9309: a robots.txt the server does not have (HTTP 4xx) restricts nothing.
            return None
        policy = parse_robots(robots.text, self._token)
        delay = policy.crawl_delay
        if delay is not None and delay > MAX_CRAWL_DELAY_S:
            return (
                f"not requested: the host's robots.txt asks for {delay:g} seconds between "
                f"requests, more than the {MAX_CRAWL_DELAY_S:g} a reader waits",
                None,
            )
        if delay is not None:
            self._client.set_min_interval(host, delay)
        # The client checks every page against the rules before sending it.
        self._client.set_robots_policy(host, policy)
        return None

    def _from_document(self, address: str, document: Document) -> FetchedPage | SourceFailure:
        status = document.status
        if status in (401, 403):
            return self._failure(
                address,
                "blocked",
                "blocked",
                f"the server refused the request (HTTP {status})",
                status,
            )
        if status in (404, 410):
            return self._failure(
                address, "failed", "not_found", f"no page at this address (HTTP {status})", status
            )
        if 300 <= status < 400 and status != 304:
            return self._failure(
                address,
                "failed",
                "redirect",
                f"HTTP {status}: redirects are not followed",
                status,
                redirect_to=_redirect_target(address, document.location),
            )
        if status != 200:
            return self._failure(
                address, "failed", "http_error", f"unexpected HTTP status {status}", status
            )
        if document.content_type in HTML_TYPES:
            title, text = page_to_text(decode_body(document.body, document.charset))
        elif document.content_type == PLAIN_TYPE:
            title, text = None, clean_text(decode_body(document.body, document.charset))
        else:
            kind = document.content_type or "of no stated type"
            return self._failure(
                address,
                "failed",
                "unsupported_type",
                f"the page is {kind}, not HTML or plain text",
                status,
            )
        if not text:
            return self._failure(
                address, "failed", "empty", "the page has no text; it may need JavaScript", status
            )
        truncated = len(text) > MAX_SOURCE_CHARS
        if truncated:
            text = text[:MAX_SOURCE_CHARS]
        return FetchedPage(
            url=address,
            title=title,
            text=text,
            truncated=truncated,
            sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            fetched_at=self._now(),
            http_status=status,
            content_type=document.content_type,
        )

    def _from_error(self, address: str, error: FetchError) -> SourceFailure:
        blocked = error.kind in (ErrorKind.BLOCKED, ErrorKind.ROBOTS)
        # The client raises no other kind for a page; the fallback is for safety.
        kind = error.kind.value if error.kind.value in SOURCE_ERROR_KINDS else "invalid_response"
        return self._failure(
            address,
            "blocked" if blocked else "failed",
            kind,
            _plain(error.detail),
            error.http_status,
        )

    def _failure(
        self,
        url: str,
        outcome: str,
        error_kind: str,
        detail: str,
        http_status: int | None = None,
        *,
        redirect_to: str | None = None,
    ) -> SourceFailure:
        return SourceFailure(
            url=url,
            outcome=outcome,
            error_kind=error_kind,
            # A server can put a very long number in Retry-After.
            detail=detail[:MAX_DETAIL_CHARS],
            http_status=http_status,
            fetched_at=self._now(),
            redirect_to=redirect_to,
        )


def _plain(detail: str) -> str:
    """A client error's detail, worded for a page rather than a job board."""
    # The client leaves a host alone for the rest of its life when the server
    # asks for a wait longer than a run can give.
    return detail.replace(
        "so the board is left for the next run", "so the host is not asked again in this run"
    )


def _redirect_target(address: str, location: str | None) -> str | None:
    """Where a redirect points, if that could itself be read as a source; else None."""
    if not location:
        return None
    try:
        return check_source_url(urljoin(address, location))
    except (SourceUrlError, ValueError):
        return None


def decode_body(body: bytes, charset: str | None) -> str:
    """Decode a page with its stated charset if Python knows it, else as UTF-8.

    Bytes that cannot be decoded become U+FFFD, and a byte-order mark is dropped.
    """
    text: str | None = None
    if charset:
        # LookupError: an unknown name, or a codec that is not a text encoding.
        with contextlib.suppress(LookupError, ValueError):
            text = body.decode(charset, errors="replace")
    if text is None:
        text = body.decode("utf-8", errors="replace")
    return text.removeprefix("\ufeff")


# Elements whose content a reader never sees on the page.
_HIDDEN_TAGS = frozenset(
    {"iframe", "noembed", "noframes", "noscript", "script", "style", "svg", "template"}
)
# Elements that may stand in a page's head; any other ends it, as in a browser.
_HEAD_TAGS = frozenset({"base", "link", "meta", "noscript", "script", "style", "template", "title"})
# Whole-page blocks that posting fragments rarely hold, so text.py does not list them.
_PAGE_BLOCK_TAGS = frozenset(
    {
        "caption", "center", "details", "dialog", "fieldset", "figcaption", "form",
        "hgroup", "legend", "menu", "nav", "search", "summary", "tbody", "tfoot", "thead",
    }
)  # fmt: skip
# The spaces of HTML source, which a browser folds into one outside <pre>.
_HTML_SPACE = re.compile(r"[ \t\n\r\f]+")


class _PageExtractor(_TextExtractor):
    """Collects a whole page's title and visible text, one block per line.

    It extends the posting extractor in text.py: it also leaves out the head
    and what a reader never sees, keeps the first title apart, and folds the
    line breaks of the HTML source into spaces outside <pre>, as a browser does.
    """

    def __init__(self) -> None:
        super().__init__()
        self.title_parts: list[str] = []
        self._hidden: Counter[str] = Counter()
        self._in_head = False
        self._in_title = False
        self._title_seen = False
        self._pre = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HIDDEN_TAGS:
            self._hidden[tag] += 1
            return
        if self._hidden.total():
            return
        if tag == "head":
            self._in_head = True
            return
        if self._in_head and tag not in _HEAD_TAGS:
            self._in_head = False
        if tag == "title":
            self._in_title = True
            return
        if self._in_head:
            return
        if tag == "pre":
            self._pre += 1
        if tag in _PAGE_BLOCK_TAGS:
            self.parts.append("\n")
        else:
            super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag in _HIDDEN_TAGS:
            if self._hidden[tag]:
                self._hidden[tag] -= 1
            return
        if self._hidden.total():
            return
        if tag == "title":
            self._in_title = False
            self._title_seen = True
            return
        if tag == "head":
            self._in_head = False
            return
        if self._in_head:
            return
        if tag == "pre" and self._pre:
            self._pre -= 1
        if tag in _PAGE_BLOCK_TAGS:
            self.parts.append("\n")
        else:
            super().handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._hidden.total():
            return
        if self._in_title:
            if not self._title_seen:
                self.title_parts.append(data)
            return
        if self._in_head:
            if not data.strip(" \t\n\r\f"):
                return
            # Text ends the head, as in a browser.
            self._in_head = False
        self.parts.append(data if self._pre else _HTML_SPACE.sub(" ", data))


def page_to_text(markup: str) -> tuple[str | None, str]:
    """Return the title (None if it has none) and the visible text of an HTML page."""
    parser = _PageExtractor()
    # html.parser has raised on some malformed declarations in the past; the
    # text read up to that point is kept.
    with contextlib.suppress(AssertionError, ValueError):
        parser.feed(markup)
        parser.close()
    title = squash("".join(parser.title_parts))[:MAX_TITLE_CHARS].rstrip()
    return title or None, clean_text("".join(parser.parts))
