// What the run spent on Claude, and what it decided (SPEC.md, 6.5).

import { WINDOW_DAYS, type ReceiptsData } from "../../data/receipts";
import { count, short, usd, utcDate, utcTime } from "../../rules/format";
import { label } from "../../rules/labels";
import Link from "../../ui/link";

// Figures of sections 6.1 and 6.5 that only GitHub holds (A84).
const NOT_COMPUTED_HERE = [
  "The monthly budget, the matching share and the run cap: GitHub variables, which this site cannot read.",
  "The date the prices were checked, the token counts requested and the tokens per call: in the run's report on GitHub.",
  "Postings logged \"not decided\" again without a new row: counted only in the run's report on GitHub.",
  "Text retention: in the run's text-retention report on GitHub.",
];

export function SpendingSection({ data }: { data: ReceiptsData }) {
  return (
    <section>
      <h2>Spending</h2>
      {data.spending.length > 0 ? (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Purpose</th><th>Calls</th><th>Open</th><th>Input</th><th>Output</th>
                <th>Cache writes</th><th>Cache reads</th><th>Cost</th><th>Refusals</th>
                <th>Cut off</th><th>Errors</th>
              </tr>
            </thead>
            <tbody>
              {data.spending.map((item) => (
                <tr key={item.purpose}>
                  <td>{label(item.purpose)}</td>
                  <td>{count(item.calls)}</td>
                  <td>{count(item.openCalls)}</td>
                  <td>{count(item.inputTokens)}</td>
                  <td>{count(item.outputTokens)}</td>
                  <td>{count(item.cacheWriteTokens)}</td>
                  <td>{count(item.cacheReadTokens)}</td>
                  <td>{usd(item.costUsd)}</td>
                  <td>{count(item.refusals)}</td>
                  <td>{count(item.cutOff)}</td>
                  <td>
                    {item.errors.length === 0
                      ? "0"
                      : item.errors.map((error) => `${label(error.kind)} ${count(error.count)}`).join(", ")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p>This run made no Claude call.</p>
      )}
      <p className="quiet">An open call counts at its reserve, as the budget counts it.</p>
      <h3>All runs</h3>
      <table className="figures">
        <tbody>
          <tr>
            <th>Last {WINDOW_DAYS} days, every purpose (since {utcTime(data.window.since)})</th>
            <td>{usd(data.window.allUsd)} in {count(data.window.calls)} calls</td>
          </tr>
          <tr>
            <th>Last {WINDOW_DAYS} days, matching</th>
            <td>{usd(data.window.matchingUsd)}</td>
          </tr>
          <tr>
            <th>Month to date (since {utcDate(data.monthToDate.since)})</th>
            <td>{usd(data.monthToDate.allUsd)}</td>
          </tr>
        </tbody>
      </table>
      <h3>Decisions written in this run</h3>
      {data.decisionsWritten.length > 0 ? (
        <ul>
          {data.decisionsWritten.map((item) => (
            <li key={`${item.outcome} ${item.decidedBy ?? ""}`}>
              {label(item.outcome)}
              {item.decidedBy !== null ? ` by ${label(item.decidedBy)}` : ""}: {count(item.count)}
            </li>
          ))}
        </ul>
      ) : (
        <p>None.</p>
      )}
      <h3>Not decided in this run, by cause</h3>
      {data.notDecided.length > 0 ? (
        <ul>
          {data.notDecided.map((item) => (
            <li key={item.cause}>
              <Link href={`/decisions?run=${data.totals.run.runId}&outcome=not_decided&cause=${item.cause}`}>
                {label(item.cause)}
              </Link>
              : {count(item.count)}
            </li>
          ))}
        </ul>
      ) : (
        <p>None.</p>
      )}
      <h3>Matcher versions used</h3>
      {data.matcherVersions.length > 0 ? (
        <ul>
          {data.matcherVersions.map((version) => (
            <li key={version.matcherVersion}>
              <code>{short(version.matcherVersion)}</code>: {version.model}, effort {version.effort},
              profile <code>{short(version.profileFingerprint)}</code>, first used{" "}
              {utcTime(version.firstUsedAt)}
            </li>
          ))}
        </ul>
      ) : (
        <p>None.</p>
      )}
      <h3>Not computed here</h3>
      <ul>
        {NOT_COMPUTED_HERE.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </section>
  );
}
