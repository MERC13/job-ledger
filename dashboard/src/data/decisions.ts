// The Decisions page: every decision, filtered (SPEC.md, A83).
import "server-only";

import type { DecisionQuery } from "../rules/decisions";
import { likePattern } from "../rules/params";
import { strings, type Query } from "./db";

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

export const DECISIONS_PER_PAGE = 50;

// The filters of the Decisions page (A83). $1 is an ILIKE pattern whose own
// characters are escaped with \ (params.likePattern). $9, "open postings
// only", keeps the postings daily_list reads: open, on a listed board.
const DECISION_FILTER = `
from job_ledger.decisions d
join job_ledger.postings p on p.posting_id = d.posting_id
join job_ledger.boards b on b.board_id = p.board_id
where ($1::text is null
        or p.title ilike $1 escape '\\'
        or b.company_name ilike $1 escape '\\'
        or d.reason ilike $1 escape '\\'
        or d.posting_id ilike $1 escape '\\')
    and ($2::text is null or d.outcome = $2)
    and ($3::text is null or d.decided_by = $3)
    and ($4::text is null or d.rule_name = $4)
    and ($5::text is null or d.not_decided_cause = $5)
    and ($6::text is null or d.reason_category = $6)
    and ($7::bigint is null or d.run_id = $7)
    and (not $8::boolean or not exists (
        select 1 from job_ledger.decisions later
        where later.posting_id = d.posting_id and later.decision_id > d.decision_id))
    and (not $9::boolean or exists (
        select 1 from job_ledger.open_postings o where o.posting_id = d.posting_id))`;

const DECISIONS = `
select
    d.decision_id::text as "decisionId", d.posting_id as "postingId", d.run_id::text as "runId",
    d.decided_at as "decidedAt", d.matcher_version as "matcherVersion", d.outcome,
    d.decided_by as "decidedBy", d.rule_name as "ruleName",
    d.reason_category as "reasonCategory", d.reason, d.not_decided_cause as "notDecidedCause",
    d.tags, p.title, b.company_name as company,
    not exists (
        select 1 from job_ledger.decisions later
        where later.posting_id = d.posting_id and later.decision_id > d.decision_id
    ) as "isCurrent"
${DECISION_FILTER}
order by d.decision_id desc
limit ${DECISIONS_PER_PAGE} offset $10`;

const DECISION_COUNT = `select count(*)::int as total ${DECISION_FILTER}`;

export async function readDecisions(
  query: Query,
  decisionQuery: DecisionQuery,
): Promise<DecisionPage> {
  const filters = [
    decisionQuery.q === null ? null : likePattern(decisionQuery.q),
    decisionQuery.outcome,
    decisionQuery.decidedBy,
    decisionQuery.rule,
    decisionQuery.cause,
    decisionQuery.category,
    decisionQuery.runId,
    decisionQuery.currentOnly,
    decisionQuery.openOnly,
  ];
  const [counted] = await query<{ total: number }>(DECISION_COUNT, filters);
  const rows = await query<DecisionRow>(DECISIONS, [
    ...filters,
    (decisionQuery.page - 1) * DECISIONS_PER_PAGE,
  ]);
  return {
    rows: rows.map((row) => ({ ...row, tags: strings(row.tags) })),
    total: counted?.total ?? 0,
    page: decisionQuery.page,
    pageSize: DECISIONS_PER_PAGE,
  };
}
