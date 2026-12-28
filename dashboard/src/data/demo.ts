// What a visitor sees: invented data in the shapes the pages read (SPEC.md,
// A147). This file must never reach the database: it imports only types from
// the files that do, and a test checks that. Its dates count back from now, so
// the demo is never stale.
import "server-only";

import type { DecisionQuery } from "../rules/decisions";
import { JOBS_PER_PAGE, LIKELY_KINDS, type Kind, type ListedQuery } from "../rules/public-list";
import { DAY_MS, utcDay } from "../rules/schedule";
import { hasApplyDay, stateOf, TO_APPLY, type Stage } from "../rules/stages";
import type { TrackedPosting } from "./applications";
import type { BoardProblem, CompaniesData, CompanyCoverage, DayRun } from "./coverage";
import type { DecisionPage, DecisionRow } from "./decisions";
import {
  COMPANIES,
  JUDGED,
  LISTED,
  LOWEST_PAY,
  NOT_JUDGED,
  OUTSIDE,
  PREFERRED,
  SHAKY,
  TURNED_AWAY,
  type DemoCompany,
} from "./demo-jobs";
import type { PostingData, PostingDecision } from "./posting";
import type { ListedJob, PublicListPage } from "./public-list";
import type { Rating } from "./ratings";
import type { PurposeSpending, ReceiptsData } from "./receipts";
import type { Freshness, Run } from "./runs";
import type { SourceApi } from "./source";
import type { OpenMatch, TodayData } from "./today";

/** The first run is this many days before the newest; older than every job here. */
const RUNS = 90;
/** The days of the spending window, as receipts.WINDOW_DAYS. */
const WINDOW = 31;
const DECISIONS_PER_PAGE = 50;
/** Run IDs count days from here, so a run keeps its ID while the demo's days pass. */
const FIRST_RUN_DAY = Date.UTC(2026, 5, 1) / DAY_MS;
const STARTS = 13 * 3_600_000 + 41 * 60_000;
const LASTS = 12 * 60_000;
const LINK = "https://example.com/";
const MATCHER = "d3m0a1b2c3d4e5f60718293a4b5c6d7e";
const MODEL = "claude-opus-5-5";
const NO_NOTES: ReadonlyMap<string, string> = new Map();

interface Move {
  stage: Stage;
  age: number;
}

interface DemoPosting {
  postingId: string;
  number: number;
  company: DemoCompany & { ats: string };
  title: string;
  location: string;
  /** Days between its first run and the newest. */
  age: number;
  closed: number | null;
  outcome: "match" | "no_match" | "not_decided";
  rule: string | null;
  category: string | null;
  reason: string | null;
  scores: { experience: number; chance: number; why: string } | null;
  seasonNotStated: boolean;
  /** Dollars an hour, or null when the posting does not say. */
  pay: number | null;
  moves: readonly Move[];
}

function token(company: string): string {
  return company.toLowerCase().replaceAll(" ", "");
}

function postings(): DemoPosting[] {
  const boards = new Map(COMPANIES.map((company) => [company.name, company]));
  const all: DemoPosting[] = [];
  const add = (name: string, rest: Omit<DemoPosting, "postingId" | "number" | "company">) => {
    const company = boards.get(name);
    if (company === undefined || company.ats === null) {
      throw new Error(`the demo has no board for ${name}`);
    }
    const number = 41_000 + all.length;
    all.push({
      ...rest,
      number,
      company: { ...company, ats: company.ats },
      postingId: `${company.ats}:${token(name)}:${number}`,
    });
  };
  COMPANIES.forEach((company, row) => {
    if (company.ats === null || company.name === SHAKY) {
      return;
    }
    TURNED_AWAY.forEach((each, column) => {
      // A spread of boards and days that looks like none in particular.
      if ((row * 7 + column * 3) % 5 === 0) {
        return;
      }
      add(company.name, {
        title: each.title,
        location: each.rule === "outside_country" ? "Toronto, Canada" : (PREFERRED[row % 2] ?? ""),
        age: (row * 13 + column * 29) % 85,
        closed: null,
        outcome: "no_match",
        rule: each.rule,
        category: each.category,
        reason: each.reason,
        scores: null,
        seasonNotStated: false,
        pay: null,
        moves: [],
      });
    });
  });
  add(NOT_JUDGED.company, {
    ...NOT_JUDGED,
    closed: null,
    outcome: "not_decided",
    rule: null,
    category: null,
    reason: null,
    scores: null,
    seasonNotStated: false,
    pay: null,
    moves: [],
  });
  for (const { company, stages, closed, seasonNotStated, pay, ...rest } of JUDGED) {
    add(company, {
      ...rest,
      closed: closed ?? null,
      outcome: rest.scores === null ? "no_match" : "match",
      rule: null,
      seasonNotStated: seasonNotStated ?? false,
      pay: pay ?? null,
      moves: stages ?? [],
    });
  }
  return all;
}

const POSTINGS = postings();

function usdOf(input: number, output: number, cacheRead: number): number {
  return (input * 4 + output * 20 + cacheRead * 0.2) / 1_000_000;
}

/** What one invented call of each kind reads, writes and costs. */
const CALLS = {
  matching: { input: 900, output: 160, cacheRead: 2_400, usd: usdOf(900, 160, 2_400) },
  rating: { input: 1_000, output: 240, cacheRead: 2_400, usd: usdOf(1_000, 240, 2_400) },
};

function includes(text: string, search: string | null): boolean {
  return search === null || text.toLowerCase().includes(search.toLowerCase());
}

function pageOf<T>(rows: readonly T[], page: number, size: number): T[] {
  return rows.slice((page - 1) * size, page * size);
}

function tagsOf(posting: DemoPosting): string[] {
  return [
    ...(PREFERRED.includes(posting.location) ? ["preferred_location"] : []),
    ...(posting.seasonNotStated ? ["term_not_stated"] : []),
  ];
}

const refused = (): Promise<never> => Promise.reject(new Error("the demo stores nothing"));

export class DemoSource implements SourceApi {
  /** 00:00 UTC of the day of the newest finished run. */
  private readonly newest: number;

  constructor(private readonly now: Date) {
    const today = Math.floor(now.getTime() / DAY_MS) * DAY_MS;
    this.newest = now.getTime() >= today + STARTS + LASTS ? today : today - DAY_MS;
  }

  /** The run that many days before the newest. */
  private run(age: number): Run {
    const day = this.newest - age * DAY_MS;
    return {
      runId: String(day / DAY_MS - FIRST_RUN_DAY + 1),
      startedAt: new Date(day + STARTS),
      finishedAt: new Date(day + STARTS + LASTS),
      status: this.shaky(age) ? "complete_with_errors" : "complete",
      triggeredBy: "schedule",
    };
  }

  private shaky(age: number): boolean {
    return (this.newest / DAY_MS - age) % 3 === 0;
  }

  private ageOfDay(day: string): number | null {
    const age = (this.newest - Date.parse(`${day}T00:00:00Z`)) / DAY_MS;
    return age >= 0 && age < RUNS ? age : null;
  }

  private companiesOf(age: number): CompanyCoverage[] {
    const order = { not_read: 0, partial: 1, not_covered: 2, covered: 3 };
    return COMPANIES.map((company, index): CompanyCoverage => {
      const failed = company.name === SHAKY && this.shaky(age);
      const outside = company.ats === null;
      return {
        companyId: String(index + 1),
        name: company.name,
        coverage: outside ? "not_covered" : failed ? "not_read" : "covered",
        boardsListed: 1,
        boardsChecked: outside || failed ? 0 : 1,
        boardsRecent: 0,
        boardsFailed: failed ? 1 : 0,
        boardsSkipped: 0,
        boardsNotCovered: outside ? 1 : 0,
      };
    }).sort((a, b) => order[a.coverage] - order[b.coverage] || a.name.localeCompare(b.name));
  }

  private problemsOf(age: number): BoardProblem[] {
    return this.shaky(age)
      ? [
          {
            boardId: String(COMPANIES.findIndex((company) => company.name === SHAKY) + 1),
            company: SHAKY,
            ats: "greenhouse",
            token: token(SHAKY),
            outcome: "error",
            errorKind: "timeout",
            errorDetail: "no answer within 30 seconds, after 3 tries",
            httpStatus: null,
          },
        ]
      : [];
  }

  private dayRun(age: number): DayRun {
    return {
      run: this.run(age),
      failedBoards: this.problemsOf(age),
      skippedBoards: [],
      companies: this.companiesOf(age).filter((company) => company.coverage !== "covered"),
    };
  }

  private at(age: number, minutes = 0): Date {
    return new Date(this.newest - age * DAY_MS + STARTS + minutes * 60_000);
  }

  private ratingOf(posting: DemoPosting): Rating | null {
    return posting.scores === null
      ? null
      : {
          experience: posting.scores.experience,
          experienceReason: posting.scores.why,
          chance: posting.scores.chance,
          chanceReason: "",
          ratedAt: this.at(posting.age, 9),
          isCurrent: true,
        };
  }

  private decisionId(posting: DemoPosting): string {
    return String(posting.number);
  }

  private stateOf(moves: readonly Move[]): { stage: Stage; appliedOn: string | null } {
    const applied = moves.find((move) => move.stage === "applied");
    return stateOf(
      moves.at(-1)?.stage ?? "cleared",
      applied === undefined ? null : utcDay(this.at(applied.age)),
    );
  }

  private tracked(): TrackedPosting[] {
    const held = POSTINGS.filter((posting) => posting.moves.length > 0).map((posting) => ({
      postingId: posting.postingId,
      outside: false,
      company: posting.company.name,
      title: posting.title,
      location: posting.location,
      isOpen: posting.closed === null,
      moves: posting.moves,
    }));
    const outside = OUTSIDE.map(({ company, title, location, stages }, index) => ({
      postingId: `outside:${index + 1}`,
      outside: true,
      company,
      title,
      location,
      isOpen: true,
      moves: stages as readonly Move[],
    }));
    return [...held, ...outside]
      .map(({ moves, ...job }) => ({
        ...job,
        ...this.stateOf(moves),
        url: LINK,
        applyUrl: null,
        note: null,
        updatedAt: this.at(moves.at(-1)?.age ?? 0, -300),
      }))
      .sort((a, b) => b.updatedAt.getTime() - a.updatedAt.getTime());
  }

  private listed(): ListedJob[] {
    return LISTED.map((job, index) => ({
      postingId: `listed:demo-${index + 1}`,
      held: false,
      company: job.company,
      title: job.title,
      locations: job.locations,
      url: LINK,
      kind: job.kind,
      preferredLocation: job.locations.some((place) => PREFERRED.includes(place)),
      postedAt: this.at(job.age, -120),
      stage: "cleared" as const,
      rough: job.rough,
    })).sort((a, b) => b.postedAt.getTime() - a.postedAt.getTime());
  }

  async freshness(): Promise<Freshness> {
    const latestRun = this.run(0);
    return { lastCompleteFinishedAt: latestRun.finishedAt, latestRun };
  }

  async today(): Promise<TodayData> {
    const matches = POSTINGS.filter((each) => each.outcome === "match" && each.closed === null);
    const stage = (posting: DemoPosting) => this.stateOf(posting.moves).stage;
    const listed = this.listed();
    const left = listed.filter((job) => !onApplyNext(job));
    const lastComplete = this.dayRun(0);
    const isToday = utcDay(this.now) === utcDay(new Date(this.newest));
    const waiting = POSTINGS.filter((each) => each.outcome === "not_decided").length;
    return {
      lastComplete,
      previousDay: isToday ? this.dayRun(1) : lastComplete,
      latestRun: lastComplete.run,
      undecided: [{ cause: "no_description", count: waiting }],
      matches: matches
        .filter((each) => TO_APPLY.includes(stage(each)))
        .map(
          (each): OpenMatch => ({
            postingId: each.postingId,
            company: each.company.name,
            title: each.title,
            location: each.location,
            url: LINK,
            applyUrl: null,
            preferredLocation: PREFERRED.includes(each.location),
            termNotStated: each.seasonNotStated,
            notPubliclyListed: false,
            reason: each.reason,
            postedAt: this.at(each.age, -120),
            firstSeenAt: this.at(each.age),
            decidedAt: this.at(each.age, 6),
            stage: stage(each),
            rating: this.ratingOf(each),
            topPay: each.pay,
          }),
        ),
      lowestPay: LOWEST_PAY,
      matchesInProgress: matches.filter((each) => hasApplyDay(stage(each))).length,
      dismissedMatches: matches.filter((each) => stage(each) === "dismissed").length,
      listed: listed.filter(onApplyNext),
      leftOnList: {
        otherRoles: left.filter((job) => job.rough !== null).length,
        notScored: left.filter((job) => job.rough === null).length,
      },
      tracked: this.tracked(),
      notes: NO_NOTES,
      notJudgedCounts: [{ cause: "no_description", count: waiting }],
    };
  }

  async applications(): Promise<TrackedPosting[]> {
    return this.tracked();
  }

  async publicList(query: ListedQuery): Promise<PublicListPage> {
    const passed = this.listed().filter(
      (job) =>
        includes([job.title, job.company, ...job.locations].join("\n"), query.q) &&
        (!query.preferredOnly || job.preferredLocation) &&
        (!query.restOnly || !onApplyNext(job)),
    );
    const counts = new Map<Kind, number>();
    for (const { kind } of passed) {
      counts.set(kind, (counts.get(kind) ?? 0) + 1);
    }
    const rows = passed.filter((job) => query.kinds.includes(job.kind));
    return {
      rows: pageOf(rows, query.page, JOBS_PER_PAGE),
      total: rows.length,
      page: query.page,
      pageSize: JOBS_PER_PAGE,
      counts: [...counts].map(([kind, count]) => ({ kind, count })),
      readAt: this.run(0).startedAt,
      applied: this.tracked().filter((job) => hasApplyDay(job.stage)),
      notes: NO_NOTES,
    };
  }

  async decisions(query: DecisionQuery): Promise<DecisionPage> {
    const rows = POSTINGS.map((posting): DecisionRow & { open: boolean } => ({
      ...this.decisionOf(posting),
      postingId: posting.postingId,
      title: posting.title,
      company: posting.company.name,
      isCurrent: true,
      open: posting.closed === null,
    }))
      .filter(
        (row) =>
          includes([row.title, row.company, row.reason ?? "", row.postingId].join("\n"), query.q) &&
          (query.outcome === null || row.outcome === query.outcome) &&
          (query.decidedBy === null || row.decidedBy === query.decidedBy) &&
          (query.rule === null || row.ruleName === query.rule) &&
          (query.cause === null || row.notDecidedCause === query.cause) &&
          (query.category === null || row.reasonCategory === query.category) &&
          (query.runId === null || row.runId === query.runId) &&
          (!query.openOnly || row.open),
      )
      .sort(
        (a, b) =>
          b.decidedAt.getTime() - a.decidedAt.getTime() || Number(b.decisionId) - Number(a.decisionId),
      );
    return {
      rows: pageOf(rows, query.page, DECISIONS_PER_PAGE),
      total: rows.length,
      page: query.page,
      pageSize: DECISIONS_PER_PAGE,
    };
  }

  async companies(asked: string | null): Promise<CompaniesData> {
    const latestDay = utcDay(new Date(this.newest));
    const day = asked ?? latestDay;
    const age = this.ageOfDay(day);
    return age === null
      ? { day, run: null, companies: [], latestDay }
      : { day, run: this.run(age), companies: this.companiesOf(age), latestDay };
  }

  async recentRuns(limit: number): Promise<Run[]> {
    return Array.from({ length: Math.min(limit, RUNS) }, (_, age) => this.run(age));
  }

  /** What the calls of these runs cost, by purpose. */
  private spending(ages: readonly number[]): PurposeSpending[] {
    const judged = POSTINGS.filter((each) => each.rule === null && each.outcome !== "not_decided");
    const inRuns = judged.filter((each) => ages.includes(each.age));
    const counts = {
      matching: inRuns.length,
      rating: inRuns.filter((each) => each.scores !== null).length,
    };
    return (["matching", "rating"] as const)
      .filter((purpose) => counts[purpose] > 0)
      .map((purpose) => ({
        purpose,
        calls: counts[purpose],
        openCalls: 0,
        inputTokens: counts[purpose] * CALLS[purpose].input,
        outputTokens: counts[purpose] * CALLS[purpose].output,
        cacheWriteTokens: 0,
        cacheReadTokens: counts[purpose] * CALLS[purpose].cacheRead,
        costUsd: (counts[purpose] * CALLS[purpose].usd).toFixed(6),
        refusals: 0,
        cutOff: 0,
        errors: [],
      }));
  }

  async receipts(runId: string, now: Date): Promise<ReceiptsData | null> {
    const ages = Array.from({ length: RUNS }, (_, each) => each);
    const age = ages.find((each) => this.run(each).runId === runId);
    if (age === undefined) {
      return null;
    }
    const companies = this.companiesOf(age);
    const sum = (key: "boardsChecked" | "boardsFailed" | "boardsNotCovered") =>
      companies.reduce((total, company) => total + company[key], 0);
    const seen = POSTINGS.filter((each) => each.age >= age && (each.closed ?? -1) < age);
    const decided = POSTINGS.filter((each) => each.age === age);
    const written = new Map<string, { outcome: string; decidedBy: string | null; count: number }>();
    for (const posting of decided) {
      const { outcome, decidedBy } = this.decisionOf(posting);
      const key = `${outcome} ${decidedBy}`;
      written.set(key, { outcome, decidedBy, count: (written.get(key)?.count ?? 0) + 1 });
    }
    const waiting = decided.filter((each) => each.outcome === "not_decided").length;
    const since = new Date(now.getTime() - WINDOW * DAY_MS);
    const month = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), 1));
    const from = (start: Date) => this.spending(ages.filter((each) => this.run(each).startedAt >= start));
    const cost = (items: PurposeSpending[]) =>
      items.reduce((total, item) => total + Number(item.costUsd), 0).toFixed(6);
    const window = from(since);
    return {
      totals: {
        run: this.run(age),
        boardsListed: companies.length,
        boardsRecorded: companies.length,
        boardsChecked: sum("boardsChecked"),
        boardsNotModified: 9,
        boardsRecent: 0,
        boardsFailed: sum("boardsFailed"),
        boardsSkipped: 0,
        boardsNotCovered: sum("boardsNotCovered"),
        postingsSeen: seen.length,
        postingsNew: decided.length,
        postingsBacklog: 0,
        postingsChanged: 0,
        postingsClosed: POSTINGS.filter((each) => each.closed === age).length,
        postingsReopened: 0,
        requestsSent: sum("boardsChecked") + 3 * sum("boardsFailed"),
      },
      revealed: null,
      companyStates: (["covered", "partial", "not_read", "not_covered"] as const).map((coverage) => ({
        coverage,
        count: companies.filter((company) => company.coverage === coverage).length,
      })),
      problems: this.problemsOf(age),
      warnings: [],
      decisionsWritten: [...written.values()],
      notDecided: waiting > 0 ? [{ cause: "no_description", count: waiting }] : [],
      spending: this.spending([age]),
      window: {
        allUsd: cost(window),
        matchingUsd: cost(window.filter((item) => item.purpose === "matching")),
        calls: window.reduce((total, item) => total + item.calls, 0),
        since,
      },
      monthToDate: { allUsd: cost(from(month)), since: month },
      matcherVersions: [
        {
          matcherVersion: MATCHER,
          model: MODEL,
          effort: "low",
          profileFingerprint: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
          firstUsedAt: this.at(RUNS - 1, 6),
        },
      ],
      // Capture and recapture, worked out as the daily run does (SPEC.md, 6.2).
      missRate: {
        computedAt: this.at(age, 10),
        listError: null,
        counts: {
          entriesListed: 64,
          entriesInReach: 36,
          entriesOutside: 27,
          outsideInScope: 15,
          entriesUnlinked: 1,
          entriesMalformed: 0,
          windowStart: this.at(age + 30),
          foundByFeeds: 26,
          foundByList: 34,
          foundByBoth: 17,
          notOnBoard: 2,
          missed: 17,
          missedBoards: 14,
        },
        status: "estimated",
        figures: {
          total: 51.5,
          totalLow: 43,
          totalHigh: 63,
          missedByFeeds: 1 - 26 / 51.5,
          missedByFeedsLow: 1 - 26 / 43,
          missedByFeedsHigh: 1 - 26 / 63,
          missedByBoth: 8.5 / 51.5,
        },
      },
    };
  }

  private decisionOf(posting: DemoPosting): PostingDecision {
    const byModel = posting.rule === null && posting.outcome !== "not_decided";
    const call = CALLS.matching;
    return {
      decisionId: this.decisionId(posting),
      runId: this.run(posting.age).runId,
      decidedAt: this.at(posting.age, 6),
      matcherVersion: MATCHER,
      outcome: posting.outcome,
      decidedBy: byModel ? "model" : posting.rule !== null ? "rule" : null,
      ruleName: posting.rule,
      reasonCategory: posting.category,
      reason: posting.reason,
      notDecidedCause: posting.outcome === "not_decided" ? "no_description" : null,
      tags: posting.outcome === "match" ? tagsOf(posting) : [],
      call: byModel
        ? {
            model: MODEL,
            inputTokens: call.input,
            outputTokens: call.output,
            cacheWriteTokens: 0,
            cacheReadTokens: call.cacheRead,
            costUsd: call.usd.toFixed(6),
            reservedUsd: "0.030000",
            stopReason: "end_turn",
            errorKind: null,
          }
        : null,
    };
  }

  async posting(postingId: string): Promise<PostingData | null> {
    const posting = POSTINGS.find((each) => each.postingId === postingId);
    if (posting === undefined) {
      return null;
    }
    const { company, title, location, age, closed } = posting;
    const first = this.run(age);
    const last = this.run(closed === null ? 0 : closed + 1);
    const closing = closed === null ? null : this.run(closed);
    const { appliedOn } = this.stateOf(posting.moves);
    return {
      posting: {
        postingId,
        boardId: String(COMPANIES.findIndex((each) => each.name === company.name) + 1),
        ats: company.ats,
        token: token(company.name),
        company: company.name,
        boardListed: true,
        boardRevealed: false,
        externalId: String(posting.number),
        groupKey: null,
        title,
        url: LINK,
        applyUrl: null,
        location,
        locations: [location],
        country: location.endsWith("Canada") ? "CA" : "US",
        workplaceType: location.startsWith("Remote") ? "remote" : "on-site",
        employmentType: /Intern|Co-op/.test(title) ? "Internship" : "Full time",
        department: null,
        team: null,
        compensation: posting.pay === null ? null : `$${posting.pay} per hour`,
        descriptionText:
          posting.outcome === "not_decided"
            ? ""
            : `${company.name} is an invented company, and this posting is part of a demo.\n\n` +
              `Role: ${title}, ${location}.\n\n` +
              (posting.scores?.why ?? "On the real site, the full text of the posting is here."),
        isListed: true,
        vendorDate: this.at(age, -120),
        contentHash: `d3m0${String(posting.number).padStart(60, "0")}`,
        status: closed === null ? "open" : "closed",
        firstSeenAt: first.startedAt,
        lastSeenAt: last.startedAt,
        closedAt: closing?.startedAt ?? null,
        firstSeenRunId: first.runId,
        lastSeenRunId: last.runId,
        textClearedAt: null,
      },
      decisions: [this.decisionOf(posting)],
      events: [
        { eventId: "1", runId: first.runId, eventType: "first_seen", occurredAt: first.startedAt, backlog: false },
        ...(closing === null
          ? []
          : [{ eventId: "2", runId: closing.runId, eventType: "closed", occurredAt: closing.startedAt, backlog: false }]),
      ],
      ownerStatuses: posting.moves
        .map((move, index) => ({
          ownerStatusId: String(index + 1),
          status: move.stage,
          appliedOn: move.stage === "applied" ? utcDay(this.at(move.age)) : null,
          reason: null,
          recordedAt: this.at(move.age, -300),
        }))
        .reverse(),
      appliedOn,
      rating: this.ratingOf(posting),
      note: null,
    };
  }

  // actions.ts refuses a visitor before it asks for a source; these are the second lock.
  planJobs = refused;
  importJobs = refused;
  addJob = refused;
  setStage = refused;
  setNote = refused;
  undoStage = refused;
}

/** As on_apply_next in public-list.ts. */
function onApplyNext(job: ListedJob): boolean {
  return job.rough?.fits ?? LIKELY_KINDS.includes(job.kind);
}
