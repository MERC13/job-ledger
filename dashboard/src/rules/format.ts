// How values are written on the pages: times in UTC (A76), money as the
// database's decimals, links only to http and https addresses (A88).

/** "2027-01-15 17:45 UTC". */
export function utcTime(at: Date | null): string {
  if (at === null) {
    return "not set";
  }
  const text = at.toISOString();
  return `${text.slice(0, 10)} ${text.slice(11, 16)} UTC`;
}

/** "2027-01-15". */
export function utcDate(at: Date | null): string {
  return at === null ? "not set" : at.toISOString().slice(0, 10);
}

/** A share from 0 to 1 as a whole percentage. */
export function percent(share: number): string {
  return `${(share * 100).toFixed(0)}%`;
}

const COUNT = new Intl.NumberFormat("en-US");

export function count(value: number): string {
  return COUNT.format(value);
}

/** A dollar amount from the database's numeric text, shown to four decimal places. */
export function usd(value: string | null): string {
  if (value === null) {
    return "none";
  }
  const amount = Number(value);
  if (!Number.isFinite(amount)) {
    return value;
  }
  return `$${amount.toFixed(4)}`;
}

/**
 * The address itself when it is an absolute http or https address, else null:
 * a job board's text could hold a javascript: or data: link.
 */
export function safeHref(address: string | null): string | null {
  if (address === null) {
    return null;
  }
  const trimmed = address.trim();
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return null;
  }
  return parsed.href;
}

/**
 * A word for Git Bash, single-quoted: the shell takes everything inside as
 * it is, and a single quote is written as '\''.
 */
export function shellQuote(word: string): string {
  return `'${word.replaceAll("'", `'\\''`)}'`;
}

/** A posting's own page, with its ID encoded as one path segment. */
export function postingPath(postingId: string): string {
  return `/postings/${encodeURIComponent(postingId)}`;
}

/**
 * The posting ID from the page's path segment. Next.js 16 passes the segment
 * still encoded (checked with next start: "a%3Ab" arrives as "a%3Ab"), so it
 * is decoded once here; a malformed one gives null.
 */
export function postingIdFrom(segment: string): string | null {
  try {
    return decodeURIComponent(segment);
  } catch {
    return null;
  }
}

/** The first characters of a long fingerprint. */
export function short(value: string, length = 12): string {
  return value.length > length ? value.slice(0, length) : value;
}
