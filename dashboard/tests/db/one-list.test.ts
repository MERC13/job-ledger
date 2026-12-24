// What of the public list is on Apply next, and what stays on the list only
// (SPEC.md, A140 and A141).
import { describe, expect, it } from "vitest";

import { oneList } from "../../src/rules/one-list";
import { parseListedQuery } from "../../src/rules/public-list";
import { undoSteps, type Stage } from "../../src/rules/stages";
import { listedJobs, listId } from "./listed";
import { NOW, P } from "./seed";
import { NO_DATABASE, useSite } from "./site";

describe.skipIf(NO_DATABASE)("Apply next's one list", () => {
  const site = useSite();
  const { entry, reached, scored } = listedJobs(site);

  /** The page's jobs from the list, as the page puts them together. */
  const listed = async () => {
    const { matches, listed: jobs, tracked } = await site.source.today(NOW);
    const { jobs: shown, repeats } = oneList(matches, jobs, tracked);
    return { titles: shown.filter((job) => job.source === "list").map((job) => job.title).sort(), repeats };
  };
  const rest = async (params: Record<string, string> = {}) => {
    const page = await site.source.publicList(parseListedQuery({ section: "all", rest: "1", ...params }));
    return { titles: page.rows.map((job) => job.title), total: page.total };
  };
  const leftOnList = async () => (await site.source.today(NOW)).leftOnList;

  it("is the matches alone before the list is read", async () => {
    expect(await site.source.today(NOW)).toMatchObject({
      listed: [],
      leftOnList: { otherRoles: 0, notScored: 0 },
    });
  });

  it("holds the list's jobs that fit, and those without a score in the likely sections", async () => {
    // Without a score: software, data and quant are shown, the others are not.
    await entry(1);
    await entry(2, { kind: "data" });
    await entry(3, { kind: "quant" });
    await entry(4, { kind: "hardware" });
    await entry(5, { kind: "product" });
    // With one, only the score decides.
    await entry(6, { kind: "other" });
    await scored(6);
    await entry(7);
    await scored(7, { fits: false, experience: 1, chance: 1 });

    expect(await listed()).toEqual({
      titles: ["Listed role 1", "Listed role 2", "Listed role 3", "Listed role 6"],
      repeats: 0,
    });
    const today = await site.source.today(NOW);
    expect(today.listed.map((job) => [job.title, job.rough])).toEqual([
      ["Listed role 6", { fits: true, experience: 4, chance: 3, reason: "Rough reason 6" }],
      ["Listed role 3", null],
      ["Listed role 2", null],
      ["Listed role 1", null],
    ]);
    expect(today.leftOnList).toEqual({ otherRoles: 1, notScored: 2 });
  });

  it("leaves the rest on the list's page, where a filter shows exactly those", async () => {
    const { otherRoles, notScored } = await leftOnList();
    expect(await rest()).toEqual({
      titles: ["Listed role 7", "Listed role 5", "Listed role 4"],
      total: otherRoles + notScored,
    });
    expect(await rest({ section: "hardware" })).toEqual({ titles: ["Listed role 4"], total: 1 });
    expect(await rest({ q: "role 7" })).toEqual({ titles: ["Listed role 7"], total: 1 });
    expect(await rest({ preferred: "1" })).toEqual({ titles: [], total: 0 });
    const page = await site.source.publicList(parseListedQuery({ rest: "1" }));
    expect(Object.fromEntries(page.counts.map((each) => [each.kind, each.count]))).toEqual({
      software: 1,
      hardware: 1,
      product: 1,
    });
    // Without the filter the page has them all, with their scores.
    const all = await site.source.publicList(parseListedQuery({ section: "all" }));
    expect(all.total).toBe(7);
    expect(all.rows.find((job) => job.title === "Listed role 7")?.rough).toEqual({
      fits: false,
      experience: 1,
      chance: 1,
      reason: "Rough reason 7",
    });
  });

  it("goes by the latest usable score of the company and the title, letter for letter", async () => {
    await scored(4, { title: "listed role 4" });
    await scored(4, { company_name: "Example Tau" });
    const unusable = { fits: null, experience: null, chance: null, reason: null, not_rated_cause: "output_invalid" };
    await scored(4, unusable);
    expect(await leftOnList()).toEqual({ otherRoles: 1, notScored: 2 });
    await scored(4, { experience: 2 });
    await scored(4, { experience: 5 });
    await scored(4, unusable);
    const today = await site.source.today(NOW);
    expect(today.listed.find((job) => job.title === "Listed role 4")?.rough?.experience).toBe(5);
    expect(today.leftOnList).toEqual({ otherRoles: 1, notScored: 1 });
  });

  it("keeps a job the owner is interested in, whatever its score or section", async () => {
    const before = await leftOnList();
    for (const [n, left] of [
      [5, { ...before, notScored: before.notScored - 1 }],
      [7, { ...before, otherRoles: before.otherRoles - 1 }],
    ] as const) {
      const id = `listed:${listId(n)}`;
      const change = await site.source.setStage({ postingId: id, stage: "interested", appliedOn: null });
      if (change.state !== "saved") {
        throw new Error(change.state);
      }
      expect((await listed()).titles).toContain(`Listed role ${n}`);
      expect((await rest()).titles).not.toContain(`Listed role ${n}`);
      expect(await leftOnList()).toEqual(left);
      await site.source.undoStage(id, undoSteps(change.before, change.after), change.after);
      expect(await leftOnList()).toEqual(before);
    }
  });

  it("holds a posting that waits for its decision, until it is judged", async () => {
    await entry(8);
    await reached(8, P.hardware);
    await scored(8);
    const held = (await site.source.today(NOW)).listed.find((job) => job.title === "Listed role 8");
    expect(held).toMatchObject({ postingId: P.hardware, held: true, rough: { experience: 4 } });

    await site.admin.query(
      `insert into job_ledger.decisions
         (posting_id, run_id, decided_at, content_hash, seen_event_id, matcher_version, outcome,
          decided_by, reason_category, reason, api_call_id)
       values ($1, $2, '2027-01-15T13:48:00Z', 'content', 1, 'mv-example-0002', 'match',
               'model', 'fits', 'Fits the hardware work', $3)`,
      [P.hardware, site.seeded.runs.today, site.seeded.calls.first],
    );
    const today = await site.source.today(NOW);
    expect(today.matches.map((match) => match.postingId)).toContain(P.hardware);
    expect(today.listed.map((job) => job.title)).not.toContain("Listed role 8");
    // The list's other entry for it, which no board's ID ties to the posting.
    await entry(9, { company_name: "Example Alpha, Inc.", title: "Hardware Intern" });
    const { titles, repeats } = await listed();
    expect(titles).not.toContain("Hardware Intern");
    expect(repeats).toBe(1);
  });

  it("has a match again as a listed job when its board is no longer read", async () => {
    const read = (listed: boolean) =>
      site.admin.query(
        `update job_ledger.boards set listed = $2, unlisted_at = case when not $2 then now() end
         where board_id = (select board_id from job_ledger.postings where posting_id = $1)`,
        [P.hardware, listed],
      );
    await read(false);
    const today = await site.source.today(NOW);
    expect(today.matches.map((match) => match.postingId)).not.toContain(P.hardware);
    expect(today.listed.map((job) => job.postingId)).toContain(P.hardware);
    await read(true);
    expect((await site.source.today(NOW)).listed.map((job) => job.postingId)).not.toContain(P.hardware);
  });

  it("keeps a job marked before this tool held it", async () => {
    const titles = async () => (await site.source.today(NOW)).listed.map((job) => job.title);
    const mark = (stage: Stage) =>
      site.admin.query(
        `insert into job_ledger.outside_status (outside_job_id, status)
         select outside_job_id, $2 from job_ledger.outside_jobs where source_key like '%' || $1`,
        [listId(7), stage],
      );
    await mark("interested");
    await reached(7, P.epsilon);
    expect(await titles()).toContain("Listed role 7");
    await mark("cleared");
    expect(await titles()).not.toContain("Listed role 7");
    await site.admin.query("delete from job_ledger.second_source_entries where entry_id = $1", [listId(7)]);
  });

  it("loses a job with its repeats when it gets a later stage, and has it back after Undo", async () => {
    const before = await listed();
    await site.admin.query(
      `insert into job_ledger.listed_jobs
       select 'twin', url, company_name, 'Listed Role 1', locations, kind, preferred_location, posted_at,
              first_listed_at, last_listed_at, last_run_id
       from job_ledger.listed_jobs where entry_id = $1`,
      [listId(1)],
    );
    expect(await listed()).toEqual({ ...before, repeats: before.repeats + 1 });

    const without = { titles: before.titles.filter((title) => title !== "Listed role 1"), repeats: before.repeats + 1 };
    for (const stage of ["applied", "dismissed", "rejected"] as const satisfies readonly Stage[]) {
      const appliedOn = stage === "applied" ? "2027-01-15" : null;
      const change = await site.source.setStage({ postingId: `listed:${listId(1)}`, stage, appliedOn });
      if (change.state !== "saved") {
        throw new Error(change.state);
      }
      // Its own entry leaves by its stage, and the other one as a repeat of it.
      expect(await listed(), stage).toEqual(without);
      const steps = undoSteps(change.before, change.after);
      const undone = await site.source.undoStage(`listed:${listId(1)}`, steps, change.after);
      expect(undone.state, stage).toBe("saved");
      expect((await listed()).titles, stage).toEqual(before.titles);
    }
    // Of the two, the one the owner marks is shown.
    await site.source.setStage({ postingId: "listed:twin", stage: "interested", appliedOn: null });
    expect((await listed()).titles).toContain("Listed Role 1");
  });
});
