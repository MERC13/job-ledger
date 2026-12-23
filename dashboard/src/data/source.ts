// What the pages read, apart from where it comes from. The real dashboard
// reads PostgreSQL (pg-source.ts).

import type { ListedQuery } from "../rules/listed";
import type { AddedJob, OutsideJob, PlannedJob } from "../rules/outside";
import type { StageChange, StageState } from "../rules/stages";
import type {
  AddJobOutcome,
  CompaniesData,
  DecisionPage,
  DecisionQuery,
  Freshness,
  ListedPage,
  PostingData,
  ReceiptsData,
  Run,
  SetStageOutcome,
  TodayData,
  TrackedPosting,
} from "./types";

export interface DashboardSource {
  /** For the banner on every page: the newest complete run and the newest run. */
  freshness(): Promise<Freshness>;
  /** Everything the Today page shows, as of now. */
  today(now: Date): Promise<TodayData>;
  /** One page of decisions, newest first. */
  decisions(query: DecisionQuery): Promise<DecisionPage>;
  /** The newest runs, for choosing a receipt. */
  recentRuns(limit: number): Promise<Run[]>;
  /** One run's receipts (sections 6.1 and 6.5); null when the run does not exist. */
  receipts(runId: string, now: Date): Promise<ReceiptsData | null>;
  /** One day's coverage per company; the newest day with a complete run when day is null. */
  companies(day: string | null): Promise<CompaniesData>;
  /** One posting with its history; null when no posting has the ID. */
  posting(postingId: string): Promise<PostingData | null>;
  /** Every job with a stage, found here or elsewhere, the latest change first. */
  applications(): Promise<TrackedPosting[]>;
  /** Stores a new stage, already checked (A123). */
  setStage(change: StageChange): Promise<SetStageOutcome>;
  /** Stores these stages in order, all or none, unless the job is no longer as "expected" (A138). */
  undoStage(postingId: string, steps: readonly StageState[], expected: StageState): Promise<SetStageOutcome>;
  /** What importing these jobs would store, storing nothing (A131). */
  planJobs(jobs: readonly OutsideJob[]): Promise<PlannedJob[]>;
  /** Stores them, by the same plan, and says what it stored. */
  importJobs(jobs: readonly OutsideJob[]): Promise<PlannedJob[]>;
  /** One page of the public list's jobs still to apply to, the newest first (A135). */
  listed(query: ListedQuery): Promise<ListedPage>;
  /** Stores a job the owner typed in, already checked, unless it is here (A137). */
  addJob(job: AddedJob): Promise<AddJobOutcome>;
}
