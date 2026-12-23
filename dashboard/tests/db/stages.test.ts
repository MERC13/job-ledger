// Storing the stage of an application, and undoing it (SPEC.md, A123 and A138).
import { describe, expect, it, vi } from "vitest";

import { DatabaseError, withWrite } from "../../src/data/db";
import { settingsFrom } from "../../src/data/settings";
import {
  OFFERED,
  TO_APPLY,
  undoSteps,
  type SavedChange,
  type Stage,
  type StageChange,
} from "../../src/rules/stages";
import { NOW, P } from "./seed";
import { NO_DATABASE, useSite } from "./site";

describe.skipIf(NO_DATABASE)("the stage of an application", () => {
  const site = useSite();
  const set = async (change: StageChange) => (await site.source.setStage(change)).state;

  const rows = async (postingId: string) =>
    (
      await site.admin.query<{ status: string; applied_on: string | null; reason: string | null }>(
        `select status, applied_on::text, reason from job_ledger.owner_status
         where posting_id = $1 order by owner_status_id`,
        [postingId],
      )
    ).rows.map((row) => [row.status, row.applied_on, row.reason]);

  it("is stored as a new row, and a repeat stores nothing", async () => {
    const applied = { postingId: P.controls, stage: "applied", appliedOn: "2027-01-15" } as const;
    expect(await set(applied)).toBe("saved");
    expect(await set(applied)).toBe("unchanged");
    expect(await set({ ...applied, appliedOn: "2027-01-14" })).toBe("saved");
    expect(await set({ postingId: P.controls, stage: "oa_todo", appliedOn: null })).toBe("saved");
    expect(await set({ postingId: P.controls, stage: "oa_todo", appliedOn: null })).toBe("unchanged");
    expect(await rows(P.controls)).toEqual([
      ["applied", "2027-01-15", null],
      ["applied", "2027-01-14", null],
      ["oa_todo", null, null],
    ]);
    const today = await site.source.today(NOW);
    expect(today.matches.map((item) => item.postingId)).not.toContain(P.controls);
    expect(today.matchesInProgress).toBe(1);
    // A later stage keeps the day the application was sent.
    const tracked = (await site.source.applications()).find((item) => item.postingId === P.controls);
    expect(tracked).toMatchObject({ stage: "oa_todo", appliedOn: "2027-01-14", isOpen: true });
    expect((await site.source.posting(P.controls))?.appliedOn).toBe("2027-01-14");
  });

  it("starts over when it is taken away", async () => {
    expect(await set({ postingId: P.controls, stage: "cleared", appliedOn: null })).toBe("saved");
    expect((await site.source.applications()).map((item) => item.postingId)).not.toContain(P.controls);
    expect((await site.source.today(NOW)).matches.map((item) => item.postingId)).toContain(P.controls);
    expect(await set({ postingId: P.controls, stage: "interested", appliedOn: null })).toBe("saved");
    const tracked = (await site.source.applications()).find((item) => item.postingId === P.controls);
    expect(tracked).toMatchObject({ stage: "interested", appliedOn: null });
    // Nothing to take away stores nothing.
    expect(await set({ postingId: P.firmware, stage: "cleared", appliedOn: null })).toBe("unchanged");
    expect(await rows(P.firmware)).toEqual([]);
  });

  /** Saves a change and gives what the notice then holds. */
  const saved = async (stage: Stage, appliedOn: string | null = null): Promise<SavedChange> => {
    const result = await site.source.setStage({ postingId: P.controls, stage, appliedOn });
    if (result.state !== "saved") {
      throw new Error(result.state);
    }
    return { postingId: P.controls, before: result.before, after: result.after };
  };
  const undo = ({ postingId, before, after }: SavedChange) =>
    site.source.undoStage(postingId, undoSteps(before, after), after);

  it("comes with what was stored before it, and an undo puts that back", async () => {
    await set({ postingId: P.controls, stage: "cleared", appliedOn: null });
    const applied = { stage: "applied", appliedOn: "2027-01-05" };
    expect(await saved("applied", "2027-01-05")).toMatchObject({
      before: { stage: "cleared", appliedOn: null },
      after: applied,
    });
    // The page of the next change can be older than the corrected day: the database is not.
    await saved("applied", "2027-01-10");
    const oa = await saved("oa_todo");
    expect(oa).toMatchObject({
      before: { stage: "applied", appliedOn: "2027-01-10" },
      after: { stage: "oa_todo", appliedOn: "2027-01-10" },
    });
    expect(await undo(oa)).toMatchObject({ state: "saved", after: oa.before });
    const taken = await saved("cleared");
    expect(taken.after).toEqual({ stage: "cleared", appliedOn: null });
    expect(await undo(taken)).toMatchObject({ state: "saved", after: oa.before });
    expect((await site.source.posting(P.controls))?.appliedOn).toBe("2027-01-10");
  });

  it("has no day while it is still to apply to, whatever an earlier mistake stored", async () => {
    const mistake = await saved("interested");
    expect(mistake.after).toEqual({ stage: "interested", appliedOn: null });
    expect((await site.source.posting(P.controls))?.appliedOn).toBeNull();
    const find = async () => (await site.source.applications()).find((item) => item.postingId === P.controls);
    expect(await find()).toMatchObject({ stage: "interested", appliedOn: null });
    const applied = await saved("applied", "2027-01-14");
    expect(await undo(applied)).toMatchObject({ state: "saved", after: mistake.after });
    expect(await find()).toMatchObject({ stage: "interested", appliedOn: null });
  });

  it("is undone completely or not at all, and only while it is the latest change", async () => {
    const change = await saved("dismissed");
    const stored = await rows(P.controls);
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      // The second row cannot be stored, so the first is not either.
      const steps = [
        { stage: "cleared", appliedOn: null },
        { stage: "applied", appliedOn: "2027-02-30" },
      ] as const;
      await expect(site.source.undoStage(P.controls, steps, change.after)).rejects.toThrow(DatabaseError);
    } finally {
      spy.mockRestore();
    }
    expect(await rows(P.controls)).toEqual(stored);

    // Changed elsewhere since, as on a phone: that change stays.
    await saved("rejected");
    expect(await undo(change)).toEqual({
      state: "changed_since",
      now: { stage: "rejected", appliedOn: null },
    });
    expect((await rows(P.controls)).at(-1)).toEqual(["rejected", null, null]);
    // The same stage with another day is another state too.
    const day = await saved("applied", "2027-01-12");
    await saved("applied", "2027-01-13");
    expect(await undo(day)).toMatchObject({ state: "changed_since" });
    expect(await site.source.undoStage("no:such:id", [day.before], day.after)).toEqual({ state: "unknown_posting" });
  });

  it("can be set for a closed posting, and not for one that is not stored", async () => {
    expect(await set({ postingId: P.closed, stage: "rejected", appliedOn: null })).toBe("saved");
    const tracked = (await site.source.applications()).find((item) => item.postingId === P.closed);
    expect(tracked).toMatchObject({ stage: "rejected", isOpen: false });
    expect(await set({ postingId: "' or 1=1 --", stage: "applied", appliedOn: "2027-01-15" })).toBe(
      "unknown_posting",
    );
  });

  it("stores every stage the menu offers, and Today keeps only what is still to apply to", async () => {
    expect(await set({ postingId: P.controls, stage: "cleared", appliedOn: null })).toBe("saved");
    for (const stage of OFFERED.filter((each) => each !== "cleared")) {
      const appliedOn = stage === "applied" ? "2027-01-15" : null;
      expect(await set({ postingId: P.controls, stage, appliedOn }), stage).toBe("saved");
      const listed = (await site.source.today(NOW)).matches.some((item) => item.postingId === P.controls);
      expect(listed, stage).toBe(TO_APPLY.includes(stage));
    }
    expect(TO_APPLY).not.toContain("applied");
    expect(await set({ postingId: P.controls, stage: "cleared", appliedOn: null })).toBe("saved");
  });

  it("may be applied without a day, when the owner's list gives none", async () => {
    await site.admin.query("insert into job_ledger.owner_status (posting_id, status) values ($1, 'applied')", [P.controls]);
    const tracked = (await site.source.applications()).find((item) => item.postingId === P.controls);
    expect(tracked).toMatchObject({ stage: "applied", appliedOn: null, outside: false, note: null });
    expect(await set({ postingId: P.controls, stage: "cleared", appliedOn: null })).toBe("saved");
  });

  it("is all that the login can write, with the owner's own jobs", async () => {
    const settings = settingsFrom(site.dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      for (const statement of [
        "update job_ledger.owner_status set status = 'interested'",
        "delete from job_ledger.owner_status",
        "insert into job_ledger.owner_status (posting_id, status, recorded_at) values ('x', 'interested', now())",
        "insert into job_ledger.companies (name) values ('Example Omega')",
        "update job_ledger.postings set title = 'x'",
        "delete from job_ledger.ratings",
        "update job_ledger.outside_jobs set title = 'x'",
        "delete from job_ledger.outside_jobs",
        "update job_ledger.listed_jobs set title = 'x'",
        "insert into job_ledger.listed_jobs (entry_id) values ('x')",
        "delete from job_ledger.listed_jobs",
        "insert into job_ledger.rough_ratings (company_name, title) values ('c', 't')",
        "update job_ledger.rough_ratings set experience = 5",
        "delete from job_ledger.rough_ratings",
        "insert into job_ledger.outside_jobs (source, source_key, company, title, added_at) values ('simplify', 'k', 'c', 't', now())",
        "update job_ledger.outside_status set status = 'cleared'",
        "delete from job_ledger.outside_status",
        "insert into job_ledger.outside_status (outside_job_id, status, recorded_at) values (1, 'applied', now())",
        "create table job_ledger.extra (id int)",
      ]) {
        const failure = await withWrite(`${site.dashboardUrl}#write`, settings.connection, (query) =>
          query(statement),
        ).catch((error: unknown) => error);
        expect((failure as DatabaseError).code, statement).toBe("42501");
      }
    } finally {
      spy.mockRestore();
    }
  });
});
