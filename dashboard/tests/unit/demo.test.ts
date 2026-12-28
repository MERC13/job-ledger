// A visitor gets invented data and never the database (SPEC.md, A147).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DemoSource } from "../../src/data/demo";
import { parseDecisionQuery } from "../../src/rules/decisions";
import { paysTooLittle, topPay } from "../../src/rules/pay";
import { parseListedQuery } from "../../src/rules/public-list";
import { isStale } from "../../src/rules/schedule";
import { verdict } from "../../src/rules/verdict";

const asked = vi.hoisted(() => ({ host: null as string | null, database: 0, settings: 0 }));

vi.mock("next/headers", () => ({
  headers: async () => new Headers(asked.host === null ? {} : { host: asked.host }),
}));
vi.mock("next/server", () => ({ connection: async () => undefined }));
vi.mock("../../src/data/db", async (original) => {
  const reached = async () => {
    asked.database += 1;
    throw new Error("the database was reached");
  };
  return { ...(await original<object>()), withSnapshot: reached, withWrite: reached };
});
vi.mock("../../src/data/settings", async (original) => {
  const real = await original<typeof import("../../src/data/settings")>();
  return {
    ...real,
    readSettings: () => {
      asked.settings += 1;
      return real.readSettings();
    },
  };
});

const { openSource } = await import("../../src/data/open");

const OWNER = "example-abc123-team.vercel.app";
const OPEN = ["example.vercel.app", "example-git-main-team.vercel.app", "localhost:3000", `${OWNER}:443`, "", null];

describe("who gets which data", () => {
  beforeEach(() => {
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_URL", OWNER);
    vi.stubEnv("LOWEST_HOURLY_PAY", "77");
    vi.stubEnv(
      "DASHBOARD_DATABASE_URL",
      "postgresql://job_ledger_dashboard.canary:canary0password@canary-host.example.com:6543/postgres",
    );
    asked.database = 0;
    asked.settings = 0;
  });
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it.each(OPEN)("gives a visitor at %j every page without the database or its address", async (host) => {
    asked.host = host;
    const opened = await openSource();
    if (opened.state !== "ready") {
      throw new Error("a visitor must get the demo");
    }
    const { source } = opened;
    const now = new Date();
    expect(source).toBeInstanceOf(DemoSource);
    const { matches: [match], lowestPay } = await source.today(now);
    // The demo has its own: the owner's is theirs alone (A148).
    expect(lowestPay).toBe(25);
    const runId = (await source.recentRuns(1))[0]?.runId ?? "";
    await Promise.all([
      source.freshness(),
      source.applications(),
      source.publicList(parseListedQuery({})),
      source.decisions(parseDecisionQuery({})),
      source.companies(null),
      source.receipts(runId, now),
      source.posting(match?.postingId ?? ""),
    ]);
    expect(asked).toMatchObject({ database: 0, settings: 0 });
  });

  it("gives the owner the database", async () => {
    asked.host = OWNER;
    const opened = await openSource();
    if (opened.state !== "ready") {
      throw new Error("the owner's settings are ready");
    }
    expect(opened.source).not.toBeInstanceOf(DemoSource);
    await expect(opened.source.applications()).rejects.toThrow("the database was reached");
    expect(asked.settings).toBe(1);
  });
});

// Before and after the day's run, at midnight, and on days with and without the failing board.
const MOMENTS = [
  "2027-01-04T00:00:00Z",
  "2027-01-04T13:52:59Z",
  "2027-01-04T13:53:00Z",
  "2027-01-05T23:59:59Z",
  "2027-01-06T18:00:00Z",
  "2028-02-29T12:00:00Z",
].map((at) => new Date(at));

describe.each(MOMENTS)("the demo at %s", (now) => {
  const demo = new DemoSource(now);

  it("is fresh, and says so of the right day", async () => {
    const { lastCompleteFinishedAt } = await demo.freshness();
    expect(isStale(now, lastCompleteFinishedAt)).toBe(false);
    expect(lastCompleteFinishedAt?.getTime()).toBeLessThanOrEqual(now.getTime());
    const data = await demo.today();
    expect(verdict({ now, ...data }).kind).not.toBe("no_complete_run");
  });

  it("has a page for every posting it links to, and no job from the future", async () => {
    const data = await demo.today();
    const ids = [
      ...data.matches.map((job) => job.postingId),
      ...data.tracked.filter((job) => !job.outside).map((job) => job.postingId),
    ];
    for (let page = 1; page <= 10; page += 1) {
      const { rows } = await demo.decisions({ ...parseDecisionQuery({}), page });
      ids.push(...rows.map((row) => row.postingId));
    }
    expect(ids.length).toBeGreaterThan(200);
    for (const id of new Set(ids)) {
      const found = await demo.posting(id);
      expect(found?.posting.postingId).toBe(id);
      expect(found?.posting.descriptionText === "" || /invented/.test(found?.posting.descriptionText ?? "")).toBe(true);
      expect(found?.posting.firstSeenAt.getTime()).toBeLessThanOrEqual(now.getTime());
      expect(await demo.receipts(found?.posting.firstSeenRunId ?? "", now)).not.toBeNull();
    }
    for (const job of [...data.matches, ...data.listed]) {
      expect(job.postedAt.getTime()).toBeLessThanOrEqual(now.getTime());
    }
  });

  it("has receipts that add up", async () => {
    for (const { runId } of await demo.recentRuns(6)) {
      const data = await demo.receipts(runId, now);
      if (data === null) {
        throw new Error("a listed run has receipts");
      }
      const t = data.totals;
      expect(t.boardsChecked + t.boardsFailed + t.boardsSkipped + t.boardsRecent + t.boardsNotCovered).toBe(t.boardsListed);
      const c = data.missRate?.counts;
      expect((c?.entriesInReach ?? 0) + (c?.entriesOutside ?? 0) + (c?.entriesUnlinked ?? 0)).toBe(c?.entriesListed);
      const decisions = await demo.decisions({ ...parseDecisionQuery({}), runId });
      expect(data.decisionsWritten.reduce((sum, item) => sum + item.count, 0)).toBe(decisions.total);
      expect(t.postingsNew).toBe(decisions.total);
    }
  });
});

describe("the demo", () => {
  const now = MOMENTS[4] ?? new Date();
  const demo = new DemoSource(now);

  it("filters and searches as the site does", async () => {
    const matches = await demo.decisions(parseDecisionQuery({ outcome: "match", q: "ROBOTICS" }));
    expect(matches.total).toBe(2);
    const list = await demo.publicList(parseListedQuery({ section: "all", rest: "1" }));
    expect(list.rows.every((job) => job.rough?.fits !== true)).toBe(true);
    expect(list.total).toBe(4);
    expect(await demo.posting("greenhouse:nothing:1")).toBeNull();
    expect(await demo.receipts("999999", now)).toBeNull();
    expect((await demo.companies("2020-01-01")).run).toBeNull();
  });

  it("has matches that pay enough, too little, and do not say (A148)", async () => {
    const { matches, lowestPay } = await demo.today();
    const low = matches.filter((job) => paysTooLittle({ ...job, source: "match" }, lowestPay));
    expect(low).toHaveLength(2);
    expect(matches.filter((job) => job.topPay === null).length).toBeGreaterThan(2);
    for (const job of matches.filter((each) => each.topPay !== null)) {
      expect(topPay((await demo.posting(job.postingId))?.posting.compensation ?? null, [])).toBe(job.topPay);
    }
  });

  it("has no notes, links only to example.com, and stores nothing", async () => {
    const data = await demo.today();
    expect(data.notes.size).toBe(0);
    for (const job of [...data.matches, ...data.listed, ...data.tracked]) {
      expect(job.url).toBe("https://example.com/");
    }
    expect(data.tracked.every((job) => job.note === null)).toBe(true);
    for (const write of [demo.setStage, demo.setNote, demo.undoStage, demo.addJob, demo.importJobs, demo.planJobs]) {
      await expect(write()).rejects.toThrow("the demo stores nothing");
    }
  });
});
