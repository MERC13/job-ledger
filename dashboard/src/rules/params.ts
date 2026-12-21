// Reading the pages' query parameters. A value that is not allowed is
// dropped, so a hand-edited address shows the page without that filter
// rather than an error.

import {
  CATEGORIES,
  CAUSES,
  DECIDERS,
  OUTCOMES,
  RULE_NAMES,
  type DecisionQuery,
} from "../data/types";
import { dayStart } from "./schedule";

export type SearchParams = Record<string, string | string[] | undefined>;

export const MAX_QUERY_LENGTH = 200;
export const MAX_PAGE = 100_000;

/** The first value of a parameter given once or more. */
export function first(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

function oneOf<T extends string>(allowed: readonly T[], value: string | undefined): T | null {
  return value !== undefined && (allowed as readonly string[]).includes(value) ? (value as T) : null;
}

/** A run ID: digits only, as bigint IDs are. */
export function parseRunId(value: string | undefined): string | null {
  return value !== undefined && /^[1-9][0-9]{0,17}$/.test(value) ? value : null;
}

/** A day written YYYY-MM-DD that exists in the calendar. */
export function parseDay(value: string | undefined): string | null {
  if (value === undefined || !/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return null;
  }
  try {
    dayStart(value);
  } catch {
    return null;
  }
  return value;
}

export function parsePage(value: string | undefined): number {
  if (value === undefined || !/^[1-9][0-9]{0,5}$/.test(value)) {
    return 1;
  }
  return Math.min(Number(value), MAX_PAGE);
}

// Control characters: PostgreSQL text cannot hold NUL, which would fail the
// query, and none of them belongs in a search.
const CONTROL = /[\u0000-\u001f\u007f]/g;

/**
 * The search text with control characters made spaces, trimmed, at most 200
 * characters, or null when empty.
 */
export function parseSearch(value: string | undefined): string | null {
  if (value === undefined) {
    return null;
  }
  const trimmed = value.replace(CONTROL, " ").trim().slice(0, MAX_QUERY_LENGTH);
  return trimmed === "" ? null : trimmed;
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

/**
 * The search text as an ILIKE pattern that matches it anywhere: the
 * pattern's own characters, % and _ and the escape \, match only themselves.
 */
export function likePattern(text: string): string {
  return `%${text.replace(/[\\%_]/g, (character) => `\\${character}`)}%`;
}
