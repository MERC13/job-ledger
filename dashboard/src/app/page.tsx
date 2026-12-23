import { openSource } from "../data/open";
import type { BoardProblem, CompanyCoverage, TodayData } from "../data/types";
import { count, postingPath } from "../rules/format";
import { causeLabel, label } from "../rules/labels";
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
import { verdict, type Gap, type Verdict } from "../rules/verdict";
import Link from "../ui/link";
import { MatchTable } from "../ui/matches";
import { NotReady, PostingTable, RunLine } from "../ui/parts";
import { StageSelect } from "../ui/stage-select";

export const dynamic = "force-dynamic";

/** The matches shown before "more". */
const SHOWN = 20;

function Boards({ boards }: { boards: BoardProblem[] }) {
  return (
    <ul>
      {boards.map((board) => (
        <li key={board.boardId}>
          {board.company} ({board.ats} {board.token}): {label(board.errorKind ?? board.outcome)}
          {board.httpStatus !== null ? `, HTTP ${board.httpStatus}` : ""}
          {board.errorDetail ? ` (${board.errorDetail})` : ""}
        </li>
      ))}
    </ul>
  );
}

function Companies({ companies }: { companies: CompanyCoverage[] }) {
  return (
    <ul>
      {companies.map((company) => (
        <li key={company.companyId}>
          {company.name}: {company.boardsChecked + company.boardsRecent} of {company.boardsListed}{" "}
          boards read
        </li>
      ))}
    </ul>
  );
}

function GapItem({ gap }: { gap: Gap }) {
  switch (gap.kind) {
    case "failed_boards":
      return (
        <li>
          {count(gap.boards.length)} failed boards
          <Boards boards={gap.boards} />
        </li>
      );
    case "skipped_boards":
      return (
        <li>
          {count(gap.boards.length)} skipped boards
          <Boards boards={gap.boards} />
        </li>
      );
    case "companies_partly_covered":
      return (
        <li>
          {count(gap.companies.length)} companies partly covered
          <Companies companies={gap.companies} />
        </li>
      );
    case "companies_not_read":
      return (
        <li>
          {count(gap.companies.length)} companies not read
          <Companies companies={gap.companies} />
        </li>
      );
    case "postings_not_decided":
      return (
        <li>
          {count(gap.total)} open postings without a match or no-match
          <ul>
            {gap.counts.map((item) => (
              <li key={item.cause ?? "none"}>
                {causeLabel(item.cause)}: {count(item.count)}
              </li>
            ))}
          </ul>
        </li>
      );
  }
}

/** The verdict in full: what the run read, and every gap in it. */
function VerdictDetails({ result, today }: { result: Verdict; today: string }) {
  return (
    <>
      {!result.isToday ? (
        <p>
          Shown: the verdict for {result.day}, the day before today ({today}). Open postings still
          waiting for a decision count toward today&apos;s verdict only, not this one.
        </p>
      ) : null}
      {result.run !== null ? (
        <p>
          <RunLine run={result.run} />
        </p>
      ) : null}
      {result.notes.map((note) => (
        <p key={note}>{note}</p>
      ))}
      {result.gaps.length > 0 ? (
        <>
          <h3>Gaps</h3>
          <ul className="gaps">
            {result.gaps.map((gap) => (
              <GapItem key={gap.kind} gap={gap} />
            ))}
          </ul>
        </>
      ) : null}
      {result.notCovered.length > 0 ? (
        <>
          <h3>
            Not covered, on systems this tool cannot read: {count(result.notCovered.length)} (listed
            under every verdict, never a gap)
          </h3>
          <ul>
            {result.notCovered.map((company) => (
              <li key={company.companyId}>
                {company.name}
                {company.boardsNotCovered < company.boardsListed
                  ? `: ${count(company.boardsNotCovered)} of ${count(company.boardsListed)} boards`
                  : ""}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </>
  );
}

/** How many postings are at each stage, the most pressing first. */
function Tracking({ data }: { data: TodayData }) {
  const counts = new Map(data.stageCounts.map((item) => [item.stage, item.count]));
  const shown = GROUPS.filter((group) => group.key !== "dismissed")
    .flatMap((group) => group.stages)
    .flatMap((stage) => {
      const found = counts.get(stage);
      return found === undefined ? [] : [`${stageLabel(stage)}: ${count(found)}`];
    });
  return (
    <p>
      <Link href="/applications">Your applications</Link>:{" "}
      {shown.length > 0 ? shown.join(", ") : "none tracked yet"}.
    </p>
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
  const unrated = data.matches.filter((match) => match.rating === null).length;
  const notJudgedTotal = data.notJudgedCounts.reduce((sum, item) => sum + item.count, 0);

  return (
    <>
      <h1>Apply next</h1>
      <Tracking data={data} />
      {data.lastChange !== null ? (
        <div className="last-change">
          <span>
            Last change:{" "}
            {data.lastChange.outside ? (
              data.lastChange.title
            ) : (
              <Link href={postingPath(data.lastChange.postingId)}>{data.lastChange.title}</Link>
            )}
            , {data.lastChange.company}
          </span>
          <StageSelect
            postingId={data.lastChange.postingId}
            stage={data.lastChange.stage}
            appliedOn={data.lastChange.appliedOn}
            title={data.lastChange.title}
          />
        </div>
      ) : null}

      <nav className="choices" aria-label="Which matches">
        {VIEWS.map((each) => (
          <Link
            key={each}
            href={todayHref(each, sort)}
            aria-current={each === view ? "true" : undefined}
          >
            {VIEW_LABELS[each]} (
            {count(data.matches.filter((match) => inView(match, each, now)).length)})
          </Link>
        ))}
      </nav>
      <nav className="choices" aria-label="Order">
        <span className="quiet">Order:</span>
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

      {matches.length > 0 ? (
        <MatchTable matches={matches.slice(0, SHOWN)} applied={data.applied} now={now} />
      ) : (
        <p>No matches here.</p>
      )}
      {matches.length > SHOWN ? (
        <details>
          <summary>{count(matches.length - SHOWN)} more</summary>
          <MatchTable matches={matches.slice(SHOWN)} applied={data.applied} now={now} />
        </details>
      ) : null}

      <details>
        <summary>How the order works</summary>
        <p>
          Points out of 100: up to 40 for the experience and up to 40 for your chance, both
          Claude&apos;s estimates from 1 to 5 and never a probability; up to 10 for a recent
          posting, falling to none after 90 days; and 10 for a preferred location. An older job that
          suits you still ranks high.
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

      <section className={`verdict verdict-${result.kind}`}>
        <h2>Did the last check find everything?</h2>
        <p>
          <strong>{result.headline}</strong>
        </p>
        <details>
          <summary>
            {result.gaps.length > 0 ? `What was missed (${count(result.gaps.length)} kinds of gap)` : "Details"}
          </summary>
          <VerdictDetails result={result} today={now.toISOString().slice(0, 10)} />
        </details>
      </section>

      <details>
        <summary>Passed the rules, not judged yet ({count(notJudgedTotal)})</summary>
        <p className="quiet">
          Claude has not said yet whether these match; the daily runs work through them, the newest
          first.{" "}
          {data.notJudgedCounts.map((item, index) => (
            <span key={item.cause ?? "none"}>
              {index > 0 ? "; " : ""}
              {causeLabel(item.cause)}: {count(item.count)}
            </span>
          ))}
          {notJudgedTotal > data.notJudged.length ? (
            <>
              . The {count(data.notJudged.length)} newest are listed;{" "}
              <Link href="/decisions?outcome=not_decided&current=1&open=1">see them all</Link>
            </>
          ) : null}
        </p>
        {data.notJudged.length > 0 ? <PostingTable postings={data.notJudged} /> : null}
      </details>
    </>
  );
}
