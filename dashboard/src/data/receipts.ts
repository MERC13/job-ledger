// One run's receipts: its coverage, its spending and its miss rate (SPEC.md, 6.1, 6.2 and 6.5).
import "server-only";

import { DAY_MS } from "../rules/schedule";
import { boardProblems, type BoardProblem, type Coverage } from "./coverage";
import { strings, type Query } from "./db";
import type { Run } from "./runs";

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
  /**
   * Every purpose's calls started in the 31 days before now. The daily run counts the same ones
   * (WINDOW), or fewer after its budget's start date (SPEC A146), which only GitHub holds.
   */
  window: { allUsd: string; matchingUsd: string; calls: number; since: Date };
  monthToDate: { allUsd: string; since: Date };
  matcherVersions: MatcherVersion[];
  /** Null when the run did not compare its boards with a public list. */
  missRate: MissRate | null;
}

/** The spending window of A48, as in budget.WINDOW. */
export const WINDOW_DAYS = 31;

const RUN_TOTALS = `
select
    t.run_id::text as "runId", t.started_at as "startedAt", t.finished_at as "finishedAt",
    t.status, t.triggered_by as "triggeredBy", t.requests_sent as "requestsSent",
    t.boards_listed as "boardsListed", t.boards_recorded::int as "boardsRecorded",
    t.boards_checked::int as "boardsChecked", t.boards_not_modified::int as "boardsNotModified",
    t.boards_recent::int as "boardsRecent", t.boards_failed::int as "boardsFailed",
    t.boards_skipped::int as "boardsSkipped", t.boards_not_covered::int as "boardsNotCovered",
    t.postings_seen::bigint::text as "postingsSeen", t.postings_new::bigint::text as "postingsNew",
    t.postings_backlog::bigint::text as "postingsBacklog",
    t.postings_changed::bigint::text as "postingsChanged",
    t.postings_closed::bigint::text as "postingsClosed",
    t.postings_reopened::bigint::text as "postingsReopened"
from job_ledger.run_totals t
where t.run_id = $1`;

// Boards that only the public list named (SPEC A5). No row for a run without any.
const REVEALED = `
select
    boards_revealed as boards, boards_recorded::int as "boardsRecorded",
    boards_checked::int as "boardsChecked", boards_not_modified::int as "boardsNotModified",
    boards_recent::int as "boardsRecent", boards_failed::int as "boardsFailed",
    boards_skipped::int as "boardsSkipped", postings_seen::int as "postingsStored",
    postings_not_stored::int as "postingsNotStored", postings_new::int as "postingsNew",
    postings_backlog::int as "postingsBacklog", postings_changed::int as "postingsChanged",
    postings_closed::int as "postingsClosed", postings_reopened::int as "postingsReopened"
from job_ledger.revealed_totals
where run_id = $1 and boards_revealed > 0`;

const COMPANY_STATES = `
select coverage, count(*)::int as count
from job_ledger.company_coverage
where run_id = $1
group by coverage`;

const WARNINGS = `
select c.name as company, b.ats, b.token, f.warnings
from job_ledger.board_fetches f
join job_ledger.boards b on b.board_id = f.board_id
join job_ledger.companies c on c.company_id = f.company_id
where f.run_id = $1 and not f.revealed
    and jsonb_typeof(f.warnings) = 'array' and jsonb_array_length(f.warnings) > 0
order by c.name, b.ats, b.token`;

const DECISIONS_WRITTEN = `
select outcome, decided_by as "decidedBy", count(*)::int as count
from job_ledger.decisions
where run_id = $1
group by outcome, decided_by
order by outcome, decided_by nulls first`;

const NOT_DECIDED_IN_RUN = `
select not_decided_cause as cause, count(*)::int as count
from job_ledger.decisions
where run_id = $1 and outcome = 'not_decided'
group by not_decided_cause
order by count(*) desc, not_decided_cause`;

// Section 6.5 per purpose: an open call counts at its reserve.
const SPENDING = `
select
    purpose, count(*)::int as calls,
    count(*) filter (where finished_at is null)::int as "openCalls",
    coalesce(sum(input_tokens), 0)::bigint::text as "inputTokens",
    coalesce(sum(output_tokens), 0)::bigint::text as "outputTokens",
    coalesce(sum(cache_write_tokens), 0)::bigint::text as "cacheWriteTokens",
    coalesce(sum(cache_read_tokens), 0)::bigint::text as "cacheReadTokens",
    coalesce(sum(coalesce(cost_usd, reserved_usd)), 0)::text as "costUsd",
    count(*) filter (where stop_reason = 'refusal' or refusal_category is not null)::int
        as refusals,
    count(*) filter (where stop_reason = 'max_tokens')::int as "cutOff"
from job_ledger.api_calls
where run_id = $1
group by purpose
order by purpose`;

const SPENDING_ERRORS = `
select purpose, error_kind as kind, count(*)::int as count
from job_ledger.api_calls
where run_id = $1 and error_kind is not null
group by purpose, error_kind
order by purpose, error_kind`;

// The same sums as _SPENDING in src/job_ledger/storage/decisions.py (A48), with
// the window's ends passed in.
const WINDOW = `
select
    coalesce(sum(coalesce(cost_usd, reserved_usd)) filter (where started_at > $1), 0)::text
        as "allUsd",
    coalesce(
        sum(coalesce(cost_usd, reserved_usd))
            filter (where started_at > $1 and purpose = 'matching'),
        0
    )::text as "matchingUsd",
    count(*) filter (where started_at > $1)::int as calls,
    coalesce(sum(coalesce(cost_usd, reserved_usd)) filter (where started_at >= $2), 0)::text
        as "monthUsd"
from job_ledger.api_calls
where started_at > $1 or started_at >= $2`;

const MATCHER_VERSIONS = `
select
    m.matcher_version as "matcherVersion", m.model, m.effort,
    m.profile_fingerprint as "profileFingerprint", m.first_used_at as "firstUsedAt"
from job_ledger.matcher_versions m
where m.matcher_version in (select d.matcher_version from job_ledger.decisions d where d.run_id = $1)
order by m.first_used_at, m.matcher_version`;

const MISS_RATE = `
select
    s.computed_at as "computedAt", s.list_error as "listError", s.status,
    s.entries_listed as "entriesListed", s.entries_in_reach as "entriesInReach",
    s.entries_outside as "entriesOutside", s.outside_in_scope as "outsideInScope",
    s.entries_unlinked as "entriesUnlinked", s.entries_malformed as "entriesMalformed",
    s.window_start as "windowStart", s.n1 as "foundByFeeds", s.n2 as "foundByList",
    s.m as "foundByBoth", s.not_on_board as "notOnBoard", s.missed,
    s.missed_boards as "missedBoards", s.total, s.total_low as "totalLow",
    s.total_high as "totalHigh", s.missed_by_feeds as "missedByFeeds",
    s.missed_by_feeds_low as "missedByFeedsLow", s.missed_by_feeds_high as "missedByFeedsHigh",
    s.missed_by_both as "missedByBoth"
from job_ledger.miss_rate_snapshots s
where s.run_id = $1`;

type Counts = NonNullable<MissRate["counts"]>;

type Figures = NonNullable<MissRate["figures"]>;

type SnapshotRow = Pick<MissRate, "computedAt" | "listError" | "status"> & Counts & Figures & Record<string, unknown>;

/** A stored snapshot: the counts only when the list was read, the figures only with enough data. */
function missRateOf(row: SnapshotRow): MissRate {
  const { computedAt, listError, status } = row;
  return {
    computedAt,
    listError,
    status,
    counts:
      status === null
        ? null
        : {
            entriesListed: row.entriesListed,
            entriesInReach: row.entriesInReach,
            entriesOutside: row.entriesOutside,
            outsideInScope: row.outsideInScope,
            entriesUnlinked: row.entriesUnlinked,
            entriesMalformed: row.entriesMalformed,
            windowStart: row.windowStart,
            foundByFeeds: row.foundByFeeds,
            foundByList: row.foundByList,
            foundByBoth: row.foundByBoth,
            notOnBoard: row.notOnBoard,
            missed: row.missed,
            missedBoards: row.missedBoards,
          },
    figures:
      status !== "estimated"
        ? null
        : {
            total: row.total,
            totalLow: row.totalLow,
            totalHigh: row.totalHigh,
            missedByFeeds: row.missedByFeeds,
            missedByFeedsLow: row.missedByFeedsLow,
            missedByFeedsHigh: row.missedByFeedsHigh,
            missedByBoth: row.missedByBoth,
          },
  };
}

function monthStart(at: Date): Date {
  return new Date(Date.UTC(at.getUTCFullYear(), at.getUTCMonth(), 1));
}

type TotalsRow = Run & Omit<RunTotals, "run"> & Record<string, unknown>;

async function readTotals(query: Query, runId: string): Promise<RunTotals | null> {
  const [row] = await query<TotalsRow>(RUN_TOTALS, [runId]);
  if (row === undefined) {
    return null;
  }
  return {
    run: {
      runId: row.runId,
      startedAt: row.startedAt,
      finishedAt: row.finishedAt,
      status: row.status,
      triggeredBy: row.triggeredBy,
    },
    boardsListed: Number(row.boardsListed),
    boardsRecorded: row.boardsRecorded,
    boardsChecked: row.boardsChecked,
    boardsNotModified: row.boardsNotModified,
    boardsRecent: row.boardsRecent,
    boardsFailed: row.boardsFailed,
    boardsSkipped: row.boardsSkipped,
    boardsNotCovered: row.boardsNotCovered,
    postingsSeen: Number(row.postingsSeen),
    postingsNew: Number(row.postingsNew),
    postingsBacklog: Number(row.postingsBacklog),
    postingsChanged: Number(row.postingsChanged),
    postingsClosed: Number(row.postingsClosed),
    postingsReopened: Number(row.postingsReopened),
    requestsSent: Number(row.requestsSent),
  };
}

/** A run's calls to Claude, by what they were for. */
async function readSpending(query: Query, runId: string): Promise<PurposeSpending[]> {
  const errors = await query<{ purpose: string; kind: string; count: number }>(
    SPENDING_ERRORS,
    [runId],
  );
  return (
    await query<Record<string, string | number>>(SPENDING, [runId])
  ).map<PurposeSpending>((item) => ({
    purpose: String(item.purpose),
    calls: Number(item.calls),
    openCalls: Number(item.openCalls),
    inputTokens: Number(item.inputTokens),
    outputTokens: Number(item.outputTokens),
    cacheWriteTokens: Number(item.cacheWriteTokens),
    cacheReadTokens: Number(item.cacheReadTokens),
    costUsd: String(item.costUsd),
    refusals: Number(item.refusals),
    cutOff: Number(item.cutOff),
    errors: errors
      .filter((error) => error.purpose === item.purpose)
      .map(({ kind, count }) => ({ kind, count })),
  }));
}

/** Null when the run does not exist. */
export async function readReceipts(
  query: Query,
  runId: string,
  now: Date,
): Promise<ReceiptsData | null> {
  const since = new Date(now.getTime() - WINDOW_DAYS * DAY_MS);
  const month = monthStart(now);
  const totals = await readTotals(query, runId);
  if (totals === null) {
    return null;
  }
  const [revealed] = await query<RevealedTotals>(REVEALED, [runId]);
  const companyStates = await query<{ coverage: Coverage; count: number }>(COMPANY_STATES, [
    runId,
  ]);
  const problems = await boardProblems(query, runId);
  const warnings = (await query<BoardWarning>(WARNINGS, [runId])).map((item) => ({
    ...item,
    warnings: strings(item.warnings),
  }));
  const decisionsWritten = await query<{
    outcome: string;
    decidedBy: string | null;
    count: number;
  }>(DECISIONS_WRITTEN, [runId]);
  const notDecided = await query<{ cause: string; count: number }>(NOT_DECIDED_IN_RUN, [
    runId,
  ]);
  const spending = await readSpending(query, runId);
  const [window] = await query<{
    allUsd: string;
    matchingUsd: string;
    calls: number;
    monthUsd: string;
  }>(WINDOW, [since, month]);
  const matcherVersions = await query<MatcherVersion>(MATCHER_VERSIONS, [runId]);
  const [snapshot] = await query<SnapshotRow>(MISS_RATE, [runId]);
  return {
    totals,
    revealed: revealed ?? null,
    companyStates,
    problems,
    warnings,
    decisionsWritten,
    notDecided,
    spending,
    window: {
      allUsd: window?.allUsd ?? "0",
      matchingUsd: window?.matchingUsd ?? "0",
      calls: window?.calls ?? 0,
      since,
    },
    monthToDate: { allUsd: window?.monthUsd ?? "0", since: month },
    matcherVersions,
    missRate: snapshot === undefined ? null : missRateOf(snapshot),
  };
}
