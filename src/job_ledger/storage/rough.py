"""Rough scores of the public list's jobs, and which of those jobs wait for one."""

from __future__ import annotations

from collections.abc import Collection, Sequence

from job_ledger.matching.rough import RoughJob, RoughRow
from job_ledger.public_list.entries import MAIN_SECTIONS, SECTIONS, TRACKER_LINK
from job_ledger.stages import UNDECIDED_STAGES
from job_ledger.storage.connection import PgConnection

# The jobs are those the dashboard lists (LISTED_JOBS in
# dashboard/src/data/public-list.ts): of the list's newest read, still to apply
# to, and not held as a posting that is judged or closed. A match whose board is
# no longer read counts again: the site shows only the matches of boards that
# are. A change to one of the two queries belongs in both.
#
# Each company and title is asked for once (A141), under the first section that
# any of its jobs has, unless its latest answer, usable or not, is from one of
# these raters. Only the latest counts, as for a rating: the dashboard shows it,
# so an older one that another rater replaced does not stand. The main sections
# go first, and within each half the most recently posted, so that a limit
# leaves what the owner is least likely to want.
_ROUGH_REQUESTS = """
with jobs as (
    select
        j.company_name, j.title,
        min(array_position(%(sections)s::text[], j.kind)) as section,
        max(coalesce(j.posted_at, j.first_listed_at)) as posted
    from job_ledger.listed_jobs j
    left join job_ledger.second_source_entries e on e.entry_id = j.entry_id
    left join job_ledger.outside_jobs k
        on k.source = 'simplify' and k.source_key = %(tracker)s || j.entry_id
    left join job_ledger.current_outside_status o on o.outside_job_id = k.outside_job_id
    left join job_ledger.postings h on h.posting_id = coalesce(e.posting_id, k.posting_id)
    left join job_ledger.boards b on b.board_id = h.board_id
    left join job_ledger.current_owner_status s on s.posting_id = h.posting_id
    left join job_ledger.current_decisions d on d.posting_id = h.posting_id
    where j.last_run_id = (select max(newest.last_run_id) from job_ledger.listed_jobs newest)
        and coalesce(o.status, 'cleared') = any(%(stages)s::text[])
        and coalesce(s.status, 'cleared') = any(%(stages)s::text[])
        and (h.posting_id is null
            or (h.status = 'open' and (coalesce(d.outcome, 'not_decided') = 'not_decided'
                or (d.outcome = 'match' and not b.listed))))
    group by j.company_name, j.title
),
latest as (
    select distinct on (r.company_name, r.title) r.company_name, r.title, r.rater_version
    from job_ledger.rough_ratings r
    order by r.company_name, r.title, r.rough_rating_id desc
)
select jobs.company_name, jobs.title, (%(sections)s::text[])[jobs.section]
from jobs
left join latest on latest.company_name = jobs.company_name and latest.title = jobs.title
where latest.rater_version is null or latest.rater_version <> all(%(versions)s::text[])
order by
    jobs.section > %(main)s, jobs.posted desc,
    jobs.company_name collate "C", jobs.title collate "C"
"""

_INSERT_ROUGHS = """
insert into job_ledger.rough_ratings (
    run_id, rated_at, company_name, title, rater_version, model,
    fits, experience, chance, reason, not_rated_cause, api_call_id
)
select
    %(run_id)s::bigint, t.rated_at, t.company_name, t.title, t.rater_version, t.model,
    t.fits, t.experience, t.chance, t.reason, t.not_rated_cause, t.api_call_id
from unnest(
    %(rated_at)s::timestamptz[], %(company_name)s::text[], %(title)s::text[],
    %(rater_version)s::text[], %(model)s::text[], %(fits)s::boolean[],
    %(experience)s::smallint[], %(chance)s::smallint[], %(reason)s::text[],
    %(not_rated_cause)s::text[], %(api_call_id)s::bigint[]
) as t(
    rated_at, company_name, title, rater_version, model, fits, experience, chance, reason,
    not_rated_cause, api_call_id
)
"""


class PgRoughRatings(PgConnection):
    """Rough scores of the public list's jobs."""

    def rough_requests(self, rater_versions: Collection[str]) -> list[RoughJob]:
        return [
            RoughJob(company=company, title=title, section=section)
            for company, title, section in self._conn.execute(
                _ROUGH_REQUESTS,
                {
                    "sections": list(SECTIONS),
                    "main": len(MAIN_SECTIONS),
                    "tracker": TRACKER_LINK,
                    "stages": list(UNDECIDED_STAGES),
                    "versions": sorted(rater_versions),
                },
            ).fetchall()
        ]

    def record_roughs(self, run_id: int, rows: Sequence[RoughRow]) -> None:
        """Store the rows of one answer in one statement, so a call's scores are kept together."""
        scores = [row.scores for row in rows]
        self._conn.execute(
            _INSERT_ROUGHS,
            {
                "run_id": run_id,
                "rated_at": [row.rated_at for row in rows],
                "company_name": [row.company_name for row in rows],
                "title": [row.title for row in rows],
                "rater_version": [row.rater_version for row in rows],
                "model": [row.model for row in rows],
                "fits": [each and each.fits for each in scores],
                "experience": [each and each.experience for each in scores],
                "chance": [each and each.chance for each in scores],
                "reason": [each and each.reason for each in scores],
                "not_rated_cause": [row.not_rated_cause for row in rows],
                "api_call_id": [row.api_call_id for row in rows],
            },
        )
