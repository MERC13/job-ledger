"""Reading Claude's answers strictly: a complete, valid answer, or the cause it is not."""

from __future__ import annotations

import json
import re
from typing import Any

from job_ledger.claude.causes import MODEL_REFUSED, OUTPUT_CUT_OFF, OUTPUT_INVALID
from job_ledger.claude.messages import ModelReply

# Half of a character pair, which PostgreSQL cannot store.
LONE_SURROGATE = re.compile("[\ud800-\udfff]")
# A note shown beside an answer, such as why a claim holds only in part.
MAX_NOTE_CHARS = 300


def without_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("a key is repeated")
    return dict(pairs)


def answer_cause(reply: ModelReply) -> str | None:
    """Why an answer cannot be used, or None when it ended normally."""
    if reply.stop_reason == "max_tokens":
        return OUTPUT_CUT_OFF
    if reply.stop_reason == "refusal":
        return MODEL_REFUSED
    if reply.stop_reason != "end_turn" or reply.text is None:
        return OUTPUT_INVALID
    return None


def one_line(value: object, limit: int) -> str | None:
    """A non-empty line under ``limit`` characters that PostgreSQL can store, or None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if (
        not text
        or len(text) >= limit
        or text.splitlines() != [text]
        or "\x00" in text
        or LONE_SURROGATE.search(text)
    ):
        return None
    return text


def json_answer(text: str | None) -> object:
    try:
        return json.loads(text or "", object_pairs_hook=without_repeated_keys)
    except (ValueError, RecursionError):
        return None
