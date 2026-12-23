// A job typed in (SPEC.md, A137).
import { describe, expect, it } from "vitest";

import type { AddedJob } from "../../src/rules/outside";
import type { StageChange } from "../../src/rules/stages";
import { NOW, P } from "./seed";
import { NO_DATABASE, useSite } from "./site";

describe.skipIf(NO_DATABASE)("a job typed in", () => {
  const site = useSite();
  const set = async (change: StageChange) => (await site.source.setStage(change)).state;

  const typed = (changes: Partial<AddedJob> = {}): AddedJob => ({
    key: "https://jobs.example.com/typed",
    company: "Example Omega",
    title: "Typed Intern",
    location: null,
    url: "https://jobs.example.com/typed",
    stage: "interested",
    appliedOn: null,
    note: "From a friend",
    ...changes,
  });
  const find = async (title: string) => (await site.source.applications()).find((item) => item.title === title);

  it("is stored with its note, once", async () => {
    expect(await site.source.addJob(typed())).toEqual({ state: "added" });
    const found = await find("Typed Intern");
    expect(found).toMatchObject({
      outside: true,
      company: "Example Omega",
      url: "https://jobs.example.com/typed",
      stage: "interested",
      appliedOn: null,
      note: "From a friend",
    });
    const already = { state: "already", company: "Example Omega", title: "Typed Intern", stage: "interested" };
    // The same link, or the same role at the same company.
    expect(await site.source.addJob(typed({ title: "Other name" }))).toEqual(already);
    expect(await site.source.addJob(typed({ key: "k", url: null, company: "Example Omega, Inc.", title: "typed intern" }))).toEqual(already);

    // Taken off the page, it can be added again, on the row it has.
    expect(await set({ postingId: found?.postingId ?? "", stage: "cleared", appliedOn: null })).toBe("saved");
    expect(await site.source.addJob(typed({ stage: "applied", appliedOn: "2027-01-12" }))).toEqual({ state: "added" });
    expect(await find("Typed Intern")).toMatchObject({ postingId: found?.postingId, stage: "applied", appliedOn: "2027-01-12" });
  });

  it("keeps the day it was applied to under a later stage", async () => {
    const job = typed({ key: "Example Omega | OA Intern", url: null, title: "OA Intern", note: null, stage: "oa_todo", appliedOn: "2027-01-03" });
    expect(await site.source.addJob(job)).toEqual({ state: "added" });
    expect(await find("OA Intern")).toMatchObject({ stage: "oa_todo", appliedOn: "2027-01-03", url: null, note: null });
  });

  it("is tracked as the posting when this tool holds it", async () => {
    expect((await site.source.today(NOW)).matches.map((item) => item.postingId)).toContain(P.robotics);
    const job = typed({ key: "c", url: null, company: "Example Alpha", title: "Robotics Internship (Summer 2027)", stage: "applied", appliedOn: "2027-01-14" });
    expect(await site.source.addJob(job)).toEqual({ state: "added" });
    expect(await find("Robotics Internship (Summer 2027)")).toBeUndefined();
    expect(await find("Robotics Intern")).toMatchObject({
      postingId: P.robotics,
      outside: false,
      stage: "applied",
      appliedOn: "2027-01-14",
      note: "From a friend",
    });
    expect((await site.source.today(NOW)).matches.map((item) => item.postingId)).not.toContain(P.robotics);
    // The posting has a stage now, so the same role is here already.
    const again = typed({ key: "d", url: null, company: "Example Alpha", title: "Robotics Intern, 2027" });
    expect(await site.source.addJob(again)).toMatchObject({ state: "added" });
    expect(await site.source.addJob({ ...again, key: "e", title: "Robotics Intern" })).toMatchObject({ state: "already", stage: "applied" });
  });
});
