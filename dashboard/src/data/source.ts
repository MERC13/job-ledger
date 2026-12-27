// Everything a page can ask of the database, and everything it can store. Each
// call is one transaction as job_ledger_dashboard (db.ts); the queries are in
// the file of the page they are for. A new page is a file here with its types
// and its read function, and a line below.
//
// IDs of type bigint stay strings, and money stays the decimal text PostgreSQL
// gives, so nothing is rounded before it is shown. Times are Date objects.
import "server-only";

import type { DecisionQuery } from "../rules/decisions";
import type { AddedJob, OutsideJob } from "../rules/outside";
import type { NoteChange } from "../rules/notes";
import type { ListedQuery } from "../rules/public-list";
import type { PlannedJob } from "../rules/same-job";
import type { StageChange, StageState } from "../rules/stages";
import { readApplications, type TrackedPosting } from "./applications";
import { readCompanies, type CompaniesData } from "./coverage";
import { withSnapshot, withWrite, type Query } from "./db";
import { readDecisions, type DecisionPage } from "./decisions";
import { readPosting, type PostingData } from "./posting";
import { readPublicList, type PublicListPage } from "./public-list";
import { readReceipts, type ReceiptsData } from "./receipts";
import { readFreshness, readRecentRuns, type Freshness, type Run } from "./runs";
import type { ConnectionSettings } from "./settings";
import { readToday, type TodayData } from "./today";
import {
  addJob,
  importJobs,
  planJobs,
  storeNote,
  storeStages,
  type AddJobOutcome,
  type SetNoteOutcome,
  type SetStageOutcome,
} from "./writes";

export class Source {
  constructor(
    private readonly key: string,
    private readonly settings: ConnectionSettings,
  ) {}

  private read<T>(work: (query: Query) => Promise<T>): Promise<T> {
    return withSnapshot(this.key, this.settings, work);
  }

  private write<T>(work: (query: Query) => Promise<T>): Promise<T> {
    return withWrite(this.key, this.settings, work);
  }

  /** For the banner on every page: the newest complete run and the newest run. */
  freshness(): Promise<Freshness> {
    return this.read(readFreshness);
  }

  /** Everything the Apply next page shows, as of now. */
  today(now: Date): Promise<TodayData> {
    return this.read((query) => readToday(query, now));
  }

  /** Every job with a stage, found here or elsewhere, the latest change first. */
  applications(): Promise<TrackedPosting[]> {
    return this.read(readApplications);
  }

  /** One page of the public list's jobs still to apply to, the newest first (A135). */
  publicList(listedQuery: ListedQuery): Promise<PublicListPage> {
    return this.read((query) => readPublicList(query, listedQuery));
  }

  /** One page of decisions, newest first. */
  decisions(decisionQuery: DecisionQuery): Promise<DecisionPage> {
    return this.read((query) => readDecisions(query, decisionQuery));
  }

  /** One day's coverage per company; the newest day with a complete run when day is null. */
  companies(day: string | null): Promise<CompaniesData> {
    return this.read((query) => readCompanies(query, day));
  }

  /** The newest runs, for choosing a receipt. */
  recentRuns(limit: number): Promise<Run[]> {
    return this.read((query) => readRecentRuns(query, limit));
  }

  /** One run's receipts; null when the run does not exist. */
  receipts(runId: string, now: Date): Promise<ReceiptsData | null> {
    return this.read((query) => readReceipts(query, runId, now));
  }

  /** One posting with its history; null when no posting has the ID. */
  posting(postingId: string): Promise<PostingData | null> {
    return this.read((query) => readPosting(query, postingId));
  }

  /** What importing these jobs would store, storing nothing (A131). */
  planJobs(jobs: readonly OutsideJob[]): Promise<PlannedJob[]> {
    return this.read((query) => planJobs(query, jobs));
  }

  /** Stores them, by the same plan, and says what it stored. */
  importJobs(jobs: readonly OutsideJob[]): Promise<PlannedJob[]> {
    return this.write((query) => importJobs(query, jobs));
  }

  /** Stores a job the owner typed in, already checked, unless it is here (A137). */
  addJob(job: AddedJob): Promise<AddJobOutcome> {
    return this.write((query) => addJob(query, job));
  }

  /** Stores a new stage, already checked (A123). */
  setStage({ postingId, stage, appliedOn }: StageChange): Promise<SetStageOutcome> {
    return this.write((query) => storeStages(query, postingId, [{ stage, appliedOn }], null));
  }

  /** Stores the owner's note on a job, already checked; an empty one takes it away (A145). */
  setNote({ postingId, note }: NoteChange): Promise<SetNoteOutcome> {
    return this.write((query) => storeNote(query, postingId, note));
  }

  /** Stores these stages in order, all or none, unless the job has changed since (A138). */
  undoStage(
    postingId: string,
    steps: readonly StageState[],
    expected: StageState,
  ): Promise<SetStageOutcome> {
    return this.write((query) => storeStages(query, postingId, steps, expected));
  }
}

/** What a page or a Server Function can ask, of the database or of the demo (demo.ts). */
export type SourceApi = Pick<Source, keyof Source>;
