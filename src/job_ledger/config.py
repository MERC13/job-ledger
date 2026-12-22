"""Reading the company list: a TOML file of ``[[board]]`` entries.

Error messages name an entry by its position, never by company, token or any
other text from the list, because the real list is private and these
messages reach logs.
"""

from __future__ import annotations

import codecs
import tomllib
from pathlib import Path
from typing import Any

from job_ledger.boards import REGIONS
from job_ledger.models import BoardConfig

KNOWN_KEYS = frozenset({"company", "ats", "token", "region", "enabled"})
MAX_TOKEN_LENGTH = 100
_TOKEN_PUNCTUATION = frozenset(" _.-")


class ConfigError(Exception):
    """The company list or a setting cannot be used as written."""


def load_boards(path: str | Path) -> list[BoardConfig]:
    """Return the enabled boards of a company list, in file order."""
    return parse_list_text(read_list_text(path))


def read_list_text(path: str | Path) -> str:
    """Return the text of a company list file, without a byte-order mark."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except FileNotFoundError:
        raise ConfigError("the company list file does not exist") from None
    except OSError:
        raise ConfigError("the company list file could not be read") from None
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise ConfigError("the company list is saved as UTF-16: save it as UTF-8")
    # Windows editors and PowerShell often start a UTF-8 file with a byte-order mark.
    raw = raw.removeprefix(codecs.BOM_UTF8)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError("the company list is not UTF-8 text") from None


def parse_list_text(text: str) -> list[BoardConfig]:
    """Validate the text of a company list and return its enabled boards."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise ConfigError("the company list is not valid TOML") from None
    return parse_boards(data)


def listed_keys(text: str) -> frozenset[tuple[str, str, str]]:
    """The keys of every board a valid company list names, those not enabled included."""
    return frozenset(board.key for board, _ in _parse_entries(tomllib.loads(text)))


def parse_boards(data: dict[str, Any]) -> list[BoardConfig]:
    """Validate parsed TOML and return its enabled boards."""
    boards = [board for board, enabled in _parse_entries(data) if enabled]
    if not boards:
        raise ConfigError("the company list has no enabled board")
    return boards


def _parse_entries(data: dict[str, Any]) -> list[tuple[BoardConfig, bool]]:
    """Validate parsed TOML and return each board, with whether it is enabled."""
    if set(data) - {"board"}:
        raise ConfigError("the company list has a top-level key other than [[board]]")
    entries = data.get("board", [])
    if not isinstance(entries, list):
        raise ConfigError("boards must be written as [[board]] entries")
    boards: list[tuple[BoardConfig, bool]] = []
    seen: dict[tuple[str, str, str], int] = {}
    for index, entry in enumerate(entries, start=1):
        board, enabled = _parse_entry(entry, index)
        if board.key in seen:
            raise ConfigError(f"board entries {seen[board.key]} and {index} are the same board")
        seen[board.key] = index
        boards.append((board, enabled))
    return boards


def _parse_entry(entry: Any, index: int) -> tuple[BoardConfig, bool]:
    where = f"board entry {index}"
    if not isinstance(entry, dict):
        raise ConfigError(f"{where}: not a table")
    unknown = set(entry) - KNOWN_KEYS
    if unknown:
        allowed = ", ".join(sorted(KNOWN_KEYS))
        raise ConfigError(f"{where}: {len(unknown)} unknown key(s); the keys are {allowed}")
    company = _text(entry, "company", where)
    ats = _text(entry, "ats", where).lower()
    if not all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in ats):
        raise ConfigError(f"{where}: ats must be one word, such as greenhouse")
    token = _text(entry, "token", where)
    if (
        len(token) > MAX_TOKEN_LENGTH
        or not all(ch.isascii() and (ch.isalnum() or ch in _TOKEN_PUNCTUATION) for ch in token)
        or not any(ch.isalnum() for ch in token)
    ):
        raise ConfigError(
            f"{where}: the token may hold only letters, digits, spaces, '.', '_' and '-'"
        )
    region = entry.get("region", "global")
    if not isinstance(region, str):
        raise ConfigError(f"{where}: region must be text")
    region = region.lower()
    if region not in REGIONS.get(ats, {"global"}):
        choices = ", ".join(sorted(REGIONS.get(ats, {"global"})))
        raise ConfigError(f"{where}: region must be one of: {choices}")
    enabled = entry.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError(f"{where}: enabled must be true or false")
    return BoardConfig(company=company, ats=ats, token=token, region=region, index=index), enabled


def _text(entry: dict[str, Any], key: str, where: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ConfigError(f"{where}: {key} must be text with no space at either end")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ConfigError(f"{where}: {key} holds a control character")
    return value
