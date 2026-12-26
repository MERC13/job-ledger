// The public list's jobs that are still to apply to (SPEC.md, A134 to A136),
// with their rough scores (A141), for their own page and for Apply next (A140).
import "server-only";

import { likePattern } from "../rules/params";
import {
  JOBS_PER_PAGE,
  LIKELY_KINDS,
  TRACKER_LINK,
  type Kind,
  type ListedQuery,
} from "../rules/public-list";
import { hasApplyDay, TO_APPLY, type Stage } from "../rules/stages";
import { readApplications, type TrackedPosting } from "./applications";
import type { Query } from "./db";
import { readNotes, type Notes } from "./notes";

/** Claude's estimate from a job's company, title and section alone: nobody read the posting (A141). */
export interface RoughScore {
  /** Whether the title is one of the owner's kinds of role. */
  fits: boolean;
  /** From 1 to 5, as in a match's rating. */
  experience: number;
  chance: number;
  /** One sentence for both. */
  reason: string;
}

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
  /** Null until a daily run scores it. */
  rough: RoughScore | null;
}

/** The list's jobs that Apply next leaves out (A140). */
export interface LeftOnList {
  /** Scored as another kind of role than the owner's. */
  otherRoles: number;
  /** Not scored yet, in a section that seldom has the owner's kinds of role. */
  notScored: number;
}

export interface PublicListPage {
  rows: ListedJob[];
  total: number;
  page: number;
  pageSize: number;
  /** The jobs of each section that the search and the other filters let through. */
  counts: { kind: Kind; count: number }[];
  /** When the list was last read; null before the first time. */
  readAt: Date | null;
  /** Every job applied to, for "you applied here". */
  applied: TrackedPosting[];
  /** As TodayData.notes. */
  notes: Notes;
}

// The public list's jobs still to apply to (A135), as its newest read has them.
// A job this tool holds as a posting is left out once it is judged, as Apply
// next or Decisions has it then, and once its own board has closed it; a match
// comes back when its board is no longer read, as Apply next loses it then. A rough
// score belongs to a company and a title, as the list writes them. $1 is the
// stages still to apply to, $2 a search as in DECISION_FILTER, $3 the sections
// whose jobs are on Apply next before they have a score. One the owner marked
// as interested is there whatever its score, also when that was before this
// tool held it.
const LISTED_JOBS = `
from (
    select
        j.*, h.posting_id, r.fits, r.experience, r.chance, r.reason,
        coalesce(j.posted_at, j.first_listed_at) as posted, t.stage,
        t.stage <> 'cleared' or coalesce(o.status, 'cleared') <> 'cleared'
            or coalesce(r.fits, j.kind = any($3::text[])) as on_apply_next
    from job_ledger.listed_jobs j
    left join job_ledger.current_rough_ratings r
        on r.company_name = j.company_name and r.title = j.title
    left join job_ledger.second_source_entries e on e.entry_id = j.entry_id
    left join job_ledger.outside_jobs k
        on k.source = 'simplify' and k.source_key = '${TRACKER_LINK}' || j.entry_id
    left join job_ledger.current_outside_status o on o.outside_job_id = k.outside_job_id
    left join job_ledger.postings h on h.posting_id = coalesce(e.posting_id, k.posting_id)
    left join job_ledger.boards b on b.board_id = h.board_id
    left join job_ledger.current_owner_status s on s.posting_id = h.posting_id
    left join job_ledger.current_decisions d on d.posting_id = h.posting_id
    cross join lateral (select
        coalesce(case when h.posting_id is null then o.status else s.status end, 'cleared') as stage
    ) t
    where j.last_run_id = (select max(newest.last_run_id) from job_ledger.listed_jobs newest)
        and coalesce(o.status, 'cleared') = any($1::text[])
        and coalesce(s.status, 'cleared') = any($1::text[])
        and (h.posting_id is null
            or (h.status = 'open' and (coalesce(d.outcome, 'not_decided') = 'not_decided'
                or (d.outcome = 'match' and not b.listed))))
        and ($2::text is null
            or j.title ilike $2 escape '\\'
            or j.company_name ilike $2 escape '\\'
            or j.locations::text ilike $2 escape '\\')
) j`;

const LISTED_JOB = `
    coalesce(j.posting_id, 'listed:' || j.entry_id) as "postingId",
    j.posting_id is not null as held, j.company_name as company, j.title, j.locations, j.url,
    j.kind, j.preferred_location as "preferredLocation", j.posted as "postedAt", j.stage,
    case when j.fits is not null then jsonb_build_object(
        'fits', j.fits, 'experience', j.experience, 'chance', j.chance, 'reason', j.reason)
    end as rough`;

// The page's own filters: $4 preferred places only, $5 what is not on Apply next.
const LISTED_FILTER = `
where (not $4::boolean or j.preferred_location) and (not $5::boolean or not j.on_apply_next)`;

const LISTED_COUNTS = `
select j.kind, count(*)::int as count ${LISTED_JOBS} ${LISTED_FILTER}
group by j.kind`;

const LISTED_PAGE = `
select ${LISTED_JOB} ${LISTED_JOBS} ${LISTED_FILTER} and j.kind = any($6::text[])
order by j.posted desc, j.entry_id
limit ${JOBS_PER_PAGE} offset $7`;

// Apply next orders them (rules/priority.ts); this order is only a fixed one.
const FOR_APPLY_NEXT = `
select ${LISTED_JOB} ${LISTED_JOBS}
where j.on_apply_next
order by j.posted desc, j.entry_id`;

const LEFT_ON_LIST = `
select
    (count(*) filter (where j.fits is not null))::int as "otherRoles",
    (count(*) filter (where j.fits is null))::int as "notScored"
${LISTED_JOBS}
where not j.on_apply_next`;

const LIST_READ_AT = `select max(last_listed_at) as at from job_ledger.listed_jobs`;

export async function readPublicList(
  query: Query,
  listedQuery: ListedQuery,
): Promise<PublicListPage> {
  const search = listedQuery.q === null ? null : likePattern(listedQuery.q);
  const { preferredOnly, restOnly } = listedQuery;
  const filter = [TO_APPLY, search, LIKELY_KINDS, preferredOnly, restOnly];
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
    notes: await readNotes(query),
  };
}

/** The list's jobs for Apply next, and how many stay on the list only. */
export async function readForApplyNext(
  query: Query,
): Promise<{ listed: ListedJob[]; leftOnList: LeftOnList }> {
  const all = [TO_APPLY, null, LIKELY_KINDS];
  const listed = await query<ListedJob>(FOR_APPLY_NEXT, all);
  const [left] = await query<LeftOnList>(LEFT_ON_LIST, all);
  return { listed, leftOnList: left ?? { otherRoles: 0, notScored: 0 } };
}
