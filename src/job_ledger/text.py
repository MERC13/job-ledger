"""Turning vendor text into clean plain text, and fingerprinting a posting's content."""

from __future__ import annotations

import codecs
import hashlib
import html
import json
import re
import unicodedata
from html.parser import HTMLParser
from pathlib import Path

from job_ledger.errors import ConfigError

# Bump when the fingerprint's inputs or cleaning rules change. Stored
# fingerprints carry the version, so a bump is not mistaken for an edit.
HASH_VERSION = 1

_BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt", "figure",
        "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "main", "ol", "p",
        "pre", "section", "table", "td", "th", "tr", "ul",
    }
)  # fmt: skip
_SKIPPED_TAGS = frozenset({"script", "style", "template"})
_RAW_TAG = re.compile(r"<[A-Za-z/!]")
_SPACES = re.compile(r"[ \t\f\v\u00a0\u200b]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_WHITESPACE = re.compile(r"\s+")
# Half of a character that needs two UTF-16 units. JSON can carry one alone
# ("\ud83d"), and it cannot be encoded, stored or fingerprinted.
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


class _TextExtractor(HTMLParser):
    """Collects the visible text of an HTML fragment, one block per line."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self._skipping += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag == "br" or tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self._skipping = max(0, self._skipping - 1)
        elif tag in _BLOCK_TAGS or tag == "li":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def _scrub(text: str) -> str:
    """Remove what no column or fingerprint can hold.

    NUL characters are removed: PostgreSQL text columns cannot hold them. A
    lone surrogate becomes U+FFFD, the replacement character.
    """
    text = _LONE_SURROGATE.sub("\ufffd", text.replace("\x00", ""))
    return unicodedata.normalize("NFC", text)


def clean_text(text: str) -> str:
    """Normalize line endings and spacing without changing the words."""
    text = _scrub(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [_SPACES.sub(" ", line).strip() for line in text.split("\n")]
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def html_to_text(markup: str) -> str:
    """Return the visible text of an HTML fragment."""
    parser = _TextExtractor()
    parser.feed(markup)
    parser.close()
    return clean_text("".join(parser.parts))


def escaped_html_to_text(content: str) -> str:
    """Return the text of HTML that may arrive entity-escaped.

    Greenhouse sends descriptions as escaped HTML (``&lt;p&gt;...``). Escaped
    markup holds no raw tag, so a raw tag means the content is plain HTML and
    must not be unescaped first: that would turn text such as ``&lt;b&gt;``,
    which is meant to be read, into a tag.
    """
    if not _RAW_TAG.search(content):
        content = html.unescape(content)
    return html_to_text(content)


def squash(text: str) -> str:
    """Collapse every run of whitespace to one space, for comparing content."""
    return _WHITESPACE.sub(" ", _scrub(text)).strip()


def content_hash(
    *,
    title: str,
    location: str | None,
    locations: tuple[str, ...],
    workplace_type: str | None,
    employment_type: str | None,
    description_text: str,
) -> str:
    """Fingerprint the parts of a posting whose change should trigger a new decision.

    Links, dates and department are left out on purpose: they change without
    the role changing. Whitespace differences do not change the fingerprint.
    """
    payload = json.dumps(
        [
            squash(title),
            squash(location or ""),
            [squash(item) for item in locations],
            workplace_type or "",
            squash(employment_type or ""),
            squash(description_text),
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"{HASH_VERSION}:{hashlib.sha256(payload.encode('utf-8')).hexdigest()}"


def meta_hash(*values: object) -> str:
    """Fingerprint the fields that may change without the role changing.

    A change here updates the stored row but is not an event and does not
    call for a new decision.
    """
    payload = json.dumps(
        [None if value is None else str(value) for value in values],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def hash_version(fingerprint: str) -> str:
    """Return the version prefix of a stored fingerprint."""
    return fingerprint.partition(":")[0]


def read_text_file(path: str | Path, what: str) -> str:
    """Return a UTF-8 text file's content, without a byte-order mark."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        raise ConfigError(f"the {what} file does not exist: {path}") from None
    except OSError:
        raise ConfigError(f"the {what} file could not be read: {path}") from None
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise ConfigError(f"the {what} file is saved as UTF-16: save it as UTF-8")
    try:
        return raw.removeprefix(codecs.BOM_UTF8).decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError(f"the {what} file is not UTF-8 text") from None
