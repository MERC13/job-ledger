// The public list's jobs, and tracking one (SPEC.md, A134 to A136).
import { describe, expect, it } from "vitest";

import { parseListedQuery } from "../../src/rules/public-list";
import type { Stage, StageChange } from "../../src/rules/stages";
import { NOW, P } from "./seed";
import { NO_DATABASE, useSite } from "./site";

describe.skipIf(NO_DATABASE)("the public list's jobs", () => {
  const site = useSite();
  const set = async (change: StageChange) => (await site.source.setStage(change)).state;

  const query = (params: Record<string, string> = {}) => parseListedQuery(params);
  const id = (n: number) => `55555555-aaaa-4bbb-8ccc-00000000000${n}`;
  const entry = async (n: number, changes: Record<string, unknown> = {}) => {
    const row = {
      entry_id: id(n),
      url: `https://jobs.example.com/${n}?utm_source=list`,
      company_name: "Example Sigma",
      title: `Listed role ${n}`,
      locations: JSON.stringify(["Example City"]),
      kind: "software",
      preferred_location: false,
      posted_at: `2027-01-0${n}T00:00:00Z`,
      first_listed_at: "2027-01-10T13:00:00Z",
      last_listed_at: "2027-01-15T13:35:00Z",
      last_run_id: site.seeded.runs.today,
      ...changes,
    };
    const names = Object.keys(row);
    await site.admin.query(
      `insert into job_ledger.listed_jobs (${names.join(", ")}) values (${names.map((_, at) => `$${at + 1}`).join(", ")})`,
      Object.values(row),
    );
  };
  /** The miss rate's row for an entry on a system this tool reads. */
  const reached = (n: number, postingId: string | null) =>
    site.admin.query(
      `insert into job_ledger.second_source_entries
         (entry_id, url, company_name, title, locations, ats, region, external_id,
          first_listed_at, last_listed_at, last_run_id, posting_id)
       values ($1, 'https://jobs.example.com/x', 'Example Sigma', 'x', '[]', 'greenhouse', 'global', $1,
               '2027-01-10T13:00:00Z', '2027-01-15T13:35:00Z', $2, $3)`,
      [id(n), site.seeded.runs.today, postingId],
    );
  const titles = async (params: Record<string, string> = {}) =>
    (await site.source.publicList(query(params))).rows.map((row) => row.title);
  const change = (n: number, stage: Stage, appliedOn: string | null = null) =>
    set({ postingId: `listed:${id(n)}`, stage, appliedOn });

  it("are empty before the first read", async () => {
    expect(await site.source.publicList(query())).toMatchObject({ rows: [], total: 0, counts: [], readAt: null });
    expect((await site.source.today(NOW)).listedThisWeek).toBe(0);
  });

  it("are the ones of the newest read that are still to apply to, the newest first", async () => {
    await entry(1);
    await entry(2, { kind: "data", preferred_location: true, locations: JSON.stringify(["Example Bay, CA", "Farville"]) });
    await entry(3, { kind: "quant" });
    // No date of its own: the day it was first seen on the list.
    await entry(4, { posted_at: null, company_name: "Example 100% Tau" });
    await entry(5, { last_run_id: site.seeded.runs.yesterday });
    // Held as postings: not judged yet, judged, and closed by its board while waiting.
    await entry(6);
    await reached(6, P.testEngineer);
    await entry(7);
    await reached(7, P.changed);
    await entry(8);
    await reached(8, P.closedWaiting);
    await entry(9);
    await reached(9, null);

    const page = await site.source.publicList(query());
    expect(page.rows.map((row) => row.title)).toEqual([
      "Listed role 4",
      "Listed role 9",
      "Listed role 6",
      "Listed role 2",
      "Listed role 1",
    ]);
    expect(page.rows.map((row) => [row.postingId, row.held])).toEqual([
      [`listed:${id(4)}`, false],
      [`listed:${id(9)}`, false],
      [P.testEngineer, true],
      [`listed:${id(2)}`, false],
      [`listed:${id(1)}`, false],
    ]);
    expect(page.rows[3]).toEqual({
      postingId: `listed:${id(2)}`,
      held: false,
      company: "Example Sigma",
      title: "Listed role 2",
      locations: ["Example Bay, CA", "Farville"],
      url: "https://jobs.example.com/2?utm_source=list",
      kind: "data",
      preferredLocation: true,
      postedAt: new Date("2027-01-02T00:00:00Z"),
      stage: "cleared",
    });
    expect(page.rows[0]?.postedAt).toEqual(new Date("2027-01-10T13:00:00Z"));
    expect([page.total, page.page, page.readAt]).toEqual([5, 1, new Date("2027-01-15T13:35:00Z")]);
    expect(Object.fromEntries(page.counts.map((each) => [each.kind, each.count]))).toEqual({
      software: 4,
      data: 1,
      quant: 1,
    });
    // Within a week of the 15th: roles 4 and 9.
    expect((await site.source.today(NOW)).listedThisWeek).toBe(2);
  });

  it("are found by section, place and search", async () => {
    expect(await titles({ section: "quant" })).toEqual(["Listed role 3"]);
    expect(await titles({ section: "all" })).toHaveLength(6);
    expect(await titles({ preferred: "1" })).toEqual(["Listed role 2"]);
    expect(await titles({ q: "example bay" })).toEqual(["Listed role 2"]);
    expect(await titles({ q: "100%" })).toEqual(["Listed role 4"]);
    expect(await titles({ q: "ROLE 1" })).toEqual(["Listed role 1"]);
    expect(await titles({ q: "' or 1=1 --" })).toEqual([]);
    const preferred = await site.source.publicList(query({ section: "all", preferred: "1" }));
    expect([preferred.total, preferred.counts]).toEqual([1, [{ kind: "data", count: 1 }]]);
  });

  it("come 50 to a page", async () => {
    await site.admin.query(
      `insert into job_ledger.listed_jobs
       select 'many-' || lpad(i::text, 3, '0'), 'https://jobs.example.com/many', 'Example Upsilon', 'Many ' || i, '[]',
              'hardware', false, '2027-01-01T00:00:00Z', '2027-01-10T13:00:00Z', '2027-01-15T13:35:00Z', $1
       from generate_series(1, 51) as i`,
      [site.seeded.runs.today],
    );
    const first = await site.source.publicList(query({ section: "hardware" }));
    const second = await site.source.publicList(query({ section: "hardware", page: "2" }));
    expect([first.rows.length, first.total, second.total]).toEqual([50, 51, 51]);
    expect(second.rows.map((row) => row.title)).toEqual(["Many 51"]);
    await site.admin.query("delete from job_ledger.listed_jobs where entry_id like 'many-%'");
  });

  it("become tracked jobs with a stage, under the key of Simplify's own tracker", async () => {
    // Nothing to take away stores nothing.
    expect(await change(1, "cleared")).toBe("unchanged");
    expect((await site.admin.query("select 1 from job_ledger.outside_jobs where source_key like $1", [`%${id(1)}`])).rowCount).toBe(0);
    expect(await change(1, "interested")).toBe("saved");
    expect(await change(1, "interested")).toBe("unchanged");
    // Still to apply to, so still on the list.
    const listed = (await site.source.publicList(query())).rows.find((row) => row.title === "Listed role 1");
    expect(listed).toMatchObject({ postingId: `listed:${id(1)}`, stage: "interested" });
    expect(await change(1, "applied", "2027-01-15")).toBe("saved");
    expect(await titles()).not.toContain("Listed role 1");
    const tracked = (await site.source.applications()).filter((item) => item.title === "Listed role 1");
    expect(tracked).toHaveLength(1);
    expect(tracked[0]).toMatchObject({
      outside: true,
      company: "Example Sigma",
      location: "Example City",
      url: "https://jobs.example.com/1",
      stage: "applied",
      appliedOn: "2027-01-15",
    });
    expect((await site.source.publicList(query())).applied.map((item) => item.title)).toContain("Listed role 1");

    // The same job in Simplify's export is known by its ID.
    const exported = {
      key: `https://simplify.jobs/jobs/click/${id(1)}`,
      company: "Example Sigma",
      title: "Another name for it",
      location: null,
      url: null,
      stage: "applied",
      appliedOn: "2027-01-15",
    } as const;
    expect((await site.source.planJobs([exported]))[0]?.change).toBe("none");

    // Undone with the ID that the list's page still has.
    const now = { stage: "applied", appliedOn: "2027-01-15" } as const;
    expect(await site.source.undoStage(`listed:${id(1)}`, [{ stage: "cleared", appliedOn: null }], now)).toMatchObject({
      state: "saved",
      before: now,
      after: { stage: "cleared", appliedOn: null },
    });
    expect(await titles()).toContain("Listed role 1");
    expect(await set({ postingId: "listed:no-such-entry", stage: "applied", appliedOn: "2027-01-15" })).toBe(
      "unknown_posting",
    );
  });

  it("take their stage along when the tool finds the posting later", async () => {
    const before = await site.source.today(NOW);
    expect(before.matches.map((item) => item.postingId)).toContain(P.robotics);
    expect(await change(9, "applied", "2027-01-15")).toBe("saved");
    await site.admin.query("update job_ledger.second_source_entries set posting_id = $1 where entry_id = $2", [P.robotics, id(9)]);
    const after = await site.source.today(NOW);
    expect(after.matches.map((item) => item.postingId)).not.toContain(P.robotics);
    expect(after.matches).toHaveLength(before.matches.length - 1);
    expect([after.matchesInProgress, after.dismissedMatches]).toEqual([before.matchesInProgress + 1, before.dismissedMatches]);
    expect(await change(9, "dismissed")).toBe("saved");
    const dismissed = await site.source.today(NOW);
    expect([dismissed.matchesInProgress, dismissed.dismissedMatches]).toEqual([
      before.matchesInProgress,
      before.dismissedMatches + 1,
    ]);
    expect(await change(9, "cleared")).toBe("saved");
    expect((await site.source.today(NOW)).matches).toHaveLength(before.matches.length);
    // Judged a match, so it is on Today and no longer on the list.
    expect(await titles()).not.toContain("Listed role 9");
  });
});
