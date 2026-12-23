// Importing Simplify's tracker export (SPEC.md, A131 to A133): reading the
// file in the browser, checking what a browser sends, and the words of the
// preview. What an import would store is in same-job.ts.

import { address, line, type OutsideJob } from "./outside";
import type { PlannedJob } from "./same-job";
import { isApplyDay, STAGES, type Stage } from "./stages";

/** At most this many jobs in one import; an export of a year holds a few hundred. */
export const MAX_JOBS = 1_000;

export interface SimplifyFile {
  jobs: OutsideJob[];
  /** Rows the owner archived in Simplify, which are left out. */
  archived: number;
  /** Rows without a company or a title, which are left out. */
  unreadable: number;
  /** Rows whose status this site does not know, kept as applied or saved. */
  unknownStatus: number;
}

/** The fields of a CSV text (RFC 4180): quoted fields may hold commas, quotes and line breaks. */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  const source = text.replace(/^\ufeff/, "");
  for (let at = 0; at < source.length; at += 1) {
    const char = source[at];
    if (quoted) {
      if (char !== '"') {
        field += char;
      } else if (source[at + 1] === '"') {
        field += '"';
        at += 1;
      } else {
        quoted = false;
      }
    } else if (char === '"' && field === "") {
      quoted = true;
    } else if (char === ",") {
      row.push(field);
      field = "";
    } else if (char === "\n" || char === "\r") {
      if (char === "\r" && source[at + 1] === "\n") {
        at += 1;
      }
      rows.push([...row, field]);
      row = [];
      field = "";
    } else {
      field += char;
    }
  }
  if (field !== "" || row.length > 0) {
    rows.push([...row, field]);
  }
  return rows.filter((each) => each.some((value) => value !== ""));
}

// Seen in an export: APPLIED and SAVED. The rest are the likely words for the
// later steps; one that is not here counts as applied, or as saved without a date.
const STATUSES: Record<string, Stage> = {
  SAVED: "interested",
  APPLIED: "applied",
  REJECTED: "rejected",
  OFFER: "offer_given",
  ACCEPTED: "offer_accepted",
  WITHDRAWN: "withdrawn",
};

const NEEDED = ["Job Title", "Company Name", "Job URL", "Applied Date", "Status"] as const;

/** The jobs of a Simplify tracker export, or null when the file is not one. */
export function simplifyJobs(text: string, now: Date): SimplifyFile | null {
  const [header, ...rows] = parseCsv(text);
  if (header === undefined || NEEDED.some((name) => !header.includes(name))) {
    return null;
  }
  const at = (row: string[], name: string) => {
    const index = header.indexOf(name);
    return index < 0 ? undefined : row[index];
  };
  const file: SimplifyFile = { jobs: [], archived: 0, unreadable: 0, unknownStatus: 0 };
  const byKey = new Map<string, OutsideJob>();
  for (const row of rows) {
    if ((at(row, "Archived") ?? "").trim().toLowerCase() === "yes") {
      file.archived += 1;
      continue;
    }
    const company = line(at(row, "Company Name"), 200);
    const title = line(at(row, "Job Title"), 300);
    if (company === null || title === null) {
      file.unreadable += 1;
      continue;
    }
    const day = (at(row, "Applied Date") ?? "").trim();
    const applied = isApplyDay(day, now) ? day : null;
    const status = (at(row, "Status") ?? "").trim().toUpperCase();
    const known = STATUSES[status];
    if (known === undefined) {
      file.unknownStatus += 1;
    }
    const stage = known ?? (applied === null ? "interested" : "applied");
    const url = address(at(row, "Job URL"));
    const job: OutsideJob = {
      key: (url ?? `${company} | ${title}`).slice(0, 600),
      company,
      title,
      location: line(at(row, "Location"), 400),
      url,
      stage,
      appliedOn: stage === "interested" ? null : applied,
    };
    // The same job listed twice, as after applying again: one row, with the
    // later day, and applied wins over saved.
    const twin = byKey.get(job.key);
    if (twin === undefined) {
      byKey.set(job.key, job);
    } else if (
      (twin.stage === "interested" && job.stage !== "interested") ||
      (job.stage !== "interested" && (job.appliedOn ?? "") > (twin.appliedOn ?? ""))
    ) {
      byKey.set(job.key, job);
    }
  }
  file.jobs = [...byKey.values()];
  return file;
}

const CONTROL = /[\u0000-\u001f\u007f-\u009f]/;

function isLine(value: unknown, longest: number): value is string {
  return (
    typeof value === "string" &&
    value !== "" &&
    value.length <= longest &&
    value === value.trim() &&
    !CONTROL.test(value)
  );
}

/**
 * The jobs a browser sent, or null when any part of any of them is not
 * allowed. As stageChangeFrom: nothing is taken on trust.
 */
export function outsideJobsFrom(input: unknown, now: Date): OutsideJob[] | null {
  if (!Array.isArray(input) || input.length === 0 || input.length > MAX_JOBS) {
    return null;
  }
  const jobs: OutsideJob[] = [];
  const keys = new Set<string>();
  for (const each of input as unknown[]) {
    if (typeof each !== "object" || each === null) {
      return null;
    }
    const { key, company, title, location, url, stage, appliedOn } = each as Record<string, unknown>;
    if (!isLine(key, 600) || !isLine(company, 200) || !isLine(title, 300) || keys.has(key)) {
      return null;
    }
    if (location !== null && !isLine(location, 400)) {
      return null;
    }
    if (url !== null && (typeof url !== "string" || address(url) !== url)) {
      return null;
    }
    const known = Object.values(STATUSES).find((code) => code === stage);
    if (known === undefined) {
      return null;
    }
    if (
      appliedOn !== null &&
      (known === "interested" || typeof appliedOn !== "string" || !isApplyDay(appliedOn, now))
    ) {
      return null;
    }
    keys.add(key);
    jobs.push({ key, company, title, location, url, stage: known, appliedOn });
  }
  return jobs;
}

/** The word for the preview. */
export function changeLabel(job: PlannedJob): string {
  switch (job.change) {
    case "add":
      return `Add as "${STAGES[job.stage]}"`;
    case "advance":
      return `Change to "${STAGES[job.stage]}"`;
    case "none":
      return "Already here";
  }
}

/** What the preview and the save answer. */
export type ImportResult =
  | { state: "refused"; message: string }
  | { state: "planned" | "saved"; jobs: PlannedJob[] };
