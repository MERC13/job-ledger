// The data layer against a real PostgreSQL, logged in as job_ledger_dashboard
// (SPEC.md, A72, A75 and A82 to A85). Skipped without TEST_DATABASE_URL,
// unless REQUIRE_POSTGRES_TESTS=1, as CI sets it.
import { Client } from "pg";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

import { closePool, DatabaseError, withSnapshot, WrongRoleError } from "../../src/data/db";
import { PAGE_SIZE, PgSource } from "../../src/data/pg-source";
import { settingsFrom, type ConnectionSettings } from "../../src/data/settings";
import type { DecisionQuery } from "../../src/data/types";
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
  page: 1,
};

describe("the migration files", () => {
  it("are read with migrate.py's bootstrap", () => {
    expect(bootstrapSql()).toContain("create schema if not exists job_ledger;");
    expect(migrations().map((item) => item.version)).toEqual([1, 2, 3, 4, 5, 6]);
  });
});

describe.skipIf(URL_TEXT === null)("PgSource as job_ledger_dashboard", () => {
  let admin: Client;
  let seeded: Seeded;
  let dashboardUrl: string;
  let source: PgSource;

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

  it("lists matches in the order of A12, without the dismissed ones", async () => {
    const today = await source.today(NOW);
    expect(today.matches.map((item) => [item.postingId, item.preferredLocation, item.termNotStated, item.notPubliclyListed, item.ownerStatus])).toEqual([
      [P.robotics, true, false, false, "cleared"],
      [P.controls, false, false, false, null],
      [P.vision, false, false, false, "shortlisted"],
      [P.firmware, false, true, true, null],
    ]);
    expect(today.dismissedMatches).toBe(1);
    const first = today.matches[0];
    expect(first?.company).toBe("Example Alpha");
    expect(first?.url).toBe("https://boards.example.com/1001");
    expect(first?.applyUrl).toBe("https://boards.example.com/1001/apply");
    expect(first?.firstSeenAt.toISOString()).toBe("2027-01-10T13:30:00.000Z");
    expect(today.matches[3]?.applyUrl).toBeNull();
  });

  it("keeps postings that passed the rules but were not judged apart", async () => {
    const today = await source.today(NOW);
    expect(today.notJudgedCounts).toEqual([
      { cause: "monthly_budget_reached", count: 1 },
      { cause: "no_description", count: 1 },
    ]);
    expect(today.notJudged.map((item) => [item.postingId, item.notDecidedCause])).toEqual([
      [P.testEngineer, "monthly_budget_reached"],
      [P.epsilon, "no_description"],
    ]);
  });

  it("pages through every decision, newest first", async () => {
    const first = await source.decisions(QUERY);
    expect(first.total).toBe(FILLERS + 12);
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
    expect(second.rows).toHaveLength(FILLERS + 12 - PAGE_SIZE);
    const ids = [...first.rows, ...second.rows].map((row) => Number(row.decisionId));
    expect(ids).toEqual([...ids].sort((a, b) => b - a));
    expect(new Set(ids).size).toBe(FILLERS + 12);
    const beyond = await source.decisions({ ...QUERY, page: 3 });
    expect(beyond.rows).toEqual([]);
    expect(beyond.total).toBe(FILLERS + 12);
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
    expect(all.total).toBe(FILLERS + 11);
  });

  it.each([
    ["50%", ["Controls Intern, 50% travel"]],
    ["test_e", ["Test_Engineer Co-op"]],
    ["TEST_ENGINEER", ["Test_Engineer Co-op"]],
    ["graduate", ["Changed Intern"]],
    ["example beta", []],
    ["no such words", []],
  ])("searches for %j as written", async (text, titles) => {
    const page = await source.decisions({ ...QUERY, q: text });
    expect(page.rows.map((row) => row.title)).toEqual(titles);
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
      requestsSent: 5,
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
});
