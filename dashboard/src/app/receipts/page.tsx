import { openSource } from "../../data/open";
import { utcTime } from "../../rules/format";
import { first, parseRunId, type SearchParams } from "../../rules/params";
import { NotReady, RunLine } from "../../ui/parts";
import { CoverageSection } from "./coverage";
import { MissRateSection } from "./miss-rate";
import { RevealedSection } from "./revealed";
import { SpendingSection } from "./spending";

export const dynamic = "force-dynamic";

export const metadata = { title: "Receipts" };

const RUNS_LISTED = 30;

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
          <CoverageSection data={data} />
          <RevealedSection data={data} />
          <MissRateSection data={data} />
          <SpendingSection data={data} />
        </>
      ) : null}
      <section>
        <h2>Later receipts</h2>
        <ul>
          <li>
            Matcher precision and recall: worked out from the owner&apos;s hand labels and printed by the owner&apos;s
            tool (accuracy).
          </li>
          <li>
            Prep packet receipt: each packet ends with its own, printed by the owner&apos;s tool; the daily run&apos;s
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
