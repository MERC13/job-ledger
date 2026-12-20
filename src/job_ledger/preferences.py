"""Reading the preferences: what counts as in scope for matching (SPEC.md 2.2).

The file is private, so error messages name a key, never a value.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from job_ledger.config import ConfigError
from job_ledger.profile import read_text_file

PREFERENCES_FP_PREFIX = "f1"

# Employment types that are student roles (A49), after lower-casing and
# turning "_" and spaces into "-".
STUDENT_EMPLOYMENT_TYPES = frozenset(
    {"intern", "interns", "internship", "internships", "co-op", "co-ops", "coop", "coops",
     "apprentice", "apprentices", "apprenticeship", "apprenticeships"}
)  # fmt: skip

# Every key the file may hold, and its kind of value.
_SCHEMA: dict[str, dict[str, str]] = {
    "search": {"employment_types": "strings", "seasons": "strings"},
    # title_words is optional: when set, the title rule (A14) needs one of them.
    "roles": {"families": "strings", "title_words": "strings"},
    "education": {"degree_level": "text", "degree": "text", "expected_graduation": "text"},
    "locations": {
        "country": "text",
        "preferred": "strings",
        "areas": "areas",
        "anywhere_in_country_ok": "yes/no",
        "remote_ok": "yes/no",
        "hybrid_ok": "yes/no",
    },
    "work_authorization": {
        "statement": "text",
        "authorized_to_work_in_us": "yes/no",
        "requires_sponsorship_now_or_in_future": "yes/no",
        "us_citizen": "yes/no",
    },
}
_REQUIRED = (("search", "employment_types"), ("roles", "families"), ("locations", "country"))
# Left out of what the model reads: the title words belong to the rules, and
# the statement repeats the yes-or-no facts next to it.
_NOT_FOR_THE_MODEL = (("roles", "title_words"), ("work_authorization", "statement"))
_TOML_POSITION = re.compile(r"\(at line \d+, column \d+\)|\(at end of document\)")


@dataclass(frozen=True)
class Preferences:
    """The parsed preferences, with the values the rules use pulled out."""

    employment_types: tuple[str, ...]
    seasons: tuple[str, ...]
    families: tuple[str, ...]
    title_words: tuple[str, ...]
    country: str
    preferred: tuple[str, ...]
    areas: Mapping[str, tuple[str, ...]]
    data: Mapping[str, Any] = field(repr=False)

    @property
    def student_only(self) -> bool:
        """Whether every employment type asked for is a student role (A49)."""
        kinds = {re.sub(r"[\s_]+", "-", kind.strip().lower()) for kind in self.employment_types}
        return bool(kinds) and kinds <= STUDENT_EMPLOYMENT_TYPES


def read_preferences(path: str | Path) -> Preferences:
    return parse_preferences(read_text_file(path, "preferences"))


def parse_preferences(text: str) -> Preferences:
    """Validate the text of a preferences file."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        position = _TOML_POSITION.search(str(error))
        where = f" {position.group(0)}" if position else ""
        raise ConfigError(f"the preferences are not valid TOML{where}") from None
    for table, values in data.items():
        if table not in _SCHEMA:
            raise ConfigError(f"the preferences have a key this program does not know: {table}")
        if not isinstance(values, dict):
            raise ConfigError(f"the preferences' {table} must be a table")
        for key, value in values.items():
            kind = _SCHEMA[table].get(key)
            if kind is None:
                raise ConfigError(
                    f"the preferences have a key this program does not know: {table}.{key}"
                )
            _check(value, kind, f"{table}.{key}")
    for table, key in _REQUIRED:
        if key not in data.get(table, {}):
            raise ConfigError(f"the preferences need {table}.{key}")
    for table, key in (("search", "employment_types"), ("roles", "families")):
        if not data[table][key]:
            raise ConfigError(f"the preferences' {table}.{key} is empty")
    search, roles, locations = data["search"], data["roles"], data["locations"]
    return Preferences(
        employment_types=tuple(search["employment_types"]),
        seasons=tuple(search.get("seasons", ())),
        families=tuple(roles["families"]),
        title_words=tuple(roles.get("title_words", ())),
        country=locations["country"].strip(),
        preferred=tuple(locations.get("preferred", ())),
        areas={name: tuple(places) for name, places in locations.get("areas", {}).items()},
        data=data,
    )


def _check(value: object, kind: str, key: str) -> None:
    if kind == "text":
        ok = isinstance(value, str) and bool(value.strip())
    elif kind == "yes/no":
        ok = isinstance(value, bool)
    elif kind == "strings":
        ok = isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)
    else:  # areas: a table of place-name lists
        ok = isinstance(value, dict) and all(
            isinstance(places, list) and all(isinstance(p, str) and p.strip() for p in places)
            for places in value.values()
        )
    if not ok:
        expected = {
            "text": "text that is not empty",
            "yes/no": "true or false",
            "strings": "a list of texts that are not empty",
            "areas": "a table whose values are lists of place names",
        }[kind]
        raise ConfigError(f"the preferences' {key} must be {expected}")


def preferences_fingerprint(prefs: Preferences) -> str:
    """Fingerprint the parsed values, so comments and key order do not change it."""
    payload = json.dumps(
        prefs.data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"{PREFERENCES_FP_PREFIX}:{digest}"


def prompt_view(prefs: Preferences) -> str:
    """The preferences as the model reads them, in a fixed order."""
    view = {table: dict(values) for table, values in prefs.data.items()}
    for table, key in _NOT_FOR_THE_MODEL:
        view.get(table, {}).pop(key, None)
    view = {table: values for table, values in view.items() if values}
    return json.dumps(view, sort_keys=True, indent=2, ensure_ascii=False, default=str)
