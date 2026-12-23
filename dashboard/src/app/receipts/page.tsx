import { openSource } from "../../data/open";
import { WINDOW_DAYS } from "../../data/pg-source";
import type { Coverage, ReceiptsData } from "../../data/types";
import { count, percent, short, usd, utcDate, utcTime } from "../../rules/format";
import { label } from "../../rules/labels";
import { first, parseRunId, type SearchParams } from "../../rules/params";
import Link from "../../ui/link";
import { NotReady, RunLine } from "../../ui/parts";

export const dynamic = "force-dynamic";

const RUNS_LISTED = 30;
const STATES: Coverage[] = ["covered", "partial", "not_read", "not_covered"];

// Figures of sections 6.1 and 6.5 that only GitHub holds (A84).
const NOT_COMPUTED_HERE = [
  "The monthly budget, the matching share and the run cap: GitHub variables, which this site cannot read.",
  "The date the prices were checked, the token counts requested and the tokens per call: in the run's report on GitHub.",
  "Postings logged \"not decided\" again without a new row (A54): counted only in the run's report on GitHub.",
  "Text retention (A63): in the run's text-retention report on GitHub.",
];

function Sum({ parts, total, totalName }: { parts: [string, number][]; total: number; totalName: string }) {
  const sum = parts.reduce((value, [, number]) => value + number, 0);
  return (
    <p className={sum === total ? "sum" : "sum sum-off"}>
      {parts.map(([name, number]) => `${name} ${count(number)}`).join(" + ")} = {count(sum)};{" "}
      {totalName} {count(total)}
      {sum === total ? " (they agree)" : " (they differ)"}
    </p>
  );
}

function Coverage61({ data }: { data: ReceiptsData }) {
  const t = data.totals;
  const states = new Map(data.companyStates.map((item) => [item.coverage, item.count]));
  const companies = data.companyStates.reduce((sum, item) => sum + item.count, 0);
  return (
    <section>
      <h2>Daily coverage (6.1)</h2>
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

function Revealed({ data }: { data: ReceiptsData }) {
  const r = data.revealed;
  if (r === null) {
    return (
      <section>
        <h2>Boards the public list revealed</h2>
        <p>None were read in this run.</p>
      </section>
    );
  }
  return (
    <section>
      <h2>Boards the public list revealed</h2>
      <p>
        Boards that are not in the company list, read because the public list named a posting on them. They are not
        part of the coverage above. Only postings that pass the free rules are stored.
      </p>
      <table className="figures">
        <tbody>
          <tr><th>Boards to read</th><td>{count(r.boards)}</td></tr>
          <tr><th>Boards checked</th><td>{count(r.boardsChecked)}</td></tr>
          <tr><th>of which unchanged (HTTP 304)</th><td>{count(r.boardsNotModified)}</td></tr>
          <tr><th>Boards recently read</th><td>{count(r.boardsRecent)}</td></tr>
          <tr><th>Boards failed</th><td>{count(r.boardsFailed)}</td></tr>
          <tr><th>Boards skipped</th><td>{count(r.boardsSkipped)}</td></tr>
          <tr><th>Postings stored and followed</th><td>{count(r.postingsStored)}</td></tr>
          <tr><th>Not stored: the free rules reject them</th><td>{count(r.postingsNotStored)}</td></tr>
          <tr><th>New</th><td>{count(r.postingsNew)}</td></tr>
          <tr><th>Backlog</th><td>{count(r.postingsBacklog)}</td></tr>
          <tr><th>Changed</th><td>{count(r.postingsChanged)}</td></tr>
          <tr><th>Closed</th><td>{count(r.postingsClosed)}</td></tr>
          <tr><th>Reopened</th><td>{count(r.postingsReopened)}</td></tr>
        </tbody>
      </table>
      <Sum
        parts={[
          ["checked", r.boardsChecked],
          ["recently read", r.boardsRecent],
          ["failed", r.boardsFailed],
          ["skipped", r.boardsSkipped],
        ]}
        total={r.boards}
        totalName="boards to read"
      />
      <p className="quiet">The other postings of an unchanged board are not counted again.</p>
    </section>
  );
}

function Spending65({ data }: { data: ReceiptsData }) {
  return (
    <section>
      <h2>Spending (6.5)</h2>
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

function MissRate62({ data }: { data: ReceiptsData }) {
  const found = data.missRate;
  if (found === null || found.counts === null) {
    return (
      <section>
        <h2>Estimated miss rate (6.2)</h2>
        <p>
          {found === null
            ? "Not computed: this run was not compared with a public list."
            : `Not computed: the public list could not be read (${found.listError}).`}
        </p>
      </section>
    );
  }
  const { counts: c, figures: f } = found;
  return (
    <section>
      <h2>Estimated miss rate (6.2)</h2>
      {f !== null ? (
        <p>
          The feeds missed at least about {percent(f.missedByFeeds)} of the jobs in scope on the systems this tool reads
          (range {percent(f.missedByFeedsLow)} to {percent(f.missedByFeedsHigh)}). The feeds and the list are not
          independent, so the real share is probably higher; the range covers chance only.
        </p>
      ) : (
        <p>
          {found.status === "not_enough_data"
            ? `Not enough data: ${count(c.foundByBoth)} found both ways, and 7 are needed.`
            : "Not estimable: no job was found both ways."}
        </p>
      )}
      <table className="figures">
        <tbody>
          <tr><th>Found by the feeds</th><td>{count(c.foundByFeeds)}</td></tr>
          <tr><th>Found by the public list</th><td>{count(c.foundByList)}</td></tr>
          <tr><th>Found by both</th><td>{count(c.foundByBoth)}</td></tr>
          <tr><th>On the list only</th><td>{count(c.missed)}</td></tr>
          <tr><th>Boards those are on, not read</th><td>{count(c.missedBoards)}</td></tr>
          <tr><th>Left out: their board was read without them</th><td>{count(c.notOnBoard)}</td></tr>
          {f !== null ? (
            <>
              <tr>
                <th>Jobs in scope, estimated</th>
                <td>
                  {count(Math.round(f.total))} ({count(Math.round(f.totalLow))} to {count(Math.round(f.totalHigh))})
                </td>
              </tr>
              <tr><th>Missed by the feeds and the list</th><td>{percent(f.missedByBoth)}</td></tr>
            </>
          ) : null}
          <tr><th>Entries listed</th><td>{count(c.entriesListed)}</td></tr>
          <tr><th>Outside reach</th><td>{count(c.entriesOutside)}</td></tr>
          <tr><th>of which in scope</th><td>{count(c.outsideInScope)}</td></tr>
          <tr><th>Entries that could not be read</th><td>{count(c.entriesMalformed)}</td></tr>
        </tbody>
      </table>
      <Sum
        parts={[
          ["on systems read", c.entriesInReach],
          ["elsewhere", c.entriesOutside],
          ["no posting in the link", c.entriesUnlinked],
        ]}
        total={c.entriesListed}
        totalName="entries listed"
      />
      <p>
        Window: {utcTime(c.windowStart)} to {utcTime(found.computedAt)}. Jobs outside reach are not part of the estimate.
        The postings on the list only are in the database view <code>missed_postings</code>.
      </p>
    </section>
  );
}

export default async function ReceiptsPage({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return <NotReady {...opened} />;
  }
  const asked = parseRunId(first((await searchParams).run));
  const runs = await opened.source.recentRuns(RUNS_LISTED);
  // By default the newest complete run, as on Today; else the newest that finished.
  const chosen =
    runs.find((run) => run.status === "complete" || run.status === "complete_with_errors") ??
    runs.find((run) => run.finishedAt !== null);
  const runId = asked ?? chosen?.runId ?? null;
  const now = new Date();
  const data = runId === null ? null : await opened.source.receipts(runId, now);

  return (
    <>
      <h1>Receipts</h1>
      {data !== null ? (
        <p>
          <RunLine run={data.totals.run} />. Computed {utcTime(now)}.
        </p>
      ) : (
        <p>{runId === null ? "No finished run is stored." : `No run has the ID ${runId}.`}</p>
      )}
      {data !== null ? (
        <>
          <Coverage61 data={data} />
          <Revealed data={data} />
          <MissRate62 data={data} />
          <Spending65 data={data} />
        </>
      ) : null}
      <section>
        <h2>Later receipts</h2>
        <ul>
          <li>
            Matcher precision and recall (6.3): worked out from the owner&apos;s hand labels and printed by the owner&apos;s
            tool (accuracy).
          </li>
          <li>
            Prep packet receipt (6.4): each packet ends with its own, printed by the owner&apos;s tool; the daily run&apos;s
            summary on GitHub adds them up.
          </li>
        </ul>
      </section>
      <section>
        <h2>Other runs</h2>
        <ul className="runs">
          {runs.map((run) => (
            <li key={run.runId}>
              <RunLine run={run} />
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}
