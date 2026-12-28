// Which job to apply to first (SPEC.md, 2.7, A127 and A140): Claude's two
// estimates, a little for how recent the posting is, and the owner's preferred
// places. Every job that is still open is listed, however old: the owner is
// catching up on the season, so age moves a posting by 10 points at most. A
// job of the public list gives up a few points, as nobody read its posting.

import type { RoughScore } from "../data/public-list";
import type { Rating } from "../data/ratings";
import type { OpenMatch } from "../data/today";
import { paysTooLittle, type Paid } from "./pay";
import { DAY_MS } from "./schedule";

/** Points for each step of a 1 to 5 score: 40 at most for each score. */
export const POINTS_PER_STEP = 8;
/** Points for a posting of today, falling evenly to none after RECENT_DAYS. */
export const RECENT_POINTS = 10;
export const RECENT_DAYS = 90;
export const PREFERRED_POINTS = 10;
/** The scores a job counts with until it has some: the middle. */
export const UNRATED_SCORE = 3;
/** What a job of the public list gives up, one step of a score: nobody read its posting. */
export const ROUGH_POINTS = 8;
/** A posting is new for a week; after that it is one to catch up on. */
export const NEW_DAYS = 7;
/** The lowest chance that still makes an older posting worth catching up on. */
export const DECENT_CHANCE = 3;

export interface Points {
  total: number;
  experience: number;
  chance: number;
  recent: number;
  preferred: number;
  /** What a rough score gives up; 0 for a match. */
  rough: number;
}

/** Whole days since the posting went up; 0 for a date still to come. */
export function ageInDays(postedAt: Date, now: Date): number {
  return Math.max(0, Math.floor((now.getTime() - postedAt.getTime()) / DAY_MS));
}

export function ageText(postedAt: Date, now: Date): string {
  const days = ageInDays(postedAt, now);
  return days === 0 ? "today" : days === 1 ? "1 day ago" : `${days} days ago`;
}

/** What the order needs of a match, or of a job of the public list. */
type Ranked = Pick<OpenMatch, "postingId" | "postedAt" | "preferredLocation"> &
  ({ source: "match"; rating: Rating | null } | { source: "list"; rough: RoughScore | null });

/** The two scores of a job, or null while it has none. */
export function scoresOf(job: Ranked): { experience: number; chance: number } | null {
  return job.source === "match" ? job.rating : job.rough;
}

export function pointsOf(job: Ranked, now: Date): Points {
  const scores = scoresOf(job);
  const experience = POINTS_PER_STEP * (scores?.experience ?? UNRATED_SCORE);
  const chance = POINTS_PER_STEP * (scores?.chance ?? UNRATED_SCORE);
  const left = Math.max(0, 1 - ageInDays(job.postedAt, now) / RECENT_DAYS);
  const recent = Math.round(RECENT_POINTS * left);
  const preferred = job.preferredLocation ? PREFERRED_POINTS : 0;
  const rough = job.source === "list" ? ROUGH_POINTS : 0;
  const total = experience + chance + recent + preferred - rough;
  return { total, experience, chance, recent, preferred, rough };
}

/** "low-pay" holds what the other views leave out, and is there only with a lowest pay (A148). */
export const VIEWS = ["all", "new", "catch-up", "low-pay"] as const;
export type View = (typeof VIEWS)[number];
export const VIEW_LABELS: Record<View, string> = {
  all: "All",
  new: "New this week",
  "catch-up": "Catch up",
  "low-pay": "Low pay",
};

export function inView(job: Ranked & Paid, view: View, now: Date, lowestPay: number | null): boolean {
  const tooLow = paysTooLittle(job, lowestPay);
  if (view === "low-pay" || tooLow) {
    return view === "low-pay" && tooLow;
  }
  if (view === "all") {
    return true;
  }
  const isNew = ageInDays(job.postedAt, now) < NEW_DAYS;
  if (view === "new") {
    return isNew;
  }
  const scores = scoresOf(job);
  return !isNew && (scores === null || scores.chance >= DECENT_CHANCE);
}

export const SORTS = ["best", "newest", "experience", "chance"] as const;
export type Sort = (typeof SORTS)[number];
export const SORT_LABELS: Record<Sort, string> = {
  best: "Best first",
  newest: "Newest",
  experience: "Experience",
  chance: "Chance",
};

/** The jobs in the chosen order; equal ones by total, then matches first, then newest, then ID. */
export function sorted<T extends Ranked>(jobs: readonly T[], sort: Sort, now: Date): T[] {
  const keyed = jobs.map((job) => ({ job, points: pointsOf(job, now) }));
  const first = (item: (typeof keyed)[number]): number => {
    switch (sort) {
      case "best":
        return item.points.total;
      case "newest":
        return item.job.postedAt.getTime();
      case "experience":
        return item.points.experience;
      case "chance":
        return item.points.chance;
    }
  };
  keyed.sort(
    (a, b) =>
      first(b) - first(a) ||
      b.points.total - a.points.total ||
      a.points.rough - b.points.rough ||
      b.job.postedAt.getTime() - a.job.postedAt.getTime() ||
      (a.job.postingId < b.job.postingId ? -1 : 1),
  );
  return keyed.map((item) => item.job);
}

function oneOf<T extends string>(allowed: readonly T[], value: string | undefined, usual: T): T {
  return allowed.find((item) => item === value) ?? usual;
}

export function parseView(value: string | undefined): View {
  return oneOf(VIEWS, value, "all");
}

export function parseSort(value: string | undefined): Sort {
  return oneOf(SORTS, value, "best");
}

/** The address of Apply next with a view and an order, without the usual ones; a change starts at page 1. */
export function todayHref(view: View, sort: Sort, page = 1): string {
  const params = new URLSearchParams();
  if (view !== "all") params.set("show", view);
  if (sort !== "best") params.set("sort", sort);
  if (page > 1) params.set("page", String(page));
  const text = params.toString();
  return text === "" ? "/" : `/?${text}`;
}
