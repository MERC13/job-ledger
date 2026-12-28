// What a posting says it pays, as dollars an hour, and whether that is too
// little (SPEC.md, A148). Only the posting's own words count: a job that states
// no pay is never too low. Of several amounts the highest counts, so a range is
// too low only when its top is.

import type { OpenMatch } from "../data/today";

type Per = "hour" | "day" | "week" | "month" | "year";

/** For each way to state pay: its hours at 40 a week, and the amounts that can be pay. */
const KINDS: Record<Per, { hours: number; from: number; to: number }> = {
  hour: { hours: 1, from: 10, to: 300 },
  day: { hours: 8, from: 80, to: 2_400 },
  week: { hours: 40, from: 400, to: 12_000 },
  month: { hours: 2_080 / 12, from: 1_600, to: 50_000 },
  year: { hours: 2_080, from: 20_000, to: 1_000_000 },
};

const AMOUNT = String.raw`(\d[\d,]*(?:\.\d+)?)\s?(k\b)?(?:\s?(?:usd|cad)\b)?`;
/** "$35 - $45 per hour", "$120K – $150K", "USD 40 to 50 per-hour-wage" and the like. */
const PAY = new RegExp(
  String.raw`(?:\$|\bUSD )\s?${AMOUNT}` +
    String.raw`(?:\s?(?:-|–|—|to|and)\s?(?:us|ca|c)?\$?\s?${AMOUNT})?` +
    String.raw`\s?((?:per|an?|\/)[ -]?(?:hour|hr|day|week|wk|month|mo|year|yr|annum)\b` +
    String.raw`|hourly|weekly|monthly|annually|yearly)?`,
  "gi",
);
/** After an amount: a company's millions, not pay. */
const MILLIONS = /^\s?\+?\s?(?:m|b|mm|bn|million|billion|trillion)\b/i;
/** Just after an amount: paid on top of the pay, unless the amount is by the hour. */
const ON_TOP = /hous|relocat|stipend|bonus|reimburs|lunch|meal|commut|wellness/i;

function perOf(unit: string): Per {
  const text = unit.toLowerCase();
  if (/h(ou)?r/.test(text)) return "hour";
  if (text.includes("day")) return "day";
  if (/w(ee)?k/.test(text)) return "week";
  return text.includes("mo") ? "month" : "year";
}

/** What an amount without a unit is by its size: "$35 - $45" is by the hour. */
function perBySize(amount: number, stated: boolean): Per | null {
  if (!stated) return null;
  if (amount >= 15 && amount <= 150) return "hour";
  return amount >= 30_000 ? "year" : null;
}

function highestIn(text: string, isPayField: boolean): number {
  let highest = 0;
  for (const found of text.matchAll(PAY)) {
    const [all, low = "", lowK, high, highK, unit] = found;
    const after = /^[^$]{0,40}/.exec(text.slice(found.index + all.length))?.[0] ?? "";
    const thousands = (high === undefined ? lowK : highK) !== undefined;
    const amount = Number((high ?? low).replaceAll(",", "")) * (thousands ? 1_000 : 1);
    // One amount alone is pay only in the board's own field for it.
    const per = unit !== undefined ? perOf(unit) : perBySize(amount, high !== undefined || isPayField);
    if (per === null || MILLIONS.test(after) || (!isPayField && per !== "hour" && ON_TOP.test(after))) {
      continue;
    }
    const { hours, from, to } = KINDS[per];
    if (amount >= from && amount <= to) {
      highest = Math.max(highest, amount / hours);
    }
  }
  return highest;
}

/**
 * The most a posting says it pays, in dollars an hour, or null when it does not
 * say: from the board's own field for pay, and the description's lines with a
 * dollar sign.
 */
export function topPay(field: string | null, lines: readonly string[]): number | null {
  const highest = Math.max(highestIn(field ?? "", true), ...lines.map((line) => highestIn(line, false)));
  return highest === 0 ? null : Math.round(highest * 100) / 100;
}

/** "$45" or "$22.50". */
export function dollars(amount: number): string {
  return `$${Number.isInteger(amount) ? amount : amount.toFixed(2)}`;
}

/** What the rule needs of a job; one of the public list has no posting to read pay from. */
export type Paid = ({ source: "match" } & Pick<OpenMatch, "topPay" | "stage">) | { source: "list" };

/** Whether a match pays less than the owner's lowest pay. One they marked stays, whatever it pays. */
export function paysTooLittle(job: Paid, lowestPay: number | null): boolean {
  return (
    lowestPay !== null &&
    job.source === "match" &&
    job.stage === "cleared" &&
    job.topPay !== null &&
    job.topPay < lowestPay
  );
}
