// One posting with its history.
import "server-only";

import type { Stage } from "../rules/stages";
import { stateIn } from "./applications";
import { strings, type Query } from "./db";
import { readNotes } from "./notes";
import { readRating, type Rating } from "./ratings";

export interface PostingRecord {
  postingId: string;
  boardId: string;
  ats: string;
  token: string;
  company: string;
  boardListed: boolean;
  /** Only the public list named the board; the owner's list does not. */
  boardRevealed: boolean;
  externalId: string;
  groupKey: string | null;
  title: string;
  url: string | null;
  applyUrl: string | null;
  location: string | null;
  locations: unknown;
  country: string | null;
  workplaceType: string | null;
  employmentType: string | null;
  department: string | null;
  team: string | null;
  compensation: string | null;
  descriptionText: string;
  isListed: boolean;
  vendorDate: Date | null;
  contentHash: string;
  status: string;
  firstSeenAt: Date;
  lastSeenAt: Date;
  closedAt: Date | null;
  firstSeenRunId: string;
  lastSeenRunId: string;
  textClearedAt: Date | null;
}

export interface PostingDecision {
  decisionId: string;
  runId: string;
  decidedAt: Date;
  matcherVersion: string;
  outcome: string;
  decidedBy: string | null;
  ruleName: string | null;
  reasonCategory: string | null;
  reason: string | null;
  notDecidedCause: string | null;
  tags: string[];
  call: {
    model: string;
    inputTokens: number;
    outputTokens: number;
    cacheWriteTokens: number;
    cacheReadTokens: number;
    costUsd: string | null;
    reservedUsd: string;
    stopReason: string | null;
    errorKind: string | null;
  } | null;
}

export interface PostingEvent {
  eventId: string;
  runId: string;
  eventType: string;
  occurredAt: Date;
  backlog: boolean;
}

export interface OwnerStatusRow {
  ownerStatusId: string;
  status: Stage;
  appliedOn: string | null;
  reason: string | null;
  recordedAt: Date;
}

export interface PostingData {
  posting: PostingRecord;
  decisions: PostingDecision[];
  events: PostingEvent[];
  /** Newest first. */
  ownerStatuses: OwnerStatusRow[];
  /** As TrackedPosting.appliedOn. */
  appliedOn: string | null;
  rating: Rating | null;
  /** As TrackedPosting.note. */
  note: string | null;
}

const POSTING = `
select
    p.posting_id as "postingId", p.board_id::text as "boardId", b.ats, b.token,
    b.company_name as company, b.listed as "boardListed",
    b.origin = 'public_list' as "boardRevealed", p.external_id as "externalId",
    p.group_key as "groupKey", p.title, p.url, p.apply_url as "applyUrl", p.location,
    p.locations, p.country, p.workplace_type as "workplaceType",
    p.employment_type as "employmentType", p.department, p.team, p.compensation,
    p.description_text as "descriptionText", p.is_listed as "isListed",
    p.vendor_date as "vendorDate", p.content_hash as "contentHash", p.status,
    p.first_seen_at as "firstSeenAt", p.last_seen_at as "lastSeenAt", p.closed_at as "closedAt",
    p.first_seen_run_id::text as "firstSeenRunId", p.last_seen_run_id::text as "lastSeenRunId",
    p.text_cleared_at as "textClearedAt"
from job_ledger.postings p
join job_ledger.boards b on b.board_id = p.board_id
where p.posting_id = $1`;

const POSTING_DECISIONS = `
select
    d.decision_id::text as "decisionId", d.run_id::text as "runId", d.decided_at as "decidedAt",
    d.matcher_version as "matcherVersion", d.outcome, d.decided_by as "decidedBy",
    d.rule_name as "ruleName", d.reason_category as "reasonCategory", d.reason,
    d.not_decided_cause as "notDecidedCause", d.tags,
    a.api_call_id is not null as "hasCall", a.model, a.input_tokens as "inputTokens",
    a.output_tokens as "outputTokens", a.cache_write_tokens as "cacheWriteTokens",
    a.cache_read_tokens as "cacheReadTokens", a.cost_usd::text as "costUsd",
    a.reserved_usd::text as "reservedUsd", a.stop_reason as "stopReason",
    a.error_kind as "errorKind"
from job_ledger.decisions d
left join job_ledger.api_calls a on a.api_call_id = d.api_call_id
where d.posting_id = $1
order by d.decision_id desc`;

const POSTING_EVENTS = `
select
    e.event_id::text as "eventId", e.run_id::text as "runId", e.event_type as "eventType",
    e.occurred_at as "occurredAt", coalesce(e.detail -> 'backlog' = 'true'::jsonb, false) as backlog
from job_ledger.posting_events e
where e.posting_id = $1
order by e.event_id`;

const OWNER_STATUSES = `
select
    s.owner_status_id::text as "ownerStatusId", s.status, s.applied_on::text as "appliedOn",
    s.reason, s.recorded_at as "recordedAt"
from job_ledger.owner_status s
where s.posting_id = $1
order by s.owner_status_id desc`;

function decisionOf(row: Record<string, unknown>): PostingDecision {
  return {
    decisionId: String(row.decisionId),
    runId: String(row.runId),
    decidedAt: row.decidedAt as Date,
    matcherVersion: String(row.matcherVersion),
    outcome: String(row.outcome),
    decidedBy: (row.decidedBy as string | null) ?? null,
    ruleName: (row.ruleName as string | null) ?? null,
    reasonCategory: (row.reasonCategory as string | null) ?? null,
    reason: (row.reason as string | null) ?? null,
    notDecidedCause: (row.notDecidedCause as string | null) ?? null,
    tags: strings(row.tags),
    call: row.hasCall
      ? {
          model: String(row.model),
          inputTokens: Number(row.inputTokens),
          outputTokens: Number(row.outputTokens),
          cacheWriteTokens: Number(row.cacheWriteTokens),
          cacheReadTokens: Number(row.cacheReadTokens),
          costUsd: (row.costUsd as string | null) ?? null,
          reservedUsd: String(row.reservedUsd),
          stopReason: (row.stopReason as string | null) ?? null,
          errorKind: (row.errorKind as string | null) ?? null,
        }
      : null,
  };
}

/** Null when no posting has the ID. */
export async function readPosting(query: Query, postingId: string): Promise<PostingData | null> {
  const [posting] = await query<PostingRecord>(POSTING, [postingId]);
  if (posting === undefined) {
    return null;
  }
  const decisions = await query<Record<string, unknown>>(POSTING_DECISIONS, [postingId]);
  const events = await query<PostingEvent>(POSTING_EVENTS, [postingId]);
  const ownerStatuses = await query<OwnerStatusRow>(OWNER_STATUSES, [postingId]);
  const state = await stateIn(query, { kind: "posting", id: postingId });
  return {
    posting,
    decisions: decisions.map(decisionOf),
    events,
    ownerStatuses,
    appliedOn: state?.appliedOn ?? null,
    rating: await readRating(query, postingId),
    note: (await readNotes(query)).get(postingId) ?? null,
  };
}
