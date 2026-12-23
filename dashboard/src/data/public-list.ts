// The public list's jobs that are still to apply to (SPEC.md, A134 to A136).
import "server-only";

import { likePattern } from "../rules/params";
import {
  JOBS_PER_PAGE,
  MAIN_KINDS,
  TRACKER_LINK,
  type Kind,
  type ListedQuery,
} from "../rules/public-list";
import { hasApplyDay, TO_APPLY, type Stage } from "../rules/stages";
import { readApplications, type TrackedPosting } from "./applications";
import type { Query } from "./db";

/** A job of the public list that is still to apply to (A134 to A136). */
export interface ListedJob {
  /** "listed:ID" (stages.listEntryId), or the posting's ID when this tool holds the job. */
  postingId: string;
  /** This tool holds it as a posting, not judged yet. */
  held: boolean;
  company: string;
  title: string;
  locations: string[];
  url: string;
  kind: Kind;
  preferredLocation: boolean;
  /** The list's own date, or the day this tool first saw it there. */
  postedAt: Date;
  stage: Stage;
}

export interface PublicListPage {
  rows: ListedJob[];
  total: number;
  page: number;
  pageSize: number;
  /** The jobs of each section that the search and the place let through. */
  counts: { kind: Kind; count: number }[];
  /** When the list was last read; null before the first time. */
  readAt: Date | null;
  /** Every job applied to, for "you applied here". */
  applied: TrackedPosting[];
}

// The public list's jobs still to apply to (A135), as its newest read has them.
// A job this tool holds as a posting is left out once it is judged, as Today or
// Decisions has it then, and once its own board has closed it. $1 is the stages
// still to apply to, $2 a search as in DECISION_FILTER.
const LISTED_JOBS = `
from (
    select
        j.*, h.posting_id,
        coalesce(j.posted_at, j.first_listed_at) as posted,
        coalesce(case when h.posting_id is null then o.status else s.status end, 'cleared') as stage
    from job_ledger.listed_jobs j
    left join job_ledger.second_source_entries e on e.entry_id = j.entry_id
    left join job_ledger.outside_jobs k
        on k.source = 'simplify' and k.source_key = '${TRACKER_LINK}' || j.entry_id
    left join job_ledger.current_outside_status o on o.outside_job_id = k.outside_job_id
    left join job_ledger.postings h on h.posting_id = coalesce(e.posting_id, k.posting_id)
    left join job_ledger.current_owner_status s on s.posting_id = h.posting_id
    left join job_ledger.current_decisions d on d.posting_id = h.posting_id
    where j.last_run_id = (select max(newest.last_run_id) from job_ledger.listed_jobs newest)
        and coalesce(o.status, 'cleared') = any($1::text[])
        and coalesce(s.status, 'cleared') = any($1::text[])
        and (h.posting_id is null
            or (h.status = 'open' and coalesce(d.outcome, 'not_decided') = 'not_decided'))
        and ($2::text is null
            or j.title ilike $2 escape '\\'
            or j.company_name ilike $2 escape '\\'
            or j.locations::text ilike $2 escape '\\')
) j`;

const LISTED_COUNTS = `
select j.kind, count(*)::int as count ${LISTED_JOBS}
where not $3::boolean or j.preferred_location
group by j.kind`;

const LISTED_PAGE = `
select
    coalesce(j.posting_id, 'listed:' || j.entry_id) as "postingId",
    j.posting_id is not null as held, j.company_name as company, j.title, j.locations, j.url,
    j.kind, j.preferred_location as "preferredLocation", j.posted as "postedAt", j.stage
${LISTED_JOBS}
where (not $3::boolean or j.preferred_location) and j.kind = any($4::text[])
order by j.posted desc, j.entry_id
limit ${JOBS_PER_PAGE} offset $5`;

const LISTED_SINCE = `
select count(*)::int as count ${LISTED_JOBS}
where j.kind = any($3::text[]) and j.posted >= $4`;

const LIST_READ_AT = `select max(last_listed_at) as at from job_ledger.listed_jobs`;

export async function readPublicList(
  query: Query,
  listedQuery: ListedQuery,
): Promise<PublicListPage> {
  const search = listedQuery.q === null ? null : likePattern(listedQuery.q);
  const filter = [TO_APPLY, search, listedQuery.preferredOnly];
  const counts = await query<{ kind: Kind; count: number }>(LISTED_COUNTS, filter);
  const rows = await query<ListedJob>(LISTED_PAGE, [
    ...filter,
    listedQuery.kinds,
    (listedQuery.page - 1) * JOBS_PER_PAGE,
  ]);
  const [read] = await query<{ at: Date | null }>(LIST_READ_AT);
  const tracked = await readApplications(query);
  return {
    rows,
    total: counts
      .filter((each) => listedQuery.kinds.includes(each.kind))
      .reduce((sum, each) => sum + each.count, 0),
    page: listedQuery.page,
    pageSize: JOBS_PER_PAGE,
    counts,
    readAt: read?.at ?? null,
    applied: tracked.filter((each) => hasApplyDay(each.stage)),
  };
}

/** The software and AI/ML jobs posted since a moment, for Today. */
export async function countListedSince(query: Query, since: Date): Promise<number> {
  const [row] = await query<{ count: number }>(LISTED_SINCE, [TO_APPLY, null, MAIN_KINDS, since]);
  return row?.count ?? 0;
}
