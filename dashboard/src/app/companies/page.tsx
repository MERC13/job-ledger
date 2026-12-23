import type { Coverage } from "../../data/coverage";
import { openSource } from "../../data/open";
import { count } from "../../rules/format";
import { label } from "../../rules/labels";
import { first, parseDay, type SearchParams } from "../../rules/params";
import { addDays } from "../../rules/schedule";
import Link from "../../ui/link";
import { NotReady, RunLine, Tag } from "../../ui/parts";

export const dynamic = "force-dynamic";
export const metadata = { title: "Companies" };

const STATE_TAG: Record<Coverage, string> = {
  covered: "good",
  partial: "warn",
  not_read: "bad",
  not_covered: "plain",
};

export default async function CompaniesPage({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return <NotReady {...opened} />;
  }
  const asked = parseDay(first((await searchParams).day));
  const data = await opened.source.companies(asked);

  if (data.day === null) {
    return (
      <>
        <h1>Companies</h1>
        <p>No complete run is stored.</p>
      </>
    );
  }
  const totals = new Map<Coverage, number>();
  for (const company of data.companies) {
    totals.set(company.coverage, (totals.get(company.coverage) ?? 0) + 1);
  }
  const previous = addDays(data.day, -1);
  const next = addDays(data.day, 1);

  return (
    <>
      <h1>Companies on {data.day}</h1>
      <nav className="days" aria-label="Days">
        <Link href={`/companies?day=${previous}`}>Day before ({previous})</Link>
        {data.latestDay !== null && data.day !== data.latestDay ? (
          <Link href={`/companies?day=${data.latestDay}`}>newest ({data.latestDay})</Link>
        ) : null}
        <Link href={`/companies?day=${next}`}>Day after ({next})</Link>
      </nav>
      {data.run === null ? (
        <p>No complete run finished on {data.day}.</p>
      ) : (
        <>
          <p>
            From the day&apos;s last complete run: <RunLine run={data.run} />.
          </p>
          <p>
            {(["not_read", "partial", "not_covered", "covered"] as Coverage[])
              .map((state) => `${label(state)} ${count(totals.get(state) ?? 0)}`)
              .join(", ")}
            ; {count(data.companies.length)} companies in all.
          </p>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Company</th>
                  <th>State</th>
                  <th>Boards</th>
                  <th>Checked</th>
                  <th>Recently read</th>
                  <th>Failed</th>
                  <th>Skipped</th>
                  <th>Not covered</th>
                </tr>
              </thead>
              <tbody>
                {data.companies.map((company) => (
                  <tr key={company.companyId}>
                    <td>{company.name}</td>
                    <td>
                      <Tag kind={STATE_TAG[company.coverage]}>{label(company.coverage)}</Tag>
                    </td>
                    <td>{count(company.boardsListed)}</td>
                    <td>{count(company.boardsChecked)}</td>
                    <td>{count(company.boardsRecent)}</td>
                    <td>{count(company.boardsFailed)}</td>
                    <td>{count(company.boardsSkipped)}</td>
                    <td>{count(company.boardsNotCovered)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}
