// What a run read of the owner's company list: per board and per company (SPEC.md, 6.1).
import "server-only";

import { utcDay } from "../rules/schedule";
import type { Query } from "./db";
import { completeRunOn, newestFinish, type Run } from "./runs";

export type Coverage = "covered" | "partial" | "not_read" | "not_covered";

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

export interface CompaniesData {
  day: string | null;
  run: Run | null;
  companies: CompanyCoverage[];
  /** The newest day with a complete run, the default day. */
  latestDay: string | null;
}

// Failed and skipped boards of a run, named by the company they belonged to then.
// Only the owner's list: revealed boards are counted apart (REVEALED).
const PROBLEMS = `
select
    f.board_id::text as "boardId", c.name as company, b.ats, b.token, f.outcome,
    f.error_kind as "errorKind", f.error_detail as "errorDetail", f.http_status as "httpStatus"
from job_ledger.board_fetches f
join job_ledger.boards b on b.board_id = f.board_id
join job_ledger.companies c on c.company_id = f.company_id
where f.run_id = $1 and not f.revealed and f.outcome in ('not_found', 'error', 'skipped')
order by c.name, b.ats, b.token, f.board_id`;

const COVERAGE_COLUMNS = `
    company_id::text as "companyId", company_name as name, coverage,
    boards_listed::int as "boardsListed", boards_checked::int as "boardsChecked",
    boards_recent::int as "boardsRecent", boards_failed::int as "boardsFailed",
    boards_skipped::int as "boardsSkipped", boards_not_covered::int as "boardsNotCovered"`;

// Not read first, then partly covered, not covered and covered (A85).
const COVERAGE_ORDER = `
    case coverage when 'not_read' then 0 when 'partial' then 1 when 'not_covered' then 2 else 3 end,
    company_name, company_id`;

const COMPANIES_NOT_COVERED = `
select ${COVERAGE_COLUMNS}
from job_ledger.company_coverage
where run_id = $1 and coverage <> 'covered'
order by ${COVERAGE_ORDER}`;

const COMPANIES_OF_RUN = `
select ${COVERAGE_COLUMNS}
from job_ledger.company_coverage
where run_id = $1
order by ${COVERAGE_ORDER}`;

export function boardProblems(query: Query, runId: string): Promise<BoardProblem[]> {
  return query<BoardProblem>(PROBLEMS, [runId]);
}

export async function dayRun(query: Query, run: Run | undefined): Promise<DayRun | null> {
  if (run === undefined) {
    return null;
  }
  const problems = await boardProblems(query, run.runId);
  const companies = await query<CompanyCoverage>(COMPANIES_NOT_COVERED, [run.runId]);
  return {
    run,
    failedBoards: problems.filter((board) => board.outcome !== "skipped"),
    skippedBoards: problems.filter((board) => board.outcome === "skipped"),
    companies,
  };
}

export async function readCompanies(query: Query, day: string | null): Promise<CompaniesData> {
  const finished = await newestFinish(query);
  const latestDay = finished === null ? null : utcDay(finished);
  const chosen = day ?? latestDay;
  if (chosen === null) {
    return { day: null, run: null, companies: [], latestDay };
  }
  const run = await completeRunOn(query, chosen);
  if (run === undefined) {
    return { day: chosen, run: null, companies: [], latestDay };
  }
  const companies = await query<CompanyCoverage>(COMPANIES_OF_RUN, [run.runId]);
  return { day: chosen, run, companies, latestDay };
}
