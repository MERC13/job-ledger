"""Words, numbers and times as every part of the report writes them."""

from __future__ import annotations

from datetime import datetime

NOT_COMPUTED = "not computed"


def iso_time(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


# Causes and stop kinds as they read mid-sentence.
_CAUSE_LABELS = {
    "no_api_credit": "no API credit",
    "api_unavailable": "API unavailable",
    "unavailable": "API unavailable",
    "request_rejected": "request rejected by the API",
    "reserve_exceeded": "a call cost more than its reserve",
}


def cause_words(name: str) -> str:
    return _CAUSE_LABELS.get(name, name.replace("_", " "))


def label_words(name: str, labels: dict[str, str]) -> str:
    return labels.get(name, name.replace("_", " ").capitalize())


def shown_count(value: int | None) -> str:
    return NOT_COMPUTED if value is None else str(value)


def table_cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def counts_words(counts: dict[str, int]) -> str:
    """The counts above zero in words, or "none"."""
    return (
        ", ".join(f"{cause_words(name)} {count}" for name, count in counts.items() if count)
        or "none"
    )


def percent_words(share: float) -> str:
    return f"{share * 100:.0f}%"


def moment_words(iso: str | None) -> str:
    return f"{datetime.fromisoformat(iso):%Y-%m-%d %H:%M} UTC" if iso else NOT_COMPUTED
