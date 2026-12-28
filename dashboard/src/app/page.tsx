import { ownerIsHere } from "../data/access";
import type { TrackedPosting } from "../data/applications";
import { openSource } from "../data/open";
import type { TodayData } from "../data/today";
import { count } from "../rules/format";
import { causeLabel } from "../rules/labels";
import { leftText, oneList, pageOf, type Job } from "../rules/one-list";
import { first, parsePage, type SearchParams } from "../rules/params";
import { dollars, paysTooLittle } from "../rules/pay";
import {
  inView,
  parseSort,
  parseView,
  ROUGH_POINTS,
  scoresOf,
  SORT_LABELS,
  sorted,
  SORTS,
  todayHref,
  VIEW_LABELS,
  VIEWS,
} from "../rules/priority";
import { REST_HREF } from "../rules/public-list";
import { GROUPS, hasApplyDay, stageLabel } from "../rules/stages";
import { verdict } from "../rules/verdict";
import { JobList } from "../ui/job-list";
import Link from "../ui/link";
import { NotReady, Pager } from "../ui/parts";
import { VerdictBox } from "../ui/verdict";

export const dynamic = "force-dynamic";
// The layout's template leaves out the page beside it.
export const metadata = { title: { absolute: "Apply next, job-ledger" } };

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

/** The public list's jobs that are not above, on the page that has them. */
function LeftOnTheList({ data }: { data: TodayData }) {
  const left = leftText(data.leftOnList);
  return left === null ? null : (
    <p>
      <Link href={REST_HREF}>Left on the Simplify list</Link>: {left}.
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
      {count(total)} postings passed the rules but are not judged yet ({causes}).{" "}
      <Link href="/decisions?outcome=not_decided&current=1&open=1">See them</Link>.
    </p>
  );
}

function HowTheOrderWorks({ data, jobs, repeats }: { data: TodayData; jobs: Job[]; repeats: number }) {
  const without = jobs.filter((job) => scoresOf(job) === null).length;
  const { lowestPay } = data;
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
        A match is a posting that Claude read. The other jobs come from the Simplify list, and
        nobody has read their postings: a rough score is Claude&apos;s estimate from the company,
        the title and the list&apos;s section alone. Those jobs give up {ROUGH_POINTS} points, so a
        match with the same numbers comes first.
      </p>
      <p>
        &quot;Catch up&quot; holds jobs posted more than a week ago that are still open, where your
        chance is 3 or more, or not scored yet.
        {without > 0
          ? ` Without scores yet: ${count(without)}. They count as 3 and 3 until a daily run scores them.`
          : ""}
      </p>
      {lowestPay !== null ? (
        <p>
          &quot;Low pay&quot; holds the {count(jobs.filter((job) => paysTooLittle(job, lowestPay)).length)}{" "}
          matches whose own posting says they pay less than {dollars(lowestPay)} an hour; the other
          views leave them out. A range counts by its top, and a salary by 40 hours a week. A job
          that states no pay stays, and so does one you marked as interested.
        </p>
      ) : null}
      <p>
        Left out: {count(data.matchesInProgress)} matches further along in your applications,{" "}
        {count(data.dismissedMatches)} you marked not interested, and {count(repeats)} jobs of the
        Simplify list that repeat a role shown here, or one you applied to or put aside.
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
  const { jobs, repeats } = oneList(data.matches, data.listed, data.tracked);
  const chosen = sorted(
    jobs.filter((job) => inView(job, view, now, data.lowestPay)),
    sort,
    now,
  );
  const { rows, page, pages } = pageOf(chosen, parsePage(first(params.page)));
  const applied = data.tracked.filter((job) => hasApplyDay(job.stage));
  const owner = await ownerIsHere();

  return (
    <>
      <h1>Apply next</h1>
      <WaitingOnYou tracked={data.tracked} />

      <div className="toolbar">
        <nav className="tabs" aria-label="Which jobs">
          {VIEWS.filter((each) => each !== "low-pay" || data.lowestPay !== null).map((each) => (
            <Link
              key={each}
              href={todayHref(each, sort)}
              aria-current={each === view ? "true" : undefined}
            >
              {VIEW_LABELS[each]}{" "}
              <span className="number">
                {count(jobs.filter((job) => inView(job, each, now, data.lowestPay)).length)}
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

      {rows.length > 0 ? (
        <JobList owner={owner} jobs={rows} applied={applied} notes={data.notes} now={now} />
      ) : (
        <p>No jobs here.</p>
      )}
      <Pager page={page} pages={pages} hrefFor={(target) => todayHref(view, sort, target)} />

      <LeftOnTheList data={data} />
      <NotJudged data={data} />
      <HowTheOrderWorks data={data} jobs={jobs} repeats={repeats} />
      <VerdictBox result={result} today={now.toISOString().slice(0, 10)} />
    </>
  );
}
