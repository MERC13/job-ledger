"""The profile text that matching reads, built from the resume in RenderCV's format.

The resume (``profile/resume.yaml``, SPEC.md A11) holds contact details; the
profile text must not (A10). ``build_profile`` keeps only the resume's
sections. It leaves out links, email addresses, phone numbers and the names in
"(w/ ...)" notes, and counts what it left out. It cannot find a person's name
in an ordinary sentence, so the owner reads the result before uploading it.

The profile text and the preferences reach GitHub Actions as repository
secrets, each encoded as one line of base64. GitHub hides every line of a
secret wherever it appears in a log, so a short line such as a lone ``]``
would hide those characters throughout the run's log; one encoded line
cannot. Error messages name a section, a position or a key, never resume text.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import hashlib
import re
import shlex
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from job_ledger.config import ConfigError
from job_ledger.text import squash

PROFILE_FP_PREFIX = "p1"

HEADER = "# Profile for matching\n\nThe candidate's resume, without contact details or links."

# The fields every dated RenderCV entry may have.
_SHARED = frozenset({"date", "start_date", "end_date", "location", "summary", "highlights"})
# RenderCV tells entry types apart by their keys. For each type: the keys that
# mark it, the keys it may also have, and the keys left out of the profile.
_ENTRY_TYPES: tuple[tuple[str, frozenset[str], frozenset[str], frozenset[str]], ...] = (
    ("education", frozenset({"institution", "area"}), _SHARED | {"degree"}, frozenset({"url"})),
    ("experience", frozenset({"company", "position"}), _SHARED, frozenset({"url"})),
    (
        "publication",
        frozenset({"title", "authors"}),
        frozenset({"journal", "summary", "date"}),
        frozenset({"doi", "url"}),
    ),
    ("one_line", frozenset({"label", "details"}), frozenset(), frozenset()),
    ("bullet", frozenset({"bullet"}), frozenset(), frozenset()),
    ("numbered", frozenset({"number"}), frozenset(), frozenset()),
    ("reversed_numbered", frozenset({"reversed_number"}), frozenset(), frozenset()),
    ("normal", frozenset({"name"}), _SHARED, frozenset({"url"})),
)

_MARKDOWN_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s)>\]]+")
# Technology names shaped like an address with a path: "ASP.NET/Core".
_NOT_A_LINK = r"(?!(?:asp|vb|ado)\.net\b|socket\.io\b)"
# An address without "https://": a profile host, or a domain with a path. A
# domain alone ("Scale.ai") is more often a company name and is kept, and
# "Node.js/Express" is kept because "js" is not in the list.
_BARE_LINK = re.compile(
    r"(?i)(?<![\w@./-])(?:"
    r"(?:github|gitlab|linkedin|bitbucket|twitter|x|huggingface|kaggle|medium)\.(?:com|co)"
    r"(?:/[^\s)>\]]*)?"
    r"|"
    + _NOT_A_LINK
    + r"(?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|me|app|ai|co|edu|gov|xyz|tech|page|site|info)"
    r"/[^\s)>\]]*)"
)
# The last label is letters only, so a package and its version joined by
# "@" ("react", "@", "18.2.0") is not an address.
_EMAIL = re.compile(r"[\w.+'%-]+@(?:[\w-]+\.)+[A-Za-z]{2,}(?![\w-])")
# North American numbers with separators, and numbers written with a leading
# "+" and 9 to 15 digits. A bare run of digits is left alone: it is more often
# a count.
_PHONE = re.compile(
    r"(?<![\w+])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]?\d{4}(?!\w)"
    r"|(?<!\w)\+\d{1,3}[\s.-]?(?:\(\d{1,4}\)[\s.-]?)?\d(?:[\s.-]?\d){4,13}(?!\w)"
)
# "(w/ Ana and Bo)" anywhere, and "(with Ana and Bo)" in an entry's heading,
# because in a sentence "(with ...)" is more often not about people. A note
# can name tools ("(w/ FastAPI)"), but names are never kept: in a heading the
# note becomes TEAM_NOTE, elsewhere it is removed, and both are counted.
_WITH_SLASH = re.compile(r"\(\s*w/\s(?:[^()]|\([^()]*\))*\)", re.IGNORECASE)
_WITH_WORD = re.compile(r"\(\s*with\s(?:[^()]|\([^()]*\))*\)", re.IGNORECASE)
# The fields that name an entry, where a note about people means a team.
_HEADING_KEYS = frozenset({"name", "position", "company", "institution", "title", "label"})
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<![\w*])\*(?!\s)([^*]+?)(?<!\s)\*(?![\w*])")
_EMPTY_BRACKETS = re.compile(r"\(\s*\)|\[\s*\]")
_BLANK_RUNS = re.compile(r"\n{3,}")
TEAM_NOTE = "(team project)"


# What part of a resume entry a line of the profile text shows.
ENTRY, SUMMARY, HIGHLIGHT = "entry", "summary", "highlight"


@dataclass(frozen=True)
class ResumeLine:
    """Where a line of the profile text comes from in the resume."""

    section: int
    entry: int
    part: str
    # The highlight's place in its entry, for a highlight.
    highlight: int | None = None


@dataclass(frozen=True)
class ProfileBuild:
    """The profile text, and how many of each kind of detail were left out.

    ``left_out`` counts kinds of detail; a key ``header:NAME`` is a field at
    the top of the resume (name, email, phone and the like). ``lines`` says
    where each line under a section's heading comes from, in the text's order
    and without its blank lines: the numbers that a tailored resume's
    selection uses (``application.profile_facts``).
    """

    text: str
    left_out: Counter[str]
    lines: tuple[ResumeLine, ...] = ()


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


def load_resume(path: str | Path) -> dict[str, Any]:
    """Read a RenderCV resume file. Only plain YAML values are accepted."""
    try:
        import yaml
    except ImportError:  # pragma: no cover - the install command brings it
        raise ConfigError("PyYAML is not installed: run the install command in README.md") from None
    text = read_text_file(path, "resume")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark is not None else ""
        raise ConfigError(f"the resume is not valid YAML{where}") from None
    except ValueError:
        # PyYAML raises this for a date that does not exist, such as 2024-13-01.
        raise ConfigError("the resume has a date that is not a real date") from None
    if not isinstance(data, dict) or not isinstance(data.get("cv"), dict):
        raise ConfigError("the resume has no 'cv' table (RenderCV's format)")
    return data


def build_profile(resume: Mapping[str, Any]) -> ProfileBuild:
    """Build the profile text from a resume's sections.

    Everything in ``cv`` other than ``sections`` (name, email, phone, links,
    location, photo, headline) is left out.
    """
    cv = resume.get("cv")
    if not isinstance(cv, Mapping):
        raise ConfigError("the resume has no 'cv' table (RenderCV's format)")
    left_out: Counter[str] = Counter()
    for key in cv:
        if key != "sections":
            left_out[f"header:{key}"] += 1
    sections = cv.get("sections")
    if not isinstance(sections, Mapping) or not sections:
        raise ConfigError("the resume has no sections under cv.sections")
    clean = _Cleaner(left_out)
    parts = [HEADER]
    places: list[ResumeLine] = []
    for section_number, (title, entries) in enumerate(sections.items(), start=1):
        where = f"section {section_number}"
        if not isinstance(entries, list) or not entries:
            raise ConfigError(f"the resume's {where} is not a list of entries")
        lines = [f"## {clean(title, where)}", ""]
        for entry_number, entry in enumerate(entries, start=1):
            shown = _entry_lines(entry, f"{where}, entry {entry_number}", clean)
            lines.extend(shown)
            places.extend(_places(section_number - 1, entry_number - 1, entry, shown))
        parts.append("\n".join(lines))
    text = _BLANK_RUNS.sub("\n\n", "\n\n".join(parts))
    return ProfileBuild(text=normalize_text(text), left_out=left_out, lines=tuple(places))


def _places(section: int, number: int, entry: object, shown: list[str]) -> list[ResumeLine]:
    """Where each line that ``_entry_lines`` gave for an entry comes from."""
    highlights = (entry.get("highlights") or []) if isinstance(entry, Mapping) else []
    count = sum(1 for line in shown if line)
    first = count - len(highlights) if count > 1 else count
    return [
        ResumeLine(section, number, HIGHLIGHT, place - first)
        if place >= first
        else ResumeLine(section, number, SUMMARY if place else ENTRY)
        for place in range(count)
    ]


class _Cleaner:
    """Turn one resume value into a line of plain text, counting what it drops."""

    def __init__(self, left_out: Counter[str]) -> None:
        self.left_out = left_out

    def __call__(self, value: object, where: str, *, is_heading: bool = False) -> str:
        text = squash(_as_text(value, where))
        text = self._drop(_MARKDOWN_LINK, text, "link", lambda m: m.group(1))
        text = self._drop(_URL, text, "link")
        text = self._drop(_EMAIL, text, "email address")
        text = self._drop(_BARE_LINK, text, "link")
        text = self._drop(_PHONE, text, "phone number", _phone_or_number)
        if is_heading:
            for pattern in (_WITH_SLASH, _WITH_WORD):
                text = self._drop(pattern, text, "collaborator note", lambda m: TEAM_NOTE)
        else:
            text = self._drop(_WITH_SLASH, text, "collaborator note")
        text = _BOLD.sub(r"\1", text).replace("**", "")
        text = _ITALIC.sub(r"\1", text)
        return squash(_EMPTY_BRACKETS.sub("", text))

    def _drop(
        self,
        pattern: re.Pattern[str],
        text: str,
        kind: str,
        replace: Callable[[re.Match[str]], str] = lambda m: "",
    ) -> str:
        count = 0

        def counted(match: re.Match[str]) -> str:
            nonlocal count
            result = replace(match)
            count += result != match.group(0)
            return result

        text = pattern.sub(counted, text)
        if count:
            self.left_out[kind] += count
        return text


def _phone_or_number(match: re.Match[str]) -> str:
    """Remove a phone number; keep a "+" number too short to be one ("+15000000 users")."""
    found = match.group(0)
    if found.startswith("+") and not 9 <= sum(ch.isdigit() for ch in found) <= 15:
        return found
    return ""


def _as_text(value: object, where: str) -> str:
    if isinstance(value, bool) or value is None or isinstance(value, (list, dict)):
        raise ConfigError(f"the resume's {where} has a value that is not text")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def entry_kind(entry: object) -> str:
    """The RenderCV type of a resume entry that ``build_profile`` accepted."""
    return "text" if isinstance(entry, str) else _entry_type(entry, "entry")[0]  # type: ignore[arg-type]


def _entry_type(entry: Mapping[str, Any], where: str) -> tuple[str, frozenset[str]]:
    keys = set(entry)
    for name, marks, extra, dropped in _ENTRY_TYPES:
        if marks <= keys:
            unknown = sorted(keys - marks - extra - dropped)
            if unknown:
                raise ConfigError(
                    f"the resume's {where} has a key this tool does not know: {unknown[0]}"
                )
            return name, dropped
    raise ConfigError(f"the resume's {where} is not an entry type this tool knows")


def _entry_lines(entry: object, where: str, clean: _Cleaner) -> list[str]:
    if isinstance(entry, str):
        return [clean(entry, where), ""]
    if not isinstance(entry, Mapping):
        raise ConfigError(f"the resume's {where} is not text or a table")
    kind, dropped = _entry_type(entry, where)
    for key in dropped:
        if key in entry:
            clean.left_out[f"'{key}' field"] += 1  # never read, so never cleaned

    def field(key: str) -> str:
        value = entry.get(key)
        return "" if value in (None, "") else clean(value, where, is_heading=key in _HEADING_KEYS)

    if kind == "one_line":
        return [f"- {field('label')}: {field('details')}"]
    if kind in ("bullet", "numbered", "reversed_numbered"):
        key = {"bullet": "bullet", "numbered": "number"}.get(kind, "reversed_number")
        return [f"- {field(key)}"]
    if kind == "education":
        head = ", ".join(
            part
            for part in (f"{field('degree')} {field('area')}".strip(), field("institution"))
            if part
        )
    elif kind == "experience":
        head = f"{field('position')}, {field('company')}"
    elif kind == "publication":
        head = ", ".join(part for part in (field("title"), field("journal")) if part)
        if "authors" in entry:
            clean.left_out["author list"] += 1
    else:
        head = field("name")
    location = field("location")
    if location:
        head += f" ({location})"
    when = _dates(entry, where, clean)
    if when:
        head += f", {when}"
    lines = [f"- {head}"]
    summary = field("summary")
    if summary:
        lines.append(f"  - {summary}")
    highlights = entry.get("highlights") or []
    if not isinstance(highlights, list):
        raise ConfigError(f"the resume's {where} has highlights that are not a list")
    lines.extend(f"  - {clean(item, where)}" for item in highlights)
    return lines


def _dates(entry: Mapping[str, Any], where: str, clean: _Cleaner) -> str:
    if entry.get("date") not in (None, ""):
        return clean(entry["date"], where)
    start, end = entry.get("start_date"), entry.get("end_date")
    if start in (None, ""):
        return "" if end in (None, "") else clean(end, where)
    end_text = "present" if end in (None, "", "present") else clean(end, where)
    return f"{clean(start, where)} to {end_text}"


def contact_details_in(text: str) -> list[str]:
    """Return the kinds of contact detail still in a text, without the details."""
    kinds = []
    if _MARKDOWN_LINK.search(text) or _URL.search(text) or _BARE_LINK.search(text):
        kinds.append("a link")
    if _EMAIL.search(text):
        kinds.append("an email address")
    if any(_phone_or_number(match) == "" for match in _PHONE.finditer(text)):
        kinds.append("a phone number")
    return kinds


def normalize_text(text: str) -> str:
    """Make equal texts equal byte for byte: one line-ending style, no trailing spaces."""
    text = unicodedata.normalize("NFC", text.removeprefix("\ufeff"))
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines) + "\n" if lines else ""


def profile_fingerprint(text: str) -> str:
    """Fingerprint the profile text that a decision used (A10)."""
    digest = hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()
    return f"{PROFILE_FP_PREFIX}:{digest}"


def upload_command(path: str | Path, secret: str) -> str:
    """The Git Bash command that uploads a file as a one-line base64 secret."""
    return f"base64 -w0 {shlex.quote(Path(path).as_posix())} | gh secret set {secret}"


def decode_secret(value: str, *, name: str) -> str:
    """Decode a secret uploaded as one line of base64 into normalized text.

    The value is never part of an error message.
    """
    compact = value.strip()
    advice = f"upload it with: base64 -w0 FILE | gh secret set {name}"
    if not compact:
        raise ConfigError(f"{name} is empty")
    if any(ch.isspace() for ch in compact):
        raise ConfigError(f"{name} is not one line of base64; {advice}")
    try:
        raw = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError):
        raise ConfigError(f"{name} is not valid base64; {advice}") from None
    try:
        text = normalize_text(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise ConfigError(f"{name} does not decode to UTF-8 text") from None
    if not text:
        raise ConfigError(f"{name} decodes to empty text")
    return text
