// Jobs from the owner's own lists (SPEC.md, A130 to A133): reading Simplify's
// tracker export, checking what a browser sends, and deciding which rows are
// new and which are jobs this tool already holds; and the job the owner types
// in (A137). Nothing here touches the network or the database.

import { isApplyDay, OFFERED, STAGES, TO_APPLY, type Stage } from "./stages";

/** At most this many jobs in one import; an export of a year holds a few hundred. */
export const MAX_JOBS = 1_000;

/** A job from elsewhere, as the browser sends it. */
export interface OutsideJob {
  /** What names it in the list it came from, so a second import finds it again. */
  key: string;
  company: string;
  title: string;
  location: string | null;
  url: string | null;
  stage: Stage;
  /** YYYY-MM-DD, or null when the list does not say. */
  appliedOn: string | null;
}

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

const ENTITIES: Record<string, string> = {
  "&amp;": "&",
  "&lt;": "<",
  "&gt;": ">",
  "&quot;": '"',
  "&#39;": "'",
};

/** One line of plain text, cut to a length; null when nothing is left. */
export function line(value: string | undefined, longest: number): string | null {
  const text = (value ?? "")
    .replace(/&(?:amp|lt|gt|quot|#39);/g, (entity) => ENTITIES[entity] ?? entity)
    .replace(/[\u0000-\u001f\u007f-\u009f\s]+/g, " ")
    .trim()
    .slice(0, longest)
    .trim();
  return text === "" ? null : text;
}

// Parts of a link that say where the visitor came from or who they are.
const TRACKING = /^(utm_.*|ref|src|uid|p_in_ref)$/i;

/** An http(s) address without tracking parts, or null. */
export function address(value: string | undefined): string | null {
  let url: URL;
  try {
    url = new URL((value ?? "").trim());
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") {
    return null;
  }
  url.hash = "";
  url.username = "";
  url.password = "";
  for (const name of [...url.searchParams.keys()]) {
    if (TRACKING.test(name)) {
      url.searchParams.delete(name);
    }
  }
  return url.href.length <= 2_000 ? url.href : null;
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

/** The stages a job can be added with. */
export const ADDABLE: readonly Stage[] = OFFERED.filter((stage) => stage !== "cleared");

/** Whether a job at this stage was applied to, so that it can have the day. */
export function hasApplyDay(stage: Stage): boolean {
  return stage !== "dismissed" && !TO_APPLY.includes(stage);
}

/** A job typed in on the site, once checked. */
export interface AddedJob extends OutsideJob {
  note: string | null;
}

/** As outside_jobs.note. */
export const MAX_NOTE = 199;

/** The job a browser sent, or what the owner should correct. */
export function addedJobFrom(input: unknown, now: Date): AddedJob | { problem: string } {
  const sent = (typeof input === "object" && input !== null ? input : {}) as Record<string, unknown>;
  const text = (name: string, longest: number): string | null => {
    const value = sent[name];
    // One more than fits, so that a longer text is refused and never cut.
    return typeof value === "string" ? line(value.slice(0, 5_000), longest + 1) : null;
  };
  const company = text("company", 200);
  const title = text("title", 300);
  if (company === null || title === null) {
    return { problem: "Not added: it needs a company and a role." };
  }
  const link = text("url", 2_000);
  // As people type an address: "jobs.example.com/1".
  const url = link === null ? null : address(/^[a-z]+:/i.test(link) ? link : `https://${link}`);
  if (link !== null && (url === null || !new URL(url).hostname.includes("."))) {
    return { problem: "Not added: that link is not a web address. Leave it empty if there is none." };
  }
  const note = text("note", MAX_NOTE);
  if (company.length > 200 || title.length > 300 || (note?.length ?? 0) > MAX_NOTE) {
    return { problem: "Not added: the company, the role or the note is too long." };
  }
  const stage = ADDABLE.find((code) => code === sent.stage);
  if (stage === undefined) {
    return { problem: "Not added: that stage is not one this site can store." };
  }
  const day = sent.appliedOn ?? null;
  if (day !== null && (!hasApplyDay(stage) || typeof day !== "string" || !isApplyDay(day, now))) {
    return { problem: "Not added: that day is not one this site can store." };
  }
  const key = (url ?? `${company} | ${title}`).slice(0, 600);
  return { key, company, title, location: null, url, stage, appliedOn: day, note };
}

const SUFFIXES = /\b(inc|llc|ltd|corp|corporation|co)\b\.?/g;

/** The names a company may go by: "Example One / Two" is found as either. */
export function companyKeys(name: string): string[] {
  const plain = (text: string) =>
    text.toLowerCase().replace(SUFFIXES, "").replace(/[^a-z0-9]/g, "");
  const parts = [name, ...name.split(/[/(]/)].map(plain).filter((key) => key !== "");
  return [...new Set(parts)];
}

/** Whether two jobs are one: the same link, or the same role under one of the company's names. */
export function sameJob(
  one: { company: string; title: string; url: string | null },
  other: { company: string; title: string; url: string | null },
): boolean {
  if (one.url !== null && one.url === other.url) {
    return true;
  }
  const role = (title: string) => title.toLowerCase().replace(/[^\p{L}\p{N}+#]+/gu, " ").trim();
  const names = new Set(companyKeys(other.company));
  return role(one.title) === role(other.title) && companyKeys(one.company).some((key) => names.has(key));
}

/** Finds the applications to a company, the latest day first, by any name it goes by. */
export function appliedAt<T extends { company: string; appliedOn: string | null }>(
  applications: readonly T[],
): (company: string) => T[] {
  const byCompany = new Map<string, T[]>();
  for (const application of applications) {
    for (const key of companyKeys(application.company)) {
      byCompany.set(key, [...(byCompany.get(key) ?? []), application]);
    }
  }
  return (company) =>
    [...new Set(companyKeys(company).flatMap((key) => byCompany.get(key) ?? []))].sort((a, b) =>
      (b.appliedOn ?? "").localeCompare(a.appliedOn ?? ""),
    );
}

// Words that say when, not what.
const WHEN = /^(20\d\d|2\d|summer|fall|autumn|winter|spring)$/;
const SAME: Record<string, string> = { engineering: "engineer", internship: "intern" };

/** A title's words in any order, without the season: two titles with one key name one role. */
export function titleKey(title: string): string {
  const words = title
    .toLowerCase()
    .replace(/co-op/g, "coop")
    .split(/[^a-z0-9+#]+/)
    .filter((word) => word !== "" && !WHEN.test(word))
    .map((word) => (Object.hasOwn(SAME, word) ? (SAME[word] as string) : word));
  return [...new Set(words)].sort().join(" ");
}

/** A job stored by an earlier import. */
export interface StoredJob {
  key: string;
  postingId: string | null;
  stage: Stage;
}

/** An open posting of a company in the list. */
export interface Candidate {
  postingId: string;
  company: string;
  title: string;
  stage: Stage;
}

export interface PlannedJob extends OutsideJob {
  /** add: not stored yet. advance: stored as saved, and now applied to. none: nothing to store. */
  change: "add" | "advance" | "none";
  /** The posting of this tool that is the same job. */
  posting: { postingId: string; title: string; stage: Stage } | null;
}

/**
 * What an import would store. A job is taken for a posting only when the
 * company and the role agree and exactly one open posting of the company has
 * that role, so a wrong guess never hides a job from Today. A stage the owner
 * set here is never changed.
 */
export function planImport(
  jobs: readonly OutsideJob[],
  stored: readonly StoredJob[],
  candidates: readonly Candidate[],
): PlannedJob[] {
  const known = new Map(stored.map((job) => [job.key, job]));
  const taken = new Set(stored.flatMap((job) => (job.postingId === null ? [] : [job.postingId])));
  const byRole = new Map<string, Candidate[]>();
  for (const candidate of candidates) {
    for (const company of companyKeys(candidate.company)) {
      const role = `${company}|${titleKey(candidate.title)}`;
      byRole.set(role, [...(byRole.get(role) ?? []), candidate]);
    }
  }
  const byPosting = new Map(candidates.map((each) => [each.postingId, each]));
  return jobs.map((job): PlannedJob => {
    const earlier = known.get(job.key);
    if (earlier !== undefined) {
      const linked = earlier.postingId === null ? undefined : byPosting.get(earlier.postingId);
      return {
        ...job,
        change: earlier.stage === "interested" && job.stage !== "interested" ? "advance" : "none",
        posting:
          earlier.postingId === null
            ? null
            : {
                postingId: earlier.postingId,
                title: linked?.title ?? job.title,
                stage: earlier.stage,
              },
      };
    }
    const found = new Map(
      companyKeys(job.company)
        .flatMap((company) => byRole.get(`${company}|${titleKey(job.title)}`) ?? [])
        .map((each) => [each.postingId, each]),
    );
    const [only] = found.values();
    if (found.size !== 1 || only === undefined || taken.has(only.postingId)) {
      return { ...job, change: "add", posting: null };
    }
    taken.add(only.postingId);
    const { postingId, title, stage } = only;
    return { ...job, change: "add", posting: { postingId, title, stage } };
  });
}

/** Whether a posting's own stage gives way to the one in the list. */
export function givesWay(own: Stage, listed: Stage): boolean {
  return own === "cleared" || (TO_APPLY.includes(own) && !TO_APPLY.includes(listed));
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
