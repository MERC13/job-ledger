// What the run read of the owner's company list (SPEC.md, 6.1).

import type { Coverage } from "../../data/coverage";
import type { ReceiptsData } from "../../data/receipts";
import { count } from "../../rules/format";
import { label } from "../../rules/labels";
import { Sum } from "./sum";

const STATES: Coverage[] = ["covered", "partial", "not_read", "not_covered"];

export function CoverageSection({ data }: { data: ReceiptsData }) {
  const t = data.totals;
  const states = new Map(data.companyStates.map((item) => [item.coverage, item.count]));
  const companies = data.companyStates.reduce((sum, item) => sum + item.count, 0);
  return (
    <section>
      <h2>Daily coverage</h2>
      <table className="figures">
        <tbody>
          <tr><th>Boards listed</th><td>{count(t.boardsListed)}</td></tr>
          <tr><th>Boards checked</th><td>{count(t.boardsChecked)}</td></tr>
          <tr><th>of which unchanged (HTTP 304)</th><td>{count(t.boardsNotModified)}</td></tr>
          <tr><th>Boards recently read</th><td>{count(t.boardsRecent)}</td></tr>
          <tr><th>Boards failed</th><td>{count(t.boardsFailed)}</td></tr>
          <tr><th>Boards skipped</th><td>{count(t.boardsSkipped)}</td></tr>
          <tr><th>Boards not covered</th><td>{count(t.boardsNotCovered)}</td></tr>
          <tr><th>Postings seen</th><td>{count(t.postingsSeen)}</td></tr>
          <tr><th>New</th><td>{count(t.postingsNew)}</td></tr>
          <tr><th>Backlog</th><td>{count(t.postingsBacklog)}</td></tr>
          <tr><th>Changed</th><td>{count(t.postingsChanged)}</td></tr>
          <tr><th>Closed</th><td>{count(t.postingsClosed)}</td></tr>
          <tr><th>Reopened</th><td>{count(t.postingsReopened)}</td></tr>
          <tr><th>Requests sent</th><td>{count(t.requestsSent)}</td></tr>
        </tbody>
      </table>
      <Sum
        parts={[
          ["checked", t.boardsChecked],
          ["recently read", t.boardsRecent],
          ["failed", t.boardsFailed],
          ["skipped", t.boardsSkipped],
          ["not covered", t.boardsNotCovered],
        ]}
        total={t.boardsListed}
        totalName="boards listed"
      />
      <h3>Companies</h3>
      <p>{count(companies)} companies in this run, by state:</p>
      <table className="figures">
        <tbody>
          {STATES.map((state) => (
            <tr key={state}>
              <th>{label(state)}</th>
              <td>{count(states.get(state) ?? 0)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h3>Errors ({count(data.problems.length)})</h3>
      {data.problems.length > 0 ? (
        <div className="scroll">
          <table>
            <thead>
              <tr><th>Company</th><th>Board</th><th>Outcome</th><th>Reason</th><th>Detail</th></tr>
            </thead>
            <tbody>
              {data.problems.map((board) => (
                <tr key={board.boardId}>
                  <td>{board.company}</td>
                  <td>{board.ats} {board.token}</td>
                  <td>{label(board.outcome)}</td>
                  <td>
                    {label(board.errorKind)}
                    {board.httpStatus !== null ? `, HTTP ${board.httpStatus}` : ""}
                  </td>
                  <td>{board.errorDetail ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p>None.</p>
      )}
      <h3>Warnings ({count(data.warnings.length)})</h3>
      {data.warnings.length > 0 ? (
        <ul>
          {data.warnings.map((item) => (
            <li key={`${item.ats} ${item.token}`}>
              {item.company} ({item.ats} {item.token}): {item.warnings.join("; ")}
            </li>
          ))}
        </ul>
      ) : (
        <p>None.</p>
      )}
    </section>
  );
}
