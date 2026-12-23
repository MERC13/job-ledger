// The dashboard's reads from PostgreSQL. Every query is a text and its
// values, run in one read-only transaction per call, as job_ledger_dashboard;
// setStage, undoStage, importJobs and addJob alone write, each in a transaction of its own.
import "server-only";

import { addDays, dayStart, DAY_MS, utcDay } from "../rules/schedule";
import { likePattern } from "../rules/params";
import {
  jobFromEntry,
  MAIN_KINDS,
  PAGE_SIZE as LISTED_PAGE_SIZE,
  TRACKER_LINK,
  type Kind,
  type ListedQuery,
  type ListEntry,
} from "../rules/listed";
import {
  companyKeys,
  givesWay,
  planImport,
  sameJob,
  type AddedJob,
  type Candidate,
  type OutsideJob,
  type PlannedJob,
  type StoredJob,
} from "../rules/outside";
import { NEW_DAYS } from "../rules/priority";
import {
  hasApplyDay,
  listEntryId,
  outsideJobId,
  stateOf,
  TO_APPLY,
  type Stage,
  type StageChange,
  type StageState,
} from "../rules/stages";
import { withSnapshot, withWrite, type Query } from "./db";
import type { ConnectionSettings } from "./settings";
import type { DashboardSource } from "./source";
import type {
  AddJobOutcome,
  BoardProblem,
  BoardWarning,
  CompaniesData,
  CompanyCoverage,
  Coverage,
  DayRun,
  DecisionPage,
  DecisionQuery,
  DecisionRow,
  Freshness,
  ListedJob,
  ListedPage,
  ListedPosting,
  MatcherVersion,
  MissRate,
  OpenMatch,
  OwnerStatusRow,
  PostingData,
  PostingDecision,
  PostingEvent,
  PostingRecord,
  PurposeSpending,
  Rating,
  ReceiptsData,
  Run,
  RevealedTotals,
  RunTotals,
  SetStageOutcome,
  TodayData,
  TrackedPosting,
  UndecidedCount,
} from "./types";

export const PAGE_SIZE = 50;
/** The spending window of A48, as in budget.WINDOW. */
export const WINDOW_DAYS = 31;

const OK = `('complete', 'complete_with_errors')`;

const RUN = `
    r.run_id::text as "runId", r.started_at as "startedAt", r.finished_at as "finishedAt",
    r.status, r.triggered_by as "triggeredBy"`;

const LAST_COMPLETE = `
select ${RUN}
from job_ledger.runs r
where r.status in ${OK} and r.finished_at is not null
order by r.finished_at desc, r.run_id desc
limit 1`;

const COMPLETE_BETWEEN = `
select ${RUN}
from job_ledger.runs r
where r.status in ${OK} and r.finished_at >= $1 and r.finished_at < $2
order by r.finished_at desc, r.run_id desc
limit 1`;

const LATEST_RUN = `
select ${RUN}
from job_ledger.runs r
order by r.started_at desc, r.run_id desc
limit 1`;

const RECENT_RUNS = `
select ${RUN}
from job_ledger.runs r
order by r.started_at desc, r.run_id desc
limit $1`;

// Failed and skipped boards of a run, named by the company they belonged to then.
// Only the owner's list: revealed boards are counted apart (REVEALED).
const PROBLEMS = `
select
    f.board_id::text as "boardId", c.name as company, b.ats, b.token, f.outcome,
    f.error_kind as "errorKind", f.error_detail as "errorDetail", f.http_status as "httpStatus"
from job_ledger.board_fetches f
join job_ledger.boards b on b.board_id = f.board_id
join job_ledger.companies c on c.company_id = f.company_id
where f.run_id = $1 and not f.revealed and f.outcome in ('not_found', 'error', 'skipped')
order by c.name, b.ats, b.token, f.board_id`;

const COVERAGE_COLUMNS = `
    company_id::text as "companyId", company_name as name, coverage,
    boards_listed::int as "boardsListed", boards_checked::int as "boardsChecked",
    boards_recent::int as "boardsRecent", boards_failed::int as "boardsFailed",
    boards_skipped::int as "boardsSkipped", boards_not_covered::int as "boardsNotCovered"`;

// Not read first, then partly covered, not covered and covered (A85).
const COVERAGE_ORDER = `
    case coverage when 'not_read' then 0 when 'partial' then 1 when 'not_covered' then 2 else 3 end,
    company_name, company_id`;

const COMPANIES_NOT_COVERED = `
select ${COVERAGE_COLUMNS}
from job_ledger.company_coverage
where run_id = $1 and coverage <> 'covered'
order by ${COVERAGE_ORDER}`;

const COMPANIES_OF_RUN = `
select ${COVERAGE_COLUMNS}
from job_ledger.company_coverage
where run_id = $1
order by ${COVERAGE_ORDER}`;

// Open postings without a current match or no-match, by cause; a posting
// with no decision at all has a null cause (A78).
const UNDECIDED = `
select d.not_decided_cause as cause, count(*)::int as count
from job_ledger.open_postings p
left join job_ledger.current_decisions d on d.posting_id = p.posting_id
where d.posting_id is null or d.outcome = 'not_decided'
group by d.not_decided_cause
order by count(*) desc, d.not_decided_cause nulls first`;

const LISTED = `
    l.posting_id as "postingId", l.company_name as company, l.title, l.location, l.url,
    l.apply_url as "applyUrl", l.preferred_location as "preferredLocation",
    l.term_not_stated as "termNotStated", l.not_publicly_listed as "notPubliclyListed",
    l.reason, l.first_seen_at as "firstSeenAt",
    least(p.vendor_date, p.first_seen_at) as "postedAt",
    l.decided_at as "decidedAt", coalesce(s.status, 'cleared') as stage`;

const RATING = `
    r.experience, r.experience_reason as "experienceReason", r.chance,
    r.chance_reason as "chanceReason", r.rated_at as "ratedAt",
    r.content_hash = p.content_hash as "ratingIsCurrent"`;

// The stage of a job tracked from the public list, or imported from Simplify
// under the same ID, next to the posting it turned out to be once its board was
// read (A136). Such a job keeps its stages in outside_status.
const LIST_STAGES = `
    select distinct on (e.posting_id) e.posting_id, o.status
    from job_ledger.second_source_entries e
    join job_ledger.outside_jobs k
        on k.source = 'simplify' and k.source_key = '${TRACKER_LINK}' || e.entry_id
    join job_ledger.current_outside_status o on o.outside_job_id = k.outside_job_id
    where e.posting_id is not null and k.posting_id is null and o.status <> 'cleared'
    order by e.posting_id, o.outside_status_id desc`;

// The open matches still to apply to, whatever their age. The page orders
// them (rules/priority.ts); this order is only a fixed one.
const MATCHES = `
select ${LISTED}, ${RATING}
from job_ledger.daily_list l
join job_ledger.postings p on p.posting_id = l.posting_id
left join job_ledger.current_owner_status s on s.posting_id = l.posting_id
left join job_ledger.current_ratings r on r.posting_id = l.posting_id
left join (${LIST_STAGES}) t on t.posting_id = l.posting_id
where l.list = 'match' and coalesce(s.status, 'cleared') = any($1::text[])
    and coalesce(t.status, 'cleared') = any($1::text[])
order by "postedAt" desc, l.posting_id`;

const MATCHES_LEFT_OUT = `
select
    (count(*) filter (where x.stage = 'dismissed'))::int as dismissed,
    (count(*) filter (where x.stage <> 'dismissed'))::int as "inProgress"
from (
    select case when s.status <> all($1::text[]) then s.status else t.status end as stage
    from job_ledger.daily_list l
    left join job_ledger.current_owner_status s on s.posting_id = l.posting_id
    left join (${LIST_STAGES}) t on t.posting_id = l.posting_id
    where l.list = 'match'
) x
where x.stage <> all($1::text[])`;

// The day of the latest application since the owner last took the status away.
const DAY_APPLIED = (log: "owner_status" | "outside_status", job: string, id: string) => `(
    select a.applied_on::text
    from job_ledger.${log} a
    where a.${job} = ${id} and a.status = 'applied'
        and a.${log}_id > coalesce((
            select max(c.${log}_id) from job_ledger.${log} c
            where c.${job} = ${id} and c.status = 'cleared'), 0)
    order by a.${log}_id desc
    limit 1)`;
const APPLIED_ON = (posting: string) => DAY_APPLIED("owner_status", "posting_id", posting);
const OUTSIDE_APPLIED_ON = (job: string) => DAY_APPLIED("outside_status", "outside_job_id", job);

// Postings with a stage, and jobs from the owner's own lists that this tool
// does not hold (A130). A job that is also a posting has its stages in
// owner_status, so it is listed once, as the posting.
const TRACKED = `
select
    s.posting_id as "postingId", false as outside, b.company_name as company, p.title,
    p.location, p.url, p.apply_url as "applyUrl",
    exists (
        select 1 from job_ledger.open_postings o where o.posting_id = s.posting_id) as "isOpen",
    s.status as stage, ${APPLIED_ON("s.posting_id")} as "appliedOn",
    (select j.note from job_ledger.outside_jobs j
        where j.posting_id = s.posting_id and j.note is not null
        order by j.outside_job_id desc limit 1) as note,
    s.recorded_at as "updatedAt", s.owner_status_id as change
from job_ledger.current_owner_status s
join job_ledger.postings p on p.posting_id = s.posting_id
join job_ledger.boards b on b.board_id = p.board_id
union all
select
    'outside:' || j.outside_job_id, true, j.company, j.title, j.location, j.url, null,
    true, s.status, ${OUTSIDE_APPLIED_ON("j.outside_job_id")}, j.note, s.recorded_at, s.outside_status_id
from job_ledger.current_outside_status s
join job_ledger.outside_jobs j on j.outside_job_id = s.outside_job_id
where j.posting_id is null`;

// An import stores many jobs at one moment: among those, the latest applied to first.
const APPLICATIONS = `
select
    t."postingId", t.outside, t.company, t.title, t.location, t.url, t."applyUrl", t."isOpen",
    t.stage, t."appliedOn", t.note, t."updatedAt"
from (${TRACKED}) t
where t.stage <> 'cleared'
order by t."updatedAt" desc, t."appliedOn" desc nulls last, t.change desc, t."postingId"`;

const POSTING_STATE = `
select coalesce(s.status, 'cleared') as stage, ${APPLIED_ON("p.posting_id")} as "appliedOn"
from job_ledger.postings p
left join job_ledger.current_owner_status s on s.posting_id = p.posting_id
where p.posting_id = $1`;

// One new row, and none when the stage and the day are already the stored ones.
const SET_STAGE = `
insert into job_ledger.owner_status (posting_id, status, applied_on)
select p.posting_id, $2::text, $3::date
from job_ledger.postings p
left join job_ledger.current_owner_status s on s.posting_id = p.posting_id
where p.posting_id = $1
    and (coalesce(s.status, 'cleared'), s.applied_on) is distinct from ($2::text, $3::date)
returning owner_status_id::text as id`;

const OUTSIDE_STATE = `
select coalesce(s.status, 'cleared') as stage, ${OUTSIDE_APPLIED_ON("j.outside_job_id")} as "appliedOn"
from job_ledger.outside_jobs j
left join job_ledger.current_outside_status s on s.outside_job_id = j.outside_job_id
where j.outside_job_id = $1::bigint and j.posting_id is null`;

const SET_OUTSIDE_STAGE = `
insert into job_ledger.outside_status (outside_job_id, status, applied_on)
select j.outside_job_id, $2::text, $3::date
from job_ledger.outside_jobs j
left join job_ledger.current_outside_status s on s.outside_job_id = j.outside_job_id
where j.outside_job_id = $1::bigint
    and (coalesce(s.status, 'cleared'), s.applied_on) is distinct from ($2::text, $3::date)
returning outside_status_id::text as id`;

// The jobs of earlier imports with these keys, and each one's stage now.
const STORED_JOBS = `
select
    j.source_key as key, j.outside_job_id::text as id, j.posting_id as "postingId",
    coalesce(case when j.posting_id is null then s.status else o.status end, 'cleared') as stage
from job_ledger.outside_jobs j
left join job_ledger.current_outside_status s on s.outside_job_id = j.outside_job_id
left join job_ledger.current_owner_status o on o.posting_id = j.posting_id
where j.source = $2 and j.source_key = any($1::text[])`;

// Open postings of the companies in a list, but for those a job already names.
const CANDIDATES = `
select
    p.posting_id as "postingId", b.company_name as company, p.title,
    coalesce(s.status, 'cleared') as stage
from job_ledger.open_postings p
join job_ledger.boards b on b.board_id = p.board_id
left join job_ledger.current_owner_status s on s.posting_id = p.posting_id
where b.company_name = any($1::text[])
    and not exists (
        select 1 from job_ledger.outside_jobs j where j.posting_id = p.posting_id)
order by p.posting_id`;

const COMPANY_NAMES = `select distinct b.company_name as name from job_ledger.boards b order by 1`;

const ADD_JOBS = `
insert into job_ledger.outside_jobs
    (source, source_key, company, title, location, url, note, posting_id)
select $2, j.key, j.company, j.title, j.location, j.url, j.note, j."postingId"
from jsonb_to_recordset($1::jsonb) as j(
    key text, company text, title text, location text, url text, note text, "postingId" text)
on conflict do nothing
returning source_key as key, outside_job_id::text as id`;

const ADD_OUTSIDE_STAGES = `
insert into job_ledger.outside_status (outside_job_id, status, applied_on)
select j.id::bigint, j.stage, j."appliedOn"::date
from jsonb_to_recordset($1::jsonb) as j(id text, stage text, "appliedOn" text)`;

const ADD_POSTING_STAGES = `
insert into job_ledger.owner_status (posting_id, status, applied_on)
select j.id, j.stage, j."appliedOn"::date
from jsonb_to_recordset($1::jsonb) as j(id text, stage text, "appliedOn" text)`;

// The public list's jobs still to apply to (A135), as its newest read has them.
// A job this tool holds as a posting is left out once it is judged, as Today or
// Decisions has it then, and once its own board has closed it. $1 is the stages
// still to apply to, $2 a search as in DECISION_FILTER.
const LISTED_JOBS = `
from (
    select
        j.*, h.posting_id,
        coalesce(j.posted_at, j.first_listed_at) as posted,
        coalesce(case when h.posting_id is null then o.status else s.status end, 'cleared') as stage
    from job_ledger.listed_jobs j
    left join job_ledger.second_source_entries e on e.entry_id = j.entry_id
    left join job_ledger.outside_jobs k
        on k.source = 'simplify' and k.source_key = '${TRACKER_LINK}' || j.entry_id
    left join job_ledger.current_outside_status o on o.outside_job_id = k.outside_job_id
    left join job_ledger.postings h on h.posting_id = coalesce(e.posting_id, k.posting_id)
    left join job_ledger.current_owner_status s on s.posting_id = h.posting_id
    left join job_ledger.current_decisions d on d.posting_id = h.posting_id
    where j.last_run_id = (select max(newest.last_run_id) from job_ledger.listed_jobs newest)
        and coalesce(o.status, 'cleared') = any($1::text[])
        and coalesce(s.status, 'cleared') = any($1::text[])
        and (h.posting_id is null
            or (h.status = 'open' and coalesce(d.outcome, 'not_decided') = 'not_decided'))
        and ($2::text is null
            or j.title ilike $2 escape '\\'
            or j.company_name ilike $2 escape '\\'
            or j.locations::text ilike $2 escape '\\')
) j`;

const LISTED_COUNTS = `
select j.kind, count(*)::int as count ${LISTED_JOBS}
where not $3::boolean or j.preferred_location
group by j.kind`;

const LISTED_PAGE = `
select
    coalesce(j.posting_id, 'listed:' || j.entry_id) as "postingId",
    j.posting_id is not null as held, j.company_name as company, j.title, j.locations, j.url,
    j.kind, j.preferred_location as "preferredLocation", j.posted as "postedAt", j.stage
${LISTED_JOBS}
where (not $3::boolean or j.preferred_location) and j.kind = any($4::text[])
order by j.posted desc, j.entry_id
limit ${LISTED_PAGE_SIZE} offset $5`;

const LISTED_SINCE = `
select count(*)::int as count ${LISTED_JOBS}
where j.kind = any($3::text[]) and j.posted >= $4`;

const LIST_READ_AT = `select max(last_listed_at) as at from job_ledger.listed_jobs`;

const LIST_ENTRY = `
select
    j.entry_id as "entryId", j.company_name as company, j.title, j.locations, j.url,
    k.outside_job_id::text as id, k.posting_id as "postingId"
from job_ledger.listed_jobs j
left join job_ledger.outside_jobs k
    on k.source = 'simplify' and k.source_key = '${TRACKER_LINK}' || j.entry_id
where j.entry_id = $1`;

const NOT_JUDGED_COUNTS = `
select l.not_decided_cause as cause, count(*)::int as count
from job_ledger.daily_list l
where l.list = 'passed the rules, not judged'
group by l.not_decided_cause
order by count(*) desc, l.not_decided_cause`;

// The filters of the Decisions page (A83). $1 is an ILIKE pattern whose own
// characters are escaped with \ (params.likePattern). $9, "open postings
// only", keeps the postings daily_list reads: open, on a listed board.
const DECISION_FILTER = `
from job_ledger.decisions d
join job_ledger.postings p on p.posting_id = d.posting_id
join job_ledger.boards b on b.board_id = p.board_id
where ($1::text is null
        or p.title ilike $1 escape '\\'
        or b.company_name ilike $1 escape '\\'
        or d.reason ilike $1 escape '\\'
        or d.posting_id ilike $1 escape '\\')
    and ($2::text is null or d.outcome = $2)
    and ($3::text is null or d.decided_by = $3)
    and ($4::text is null or d.rule_name = $4)
    and ($5::text is null or d.not_decided_cause = $5)
    and ($6::text is null or d.reason_category = $6)
    and ($7::bigint is null or d.run_id = $7)
    and (not $8::boolean or not exists (
        select 1 from job_ledger.decisions later
        where later.posting_id = d.posting_id and later.decision_id > d.decision_id))
    and (not $9::boolean or exists (
        select 1 from job_ledger.open_postings o where o.posting_id = d.posting_id))`;

const DECISIONS = `
select
    d.decision_id::text as "decisionId", d.posting_id as "postingId", d.run_id::text as "runId",
    d.decided_at as "decidedAt", d.matcher_version as "matcherVersion", d.outcome,
    d.decided_by as "decidedBy", d.rule_name as "ruleName",
    d.reason_category as "reasonCategory", d.reason, d.not_decided_cause as "notDecidedCause",
    d.tags, p.title, b.company_name as company,
    not exists (
        select 1 from job_ledger.decisions later
        where later.posting_id = d.posting_id and later.decision_id > d.decision_id
    ) as "isCurrent"
${DECISION_FILTER}
order by d.decision_id desc
limit ${PAGE_SIZE} offset $10`;

const DECISION_COUNT = `select count(*)::int as total ${DECISION_FILTER}`;

const RUN_TOTALS = `
select
    t.run_id::text as "runId", t.started_at as "startedAt", t.finished_at as "finishedAt",
    t.status, t.triggered_by as "triggeredBy", t.requests_sent as "requestsSent",
    t.boards_listed as "boardsListed", t.boards_recorded::int as "boardsRecorded",
    t.boards_checked::int as "boardsChecked", t.boards_not_modified::int as "boardsNotModified",
    t.boards_recent::int as "boardsRecent", t.boards_failed::int as "boardsFailed",
    t.boards_skipped::int as "boardsSkipped", t.boards_not_covered::int as "boardsNotCovered",
    t.postings_seen::bigint::text as "postingsSeen", t.postings_new::bigint::text as "postingsNew",
    t.postings_backlog::bigint::text as "postingsBacklog",
    t.postings_changed::bigint::text as "postingsChanged",
    t.postings_closed::bigint::text as "postingsClosed",
    t.postings_reopened::bigint::text as "postingsReopened"
from job_ledger.run_totals t
where t.run_id = $1`;

// Boards that only the public list named (SPEC A5). No row for a run without any.
const REVEALED = `
select
    boards_revealed as boards, boards_recorded::int as "boardsRecorded",
    boards_checked::int as "boardsChecked", boards_not_modified::int as "boardsNotModified",
    boards_recent::int as "boardsRecent", boards_failed::int as "boardsFailed",
    boards_skipped::int as "boardsSkipped", postings_seen::int as "postingsStored",
    postings_not_stored::int as "postingsNotStored", postings_new::int as "postingsNew",
    postings_backlog::int as "postingsBacklog", postings_changed::int as "postingsChanged",
    postings_closed::int as "postingsClosed", postings_reopened::int as "postingsReopened"
from job_ledger.revealed_totals
where run_id = $1 and boards_revealed > 0`;

const COMPANY_STATES = `
select coverage, count(*)::int as count
from job_ledger.company_coverage
where run_id = $1
group by coverage`;

const WARNINGS = `
select c.name as company, b.ats, b.token, f.warnings
from job_ledger.board_fetches f
join job_ledger.boards b on b.board_id = f.board_id
join job_ledger.companies c on c.company_id = f.company_id
where f.run_id = $1 and not f.revealed
    and jsonb_typeof(f.warnings) = 'array' and jsonb_array_length(f.warnings) > 0
order by c.name, b.ats, b.token`;

const DECISIONS_WRITTEN = `
select outcome, decided_by as "decidedBy", count(*)::int as count
from job_ledger.decisions
where run_id = $1
group by outcome, decided_by
order by outcome, decided_by nulls first`;

const NOT_DECIDED_IN_RUN = `
select not_decided_cause as cause, count(*)::int as count
from job_ledger.decisions
where run_id = $1 and outcome = 'not_decided'
group by not_decided_cause
order by count(*) desc, not_decided_cause`;

// Section 6.5 per purpose: an open call counts at its reserve.
const SPENDING = `
select
    purpose, count(*)::int as calls,
    count(*) filter (where finished_at is null)::int as "openCalls",
    coalesce(sum(input_tokens), 0)::bigint::text as "inputTokens",
    coalesce(sum(output_tokens), 0)::bigint::text as "outputTokens",
    coalesce(sum(cache_write_tokens), 0)::bigint::text as "cacheWriteTokens",
    coalesce(sum(cache_read_tokens), 0)::bigint::text as "cacheReadTokens",
    coalesce(sum(coalesce(cost_usd, reserved_usd)), 0)::text as "costUsd",
    count(*) filter (where stop_reason = 'refusal' or refusal_category is not null)::int
        as refusals,
    count(*) filter (where stop_reason = 'max_tokens')::int as "cutOff"
from job_ledger.api_calls
where run_id = $1
group by purpose
order by purpose`;

const SPENDING_ERRORS = `
select purpose, error_kind as kind, count(*)::int as count
from job_ledger.api_calls
where run_id = $1 and error_kind is not null
group by purpose, error_kind
order by purpose, error_kind`;

// The same sums as store._SPENDING (A48), with the window's ends passed in.
const WINDOW = `
select
    coalesce(sum(coalesce(cost_usd, reserved_usd)) filter (where started_at > $1), 0)::text
        as "allUsd",
    coalesce(
        sum(coalesce(cost_usd, reserved_usd))
            filter (where started_at > $1 and purpose = 'matching'),
        0
    )::text as "matchingUsd",
    count(*) filter (where started_at > $1)::int as calls,
    coalesce(sum(coalesce(cost_usd, reserved_usd)) filter (where started_at >= $2), 0)::text
        as "monthUsd"
from job_ledger.api_calls
where started_at > $1 or started_at >= $2`;

const MATCHER_VERSIONS = `
select
    m.matcher_version as "matcherVersion", m.model, m.effort,
    m.profile_fingerprint as "profileFingerprint", m.first_used_at as "firstUsedAt"
from job_ledger.matcher_versions m
where m.matcher_version in (select d.matcher_version from job_ledger.decisions d where d.run_id = $1)
order by m.first_used_at, m.matcher_version`;

const MISS_RATE = `
select
    s.computed_at as "computedAt", s.list_error as "listError", s.status,
    s.entries_listed as "entriesListed", s.entries_in_reach as "entriesInReach",
    s.entries_outside as "entriesOutside", s.outside_in_scope as "outsideInScope",
    s.entries_unlinked as "entriesUnlinked", s.entries_malformed as "entriesMalformed",
    s.window_start as "windowStart", s.n1 as "foundByFeeds", s.n2 as "foundByList",
    s.m as "foundByBoth", s.not_on_board as "notOnBoard", s.missed,
    s.missed_boards as "missedBoards", s.total, s.total_low as "totalLow",
    s.total_high as "totalHigh", s.missed_by_feeds as "missedByFeeds",
    s.missed_by_feeds_low as "missedByFeedsLow", s.missed_by_feeds_high as "missedByFeedsHigh",
    s.missed_by_both as "missedByBoth"
from job_ledger.miss_rate_snapshots s
where s.run_id = $1`;

const NEWEST_COMPLETE_FINISH = `
select max(finished_at) as finished
from job_ledger.runs
where status in ${OK}`;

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

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

async function dayRun(query: Query, run: Run | undefined): Promise<DayRun | null> {
  if (run === undefined) {
    return null;
  }
  const problems = await query<BoardProblem>(PROBLEMS, [run.runId]);
  const companies = await query<CompanyCoverage>(COMPANIES_NOT_COVERED, [run.runId]);
  return {
    run,
    failedBoards: problems.filter((board) => board.outcome !== "skipped"),
    skippedBoards: problems.filter((board) => board.outcome === "skipped"),
    companies,
  };
}

type Counts = NonNullable<MissRate["counts"]>;
type Figures = NonNullable<MissRate["figures"]>;
type SnapshotRow = Pick<MissRate, "computedAt" | "listError" | "status"> & Counts & Figures & Record<string, unknown>;

/** A stored snapshot: the counts only when the list was read, the figures only with enough data. */
function missRateOf(row: SnapshotRow): MissRate {
  const { computedAt, listError, status } = row;
  return {
    computedAt,
    listError,
    status,
    counts:
      status === null
        ? null
        : {
            entriesListed: row.entriesListed,
            entriesInReach: row.entriesInReach,
            entriesOutside: row.entriesOutside,
            outsideInScope: row.outsideInScope,
            entriesUnlinked: row.entriesUnlinked,
            entriesMalformed: row.entriesMalformed,
            windowStart: row.windowStart,
            foundByFeeds: row.foundByFeeds,
            foundByList: row.foundByList,
            foundByBoth: row.foundByBoth,
            notOnBoard: row.notOnBoard,
            missed: row.missed,
            missedBoards: row.missedBoards,
          },
    figures:
      status !== "estimated"
        ? null
        : {
            total: row.total,
            totalLow: row.totalLow,
            totalHigh: row.totalHigh,
            missedByFeeds: row.missedByFeeds,
            missedByFeedsLow: row.missedByFeedsLow,
            missedByFeedsHigh: row.missedByFeedsHigh,
            missedByBoth: row.missedByBoth,
          },
  };
}

function monthStart(at: Date): Date {
  return new Date(Date.UTC(at.getUTCFullYear(), at.getUTCMonth(), 1));
}

const POSTING_RATING = `
select ${RATING}
from job_ledger.current_ratings r
join job_ledger.postings p on p.posting_id = r.posting_id
where r.posting_id = $1`;

interface RatingColumns {
  experience: number | null;
  experienceReason: string | null;
  chance: number | null;
  chanceReason: string | null;
  ratedAt: Date | null;
  ratingIsCurrent: boolean | null;
}

/** The rating in a row, or null when the match has none. */
function ratingOf(row: RatingColumns): Rating | null {
  if (row.experience === null || row.chance === null || row.ratedAt === null) {
    return null;
  }
  return {
    experience: row.experience,
    experienceReason: row.experienceReason ?? "",
    chance: row.chance,
    chanceReason: row.chanceReason ?? "",
    ratedAt: row.ratedAt,
    isCurrent: row.ratingIsCurrent === true,
  };
}

function matchOf(row: ListedPosting & RatingColumns): OpenMatch {
  const { experience, experienceReason, chance, chanceReason, ratedAt, ratingIsCurrent, ...rest } =
    row;
  return {
    ...rest,
    rating: ratingOf({ experience, experienceReason, chance, chanceReason, ratedAt, ratingIsCurrent }),
  };
}

interface StageRow {
  id: string;
  stage: Stage;
  appliedOn: string | null;
}

/** Where a job of outside_jobs came from. */
type JobSource = "simplify" | "added";

/** The plan of an import, and the ID of each job already stored, by key. */
async function planned(
  query: Query,
  jobs: readonly OutsideJob[],
  source: JobSource,
): Promise<{ plan: PlannedJob[]; ids: Map<string, string> }> {
  const stored = await query<StoredJob & { id: string }>(STORED_JOBS, [
    jobs.map((job) => job.key),
    source,
  ]);
  const wanted = new Set(jobs.flatMap((job) => companyKeys(job.company)));
  const names = (await query<{ name: string }>(COMPANY_NAMES))
    .map((row) => row.name)
    .filter((name) => companyKeys(name).some((key) => wanted.has(key)));
  const candidates = await query<Candidate>(CANDIDATES, [names]);
  return {
    plan: planImport(jobs, stored, candidates),
    ids: new Map(stored.map((job) => [job.key, job.id])),
  };
}

/**
 * The rows that say a job's stage: the day of the application first, then a
 * later stage, so that the latest row is the current stage.
 */
function stageRows(
  id: string,
  job: Pick<OutsideJob, "stage" | "appliedOn">,
): { day: StageRow[]; now: StageRow } {
  return {
    day:
      job.appliedOn !== null && job.stage !== "applied"
        ? [{ id, stage: "applied", appliedOn: job.appliedOn }]
        : [],
    now: { id, stage: job.stage, appliedOn: job.stage === "applied" ? job.appliedOn : null },
  };
}

/** Stores one new job; undefined when another request stored it a moment ago. */
async function addOne(
  query: Query,
  job: OutsideJob & { note?: string | null },
  postingId: string | null,
  source: JobSource,
): Promise<string | undefined> {
  const rows = JSON.stringify([{ ...job, postingId }]);
  const [row] = await query<{ id: string }>(ADD_JOBS, [rows, source]);
  return row?.id;
}

/** Every job with a stage, the latest change first. */
async function trackedJobs(query: Query): Promise<TrackedPosting[]> {
  const jobs = await query<TrackedPosting>(APPLICATIONS);
  return jobs.map((job) => ({ ...job, ...stateOf(job.stage, job.appliedOn) }));
}

/** Where a job's stages are stored: with its posting, or with the owner's own job. */
type Tracked = { kind: "posting" | "outside"; id: string };

type Entry = ListEntry & { id: string | null; postingId: string | null };

function trackedAs(entry: Entry | undefined): Tracked | null {
  if (entry?.postingId != null) {
    return { kind: "posting", id: entry.postingId };
  }
  return entry?.id != null ? { kind: "outside", id: entry.id } : null;
}

/** The job's state now; undefined when it is not stored. */
async function stateIn(query: Query, { kind, id }: Tracked): Promise<StageState | undefined> {
  const [row] = await query<StageState>(kind === "posting" ? POSTING_STATE : OUTSIDE_STATE, [id]);
  return row === undefined ? undefined : stateOf(row.stage, row.appliedOn);
}

/**
 * Stores stages of one job in order, in the caller's transaction. A job that
 * only the public list has becomes a tracked one with its first stage. With
 * "expected", nothing is stored when the job is no longer in that state.
 */
async function storeStages(
  query: Query,
  postingId: string,
  steps: readonly StageState[],
  expected: StageState | null,
): Promise<SetStageOutcome> {
  const outside = outsideJobId(postingId);
  const entryId = listEntryId(postingId);
  let job: Tracked | null =
    outside === null ? { kind: "posting", id: postingId } : { kind: "outside", id: outside };
  let entry: Entry | undefined;
  if (entryId !== null) {
    [entry] = await query<Entry>(LIST_ENTRY, [entryId]);
    if (entry === undefined) {
      return { state: "unknown_posting" };
    }
    job = trackedAs(entry);
  }
  const before = job === null ? stateOf("cleared", null) : await stateIn(query, job);
  if (before === undefined) {
    return { state: "unknown_posting" };
  }
  if (expected !== null && (before.stage !== expected.stage || before.appliedOn !== expected.appliedOn)) {
    return { state: "changed_since", now: before };
  }
  const first = steps.find((step) => step.stage !== "cleared");
  if (job === null && entry !== undefined && entryId !== null && first !== undefined) {
    const id = await addOne(query, jobFromEntry(entry, first), null, "simplify");
    job =
      id !== undefined
        ? { kind: "outside", id }
        : // Two clicks at once: the other one's row, now that it is there.
          trackedAs((await query<Entry>(LIST_ENTRY, [entryId]))[0]);
  }
  if (job === null) {
    return { state: "unchanged", before, after: before };
  }
  let stored = 0;
  for (const { stage, appliedOn } of steps) {
    const statement = job.kind === "posting" ? SET_STAGE : SET_OUTSIDE_STAGE;
    stored += (await query<{ id: string }>(statement, [job.id, stage, appliedOn])).length;
  }
  const after = (await stateIn(query, job)) ?? before;
  return { state: stored > 0 ? "saved" : "unchanged", before, after };
}

export class PgSource implements DashboardSource {
  constructor(
    private readonly key: string,
    private readonly settings: ConnectionSettings,
  ) {}

  private read<T>(work: (query: Query) => Promise<T>): Promise<T> {
    return withSnapshot(this.key, this.settings, work);
  }

  freshness(): Promise<Freshness> {
    return this.read(async (query) => {
      const [newest] = await query<{ finished: Date | null }>(NEWEST_COMPLETE_FINISH);
      const [latest] = await query<Run>(LATEST_RUN);
      return { lastCompleteFinishedAt: newest?.finished ?? null, latestRun: latest ?? null };
    });
  }

  today(now: Date): Promise<TodayData> {
    const today = utcDay(now);
    const yesterday = addDays(today, -1);
    return this.read(async (query) => {
      const [complete] = await query<Run>(LAST_COMPLETE);
      const [previous] = await query<Run>(COMPLETE_BETWEEN, [dayStart(yesterday), dayStart(today)]);
      const [latest] = await query<Run>(LATEST_RUN);
      const lastComplete = await dayRun(query, complete);
      const previousDay =
        previous !== undefined && lastComplete !== null && previous.runId === lastComplete.run.runId
          ? lastComplete
          : await dayRun(query, previous);
      const undecided = await query<UndecidedCount>(UNDECIDED);
      const matches = await query<ListedPosting & RatingColumns>(MATCHES, [TO_APPLY]);
      const [leftOut] = await query<{ dismissed: number; inProgress: number }>(MATCHES_LEFT_OUT, [
        TO_APPLY,
      ]);
      const tracked = await trackedJobs(query);
      const notJudgedCounts = await query<UndecidedCount>(NOT_JUDGED_COUNTS);
      const [listed] = await query<{ count: number }>(LISTED_SINCE, [
        TO_APPLY,
        null,
        MAIN_KINDS,
        new Date(now.getTime() - NEW_DAYS * DAY_MS),
      ]);
      return {
        lastComplete,
        previousDay,
        latestRun: latest ?? null,
        undecided,
        matches: matches.map(matchOf),
        matchesInProgress: leftOut?.inProgress ?? 0,
        dismissedMatches: leftOut?.dismissed ?? 0,
        applied: tracked.filter((each) => hasApplyDay(each.stage)),
        listedThisWeek: listed?.count ?? 0,
        notJudgedCounts,
      };
    });
  }

  decisions(decisionQuery: DecisionQuery): Promise<DecisionPage> {
    const filters = [
      decisionQuery.q === null ? null : likePattern(decisionQuery.q),
      decisionQuery.outcome,
      decisionQuery.decidedBy,
      decisionQuery.rule,
      decisionQuery.cause,
      decisionQuery.category,
      decisionQuery.runId,
      decisionQuery.currentOnly,
      decisionQuery.openOnly,
    ];
    return this.read(async (query) => {
      const [counted] = await query<{ total: number }>(DECISION_COUNT, filters);
      const rows = await query<DecisionRow>(DECISIONS, [
        ...filters,
        (decisionQuery.page - 1) * PAGE_SIZE,
      ]);
      return {
        rows: rows.map((row) => ({ ...row, tags: strings(row.tags) })),
        total: counted?.total ?? 0,
        page: decisionQuery.page,
        pageSize: PAGE_SIZE,
      };
    });
  }

  recentRuns(limit: number): Promise<Run[]> {
    return this.read((query) => query<Run>(RECENT_RUNS, [limit]));
  }

  receipts(runId: string, now: Date): Promise<ReceiptsData | null> {
    const since = new Date(now.getTime() - WINDOW_DAYS * DAY_MS);
    const month = monthStart(now);
    return this.read(async (query) => {
      type TotalsRow = Run & Omit<RunTotals, "run"> & Record<string, unknown>;
      const [row] = await query<TotalsRow>(RUN_TOTALS, [runId]);
      if (row === undefined) {
        return null;
      }
      const totals: RunTotals = {
        run: {
          runId: row.runId,
          startedAt: row.startedAt,
          finishedAt: row.finishedAt,
          status: row.status,
          triggeredBy: row.triggeredBy,
        },
        boardsListed: Number(row.boardsListed),
        boardsRecorded: row.boardsRecorded,
        boardsChecked: row.boardsChecked,
        boardsNotModified: row.boardsNotModified,
        boardsRecent: row.boardsRecent,
        boardsFailed: row.boardsFailed,
        boardsSkipped: row.boardsSkipped,
        boardsNotCovered: row.boardsNotCovered,
        postingsSeen: Number(row.postingsSeen),
        postingsNew: Number(row.postingsNew),
        postingsBacklog: Number(row.postingsBacklog),
        postingsChanged: Number(row.postingsChanged),
        postingsClosed: Number(row.postingsClosed),
        postingsReopened: Number(row.postingsReopened),
        requestsSent: Number(row.requestsSent),
      };
      const [revealed] = await query<RevealedTotals>(REVEALED, [runId]);
      const companyStates = await query<{ coverage: Coverage; count: number }>(COMPANY_STATES, [
        runId,
      ]);
      const problems = await query<BoardProblem>(PROBLEMS, [runId]);
      const warnings = (await query<BoardWarning>(WARNINGS, [runId])).map((item) => ({
        ...item,
        warnings: strings(item.warnings),
      }));
      const decisionsWritten = await query<{
        outcome: string;
        decidedBy: string | null;
        count: number;
      }>(DECISIONS_WRITTEN, [runId]);
      const notDecided = await query<{ cause: string; count: number }>(NOT_DECIDED_IN_RUN, [
        runId,
      ]);
      const errors = await query<{ purpose: string; kind: string; count: number }>(
        SPENDING_ERRORS,
        [runId],
      );
      const spending = (
        await query<Record<string, string | number>>(SPENDING, [runId])
      ).map<PurposeSpending>((item) => ({
        purpose: String(item.purpose),
        calls: Number(item.calls),
        openCalls: Number(item.openCalls),
        inputTokens: Number(item.inputTokens),
        outputTokens: Number(item.outputTokens),
        cacheWriteTokens: Number(item.cacheWriteTokens),
        cacheReadTokens: Number(item.cacheReadTokens),
        costUsd: String(item.costUsd),
        refusals: Number(item.refusals),
        cutOff: Number(item.cutOff),
        errors: errors
          .filter((error) => error.purpose === item.purpose)
          .map(({ kind, count }) => ({ kind, count })),
      }));
      const [window] = await query<{
        allUsd: string;
        matchingUsd: string;
        calls: number;
        monthUsd: string;
      }>(WINDOW, [since, month]);
      const matcherVersions = await query<MatcherVersion>(MATCHER_VERSIONS, [runId]);
      const [snapshot] = await query<SnapshotRow>(MISS_RATE, [runId]);
      return {
        totals,
        revealed: revealed ?? null,
        companyStates,
        problems,
        warnings,
        decisionsWritten,
        notDecided,
        spending,
        window: {
          allUsd: window?.allUsd ?? "0",
          matchingUsd: window?.matchingUsd ?? "0",
          calls: window?.calls ?? 0,
          since,
        },
        monthToDate: { allUsd: window?.monthUsd ?? "0", since: month },
        matcherVersions,
        missRate: snapshot === undefined ? null : missRateOf(snapshot),
      };
    });
  }

  companies(day: string | null): Promise<CompaniesData> {
    return this.read(async (query) => {
      const [newest] = await query<{ finished: Date | null }>(NEWEST_COMPLETE_FINISH);
      const latestDay = newest?.finished ? utcDay(newest.finished) : null;
      const chosen = day ?? latestDay;
      if (chosen === null) {
        return { day: null, run: null, companies: [], latestDay };
      }
      const start = dayStart(chosen);
      const [run] = await query<Run>(COMPLETE_BETWEEN, [start, new Date(start.getTime() + DAY_MS)]);
      if (run === undefined) {
        return { day: chosen, run: null, companies: [], latestDay };
      }
      const companies = await query<CompanyCoverage>(COMPANIES_OF_RUN, [run.runId]);
      return { day: chosen, run, companies, latestDay };
    });
  }

  posting(postingId: string): Promise<PostingData | null> {
    return this.read(async (query) => {
      const [posting] = await query<PostingRecord>(POSTING, [postingId]);
      if (posting === undefined) {
        return null;
      }
      const decisions = (await query<Record<string, unknown>>(POSTING_DECISIONS, [postingId])).map(
        (row): PostingDecision => ({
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
        }),
      );
      const events = await query<PostingEvent>(POSTING_EVENTS, [postingId]);
      const ownerStatuses = await query<OwnerStatusRow>(OWNER_STATUSES, [postingId]);
      const state = await stateIn(query, { kind: "posting", id: postingId });
      const [rated] = await query<RatingColumns>(POSTING_RATING, [postingId]);
      return {
        posting,
        decisions,
        events,
        ownerStatuses,
        appliedOn: state?.appliedOn ?? null,
        rating: rated === undefined ? null : ratingOf(rated),
      };
    });
  }

  applications(): Promise<TrackedPosting[]> {
    return this.read(trackedJobs);
  }

  setStage({ postingId, stage, appliedOn }: StageChange): Promise<SetStageOutcome> {
    return withWrite(this.key, this.settings, (query) =>
      storeStages(query, postingId, [{ stage, appliedOn }], null),
    );
  }

  undoStage(
    postingId: string,
    steps: readonly StageState[],
    expected: StageState,
  ): Promise<SetStageOutcome> {
    return withWrite(this.key, this.settings, (query) =>
      storeStages(query, postingId, steps, expected),
    );
  }

  planJobs(jobs: readonly OutsideJob[]): Promise<PlannedJob[]> {
    return this.read(async (query) => (await planned(query, jobs, "simplify")).plan);
  }

  importJobs(jobs: readonly OutsideJob[]): Promise<PlannedJob[]> {
    return withWrite(this.key, this.settings, async (query) => {
      const { plan, ids } = await planned(query, jobs, "simplify");
      const added = plan.filter((job) => job.change === "add");
      const rows = added.map((job) => ({ ...job, postingId: job.posting?.postingId ?? null }));
      const stored = await query<{ key: string; id: string }>(ADD_JOBS, [
        JSON.stringify(rows),
        "simplify",
      ]);
      for (const row of stored) {
        ids.set(row.key, row.id);
      }
      const outside: StageRow[][] = [[], []];
      const postings: StageRow[][] = [[], []];
      for (const job of plan) {
        const id = ids.get(job.key);
        // No ID: another import stored the job a moment ago, with its stages.
        if (job.change === "none" || id === undefined) {
          continue;
        }
        if (job.posting !== null && !givesWay(job.posting.stage, job.stage)) {
          continue;
        }
        const { day, now } = stageRows(job.posting?.postingId ?? id, job);
        const [first, later] = job.posting === null ? outside : postings;
        first?.push(...day);
        later?.push(now);
      }
      for (const each of outside) {
        await query(ADD_OUTSIDE_STAGES, [JSON.stringify(each)]);
      }
      for (const each of postings) {
        await query(ADD_POSTING_STAGES, [JSON.stringify(each)]);
      }
      return plan;
    });
  }

  listed(listedQuery: ListedQuery): Promise<ListedPage> {
    const search = listedQuery.q === null ? null : likePattern(listedQuery.q);
    const filter = [TO_APPLY, search, listedQuery.preferredOnly];
    return this.read(async (query) => {
      const counts = await query<{ kind: Kind; count: number }>(LISTED_COUNTS, filter);
      const rows = await query<ListedJob>(LISTED_PAGE, [
        ...filter,
        listedQuery.kinds,
        (listedQuery.page - 1) * LISTED_PAGE_SIZE,
      ]);
      const [read] = await query<{ at: Date | null }>(LIST_READ_AT);
      const tracked = await query<TrackedPosting>(APPLICATIONS);
      return {
        rows,
        total: counts
          .filter((each) => listedQuery.kinds.includes(each.kind))
          .reduce((sum, each) => sum + each.count, 0),
        page: listedQuery.page,
        pageSize: LISTED_PAGE_SIZE,
        counts,
        readAt: read?.at ?? null,
        applied: tracked.filter((each) => hasApplyDay(each.stage)),
      };
    });
  }

  addJob(job: AddedJob): Promise<AddJobOutcome> {
    return withWrite(this.key, this.settings, async (query) => {
      const already = (each: { company: string; title: string; stage: Stage }): AddJobOutcome => ({
        state: "already",
        company: each.company,
        title: each.title,
        stage: each.stage,
      });
      const twin = (await query<TrackedPosting>(APPLICATIONS)).find((each) => sameJob(job, each));
      if (twin !== undefined) {
        return already(twin);
      }
      const { plan, ids } = await planned(query, [job], "added");
      const posting = plan[0]?.posting ?? null;
      if (posting !== null && posting.stage !== "cleared") {
        return already({ ...posting, company: job.company });
      }
      // A job taken off the page earlier has its row still; its stage is new.
      const id = ids.get(job.key) ?? (await addOne(query, job, posting?.postingId ?? null, "added"));
      if (id === undefined) {
        return already(job);
      }
      const { day, now } = stageRows(posting?.postingId ?? id, job);
      const statement = posting === null ? ADD_OUTSIDE_STAGES : ADD_POSTING_STAGES;
      for (const row of [...day, now]) {
        await query(statement, [JSON.stringify([row])]);
      }
      return { state: "added" };
    });
  }
}
