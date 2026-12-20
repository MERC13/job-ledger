"""Free rules that log a no-match before any model call (SPEC.md A14 and A49).

Every rule is conservative: a posting it is not sure about goes to the model.
The rules read only text that is part of a posting's content fingerprint, so
a decision never depends on a field whose change goes unnoticed. The word
lists are part of the matcher version through ``rules_hash``: changing one
decides every open posting again (A17).
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum

from job_ledger.preferences import Preferences
from job_ledger.text import squash

RULES_REVISION = 1


class RuleName(StrEnum):
    NOT_A_STUDENT_ROLE = "not_a_student_role"
    TITLE_OUTSIDE_ROLES = "title_outside_roles"
    OUTSIDE_COUNTRY = "outside_country"


@dataclass(frozen=True)
class PostingText:
    """The parts of a posting the rules and the model read."""

    title: str
    employment_type: str | None = None
    description: str | None = None
    location: str | None = None
    locations: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuleHit:
    rule: RuleName
    reason_category: str
    reason: str


_HYPHEN = "[-\u2010\u2011\u2013 ]"
# A49: words that make a title or an employment type a possible student role.
STUDENT_TITLE_WORDS: tuple[str, ...] = (
    r"interns?", r"internships?", rf"co{_HYPHEN}?ops?", r"apprentices?", r"apprenticeships?",
    r"students?", r"undergraduates?", r"undergrads?", r"universit(?:y|ies)", r"campus",
    r"summer", rf"new{_HYPHEN}grads?", rf"new{_HYPHEN}graduates?", r"graduates?",
    r"ph\.?\s?d\.?", r"residenc(?:y|ies)", r"fellows?", r"fellowships?",
)  # fmt: skip
# A49: words in a description that make a posting a possible student role.
# Singular only: a description that says "interns", "internships" or "co-ops"
# is most often a full-time role that mentors interns or mentions a program.
# Checked on the 21,310 open postings of 2026-12-19: these words let 427
# postings through on their description alone; with plurals it was 754.
STUDENT_DESCRIPTION_WORDS: tuple[str, ...] = (r"intern", r"internship", rf"co{_HYPHEN}?op")

# Countries, by the names postings write them with. Matched case-insensitively
# as whole words. Georgia, Jersey, Lebanon, Panama, Peru, Holland and Jordan
# are left out because they are also places in the United States.
COUNTRIES: dict[str, tuple[str, ...]] = {
    "United States": ("United States", "United States of America"),
    "Canada": ("Canada",), "Mexico": ("Mexico",),
    "United Kingdom": ("United Kingdom", "Great Britain", "Britain", "England", "Scotland",
                       "Wales", "Northern Ireland"),
    "Ireland": ("Ireland", "Republic of Ireland"), "Germany": ("Germany", "Deutschland"),
    "France": ("France",), "Netherlands": ("Netherlands", "The Netherlands"),
    "Belgium": ("Belgium",), "Luxembourg": ("Luxembourg",), "Switzerland": ("Switzerland",),
    "Austria": ("Austria",), "Spain": ("Spain",), "Portugal": ("Portugal",), "Italy": ("Italy",),
    "Sweden": ("Sweden",), "Norway": ("Norway",), "Denmark": ("Denmark",),
    "Finland": ("Finland",), "Iceland": ("Iceland",), "Poland": ("Poland",),
    "Czechia": ("Czechia", "Czech Republic"), "Slovakia": ("Slovakia",),
    "Hungary": ("Hungary",), "Romania": ("Romania",), "Bulgaria": ("Bulgaria",),
    "Greece": ("Greece",), "Croatia": ("Croatia",), "Serbia": ("Serbia",),
    "Slovenia": ("Slovenia",), "Estonia": ("Estonia",), "Latvia": ("Latvia",),
    "Lithuania": ("Lithuania",), "Ukraine": ("Ukraine",), "Turkey": ("Turkey", "Türkiye"),
    "Israel": ("Israel",), "United Arab Emirates": ("United Arab Emirates",),
    "Saudi Arabia": ("Saudi Arabia",), "Qatar": ("Qatar",), "Egypt": ("Egypt",),
    "Morocco": ("Morocco",), "Nigeria": ("Nigeria",), "Kenya": ("Kenya",),
    "South Africa": ("South Africa",), "India": ("India",), "Pakistan": ("Pakistan",),
    "Bangladesh": ("Bangladesh",), "Sri Lanka": ("Sri Lanka",), "China": ("China",),
    "Hong Kong": ("Hong Kong",), "Taiwan": ("Taiwan",), "Japan": ("Japan",),
    "South Korea": ("South Korea", "Korea", "Republic of Korea"), "Singapore": ("Singapore",),
    "Malaysia": ("Malaysia",), "Indonesia": ("Indonesia",), "Philippines": ("Philippines",),
    "Vietnam": ("Vietnam", "Viet Nam"), "Thailand": ("Thailand",),
    "Australia": ("Australia",), "New Zealand": ("New Zealand",), "Brazil": ("Brazil",),
    "Argentina": ("Argentina",), "Chile": ("Chile",), "Colombia": ("Colombia",),
    "Costa Rica": ("Costa Rica",), "Uruguay": ("Uruguay",),
}  # fmt: skip
# Abbreviations, matched case-sensitively so that "us" in a sentence is not one.
COUNTRY_CODES: dict[str, tuple[str, ...]] = {
    "United States": ("U.S.A.", "U.S.A", "U.S.", "U.S", "USA", "US"),
    "United Kingdom": ("U.K.", "U.K", "UK"),
    "United Arab Emirates": ("UAE",),
}
# Names that are a country only when "New " does not come before them.
_NOT_AFTER_NEW = frozenset({"Mexico", "England", "Wales"})
# A location that names a US state names the United States: "Mexico, NY"
# and "Georgia" are then never taken for another country.
US_STATES: tuple[str, ...] = (
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut",
    "Delaware", "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa",
    "Kansas", "Kentucky", "Louisiana", "Maine", "Maryland", "Massachusetts", "Michigan",
    "Minnesota", "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada", "New Hampshire",
    "New Jersey", "New Mexico", "New York", "North Carolina", "North Dakota", "Ohio",
    "Oklahoma", "Oregon", "Pennsylvania", "Rhode Island", "South Carolina", "South Dakota",
    "Tennessee", "Texas", "Utah", "Vermont", "Virginia", "Washington", "West Virginia",
    "Wisconsin", "Wyoming", "District of Columbia", "Puerto Rico",
)  # fmt: skip
US_STATE_CODES: tuple[str, ...] = (
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA",
    "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT",
    "VA", "WA", "WV", "WI", "WY", "DC", "PR",
)  # fmt: skip

_NOT_A_STUDENT_ROLE = RuleHit(
    RuleName.NOT_A_STUDENT_ROLE,
    "level",
    "Not a student role: the title, employment type and description name no "
    "internship, co-op or other student term.",
)
_TITLE_OUTSIDE_ROLES = RuleHit(
    RuleName.TITLE_OUTSIDE_ROLES, "role_type", "The title names none of the wanted kinds of role."
)
_OUTSIDE_COUNTRY = RuleHit(
    RuleName.OUTSIDE_COUNTRY, "location", "Every listed location is outside the wanted country."
)


def _words(fragments: tuple[str, ...] | list[str]) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)(?:" + "|".join(fragments) + r")(?!\w)", re.IGNORECASE)


def _phrase(text: str) -> str:
    return r"\s+".join(re.escape(word) for word in text.split())


_DESCRIPTION = _words(STUDENT_DESCRIPTION_WORDS)


@functools.lru_cache(maxsize=16)
def _title_pattern(seasons: tuple[str, ...]) -> re.Pattern[str]:
    """The A49 title words, plus each wanted term and its season word ("fall")."""
    extra = []
    for season in seasons:
        words = season.split()
        if words:
            extra.append(_phrase(season))
            if len(words[0]) >= 3:
                extra.append(re.escape(words[0]))
    return _words([*STUDENT_TITLE_WORDS, *extra])


@functools.lru_cache(maxsize=16)
def _title_words_pattern(words: tuple[str, ...]) -> re.Pattern[str]:
    return _words([_phrase(word) + "s?" for word in words if word.split()])


def _country_pattern(country: str) -> re.Pattern[str]:
    names = []
    for alias in COUNTRIES[country]:
        guard = r"(?<!new\s)" if alias in _NOT_AFTER_NEW else ""
        names.append(guard + _phrase(alias))
    pattern = r"(?i:(?<!\w)(?:" + "|".join(names) + r")(?!\w))"
    codes = COUNTRY_CODES.get(country)
    if codes:
        pattern += r"|(?<![\w.])(?:" + "|".join(re.escape(c) for c in codes) + r")(?![\w])"
    return re.compile(pattern)


_COUNTRY_PATTERNS = {country: _country_pattern(country) for country in COUNTRIES}
_US_STATE = re.compile(
    r"(?i:(?<!\w)(?:" + "|".join(_phrase(state) for state in US_STATES) + r")(?!\w))"
    r"|,\s*(?:" + "|".join(US_STATE_CODES) + r")(?![\w])"
)


@functools.lru_cache(maxsize=4)
def _other_countries(wanted: str) -> re.Pattern[str]:
    return re.compile(
        "|".join(
            f"(?:{pattern.pattern})"
            for country, pattern in _COUNTRY_PATTERNS.items()
            if country != wanted
        )
    )


def country_of(name: str) -> str | None:
    """Return the country table's name for a preferences country, if it has one."""
    name = squash(name)
    for country, pattern in _COUNTRY_PATTERNS.items():
        match = pattern.fullmatch(name) or pattern.fullmatch(name.upper())
        if match:
            return country
    return None


def _place_pattern(prefs: Preferences) -> re.Pattern[str] | None:
    places = [*prefs.areas, *(place for names in prefs.areas.values() for place in names)]
    places = [place for place in places if place.split()]
    return _words([_phrase(place) for place in places]) if places else None


def _location_texts(text: PostingText) -> list[str]:
    seen: list[str] = []
    for item in (text.location, *text.locations):
        value = squash(item or "")
        if value and value not in seen:
            seen.append(value)
    return seen


def student_role_words_found(text: PostingText, prefs: Preferences, *, title_only: bool) -> bool:
    """Whether the A49 filter lets a posting through."""
    title_words = _title_pattern(prefs.seasons)
    if title_words.search(squash(text.title)):
        return True
    if title_only:
        return False
    if text.employment_type and title_words.search(squash(text.employment_type)):
        return True
    return bool(text.description and _DESCRIPTION.search(squash(text.description)))


def outside_country(text: PostingText, prefs: Preferences) -> bool:
    """Whether every listed location names another country and none names the wanted one."""
    wanted = country_of(prefs.country)
    locations = _location_texts(text)
    if wanted is None or not locations:
        return False
    places = _place_pattern(prefs)
    others = _other_countries(wanted)
    for location in locations:
        if _COUNTRY_PATTERNS[wanted].search(location):
            return False
        if wanted == "United States" and _US_STATE.search(location):
            return False
        if places is not None and places.search(location):
            return False
        if not others.search(location):
            return False
    return True


def first_failing_rule(
    text: PostingText, prefs: Preferences, *, title_only: bool = False
) -> RuleHit | None:
    """Return the first rule that rejects a posting, in a fixed order, or None.

    ``title_only`` reads the title alone, as the miss-rate estimate does
    (SPEC.md 6.2); the location rule is then not used.
    """
    if prefs.student_only and not student_role_words_found(text, prefs, title_only=title_only):
        return _NOT_A_STUDENT_ROLE
    if prefs.title_words and not _title_words_pattern(prefs.title_words).search(squash(text.title)):
        return _TITLE_OUTSIDE_ROLES
    if not title_only and outside_country(text, prefs):
        return _OUTSIDE_COUNTRY
    return None


def in_preferred_area(text: PostingText, prefs: Preferences) -> bool:
    """Whether a location names a preferred area or a place inside one (A12's order)."""
    places = _place_pattern(prefs)
    return places is not None and any(places.search(loc) for loc in _location_texts(text))


def rule_status(prefs: Preferences) -> list[tuple[RuleName, str | None]]:
    """Each rule, with the reason it is off for these preferences (None when on)."""
    return [
        (
            RuleName.NOT_A_STUDENT_ROLE,
            None
            if prefs.student_only
            else "search.employment_types names a kind of role that is not a student role",
        ),
        (
            RuleName.TITLE_OUTSIDE_ROLES,
            None if prefs.title_words else "roles.title_words is not set",
        ),
        (
            RuleName.OUTSIDE_COUNTRY,
            None
            if country_of(prefs.country)
            else "locations.country is not in the rules' country table",
        ),
    ]


def rules_hash() -> str:
    """Fingerprint the rules themselves, independent of the preferences."""
    payload = json.dumps(
        {
            "revision": RULES_REVISION,
            "student_title_words": STUDENT_TITLE_WORDS,
            "student_description_words": STUDENT_DESCRIPTION_WORDS,
            "countries": COUNTRIES,
            "country_codes": COUNTRY_CODES,
            "not_after_new": sorted(_NOT_AFTER_NEW),
            "us_states": US_STATES,
            "us_state_codes": US_STATE_CODES,
            "hits": [
                [hit.rule, hit.reason_category, hit.reason]
                for hit in (_NOT_A_STUDENT_ROLE, _TITLE_OUTSIDE_ROLES, _OUTSIDE_COUNTRY)
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return "r1:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
