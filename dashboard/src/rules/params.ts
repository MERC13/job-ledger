// Reading the pages' query parameters. A value that is not allowed is
// dropped, so a hand-edited address shows the page without that filter
// rather than an error.

import { dayStart } from "./schedule";

export type SearchParams = Record<string, string | string[] | undefined>;

export const MAX_QUERY_LENGTH = 200;

export const MAX_PAGE = 100_000;

/** The first value of a parameter given once or more. */
export function first(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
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

/**
 * The search text as an ILIKE pattern that matches it anywhere: the
 * pattern's own characters, % and _ and the escape \, match only themselves.
 */
export function likePattern(text: string): string {
  return `%${text.replace(/[\\%_]/g, (character) => `\\${character}`)}%`;
}
