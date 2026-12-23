"""Ratings of the matches, and which matches wait for one."""

from __future__ import annotations

from collections.abc import Collection

from job_ledger.matching.rating import RatingRequest, RatingRow
from job_ledger.matching.rules import PostingText
from job_ledger.stages import UNDECIDED_STAGES
from job_ledger.storage.connection import PgConnection, row_fields

# The open matches the owner has not applied to or put aside, whose latest
# answer is not from one of these raters for their present content; the most
# recently posted first (A126). Only the latest counts, as for a decision: the
# dashboard shows it, so an older one that another rater replaced does not
# stand. The vendor's date can be later than the first read, for a posting that
# was edited, so the earlier of the two counts.
_RATING_REQUESTS = """
select p.posting_id, p.content_hash, b.company_name, least(p.vendor_date, p.first_seen_at),
    p.title, p.employment_type, p.description_text, p.location, p.locations, p.workplace_type
from job_ledger.open_postings p
join job_ledger.boards b on b.board_id = p.board_id
join job_ledger.current_decisions d on d.posting_id = p.posting_id
left join job_ledger.current_owner_status s on s.posting_id = p.posting_id
left join lateral (
    select r.content_hash, r.rater_version from job_ledger.ratings r
    where r.posting_id = p.posting_id
    order by r.rating_id desc
    limit 1
) latest on true
where d.outcome = 'match'
    and coalesce(s.status, 'cleared') = any(%(stages)s::text[])
    and (
        latest.rater_version is null
        or latest.content_hash <> p.content_hash
        or latest.rater_version <> all(%(versions)s::text[])
    )
order by least(p.vendor_date, p.first_seen_at) desc, p.posting_id collate "C"
"""

_INSERT_RATING = """
insert into job_ledger.ratings (
    posting_id, run_id, rated_at, content_hash, rater_version, model,
    experience, experience_reason, chance, chance_reason, not_rated_cause, api_call_id
)
values (
    %(posting_id)s, %(run_id)s, %(rated_at)s, %(content_hash)s, %(rater_version)s, %(model)s,
    %(experience)s, %(experience_reason)s, %(chance)s, %(chance_reason)s, %(not_rated_cause)s,
    %(api_call_id)s
)
returning rating_id
"""


class PgRatings(PgConnection):
    """Ratings of the matches."""

    def profile_fingerprints(self) -> set[str]:
        rows = self._conn.execute(
            "select distinct profile_fingerprint from job_ledger.matcher_versions"
        )
        return {row[0] for row in rows}

    def rating_requests(self, rater_versions: Collection[str]) -> list[RatingRequest]:
        return [
            RatingRequest(
                posting_id=row[0],
                content_hash=row[1],
                company=row[2],
                posted_at=row[3],
                text=PostingText(
                    title=row[4],
                    employment_type=row[5],
                    description=row[6],
                    location=row[7],
                    locations=tuple(row[8]),
                    workplace_type=row[9],
                ),
            )
            for row in self._conn.execute(
                _RATING_REQUESTS,
                {"versions": sorted(rater_versions), "stages": list(UNDECIDED_STAGES)},
            ).fetchall()
        ]

    def record_rating(self, run_id: int, rating: RatingRow) -> int:
        scores = rating.scores
        row = self._conn.execute(
            _INSERT_RATING,
            {
                **row_fields(rating),
                "run_id": run_id,
                "experience": scores.experience if scores else None,
                "experience_reason": scores.experience_reason if scores else None,
                "chance": scores.chance if scores else None,
                "chance_reason": scores.chance_reason if scores else None,
            },
        ).fetchone()
        assert row is not None
        return int(row[0])
