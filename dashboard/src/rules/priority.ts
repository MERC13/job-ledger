// Which match to apply to first (SPEC.md, 2.7 and A127): Claude's two
// estimates, a little for how recent the posting is, and the owner's preferred
// places. Every match that is still open is listed, however old: the owner is
// catching up on the season, so age moves a posting by 10 points at most.

import type { Rating } from "../data/ratings";
import type { OpenMatch } from "../data/today";
import { DAY_MS } from "./schedule";

/** Points for each step of a 1 to 5 score: 40 at most for each score. */
export const POINTS_PER_STEP = 8;
/** Points for a posting of today, falling evenly to none after RECENT_DAYS. */
export const RECENT_POINTS = 10;
export const RECENT_DAYS = 90;
export const PREFERRED_POINTS = 10;
/** The scores a match counts with until it is rated: the middle. */
export const UNRATED_SCORE = 3;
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
}

/** Whole days since the posting went up; 0 for a date still to come. */
export function ageInDays(postedAt: Date, now: Date): number {
  return Math.max(0, Math.floor((now.getTime() - postedAt.getTime()) / DAY_MS));
}

export function ageText(postedAt: Date, now: Date): string {
  const days = ageInDays(postedAt, now);
  return days === 0 ? "today" : days === 1 ? "1 day ago" : `${days} days ago`;
}

type Ranked = Pick<OpenMatch, "postingId" | "postedAt" | "preferredLocation"> & {
  rating: Rating | null;
};

export function pointsOf(posting: Ranked, now: Date): Points {
  const experience = POINTS_PER_STEP * (posting.rating?.experience ?? UNRATED_SCORE);
  const chance = POINTS_PER_STEP * (posting.rating?.chance ?? UNRATED_SCORE);
  const left = Math.max(0, 1 - ageInDays(posting.postedAt, now) / RECENT_DAYS);
  const recent = Math.round(RECENT_POINTS * left);
  const preferred = posting.preferredLocation ? PREFERRED_POINTS : 0;
  return { total: experience + chance + recent + preferred, experience, chance, recent, preferred };
}

export const VIEWS = ["all", "new", "catch-up"] as const;
export type View = (typeof VIEWS)[number];
export const VIEW_LABELS: Record<View, string> = {
  all: "All",
  new: "New this week",
  "catch-up": "Catch up",
};

export function inView(posting: Ranked, view: View, now: Date): boolean {
  if (view === "all") {
    return true;
  }
  const isNew = ageInDays(posting.postedAt, now) < NEW_DAYS;
  if (view === "new") {
    return isNew;
  }
  return !isNew && (posting.rating === null || posting.rating.chance >= DECENT_CHANCE);
}

export const SORTS = ["best", "newest", "experience", "chance"] as const;
export type Sort = (typeof SORTS)[number];
export const SORT_LABELS: Record<Sort, string> = {
  best: "Best first",
  newest: "Newest",
  experience: "Experience",
  chance: "Chance",
};

/** The postings in the chosen order; equal ones by total, then newest, then ID. */
export function sorted<T extends Ranked>(postings: readonly T[], sort: Sort, now: Date): T[] {
  const keyed = postings.map((posting) => ({ posting, points: pointsOf(posting, now) }));
  const first = (item: (typeof keyed)[number]): number => {
    switch (sort) {
      case "best":
        return item.points.total;
      case "newest":
        return item.posting.postedAt.getTime();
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
      b.posting.postedAt.getTime() - a.posting.postedAt.getTime() ||
      (a.posting.postingId < b.posting.postingId ? -1 : 1),
  );
  return keyed.map((item) => item.posting);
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

/** The address of Today with a view and an order, without the usual ones. */
export function todayHref(view: View, sort: Sort): string {
  const params = new URLSearchParams();
  if (view !== "all") params.set("show", view);
  if (sort !== "best") params.set("sort", sort);
  const text = params.toString();
  return text === "" ? "/" : `/?${text}`;
}
