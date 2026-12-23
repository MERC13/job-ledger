// The shapes the dashboard reads. Database IDs of type bigint stay strings,
// and money stays the decimal text PostgreSQL gives, so nothing is rounded
// before it is shown. Times are Date objects; the pages show them in UTC.

import type { Kind } from "../rules/listed";
import type { Stage } from "../rules/stages";

export type RunStatus = "running" | "complete" | "complete_with_errors" | "failed";

export type Coverage = "covered" | "partial" | "not_read" | "not_covered";

export interface Run {
  runId: string;
  startedAt: Date;
  finishedAt: Date | null;
  status: RunStatus;
  triggeredBy: string;
}

/** A board that was not read in a run: failed, or skipped. */
export interface BoardProblem {
  boardId: string;
  company: string;
  ats: string;
  token: string;
  outcome: string;
  errorKind: string | null;
  errorDetail: string | null;
  httpStatus: number | null;
}

export interface CompanyCoverage {
  companyId: string;
  name: string;
  coverage: Coverage;
  boardsListed: number;
  boardsChecked: number;
  boardsRecent: number;
  boardsFailed: number;
  boardsSkipped: number;
  boardsNotCovered: number;
}

/** A complete run and what it did not read. */
export interface DayRun {
  run: Run;
  failedBoards: BoardProblem[];
  skippedBoards: BoardProblem[];
  /** Every company of the run that is not covered: partly covered, not read or not covered. */
  companies: CompanyCoverage[];
}

/** Open postings without a current match or no-match; a null cause means no decision yet. */
export interface UndecidedCount {
  cause: string | null;
  count: number;
}

/** Claude's estimates for a match (SPEC 2.7): from 1 to 5, never a probability. */
export interface Rating {
  experience: number;
  experienceReason: string;
  chance: number;
  chanceReason: string;
  ratedAt: Date;
  /** False when the posting's content changed after it was rated. */
  isCurrent: boolean;
}

export interface ListedPosting {
  postingId: string;
  company: string;
  title: string;
  location: string | null;
  url: string | null;
  applyUrl: string | null;
  preferredLocation: boolean;
  termNotStated: boolean;
  notPubliclyListed: boolean;
  notDecidedCause: string | null;
  reason: string | null;
  /** The vendor's date or the first read, whichever is earlier. */
  postedAt: Date;
  firstSeenAt: Date;
  decidedAt: Date;
  /** "cleared" when the owner has set none. */
  stage: Stage;
}

/** An open match the owner has not applied to or put aside. */
export interface OpenMatch extends ListedPosting {
  rating: Rating | null;
}

/** A posting with a stage, open or closed. */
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

export interface ListedPage {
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
  lastChange: TrackedPosting | null;
}

/** A typed job is stored, or was there already. */
export type AddJobOutcome =
  | { state: "added" }
  | { state: "already"; company: string; title: string; stage: Stage };

export type SetStageOutcome = "saved" | "unchanged" | "unknown_posting";

export interface Freshness {
  /** When the newest complete (or complete with errors) run finished. */
  lastCompleteFinishedAt: Date | null;
  /** The newest run of any status. */
  latestRun: Run | null;
}

export interface TodayData {
  /** The newest complete run, with its gaps. */
  lastComplete: DayRun | null;
  /** The newest complete run that finished on the day before today (UTC). */
  previousDay: DayRun | null;
  latestRun: Run | null;
  undecided: UndecidedCount[];
  /** Open current matches still to apply to, the most recently posted first. */
  matches: OpenMatch[];
  /** Open current matches with a later stage; they are on the Applications page. */
  matchesInProgress: number;
  dismissedMatches: number;
  /** Every posting with a stage, by stage. */
  stageCounts: { stage: Stage; count: number }[];
  /** The posting whose stage was set last, if that was within a day. */
  lastChange: TrackedPosting | null;
  /** Every job applied to, for "you applied here" next to a match. */
  applied: TrackedPosting[];
  /** Software and AI/ML jobs posted within a week that only the public list has. */
  listedThisWeek: number;
  /** Postings that passed the rules but were not judged: counts by cause. */
  notJudgedCounts: UndecidedCount[];
  /** The 100 newest of them. */
  notJudged: ListedPosting[];
}

export const OUTCOMES = ["match", "no_match", "not_decided"] as const;
export const DECIDERS = ["rule", "model"] as const;
export const RULE_NAMES = ["not_a_student_role", "title_outside_roles", "outside_country"] as const;
export const CATEGORIES = [
  "fits",
  "role_type",
  "level",
  "location",
  "term",
  "eligibility",
  "other",
] as const;
// As in migration 0004 and decide.NOT_DECIDED_CAUSES.
export const CAUSES = [
  "cap_reached",
  "monthly_budget_reached",
  "matching_share_reached",
  "console_limit_reached",
  "no_api_credit",
  "model_refused",
  "output_cut_off",
  "output_invalid",
  "no_description",
  "api_unavailable",
  "time_limit_reached",
] as const;

export interface DecisionQuery {
  q: string | null;
  outcome: (typeof OUTCOMES)[number] | null;
  decidedBy: (typeof DECIDERS)[number] | null;
  rule: (typeof RULE_NAMES)[number] | null;
  cause: (typeof CAUSES)[number] | null;
  category: (typeof CATEGORIES)[number] | null;
  runId: string | null;
  currentOnly: boolean;
  /** Only decisions of open postings on listed boards, as daily_list holds them. */
  openOnly: boolean;
  page: number;
}

export interface DecisionRow {
  decisionId: string;
  postingId: string;
  runId: string;
  decidedAt: Date;
  matcherVersion: string;
  outcome: string;
  decidedBy: string | null;
  ruleName: string | null;
  reasonCategory: string | null;
  reason: string | null;
  notDecidedCause: string | null;
  tags: string[];
  title: string;
  company: string;
  isCurrent: boolean;
}

export interface DecisionPage {
  rows: DecisionRow[];
  total: number;
  page: number;
  pageSize: number;
}

export interface RunTotals {
  run: Run;
  boardsListed: number;
  boardsRecorded: number;
  boardsChecked: number;
  boardsNotModified: number;
  boardsRecent: number;
  boardsFailed: number;
  boardsSkipped: number;
  boardsNotCovered: number;
  postingsSeen: number;
  postingsNew: number;
  postingsBacklog: number;
  postingsChanged: number;
  postingsClosed: number;
  postingsReopened: number;
  requestsSent: number;
}

/** What a run read of the boards that only the public list named (SPEC A5). */
export interface RevealedTotals {
  boards: number;
  boardsRecorded: number;
  boardsChecked: number;
  boardsNotModified: number;
  boardsRecent: number;
  boardsFailed: number;
  boardsSkipped: number;
  /** The postings stored and followed; the free rules reject the others. */
  postingsStored: number;
  postingsNotStored: number;
  postingsNew: number;
  postingsBacklog: number;
  postingsChanged: number;
  postingsClosed: number;
  postingsReopened: number;
}

export interface BoardWarning {
  company: string;
  ats: string;
  token: string;
  warnings: string[];
}

export interface PurposeSpending {
  purpose: string;
  calls: number;
  openCalls: number;
  inputTokens: number;
  outputTokens: number;
  cacheWriteTokens: number;
  cacheReadTokens: number;
  /** Each call at its cost, or at its reserve while it is open. */
  costUsd: string;
  refusals: number;
  cutOff: number;
  errors: { kind: string; count: number }[];
}

export interface MatcherVersion {
  matcherVersion: string;
  model: string;
  effort: string;
  profileFingerprint: string;
  firstUsedAt: Date;
}

/** A run's comparison with the public list and its estimate (section 6.2). */
export interface MissRate {
  computedAt: Date;
  /** Why the list could not be read; null when it was. */
  listError: string | null;
  /** Null when the list could not be read. */
  counts: {
    entriesListed: number;
    entriesInReach: number;
    entriesOutside: number;
    outsideInScope: number;
    entriesUnlinked: number;
    entriesMalformed: number;
    windowStart: Date;
    foundByFeeds: number;
    foundByList: number;
    foundByBoth: number;
    notOnBoard: number;
    missed: number;
    missedBoards: number;
  } | null;
  status: "estimated" | "not_enough_data" | "not_estimable" | null;
  /** Null unless the status is "estimated". Shares run from 0 to 1. */
  figures: {
    total: number;
    totalLow: number;
    totalHigh: number;
    missedByFeeds: number;
    missedByFeedsLow: number;
    missedByFeedsHigh: number;
    missedByBoth: number;
  } | null;
}

export interface ReceiptsData {
  totals: RunTotals;
  /** Null when the run read no such board. */
  revealed: RevealedTotals | null;
  companyStates: { coverage: Coverage; count: number }[];
  problems: BoardProblem[];
  warnings: BoardWarning[];
  decisionsWritten: { outcome: string; decidedBy: string | null; count: number }[];
  notDecided: { cause: string; count: number }[];
  spending: PurposeSpending[];
  /** Every purpose's calls started in the 31 days before now, as in store._SPENDING. */
  window: { allUsd: string; matchingUsd: string; calls: number; since: Date };
  monthToDate: { allUsd: string; since: Date };
  matcherVersions: MatcherVersion[];
  /** Null when the run did not compare its boards with a public list. */
  missRate: MissRate | null;
}

export interface CompaniesData {
  day: string | null;
  run: Run | null;
  companies: CompanyCoverage[];
  /** The newest day with a complete run, the default day. */
  latestDay: string | null;
}

export interface PostingRecord {
  postingId: string;
  boardId: string;
  ats: string;
  token: string;
  company: string;
  boardListed: boolean;
  /** Only the public list named the board; the owner's list does not. */
  boardRevealed: boolean;
  externalId: string;
  groupKey: string | null;
  title: string;
  url: string | null;
  applyUrl: string | null;
  location: string | null;
  locations: unknown;
  country: string | null;
  workplaceType: string | null;
  employmentType: string | null;
  department: string | null;
  team: string | null;
  compensation: string | null;
  descriptionText: string;
  isListed: boolean;
  vendorDate: Date | null;
  contentHash: string;
  status: string;
  firstSeenAt: Date;
  lastSeenAt: Date;
  closedAt: Date | null;
  firstSeenRunId: string;
  lastSeenRunId: string;
  textClearedAt: Date | null;
}

export interface PostingDecision {
  decisionId: string;
  runId: string;
  decidedAt: Date;
  matcherVersion: string;
  outcome: string;
  decidedBy: string | null;
  ruleName: string | null;
  reasonCategory: string | null;
  reason: string | null;
  notDecidedCause: string | null;
  tags: string[];
  call: {
    model: string;
    inputTokens: number;
    outputTokens: number;
    cacheWriteTokens: number;
    cacheReadTokens: number;
    costUsd: string | null;
    reservedUsd: string;
    stopReason: string | null;
    errorKind: string | null;
  } | null;
}

export interface PostingEvent {
  eventId: string;
  runId: string;
  eventType: string;
  occurredAt: Date;
  backlog: boolean;
}

export interface OwnerStatusRow {
  ownerStatusId: string;
  status: Stage;
  appliedOn: string | null;
  reason: string | null;
  recordedAt: Date;
}

export interface PostingData {
  posting: PostingRecord;
  decisions: PostingDecision[];
  events: PostingEvent[];
  /** Newest first. */
  ownerStatuses: OwnerStatusRow[];
  /** As TrackedPosting.appliedOn. */
  appliedOn: string | null;
  rating: Rating | null;
}
