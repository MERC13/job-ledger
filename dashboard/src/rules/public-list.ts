// The public list's jobs (SPEC.md, A134 to A136 and A140): the sections a
// visitor can choose, the page's address, and how a listed job becomes a
// tracked one.
// Nothing here touches the network or the database.

import { address, line, type OutsideJob } from "./outside";
import { first, parsePage, parseSearch, type SearchParams } from "./params";
import type { StageState } from "./stages";

export const JOBS_PER_PAGE = 50;

/** The list's own sections, as migration 0015 stores them. */
export const KINDS = {
  software: "Software",
  data: "AI, ML and data",
  quant: "Quant",
  hardware: "Hardware",
  product: "Product",
  other: "Other",
} as const;

export type Kind = keyof typeof KINDS;

const ALL = Object.keys(KINDS) as Kind[];

/** What the page shows first: software with AI, ML and data. */
export const MAIN_KINDS: readonly Kind[] = ["software", "data"];

/** The sections whose jobs are on Apply next even before they have a rough score (A140). */
export const LIKELY_KINDS: readonly Kind[] = ["software", "data", "quant"];

/** The page's choices, in order. */
export const SECTIONS: readonly { key: string; title: string; kinds: readonly Kind[] }[] = [
  { key: "main", title: "Software and AI/ML", kinds: MAIN_KINDS },
  ...ALL.map((kind) => ({ key: kind, title: KINDS[kind], kinds: [kind] })),
  { key: "all", title: "Everything", kinds: ALL },
];

export interface ListedQuery {
  section: string;
  kinds: readonly Kind[];
  q: string | null;
  preferredOnly: boolean;
  /** Only the jobs that Apply next leaves out. */
  restOnly: boolean;
  page: number;
}

export function parseListedQuery(params: SearchParams): ListedQuery {
  const wanted = first(params.section);
  const section = SECTIONS.find((each) => each.key === wanted) ?? SECTIONS[0];
  return {
    section: section?.key ?? "main",
    kinds: section?.kinds ?? MAIN_KINDS,
    q: parseSearch(first(params.q)),
    preferredOnly: first(params.preferred) === "1",
    restOnly: first(params.rest) === "1",
    page: parsePage(first(params.page)),
  };
}

/** The page's address for a query with some parts changed; a change starts at page 1. */
export function listedHref(
  query: Pick<ListedQuery, "section" | "q" | "preferredOnly" | "restOnly">,
  page = 1,
): string {
  const params = new URLSearchParams();
  if (query.section !== "main") params.set("section", query.section);
  if (query.q !== null) params.set("q", query.q);
  if (query.preferredOnly) params.set("preferred", "1");
  if (query.restOnly) params.set("rest", "1");
  if (page > 1) params.set("page", String(page));
  const text = params.toString();
  return text === "" ? "/listed" : `/listed?${text}`;
}

/** The list's jobs that Apply next leaves out, in every section. */
export const REST_HREF = listedHref({ section: "all", q: null, preferredOnly: false, restOnly: true });

/** Every job of the list with this title, or with it as a part of a longer one. */
export function titleHref(title: string): string {
  return listedHref({ section: "all", q: title, preferredOnly: false, restOnly: false });
}

/** The places of a job in one line: the first few, and how many more. */
export function placesText(places: readonly string[], shown = 3): string {
  const rest = places.length - shown;
  return places.slice(0, shown).join("; ") + (rest > 0 ? `; and ${rest} more` : "");
}

/**
 * What the address of a job in Simplify's own tracker starts with. It ends in
 * the list's ID of the job, and an import stores it as the job's key, so a job
 * tracked from the list and one imported from Simplify are the same row.
 */
export const TRACKER_LINK = "https://simplify.jobs/jobs/click/";

/** A row of job_ledger.listed_jobs. */
export interface ListEntry {
  entryId: string;
  company: string;
  title: string;
  locations: string[];
  url: string;
}

/** The entry as a tracked job, within what outside_jobs holds. */
export function jobFromEntry(entry: ListEntry, state: StageState): OutsideJob {
  return {
    key: `${TRACKER_LINK}${entry.entryId}`,
    company: line(entry.company, 200) ?? "(no company)",
    title: line(entry.title, 300) ?? "(no title)",
    location: line(placesText(entry.locations), 400),
    url: address(entry.url),
    stage: state.stage,
    appliedOn: state.appliedOn,
  };
}
