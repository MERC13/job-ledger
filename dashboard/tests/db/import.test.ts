// Importing the owner's own list (SPEC.md, A131 to A133).
import { describe, expect, it } from "vitest";

import type { OutsideJob } from "../../src/rules/outside";
import { hasApplyDay, type StageChange } from "../../src/rules/stages";
import { NOW, P } from "./seed";
import { NO_DATABASE, useSite } from "./site";

describe.skipIf(NO_DATABASE)("jobs from the owner's own list", () => {
  const site = useSite();
  const set = async (change: StageChange) => (await site.source.setStage(change)).state;

  const outside = (key: string, changes: Partial<OutsideJob> = {}): OutsideJob => ({
    key: `https://simplify.example.com/${key}`,
    company: "Example Omicron",
    title: `Role ${key} Intern`,
    location: "Example City",
    url: `https://simplify.example.com/${key}`,
    stage: "applied",
    appliedOn: "2026-10-02",
    ...changes,
  });
  const JOBS = [
    outside("applied"),
    outside("saved", { stage: "interested", appliedOn: null, location: null, url: null }),
    outside("rejected", { stage: "rejected", appliedOn: "2026-09-01" }),
    outside("undated", { appliedOn: null }),
    // The same job as a posting of this tool, under a season's name.
    outside("linked", { company: "Example Alpha, Inc.", title: "Firmware Internship (Summer 2027)" }),
  ];
  const find = async (title: string) =>
    (await site.source.applications()).find((item) => item.title === title);

  it("are planned without storing anything", async () => {
    const plan = await site.source.planJobs(JOBS);
    expect(plan.map((item) => [item.change, item.posting?.postingId ?? null])).toEqual([
      ["add", null],
      ["add", null],
      ["add", null],
      ["add", null],
      ["add", P.firmware],
    ]);
    const stored = await site.admin.query("select 1 from job_ledger.outside_jobs");
    expect(stored.rowCount).toBe(0);
  });

  it("are stored once, with their day and stage, and one held here is tracked as the posting", async () => {
    expect((await site.source.today(NOW)).matches.map((item) => item.postingId)).toContain(P.firmware);
    const inStageApplied = async () => (await site.source.applications()).filter((item) => item.stage === "applied").length;
    const before = await inStageApplied();
    await site.source.importJobs(JOBS);
    const again = await site.source.importJobs(JOBS);
    expect(again.map((item) => item.change)).toEqual(["none", "none", "none", "none", "none"]);

    expect(await find("Role applied Intern")).toMatchObject({
      postingId: expect.stringMatching(/^outside:[1-9]\d*$/) as unknown,
      outside: true,
      company: "Example Omicron",
      location: "Example City",
      url: "https://simplify.example.com/applied",
      applyUrl: null,
      isOpen: true,
      stage: "applied",
      appliedOn: "2026-10-02",
      note: null,
    });
    expect(await find("Role saved Intern")).toMatchObject({ stage: "interested", appliedOn: null, url: null });
    expect(await find("Role rejected Intern")).toMatchObject({ stage: "rejected", appliedOn: "2026-09-01" });
    expect(await find("Role undated Intern")).toMatchObject({ stage: "applied", appliedOn: null });
    expect(await find("Firmware Internship (Summer 2027)")).toBeUndefined();
    expect(await find("Firmware Intern")).toMatchObject({
      postingId: P.firmware,
      outside: false,
      stage: "applied",
      appliedOn: "2026-10-02",
    });

    // Its posting is taken, so another job of that name is not linked to it,
    // and a stage stored on the job itself does not list it a second time.
    const twin = outside("twin", { company: "Example Alpha", title: "Firmware Intern" });
    expect((await site.source.planJobs([twin]))[0]).toMatchObject({ change: "add", posting: null });
    await site.admin.query(
      "insert into job_ledger.outside_status (outside_job_id, status) select outside_job_id, 'applied' from job_ledger.outside_jobs where posting_id = $1",
      [P.firmware],
    );
    expect(await find("Firmware Internship (Summer 2027)")).toBeUndefined();

    const today = await site.source.today(NOW);
    expect(today.matches.map((item) => item.postingId)).not.toContain(P.firmware);
    expect(await inStageApplied()).toBe(before + 3);
    // Applied to, whatever came after; not the ones only saved.
    const applied = today.tracked.filter((item) => hasApplyDay(item.stage)).map((item) => item.title);
    expect(applied).toEqual(
      expect.arrayContaining(["Role applied Intern", "Role rejected Intern", "Role undated Intern", "Firmware Intern"]),
    );
    expect(applied).not.toContain("Role saved Intern");
    // Stored at one moment, so the latest applied to comes first, and one without a day last.
    const order = (await site.source.applications()).filter((item) => item.outside).map((item) => item.title);
    expect(order.slice(0, 2)).toEqual(["Role applied Intern", "Role rejected Intern"]);
  });

  it("take a stage from the menu, which a later import keeps", async () => {
    const saved = await find("Role saved Intern");
    const applied = await find("Role applied Intern");
    if (saved === undefined || applied === undefined) {
      throw new Error("unreachable");
    }
    const oa = { postingId: applied.postingId, stage: "oa_todo", appliedOn: null } as const;
    expect(await set(oa)).toBe("saved");
    expect(await set(oa)).toBe("unchanged");
    expect(await set({ ...oa, postingId: "outside:999999" })).toBe("unknown_posting");

    // Applied to in the list since: the saved job moves on, the other stays.
    const later = JOBS.map((job) =>
      job.stage === "interested" ? { ...job, stage: "applied" as const, appliedOn: "2027-01-12" } : job,
    );
    const plan = await site.source.importJobs(later);
    expect(plan.map((item) => item.change)).toEqual(["none", "advance", "none", "none", "none"]);
    expect(await find("Role saved Intern")).toMatchObject({ stage: "applied", appliedOn: "2027-01-12" });
    expect(await find("Role applied Intern")).toMatchObject({ stage: "oa_todo", appliedOn: "2026-10-02" });

    // Taken away here, it stays away.
    expect(await set({ postingId: saved.postingId, stage: "cleared", appliedOn: null })).toBe("saved");
    expect(await find("Role saved Intern")).toBeUndefined();
    expect((await site.source.importJobs(later)).every((item) => item.change === "none")).toBe(true);
    expect(await find("Role saved Intern")).toBeUndefined();

    // The latest change of all comes first: later than the invented story's
    // clock and than the real one, whichever is ahead when this runs.
    await site.admin.query(
      `insert into job_ledger.outside_status (outside_job_id, status, recorded_at)
       values ($1, 'oa_done', greatest(now(), $2::timestamptz) + interval '1 minute')`,
      [applied.postingId.replace("outside:", ""), NOW],
    );
    expect((await site.source.applications())[0]).toMatchObject({
      postingId: applied.postingId,
      outside: true,
      stage: "oa_done",
    });
  });

  it("never change a stage the owner gave the posting", async () => {
    expect(await set({ postingId: P.controls, stage: "oa_done", appliedOn: null })).toBe("saved");
    const plan = await site.source.importJobs([
      outside("kept", { company: "Example Alpha", title: "Controls Intern, 50% travel" }),
    ]);
    expect(plan[0]?.posting?.postingId).toBe(P.controls);
    expect(await find("Controls Intern, 50% travel")).toMatchObject({ stage: "oa_done" });
    expect(await set({ postingId: P.controls, stage: "cleared", appliedOn: null })).toBe("saved");
  });
});
