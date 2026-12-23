// The jobs with a stage: postings this tool found, and the owner's own jobs
// from elsewhere (SPEC.md, A130).
import "server-only";

import { stateOf, type Stage, type StageState } from "../rules/stages";
import type { Query } from "./db";

/** A job with a stage: a posting this tool found, or one from the owner's own list (A130). */
export interface TrackedPosting {
  /** The posting's ID, or "outside:N" for a job this tool does not hold (stages.outsideJobId). */
  postingId: string;
  /** From the owner's own list, so it has no page here and may be closed. */
  outside: boolean;
  company: string;
  title: string;
  location: string | null;
  url: string | null;
  applyUrl: string | null;
  isOpen: boolean;
  stage: Stage;
  /** The day of the latest application since the stage was last taken away. */
  appliedOn: string | null;
  /** The owner's own words for the stage, from their list. */
  note: string | null;
  updatedAt: Date;
}

// The day of the latest application since the owner last took the status away.
const DAY_APPLIED = (log: "owner_status" | "outside_status", job: string, id: string) => `(
    select a.applied_on::text
    from job_ledger.${log} a
    where a.${job} = ${id} and a.status = 'applied'
        and a.${log}_id > coalesce((
            select max(c.${log}_id) from job_ledger.${log} c
            where c.${job} = ${id} and c.status = 'cleared'), 0)
    order by a.${log}_id desc
    limit 1)`;

const APPLIED_ON = (posting: string) => DAY_APPLIED("owner_status", "posting_id", posting);

const OUTSIDE_APPLIED_ON = (job: string) => DAY_APPLIED("outside_status", "outside_job_id", job);

// Postings with a stage, and jobs from the owner's own lists that this tool
// does not hold (A130). A job that is also a posting has its stages in
// owner_status, so it is listed once, as the posting.
const TRACKED = `
select
    s.posting_id as "postingId", false as outside, b.company_name as company, p.title,
    p.location, p.url, p.apply_url as "applyUrl",
    exists (
        select 1 from job_ledger.open_postings o where o.posting_id = s.posting_id) as "isOpen",
    s.status as stage, ${APPLIED_ON("s.posting_id")} as "appliedOn",
    (select j.note from job_ledger.outside_jobs j
        where j.posting_id = s.posting_id and j.note is not null
        order by j.outside_job_id desc limit 1) as note,
    s.recorded_at as "updatedAt", s.owner_status_id as change
from job_ledger.current_owner_status s
join job_ledger.postings p on p.posting_id = s.posting_id
join job_ledger.boards b on b.board_id = p.board_id
union all
select
    'outside:' || j.outside_job_id, true, j.company, j.title, j.location, j.url, null,
    true, s.status, ${OUTSIDE_APPLIED_ON("j.outside_job_id")}, j.note, s.recorded_at, s.outside_status_id
from job_ledger.current_outside_status s
join job_ledger.outside_jobs j on j.outside_job_id = s.outside_job_id
where j.posting_id is null`;

// An import stores many jobs at one moment: among those, the latest applied to first.
const APPLICATIONS = `
select
    t."postingId", t.outside, t.company, t.title, t.location, t.url, t."applyUrl", t."isOpen",
    t.stage, t."appliedOn", t.note, t."updatedAt"
from (${TRACKED}) t
where t.stage <> 'cleared'
order by t."updatedAt" desc, t."appliedOn" desc nulls last, t.change desc, t."postingId"`;

const POSTING_STATE = `
select coalesce(s.status, 'cleared') as stage, ${APPLIED_ON("p.posting_id")} as "appliedOn"
from job_ledger.postings p
left join job_ledger.current_owner_status s on s.posting_id = p.posting_id
where p.posting_id = $1`;

const OUTSIDE_STATE = `
select coalesce(s.status, 'cleared') as stage, ${OUTSIDE_APPLIED_ON("j.outside_job_id")} as "appliedOn"
from job_ledger.outside_jobs j
left join job_ledger.current_outside_status s on s.outside_job_id = j.outside_job_id
where j.outside_job_id = $1::bigint and j.posting_id is null`;

/** Every job with a stage, the latest change first. */
export async function readApplications(query: Query): Promise<TrackedPosting[]> {
  const jobs = await query<TrackedPosting>(APPLICATIONS);
  return jobs.map((job) => ({ ...job, ...stateOf(job.stage, job.appliedOn) }));
}

/** Where a job's stages are stored: with its posting, or with the owner's own job. */
export type Tracked = { kind: "posting" | "outside"; id: string };

/** The job's state now; undefined when it is not stored. */
export async function stateIn(query: Query, { kind, id }: Tracked): Promise<StageState | undefined> {
  const [row] = await query<StageState>(kind === "posting" ? POSTING_STATE : OUTSIDE_STATE, [id]);
  return row === undefined ? undefined : stateOf(row.stage, row.appliedOn);
}
