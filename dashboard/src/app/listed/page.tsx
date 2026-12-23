import Form from "next/form";

import { openSource } from "../../data/open";
import type { ListedJob, PublicListPage } from "../../data/public-list";
import { agoText, count, postingPath, shortDay } from "../../rules/format";
import { address } from "../../rules/outside";
import { MAX_QUERY_LENGTH, type SearchParams } from "../../rules/params";
import { ageText } from "../../rules/priority";
import {
  KINDS,
  listedHref,
  parseListedQuery,
  placesText,
  SECTIONS,
  type ListedQuery,
} from "../../rules/public-list";
import { appliedAt } from "../../rules/same-job";
import { AppliedHere, JobEntry } from "../../ui/job-entry";
import Link from "../../ui/link";
import { NotReady, Pager, Tag } from "../../ui/parts";
import { StageControl } from "../../ui/stage-control";

export const dynamic = "force-dynamic";
export const metadata = { title: "Simplify list" };

function Sections({ query, data }: { query: ListedQuery; data: PublicListPage }) {
  const counts = new Map(data.counts.map((each) => [each.kind, each.count]));
  const sections = SECTIONS.map((section) => ({
    ...section,
    jobs: section.kinds.reduce((sum, kind) => sum + (counts.get(kind) ?? 0), 0),
  }));
  return (
    <nav className="tabs" aria-label="Which jobs">
      {sections
        .filter((section) => section.jobs > 0 || section.key === query.section)
        .map((section) => (
          <Link
            key={section.key}
            href={listedHref({ ...query, section: section.key })}
            aria-current={section.key === query.section ? "true" : undefined}
          >
            {section.title} <span className="number">{count(section.jobs)}</span>
          </Link>
        ))}
    </nav>
  );
}

function Filters({ query }: { query: ListedQuery }) {
  const places = [
    { title: "All places", preferredOnly: false },
    { title: "Preferred places", preferredOnly: true },
  ];
  return (
    <div className="toolbar">
      <Form className="search" action="/listed" prefetch={false}>
        {query.section !== "main" ? (
          <input type="hidden" name="section" value={query.section} />
        ) : null}
        {query.preferredOnly ? <input type="hidden" name="preferred" value="1" /> : null}
        <input
          key={query.q}
          type="search"
          name="q"
          aria-label="Search the list"
          defaultValue={query.q ?? ""}
          maxLength={MAX_QUERY_LENGTH}
          placeholder="company, role or place"
        />
        <button type="submit">Search</button>
        {query.q !== null ? <Link href={listedHref({ ...query, q: null })}>Clear</Link> : null}
      </Form>
      <nav className="tabs" aria-label="Which places">
        {places.map((each) => (
          <Link
            key={each.title}
            href={listedHref({ ...query, preferredOnly: each.preferredOnly })}
            aria-current={each.preferredOnly === query.preferredOnly ? "true" : undefined}
          >
            {each.title}
          </Link>
        ))}
      </nav>
    </div>
  );
}

function Jobs({ data, query, now }: { data: PublicListPage; query: ListedQuery; now: Date }) {
  const at = appliedAt(data.applied);
  const entry = (job: ListedJob) => (
    <li key={job.postingId} className="entry">
      <JobEntry
        margin={<span title={shortDay(job.postedAt, now)}>{ageText(job.postedAt, now)}</span>}
        title={job.title}
        href={job.held ? postingPath(job.postingId) : null}
        company={job.company}
        place={placesText(job.locations)}
        allPlaces={job.locations.join("; ")}
        tags={
          <>
            {job.preferredLocation ? <Tag kind="good">preferred place</Tag> : null}
            {query.kinds.length > 1 ? <Tag>{KINDS[job.kind]}</Tag> : null}
          </>
        }
        notes={<AppliedHere applications={at(job.company)} now={now} />}
        apply={{ href: address(job.url), text: "Apply", main: true }}
        controls={
          <StageControl
            postingId={job.postingId}
            stage={job.stage}
            appliedOn={null}
            title={job.title}
            company={job.company}
          />
        }
      />
    </li>
  );
  return <ul className="ledger">{data.rows.map(entry)}</ul>;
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
  const data = await opened.source.publicList(query);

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
      <p>
        Internships from Simplify&apos;s GitHub list that suit your season, degree and country, the
        newest first. Read {agoText(data.readAt, now)}.
      </p>
      <Sections query={query} data={data} />
      <Filters query={query} />
      {data.rows.length > 0 ? (
        <Jobs data={data} query={query} now={now} />
      ) : (
        <p>
          No jobs here. <Link href="/listed">Show the whole list</Link>.
        </p>
      )}
      <Pager
        page={data.page}
        pages={Math.max(1, Math.ceil(data.total / data.pageSize))}
        hrefFor={(target) => listedHref(query, target)}
      />
      <details>
        <summary>What is left out</summary>
        <p>
          Jobs you applied to or put aside, and jobs this tool judged itself, which are on{" "}
          <Link href="/">Apply next</Link> when they match. Claude has not read the jobs here, so
          they have no scores.
        </p>
      </details>
    </>
  );
}
