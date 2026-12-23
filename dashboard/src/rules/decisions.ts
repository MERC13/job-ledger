// The Decisions page's filters (SPEC.md, A83): their values, and reading and
// writing them as the page's address.

import { first, parsePage, parseRunId, parseSearch, type SearchParams } from "./params";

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

function oneOf<T extends string>(allowed: readonly T[], value: string | undefined): T | null {
  return value !== undefined && (allowed as readonly string[]).includes(value) ? (value as T) : null;
}

export function parseDecisionQuery(params: SearchParams): DecisionQuery {
  return {
    q: parseSearch(first(params.q)),
    outcome: oneOf(OUTCOMES, first(params.outcome)),
    decidedBy: oneOf(DECIDERS, first(params.by)),
    rule: oneOf(RULE_NAMES, first(params.rule)),
    cause: oneOf(CAUSES, first(params.cause)),
    category: oneOf(CATEGORIES, first(params.category)),
    runId: parseRunId(first(params.run)),
    currentOnly: first(params.current) === "1",
    openOnly: first(params.open) === "1",
    page: parsePage(first(params.page)),
  };
}

/** The same query as parameters for a link, without the empty ones. */
export function decisionQueryString(query: DecisionQuery, page: number): string {
  const params = new URLSearchParams();
  if (query.q !== null) params.set("q", query.q);
  if (query.outcome !== null) params.set("outcome", query.outcome);
  if (query.decidedBy !== null) params.set("by", query.decidedBy);
  if (query.rule !== null) params.set("rule", query.rule);
  if (query.cause !== null) params.set("cause", query.cause);
  if (query.category !== null) params.set("category", query.category);
  if (query.runId !== null) params.set("run", query.runId);
  if (query.currentOnly) params.set("current", "1");
  if (query.openOnly) params.set("open", "1");
  if (page > 1) params.set("page", String(page));
  const text = params.toString();
  return text === "" ? "" : `?${text}`;
}
