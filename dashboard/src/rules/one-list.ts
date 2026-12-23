// Apply next's one list (SPEC.md, A140): the matches with the public list's
// jobs, each role once, and the page of it that is shown.

import type { TrackedPosting } from "../data/applications";
import type { LeftOnList, ListedJob } from "../data/public-list";
import type { OpenMatch } from "../data/today";
import { count } from "./format";
import { roleKeys } from "./same-job";
import { TO_APPLY } from "./stages";

/** Jobs on a page: the list may hold two thousand, which no browser should be sent at once. */
export const JOBS_SHOWN = 30;

export type MatchJob = OpenMatch & { source: "match" };

export type ListJob = ListedJob & {
  source: "list";
  /** How many times the public list has this role. */
  times: number;
};

export type Job = MatchJob | ListJob;

/** Of one role listed several times, the job to show: the owner's own choice, a preferred place, the newest. */
function whichFirst(a: ListedJob, b: ListedJob): number {
  const marked = (job: ListedJob) => Number(job.stage !== "cleared");
  return (
    marked(b) - marked(a) ||
    Number(b.preferredLocation) - Number(a.preferredLocation) ||
    b.postedAt.getTime() - a.postedAt.getTime() ||
    (a.postingId < b.postingId ? -1 : 1)
  );
}

/**
 * The matches and the public list's jobs together, in no order yet. A listed
 * job is a repeat, and left out, when its role at its company is a match here,
 * was applied to or put aside by the owner, or is on the list already.
 */
export function oneList(
  matches: readonly OpenMatch[],
  listed: readonly ListedJob[],
  applications: readonly Pick<TrackedPosting, "company" | "title" | "stage">[],
): { jobs: Job[]; repeats: number } {
  const settled = new Set([
    ...matches.flatMap(roleKeys),
    ...applications.filter((each) => !TO_APPLY.includes(each.stage)).flatMap(roleKeys),
  ]);
  const shown = new Map<string, ListJob>();
  const once: ListJob[] = [];
  for (const job of [...listed].sort(whichFirst)) {
    // With its ID: two entries of the list can be one posting that this tool holds.
    const keys = [...roleKeys(job), job.postingId];
    if (keys.some((key) => settled.has(key))) {
      continue;
    }
    const twin = keys.map((key) => shown.get(key)).find((each) => each !== undefined);
    if (twin !== undefined) {
      twin.times += 1;
      continue;
    }
    const first: ListJob = { ...job, source: "list", times: 1 };
    once.push(first);
    for (const key of keys) {
      shown.set(key, first);
    }
  }
  return {
    jobs: [...matches.map((match): MatchJob => ({ ...match, source: "match" })), ...once],
    repeats: listed.length - once.length,
  };
}

/** One page of the jobs; a page past the end is the last one. */
export function pageOf<T>(jobs: readonly T[], wanted: number): { rows: T[]; page: number; pages: number } {
  const pages = Math.max(1, Math.ceil(jobs.length / JOBS_SHOWN));
  const page = Math.min(wanted, pages);
  return { rows: jobs.slice((page - 1) * JOBS_SHOWN, page * JOBS_SHOWN), page, pages };
}

/** What stays on the public list only, in words, or null when nothing does. */
export function leftText({ otherRoles, notScored }: LeftOnList): string | null {
  const jobs = (many: number) => `${count(many)} ${many === 1 ? "job" : "jobs"}`;
  const parts = [
    otherRoles > 0
      ? `${jobs(otherRoles)} that ${otherRoles === 1 ? "does" : "do"} not look like your kinds of role`
      : null,
    notScored > 0
      ? `${otherRoles > 0 ? count(notScored) : jobs(notScored)} not scored yet`
      : null,
  ].filter((part) => part !== null);
  return parts.length === 0 ? null : parts.join(", and ");
}
