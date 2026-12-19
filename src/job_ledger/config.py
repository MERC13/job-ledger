"""Reading the company list: a TOML file of ``[[board]]`` entries.

Error messages name an entry by its position, never by company or token,
because the real list is private and these messages reach logs.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from job_ledger.boards import REGIONS
from job_ledger.models import BoardConfig

KNOWN_KEYS = frozenset({"company", "ats", "token", "region", "enabled"})
MAX_TOKEN_LENGTH = 100
_TOKEN_PUNCTUATION = frozenset(" _.-")


class ConfigError(Exception):
    """The company list cannot be used as written."""


def load_boards(path: str | Path) -> list[BoardConfig]:
    """Return the enabled boards of a company list, in file order."""
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        raise ConfigError("the company list file does not exist") from None
    except OSError:
        raise ConfigError("the company list file could not be read") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise ConfigError("the company list is not valid TOML") from None
    return parse_boards(data)


def parse_boards(data: dict[str, Any]) -> list[BoardConfig]:
    """Validate parsed TOML and return its enabled boards."""
    unknown_tables = sorted(set(data) - {"board"})
    if unknown_tables:
        raise ConfigError(f"unknown top-level key: {unknown_tables[0]!r} (expected [[board]])")
    entries = data.get("board", [])
    if not isinstance(entries, list):
        raise ConfigError("boards must be written as [[board]] entries")
    boards: list[BoardConfig] = []
    seen: dict[tuple[str, str, str], int] = {}
    for index, entry in enumerate(entries, start=1):
        board, enabled = _parse_entry(entry, index)
        key = (board.ats, board.region, board.token_key)
        if key in seen:
            raise ConfigError(f"board entries {seen[key]} and {index} are the same board")
        seen[key] = index
        if enabled:
            boards.append(board)
    if not boards:
        raise ConfigError("the company list has no enabled board")
    return boards


def _parse_entry(entry: Any, index: int) -> tuple[BoardConfig, bool]:
    where = f"board entry {index}"
    if not isinstance(entry, dict):
        raise ConfigError(f"{where}: not a table")
    unknown = sorted(set(entry) - KNOWN_KEYS)
    if unknown:
        raise ConfigError(f"{where}: unknown key {unknown[0]!r}")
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
