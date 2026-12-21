// Today's verdict (SPEC.md 2.6, A76 to A79): a pure function of the clock and
// what the database holds, so every branch is tested with a fixed clock.

import type { BoardProblem, CompanyCoverage, DayRun, Run, UndecidedCount } from "../data/types";
import { addDays, cutoffAt, utcDay } from "./schedule";

export type VerdictKind = "complete" | "complete_with_gaps" | "no_complete_run";

export type Gap =
  | { kind: "failed_boards"; boards: BoardProblem[] }
  | { kind: "skipped_boards"; boards: BoardProblem[] }
  | { kind: "companies_partly_covered"; companies: CompanyCoverage[] }
  | { kind: "companies_not_read"; companies: CompanyCoverage[] }
  | { kind: "postings_not_decided"; total: number; counts: UndecidedCount[] };

export interface VerdictInput {
  now: Date;
  /** The newest complete or complete-with-errors run, with what it did not read. */
  lastComplete: DayRun | null;
  /** The newest such run that finished on the UTC day before now's. */
  previousDay: DayRun | null;
  /** The newest run of any status. */
  latestRun: Run | null;
  /** Open postings without a current match or no-match, now, by cause. */
  undecided: UndecidedCount[];
}

export interface Verdict {
  kind: VerdictKind;
  headline: string;
  /** The UTC day the verdict is about. */
  day: string;
  /** False when it is the day before's verdict, shown until the cutoff. */
  isToday: boolean;
  /** The run it judges; none for "No complete run". */
  run: Run | null;
  gaps: Gap[];
  /**
   * Companies with a board on a system the tool cannot read, those with other
   * boards too: listed under every verdict, never a gap (A78).
   */
  notCovered: CompanyCoverage[];
  /** The run the not-covered list comes from. */
  notCoveredFrom: Run | null;
  notes: string[];
}

function isOk(run: Run): boolean {
  return run.status === "complete" || run.status === "complete_with_errors";
}

function finishedOn(dayRun: DayRun | null, day: string): DayRun | null {
  if (dayRun === null || dayRun.run.finishedAt === null || !isOk(dayRun.run)) {
    return null;
  }
  return utcDay(dayRun.run.finishedAt) === day ? dayRun : null;
}

/** A company with a board on a read system that failed or was skipped. */
function hasUnreadBoard(company: CompanyCoverage): boolean {
  return company.boardsFailed + company.boardsSkipped > 0;
}

/**
 * The gaps of a run: anything that keeps it from "Complete" (A78). A company
 * counts as partly covered or not read only for a failed or skipped board,
 * never for a board on a system the tool cannot read.
 */
export function gapsOf(dayRun: DayRun, undecided: UndecidedCount[]): Gap[] {
  const gaps: Gap[] = [];
  if (dayRun.failedBoards.length > 0) {
    gaps.push({ kind: "failed_boards", boards: dayRun.failedBoards });
  }
  if (dayRun.skippedBoards.length > 0) {
    gaps.push({ kind: "skipped_boards", boards: dayRun.skippedBoards });
  }
  const partly = dayRun.companies.filter(
    (company) => company.coverage === "partial" && hasUnreadBoard(company),
  );
  if (partly.length > 0) {
    gaps.push({ kind: "companies_partly_covered", companies: partly });
  }
  const notRead = dayRun.companies.filter(
    (company) => company.coverage === "not_read" && hasUnreadBoard(company),
  );
  if (notRead.length > 0) {
    gaps.push({ kind: "companies_not_read", companies: notRead });
  }
  const counts = undecided.filter((item) => item.count > 0);
  const total = counts.reduce((sum, item) => sum + item.count, 0);
  if (total > 0) {
    gaps.push({ kind: "postings_not_decided", total, counts });
  }
  return gaps;
}

function notCoveredOf(dayRun: DayRun | null): CompanyCoverage[] {
  return dayRun === null
    ? []
    : dayRun.companies.filter((company) => company.boardsNotCovered > 0);
}

function judged(dayRun: DayRun, undecided: UndecidedCount[], isToday: boolean): Verdict {
  const gaps = gapsOf(dayRun, undecided);
  const finished = dayRun.run.finishedAt as Date;
  const day = utcDay(finished);
  const kind: VerdictKind = gaps.length === 0 ? "complete" : "complete_with_gaps";
  const words = kind === "complete" ? "Complete" : "Complete with gaps";
  return {
    kind,
    headline: isToday ? words : `${words} on ${day}`,
    day,
    isToday,
    run: dayRun.run,
    gaps,
    notCovered: notCoveredOf(dayRun),
    notCoveredFrom: dayRun.run,
    notes: [],
  };
}

function noRun(day: string, isToday: boolean, lastComplete: DayRun | null): Verdict {
  return {
    kind: "no_complete_run",
    headline: isToday ? "No complete run today" : `No complete run on ${day}`,
    day,
    isToday,
    run: null,
    gaps: [],
    notCovered: notCoveredOf(lastComplete),
    notCoveredFrom: lastComplete?.run ?? null,
    notes: [],
  };
}

function hhmm(at: Date): string {
  return `${at.toISOString().slice(0, 10)} ${at.toISOString().slice(11, 16)} UTC`;
}

const STATUS_WORDS: Record<Run["status"], string> = {
  running: "is still running",
  complete: "finished complete",
  complete_with_errors: "finished complete with errors",
  failed: "failed",
};

/** One verdict for the Today page. All days and times are UTC (A76). */
export function verdict(input: VerdictInput): Verdict {
  const today = utcDay(input.now);
  const yesterday = addDays(today, -1);
  const cutoff = cutoffAt(today);
  const todays = finishedOn(input.lastComplete, today);

  let result: Verdict;
  if (todays !== null) {
    result = judged(todays, input.undecided, true);
  } else if (input.now.getTime() >= cutoff.getTime()) {
    result = noRun(today, true, input.lastComplete);
  } else {
    const previous = finishedOn(input.previousDay, yesterday);
    result =
      previous !== null
        ? // Open postings waiting for a decision are counted as of now, so
          // they belong to today's verdict only, never to the day before's.
          judged(previous, [], false)
        : noRun(yesterday, false, input.lastComplete);
    result.notes.push(
      `Today's run has not finished; "No complete run today" shows from ${cutoff
        .toISOString()
        .slice(11, 16)} UTC if none finishes before then.`,
    );
  }

  const latest = input.latestRun;
  if (latest !== null && (result.run === null || latest.runId !== result.run.runId)) {
    if (latest.status === "running") {
      result.notes.push(`A run started ${hhmm(latest.startedAt)} and is still running.`);
    } else if (result.run === null || latest.startedAt.getTime() > result.run.startedAt.getTime()) {
      result.notes.push(
        `The latest run started ${hhmm(latest.startedAt)} and ${STATUS_WORDS[latest.status]}.`,
      );
    }
  }
  if (latest === null) {
    result.notes.push("No run is stored yet.");
  }
  return result;
}
