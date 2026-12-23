"""Prep packets, and which postings wait for one."""

from __future__ import annotations

from psycopg.types.json import Jsonb

from job_ledger.matching.rules import PostingText
from job_ledger.prep.prep import PacketRow, PrepRequest
from job_ledger.stages import ENDS_PREP
from job_ledger.storage.connection import PgConnection, row_fields

# The postings the owner shortlisted and has not given one of
# stages.ENDS_PREP since, the oldest shortlist first (A93, A124). Marking one
# applied, or a later stage of its application, keeps its request.
# With each come the owner's addresses and the requests its packets answer.
_PREP_REQUESTS = """
with shortlists as (
    select posting_id, max(owner_status_id) as shortlist_id
    from job_ledger.owner_status
    where status = 'shortlisted'
    group by posting_id
)
select
    p.posting_id, w.shortlist_id, p.content_hash, b.company_name, p.url, p.last_seen_at,
    p.text_cleared_at is not null,
    p.title, p.employment_type, p.description_text, p.location, p.locations, p.workplace_type,
    array(
        select o.url from job_ledger.owner_sources o
        where o.posting_id = p.posting_id
        order by o.owner_source_id
    ),
    (
        select coalesce(
            jsonb_agg(jsonb_build_array(k.shortlist_id, k.content_hash, k.sources_key)), '[]'
        )
        from job_ledger.prep_packets k
        where k.posting_id = p.posting_id
    )
from shortlists w
join job_ledger.postings p on p.posting_id = w.posting_id
join job_ledger.boards b on b.board_id = p.board_id
where not exists (
    select 1 from job_ledger.owner_status later
    where later.posting_id = w.posting_id
        and later.owner_status_id > w.shortlist_id
        and later.status = any(%s::text[])
)
order by w.shortlist_id
"""

_INSERT_PACKET = """
insert into job_ledger.prep_packets (
    posting_id, run_id, made_at, shortlist_id, content_hash, sources_key, prep_version, model,
    status, not_made_cause, calls, cost_usd, suggestions, suggestions_cause
)
values (
    %(posting_id)s, %(run_id)s, %(made_at)s, %(shortlist_id)s, %(content_hash)s,
    %(sources_key)s, %(prep_version)s, %(model)s, %(status)s, %(not_made_cause)s, %(calls)s,
    %(cost)s, %(suggestions)s, %(suggestions_cause)s
)
returning packet_id
"""

_INSERT_SOURCE = """
insert into job_ledger.sources (
    packet_id, position, kind, url, title, fetched_at, outcome, error_kind, error_detail,
    http_status, redirect_to, text, sha256, truncated
)
values (
    %(packet_id)s, %(position)s, %(kind)s, %(url)s, %(title)s, %(fetched_at)s, %(outcome)s,
    %(error_kind)s, %(error_detail)s, %(http_status)s, %(redirect_to)s, %(text)s, %(sha256)s,
    %(truncated)s
)
"""

_INSERT_CLAIM = """
insert into job_ledger.claims (
    packet_id, position, text, quotes, verdict, verdict_note, status, drop_reason,
    not_checked_cause, api_call_id
)
values (
    %(packet_id)s, %(position)s, %(text)s, %(quotes)s, %(verdict)s, %(verdict_note)s,
    %(status)s, %(drop_reason)s, %(not_checked_cause)s, %(api_call_id)s
)
"""


class PgPrep(PgConnection):
    """Prep packets, and the postings that wait for one."""

    def prep_requests(self) -> list[PrepRequest]:

        return [
            PrepRequest(
                posting_id=row[0],
                shortlist_id=int(row[1]),
                content_hash=row[2],
                company=row[3],
                url=row[4],
                seen_at=row[5],
                text_removed=row[6],
                text=PostingText(
                    title=row[7],
                    employment_type=row[8],
                    description=row[9],
                    location=row[10],
                    locations=tuple(row[11]),
                    workplace_type=row[12],
                ),
                owner_urls=tuple(row[13]),
                finished=frozenset((int(shortlist), *rest) for shortlist, *rest in row[14]),
            )
            for row in self._conn.execute(_PREP_REQUESTS, (list(ENDS_PREP),)).fetchall()
        ]

    def record_packet(self, run_id: int, packet: PacketRow) -> int:
        with self._conn.transaction(), self._conn.cursor() as cursor:
            row = cursor.execute(
                _INSERT_PACKET,
                {
                    **row_fields(packet),
                    "run_id": run_id,
                    "status": packet.status,
                    "suggestions": (
                        None if packet.suggestions is None else Jsonb(list(packet.suggestions))
                    ),
                },
            ).fetchone()
            assert row is not None
            packet_id = int(row[0])
            cursor.executemany(
                _INSERT_SOURCE,
                [{**row_fields(source), "packet_id": packet_id} for source in packet.sources],
            )
            cursor.executemany(
                _INSERT_CLAIM,
                [
                    {
                        **row_fields(claim),
                        "packet_id": packet_id,
                        "quotes": Jsonb([dict(quote) for quote in claim.quotes]),
                    }
                    for claim in packet.claims
                ],
            )
        return packet_id
