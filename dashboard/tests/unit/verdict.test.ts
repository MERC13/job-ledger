// The verdict rules of SPEC.md 2.6 and A76 to A79, with a fixed clock.
import { describe, expect, it } from "vitest";

import type { BoardProblem, CompanyCoverage, DayRun } from "../../src/data/coverage";
import type { Run } from "../../src/data/runs";
import type { UndecidedCount } from "../../src/data/today";
import { gapsOf, verdict, type VerdictInput } from "../../src/rules/verdict";

function at(text: string): Date {
  return new Date(text);
}

function run(
  runId: string,
  started: string,
  finished: string | null,
  status: Run["status"] = "complete",
  triggeredBy = "schedule",
): Run {
  return {
    runId,
    startedAt: at(started),
    finishedAt: finished === null ? null : at(finished),
    status,
    triggeredBy,
  };
}

function board(boardId: string, outcome: string, errorKind: string): BoardProblem {
  return {
    boardId,
    company: `Example ${boardId}`,
    ats: "greenhouse",
    token: `token-${boardId}`,
    outcome,
    errorKind,
    errorDetail: null,
    httpStatus: null,
  };
}

function company(
  companyId: string,
  coverage: CompanyCoverage["coverage"],
  boards: Partial<CompanyCoverage> = {},
): CompanyCoverage {
  return {
    companyId,
    name: `Example ${companyId}`,
    coverage,
    boardsListed: 1,
    boardsChecked: coverage === "covered" ? 1 : 0,
    boardsRecent: 0,
    boardsFailed: coverage === "not_read" ? 1 : 0,
    boardsSkipped: 0,
    boardsNotCovered: coverage === "not_covered" ? 1 : 0,
    ...boards,
  };
}

// One board read and one that failed: partly covered, and a gap.
const PARTLY_FAILED = company("a", "partial", { boardsListed: 2, boardsChecked: 1, boardsFailed: 1 });
// One board read and one on a system the tool cannot read: "partial" in the
// database's view, yet no gap (A78): it is listed under "not covered".
const PARTLY_UNSUPPORTED = company("m", "partial", { boardsListed: 2, boardsChecked: 1, boardsNotCovered: 1 });

function clean(of: Run, companies: CompanyCoverage[] = []): DayRun {
  return { run: of, failedBoards: [], skippedBoards: [], companies };
}

const TODAY_RUN = run("12", "2027-01-15T17:36:00Z", "2027-01-15T17:50:00Z");
const YESTERDAY_RUN = run("11", "2027-01-14T17:40:00Z", "2027-01-14T17:52:00Z", "complete_with_errors");
const AFTER_CUTOFF = at("2027-01-15T20:00:00Z");
const BEFORE_CUTOFF = at("2027-01-15T12:00:00Z");

function input(overrides: Partial<VerdictInput>): VerdictInput {
  return {
    now: AFTER_CUTOFF,
    lastComplete: null,
    previousDay: null,
    latestRun: null,
    undecided: [],
    ...overrides,
  };
}

describe("a run finished today", () => {
  it("is Complete when every board was read and every posting decided", () => {
    const result = verdict(
      input({ lastComplete: clean(TODAY_RUN), latestRun: TODAY_RUN, undecided: [] }),
    );
    expect(result.kind).toBe("complete");
    expect(result.headline).toBe("Complete");
    expect(result.isToday).toBe(true);
    expect(result.day).toBe("2027-01-15");
    expect(result.run?.runId).toBe("12");
    expect(result.gaps).toEqual([]);
    expect(result.notes).toEqual([]);
  });

  it("lists companies not covered but stays Complete (A78)", () => {
    const notCovered = [company("d", "not_covered"), company("e", "not_covered")];
    const result = verdict(
      input({ lastComplete: clean(TODAY_RUN, notCovered), latestRun: TODAY_RUN }),
    );
    expect(result.kind).toBe("complete");
    expect(result.notCovered.map((item) => item.companyId)).toEqual(["d", "e"]);
    expect(result.notCoveredFrom?.runId).toBe("12");
  });

  it("is Complete with gaps and lists each gap", () => {
    const dayRun: DayRun = {
      run: TODAY_RUN,
      failedBoards: [board("1", "error", "http_error"), board("2", "not_found", "not_found")],
      skippedBoards: [board("3", "skipped", "too_soon")],
      companies: [PARTLY_FAILED, company("b", "not_read"), company("c", "not_covered")],
    };
    const undecided: UndecidedCount[] = [
      { cause: "monthly_budget_reached", count: 7 },
      { cause: null, count: 2 },
      { cause: "no_description", count: 0 },
    ];
    const result = verdict(input({ lastComplete: dayRun, latestRun: TODAY_RUN, undecided }));
    expect(result.kind).toBe("complete_with_gaps");
    expect(result.headline).toBe("Complete with gaps");
    expect(result.gaps.map((gap) => gap.kind)).toEqual([
      "failed_boards",
      "skipped_boards",
      "companies_partly_covered",
      "companies_not_read",
      "postings_not_decided",
    ]);
    const postings = result.gaps.at(-1);
    expect(postings).toEqual({
      kind: "postings_not_decided",
      total: 9,
      counts: [
        { cause: "monthly_budget_reached", count: 7 },
        { cause: null, count: 2 },
      ],
    });
    expect(result.notCovered.map((item) => item.companyId)).toEqual(["c"]);
  });

  it.each([
    ["a failed board", { failedBoards: [board("1", "error", "timeout")] }],
    ["a skipped board", { skippedBoards: [board("1", "skipped", "robots")] }],
    ["a company partly covered for a failed board", { companies: [PARTLY_FAILED] }],
    [
      "a company partly covered for a skipped board",
      { companies: [company("a", "partial", { boardsListed: 2, boardsChecked: 1, boardsSkipped: 1 })] },
    ],
    ["a company not read", { companies: [company("a", "not_read")] }],
  ])("is not Complete with %s", (_name, change) => {
    const result = verdict(input({ lastComplete: { ...clean(TODAY_RUN), ...change } }));
    expect(result.kind).toBe("complete_with_gaps");
  });

  it("is Complete when a company's only unread board is on a system the tool cannot read (A78)", () => {
    const result = verdict(
      input({ lastComplete: clean(TODAY_RUN, [PARTLY_UNSUPPORTED, company("c", "not_covered")]) }),
    );
    expect(result.kind).toBe("complete");
    expect(result.gaps).toEqual([]);
    expect(result.notCovered.map((item) => item.companyId)).toEqual(["m", "c"]);
  });

  it("counts a company with a failed board as a gap and lists its board not covered too", () => {
    const mixed = company("x", "partial", {
      boardsListed: 3,
      boardsChecked: 1,
      boardsFailed: 1,
      boardsNotCovered: 1,
    });
    const unread = company("y", "not_read", { boardsListed: 2, boardsSkipped: 1, boardsNotCovered: 1 });
    const result = verdict(input({ lastComplete: clean(TODAY_RUN, [unread, mixed]) }));
    expect(result.kind).toBe("complete_with_gaps");
    expect(result.gaps).toEqual([
      { kind: "companies_partly_covered", companies: [mixed] },
      { kind: "companies_not_read", companies: [unread] },
    ]);
    expect(result.notCovered.map((item) => item.companyId)).toEqual(["y", "x"]);
  });

  it("is not Complete while an open posting has no decision yet", () => {
    const result = verdict(
      input({ lastComplete: clean(TODAY_RUN), undecided: [{ cause: null, count: 1 }] }),
    );
    expect(result.kind).toBe("complete_with_gaps");
  });

  it("counts a run that finished at 00:05 UTC as that day's", () => {
    const late = run("13", "2027-01-14T23:55:00Z", "2027-01-15T00:05:00Z");
    const result = verdict(input({ now: at("2027-01-15T00:10:00Z"), lastComplete: clean(late) }));
    expect(result.isToday).toBe(true);
    expect(result.run?.runId).toBe("13");
  });

  it("counts a run started by hand", () => {
    const byHand = run("14", "2027-01-15T09:00:00Z", "2027-01-15T09:10:00Z", "complete", "workflow_dispatch");
    const result = verdict(input({ now: BEFORE_CUTOFF, lastComplete: clean(byHand) }));
    expect(result.isToday).toBe(true);
    expect(result.kind).toBe("complete");
  });

  it("notes a run that is still running", () => {
    const running = run("13", "2027-01-15T19:30:00Z", null, "running");
    const result = verdict(input({ lastComplete: clean(TODAY_RUN), latestRun: running }));
    expect(result.kind).toBe("complete");
    expect(result.notes).toEqual(["A run started 2027-01-15 19:30 UTC and is still running."]);
  });

  it("notes a later run that failed", () => {
    const failed = run("13", "2027-01-15T19:00:00Z", "2027-01-15T19:01:00Z", "failed");
    const result = verdict(input({ lastComplete: clean(TODAY_RUN), latestRun: failed }));
    expect(result.kind).toBe("complete");
    expect(result.notes).toEqual(["The latest run started 2027-01-15 19:00 UTC and failed."]);
  });

  it("does not count a failed run, even one that finished today", () => {
    const failed = run("13", "2027-01-15T17:36:00Z", "2027-01-15T17:40:00Z", "failed");
    const result = verdict(input({ lastComplete: clean(failed), latestRun: failed }));
    expect(result.kind).toBe("no_complete_run");
  });
});

describe("no complete run today", () => {
  it("says so from 19:17 UTC, with the latest run's time and status", () => {
    const failed = run("13", "2027-01-15T17:36:00Z", "2027-01-15T17:40:00Z", "failed");
    const result = verdict(
      input({
        now: at("2027-01-15T19:17:00Z"),
        lastComplete: clean(YESTERDAY_RUN, [company("d", "not_covered")]),
        previousDay: clean(YESTERDAY_RUN),
        latestRun: failed,
      }),
    );
    expect(result.kind).toBe("no_complete_run");
    expect(result.headline).toBe("No complete run today");
    expect(result.isToday).toBe(true);
    expect(result.run).toBeNull();
    expect(result.notes).toEqual(["The latest run started 2027-01-15 17:36 UTC and failed."]);
    // Companies not covered are listed under every verdict, from the newest complete run.
    expect(result.notCovered.map((item) => item.companyId)).toEqual(["d"]);
    expect(result.notCoveredFrom?.runId).toBe("11");
  });

  it("shows the day before's verdict until 19:17 UTC, without the postings waiting now", () => {
    const result = verdict(
      input({
        now: at("2027-01-15T19:16:59.999Z"),
        lastComplete: clean(YESTERDAY_RUN),
        previousDay: clean(YESTERDAY_RUN),
        latestRun: YESTERDAY_RUN,
        undecided: [{ cause: "monthly_budget_reached", count: 3 }],
      }),
    );
    expect(result.isToday).toBe(false);
    expect(result.day).toBe("2027-01-14");
    // Undecided postings are counted as of now: they belong to today's verdict only.
    expect(result.kind).toBe("complete");
    expect(result.headline).toBe("Complete on 2027-01-14");
    expect(result.gaps).toEqual([]);
    expect(result.notes).toEqual([
      `Today's run has not finished; "No complete run today" shows from 19:17 UTC if none finishes before then.`,
    ]);
  });

  it("keeps the day before's board gaps", () => {
    const dayBefore: DayRun = { ...clean(YESTERDAY_RUN), failedBoards: [board("1", "error", "timeout")] };
    const result = verdict(
      input({
        now: BEFORE_CUTOFF,
        lastComplete: dayBefore,
        previousDay: dayBefore,
        undecided: [{ cause: null, count: 2 }],
      }),
    );
    expect(result.headline).toBe("Complete with gaps on 2027-01-14");
    expect(result.gaps.map((gap) => gap.kind)).toEqual(["failed_boards"]);
  });

  it("says no complete run finished the day before when none did", () => {
    const older = run("10", "2027-01-13T17:40:00Z", "2027-01-13T17:52:00Z");
    const result = verdict(
      input({ now: BEFORE_CUTOFF, lastComplete: clean(older), previousDay: clean(older), latestRun: older }),
    );
    expect(result.kind).toBe("no_complete_run");
    expect(result.headline).toBe("No complete run on 2027-01-14");
    expect(result.isToday).toBe(false);
  });

  it("says no run is stored on an empty database", () => {
    const result = verdict(input({ now: BEFORE_CUTOFF }));
    expect(result.headline).toBe("No complete run on 2027-01-14");
    expect(result.notes.at(-1)).toBe("No run is stored yet.");
    expect(result.notCovered).toEqual([]);
  });

  it("does not take the day before's run for today after 19:17 UTC", () => {
    const result = verdict(
      input({ lastComplete: clean(YESTERDAY_RUN), previousDay: clean(YESTERDAY_RUN), latestRun: YESTERDAY_RUN }),
    );
    expect(result.headline).toBe("No complete run today");
  });
});

describe("gapsOf", () => {
  it("leaves out causes with no posting", () => {
    expect(gapsOf(clean(TODAY_RUN), [{ cause: "cap_reached", count: 0 }])).toEqual([]);
  });

  it("leaves out a company whose unread boards are all on systems the tool cannot read", () => {
    expect(gapsOf(clean(TODAY_RUN, [PARTLY_UNSUPPORTED, company("c", "not_covered")]), [])).toEqual([]);
  });
});
