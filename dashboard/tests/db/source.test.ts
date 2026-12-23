// The data layer against a real PostgreSQL, logged in as job_ledger_dashboard
// (SPEC.md, A72, A75 and A82 to A85). Skipped without TEST_DATABASE_URL,
// unless REQUIRE_POSTGRES_TESTS=1, as CI sets it.
import { connect, createServer, type AddressInfo, type Socket } from "node:net";

import { Client } from "pg";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";

import { closePool, DatabaseError, withSnapshot, withWrite, WrongRoleError } from "../../src/data/db";
import { PAGE_SIZE, PgSource } from "../../src/data/pg-source";
import { settingsFrom, type ConnectionSettings } from "../../src/data/settings";
import type { DecisionQuery } from "../../src/data/types";
import { parseDecisionQuery } from "../../src/rules/params";
import { parseListedQuery } from "../../src/rules/listed";
import type { AddedJob, OutsideJob } from "../../src/rules/outside";
import {
  OFFERED,
  TO_APPLY,
  undoSteps,
  type SavedChange,
  type Stage,
  type StageChange,
} from "../../src/rules/stages";
import { utcDay } from "../../src/rules/schedule";
import { verdict } from "../../src/rules/verdict";
import {
  adminUrl,
  allowDashboardLogin,
  bootstrapSql,
  connectAdmin,
  endDashboardLogin,
  migrateFresh,
  migrations,
  ROLE,
} from "./database";
import { FILLERS, NOW, P, seed, type Seeded } from "./seed";

const URL_TEXT = adminUrl();

const QUERY: DecisionQuery = {
  q: null,
  outcome: null,
  decidedBy: null,
  rule: null,
  cause: null,
  category: null,
  runId: null,
  currentOnly: false,
  openOnly: false,
  page: 1,
};

/** A TCP proxy to the database whose connections can be reset (RST) at will. */
async function resettableProxy(host: string, port: number) {
  const sockets: Socket[] = [];
  const server = createServer((inbound) => {
    const outbound = connect(port, host);
    sockets.push(inbound, outbound);
    for (const socket of [inbound, outbound]) {
      socket.on("error", () => undefined);
    }
    inbound.pipe(outbound);
    outbound.pipe(inbound);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    port: (server.address() as AddressInfo).port,
    reset(): void {
      for (const socket of sockets) {
        socket.resetAndDestroy();
      }
    },
    close(): Promise<void> {
      return new Promise((resolve) => server.close(() => resolve()));
    },
  };
}

describe("the migration files", () => {
  it("are read with migrate.py's bootstrap", () => {
    expect(bootstrapSql()).toContain("create schema if not exists job_ledger;");
    expect(migrations().map((item) => item.version)).toEqual([
      1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
    ]);
  });
});

describe.skipIf(URL_TEXT === null)("PgSource as job_ledger_dashboard", () => {
  let admin: Client;
  let seeded: Seeded;
  let dashboardUrl: string;
  let source: PgSource;
  const set = async (change: StageChange) => (await source.setStage(change)).state;

  beforeAll(async () => {
    admin = await connectAdmin(URL_TEXT as string);
    await migrateFresh(admin);
    seeded = await seed(admin);
    dashboardUrl = await allowDashboardLogin(admin, URL_TEXT as string);
    const settings = settingsFrom(dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("the test address was not accepted");
    }
    source = new PgSource(settings.key, settings.connection);
  });

  afterAll(async () => {
    await closePool();
    if (admin !== undefined) {
      await endDashboardLogin(admin);
      await admin.end();
    }
  });

  it("logs in as the dashboard's role, without TLS on this machine", async () => {
    const settings = settingsFrom(dashboardUrl);
    expect(settings.state === "ready" && settings.connection.user).toBe(ROLE);
    expect(settings.state === "ready" && settings.connection.ssl).toBe(false);
    const client = new Client({ connectionString: dashboardUrl });
    await client.connect();
    try {
      const { rows } = await client.query("select current_user as user, current_setting('default_transaction_read_only') as ro");
      expect(rows).toEqual([{ user: ROLE, ro: "on" }]);
      await expect(
        client.query("insert into job_ledger.owner_status (posting_id, status) values ($1, 'shortlisted')", [P.controls]),
      ).rejects.toMatchObject({ code: expect.stringMatching(/^(25006|42501)$/) });
    } finally {
      await client.end();
    }
  });

  it("reads in a read-only repeatable-read transaction, whatever the role's default", async () => {
    const settings = settingsFrom(dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    await admin.query(`alter role ${ROLE} set default_transaction_read_only = off`);
    try {
      const seen = await withSnapshot(`${dashboardUrl}#default-off`, settings.connection, (query) =>
        query(
          "select current_setting('transaction_read_only') as ro, current_setting('transaction_isolation') as isolation",
        ),
      );
      expect(seen).toEqual([{ ro: "on", isolation: "repeatable read" }]);
      const write = await withSnapshot(`${dashboardUrl}#default-off-write`, settings.connection, (query) =>
        query("insert into job_ledger.owner_status (posting_id, status) values ($1, 'shortlisted')", [P.controls]),
      ).catch((error: unknown) => error);
      expect(write).toBeInstanceOf(DatabaseError);
      expect((write as DatabaseError).code).toBe("25006");
    } finally {
      await admin.query(`alter role ${ROLE} set default_transaction_read_only = on`);
    }
  });

  it("refuses to read as any other role", async () => {
    const admin = new URL(URL_TEXT as string);
    const connection: ConnectionSettings = {
      host: admin.hostname,
      port: Number(admin.port || 5432),
      user: decodeURIComponent(admin.username),
      password: decodeURIComponent(admin.password),
      database: decodeURIComponent(admin.pathname.slice(1)),
      ssl: false,
    };
    const other = new PgSource(`${URL_TEXT}#admin`, connection);
    await expect(other.freshness()).rejects.toBeInstanceOf(WrongRoleError);
  });

  it("gives a DatabaseError without the server's message when the login fails", async () => {
    const settings = settingsFrom(dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    const wrong = new PgSource(`${dashboardUrl}#wrong`, { ...settings.connection, database: "no_such_database_test" });
    const failure = await wrong.freshness().catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(DatabaseError);
    expect((failure as Error).message).toBe("database error (SQLSTATE 3D000)");
  });

  it("closes a connection whose read failed, so the next read on it works", async () => {
    const settings = settingsFrom(dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    const key = `${dashboardUrl}#after-failure`;
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      const failure = await withSnapshot(key, settings.connection, (query) => query("select 1/0")).catch(
        (error: unknown) => error,
      );
      expect(failure).toBeInstanceOf(DatabaseError);
      expect((failure as DatabaseError).code).toBe("22012");
      // Returned to the pool, the connection would still be in the failed
      // transaction, and this read would fail with 25P02.
      const after = await withSnapshot(key, settings.connection, (query) => query("select 1 as one"));
      expect(after).toEqual([{ one: 1 }]);
      expect(spy.mock.calls).toEqual([["dashboard: database error (SQLSTATE 22012)"]]);
    } finally {
      spy.mockRestore();
    }
  });

  it("fails a read whose connection is reset, with one line logged and no unhandled error", async () => {
    const settings = settingsFrom(dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    const proxy = await resettableProxy(settings.connection.host, settings.connection.port);
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      const failure = await withSnapshot(
        `${dashboardUrl}#reset`,
        { ...settings.connection, host: "127.0.0.1", port: proxy.port },
        (query) => {
          const sleeping = query("select pg_sleep(5)");
          setTimeout(() => proxy.reset(), 300);
          return sleeping;
        },
      ).catch((error: unknown) => error);
      expect(failure).toBeInstanceOf(DatabaseError);
      expect((failure as Error).message).toBe("database connection failed (ECONNRESET)");
      // The client's own "error" events come with the failure; an unhandled
      // one would fail this run (Vitest reports unhandled errors).
      await new Promise((resolve) => setTimeout(resolve, 200));
      expect(spy.mock.calls).toEqual([["dashboard: database connection failed (ECONNRESET)"]]);
    } finally {
      spy.mockRestore();
      await proxy.close();
    }
  });

  it("logs one line when the server closes an idle pooled connection, then reads again", async () => {
    const settings = settingsFrom(dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    const key = `${dashboardUrl}#idle`;
    const [held] = await withSnapshot(key, settings.connection, (query) =>
      query<{ pid: number }>("select pg_backend_pid() as pid"),
    );
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      // The connection waits idle in the pool; the pool's own "error"
      // listener must take the event, or it would end the process.
      await admin.query("select pg_terminate_backend($1)", [held?.pid]);
      await vi.waitFor(() => expect(spy).toHaveBeenCalled(), { timeout: 5_000, interval: 20 });
      await new Promise((resolve) => setTimeout(resolve, 200));
      expect(spy.mock.calls).toEqual([["dashboard: database error (SQLSTATE 57P01)"]]);
      const again = await withSnapshot(key, settings.connection, (query) =>
        query<{ pid: number }>("select pg_backend_pid() as pid"),
      );
      expect(again[0]?.pid).not.toBe(held?.pid);
    } finally {
      spy.mockRestore();
    }
  });

  it("reads freshness", async () => {
    const freshness = await source.freshness();
    expect(freshness.lastCompleteFinishedAt?.toISOString()).toBe("2027-01-15T13:50:00.000Z");
    expect(freshness.latestRun).toEqual({
      runId: seeded.runs.failed,
      startedAt: new Date("2027-01-15T19:00:00Z"),
      finishedAt: new Date("2027-01-15T19:01:00Z"),
      status: "failed",
      triggeredBy: "schedule",
    });
  });

  it("reads today's run, its gaps and the day before's run", async () => {
    const today = await source.today(NOW);
    expect(today.lastComplete?.run.runId).toBe(seeded.runs.today);
    expect(today.previousDay?.run.runId).toBe(seeded.runs.yesterday);
    expect(today.latestRun?.runId).toBe(seeded.runs.failed);
    expect(today.lastComplete?.failedBoards.map((board) => [board.company, board.ats, board.outcome, board.errorKind, board.httpStatus])).toEqual([
      ["Example Beta", "lever", "error", "http_error", 500],
      ["Example Epsilon", "lever", "not_found", "not_found", 404],
    ]);
    expect(today.lastComplete?.skippedBoards.map((board) => [board.company, board.errorKind])).toEqual([
      ["Example Gamma", "too_soon"],
    ]);
    expect(today.lastComplete?.companies.map((company) => [company.name, company.coverage])).toEqual([
      ["Example Beta", "not_read"],
      ["Example Gamma", "not_read"],
      ["Example Epsilon", "partial"],
      ["Example Delta", "not_covered"],
    ]);
    expect(today.previousDay?.companies.map((company) => [company.name, company.coverage])).toEqual([
      ["Example Delta", "not_covered"],
    ]);
    expect(today.undecided).toEqual([
      { cause: null, count: 1 },
      { cause: "monthly_budget_reached", count: 1 },
      { cause: "no_description", count: 1 },
    ]);

    const result = verdict({ now: NOW, ...today });
    expect(result.headline).toBe("Complete with gaps");
    expect(result.notCovered.map((company) => company.name)).toEqual(["Example Delta"]);
  });

  it("lists every open match still to apply to, whatever its age", async () => {
    const today = await source.today(NOW);
    expect(today.matches.map((item) => [item.postingId, item.preferredLocation, item.termNotStated, item.notPubliclyListed, item.stage])).toEqual([
      [P.controls, false, false, false, "cleared"],
      [P.vision, false, false, false, "shortlisted"],
      [P.robotics, true, false, false, "cleared"],
      [P.firmware, false, true, true, "cleared"],
    ]);
    // The vendor's date, four months before the first read, is the posted one.
    expect(today.matches[3]?.postedAt.toISOString()).toBe("2026-09-14T00:00:00.000Z");
    expect([today.dismissedMatches, today.matchesInProgress]).toEqual([1, 0]);
    const first = today.matches[2];
    expect(first?.company).toBe("Example Alpha");
    expect(first?.url).toBe("https://boards.example.com/1001");
    expect(first?.applyUrl).toBe("https://boards.example.com/1001/apply");
    expect(first?.firstSeenAt.toISOString()).toBe("2027-01-10T13:30:00.000Z");
    expect(today.matches[3]?.applyUrl).toBeNull();
  });

  it("reads the latest usable rating of each match", async () => {
    const today = await source.today(NOW);
    const ratings = new Map(today.matches.map((item) => [item.postingId, item.rating]));
    expect(ratings.get(P.robotics)).toEqual({
      experience: 5,
      experienceReason: "Experience reason 5",
      chance: 2,
      chanceReason: "Chance reason 2",
      ratedAt: new Date("2027-01-15T13:40:00Z"),
      isCurrent: true,
    });
    expect(ratings.get(P.vision)).toMatchObject({ experience: 3, chance: 4, isCurrent: false });
    // An answer that could not be used is no rating.
    expect(ratings.get(P.controls)).toBeNull();
    expect(ratings.get(P.firmware)).toBeNull();
    expect((await source.posting(P.robotics))?.rating).toEqual(ratings.get(P.robotics));
    expect((await source.posting(P.controls))?.rating).toBeNull();
  });

  it("keeps postings that passed the rules but were not judged apart", async () => {
    const today = await source.today(NOW);
    expect(today.notJudgedCounts).toEqual([
      { cause: "monthly_budget_reached", count: 1 },
      { cause: "no_description", count: 1 },
    ]);
  });

  it("pages through every decision, newest first", async () => {
    const first = await source.decisions(QUERY);
    expect(first.total).toBe(FILLERS + 13);
    expect(first.rows).toHaveLength(PAGE_SIZE);
    expect(first.rows[0]).toMatchObject({
      postingId: P.testEngineer,
      outcome: "not_decided",
      notDecidedCause: "monthly_budget_reached",
      runId: seeded.runs.today,
      company: "Example Alpha",
      isCurrent: true,
    });
    const second = await source.decisions({ ...QUERY, page: 2 });
    expect(second.rows).toHaveLength(FILLERS + 13 - PAGE_SIZE);
    const ids = [...first.rows, ...second.rows].map((row) => Number(row.decisionId));
    expect(ids).toEqual([...ids].sort((a, b) => b - a));
    expect(new Set(ids).size).toBe(FILLERS + 13);
    const beyond = await source.decisions({ ...QUERY, page: 3 });
    expect(beyond.rows).toEqual([]);
    expect(beyond.total).toBe(FILLERS + 13);
  });

  it("marks earlier decisions and can show only current ones", async () => {
    const both = await source.decisions({ ...QUERY, q: "examplealpha:1010" });
    expect(both.rows.map((row) => [row.outcome, row.isCurrent, row.reason])).toEqual([
      ["no_match", true, "Needs a graduate degree"],
      ["match", false, "Fits at first"],
    ]);
    const current = await source.decisions({ ...QUERY, q: "examplealpha:1010", currentOnly: true });
    expect(current.rows.map((row) => row.outcome)).toEqual(["no_match"]);
    const all = await source.decisions({ ...QUERY, currentOnly: true });
    expect(all.total).toBe(FILLERS + 12);
  });

  it("can show only decisions of open postings, as Today counts them", async () => {
    const today = await source.today(NOW);
    const notJudged = today.notJudgedCounts.reduce((sum, item) => sum + item.count, 0);
    expect(notJudged).toBe(2);
    // The link "see them all" on Today: its total is Today's count.
    const link = parseDecisionQuery({ outcome: "not_decided", current: "1", open: "1" });
    expect((await source.decisions(link)).total).toBe(notJudged);
    // Without the filter, the closed posting's decision is counted too.
    const all = await source.decisions({ ...link, openOnly: false });
    expect(all.rows.map((row) => row.postingId)).toEqual([P.testEngineer, P.epsilon, P.closedWaiting]);
    // Matches: the closed posting and the one on a board no longer listed are left out.
    const matches = await source.decisions({ ...QUERY, outcome: "match", currentOnly: true, openOnly: true });
    expect(matches.total).toBe(today.matches.length + today.dismissedMatches);
    expect((await source.decisions({ ...QUERY, outcome: "match", currentOnly: true })).total).toBe(
      matches.total + 2,
    );
  });

  it.each([
    ["50%", ["Controls Intern, 50% travel"]],
    ["test_e", ["Test_Engineer Co-op"]],
    ["TEST_ENGINEER", ["Test_Engineer Co-op"]],
    ["graduate", ["Changed Intern"]],
    ["example zeta", ["Zeta Intern"]],
    ["example beta", []],
    ["no such words", []],
  ])("searches for %j as written", async (text, titles) => {
    const page = await source.decisions({ ...QUERY, q: text });
    expect(page.rows.map((row) => row.title)).toEqual(titles);
  });

  it("searches for a text with a control character, as the page reads it", async () => {
    const query = parseDecisionQuery({ q: "a\u0000b" });
    expect(query.q).toBe("a b");
    // "on a board no longer listed" is the reason of the Zeta decision.
    const page = await source.decisions(query);
    expect(page.rows.map((row) => row.title)).toEqual(["Zeta Intern"]);
  });

  it.each([
    [{ outcome: "no_match" }, FILLERS + 2],
    [{ outcome: "match" }, 8],
    [{ decidedBy: "rule" }, FILLERS + 1],
    [{ rule: "outside_country" }, 1],
    [{ cause: "monthly_budget_reached" }, 1],
    [{ category: "level" }, 1],
    [{ outcome: "not_decided", decidedBy: "model" }, 0],
  ] as const)("filters by %j", async (filter, total) => {
    const page = await source.decisions({ ...QUERY, ...filter });
    expect(page.total).toBe(total);
  });

  it("filters by run", async () => {
    const page = await source.decisions({ ...QUERY, runId: seeded.runs.today });
    expect(page.rows.map((row) => row.postingId)).toEqual([P.testEngineer, P.changed]);
  });

  it("lists recent runs, newest first", async () => {
    const runs = await source.recentRuns(3);
    expect(runs.map((run) => run.runId)).toEqual([seeded.runs.failed, seeded.runs.today, seeded.runs.yesterday]);
  });

  it("adds up a run's coverage", async () => {
    const receipts = await source.receipts(seeded.runs.today, NOW);
    expect(receipts).not.toBeNull();
    const totals = receipts?.totals;
    expect(totals).toMatchObject({
      boardsListed: 6,
      boardsRecorded: 6,
      boardsChecked: 2,
      boardsNotModified: 1,
      boardsRecent: 0,
      boardsFailed: 2,
      boardsSkipped: 1,
      boardsNotCovered: 1,
      postingsSeen: 14,
      postingsNew: 3,
      postingsBacklog: 1,
      postingsChanged: 1,
      postingsClosed: 1,
      postingsReopened: 0,
      requestsSent: 7,
    });
    expect(totals?.run.status).toBe("complete_with_errors");
    expect([...(receipts?.companyStates ?? [])].sort((a, b) => a.coverage.localeCompare(b.coverage))).toEqual([
      { coverage: "covered", count: 1 },
      { coverage: "not_covered", count: 1 },
      { coverage: "not_read", count: 2 },
      { coverage: "partial", count: 1 },
    ]);
    expect(receipts?.problems.map((board) => board.company)).toEqual([
      "Example Beta",
      "Example Epsilon",
      "Example Gamma",
    ]);
    expect(receipts?.warnings).toEqual([
      { company: "Example Epsilon", ats: "greenhouse", token: "exampleepsilon", warnings: ["a posting had no title"] },
    ]);
    expect(receipts?.decisionsWritten).toEqual([
      { outcome: "no_match", decidedBy: "model", count: 1 },
      { outcome: "not_decided", decidedBy: null, count: 1 },
    ]);
    expect(receipts?.notDecided).toEqual([{ cause: "monthly_budget_reached", count: 1 }]);
    expect(receipts?.matcherVersions.map((version) => [version.matcherVersion, version.model, version.effort])).toEqual([
      ["mv-example-0002", "example-model", "low"],
    ]);
  });

  it("adds up a run's spending, an open call at its reserve", async () => {
    const receipts = await source.receipts(seeded.runs.today, NOW);
    expect(receipts?.spending).toEqual([
      {
        purpose: "matching",
        calls: 5,
        openCalls: 1,
        inputTokens: 2700,
        outputTokens: 4250,
        cacheWriteTokens: 500,
        cacheReadTokens: 500,
        costUsd: "0.080000",
        refusals: 1,
        cutOff: 1,
        errors: [{ kind: "no_api_credit", count: 1 }],
      },
      {
        purpose: "quality_check",
        calls: 1,
        openCalls: 0,
        inputTokens: 100,
        outputTokens: 10,
        cacheWriteTokens: 0,
        cacheReadTokens: 0,
        costUsd: "0.002000",
        refusals: 0,
        cutOff: 0,
        errors: [],
      },
    ]);
  });

  it("sums the 31-day window and the month as store._SPENDING does", async () => {
    const receipts = await source.receipts(seeded.runs.today, NOW);
    // The call started exactly 31 days before NOW is outside the window;
    // the one at 00:00 UTC on the 1st is inside the month.
    expect(receipts?.window).toEqual({
      allUsd: "0.682000",
      matchingUsd: "0.580000",
      calls: 9,
      since: new Date("2026-12-15T20:00:00Z"),
    });
    expect(receipts?.monthToDate).toEqual({ allUsd: "0.382000", since: new Date("2027-01-01T00:00:00Z") });
  });

  it("counts the boards the public list revealed apart from the owner's", async () => {
    const receipts = await source.receipts(seeded.runs.today, NOW);
    expect(receipts?.revealed).toEqual({
      boards: 2,
      boardsRecorded: 2,
      boardsChecked: 1,
      boardsNotModified: 0,
      boardsRecent: 0,
      boardsFailed: 1,
      boardsSkipped: 0,
      postingsStored: 2,
      postingsNotStored: 40,
      postingsNew: 1,
      postingsBacklog: 0,
      postingsChanged: 1,
      postingsClosed: 0,
      postingsReopened: 0,
    });
    expect(receipts?.totals.boardsListed).toBe(6);
    expect(receipts?.totals.boardsRecorded).toBe(6);
    const named = JSON.stringify([receipts?.problems, receipts?.warnings]);
    expect(named).not.toMatch(/Example (Kappa|Lambda)/);
    const { companies } = await source.companies("2027-01-15");
    expect(companies.map((item) => item.name)).not.toContain("Example Kappa");
    expect((await source.receipts(seeded.runs.yesterday, NOW))?.revealed).toBeNull();
  });

  it("reads a run's miss rate, with figures only where there is enough data", async () => {
    const today = (await source.receipts(seeded.runs.today, NOW))?.missRate;
    expect(today).toEqual({
      computedAt: new Date("2027-01-15T13:35:00Z"),
      listError: null,
      status: "estimated",
      counts: {
        entriesListed: 60,
        entriesInReach: 40,
        entriesOutside: 18,
        outsideInScope: 11,
        entriesUnlinked: 2,
        entriesMalformed: 1,
        windowStart: new Date("2026-12-18T13:35:00Z"),
        foundByFeeds: 40,
        foundByList: 25,
        foundByBoth: 20,
        notOnBoard: 3,
        missed: 5,
        missedBoards: 4,
      },
      figures: {
        total: 49.76,
        totalLow: 46.02,
        totalHigh: 65.31,
        missedByFeeds: 0.196,
        missedByFeedsLow: 0.131,
        missedByFeedsHigh: 0.388,
        missedByBoth: 0.096,
      },
    });
    const yesterday = (await source.receipts(seeded.runs.yesterday, NOW))?.missRate;
    expect(yesterday).toMatchObject({ status: "not_enough_data", figures: null, counts: { foundByBoth: 4 } });
    const failed = (await source.receipts(seeded.runs.failed, NOW))?.missRate;
    expect(failed).toEqual({
      computedAt: new Date("2027-01-15T15:00:00Z"),
      listError: "timeout: no answer in time",
      status: null,
      counts: null,
      figures: null,
    });
    expect((await source.receipts(seeded.runs.old, NOW))?.missRate).toBeNull();
  });

  it("gives no receipts for a run that does not exist", async () => {
    expect(await source.receipts("999999", NOW)).toBeNull();
  });

  it("reads the companies of a day's last complete run", async () => {
    const newest = await source.companies(null);
    expect(newest.day).toBe("2027-01-15");
    expect(newest.latestDay).toBe("2027-01-15");
    expect(newest.run?.runId).toBe(seeded.runs.today);
    expect(newest.companies.map((company) => [company.name, company.coverage, company.boardsListed, company.boardsChecked, company.boardsFailed])).toEqual([
      ["Example Beta", "not_read", 1, 0, 1],
      ["Example Gamma", "not_read", 1, 0, 0],
      ["Example Epsilon", "partial", 2, 1, 1],
      ["Example Delta", "not_covered", 1, 0, 0],
      ["Example Alpha", "covered", 1, 1, 0],
    ]);
    const before = await source.companies("2027-01-14");
    expect(before.run?.runId).toBe(seeded.runs.yesterday);
    expect(before.companies.map((company) => company.coverage)).toEqual([
      "not_covered",
      "covered",
      "covered",
      "covered",
      "covered",
    ]);
    const none = await source.companies("2027-01-13");
    expect(none).toEqual({ day: "2027-01-13", run: null, companies: [], latestDay: "2027-01-15" });
  });

  it("reads a posting with its decisions, events and the owner's statuses", async () => {
    const data = await source.posting(P.robotics);
    expect(data?.posting).toMatchObject({
      postingId: P.robotics,
      company: "Example Alpha",
      ats: "greenhouse",
      token: "examplealpha",
      boardListed: true,
      boardRevealed: false,
      title: "Robotics Intern",
      locations: ["Example City", "Remote"],
      descriptionText: "Invented description of posting 1001.",
      isListed: true,
      status: "open",
      textClearedAt: null,
      firstSeenRunId: seeded.runs.old,
    });
    expect(data?.decisions).toHaveLength(1);
    expect(data?.decisions[0]).toMatchObject({ outcome: "match", tags: ["preferred_location"] });
    expect(data?.decisions[0]?.call).toMatchObject({ model: "example-model", costUsd: "0.300000" });
    expect(data?.events).toEqual([
      {
        eventId: expect.any(String),
        runId: seeded.runs.old,
        eventType: "first_seen",
        occurredAt: new Date("2027-01-10T13:30:00Z"),
        backlog: true,
      },
    ]);
    expect(data?.ownerStatuses.map((row) => [row.status, row.appliedOn, row.reason])).toEqual([
      ["cleared", null, null],
      ["applied", "2027-01-14", null],
    ]);
  });

  it("reads a posting's model call and a later decision first", async () => {
    const data = await source.posting(P.changed);
    expect(data?.decisions.map((row) => row.outcome)).toEqual(["no_match", "match"]);
    expect(data?.decisions[0]?.call).toEqual({
      model: "example-model",
      inputTokens: 1000,
      outputTokens: 200,
      cacheWriteTokens: 500,
      cacheReadTokens: 0,
      costUsd: "0.012000",
      reservedUsd: "0.050000",
      stopReason: "end_turn",
      errorKind: null,
    });
    expect(data?.events.map((event) => [event.eventType, event.backlog])).toEqual([
      ["first_seen", false],
      ["changed", false],
    ]);
  });

  it("reads a posting whose text was removed, and one without a decision", async () => {
    const cleared = await source.posting(P.cleared);
    expect(cleared?.posting.descriptionText).toBe("");
    expect(cleared?.posting.textClearedAt?.toISOString()).toBe("2027-01-05T03:00:00.000Z");
    expect(cleared?.decisions).toEqual([]);
    const unlisted = await source.posting(P.unlistedBoard);
    expect(unlisted?.posting.boardListed).toBe(false);
  });

  it("gives nothing for an unknown posting", async () => {
    expect(await source.posting("greenhouse:examplealpha:no-such-id")).toBeNull();
    expect(await source.posting("' or 1=1 --")).toBeNull();
  });

  it("shows a run stored after the first read on the next read", async () => {
    const before = await source.today(NOW);
    expect(before.lastComplete?.run.runId).toBe(seeded.runs.today);
    const added = await admin.query<{ id: string }>(
      `insert into job_ledger.runs (started_at, finished_at, status, triggered_by, code_version, boards_listed)
       values ('2027-01-15T19:30:00Z', '2027-01-15T19:45:00Z', 'complete', 'workflow_dispatch', 'test', 0)
       returning run_id::text as id`,
    );
    const after = await source.today(NOW);
    expect(after.lastComplete?.run.runId).toBe(added.rows[0]?.id);
    expect(after.latestRun?.runId).toBe(added.rows[0]?.id);
    expect((await source.freshness()).lastCompleteFinishedAt?.toISOString()).toBe("2027-01-15T19:45:00.000Z");
  });

  // The tests from here on add rows, so they come last, in this order.

  it("counts a run that finished at exactly 00:00 UTC for the new day only (A77)", async () => {
    const added = await admin.query<{ id: string }>(
      `insert into job_ledger.runs (started_at, finished_at, status, triggered_by, code_version, boards_listed)
       values ('2027-01-15T23:50:00Z', '2027-01-16T00:00:00Z', 'complete', 'workflow_dispatch', 'test', 0)
       returning run_id::text as id`,
    );
    const midnight = added.rows[0]?.id;
    const now = new Date("2027-01-16T08:00:00Z");
    const today = await source.today(now);
    expect(today.lastComplete?.run.runId).toBe(midnight);
    expect(today.previousDay?.run.runId).not.toBe(midnight);
    expect(utcDay(today.previousDay?.run.finishedAt as Date)).toBe("2027-01-15");
    const result = verdict({ now, ...today });
    expect(result.isToday).toBe(true);
    expect(result.run?.runId).toBe(midnight);

    const before = await source.companies("2027-01-15");
    expect(before.run?.runId).not.toBe(midnight);
    expect(utcDay(before.run?.finishedAt as Date)).toBe("2027-01-15");
    expect((await source.companies("2027-01-16")).run?.runId).toBe(midnight);
    expect((await source.companies(null)).day).toBe("2027-01-16");
  });

  it("is Complete when a company's only unread board is on a system the tool cannot read (A78)", async () => {
    const [company] = (
      await admin.query<{ id: string }>(
        "insert into job_ledger.companies (name) values ('Example Eta') returning company_id::text as id",
      )
    ).rows;
    const boards: string[] = [];
    for (const ats of ["greenhouse", "workday"]) {
      const { rows } = await admin.query<{ id: string }>(
        `insert into job_ledger.boards (ats, region, token, token_key, api_host, company_name, company_id)
         values ($1, 'global', 'exampleeta', 'exampleeta', 'boards-api.example.com', 'Example Eta', $2)
         returning board_id::text as id`,
        [ats, company?.id],
      );
      boards.push(rows[0]?.id as string);
    }
    const { rows } = await admin.query<{ id: string }>(
      `insert into job_ledger.runs (started_at, finished_at, status, triggered_by, code_version, boards_listed)
       values ('2027-01-16T13:20:00Z', '2027-01-16T13:40:00Z', 'complete', 'schedule', 'test', 2)
       returning run_id::text as id`,
    );
    const runId = rows[0]?.id;
    for (const [boardId, outcome, seen] of [
      [boards[0], "ok", 1],
      [boards[1], "unsupported", null],
    ] as const) {
      await admin.query(
        `insert into job_ledger.board_fetches
           (run_id, board_id, company_id, fetched_at, outcome, requests_sent, postings_seen, warnings)
         values ($1, $2, $3, '2027-01-16T13:30:00Z', $4, $5, $6, '[]'::jsonb)`,
        [runId, boardId, company?.id, outcome, outcome === "ok" ? 1 : 0, seen],
      );
    }

    const day = await source.companies("2027-01-16");
    expect(day.run?.runId).toBe(runId);
    expect(
      day.companies.map((item) => [item.name, item.coverage, item.boardsListed, item.boardsChecked, item.boardsFailed, item.boardsSkipped, item.boardsNotCovered]),
    ).toEqual([["Example Eta", "partial", 2, 1, 0, 0, 1]]);

    const now = new Date("2027-01-16T20:00:00Z");
    const today = await source.today(now);
    expect(today.lastComplete?.run.runId).toBe(runId);
    const result = verdict({ now, ...today });
    // Only the postings waiting for a decision are a gap; the Workday board is not.
    expect(result.gaps.map((gap) => gap.kind)).toEqual(["postings_not_decided"]);
    expect(result.notCovered.map((item) => item.name)).toEqual(["Example Eta"]);
    expect(verdict({ now, ...today, undecided: [] }).kind).toBe("complete");
  });

  // Last, because rows of owner_status are never removed.
  describe("the stage of an application", () => {
    const rows = async (postingId: string) =>
      (
        await admin.query<{ status: string; applied_on: string | null; reason: string | null }>(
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
      const today = await source.today(NOW);
      expect(today.matches.map((item) => item.postingId)).not.toContain(P.controls);
      expect(today.matchesInProgress).toBe(1);
      // A later stage keeps the day the application was sent.
      const tracked = (await source.applications()).find((item) => item.postingId === P.controls);
      expect(tracked).toMatchObject({ stage: "oa_todo", appliedOn: "2027-01-14", isOpen: true });
      expect((await source.posting(P.controls))?.appliedOn).toBe("2027-01-14");
    });

    it("starts over when it is taken away", async () => {
      expect(await set({ postingId: P.controls, stage: "cleared", appliedOn: null })).toBe("saved");
      expect((await source.applications()).map((item) => item.postingId)).not.toContain(P.controls);
      expect((await source.today(NOW)).matches.map((item) => item.postingId)).toContain(P.controls);
      expect(await set({ postingId: P.controls, stage: "interested", appliedOn: null })).toBe("saved");
      const tracked = (await source.applications()).find((item) => item.postingId === P.controls);
      expect(tracked).toMatchObject({ stage: "interested", appliedOn: null });
      // Nothing to take away stores nothing.
      expect(await set({ postingId: P.firmware, stage: "cleared", appliedOn: null })).toBe("unchanged");
      expect(await rows(P.firmware)).toEqual([]);
    });

    /** Saves a change and gives what the notice then holds. */
    const saved = async (stage: Stage, appliedOn: string | null = null): Promise<SavedChange> => {
      const result = await source.setStage({ postingId: P.controls, stage, appliedOn });
      if (result.state !== "saved") {
        throw new Error(result.state);
      }
      return { postingId: P.controls, before: result.before, after: result.after };
    };
    const undo = ({ postingId, before, after }: SavedChange) =>
      source.undoStage(postingId, undoSteps(before, after), after);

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
      expect((await source.posting(P.controls))?.appliedOn).toBe("2027-01-10");
    });

    it("has no day while it is still to apply to, whatever an earlier mistake stored", async () => {
      const mistake = await saved("interested");
      expect(mistake.after).toEqual({ stage: "interested", appliedOn: null });
      expect((await source.posting(P.controls))?.appliedOn).toBeNull();
      const find = async () => (await source.applications()).find((item) => item.postingId === P.controls);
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
        await expect(source.undoStage(P.controls, steps, change.after)).rejects.toThrow(DatabaseError);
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
      expect(await source.undoStage("no:such:id", [day.before], day.after)).toEqual({ state: "unknown_posting" });
    });

    it("can be set for a closed posting, and not for one that is not stored", async () => {
      expect(await set({ postingId: P.closed, stage: "rejected", appliedOn: null })).toBe("saved");
      const tracked = (await source.applications()).find((item) => item.postingId === P.closed);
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
        const listed = (await source.today(NOW)).matches.some((item) => item.postingId === P.controls);
        expect(listed, stage).toBe(TO_APPLY.includes(stage));
      }
      expect(TO_APPLY).not.toContain("applied");
      expect(await set({ postingId: P.controls, stage: "cleared", appliedOn: null })).toBe("saved");
    });

    it("may be applied without a day, when the owner's list gives none", async () => {
      await admin.query("insert into job_ledger.owner_status (posting_id, status) values ($1, 'applied')", [P.controls]);
      const tracked = (await source.applications()).find((item) => item.postingId === P.controls);
      expect(tracked).toMatchObject({ stage: "applied", appliedOn: null, outside: false, note: null });
      expect(await set({ postingId: P.controls, stage: "cleared", appliedOn: null })).toBe("saved");
    });

    it("is all that the login can write, with the owner's own jobs", async () => {
      const settings = settingsFrom(dashboardUrl);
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
          "insert into job_ledger.outside_jobs (source, source_key, company, title, added_at) values ('simplify', 'k', 'c', 't', now())",
          "update job_ledger.outside_status set status = 'cleared'",
          "delete from job_ledger.outside_status",
          "insert into job_ledger.outside_status (outside_job_id, status, recorded_at) values (1, 'applied', now())",
          "create table job_ledger.extra (id int)",
        ]) {
          const failure = await withWrite(`${dashboardUrl}#write`, settings.connection, (query) =>
            query(statement),
          ).catch((error: unknown) => error);
          expect((failure as DatabaseError).code, statement).toBe("42501");
        }
      } finally {
        spy.mockRestore();
      }
    });
  });

  // Last too, for the same reason.
  describe("jobs from the owner's own list", () => {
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
      (await source.applications()).find((item) => item.title === title);

    it("are planned without storing anything", async () => {
      const plan = await source.planJobs(JOBS);
      expect(plan.map((item) => [item.change, item.posting?.postingId ?? null])).toEqual([
        ["add", null],
        ["add", null],
        ["add", null],
        ["add", null],
        ["add", P.firmware],
      ]);
      const stored = await admin.query("select 1 from job_ledger.outside_jobs");
      expect(stored.rowCount).toBe(0);
    });

    it("are stored once, with their day and stage, and one held here is tracked as the posting", async () => {
      expect((await source.today(NOW)).matches.map((item) => item.postingId)).toContain(P.firmware);
      const inStageApplied = async () => (await source.applications()).filter((item) => item.stage === "applied").length;
      const before = await inStageApplied();
      await source.importJobs(JOBS);
      const again = await source.importJobs(JOBS);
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
      expect((await source.planJobs([twin]))[0]).toMatchObject({ change: "add", posting: null });
      await admin.query(
        "insert into job_ledger.outside_status (outside_job_id, status) select outside_job_id, 'applied' from job_ledger.outside_jobs where posting_id = $1",
        [P.firmware],
      );
      expect(await find("Firmware Internship (Summer 2027)")).toBeUndefined();

      const today = await source.today(NOW);
      expect(today.matches.map((item) => item.postingId)).not.toContain(P.firmware);
      expect(await inStageApplied()).toBe(before + 3);
      // Applied to, whatever came after; not the ones only saved.
      const applied = today.applied.map((item) => item.title);
      expect(applied).toEqual(
        expect.arrayContaining(["Role applied Intern", "Role rejected Intern", "Role undated Intern", "Firmware Intern"]),
      );
      expect(applied).not.toContain("Role saved Intern");
      // Stored at one moment, so the latest applied to comes first, and one without a day last.
      const order = (await source.applications()).filter((item) => item.outside).map((item) => item.title);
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
      const plan = await source.importJobs(later);
      expect(plan.map((item) => item.change)).toEqual(["none", "advance", "none", "none", "none"]);
      expect(await find("Role saved Intern")).toMatchObject({ stage: "applied", appliedOn: "2027-01-12" });
      expect(await find("Role applied Intern")).toMatchObject({ stage: "oa_todo", appliedOn: "2026-10-02" });

      // Taken away here, it stays away.
      expect(await set({ postingId: saved.postingId, stage: "cleared", appliedOn: null })).toBe("saved");
      expect(await find("Role saved Intern")).toBeUndefined();
      expect((await source.importJobs(later)).every((item) => item.change === "none")).toBe(true);
      expect(await find("Role saved Intern")).toBeUndefined();

      // The latest change of all comes first: later than the invented story's
      // clock and than the real one, whichever is ahead when this runs.
      await admin.query(
        `insert into job_ledger.outside_status (outside_job_id, status, recorded_at)
         values ($1, 'oa_done', greatest(now(), $2::timestamptz) + interval '1 minute')`,
        [applied.postingId.replace("outside:", ""), NOW],
      );
      expect((await source.applications())[0]).toMatchObject({
        postingId: applied.postingId,
        outside: true,
        stage: "oa_done",
      });
    });

    it("never change a stage the owner gave the posting", async () => {
      expect(await set({ postingId: P.controls, stage: "oa_done", appliedOn: null })).toBe("saved");
      const plan = await source.importJobs([
        outside("kept", { company: "Example Alpha", title: "Controls Intern, 50% travel" }),
      ]);
      expect(plan[0]?.posting?.postingId).toBe(P.controls);
      expect(await find("Controls Intern, 50% travel")).toMatchObject({ stage: "oa_done" });
      expect(await set({ postingId: P.controls, stage: "cleared", appliedOn: null })).toBe("saved");
    });
  });

  // Last too: it stores jobs and stages.
  describe("the public list's jobs", () => {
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
        last_run_id: seeded.runs.today,
        ...changes,
      };
      const names = Object.keys(row);
      await admin.query(
        `insert into job_ledger.listed_jobs (${names.join(", ")}) values (${names.map((_, at) => `$${at + 1}`).join(", ")})`,
        Object.values(row),
      );
    };
    /** The miss rate's row for an entry on a system this tool reads. */
    const reached = (n: number, postingId: string | null) =>
      admin.query(
        `insert into job_ledger.second_source_entries
           (entry_id, url, company_name, title, locations, ats, region, external_id,
            first_listed_at, last_listed_at, last_run_id, posting_id)
         values ($1, 'https://jobs.example.com/x', 'Example Sigma', 'x', '[]', 'greenhouse', 'global', $1,
                 '2027-01-10T13:00:00Z', '2027-01-15T13:35:00Z', $2, $3)`,
        [id(n), seeded.runs.today, postingId],
      );
    const titles = async (params: Record<string, string> = {}) =>
      (await source.listed(query(params))).rows.map((row) => row.title);
    const change = (n: number, stage: Stage, appliedOn: string | null = null) =>
      set({ postingId: `listed:${id(n)}`, stage, appliedOn });

    it("are empty before the first read", async () => {
      expect(await source.listed(query())).toMatchObject({ rows: [], total: 0, counts: [], readAt: null });
      expect((await source.today(NOW)).listedThisWeek).toBe(0);
    });

    it("are the ones of the newest read that are still to apply to, the newest first", async () => {
      await entry(1);
      await entry(2, { kind: "data", preferred_location: true, locations: JSON.stringify(["Example Bay, CA", "Farville"]) });
      await entry(3, { kind: "quant" });
      // No date of its own: the day it was first seen on the list.
      await entry(4, { posted_at: null, company_name: "Example 100% Tau" });
      await entry(5, { last_run_id: seeded.runs.yesterday });
      // Held as postings: not judged yet, judged, and closed by its board while waiting.
      await entry(6);
      await reached(6, P.testEngineer);
      await entry(7);
      await reached(7, P.changed);
      await entry(8);
      await reached(8, P.closedWaiting);
      await entry(9);
      await reached(9, null);

      const page = await source.listed(query());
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
      expect((await source.today(NOW)).listedThisWeek).toBe(2);
    });

    it("are found by section, place and search", async () => {
      expect(await titles({ section: "quant" })).toEqual(["Listed role 3"]);
      expect(await titles({ section: "all" })).toHaveLength(6);
      expect(await titles({ preferred: "1" })).toEqual(["Listed role 2"]);
      expect(await titles({ q: "example bay" })).toEqual(["Listed role 2"]);
      expect(await titles({ q: "100%" })).toEqual(["Listed role 4"]);
      expect(await titles({ q: "ROLE 1" })).toEqual(["Listed role 1"]);
      expect(await titles({ q: "' or 1=1 --" })).toEqual([]);
      const preferred = await source.listed(query({ section: "all", preferred: "1" }));
      expect([preferred.total, preferred.counts]).toEqual([1, [{ kind: "data", count: 1 }]]);
    });

    it("come 50 to a page", async () => {
      await admin.query(
        `insert into job_ledger.listed_jobs
         select 'many-' || lpad(i::text, 3, '0'), 'https://jobs.example.com/many', 'Example Upsilon', 'Many ' || i, '[]',
                'hardware', false, '2027-01-01T00:00:00Z', '2027-01-10T13:00:00Z', '2027-01-15T13:35:00Z', $1
         from generate_series(1, 51) as i`,
        [seeded.runs.today],
      );
      const first = await source.listed(query({ section: "hardware" }));
      const second = await source.listed(query({ section: "hardware", page: "2" }));
      expect([first.rows.length, first.total, second.total]).toEqual([50, 51, 51]);
      expect(second.rows.map((row) => row.title)).toEqual(["Many 51"]);
      await admin.query("delete from job_ledger.listed_jobs where entry_id like 'many-%'");
    });

    it("become tracked jobs with a stage, under the key of Simplify's own tracker", async () => {
      // Nothing to take away stores nothing.
      expect(await change(1, "cleared")).toBe("unchanged");
      expect((await admin.query("select 1 from job_ledger.outside_jobs where source_key like $1", [`%${id(1)}`])).rowCount).toBe(0);
      expect(await change(1, "interested")).toBe("saved");
      expect(await change(1, "interested")).toBe("unchanged");
      // Still to apply to, so still on the list.
      const listed = (await source.listed(query())).rows.find((row) => row.title === "Listed role 1");
      expect(listed).toMatchObject({ postingId: `listed:${id(1)}`, stage: "interested" });
      expect(await change(1, "applied", "2027-01-15")).toBe("saved");
      expect(await titles()).not.toContain("Listed role 1");
      const tracked = (await source.applications()).filter((item) => item.title === "Listed role 1");
      expect(tracked).toHaveLength(1);
      expect(tracked[0]).toMatchObject({
        outside: true,
        company: "Example Sigma",
        location: "Example City",
        url: "https://jobs.example.com/1",
        stage: "applied",
        appliedOn: "2027-01-15",
      });
      expect((await source.listed(query())).applied.map((item) => item.title)).toContain("Listed role 1");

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
      expect((await source.planJobs([exported]))[0]?.change).toBe("none");

      // Undone with the ID that the list's page still has.
      const now = { stage: "applied", appliedOn: "2027-01-15" } as const;
      expect(await source.undoStage(`listed:${id(1)}`, [{ stage: "cleared", appliedOn: null }], now)).toMatchObject({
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
      const before = await source.today(NOW);
      expect(before.matches.map((item) => item.postingId)).toContain(P.robotics);
      expect(await change(9, "applied", "2027-01-15")).toBe("saved");
      await admin.query("update job_ledger.second_source_entries set posting_id = $1 where entry_id = $2", [P.robotics, id(9)]);
      const after = await source.today(NOW);
      expect(after.matches.map((item) => item.postingId)).not.toContain(P.robotics);
      expect(after.matches).toHaveLength(before.matches.length - 1);
      expect([after.matchesInProgress, after.dismissedMatches]).toEqual([before.matchesInProgress + 1, before.dismissedMatches]);
      expect(await change(9, "dismissed")).toBe("saved");
      const dismissed = await source.today(NOW);
      expect([dismissed.matchesInProgress, dismissed.dismissedMatches]).toEqual([
        before.matchesInProgress,
        before.dismissedMatches + 1,
      ]);
      expect(await change(9, "cleared")).toBe("saved");
      expect((await source.today(NOW)).matches).toHaveLength(before.matches.length);
      // Judged a match, so it is on Today and no longer on the list.
      expect(await titles()).not.toContain("Listed role 9");
    });
  });

  describe("a job typed in", () => {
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
    const find = async (title: string) => (await source.applications()).find((item) => item.title === title);

    it("is stored with its note, once", async () => {
      expect(await source.addJob(typed())).toEqual({ state: "added" });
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
      expect(await source.addJob(typed({ title: "Other name" }))).toEqual(already);
      expect(await source.addJob(typed({ key: "k", url: null, company: "Example Omega, Inc.", title: "typed intern" }))).toEqual(already);

      // Taken off the page, it can be added again, on the row it has.
      expect(await set({ postingId: found?.postingId ?? "", stage: "cleared", appliedOn: null })).toBe("saved");
      expect(await source.addJob(typed({ stage: "applied", appliedOn: "2027-01-12" }))).toEqual({ state: "added" });
      expect(await find("Typed Intern")).toMatchObject({ postingId: found?.postingId, stage: "applied", appliedOn: "2027-01-12" });
    });

    it("keeps the day it was applied to under a later stage", async () => {
      const job = typed({ key: "Example Omega | OA Intern", url: null, title: "OA Intern", note: null, stage: "oa_todo", appliedOn: "2027-01-03" });
      expect(await source.addJob(job)).toEqual({ state: "added" });
      expect(await find("OA Intern")).toMatchObject({ stage: "oa_todo", appliedOn: "2027-01-03", url: null, note: null });
    });

    it("is tracked as the posting when this tool holds it", async () => {
      expect((await source.today(NOW)).matches.map((item) => item.postingId)).toContain(P.robotics);
      const job = typed({ key: "c", url: null, company: "Example Alpha", title: "Robotics Internship (Summer 2027)", stage: "applied", appliedOn: "2027-01-14" });
      expect(await source.addJob(job)).toEqual({ state: "added" });
      expect(await find("Robotics Internship (Summer 2027)")).toBeUndefined();
      expect(await find("Robotics Intern")).toMatchObject({
        postingId: P.robotics,
        outside: false,
        stage: "applied",
        appliedOn: "2027-01-14",
        note: "From a friend",
      });
      expect((await source.today(NOW)).matches.map((item) => item.postingId)).not.toContain(P.robotics);
      // The posting has a stage now, so the same role is here already.
      const again = typed({ key: "d", url: null, company: "Example Alpha", title: "Robotics Intern, 2027" });
      expect(await source.addJob(again)).toMatchObject({ state: "added" });
      expect(await source.addJob({ ...again, key: "e", title: "Robotics Intern" })).toMatchObject({ state: "already", stage: "applied" });
    });
  });
});
