// A job from elsewhere, one this tool did not find (SPEC.md, A130 and A137):
// what it holds, and the check of a job the owner types in. Nothing here
// touches the network or the database.

import { hasApplyDay, isApplyDay, OFFERED, type Stage } from "./stages";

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

/** The stages a job can be added with. */
export const ADDABLE: readonly Stage[] = OFFERED.filter((stage) => stage !== "cleared");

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
