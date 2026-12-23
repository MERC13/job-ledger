// What the pages read, apart from where it comes from. The real dashboard
// reads PostgreSQL (pg-source.ts); the interview demo of milestone 9 is to
// read invented fixtures through the same interface (SPEC.md, A30).

import type { StageChange } from "../rules/stages";
import type {
  CompaniesData,
  DecisionPage,
  DecisionQuery,
  Freshness,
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
  /** Every posting with a stage, the latest change first. */
  applications(): Promise<TrackedPosting[]>;
  /** Stores a new stage, already checked; the one thing that is written (A123). */
  setStage(change: StageChange): Promise<SetStageOutcome>;
}
