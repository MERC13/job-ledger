// The matches and the public list's jobs as one list (SPEC.md, A140). Invented jobs.
import { describe, expect, it } from "vitest";

import { JOBS_SHOWN, leftText, oneList, pageOf } from "../../src/rules/one-list";
import { sorted } from "../../src/rules/priority";
import { STAGES, TO_APPLY, type Stage } from "../../src/rules/stages";
import { listedJob, openMatch } from "./jobs";

const NOW = new Date("2027-01-15T20:00:00Z");

const day = (n: number) => new Date(Date.UTC(2027, 0, n));

function shown(...args: Parameters<typeof oneList>) {
  const { jobs, repeats } = oneList(...args);
  return { ids: jobs.map((job) => job.postingId), repeats };
}

describe("one list", () => {
  it("holds the matches and the listed jobs, each with where it is from", () => {
    const { jobs, repeats } = oneList([openMatch()], [listedJob()], []);
    expect(jobs).toEqual([
      { ...openMatch(), source: "match" },
      { ...listedJob(), source: "list", times: 1 },
    ]);
    expect(repeats).toBe(0);
    expect(oneList([], [], [])).toEqual({ jobs: [], repeats: 0 });
  });

  it.each([
    ["the same names", "Example Alpha", "Robotics Intern"],
    ["other punctuation and case", "EXAMPLE ALPHA, Inc.", "robotics - intern"],
    ["one of the company's names", "Example Alpha (Example Omega)", "Robotics Intern"],
  ])("leaves out a listed job that is a match here: %s", (_, company, title) => {
    expect(shown([openMatch()], [listedJob({ company, title })], [])).toEqual({
      ids: [openMatch().postingId],
      repeats: 1,
    });
  });

  it.each([
    ["another company", "Example Alphabet", "Robotics Intern"],
    ["another role", "Example Alpha", "Robotics Intern, Arms"],
    ["another season", "Example Alpha", "Robotics Intern Summer 2027"],
  ])("keeps a listed job of %s", (_, company, title) => {
    expect(shown([openMatch()], [listedJob({ company, title })], []).repeats).toBe(0);
  });

  it("leaves out a role the owner applied to or put aside, and keeps one still to apply to", () => {
    for (const stage of Object.keys(STAGES) as Stage[]) {
      const application = { company: "Sigma / Example Sigma", title: "Vision Intern", stage };
      expect(shown([], [listedJob()], [application]).repeats, stage).toBe(TO_APPLY.includes(stage) ? 0 : 1);
    }
  });

  it("shows a repeated role once: the marked one, then a preferred place, then the newest", () => {
    const old = listedJob({ postingId: "listed:old", postedAt: day(1) });
    const recent = listedJob({ postingId: "listed:new", postedAt: day(9), title: "Vision Intern!" });
    const near = listedJob({ postingId: "listed:near", postedAt: day(2), preferredLocation: true });
    const marked = listedJob({ postingId: "listed:marked", postedAt: day(1), stage: "interested" });
    const first = (...jobs: ReturnType<typeof listedJob>[]) => {
      const { jobs: once, repeats } = oneList([], jobs, []);
      expect(oneList([], jobs.toReversed(), [])).toEqual({ jobs: once, repeats });
      return once.map((job) => [job.postingId, job.source === "list" ? job.times : null, repeats]);
    };
    expect(first(old, recent)).toEqual([["listed:new", 2, 1]]);
    expect(first(old, recent, near)).toEqual([["listed:near", 3, 2]]);
    expect(first(old, recent, near, marked)).toEqual([["listed:marked", 4, 3]]);
    // Nothing tells them apart but their IDs.
    expect(first(old, { ...old, postingId: "listed:a" })).toEqual([["listed:a", 2, 1]]);
  });

  it("takes two jobs for one only when they share a name of the company themselves", () => {
    const both = listedJob({ postingId: "listed:both", company: "Example One / Two", postedAt: day(1) });
    const one = listedJob({ postingId: "listed:one", company: "Example One", postedAt: day(3) });
    const two = listedJob({ postingId: "listed:two", company: "Two", postedAt: day(2) });
    expect(shown([], [both, one, two], [])).toEqual({ ids: ["listed:one", "listed:two"], repeats: 1 });
    expect(shown([], [{ ...both, postedAt: day(4) }, one, two], [])).toEqual({ ids: ["listed:both"], repeats: 2 });
  });

  it("shows a posting once that two entries of the list lead to, whatever they call it", () => {
    const held = { postingId: "greenhouse:examplesigma:7", held: true };
    const jobs = [listedJob(held), listedJob({ ...held, title: "Vision Intern, Example City" })];
    expect(shown([], jobs, [])).toEqual({ ids: [held.postingId], repeats: 1 });
  });

  it("keeps every job of a company whose name has no letter it can compare", () => {
    const jobs = [listedJob({ postingId: "listed:a", company: "例" }), listedJob({ postingId: "listed:b", company: "例" })];
    expect(shown([openMatch({ company: "例", title: "Vision Intern" })], jobs, []).repeats).toBe(0);
  });

  it("is made and put in order at once for 2,000 listed jobs", () => {
    // Role N is at company N modulo 300, and roles 0 to 199 are listed twice.
    const listed = Array.from({ length: 2_000 }, (_, n) =>
      listedJob({
        postingId: `listed:${n}`,
        company: `Example ${n % 300} / Company ${n % 300}, Inc.`,
        title: `Role ${n % 1_800} Intern`,
        postedAt: day(1 + (n % 15)),
      }),
    );
    const matches = Array.from({ length: 100 }, (_, n) =>
      openMatch({ postingId: `greenhouse:example:${n}`, company: `Example ${n}`, title: `Role ${n} Intern` }),
    );
    const applications = Array.from({ length: 600 }, (_, n) => ({
      company: `Company ${(n + 100) % 300}`,
      title: `Role ${n + 100} Intern`,
      stage: "applied" as const,
    }));
    const started = performance.now();
    const { jobs, repeats } = oneList(matches, listed, applications);
    const page = pageOf(sorted(jobs, "best", NOW), 1);
    expect(performance.now() - started).toBeLessThan(500);
    // Left of the list: roles 700 to 1,799.
    expect([jobs.length, repeats, page.pages]).toEqual([100 + 1_100, 900, 40]);
  });
});

describe("a page of the jobs", () => {
  const jobs = Array.from({ length: 2 * JOBS_SHOWN + 1 }, (_, n) => n);

  it("has 30, and the last one what is left", () => {
    expect(JOBS_SHOWN).toBe(30);
    expect(pageOf(jobs, 1)).toEqual({ rows: jobs.slice(0, 30), page: 1, pages: 3 });
    expect(pageOf(jobs, 3)).toEqual({ rows: [60], page: 3, pages: 3 });
    expect(pageOf(jobs.slice(0, 60), 2)).toMatchObject({ page: 2, pages: 2 });
  });

  it("is the last one past the end, and one empty page when there are no jobs", () => {
    expect(pageOf(jobs, 99)).toEqual(pageOf(jobs, 3));
    expect(pageOf([], 4)).toEqual({ rows: [], page: 1, pages: 1 });
  });
});

describe("what stays on the list only", () => {
  it.each([
    [512, 40, "512 jobs that do not look like your kinds of role, and 40 not scored yet"],
    [1_512, 0, "1,512 jobs that do not look like your kinds of role"],
    [1, 1, "1 job that does not look like your kinds of role, and 1 not scored yet"],
    [0, 40, "40 jobs not scored yet"],
    [0, 1, "1 job not scored yet"],
    [0, 0, null],
  ])("is said for %j and %j", (otherRoles, notScored, expected) => {
    expect(leftText({ otherRoles, notScored })).toBe(expected);
  });
});
