// What each page reads, on the rows as seeded and a few runs added to them.
import { describe, expect, it, vi } from "vitest";

import { DECISIONS_PER_PAGE } from "../../src/data/decisions";
import { parseDecisionQuery, type DecisionQuery } from "../../src/rules/decisions";
import { utcDay } from "../../src/rules/schedule";
import { verdict } from "../../src/rules/verdict";
import { FILLERS, NOW, P } from "./seed";
import { NO_DATABASE, useSite } from "./site";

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

describe.skipIf(NO_DATABASE)("the pages' reads", () => {
  const site = useSite();

  it("reads freshness", async () => {
    const freshness = await site.source.freshness();
    expect(freshness.lastCompleteFinishedAt?.toISOString()).toBe("2027-01-15T13:50:00.000Z");
    expect(freshness.latestRun).toEqual({
      runId: site.seeded.runs.failed,
      startedAt: new Date("2027-01-15T19:00:00Z"),
      finishedAt: new Date("2027-01-15T19:01:00Z"),
      status: "failed",
      triggeredBy: "schedule",
    });
  });

  it("reads today's run, its gaps and the day before's run", async () => {
    const today = await site.source.today(NOW);
    expect(today.lastComplete?.run.runId).toBe(site.seeded.runs.today);
    expect(today.previousDay?.run.runId).toBe(site.seeded.runs.yesterday);
    expect(today.latestRun?.runId).toBe(site.seeded.runs.failed);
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
    const today = await site.source.today(NOW);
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
    const today = await site.source.today(NOW);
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
    expect((await site.source.posting(P.robotics))?.rating).toEqual(ratings.get(P.robotics));
    expect((await site.source.posting(P.controls))?.rating).toBeNull();
  });

  it("reads what a match says it pays, from its field and its text, without handing on the text (A148)", async () => {
    const set = (id: string, field: string | null, text: string) =>
      site.admin.query(
        "update job_ledger.postings set compensation = $2, description_text = $3 where posting_id = $1",
        [id, field, text],
      );
    const before = await site.admin.query(
      "select posting_id, compensation, description_text from job_ledger.postings where posting_id = any($1)",
      [[P.controls, P.vision, P.robotics]],
    );
    await set(P.controls, null, "We raised $90 million.\nInvented work.\n\n- Pay: $28 - $33 per hour\n- A $2,000/month housing stipend");
    await set(P.vision, "$22 – $27 per hour", "Invented work.");
    await set(P.robotics, null, "Invented work for good pay.");
    vi.stubEnv("LOWEST_HOURLY_PAY", "30");
    const today = await site.source.today(NOW);
    vi.unstubAllEnvs();
    expect(today.lowestPay).toBe(30);
    expect(today.matches.map((item) => [item.postingId, item.topPay])).toEqual([
      [P.controls, 33],
      [P.vision, 27],
      [P.robotics, null],
      [P.firmware, null],
    ]);
    expect(Object.keys(today.matches[0] ?? {})).not.toEqual(expect.arrayContaining(["payLines"]));
    expect(JSON.stringify(today.matches)).not.toContain("housing stipend");
    for (const row of before.rows) {
      await set(row.posting_id, row.compensation, row.description_text);
    }
  });

  it("keeps postings that passed the rules but were not judged apart", async () => {
    const today = await site.source.today(NOW);
    expect(today.notJudgedCounts).toEqual([
      { cause: "monthly_budget_reached", count: 1 },
      { cause: "no_description", count: 1 },
    ]);
  });

  it("pages through every decision, newest first", async () => {
    const first = await site.source.decisions(QUERY);
    expect(first.total).toBe(FILLERS + 13);
    expect(first.rows).toHaveLength(DECISIONS_PER_PAGE);
    expect(first.rows[0]).toMatchObject({
      postingId: P.testEngineer,
      outcome: "not_decided",
      notDecidedCause: "monthly_budget_reached",
      runId: site.seeded.runs.today,
      company: "Example Alpha",
      isCurrent: true,
    });
    const second = await site.source.decisions({ ...QUERY, page: 2 });
    expect(second.rows).toHaveLength(FILLERS + 13 - DECISIONS_PER_PAGE);
    const ids = [...first.rows, ...second.rows].map((row) => Number(row.decisionId));
    expect(ids).toEqual([...ids].sort((a, b) => b - a));
    expect(new Set(ids).size).toBe(FILLERS + 13);
    const beyond = await site.source.decisions({ ...QUERY, page: 3 });
    expect(beyond.rows).toEqual([]);
    expect(beyond.total).toBe(FILLERS + 13);
  });

  it("marks earlier decisions and can show only current ones", async () => {
    const both = await site.source.decisions({ ...QUERY, q: "examplealpha:1010" });
    expect(both.rows.map((row) => [row.outcome, row.isCurrent, row.reason])).toEqual([
      ["no_match", true, "Needs a graduate degree"],
      ["match", false, "Fits at first"],
    ]);
    const current = await site.source.decisions({ ...QUERY, q: "examplealpha:1010", currentOnly: true });
    expect(current.rows.map((row) => row.outcome)).toEqual(["no_match"]);
    const all = await site.source.decisions({ ...QUERY, currentOnly: true });
    expect(all.total).toBe(FILLERS + 12);
  });

  it("can show only decisions of open postings, as Today counts them", async () => {
    const today = await site.source.today(NOW);
    const notJudged = today.notJudgedCounts.reduce((sum, item) => sum + item.count, 0);
    expect(notJudged).toBe(2);
    // The link "see them all" on Today: its total is Today's count.
    const link = parseDecisionQuery({ outcome: "not_decided", current: "1", open: "1" });
    expect((await site.source.decisions(link)).total).toBe(notJudged);
    // Without the filter, the closed posting's decision is counted too.
    const all = await site.source.decisions({ ...link, openOnly: false });
    expect(all.rows.map((row) => row.postingId)).toEqual([P.testEngineer, P.epsilon, P.closedWaiting]);
    // Matches: the closed posting and the one on a board no longer listed are left out.
    const matches = await site.source.decisions({ ...QUERY, outcome: "match", currentOnly: true, openOnly: true });
    expect(matches.total).toBe(today.matches.length + today.dismissedMatches);
    expect((await site.source.decisions({ ...QUERY, outcome: "match", currentOnly: true })).total).toBe(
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
    const page = await site.source.decisions({ ...QUERY, q: text });
    expect(page.rows.map((row) => row.title)).toEqual(titles);
  });

  it("searches for a text with a control character, as the page reads it", async () => {
    const query = parseDecisionQuery({ q: "a\u0000b" });
    expect(query.q).toBe("a b");
    // "on a board no longer listed" is the reason of the Zeta decision.
    const page = await site.source.decisions(query);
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
    const page = await site.source.decisions({ ...QUERY, ...filter });
    expect(page.total).toBe(total);
  });

  it("filters by run", async () => {
    const page = await site.source.decisions({ ...QUERY, runId: site.seeded.runs.today });
    expect(page.rows.map((row) => row.postingId)).toEqual([P.testEngineer, P.changed]);
  });

  it("lists recent runs, newest first", async () => {
    const runs = await site.source.recentRuns(3);
    expect(runs.map((run) => run.runId)).toEqual([site.seeded.runs.failed, site.seeded.runs.today, site.seeded.runs.yesterday]);
  });

  it("adds up a run's coverage", async () => {
    const receipts = await site.source.receipts(site.seeded.runs.today, NOW);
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
    const receipts = await site.source.receipts(site.seeded.runs.today, NOW);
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

  it("sums the 31-day window and the month as the daily run does", async () => {
    const receipts = await site.source.receipts(site.seeded.runs.today, NOW);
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
    const receipts = await site.source.receipts(site.seeded.runs.today, NOW);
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
    const { companies } = await site.source.companies("2027-01-15");
    expect(companies.map((item) => item.name)).not.toContain("Example Kappa");
    expect((await site.source.receipts(site.seeded.runs.yesterday, NOW))?.revealed).toBeNull();
  });

  it("reads a run's miss rate, with figures only where there is enough data", async () => {
    const today = (await site.source.receipts(site.seeded.runs.today, NOW))?.missRate;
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
    const yesterday = (await site.source.receipts(site.seeded.runs.yesterday, NOW))?.missRate;
    expect(yesterday).toMatchObject({ status: "not_enough_data", figures: null, counts: { foundByBoth: 4 } });
    const failed = (await site.source.receipts(site.seeded.runs.failed, NOW))?.missRate;
    expect(failed).toEqual({
      computedAt: new Date("2027-01-15T15:00:00Z"),
      listError: "timeout: no answer in time",
      status: null,
      counts: null,
      figures: null,
    });
    expect((await site.source.receipts(site.seeded.runs.old, NOW))?.missRate).toBeNull();
  });

  it("gives no receipts for a run that does not exist", async () => {
    expect(await site.source.receipts("999999", NOW)).toBeNull();
  });

  it("reads the companies of a day's last complete run", async () => {
    const newest = await site.source.companies(null);
    expect(newest.day).toBe("2027-01-15");
    expect(newest.latestDay).toBe("2027-01-15");
    expect(newest.run?.runId).toBe(site.seeded.runs.today);
    expect(newest.companies.map((company) => [company.name, company.coverage, company.boardsListed, company.boardsChecked, company.boardsFailed])).toEqual([
      ["Example Beta", "not_read", 1, 0, 1],
      ["Example Gamma", "not_read", 1, 0, 0],
      ["Example Epsilon", "partial", 2, 1, 1],
      ["Example Delta", "not_covered", 1, 0, 0],
      ["Example Alpha", "covered", 1, 1, 0],
    ]);
    const before = await site.source.companies("2027-01-14");
    expect(before.run?.runId).toBe(site.seeded.runs.yesterday);
    expect(before.companies.map((company) => company.coverage)).toEqual([
      "not_covered",
      "covered",
      "covered",
      "covered",
      "covered",
    ]);
    // The last day that the page's address accepts.
    expect((await site.source.companies("9999-12-31")).run).toBeNull();
    const none = await site.source.companies("2027-01-13");
    expect(none).toEqual({ day: "2027-01-13", run: null, companies: [], latestDay: "2027-01-15" });
  });

  it("reads a posting with its decisions, events and the owner's statuses", async () => {
    const data = await site.source.posting(P.robotics);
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
      firstSeenRunId: site.seeded.runs.old,
    });
    expect(data?.decisions).toHaveLength(1);
    expect(data?.decisions[0]).toMatchObject({ outcome: "match", tags: ["preferred_location"] });
    expect(data?.decisions[0]?.call).toMatchObject({ model: "example-model", costUsd: "0.300000" });
    expect(data?.events).toEqual([
      {
        eventId: expect.any(String),
        runId: site.seeded.runs.old,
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
    const data = await site.source.posting(P.changed);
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
    const cleared = await site.source.posting(P.cleared);
    expect(cleared?.posting.descriptionText).toBe("");
    expect(cleared?.posting.textClearedAt?.toISOString()).toBe("2027-01-05T03:00:00.000Z");
    expect(cleared?.decisions).toEqual([]);
    const unlisted = await site.source.posting(P.unlistedBoard);
    expect(unlisted?.posting.boardListed).toBe(false);
  });

  it("gives nothing for an unknown posting", async () => {
    expect(await site.source.posting("greenhouse:examplealpha:no-such-id")).toBeNull();
    expect(await site.source.posting("' or 1=1 --")).toBeNull();
  });

  it("shows a run stored after the first read on the next read", async () => {
    const before = await site.source.today(NOW);
    expect(before.lastComplete?.run.runId).toBe(site.seeded.runs.today);
    const added = await site.admin.query<{ id: string }>(
      `insert into job_ledger.runs (started_at, finished_at, status, triggered_by, code_version, boards_listed)
       values ('2027-01-15T19:30:00Z', '2027-01-15T19:45:00Z', 'complete', 'workflow_dispatch', 'test', 0)
       returning run_id::text as id`,
    );
    const after = await site.source.today(NOW);
    expect(after.lastComplete?.run.runId).toBe(added.rows[0]?.id);
    expect(after.latestRun?.runId).toBe(added.rows[0]?.id);
    expect((await site.source.freshness()).lastCompleteFinishedAt?.toISOString()).toBe("2027-01-15T19:45:00.000Z");
  });

  // The tests from here on add rows, so they come last, in this order.

  it("counts a run that finished at exactly 00:00 UTC for the new day only (A77)", async () => {
    const added = await site.admin.query<{ id: string }>(
      `insert into job_ledger.runs (started_at, finished_at, status, triggered_by, code_version, boards_listed)
       values ('2027-01-15T23:50:00Z', '2027-01-16T00:00:00Z', 'complete', 'workflow_dispatch', 'test', 0)
       returning run_id::text as id`,
    );
    const midnight = added.rows[0]?.id;
    const now = new Date("2027-01-16T08:00:00Z");
    const today = await site.source.today(now);
    expect(today.lastComplete?.run.runId).toBe(midnight);
    expect(today.previousDay?.run.runId).not.toBe(midnight);
    expect(utcDay(today.previousDay?.run.finishedAt as Date)).toBe("2027-01-15");
    const result = verdict({ now, ...today });
    expect(result.isToday).toBe(true);
    expect(result.run?.runId).toBe(midnight);

    const before = await site.source.companies("2027-01-15");
    expect(before.run?.runId).not.toBe(midnight);
    expect(utcDay(before.run?.finishedAt as Date)).toBe("2027-01-15");
    expect((await site.source.companies("2027-01-16")).run?.runId).toBe(midnight);
    expect((await site.source.companies(null)).day).toBe("2027-01-16");
  });

  it("is Complete when a company's only unread board is on a system the tool cannot read (A78)", async () => {
    const [company] = (
      await site.admin.query<{ id: string }>(
        "insert into job_ledger.companies (name) values ('Example Eta') returning company_id::text as id",
      )
    ).rows;
    const boards: string[] = [];
    for (const ats of ["greenhouse", "workday"]) {
      const { rows } = await site.admin.query<{ id: string }>(
        `insert into job_ledger.boards (ats, region, token, token_key, api_host, company_name, company_id)
         values ($1, 'global', 'exampleeta', 'exampleeta', 'boards-api.example.com', 'Example Eta', $2)
         returning board_id::text as id`,
        [ats, company?.id],
      );
      boards.push(rows[0]?.id as string);
    }
    const { rows } = await site.admin.query<{ id: string }>(
      `insert into job_ledger.runs (started_at, finished_at, status, triggered_by, code_version, boards_listed)
       values ('2027-01-16T13:20:00Z', '2027-01-16T13:40:00Z', 'complete', 'schedule', 'test', 2)
       returning run_id::text as id`,
    );
    const runId = rows[0]?.id;
    for (const [boardId, outcome, seen] of [
      [boards[0], "ok", 1],
      [boards[1], "unsupported", null],
    ] as const) {
      await site.admin.query(
        `insert into job_ledger.board_fetches
           (run_id, board_id, company_id, fetched_at, outcome, requests_sent, postings_seen, warnings)
         values ($1, $2, $3, '2027-01-16T13:30:00Z', $4, $5, $6, '[]'::jsonb)`,
        [runId, boardId, company?.id, outcome, outcome === "ok" ? 1 : 0, seen],
      );
    }

    const day = await site.source.companies("2027-01-16");
    expect(day.run?.runId).toBe(runId);
    expect(
      day.companies.map((item) => [item.name, item.coverage, item.boardsListed, item.boardsChecked, item.boardsFailed, item.boardsSkipped, item.boardsNotCovered]),
    ).toEqual([["Example Eta", "partial", 2, 1, 0, 0, 1]]);

    const now = new Date("2027-01-16T20:00:00Z");
    const today = await site.source.today(now);
    expect(today.lastComplete?.run.runId).toBe(runId);
    const result = verdict({ now, ...today });
    // Only the postings waiting for a decision are a gap; the Workday board is not.
    expect(result.gaps.map((gap) => gap.kind)).toEqual(["postings_not_decided"]);
    expect(result.notCovered.map((item) => item.name)).toEqual(["Example Eta"]);
    expect(verdict({ now, ...today, undecided: [] }).kind).toBe("complete");
  });
});
