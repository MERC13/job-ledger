// The Apply next page, called Today before: whether today's run is complete, the
// open matches still to apply to, and the public list's jobs beside them.
import "server-only";

import { TRACKER_LINK } from "../rules/public-list";
import { topPay } from "../rules/pay";
import { addDays, utcDay } from "../rules/schedule";
import { TO_APPLY, type Stage } from "../rules/stages";
import { readApplications, type TrackedPosting } from "./applications";
import { dayRun, type DayRun } from "./coverage";
import type { Query } from "./db";
import { readNotes, type Notes } from "./notes";
import { readForApplyNext, type LeftOnList, type ListedJob } from "./public-list";
import { RATING, ratingOf, type Rating, type RatingColumns } from "./ratings";
import { completeRunOn, lastCompleteRun, latestRun, type Run } from "./runs";
import { readLowestPay } from "./settings";

/** Open postings without a current match or no-match; a null cause means no decision yet. */
export interface UndecidedCount {
  cause: string | null;
  count: number;
}

/** An open match the owner has not applied to or put aside. */
export interface OpenMatch {
  postingId: string;
  company: string;
  title: string;
  location: string | null;
  url: string | null;
  applyUrl: string | null;
  preferredLocation: boolean;
  termNotStated: boolean;
  notPubliclyListed: boolean;
  reason: string | null;
  /** The vendor's date or the first read, whichever is earlier. */
  postedAt: Date;
  firstSeenAt: Date;
  decidedAt: Date;
  /** "cleared" when the owner has set none. */
  stage: Stage;
  rating: Rating | null;
  /** The most the posting says it pays, in dollars an hour; null when it does not say (A148). */
  topPay: number | null;
}

export interface TodayData {
  /** The newest complete run, with its gaps. */
  lastComplete: DayRun | null;
  /** The newest complete run that finished on the day before today (UTC). */
  previousDay: DayRun | null;
  latestRun: Run | null;
  undecided: UndecidedCount[];
  /** Open current matches still to apply to, the most recently posted first. */
  matches: OpenMatch[];
  /** The owner's lowest pay in dollars an hour: matches that say less have a view of their own (A148). */
  lowestPay: number | null;
  /** Open current matches with a later stage; they are on the Applications page. */
  matchesInProgress: number;
  dismissedMatches: number;
  /** The public list's jobs that belong beside them, repeats too (A140). */
  listed: ListedJob[];
  leftOnList: LeftOnList;
  /** Every job with a stage: for "you applied here", and for the repeats to leave out. */
  tracked: TrackedPosting[];
  /** The owner's notes on any job. Never for a visitor (A144). */
  notes: Notes;
  /** Postings that passed the rules but were not judged: counts by cause. */
  notJudgedCounts: UndecidedCount[];
}

// Open postings without a current match or no-match, by cause; a posting
// with no decision at all has a null cause (A78).
const UNDECIDED = `
select d.not_decided_cause as cause, count(*)::int as count
from job_ledger.open_postings p
left join job_ledger.current_decisions d on d.posting_id = p.posting_id
where d.posting_id is null or d.outcome = 'not_decided'
group by d.not_decided_cause
order by count(*) desc, d.not_decided_cause nulls first`;

const MATCH = `
    l.posting_id as "postingId", l.company_name as company, l.title, l.location, l.url,
    l.apply_url as "applyUrl", l.preferred_location as "preferredLocation",
    l.term_not_stated as "termNotStated", l.not_publicly_listed as "notPubliclyListed",
    l.reason, l.first_seen_at as "firstSeenAt",
    least(p.vendor_date, p.first_seen_at) as "postedAt",
    l.decided_at as "decidedAt", coalesce(s.status, 'cleared') as stage,
    p.compensation as "payField",
    array(select line[1] from regexp_matches(p.description_text, '[^\\n]*[$][^\\n]*', 'g') as found(line))
        as "payLines"`;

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
select ${MATCH}, ${RATING}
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

const NOT_JUDGED_COUNTS = `
select l.not_decided_cause as cause, count(*)::int as count
from job_ledger.daily_list l
where l.list = 'passed the rules, not judged'
group by l.not_decided_cause
order by count(*) desc, l.not_decided_cause`;

type MatchRow = Omit<OpenMatch, "rating" | "topPay"> &
  RatingColumns & {
    payField: string | null;
    /** The description's lines with a dollar sign; the rest of it stays in the database. */
    payLines: string[];
  };

function matchOf(row: MatchRow): OpenMatch {
  const { experience, experienceReason, chance, chanceReason, ratedAt, ratingIsCurrent, ...job } =
    row;
  const { payField, payLines, ...rest } = job;
  return {
    ...rest,
    topPay: topPay(payField, payLines),
    rating: ratingOf({ experience, experienceReason, chance, chanceReason, ratedAt, ratingIsCurrent }),
  };
}

export async function readToday(query: Query, now: Date): Promise<TodayData> {
  const complete = await lastCompleteRun(query);
  const previous = await completeRunOn(query, addDays(utcDay(now), -1));
  const latest = await latestRun(query);
  const lastComplete = await dayRun(query, complete);
  const previousDay =
    previous !== undefined && lastComplete !== null && previous.runId === lastComplete.run.runId
      ? lastComplete
      : await dayRun(query, previous);
  const undecided = await query<UndecidedCount>(UNDECIDED);
  const matches = await query<MatchRow>(MATCHES, [TO_APPLY]);
  const [leftOut] = await query<{ dismissed: number; inProgress: number }>(MATCHES_LEFT_OUT, [
    TO_APPLY,
  ]);
  const tracked = await readApplications(query);
  const notJudgedCounts = await query<UndecidedCount>(NOT_JUDGED_COUNTS);
  const { listed, leftOnList } = await readForApplyNext(query);
  const notes = await readNotes(query);
  return {
    lastComplete,
    previousDay,
    latestRun: latest,
    undecided,
    matches: matches.map(matchOf),
    lowestPay: readLowestPay(),
    matchesInProgress: leftOut?.inProgress ?? 0,
    dismissedMatches: leftOut?.dismissed ?? 0,
    listed,
    leftOnList,
    tracked,
    notes,
    notJudgedCounts,
  };
}
