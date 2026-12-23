"""A stored prep packet as plain text, for the owner's own terminal (SPEC.md 2.4 and 6.4).

What it prints names the posting, its sources and the claims, and holds
suggestions drawn from the profile, so it never goes to a log or a report.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

import psycopg
from psycopg.rows import dict_row

from job_ledger.claude.pricing import usd
from job_ledger.owner.owner import Posting, name_of, when
from job_ledger.prep.packet import MAX_CLAIMS, VERDICTS
from job_ledger.prep.prep import DROP_REASONS, NO_CITATION, OVER_LIMIT, QUOTE_NOT_FOUND, PrepRequest
from job_ledger.storage.store import PgStore
from job_ledger.text import squash

_PACKETS = """
select packet_id, made_at, model, status, not_made_cause, calls, cost_usd, suggestions,
    suggestions_cause
from job_ledger.prep_packets
where posting_id = %s
order by packet_id desc
"""
_SOURCES = """
select position, kind, url, title, fetched_at, outcome, error_kind, error_detail, http_status,
    redirect_to, truncated
from job_ledger.sources
where packet_id = %s
order by position
"""
_CLAIMS = """
select text, quotes, verdict, verdict_note, status, drop_reason, not_checked_cause
from job_ledger.claims
where packet_id = %s
order by position
"""

CAUSES = {
    "no_sources": "no source could be read",
    "cap_reached": "it alone could cost more than PREP_RUN_CAP_USD allows for one run",
    "sources_too_long": "its sources are too long for the API",
    "model_refused": "the model refused",
    "output_cut_off": "the model's answer was cut off",
    "output_invalid": "the model's answer could not be read",
}
REASONS = {
    "no_citation": "no citation",
    "quote_not_found": "its quote is not in the stored copy",
    "not_supported": "the second pass found it not supported",
    "not_checkable": "the second pass could not tell",
    "not_checked": "the second pass gave no usable answer",
    "over_limit": f"over the limit of {MAX_CLAIMS} claims",
}


@dataclass(frozen=True)
class StoredPacket:
    """One packet as its rows hold it."""

    packet: Mapping[str, Any] = field(repr=False)
    sources: Sequence[Mapping[str, Any]] = field(repr=False)
    claims: Sequence[Mapping[str, Any]] = field(repr=False)


@dataclass(frozen=True)
class PacketState:
    """What is stored for a posting, and whether a packet is still to come."""

    # The latest packet that was made, or the latest of all if none was.
    shown: StoredPacket | None
    # A later one that was not made, as (when, cause).
    later_failure: tuple[datetime, str] | None
    shortlisted: bool
    queued: bool


def request_for(conn: psycopg.Connection, posting_id: str) -> PrepRequest | None:
    """What the owner asked for about a posting, or None if no packet is asked for."""
    requests = PgStore(conn).prep_requests()
    return next((each for each in requests if each.posting_id == posting_id), None)


def load(conn: psycopg.Connection, posting_id: str) -> PacketState:
    request = request_for(conn, posting_id)
    with conn.cursor(row_factory=dict_row) as cursor:
        packets = cursor.execute(_PACKETS, (posting_id,)).fetchall()
        shown, later = None, None
        if packets:
            latest = packets[0]
            chosen = next((row for row in packets if row["status"] == "made"), latest)
            if chosen is not latest:
                later = (latest["made_at"], latest["not_made_cause"])
            shown = StoredPacket(
                chosen,
                cursor.execute(_SOURCES, (chosen["packet_id"],)).fetchall(),
                cursor.execute(_CLAIMS, (chosen["packet_id"],)).fetchall(),
            )
    return PacketState(
        shown=shown,
        later_failure=later,
        shortlisted=request is not None,
        queued=request is not None and not request.is_finished,
    )


def render(posting: Posting, state: PacketState) -> str:
    """The packet, or why there is none yet."""
    lines = [name_of(posting)]
    if state.shown is None:
        lines.append("no prep packet yet")
    if state.queued:
        lines.append(
            "a new packet is queued: the posting, your addresses or your shortlist changed since"
            if state.shown
            else "it is queued: the next daily run makes it, if it fits the limits"
        )
    elif not state.shortlisted:
        lines.append("none is queued: shortlist the posting to ask for one")
    if state.later_failure is not None:
        moment, cause = state.later_failure
        lines.append(f"a later packet was not made ({when(moment)}): {CAUSES[cause]}")
    if state.shown is not None:
        lines += ["", *_packet(state.shown)]
    return "\n".join(lines) + "\n"


def _packet(stored: StoredPacket) -> list[str]:
    packet, sources = stored.packet, {row["position"]: row for row in stored.sources}
    head = f"Packet {packet['packet_id']}, {when(packet['made_at'])}, model {packet['model']}"
    lines = [head]
    if packet["status"] != "made":
        lines.append(
            f"Not made: {CAUSES[packet['not_made_cause']]}. To try again, unmark the posting and "
            "shortlist it."
        )
    else:
        by_status: dict[str, list[Mapping[str, Any]]] = {"shown": [], "flagged": [], "dropped": []}
        for claim in stored.claims:
            by_status[claim["status"]].append(claim)
        lines += ["", f"SUPPORTED CLAIMS ({len(by_status['shown'])})"]
        lines += _claims(by_status["shown"], sources)
        lines += ["", f"PARTLY SUPPORTED, CHECK BEFORE USING ({len(by_status['flagged'])})"]
        lines += _claims(by_status["flagged"], sources)
        lines += ["", "SUGGESTIONS, NOT SOURCE-CHECKED"]
        lines += _suggestions(packet)
        lines += ["", f"DROPPED ({len(by_status['dropped'])})"]
        lines += [_dropped(claim) for claim in by_status["dropped"]] or ["none"]
    lines += ["", f"SOURCES ({len(sources)})", *(_source(row) for row in sources.values())]
    return [*lines, "", "RECEIPT", *_receipt(stored)]


def _claims(
    claims: Sequence[Mapping[str, Any]], sources: Mapping[int, Mapping[str, Any]]
) -> list[str]:
    lines = []
    for number, claim in enumerate(claims, start=1):
        lines.append(f"{number}. {_line(claim['text'])}")
        if claim["status"] == "flagged":
            lines.append(f"   Second pass: {_line(claim['verdict_note'])}")
        for quote in claim["quotes"]:
            source = sources[quote["source"]]
            lines.append(f'   "{_line(quote["text"])}"')
            lines.append(
                f"     source {source['position'] + 1}: {_line(source['url'] or 'no address')}, "
                f"fetched {when(source['fetched_at'])}"
            )
    return lines or ["none"]


def _suggestions(packet: Mapping[str, Any]) -> list[str]:
    if packet["suggestions_cause"] is not None:
        return [f"none: {CAUSES[packet['suggestions_cause']]}"]
    if packet["suggestions"] is None:
        return ["none: the posting has no stored description"]
    return [
        "Drawn by the model from your profile and the posting only; check each against your resume.",
        *(f"- {_line(text)}" for text in packet["suggestions"]),
    ]


def _dropped(claim: Mapping[str, Any]) -> str:
    reason = REASONS[claim["drop_reason"]]
    if claim["not_checked_cause"]:
        reason += f" ({CAUSES[claim['not_checked_cause']]})"
    note = f" Second pass: {_line(claim['verdict_note'])}" if claim["verdict_note"] else ""
    return f"- {reason}: {_line(claim['text'])}{note}"


def _source(row: Mapping[str, Any]) -> str:
    title = f"{_line(row['title'])}, " if row["title"] else ""
    text = f"{row['position'] + 1}. {row['outcome']}: {title}{_line(row['url'] or 'no address')}"
    if row["outcome"] == "fetched":
        cut = ", cut to its first 100,000 characters" if row["truncated"] else ""
        return f"{text}, fetched {when(row['fetched_at'])}{cut}"
    text += f" ({row['error_kind'].replace('_', ' ')}: {_line(row['error_detail'] or 'no detail')})"
    return f"{text}; it points to {row['redirect_to']}" if row["redirect_to"] else text


def _receipt(stored: StoredPacket) -> list[str]:
    packet, claims = stored.packet, stored.claims
    outcomes = Counter(row["outcome"] for row in stored.sources)
    reasons = Counter(claim["drop_reason"] for claim in claims)
    verdicts = Counter(claim["verdict"] for claim in claims)
    statuses = Counter(claim["status"] for claim in claims)
    # As the run's report counts them: lines without a citation or over the
    # limit are never compared.
    compared = len(claims) - reasons[NO_CITATION] - reasons[OVER_LIMIT]
    dropped = ", ".join(
        f"{reasons[name]} {name.replace('_', ' ')}" for name in DROP_REASONS if reasons[name]
    )
    return [
        f"Sources: {len(stored.sources)} attempted, {outcomes['fetched']} fetched, "
        f"{outcomes['blocked']} blocked, {outcomes['failed']} failed",
        f"Lines written by the model: {len(claims)}, {reasons[NO_CITATION]} without a citation",
        f"Quote checks: {compared - reasons[QUOTE_NOT_FOUND]} passed, "
        f"{reasons[QUOTE_NOT_FOUND]} failed",
        "Second pass: "
        + ", ".join(f"{verdicts[name]} {name.replace('_', ' ')}" for name in VERDICTS),
        f"Claims: {statuses['shown']} shown, {statuses['flagged']} flagged, "
        f"{statuses['dropped']} dropped" + (f" ({dropped})" if dropped else ""),
        f"Claude: {packet['calls']} calls, ${usd(Decimal(packet['cost_usd']))}, {packet['model']}",
    ]


def _line(text: str) -> str:
    """Text from outside on one line, with control characters as '?'."""
    return "".join("?" if unicodedata.category(ch) == "Cc" else ch for ch in squash(text))
