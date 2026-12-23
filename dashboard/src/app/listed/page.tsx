import { openSource } from "../../data/open";
import type { ListedJob, ListedPage as ListedData } from "../../data/types";
import { count, postingPath, utcDate, utcTime } from "../../rules/format";
import {
  KINDS,
  listedHref,
  parseListedQuery,
  placesText,
  SECTIONS,
  type ListedQuery,
} from "../../rules/listed";
import { address, appliedAt } from "../../rules/outside";
import { MAX_QUERY_LENGTH, type SearchParams } from "../../rules/params";
import { ageText } from "../../rules/priority";
import { LastChange } from "../../ui/last-change";
import Link from "../../ui/link";
import { AppliedHere } from "../../ui/matches";
import { ExternalLink, NotReady, Pager, Tag } from "../../ui/parts";
import { StageSelect } from "../../ui/stage-select";

export const dynamic = "force-dynamic";

function Sections({ query, data }: { query: ListedQuery; data: ListedData }) {
  const counts = new Map(data.counts.map((each) => [each.kind, each.count]));
  const sections = SECTIONS.map((section) => ({
    ...section,
    jobs: section.kinds.reduce((sum, kind) => sum + (counts.get(kind) ?? 0), 0),
  }));
  return (
    <nav className="choices" aria-label="Which jobs">
      {sections
        .filter((section) => section.jobs > 0 || section.key === query.section)
        .map((section) => (
          <Link
            key={section.key}
            href={listedHref({ ...query, section: section.key })}
            aria-current={section.key === query.section ? "true" : undefined}
          >
            {section.title} ({count(section.jobs)})
          </Link>
        ))}
    </nav>
  );
}

function JobTable({ data, query, now }: { data: ListedData; query: ListedQuery; now: Date }) {
  const at = appliedAt(data.applied);
  const row = (job: ListedJob) => (
    <tr key={job.postingId}>
      <td>
        {job.held ? <Link href={postingPath(job.postingId)}>{job.title}</Link> : job.title}
        <div>
          {job.company}
          {job.locations.length > 0 ? (
            <span className="quiet" title={job.locations.join("; ")}>
              , {placesText(job.locations)}
            </span>
          ) : null}
        </div>
        {job.preferredLocation ? <Tag kind="good">preferred location</Tag> : null}
        {query.kinds.length > 1 ? <Tag>{KINDS[job.kind]}</Tag> : null}
        <AppliedHere applications={at(job.company)} />
      </td>
      <td>
        <p className="apply">
          <ExternalLink href={address(job.url)}>Apply</ExternalLink>
        </p>
        <StageSelect
          postingId={job.postingId}
          stage={job.stage}
          appliedOn={null}
          title={job.title}
        />
      </td>
      <td className="nowrap" title={utcDate(job.postedAt)}>
        {ageText(job.postedAt, now)}
      </td>
    </tr>
  );
  return (
    <div className="scroll">
      <table className="matches">
        <thead>
          <tr>
            <th>Job</th>
            <th>Apply and track</th>
            <th>Posted</th>
          </tr>
        </thead>
        <tbody>{data.rows.map(row)}</tbody>
      </table>
    </div>
  );
}

export default async function ListedPage({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return <NotReady {...opened} />;
  }
  const query = parseListedQuery(await searchParams);
  const now = new Date();
  const data = await opened.source.listed(query, now);

  if (data.readAt === null) {
    return (
      <>
        <h1>Simplify list</h1>
        <p>Nothing yet. The next daily run reads the list and fills this page.</p>
      </>
    );
  }
  return (
    <>
      <h1>Simplify list</h1>
      <p className="quiet">
        The internships of Simplify&apos;s GitHub list that suit your season, degree and country,
        the newest first, last read {utcTime(data.readAt)}. Left out: jobs you applied to or put
        aside, and jobs this tool judged itself, which are on <Link href="/">Today</Link> when they
        match. Claude has not
        read these, so they have no scores.
      </p>
      <LastChange change={data.lastChange} />
      <Sections query={query} data={data} />
      <form className="filters" method="get" action="/listed">
        {query.section !== "main" ? (
          <input type="hidden" name="section" value={query.section} />
        ) : null}
        <label>
          Search{" "}
          <input
            type="search"
            name="q"
            defaultValue={query.q ?? ""}
            maxLength={MAX_QUERY_LENGTH}
            placeholder="company, role or place"
          />
        </label>
        <label>
          <input
            type="checkbox"
            name="preferred"
            value="1"
            defaultChecked={query.preferredOnly}
          />{" "}
          preferred places only
        </label>
        <button type="submit">Show</button>
        <Link href="/listed">Clear</Link>
      </form>
      {data.rows.length > 0 ? (
        <JobTable data={data} query={query} now={now} />
      ) : (
        <p>No jobs here.</p>
      )}
      <Pager
        page={data.page}
        pages={Math.max(1, Math.ceil(data.total / data.pageSize))}
        hrefFor={(target) => listedHref(query, target)}
      />
    </>
  );
}
