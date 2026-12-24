// Whether two jobs are one (SPEC.md, A132): by link, or by company and role
// under any of the company's names. And what storing a list of jobs would add
// to the ones that are here.

import type { OutsideJob } from "./outside";
import { TO_APPLY, type Stage } from "./stages";

const SUFFIXES = /\b(inc|llc|ltd|corp|corporation|co)\b\.?/g;

/** The names a company may go by: "Example One / Two" is found as either. */
export function companyKeys(name: string): string[] {
  const plain = (text: string) =>
    text.toLowerCase().replace(SUFFIXES, "").replace(/[^a-z0-9]/g, "");
  const parts = [name, ...name.split(/[/(]/)].map(plain).filter((key) => key !== "");
  return [...new Set(parts)];
}

/**
 * A job's role under each name of its company. Two jobs with one of these in
 * common are the same role at the same company, so a map of them finds a job's
 * twins without comparing every pair.
 */
export function roleKeys({ company, title }: { company: string; title: string }): string[] {
  const role = title.toLowerCase().replace(/[^\p{L}\p{N}+#]+/gu, " ").trim();
  return companyKeys(company).map((key) => `${key}|${role}`);
}

/** Whether two jobs are one: the same link, or the same role under one of the company's names. */
export function sameJob(
  one: { company: string; title: string; url: string | null },
  other: { company: string; title: string; url: string | null },
): boolean {
  if (one.url !== null && one.url === other.url) {
    return true;
  }
  const keys = new Set(roleKeys(other));
  return roleKeys(one).some((key) => keys.has(key));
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
