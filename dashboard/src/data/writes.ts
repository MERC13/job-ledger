// Everything this site stores, and the only file that does: stages, and jobs
// from the owner's own lists. Each function runs in one transaction that
// source.ts opens, and only adds rows (SPEC.md, A123, A131, A137 and A138).
import "server-only";

import type { AddedJob, OutsideJob } from "../rules/outside";
import { jobFromEntry, TRACKER_LINK, type ListEntry } from "../rules/public-list";
import {
  companyKeys,
  givesWay,
  planImport,
  sameJob,
  type Candidate,
  type PlannedJob,
  type StoredJob,
} from "../rules/same-job";
import { listEntryId, outsideJobId, stateOf, type Stage, type StageState } from "../rules/stages";
import { readApplications, stateIn, type Tracked } from "./applications";
import type { Query } from "./db";

/** The job's state before and after, as stored; "changed_since" is an undo that came too late. */
export type SetStageOutcome =
  | { state: "saved" | "unchanged"; before: StageState; after: StageState }
  | { state: "changed_since"; now: StageState }
  | { state: "unknown_posting" };

/** A typed job is stored, or was there already. */
export type AddJobOutcome =
  | { state: "added" }
  | { state: "already"; company: string; title: string; stage: Stage };

// ---- The stage of a job ----

// One new row, and none when the stage and the day are already the stored ones.
const SET_STAGE = `
insert into job_ledger.owner_status (posting_id, status, applied_on)
select p.posting_id, $2::text, $3::date
from job_ledger.postings p
left join job_ledger.current_owner_status s on s.posting_id = p.posting_id
where p.posting_id = $1
    and (coalesce(s.status, 'cleared'), s.applied_on) is distinct from ($2::text, $3::date)
returning owner_status_id::text as id`;

const SET_OUTSIDE_STAGE = `
insert into job_ledger.outside_status (outside_job_id, status, applied_on)
select j.outside_job_id, $2::text, $3::date
from job_ledger.outside_jobs j
left join job_ledger.current_outside_status s on s.outside_job_id = j.outside_job_id
where j.outside_job_id = $1::bigint
    and (coalesce(s.status, 'cleared'), s.applied_on) is distinct from ($2::text, $3::date)
returning outside_status_id::text as id`;

const LIST_ENTRY = `
select
    j.entry_id as "entryId", j.company_name as company, j.title, j.locations, j.url,
    k.outside_job_id::text as id, k.posting_id as "postingId"
from job_ledger.listed_jobs j
left join job_ledger.outside_jobs k
    on k.source = 'simplify' and k.source_key = '${TRACKER_LINK}' || j.entry_id
where j.entry_id = $1`;

type Entry = ListEntry & { id: string | null; postingId: string | null };

function trackedAs(entry: Entry | undefined): Tracked | null {
  if (entry?.postingId != null) {
    return { kind: "posting", id: entry.postingId };
  }
  return entry?.id != null ? { kind: "outside", id: entry.id } : null;
}

/**
 * Stores stages of one job in order, in the caller's transaction. A job that
 * only the public list has becomes a tracked one with its first stage. With
 * "expected", nothing is stored when the job is no longer in that state.
 */
export async function storeStages(
  query: Query,
  postingId: string,
  steps: readonly StageState[],
  expected: StageState | null,
): Promise<SetStageOutcome> {
  const outside = outsideJobId(postingId);
  const entryId = listEntryId(postingId);
  let job: Tracked | null =
    outside === null ? { kind: "posting", id: postingId } : { kind: "outside", id: outside };
  let entry: Entry | undefined;
  if (entryId !== null) {
    [entry] = await query<Entry>(LIST_ENTRY, [entryId]);
    if (entry === undefined) {
      return { state: "unknown_posting" };
    }
    job = trackedAs(entry);
  }
  const before = job === null ? stateOf("cleared", null) : await stateIn(query, job);
  if (before === undefined) {
    return { state: "unknown_posting" };
  }
  if (expected !== null && (before.stage !== expected.stage || before.appliedOn !== expected.appliedOn)) {
    return { state: "changed_since", now: before };
  }
  const first = steps.find((step) => step.stage !== "cleared");
  if (job === null && entry !== undefined && entryId !== null && first !== undefined) {
    const id = await addOne(query, jobFromEntry(entry, first), null, "simplify");
    job =
      id !== undefined
        ? { kind: "outside", id }
        : // Two clicks at once: the other one's row, now that it is there.
          trackedAs((await query<Entry>(LIST_ENTRY, [entryId]))[0]);
  }
  if (job === null) {
    return { state: "unchanged", before, after: before };
  }
  let stored = 0;
  for (const { stage, appliedOn } of steps) {
    const statement = job.kind === "posting" ? SET_STAGE : SET_OUTSIDE_STAGE;
    stored += (await query<{ id: string }>(statement, [job.id, stage, appliedOn])).length;
  }
  const after = (await stateIn(query, job)) ?? before;
  return { state: stored > 0 ? "saved" : "unchanged", before, after };
}

// ---- Jobs from elsewhere ----

// The jobs of earlier imports with these keys, and each one's stage now.
const STORED_JOBS = `
select
    j.source_key as key, j.outside_job_id::text as id, j.posting_id as "postingId",
    coalesce(case when j.posting_id is null then s.status else o.status end, 'cleared') as stage
from job_ledger.outside_jobs j
left join job_ledger.current_outside_status s on s.outside_job_id = j.outside_job_id
left join job_ledger.current_owner_status o on o.posting_id = j.posting_id
where j.source = $2 and j.source_key = any($1::text[])`;

// Open postings of the companies in a list, but for those a job already names.
const CANDIDATES = `
select
    p.posting_id as "postingId", b.company_name as company, p.title,
    coalesce(s.status, 'cleared') as stage
from job_ledger.open_postings p
join job_ledger.boards b on b.board_id = p.board_id
left join job_ledger.current_owner_status s on s.posting_id = p.posting_id
where b.company_name = any($1::text[])
    and not exists (
        select 1 from job_ledger.outside_jobs j where j.posting_id = p.posting_id)
order by p.posting_id`;

const COMPANY_NAMES = `select distinct b.company_name as name from job_ledger.boards b order by 1`;

const ADD_JOBS = `
insert into job_ledger.outside_jobs
    (source, source_key, company, title, location, url, note, posting_id)
select $2, j.key, j.company, j.title, j.location, j.url, j.note, j."postingId"
from jsonb_to_recordset($1::jsonb) as j(
    key text, company text, title text, location text, url text, note text, "postingId" text)
on conflict do nothing
returning source_key as key, outside_job_id::text as id`;

const ADD_OUTSIDE_STAGES = `
insert into job_ledger.outside_status (outside_job_id, status, applied_on)
select j.id::bigint, j.stage, j."appliedOn"::date
from jsonb_to_recordset($1::jsonb) as j(id text, stage text, "appliedOn" text)`;

const ADD_POSTING_STAGES = `
insert into job_ledger.owner_status (posting_id, status, applied_on)
select j.id, j.stage, j."appliedOn"::date
from jsonb_to_recordset($1::jsonb) as j(id text, stage text, "appliedOn" text)`;

interface StageRow {
  id: string;
  stage: Stage;
  appliedOn: string | null;
}

/** Where a job of outside_jobs came from. */
type JobSource = "simplify" | "added";

/** The plan of an import, and the ID of each job already stored, by key. */
async function planned(
  query: Query,
  jobs: readonly OutsideJob[],
  source: JobSource,
): Promise<{ plan: PlannedJob[]; ids: Map<string, string> }> {
  const stored = await query<StoredJob & { id: string }>(STORED_JOBS, [
    jobs.map((job) => job.key),
    source,
  ]);
  const wanted = new Set(jobs.flatMap((job) => companyKeys(job.company)));
  const names = (await query<{ name: string }>(COMPANY_NAMES))
    .map((row) => row.name)
    .filter((name) => companyKeys(name).some((key) => wanted.has(key)));
  const candidates = await query<Candidate>(CANDIDATES, [names]);
  return {
    plan: planImport(jobs, stored, candidates),
    ids: new Map(stored.map((job) => [job.key, job.id])),
  };
}

/**
 * The rows that say a job's stage: the day of the application first, then a
 * later stage, so that the latest row is the current stage.
 */
function stageRows(
  id: string,
  job: Pick<OutsideJob, "stage" | "appliedOn">,
): { day: StageRow[]; now: StageRow } {
  return {
    day:
      job.appliedOn !== null && job.stage !== "applied"
        ? [{ id, stage: "applied", appliedOn: job.appliedOn }]
        : [],
    now: { id, stage: job.stage, appliedOn: job.stage === "applied" ? job.appliedOn : null },
  };
}

/** Stores one new job; undefined when another request stored it a moment ago. */
async function addOne(
  query: Query,
  job: OutsideJob & { note?: string | null },
  postingId: string | null,
  source: JobSource,
): Promise<string | undefined> {
  const rows = JSON.stringify([{ ...job, postingId }]);
  const [row] = await query<{ id: string }>(ADD_JOBS, [rows, source]);
  return row?.id;
}

/** What importing these jobs would store, storing nothing. */
export async function planJobs(query: Query, jobs: readonly OutsideJob[]): Promise<PlannedJob[]> {
  return (await planned(query, jobs, "simplify")).plan;
}

/** Stores them, by the same plan, and says what it stored. */
export async function importJobs(query: Query, jobs: readonly OutsideJob[]): Promise<PlannedJob[]> {
  const { plan, ids } = await planned(query, jobs, "simplify");
  const added = plan.filter((job) => job.change === "add");
  const rows = added.map((job) => ({ ...job, postingId: job.posting?.postingId ?? null }));
  const stored = await query<{ key: string; id: string }>(ADD_JOBS, [
    JSON.stringify(rows),
    "simplify",
  ]);
  for (const row of stored) {
    ids.set(row.key, row.id);
  }
  const outside: StageRow[][] = [[], []];
  const postings: StageRow[][] = [[], []];
  for (const job of plan) {
    const id = ids.get(job.key);
    // No ID: another import stored the job a moment ago, with its stages.
    if (job.change === "none" || id === undefined) {
      continue;
    }
    if (job.posting !== null && !givesWay(job.posting.stage, job.stage)) {
      continue;
    }
    const { day, now } = stageRows(job.posting?.postingId ?? id, job);
    const [first, later] = job.posting === null ? outside : postings;
    first?.push(...day);
    later?.push(now);
  }
  for (const each of outside) {
    await query(ADD_OUTSIDE_STAGES, [JSON.stringify(each)]);
  }
  for (const each of postings) {
    await query(ADD_POSTING_STAGES, [JSON.stringify(each)]);
  }
  return plan;
}

/** Stores a job the owner typed in, already checked, unless it is here. */
export async function addJob(query: Query, job: AddedJob): Promise<AddJobOutcome> {
  const already = (each: { company: string; title: string; stage: Stage }): AddJobOutcome => ({
    state: "already",
    company: each.company,
    title: each.title,
    stage: each.stage,
  });
  const twin = (await readApplications(query)).find((each) => sameJob(job, each));
  if (twin !== undefined) {
    return already(twin);
  }
  const { plan, ids } = await planned(query, [job], "added");
  const posting = plan[0]?.posting ?? null;
  if (posting !== null && posting.stage !== "cleared") {
    return already({ ...posting, company: job.company });
  }
  // A job taken off the page earlier has its row still; its stage is new.
  const id = ids.get(job.key) ?? (await addOne(query, job, posting?.postingId ?? null, "added"));
  if (id === undefined) {
    return already(job);
  }
  const { day, now } = stageRows(posting?.postingId ?? id, job);
  const statement = posting === null ? ADD_OUTSIDE_STAGES : ADD_POSTING_STAGES;
  for (const row of [...day, now]) {
    await query(statement, [JSON.stringify([row])]);
  }
  return { state: "added" };
}
