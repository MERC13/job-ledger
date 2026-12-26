// The owner's notes on jobs (SPEC.md, A145).
import { describe, expect, it } from "vitest";

import { oneList } from "../../src/rules/one-list";
import type { AddedJob, OutsideJob } from "../../src/rules/outside";
import { parseListedQuery, TRACKER_LINK } from "../../src/rules/public-list";
import type { Stage } from "../../src/rules/stages";
import { listedJobs, listId } from "./listed";
import { NOW, P } from "./seed";
import { NO_DATABASE, useSite } from "./site";

describe.skipIf(NO_DATABASE)("a note on a job", () => {
  const site = useSite();
  const { entry, reached } = listedJobs(site);
  const write = async (postingId: string, note: string) => (await site.source.setNote({ postingId, note })).state;
  const stage = (postingId: string, to: Stage) => site.source.setStage({ postingId, stage: to, appliedOn: null });
  const onApplyNext = async (postingId: string) => (await site.source.today(NOW)).notes.get(postingId);
  const tracked = async (title: string) => (await site.source.applications()).find((job) => job.title === title);
  const rows = async () => (await site.admin.query("select count(*)::int as n from job_ledger.job_notes")).rows[0].n;

  it("is stored once for a posting, changed, and taken away", async () => {
    expect(await write(P.robotics, "One\ntwo")).toBe("saved");
    expect(await write(P.robotics, "One\ntwo")).toBe("unchanged");
    expect(await onApplyNext(P.robotics)).toBe("One\ntwo");
    expect((await site.source.posting(P.robotics))?.note).toBe("One\ntwo");

    expect(await write(P.robotics, "Three")).toBe("saved");
    expect(await onApplyNext(P.robotics)).toBe("Three");
    expect(await write(P.robotics, "")).toBe("saved");
    expect(await write(P.robotics, "")).toBe("unchanged");
    expect(await onApplyNext(P.robotics)).toBeUndefined();
    expect((await site.source.posting(P.robotics))?.note).toBeNull();
    expect(await rows()).toBe(3);
  });

  it("does not change a job's stage, nor put it on Applications", async () => {
    await write(P.robotics, "Only a note");
    expect((await site.source.applications()).map((job) => job.postingId)).not.toContain(P.robotics);
    await stage(P.robotics, "applied");
    expect(await tracked("Robotics Intern")).toMatchObject({ stage: "applied", note: "Only a note" });
  });

  it("is refused for a job that is not stored", async () => {
    const before = await rows();
    for (const id of ["greenhouse:none:1", "outside:999", `listed:${listId(9)}`]) {
      expect(await write(id, "x"), id).toBe("unknown_posting");
    }
    expect(await rows()).toBe(before);
  });

  it("takes the place of the one a job was added with", async () => {
    const job: AddedJob = {
      key: "https://jobs.example.com/typed",
      company: "Example Omega",
      title: "Typed Intern",
      location: null,
      url: "https://jobs.example.com/typed",
      stage: "applied",
      appliedOn: null,
      note: "From a friend",
    };
    await site.source.addJob(job);
    const id = (await tracked("Typed Intern"))?.postingId ?? "";
    expect(await write(id, "From a friend")).toBe("unchanged");
    expect(await write(id, "Portal")).toBe("saved");
    expect((await tracked("Typed Intern"))?.note).toBe("Portal");
    expect(await write(id, "")).toBe("saved");
    expect((await tracked("Typed Intern"))?.note).toBeNull();
  });

  it("leaves a job of the public list where it is, and stays with it", async () => {
    await entry(1);
    const id = `listed:${listId(1)}`;
    const listed = async () => {
      const { matches, listed: jobs, tracked: all } = await site.source.today(NOW);
      return oneList(matches, jobs, all).jobs.filter((job) => job.source === "list").map((job) => [job.postingId, job.stage]);
    };
    expect(await write(id, "Ask first")).toBe("saved");
    expect(await listed()).toEqual([[id, "cleared"]]);
    expect(await onApplyNext(id)).toBe("Ask first");
    const page = await site.source.publicList(parseListedQuery({}));
    expect([page.rows.map((job) => job.postingId), page.notes.get(id)]).toEqual([[id], "Ask first"]);
    expect(await tracked("Listed role 1")).toBeUndefined();

    // Applied to, it is on Applications with its note.
    expect(await stage(id, "applied")).toMatchObject({ state: "saved", before: { stage: "cleared" } });
    expect(await tracked("Listed role 1")).toMatchObject({ stage: "applied", note: "Ask first" });
  });

  it("is found under the posting that a listed job turned out to be", async () => {
    await entry(2);
    await write(`listed:${listId(2)}`, "Noted on the list");
    await reached(2, P.epsilon);
    expect(await onApplyNext(P.epsilon)).toBe("Noted on the list");
    // The posting's own note is the one to show, also when it is taken away.
    await write(P.epsilon, "Noted here");
    expect(await onApplyNext(P.epsilon)).toBe("Noted here");
    await write(P.epsilon, "");
    expect(await onApplyNext(P.epsilon)).toBeUndefined();
  });

  it("does not keep an import from storing the job's stage", async () => {
    await entry(3);
    await write(`listed:${listId(3)}`, "Before the import");
    const job: OutsideJob = {
      key: `${TRACKER_LINK}${listId(3)}`,
      company: "Example Sigma",
      title: "Listed role 3",
      location: null,
      url: null,
      stage: "oa_todo",
      appliedOn: "2027-01-08",
    };
    expect((await site.source.importJobs([job])).map((each) => each.change)).toEqual(["add"]);
    expect(await tracked("Listed role 3")).toMatchObject({
      stage: "oa_todo",
      appliedOn: "2027-01-08",
      note: "Before the import",
    });
  });
});
