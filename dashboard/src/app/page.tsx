import type { TrackedPosting } from "../data/applications";
import { openSource } from "../data/open";
import type { TodayData } from "../data/today";
import { count } from "../rules/format";
import { causeLabel } from "../rules/labels";
import { first, type SearchParams } from "../rules/params";
import {
  inView,
  parseSort,
  parseView,
  SORT_LABELS,
  sorted,
  SORTS,
  todayHref,
  VIEW_LABELS,
  VIEWS,
} from "../rules/priority";
import { GROUPS, stageLabel } from "../rules/stages";
import { verdict } from "../rules/verdict";
import Link from "../ui/link";
import { MatchList } from "../ui/match-list";
import { NotReady } from "../ui/parts";
import { VerdictBox } from "../ui/verdict";

export const dynamic = "force-dynamic";
// The layout's template leaves out the page beside it.
export const metadata = { title: { absolute: "Apply next, job-ledger" } };

/** The matches shown before "more". */
const SHOWN = 20;

/** The applications named in the line of those that wait for the owner. */
const NAMED = 3;

/** Applications where the next step is the owner's, such as an online assessment. */
function WaitingOnYou({ tracked }: { tracked: TrackedPosting[] }) {
  const stages = GROUPS.find((group) => group.key === "action")?.stages ?? [];
  const waiting = tracked.filter((job) => stages.includes(job.stage));
  if (waiting.length === 0) {
    return null;
  }
  const named = waiting
    .slice(0, NAMED)
    .map((job) => `${job.company} (${stageLabel(job.stage)})`)
    .join(", ");
  return (
    <p className="waiting">
      <Link href="/applications?show=action">Waiting on you</Link>: {named}
      {waiting.length > NAMED ? ` and ${count(waiting.length - NAMED)} more` : ""}.
    </p>
  );
}

/** Postings that passed the rules and that Claude has not judged yet. */
function NotJudged({ data }: { data: TodayData }) {
  const total = data.notJudgedCounts.reduce((sum, item) => sum + item.count, 0);
  if (total === 0) {
    return null;
  }
  const causes = data.notJudgedCounts
    .map((item) => `${causeLabel(item.cause)}: ${count(item.count)}`)
    .join("; ");
  return (
    <p>
      {count(total)} more postings passed the rules but are not judged yet ({causes}).{" "}
      <Link href="/decisions?outcome=not_decided&current=1&open=1">See them</Link>.
    </p>
  );
}

function HowTheOrderWorks({ data }: { data: TodayData }) {
  const unrated = data.matches.filter((match) => match.rating === null).length;
  return (
    <details>
      <summary>How the order works</summary>
      <p>
        The number in the margin is out of 100: up to 40 for the experience and up to 40 for your
        chance, both Claude&apos;s estimates from 1 to 5 and never a probability; up to 10 for a
        recent posting, falling to none after 90 days; and 10 for a preferred place. An older job
        that suits you still ranks high.
      </p>
      <p>
        &quot;Catch up&quot; holds jobs posted more than a week ago that are still open, where your
        chance is 3 or more, or not rated yet.
        {unrated > 0
          ? ` Not rated yet: ${count(unrated)}. They count as 3 and 3 until a daily run rates them.`
          : ""}
      </p>
      <p>
        Left out: {count(data.matchesInProgress)} matches further along in your applications and{" "}
        {count(data.dismissedMatches)} you marked not interested.
      </p>
    </details>
  );
}

export default async function TodayPage({ searchParams }: { searchParams: Promise<SearchParams> }) {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return <NotReady {...opened} />;
  }
  const params = await searchParams;
  const view = parseView(first(params.show));
  const sort = parseSort(first(params.sort));
  const now = new Date();
  const data = await opened.source.today(now);
  const result = verdict({
    now,
    lastComplete: data.lastComplete,
    previousDay: data.previousDay,
    latestRun: data.latestRun,
    undecided: data.undecided,
  });
  const matches = sorted(
    data.matches.filter((match) => inView(match, view, now)),
    sort,
    now,
  );

  return (
    <>
      <h1>Apply next</h1>
      <WaitingOnYou tracked={data.applied} />

      <div className="toolbar">
        <nav className="tabs" aria-label="Which matches">
          {VIEWS.map((each) => (
            <Link
              key={each}
              href={todayHref(each, sort)}
              aria-current={each === view ? "true" : undefined}
            >
              {VIEW_LABELS[each]}{" "}
              <span className="number">
                {count(data.matches.filter((match) => inView(match, each, now)).length)}
              </span>
            </Link>
          ))}
        </nav>
        <nav className="tabs" aria-label="Order">
          {SORTS.map((each) => (
            <Link
              key={each}
              href={todayHref(view, each)}
              aria-current={each === sort ? "true" : undefined}
            >
              {SORT_LABELS[each]}
            </Link>
          ))}
        </nav>
      </div>

      {matches.length > 0 ? (
        <MatchList matches={matches.slice(0, SHOWN)} applied={data.applied} now={now} />
      ) : (
        <p>No matches here.</p>
      )}
      {matches.length > SHOWN ? (
        <details>
          <summary>Show {count(matches.length - SHOWN)} more</summary>
          <MatchList matches={matches.slice(SHOWN)} applied={data.applied} now={now} />
        </details>
      ) : null}

      <p>
        The <Link href="/listed">Simplify list</Link> has {count(data.listedThisWeek)} more software
        and AI/ML jobs from this week.
      </p>
      <NotJudged data={data} />
      <HowTheOrderWorks data={data} />
      <VerdictBox result={result} today={now.toISOString().slice(0, 10)} />
    </>
  );
}
