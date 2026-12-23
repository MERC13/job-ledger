// The verdict on a day's run (SPEC.md, A77 to A79): what it read, and each gap.

import type { BoardProblem, CompanyCoverage } from "../data/coverage";
import { count } from "../rules/format";
import { causeLabel, label } from "../rules/labels";
import type { Gap, Verdict } from "../rules/verdict";
import { RunLine } from "./parts";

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
function Details({ result, today }: { result: Verdict; today: string }) {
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
          <ul>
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

export function VerdictBox({ result, today }: { result: Verdict; today: string }) {
  return (
    <section className={`verdict verdict-${result.kind}`}>
      <h2>Did the last check find everything?</h2>
      <p>{result.headline}</p>
      <details>
        <summary>
          {result.gaps.length > 0
            ? `What was missed (${count(result.gaps.length)} kinds of gap)`
            : "Details"}
        </summary>
        <Details result={result} today={today} />
      </details>
    </section>
  );
}
