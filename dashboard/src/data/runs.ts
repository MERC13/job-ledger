// The daily runs: the newest ones, and the one that finished on a day.
import "server-only";

import { DAY_MS, dayStart } from "../rules/schedule";
import type { Query } from "./db";

export type RunStatus = "running" | "complete" | "complete_with_errors" | "failed";

export interface Run {
  runId: string;
  startedAt: Date;
  finishedAt: Date | null;
  status: RunStatus;
  triggeredBy: string;
}

export interface Freshness {
  /** When the newest complete (or complete with errors) run finished. */
  lastCompleteFinishedAt: Date | null;
  /** The newest run of any status. */
  latestRun: Run | null;
}

const OK = `('complete', 'complete_with_errors')`;

const RUN = `
    r.run_id::text as "runId", r.started_at as "startedAt", r.finished_at as "finishedAt",
    r.status, r.triggered_by as "triggeredBy"`;

const LAST_COMPLETE = `
select ${RUN}
from job_ledger.runs r
where r.status in ${OK} and r.finished_at is not null
order by r.finished_at desc, r.run_id desc
limit 1`;

const COMPLETE_BETWEEN = `
select ${RUN}
from job_ledger.runs r
where r.status in ${OK} and r.finished_at >= $1 and r.finished_at < $2
order by r.finished_at desc, r.run_id desc
limit 1`;

const LATEST_RUN = `
select ${RUN}
from job_ledger.runs r
order by r.started_at desc, r.run_id desc
limit 1`;

const RECENT_RUNS = `
select ${RUN}
from job_ledger.runs r
order by r.started_at desc, r.run_id desc
limit $1`;

const NEWEST_COMPLETE_FINISH = `
select max(finished_at) as finished
from job_ledger.runs
where status in ${OK}`;

/** The newest complete (or complete with errors) run. */
export async function lastCompleteRun(query: Query): Promise<Run | undefined> {
  return (await query<Run>(LAST_COMPLETE))[0];
}

/** The newest complete run that finished on a day (UTC). */
export async function completeRunOn(query: Query, day: string): Promise<Run | undefined> {
  const start = dayStart(day);
  // Not the start of the next day by name: the last day a page accepts has none.
  const end = new Date(start.getTime() + DAY_MS);
  return (await query<Run>(COMPLETE_BETWEEN, [start, end]))[0];
}

/** The newest run of any status. */
export async function latestRun(query: Query): Promise<Run | null> {
  return (await query<Run>(LATEST_RUN))[0] ?? null;
}

/** When the newest complete run finished. */
export async function newestFinish(query: Query): Promise<Date | null> {
  return (await query<{ finished: Date | null }>(NEWEST_COMPLETE_FINISH))[0]?.finished ?? null;
}

export async function readFreshness(query: Query): Promise<Freshness> {
  return { lastCompleteFinishedAt: await newestFinish(query), latestRun: await latestRun(query) };
}

export function readRecentRuns(query: Query, limit: number): Promise<Run[]> {
  return query<Run>(RECENT_RUNS, [limit]);
}
