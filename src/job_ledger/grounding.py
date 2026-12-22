"""The code check of a drafted sentence against the profile lines it names (SPEC.md 2.5, A25).

Every number, date and amount of the sentence must be in those lines, in
digits or in words and with the same unit: 40% is not $40, and 3 interns are
not 3 years. So must every capitalized name, every word that holds a digit,
and the tools usually written small. What code cannot see, such as "12
people" on the strength of "12 tables" or a verb that says too much, is the
second pass's work.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from job_ledger.text import squash

# --- words -----------------------------------------------------------------------------

_MONTHS = (
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december",
)  # fmt: skip
_SEASONS = (
    ("winter",), ("winter",), ("spring",), ("spring",), ("spring",), ("summer",), ("summer",),
    ("summer",), ("fall", "autumn"), ("fall", "autumn"), ("fall", "autumn"), ("winter",),
)  # fmt: skip
_ONES = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9,
}  # fmt: skip
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}  # fmt: skip
_NUMBER_WORDS = {
    **_ONES, **_TENS, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}  # fmt: skip
_MAGNITUDES = {
    "dozen": 12, "hundred": 100, "thousand": 1_000, "million": 1_000_000,
    "billion": 1_000_000_000, "trillion": 1_000_000_000_000,
}  # fmt: skip
# Letters written onto a number: "10k", "2M". A small "m" could be metres.
_SCALES = {"k": 1_000, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000, "bn": 1_000_000_000}
_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
    "eighth": 8, "ninth": 9, "tenth": 10,
}  # fmt: skip
# "first" and "second" are also plain words: they are places only beside these.
_BEFORE_PLACE = frozenset({"placed", "finished", "ranked", "came", "won", "took", "earned"})
_AFTER_PLACE = frozenset({"place", "prize", "rank", "position"})
_UNITS = {
    name: unit
    for unit, names in {
        "year": "year years yr yrs", "month": "month months mo mos", "week": "week weeks wk wks",
        "day": "day days", "hour": "hour hours hr hrs h", "minute": "minute minutes min mins",
        "second": "second seconds sec secs s", "millisecond": "millisecond milliseconds ms",
        "%": "percent percentage pct", "x": "x fold times", "$": "dollar dollars usd",
        "\u20ac": "euro euros eur",
    }.items()
    for name in names.split()
}  # fmt: skip
# Words that are an amount by themselves.
_AMOUNTS = {
    **dict.fromkeys(("half", "halves", "halved", "halving"), (50, "%")),
    "quarter": (25, "%"),
    **dict.fromkeys(("twice", "double", "doubles", "doubled", "doubling"), (2, "x")),
    **dict.fromkeys(("triple", "triples", "tripled", "tripling"), (3, "x")),
    **dict.fromkeys(("quadruple", "quadruples", "quadrupled", "quadrupling"), (4, "x")),
    "decade": (10, "year"),
}
# Amounts with no value to compare: the word itself must be in the lines.
_VAGUE = frozenset(
    {
        "dozens", "hundreds", "thousands", "millions", "billions", "trillions", "decades",
        "percent", "percentage", "thirds", "quarters", "fifths", "tenths",
    }
)  # fmt: skip
# Dates that a small letter does not hide. "may" and "march" are also plain
# words, so they count only with a capital.
_DATE_WORDS = frozenset({"spring", "summer", "fall", "autumn", "winter"}) | (
    frozenset(_MONTHS) - {"may", "march"}
)
# Tools and firms often written in small letters, which no capital gives away.
_SMALL_NAMES = frozenset(
    {
        "airflow", "amazon", "anthropic", "ansible", "aws", "azure", "bash", "bigquery", "caffe",
        "cassandra", "celery", "chatgpt", "cmake", "css", "cuda", "cypress", "dagster", "dask",
        "databricks", "datadog", "dbt", "django", "docker", "dplyr", "duckdb", "dynamodb",
        "elasticsearch", "excel", "express", "fastapi", "figma", "firebase", "flask", "fortran",
        "gcp", "git", "github", "gitlab", "golang", "google", "grafana", "graphql", "grpc",
        "hadoop", "haskell", "heroku", "html", "huggingface", "java", "javascript", "jax",
        "jenkins", "jest", "jira", "js", "jupyter", "kafka", "keras", "kotlin", "kubernetes",
        "langchain", "langgraph", "latex", "linux", "llama", "looker", "matlab", "matplotlib",
        "microsoft", "mongodb", "mysql", "netflix", "nextjs", "nginx", "nltk", "node", "nodejs",
        "numpy", "nvidia", "openai", "opencv", "pandas", "perl", "photoshop", "php", "playwright",
        "plotly", "polars", "postgres", "postgresql", "powerbi", "prometheus", "pydantic",
        "pyspark", "pytest", "python", "pytorch", "rabbitmq", "react", "redis", "redshift", "ruby",
        "rust", "salesforce", "scala", "scikit-learn", "scipy", "seaborn", "selenium", "sklearn",
        "snowflake", "solidity", "spacy", "spark", "sql", "sqlalchemy", "sqlite", "stata",
        "streamlit", "supabase", "svelte", "swift", "tableau", "tailwind", "tensorflow",
        "terraform", "transformers", "typescript", "unix", "vercel", "vim", "vue", "webpack",
        "xgboost",
    }
)  # fmt: skip
# Tools that are also verbs, with the words that show the verb.
_VERB_BEFORE = {
    "excel": frozenset({"at"}),
    "react": frozenset({"to", "quickly", "fast"}),
    "express": frozenset({"my", "an", "a", "the", "interest", "ideas"}),
    "spark": frozenset({"a", "an", "interest", "ideas"}),
}
_DEGREES = frozenset({"bachelors", "masters", "doctorate", "phd", "mba", "valedictorian"})
_ABBREVIATED = {
    **dict.fromkeys(("BA", "BS", "BSc", "AB"), ("bachelor", "bachelors")),
    **dict.fromkeys(("MA", "MS", "MSc", "MEng"), ("master", "masters")),
    "PhD": ("doctorate",),
}
_SAME = (
    ("postgres", "postgresql"),
    ("javascript", "js"),
    ("typescript", "ts"),
    ("kubernetes", "k8s"),
    ("scikit-learn", "sklearn"),
    ("go", "golang"),
    ("node", "node.js", "nodejs"),
    ("react", "react.js", "reactjs"),
    ("next.js", "nextjs"),
    ("vue", "vue.js"),
)
# "Python-based": only the named part must be in the lines.
_PLAIN_PARTS = frozenset(
    {
        "based", "driven", "powered", "related", "style", "level", "focused", "backed", "hosted",
        "person", "part", "fold",
    }
)  # fmt: skip
# Words that may begin a sentence with a capital without being in its lines.
STARTERS = frozenset(
    {
        "a", "across", "additionally", "after", "all", "along", "also", "although", "among", "an",
        "and", "as", "at", "because", "before", "besides", "beyond", "both", "but", "by",
        "currently", "during", "each", "earlier", "finally", "first", "for", "from", "here", "i",
        "in", "it", "its", "later", "most", "my", "next", "on", "one", "other", "our", "outside",
        "over", "recently", "separately", "since", "so", "some", "that", "the", "their", "then",
        "there", "these", "they", "this", "those", "through", "throughout", "to", "together",
        "under", "using", "we", "when", "where", "which", "while", "with", "within", "working",
    }
)  # fmt: skip
_PRONOUN = frozenset({"i", "i'm", "i've", "i'd", "i'll"})

# --- reading a text --------------------------------------------------------------------

_TOKEN = re.compile(
    r"""(?x)
    (?P<date>(?:19|20)\d\d-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?(?!\d))
    # An amount, with its currency before it and letters written onto it: "$1.2M", "300ms", "2nd".
    | (?:(?P<money>[$\u20ac\u00a3\u00a5\u20b9])\s?)?(?P<number>\d+(?:[.,]\d+)*)(?P<tail>[^\W\d_][^\W_]*)?
    # A word with what may join its parts: "Node.js", "scikit-learn", "CI/CD", "C++", "C#".
    | (?P<word>[^\W\d_][^\W_]*(?:[.&/'_-][^\W_]+)*(?:\+\+|\#)?)
    """
)
_JOINS = re.compile(r"[./&_-]")
_YEAR = re.compile(r"(?:19|20)\d\d")
_DASHES = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2013\u2212", "-") | {"\u2019": "'"})
_SENTENCE_END = re.compile(r"[.!?:]\s")

# A value and its unit. The value is text for a version such as 3.11.2.
Amount = tuple[Decimal | str, str]


@dataclass(frozen=True)
class _Piece:
    """A number, or one part of a word, with the whole word it is part of."""

    text: str
    whole: str
    start: int
    end: int
    # What stands between this piece and the next one.
    after: str = ""
    amount: Amount | None = None
    # A digit part inside a name, such as the 4 of "GPT-4".
    inside_name: bool = False

    @property
    def lower(self) -> str:
        return self.text.casefold()


@dataclass
class _Reading:
    """What a text says in amounts, dates and words."""

    pieces: list[_Piece]
    # Each amount with the pieces it covers and how the text writes it.
    amounts: list[tuple[Amount, range, str]] = field(default_factory=list)
    dates: list[str] = field(default_factory=list)


def _plain(text: str) -> str:
    return squash(unicodedata.normalize("NFKC", text).translate(_DASHES))


def _pieces(text: str) -> tuple[list[_Piece], list[str]]:
    found: list[_Piece] = []
    dates = []
    for match in _TOKEN.finditer(text):
        whole = match.group(0)
        start = match.start()
        if match.group("date"):
            dates.append(whole)
            continue
        if match.group("number"):
            found.append(_number_piece(match))
            continue
        whole = whole.removesuffix("'s") or whole
        place = start
        for part in _JOINS.split(whole):
            digits = part.isdecimal()
            year = digits and place > start and _YEAR.fullmatch(part)
            found.append(
                _Piece(
                    part,
                    whole.casefold(),
                    place,
                    place + len(part),
                    amount=(Decimal(part), "") if year else None,
                    inside_name=digits and not year,
                )
            )
            place += len(part) + 1
    ends = [*(piece.start for piece in found[1:]), len(text)][: len(found)]
    return [
        _Piece(**{**vars(piece), "after": text[piece.end : stop]})
        for piece, stop in zip(found, ends, strict=True)
    ], dates


def _number_piece(match: re.Match[str]) -> _Piece:
    written, tail = match.group("number").replace(",", ""), match.group("tail")
    unit = match.group("money") or ""
    value: Decimal | str = written
    amount: Amount | None = None
    if written.count(".") > 1:
        # A version, such as 3.11.2, is only itself.
        amount = (written, unit) if tail is None else None
    else:
        value = Decimal(written).normalize()
        if tail is None:
            amount = (value, unit)
        elif tail in _SCALES:
            amount = ((value * _SCALES[tail]).normalize(), unit)
        elif tail in ("st", "nd", "rd", "th"):
            amount = (value, "place")
        elif not unit and tail in ("x", "s", "ms", "h", "hr", "hrs", "min", "mins", "yr", "yrs"):
            amount = (value, _UNITS[tail])
    whole = match.group(0)
    return _Piece(whole, whole.casefold(), *match.span(), amount=amount)


def _read(text: str) -> _Reading:
    pieces, dates = _pieces(text)
    reading = _Reading(pieces, dates=dates)
    place = 0
    while place < len(pieces):
        found = _amount_at(pieces, place)
        if found is None:
            place += 1
            continue
        amount, stop = found
        last = pieces[stop - 1]
        written = text[pieces[place].start : last.end]
        if amount[1] == "%" and last.after.lstrip().startswith("%"):
            written += "%"
        reading.amounts.append((amount, range(place, stop), written))
        place = stop
    return reading


def _amount_at(pieces: Sequence[_Piece], place: int) -> tuple[Amount, int] | None:
    """The amount that begins at a piece, and the piece after its end."""
    piece = pieces[place]
    before = pieces[place - 1] if place and pieces[place - 1].after in (" ", "-") else None
    stop = place + 1

    def following() -> _Piece | None:
        near = stop < len(pieces) and pieces[stop - 1].after in (" ", "-")
        return pieces[stop] if near else None

    after = following()
    value: Decimal | str
    if piece.amount is not None:
        value, unit = piece.amount
    elif piece.inside_name:
        return None
    elif piece.lower in _AMOUNTS:
        size, unit = _AMOUNTS[piece.lower]
        return (Decimal(size), unit), stop
    elif piece.lower in _ORDINALS:
        size = _ORDINALS[piece.lower]
        is_place = (before is not None and before.lower in _BEFORE_PLACE) or (
            after is not None and after.lower in _AFTER_PLACE
        )
        return ((Decimal(size), "place"), stop) if size > 2 or is_place else None
    elif piece.lower.endswith("fold") and piece.lower[:-4] in {**_NUMBER_WORDS, **_MAGNITUDES}:
        size = {**_NUMBER_WORDS, **_MAGNITUDES}[piece.lower[:-4]]
        return (Decimal(size), "x"), stop
    elif piece.lower in _MAGNITUDES:
        value, unit = Decimal(_MAGNITUDES[piece.lower]), ""
    elif piece.lower in _NUMBER_WORDS:
        if piece.lower == "one" and (after is None or after.lower not in {**_MAGNITUDES, **_UNITS}):
            # "one of my projects" counts nothing.
            return None
        value, unit = Decimal(_NUMBER_WORDS[piece.lower]), ""
        if piece.lower in _TENS and after is not None and after.lower in _ONES:
            value += _ONES[after.lower]
            stop += 1
    else:
        return None
    if isinstance(value, str) or unit == "place":
        return _day_or_place((value, unit), before, following()), stop
    while (after := following()) is not None and after.lower in _MAGNITUDES:
        value *= _MAGNITUDES[after.lower]
        stop += 1
    value = value.normalize()
    if unit:
        return (value, unit), stop
    if pieces[stop - 1].after.lstrip().startswith("%"):
        return (value, "%"), stop
    after = following()
    if after is not None and after.lower in _UNITS and not after.text.isupper():
        return (value, _UNITS[after.lower]), stop + 1
    if before is not None and before.lower in _SMALL_NAMES and piece.amount is not None:
        # "Python 3" is a version and counts nothing.
        return (value, f"version of {before.lower}"), stop
    return _day_or_place((value, ""), before, after), stop


def _day_or_place(amount: Amount, before: _Piece | None, after: _Piece | None) -> Amount:
    """The 14 of "May 14" or "14th May" is a day, not a count."""
    value = amount[0]
    is_day = isinstance(value, Decimal) and value <= 31 and value == value.to_integral_value()
    months = [near for near in (before, after) if near is not None and _is_month(near)]
    return (value, "day of the month") if is_day and months else amount


def _is_month(piece: _Piece) -> bool:
    names = {name for month in _MONTHS for name in (month, month[:3])} | {"sept"}
    return piece.text[:1].isupper() and piece.lower in names


# --- the check -------------------------------------------------------------------------


@dataclass(frozen=True)
class Missing:
    """What a sentence holds that its lines do not."""

    amounts: tuple[str, ...] = ()
    names: tuple[str, ...] = ()


def missing_from(sentence: str, facts: Sequence[str]) -> Missing:
    """The amounts and dates, and the names and tools, that the lines do not hold."""
    # Lines are read one by one, so that no amount joins the end of one to the next.
    readings = [_read(_plain(fact)) for fact in facts]
    known = _known_words(readings)
    held = _held_amounts(readings)
    dates = {date for reading in readings for date in reading.dates}
    dates |= {date[:7] for date in dates}
    text = _plain(sentence)
    reading = _read(text)
    amounts = [date for date in reading.dates if date not in dates]
    covered: set[int] = set()
    for amount, places, written in reading.amounts:
        covered.update(places)
        if amount not in held:
            amounts.append(written)
    names = []
    for place, piece in enumerate(reading.pieces):
        if place in covered or piece.whole in known:
            continue
        lower = piece.lower
        if lower in _VAGUE or lower in _DATE_WORDS:
            if lower not in known and not (
                lower.startswith("percent") and any("%" in _plain(fact) for fact in facts)
            ):
                amounts.append(piece.text)
            continue
        if _is_new_name(reading.pieces, place, known):
            names.append(_whole_word(text, reading.pieces, place))
    return Missing(tuple(dict.fromkeys(amounts)), tuple(dict.fromkeys(names)))


def _is_new_name(pieces: Sequence[_Piece], place: int, known: set[str]) -> bool:
    piece = pieces[place]
    if piece.inside_name:
        return True
    if piece.lower in _PRONOUN or piece.lower in known or piece.lower in _PLAIN_PARTS:
        return False
    begins = place == 0 or _SENTENCE_END.search(pieces[place - 1].after) is not None
    if begins and piece.whole in STARTERS:
        return False
    if any(ch.isupper() for ch in piece.text) or any(ch.isdigit() for ch in piece.text):
        return True
    if piece.start < pieces[0].start + len(pieces[0].whole):
        # The first word's capital says nothing, so it is always looked up.
        return True
    if piece.lower in _DEGREES or (
        piece.lower in ("bachelor", "master") and piece.after.startswith("'s")
    ):
        return True
    verbs = _VERB_BEFORE.get(piece.lower, frozenset())
    if place + 1 < len(pieces) and pieces[place + 1].lower in verbs:
        return False
    return piece.lower in _SMALL_NAMES or piece.whole in _SMALL_NAMES


def _whole_word(text: str, pieces: Sequence[_Piece], place: int) -> str:
    """The word a piece is part of, as the sentence writes it."""
    first = place
    while (
        first
        and pieces[first - 1].whole == pieces[place].whole
        and (pieces[first].start == pieces[first - 1].end + 1)
    ):
        first -= 1
    start = pieces[first].start
    return text[start : start + len(pieces[place].whole)]


def _held_amounts(readings: Sequence[_Reading]) -> set[Amount]:
    held = {amount for reading in readings for amount, _, _ in reading.amounts}
    for reading in readings:
        for piece in reading.pieces:
            if piece.lower in _ORDINALS:
                held.add((Decimal(_ORDINALS[piece.lower]), "place"))
        for date in reading.dates:
            held.add((Decimal(date[:4]), ""))
            if len(date) > 7:
                held.add((Decimal(date[8:]), "day of the month"))
    return held


def _known_words(readings: Sequence[_Reading]) -> set[str]:
    """Every word of the lines, whole and by its parts, its months and other names for it."""
    known: set[str] = set()
    for reading in readings:
        for piece in reading.pieces:
            if piece.amount is None or not piece.text.isdecimal():
                known.add(piece.whole)
            if not piece.inside_name and piece.lower:
                known.add(piece.lower)
            known.update(_ABBREVIATED.get(piece.text, ()))
        for date in reading.dates:
            month = int(date[5:7]) - 1
            known.update((_MONTHS[month], *_SEASONS[month]))
    for names in _SAME:
        if any(name in known and _is_whole(name, readings) for name in names):
            known.update(names)
    for month in _MONTHS:
        short = {month[:3], "sept"} if month == "september" else {month[:3]}
        if known & {month, *short}:
            known |= {month, *short}
    return known


def _is_whole(name: str, readings: Sequence[_Reading]) -> bool:
    return any(piece.whole == name for reading in readings for piece in reading.pieces)
