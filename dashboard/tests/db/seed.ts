// Invented rows for the data layer's tests: companies named "Example ...",
// hosts under example.com, and fixed times around NOW. Nothing here comes
// from a real job board.
import type { Client } from "pg";

export const NOW = new Date("2027-01-15T20:00:00Z");

type Row = Record<string, unknown>;

async function insert(admin: Client, table: string, row: Row, key: string): Promise<string> {
  const columns = Object.keys(row);
  const values = columns.map((column) => {
    const value = row[column];
    return Array.isArray(value) || (typeof value === "object" && value !== null && !(value instanceof Date))
      ? JSON.stringify(value)
      : value;
  });
  const result = await admin.query<Record<string, string>>(
    `insert into job_ledger.${table} (${columns.join(", ")})
     values (${columns.map((_, index) => `$${index + 1}`).join(", ")})
     returning ${key}::text as key`,
    values,
  );
  return result.rows[0]?.key as string;
}

export interface Seeded {
  runs: { old: string; yesterday: string; today: string; failed: string };
  calls: { first: string };
  ids: Record<string, string>;
}

const ALPHA = "greenhouse:examplealpha:";
export const P = {
  robotics: `${ALPHA}1001`,
  controls: `${ALPHA}1002`,
  firmware: `${ALPHA}1003`,
  dismissed: `${ALPHA}1004`,
  vision: `${ALPHA}1005`,
  testEngineer: `${ALPHA}1006`,
  hardware: `${ALPHA}1007`,
  testXEngineer: `${ALPHA}1008`,
  closed: `${ALPHA}1009`,
  changed: `${ALPHA}1010`,
  cleared: `${ALPHA}1011`,
  closedWaiting: `${ALPHA}1012`,
  unlistedBoard: "greenhouse:examplezeta:1201",
  epsilon: "greenhouse:exampleepsilon:1301",
} as const;

export const FILLERS = 55;

export async function seed(admin: Client): Promise<Seeded> {
  const company: Record<string, string> = {};
  for (const name of ["Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta", "Kappa", "Lambda"]) {
    company[name] = await insert(admin, "companies", { name: `Example ${name}` }, "company_id");
  }
  const board = async (
    name: string,
    ats: string,
    token: string,
    extra: Row = {},
  ): Promise<string> =>
    insert(
      admin,
      "boards",
      {
        ats,
        region: "global",
        token,
        token_key: token,
        api_host: "boards-api.example.com",
        company_name: `Example ${name}`,
        company_id: company[name],
        ...extra,
      },
      "board_id",
    );
  // Boards only the public list named.
  const revealed = { origin: "public_list", revealed_at: "2027-01-14T13:40:00Z" };
  const b = {
    alpha: await board("Alpha", "greenhouse", "examplealpha"),
    beta: await board("Beta", "lever", "examplebeta"),
    gamma: await board("Gamma", "ashby", "examplegamma"),
    delta: await board("Delta", "workday", "exampledelta"),
    eps1: await board("Epsilon", "greenhouse", "exampleepsilon"),
    eps2: await board("Epsilon", "lever", "exampleepsilon"),
    zeta: await board("Zeta", "greenhouse", "examplezeta", {
      listed: false,
      unlisted_at: "2027-01-14T00:00:00Z",
    }),
    kappa: await board("Kappa", "greenhouse", "examplekappa", revealed),
    lambda: await board("Lambda", "ashby", "examplelambda", revealed),
  };

  const run = (started: string, finished: string | null, status: string, listed: number, extra: Row = {}) =>
    insert(
      admin,
      "runs",
      {
        started_at: started,
        finished_at: finished,
        status,
        triggered_by: "schedule",
        code_version: "test",
        boards_listed: listed,
        ...extra,
      },
      "run_id",
    );
  const runs = {
    old: await run("2026-12-15T13:17:00Z", "2026-12-15T13:40:00Z", "complete", 1),
    yesterday: await run("2027-01-14T13:20:00Z", "2027-01-14T13:45:00Z", "complete", 6),
    today: await run("2027-01-15T13:21:00Z", "2027-01-15T13:50:00Z", "complete_with_errors", 6, {
      requests_sent: 7,
      boards_revealed: 2,
    }),
    failed: await run("2027-01-15T19:00:00Z", "2027-01-15T19:01:00Z", "failed", 6),
  };

  const fetch = (runId: string, boardId: string, name: string, row: Row) =>
    admin.query(
      `insert into job_ledger.board_fetches
         (run_id, board_id, company_id, fetched_at, outcome, error_kind, error_detail, http_status,
          not_modified, requests_sent, postings_seen, postings_new, postings_backlog,
          postings_changed, postings_closed, postings_reopened, warnings, revealed,
          postings_not_stored)
       values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19)`,
      [
        runId,
        boardId,
        company[name],
        row.at ?? "2027-01-15T13:30:00Z",
        row.outcome,
        row.errorKind ?? null,
        row.errorDetail ?? null,
        row.httpStatus ?? null,
        row.notModified ?? false,
        row.requests ?? 0,
        row.seen ?? null,
        row.new ?? null,
        row.backlog ?? null,
        row.changed ?? null,
        row.closed ?? null,
        row.reopened ?? null,
        JSON.stringify(row.warnings ?? []),
        row.revealed ?? false,
        row.notStored ?? null,
      ],
    );
  await fetch(runs.old, b.alpha, "Alpha", { outcome: "ok", seen: 1, at: "2026-12-15T13:30:00Z" });
  for (const [boardId, name, outcome] of [
    [b.alpha, "Alpha", "ok"],
    [b.beta, "Beta", "ok_empty"],
    [b.gamma, "Gamma", "ok_empty"],
    [b.delta, "Delta", "unsupported"],
    [b.eps1, "Epsilon", "ok"],
    [b.eps2, "Epsilon", "ok_empty"],
  ] as const) {
    await fetch(runs.yesterday, boardId, name, {
      outcome,
      seen: outcome === "unsupported" ? null : 1,
      at: "2027-01-14T13:30:00Z",
    });
  }
  await fetch(runs.today, b.alpha, "Alpha", {
    outcome: "ok",
    requests: 1,
    seen: 12,
    new: 3,
    backlog: 1,
    changed: 1,
    closed: 1,
    reopened: 0,
  });
  await fetch(runs.today, b.kappa, "Kappa", {
    outcome: "ok",
    requests: 1,
    seen: 2,
    new: 1,
    backlog: 0,
    changed: 1,
    closed: 0,
    reopened: 0,
    revealed: true,
    notStored: 40,
    warnings: ["a warning on a board nobody listed"],
  });
  await fetch(runs.today, b.lambda, "Lambda", {
    outcome: "not_found",
    errorKind: "not_found",
    errorDetail: "no board has this name",
    httpStatus: 404,
    requests: 1,
    revealed: true,
  });
  await fetch(runs.today, b.beta, "Beta", {
    outcome: "error",
    errorKind: "http_error",
    errorDetail: "HTTP 500 from the board",
    httpStatus: 500,
    requests: 1,
  });
  await fetch(runs.today, b.gamma, "Gamma", { outcome: "skipped", errorKind: "too_soon" });
  await fetch(runs.today, b.delta, "Delta", { outcome: "unsupported" });
  await fetch(runs.today, b.eps1, "Epsilon", {
    outcome: "ok",
    notModified: true,
    requests: 1,
    seen: 2,
    new: 0,
    warnings: ["a posting had no title"],
  });
  await fetch(runs.today, b.eps2, "Epsilon", {
    outcome: "not_found",
    errorKind: "not_found",
    httpStatus: 404,
    requests: 1,
  });

  for (const [version, used] of [
    ["mv-example-0001", "2027-01-14T13:30:00Z"],
    ["mv-example-0002", "2027-01-15T13:30:00Z"],
  ] as const) {
    await admin.query(
      `insert into job_ledger.matcher_versions
         (matcher_version, model, effort, instructions_hash, rules_hash, schema_hash,
          profile_fingerprint, preferences_fingerprint, first_used_at)
       values ($1, 'example-model', 'low', 'ih', 'rh', 'sh', 'pf-example-fingerprint', 'pp', $2)`,
      [version, used],
    );
  }

  const call = (runId: string, row: Row) =>
    insert(
      admin,
      "api_calls",
      {
        run_id: runId,
        purpose: "matching",
        model: "example-model",
        reserved_usd: "0.050000",
        ...row,
      },
      "api_call_id",
    );
  // The spending window's edges: NOW less 31 days is 2026-12-15 20:00 UTC.
  await call(runs.old, { started_at: "2026-12-15T20:00:00Z", finished_at: "2026-12-15T20:00:01Z", cost_usd: "1.000000" });
  await call(runs.old, { purpose: "prep", started_at: "2026-12-15T20:00:01Z", finished_at: "2026-12-15T20:00:02Z", cost_usd: "0.100000" });
  await call(runs.old, { started_at: "2026-12-31T23:59:59Z", finished_at: "2027-01-01T00:00:01Z", cost_usd: "0.200000" });
  const monthCall = await call(runs.yesterday, {
    started_at: "2027-01-01T00:00:00Z",
    finished_at: "2027-01-01T00:00:02Z",
    cost_usd: "0.300000",
    stop_reason: "end_turn",
  });
  const first = await call(runs.today, {
    started_at: "2027-01-15T13:30:00Z",
    finished_at: "2027-01-15T13:30:05Z",
    cost_usd: "0.012000",
    input_tokens: 1000,
    output_tokens: 200,
    cache_write_tokens: 500,
    stop_reason: "end_turn",
  });
  await call(runs.today, {
    started_at: "2027-01-15T13:31:00Z",
    finished_at: "2027-01-15T13:31:05Z",
    cost_usd: "0.008000",
    input_tokens: 900,
    output_tokens: 50,
    cache_read_tokens: 500,
    stop_reason: "refusal",
    refusal_category: "example",
  });
  await call(runs.today, { started_at: "2027-01-15T13:32:00Z" });
  await call(runs.today, {
    started_at: "2027-01-15T13:33:00Z",
    finished_at: "2027-01-15T13:33:01Z",
    cost_usd: "0",
    error_kind: "no_api_credit",
    http_status: 400,
  });
  await call(runs.today, {
    started_at: "2027-01-15T13:34:00Z",
    finished_at: "2027-01-15T13:34:30Z",
    cost_usd: "0.010000",
    input_tokens: 800,
    output_tokens: 4000,
    stop_reason: "max_tokens",
  });
  await call(runs.today, {
    purpose: "quality_check",
    started_at: "2027-01-15T13:35:00Z",
    finished_at: "2027-01-15T13:35:01Z",
    cost_usd: "0.002000",
    input_tokens: 100,
    output_tokens: 10,
    stop_reason: "end_turn",
  });

  const posting = (id: string, boardId: string, row: Row) => {
    const external = id.split(":").at(-1) as string;
    return insert(
      admin,
      "postings",
      {
        posting_id: id,
        board_id: boardId,
        external_id: external,
        url: `https://boards.example.com/${external}`,
        apply_url: `https://boards.example.com/${external}/apply`,
        location: "Example City",
        locations: ["Example City", "Remote"],
        country: "Exampleland",
        description_text: `Invented description of posting ${external}.`,
        content_hash: `content-${external}`,
        meta_hash: `meta-${external}`,
        status: "open",
        first_seen_at: "2027-01-14T13:30:00Z",
        last_seen_at: "2027-01-15T13:30:00Z",
        first_seen_run_id: runs.yesterday,
        last_seen_run_id: runs.today,
        ...row,
      },
      "posting_id",
    );
  };

  // Postings decided by a rule, to fill more than one page of decisions.
  for (let index = 1; index <= FILLERS; index += 1) {
    const id = `${ALPHA}${2000 + index}`;
    await posting(id, b.alpha, { title: `Filler role ${index}` });
    await decide(admin, id, runs.yesterday, {
      outcome: "no_match",
      decided_by: "rule",
      rule_name: "not_a_student_role",
      reason_category: "role_type",
      reason: "Not a student role",
    });
  }

  const match = { outcome: "match", decided_by: "model", reason_category: "fits", api_call_id: monthCall };
  await posting(P.robotics, b.alpha, { title: "Robotics Intern", first_seen_at: "2027-01-10T13:30:00Z", first_seen_run_id: runs.old });
  await decide(admin, P.robotics, runs.yesterday, { ...match, reason: "Fits the robotics work", tags: ["preferred_location"] });
  await posting(P.controls, b.alpha, { title: "Controls Intern, 50% travel", first_seen_at: "2027-01-14T13:30:00Z" });
  await decide(admin, P.controls, runs.yesterday, { ...match, reason: "Fits the controls work" });
  await posting(P.firmware, b.alpha, { title: "Firmware Intern", first_seen_at: "2027-01-12T13:30:00Z", vendor_date: "2026-09-14T00:00:00Z", is_listed: false, apply_url: null });
  await decide(admin, P.firmware, runs.yesterday, { ...match, reason: "Fits the firmware work", tags: ["term_not_stated"] });
  await posting(P.dismissed, b.alpha, { title: "Data Intern", first_seen_at: "2027-01-13T10:00:00Z" });
  await decide(admin, P.dismissed, runs.yesterday, { ...match, reason: "Fits the data work" });
  await posting(P.vision, b.alpha, { title: "Vision Intern", first_seen_at: "2027-01-13T13:30:00Z" });
  await decide(admin, P.vision, runs.yesterday, { ...match, reason: "Fits the vision work" });
  await posting(P.testXEngineer, b.alpha, { title: "TestXEngineer Intern" });
  await decide(admin, P.testXEngineer, runs.yesterday, {
    outcome: "no_match",
    decided_by: "rule",
    rule_name: "outside_country",
    reason_category: "location",
    reason: "Outside the country",
  });
  await posting(P.closed, b.alpha, { title: "Closed Intern", status: "closed", closed_at: "2027-01-15T13:40:00Z" });
  await decide(admin, P.closed, runs.yesterday, { ...match, reason: "Fits, but closed" });
  // Closed while it waited for a decision: not on Today, and left out by
  // Decisions' "open postings only".
  await posting(P.closedWaiting, b.alpha, { title: "Waiting Intern", status: "closed", closed_at: "2027-01-15T13:40:00Z" });
  await decide(admin, P.closedWaiting, runs.yesterday, { outcome: "not_decided", not_decided_cause: "cap_reached" });
  await posting(P.unlistedBoard, b.zeta, { title: "Zeta Intern" });
  await decide(admin, P.unlistedBoard, runs.yesterday, { ...match, reason: "Fits, on a board no longer listed" });
  await posting(P.epsilon, b.eps1, { title: "Epsilon Intern", first_seen_at: "2027-01-14T13:40:00Z" });
  await decide(admin, P.epsilon, runs.yesterday, { outcome: "not_decided", not_decided_cause: "no_description", matcher_version: "mv-example-0001" });
  await posting(P.changed, b.alpha, { title: "Changed Intern" });
  await decide(admin, P.changed, runs.yesterday, { ...match, reason: "Fits at first" });
  await decide(admin, P.changed, runs.today, {
    outcome: "no_match",
    decided_by: "model",
    reason_category: "level",
    reason: "Needs a graduate degree",
    api_call_id: first,
    matcher_version: "mv-example-0002",
    decided_at: "2027-01-15T13:30:05Z",
  });
  await posting(P.testEngineer, b.alpha, { title: "Test_Engineer Co-op", first_seen_at: "2027-01-15T13:30:00Z", first_seen_run_id: runs.today });
  await decide(admin, P.testEngineer, runs.today, {
    outcome: "not_decided",
    not_decided_cause: "monthly_budget_reached",
    matcher_version: "mv-example-0002",
    decided_at: "2027-01-15T13:36:00Z",
  });
  await posting(P.hardware, b.alpha, { title: "Hardware Intern", first_seen_at: "2027-01-15T13:30:00Z", first_seen_run_id: runs.today });
  await posting(P.cleared, b.alpha, {
    title: "Cleared Intern",
    status: "closed",
    closed_at: "2026-10-01T13:30:00Z",
    description_text: "",
    text_cleared_at: "2027-01-05T03:00:00Z",
  });

  for (const [id, runId, type, at, detail] of [
    [P.robotics, runs.old, "first_seen", "2027-01-10T13:30:00Z", { backlog: true }],
    [P.changed, runs.yesterday, "first_seen", "2027-01-14T13:30:00Z", {}],
    [P.changed, runs.today, "changed", "2027-01-15T13:30:00Z", {}],
  ] as const) {
    await insert(
      admin,
      "posting_events",
      { posting_id: id, run_id: runId, event_type: type, occurred_at: at, detail },
      "event_id",
    );
  }

  for (const [id, status, row] of [
    [P.robotics, "applied", { applied_on: "2027-01-14", recorded_at: "2027-01-14T18:00:00Z" }],
    [P.robotics, "cleared", { recorded_at: "2027-01-15T09:00:00Z" }],
    [P.dismissed, "dismissed", { reason: "Not for me", recorded_at: "2027-01-15T09:05:00Z" }],
    [P.vision, "shortlisted", { recorded_at: "2027-01-15T09:10:00Z" }],
  ] as const) {
    await insert(admin, "owner_status", { posting_id: id, status, ...row }, "owner_status_id");
  }

  // Two ratings of one posting, one from before its posting changed, and one
  // answer that could not be used.
  const usable = (experience: number, chance: number) => ({
    experience,
    experience_reason: `Experience reason ${experience}`,
    chance,
    chance_reason: `Chance reason ${chance}`,
  });
  for (const [id, contentHash, row] of [
    [P.robotics, "content-1001", usable(1, 1)],
    [P.robotics, "content-1001", usable(5, 2)],
    [P.vision, "content-before", usable(3, 4)],
    [P.controls, "content-1002", { not_rated_cause: "output_invalid" }],
  ] as const) {
    await insert(
      admin,
      "ratings",
      {
        posting_id: id,
        run_id: runs.today,
        rated_at: "2027-01-15T13:40:00Z",
        content_hash: contentHash,
        rater_version: "r1:example",
        model: "example-model",
        api_call_id: first,
        ...row,
      },
      "rating_id",
    );
  }

  // The worked example of section 6.2, a run with too little overlap, and one
  // whose list could not be read.
  const counts = {
    entries_listed: 60,
    entries_in_reach: 40,
    entries_outside: 18,
    outside_in_scope: 11,
    entries_unlinked: 2,
    entries_malformed: 1,
    window_start: "2026-12-18T13:35:00Z",
    not_on_board: 3,
    missed: 5,
    missed_boards: 4,
    preferences_fingerprint: "example",
    rules_hash: "example",
  };
  for (const [runId, row] of [
    [
      runs.today,
      {
        ...counts,
        computed_at: "2027-01-15T13:35:00Z",
        n1: 40,
        n2: 25,
        m: 20,
        status: "estimated",
        total: 49.76,
        total_low: 46.02,
        total_high: 65.31,
        missed_by_feeds: 0.196,
        missed_by_feeds_low: 0.131,
        missed_by_feeds_high: 0.388,
        missed_by_both: 0.096,
      },
    ],
    [
      runs.yesterday,
      { ...counts, computed_at: "2027-01-14T13:35:00Z", n1: 40, n2: 9, m: 4, status: "not_enough_data" },
    ],
    [runs.failed, { computed_at: "2027-01-15T15:00:00Z", list_error: "timeout: no answer in time" }],
  ] as const) {
    await insert(admin, "miss_rate_snapshots", { run_id: runId, ...row }, "run_id");
  }

  return { runs, calls: { first }, ids: { ...b } };
}

async function decide(admin: Client, postingId: string, runId: string, row: Row): Promise<string> {
  return insert(
    admin,
    "decisions",
    {
      posting_id: postingId,
      run_id: runId,
      decided_at: "2027-01-14T13:35:00Z",
      content_hash: "content",
      seen_event_id: 1,
      matcher_version: "mv-example-0001",
      ...row,
    },
    "decision_id",
  );
}
