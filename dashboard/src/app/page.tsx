import Link from "next/link";

import { openSource } from "../data/open";
import type { BoardProblem, CompanyCoverage } from "../data/types";
import { count } from "../rules/format";
import { causeLabel, label } from "../rules/labels";
import { verdict, type Gap } from "../rules/verdict";
import { NotReady, PostingTable, RunLine } from "../ui/parts";

export const dynamic = "force-dynamic";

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

export default async function TodayPage() {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return <NotReady {...opened} />;
  }
  const now = new Date();
  const data = await opened.source.today(now);
  const result = verdict({
    now,
    lastComplete: data.lastComplete,
    previousDay: data.previousDay,
    latestRun: data.latestRun,
    undecided: data.undecided,
  });
  const notJudgedTotal = data.notJudgedCounts.reduce((sum, item) => sum + item.count, 0);

  return (
    <>
      <section className={`verdict verdict-${result.kind}`}>
        <h1>{result.headline}</h1>
        {!result.isToday ? (
          <p>
            Shown: the verdict for {result.day}, the day before today ({now.toISOString().slice(0, 10)}).
            Open postings still waiting for a decision count toward today&apos;s verdict only, not
            this one.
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
            <h2>Gaps</h2>
            <ul className="gaps">
              {result.gaps.map((gap) => (
                <GapItem key={gap.kind} gap={gap} />
              ))}
            </ul>
          </>
        ) : null}
        {result.notCovered.length > 0 ? (
          <details>
            <summary>
              Not covered, on systems this tool cannot read: {count(result.notCovered.length)}{" "}
              (listed under every verdict, never a gap)
            </summary>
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
          </details>
        ) : null}
      </section>

      <section>
        <h2>Matches ({count(data.matches.length)})</h2>
        <p className="quiet">
          Open postings whose current decision is a match: preferred locations first, then the
          newest first seen (A12).
          {data.dismissedMatches > 0
            ? ` Dismissed by you and not shown: ${count(data.dismissedMatches)}.`
            : ""}
        </p>
        {data.matches.length > 0 ? <PostingTable postings={data.matches} /> : <p>No matches.</p>}
      </section>

      <section>
        <h2>Passed the rules, not judged ({count(notJudgedTotal)})</h2>
        <p className="quiet">
          Kept apart from matches (A48).{" "}
          {data.notJudgedCounts.map((item, index) => (
            <span key={item.cause ?? "none"}>
              {index > 0 ? "; " : ""}
              {causeLabel(item.cause)}: {count(item.count)}
            </span>
          ))}
          {notJudgedTotal > data.notJudged.length
            ? `. The ${count(data.notJudged.length)} newest are listed; `
            : null}
          {notJudgedTotal > data.notJudged.length ? (
            <Link href="/decisions?outcome=not_decided&current=1&open=1">see them all</Link>
          ) : null}
        </p>
        {data.notJudged.length > 0 ? <PostingTable postings={data.notJudged} showCause /> : null}
      </section>
    </>
  );
}
