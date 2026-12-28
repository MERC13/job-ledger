// The order of the jobs and the views (A127 and A140).
import { describe, expect, it } from "vitest";

import {
  ageInDays,
  ageText,
  inView,
  parseSort,
  parseView,
  pointsOf,
  SORTS,
  sorted,
  todayHref,
  type View,
  VIEWS,
} from "../../src/rules/priority";

const NOW = new Date("2027-01-15T20:00:00Z");

function match(postingId: string, days: number, scores: [number, number] | null, preferredLocation = false) {
  return {
    source: "match" as const,
    postingId,
    stage: "cleared" as const,
    topPay: null as number | null,
    postedAt: new Date(NOW.getTime() - days * 86_400_000),
    preferredLocation,
    rating:
      scores === null
        ? null
        : {
            experience: scores[0],
            experienceReason: "Why.",
            chance: scores[1],
            chanceReason: "Why.",
            ratedAt: NOW,
            isCurrent: true,
          },
  };
}

/** A job of the public list with these scores. */
function listed(postingId: string, days: number, scores: [number, number] | null, preferredLocation = false) {
  const { postedAt } = match(postingId, days, null);
  const rough =
    scores === null ? null : { fits: true, experience: scores[0], chance: scores[1], reason: "Why." };
  return { source: "list" as const, postingId, postedAt, preferredLocation, rough };
}

const ids = (items: { postingId: string }[]) => items.map((item) => item.postingId);

describe("the points", () => {
  it("run from 16 to 100", () => {
    expect(pointsOf(match("a", 0, [5, 5], true), NOW)).toEqual({
      total: 100,
      experience: 40,
      chance: 40,
      recent: 10,
      preferred: 10,
      rough: 0,
    });
    expect(pointsOf(match("a", 200, [1, 1]), NOW).total).toBe(16);
  });

  it("count an unrated match as 3 and 3", () => {
    expect(pointsOf(match("a", 0, null), NOW)).toEqual(pointsOf(match("a", 0, [3, 3]), NOW));
  });

  it("are 8 fewer for a rough score, with or without one yet", () => {
    expect(pointsOf(listed("a", 0, [5, 5], true), NOW)).toEqual({
      total: 92,
      experience: 40,
      chance: 40,
      recent: 10,
      preferred: 10,
      rough: 8,
    });
    expect(pointsOf(listed("a", 200, [1, 1]), NOW).total).toBe(8);
    expect(pointsOf(listed("a", 0, null), NOW)).toEqual(pointsOf(listed("a", 0, [3, 3]), NOW));
  });

  it("fade with age, evenly over 90 days, and never by more than 10", () => {
    const recent = [0, 9, 45, 81, 90, 400].map((days) => pointsOf(match("a", days, null), NOW).recent);
    expect(recent).toEqual([10, 9, 5, 1, 0, 0]);
  });
});

describe("the order", () => {
  it("puts a strong older job before a weaker new one", () => {
    const list = [match("new", 0, [3, 3]), match("old", 100, [4, 4]), match("near", 100, [3, 3], true)];
    expect(ids(sorted(list, "best", NOW))).toEqual(["old", "new", "near"]);
  });

  it("follows the chosen order, then the points", () => {
    const list = [
      match("a", 3, [2, 5]),
      match("b", 1, [5, 1]),
      match("c", 2, [5, 2]),
      match("d", 50, [4, 5]),
    ];
    // "a" and "c" have the same points, so the newer one goes first.
    expect(ids(sorted(list, "best", NOW))).toEqual(["d", "c", "a", "b"]);
    expect(ids(sorted(list, "newest", NOW))).toEqual(["b", "c", "a", "d"]);
    expect(ids(sorted(list, "experience", NOW))).toEqual(["c", "b", "d", "a"]);
    expect(ids(sorted(list, "chance", NOW))).toEqual(["d", "a", "c", "b"]);
    expect(ids(list)).toEqual(["a", "b", "c", "d"]);
  });

  it("puts a match before a listed job with the same numbers, and a better listed job before both", () => {
    const list = [listed("a", 0, [4, 4]), listed("b", 0, [5, 5]), match("c", 0, [4, 4])];
    expect(ids(sorted(list, "best", NOW))).toEqual(["b", "c", "a"]);
    expect(ids(sorted(list, "experience", NOW))).toEqual(["b", "c", "a"]);
    expect(ids(sorted(list, "chance", NOW))).toEqual(["b", "c", "a"]);
  });

  it("gives a tie to the match, however new the listed job is", () => {
    const list = [listed("a", 0, [4, 4]), match("b", 72, [4, 4])];
    expect(list.map((job) => pointsOf(job, NOW).total)).toEqual([66, 66]);
    expect(ids(sorted(list, "best", NOW))).toEqual(["b", "a"]);
    expect(ids(sorted(list, "newest", NOW))).toEqual(["a", "b"]);
  });

  it("is the same whatever order equal postings come in", () => {
    const list = [match("b", 1, null), match("a", 1, null)];
    expect(ids(sorted(list, "best", NOW))).toEqual(["a", "b"]);
    expect(ids(sorted(list.toReversed(), "best", NOW))).toEqual(["a", "b"]);
  });
});

describe("the views", () => {
  const list = [
    match("today", 0, [1, 1]),
    match("six", 6, null),
    match("seven", 7, [1, 3]),
    match("old-good", 95, [2, 4]),
    match("old-poor", 95, [5, 2]),
    match("old-unrated", 95, null),
    listed("listed-new", 1, [1, 1]),
    listed("listed-good", 8, [1, 3]),
    listed("listed-poor", 8, [5, 2]),
    listed("listed-unscored", 8, null),
  ];
  const seen = (view: View, lowestPay: number | null = null) =>
    ids(list.filter((item) => inView(item, view, NOW, lowestPay)));

  it("show everything, the last week, or older jobs with a decent chance", () => {
    expect(seen("all")).toHaveLength(10);
    expect(seen("new")).toEqual(["today", "six", "listed-new"]);
    expect(seen("catch-up")).toEqual(["seven", "old-good", "old-unrated", "listed-good", "listed-unscored"]);
  });

  it("keep a match that pays too little apart from every other view", () => {
    const paid = [
      { ...match("low-new", 1, [5, 5]), topPay: 29 },
      { ...match("low-old", 30, [5, 5]), topPay: 29 },
      { ...match("enough", 1, [5, 5]), topPay: 30 },
      match("not-stated", 1, [5, 5]),
      listed("on-the-list", 1, [5, 5]),
    ];
    const at = (view: View, lowestPay: number | null) =>
      ids(paid.filter((item) => inView(item, view, NOW, lowestPay)));
    expect(at("low-pay", 30)).toEqual(["low-new", "low-old"]);
    expect(at("all", 30)).toEqual(["enough", "not-stated", "on-the-list"]);
    expect(at("new", 30)).toEqual(["enough", "not-stated", "on-the-list"]);
    expect(at("catch-up", 30)).toEqual([]);
    expect(at("low-pay", null)).toEqual([]);
    expect(at("all", null)).toHaveLength(5);
    expect(seen("low-pay", 30)).toEqual([]);
  });

  it("are read from the address, and anything else is the usual one", () => {
    expect(VIEWS.map((view) => parseView(view))).toEqual([...VIEWS]);
    expect(SORTS.map((sort) => parseSort(sort))).toEqual([...SORTS]);
    expect([parseView("x"), parseView(undefined), parseSort("x")]).toEqual(["all", "all", "best"]);
    expect(todayHref("all", "best")).toBe("/");
    expect(todayHref("catch-up", "chance")).toBe("/?show=catch-up&sort=chance");
    expect(todayHref("all", "best", 1)).toBe("/");
    expect(todayHref("new", "best", 3)).toBe("/?show=new&page=3");
    expect(todayHref("low-pay", "best")).toBe("/?show=low-pay");
  });
});

describe("the age", () => {
  it("is in whole days, never below zero", () => {
    expect(ageInDays(new Date("2027-01-16T20:00:00Z"), NOW)).toBe(0);
    expect(ageText(new Date("2027-01-15T01:00:00Z"), NOW)).toBe("today");
    expect(ageText(new Date("2027-01-14T01:00:00Z"), NOW)).toBe("1 day ago");
    expect(ageText(new Date("2026-10-17T20:00:00Z"), NOW)).toBe("90 days ago");
  });
});
