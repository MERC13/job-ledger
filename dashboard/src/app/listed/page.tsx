import Form from "next/form";

import { ownerIsHere } from "../../data/access";
import { openSource } from "../../data/open";
import type { ListedJob, PublicListPage } from "../../data/public-list";
import { agoText, count, shortDay } from "../../rules/format";
import { MAX_QUERY_LENGTH, type SearchParams } from "../../rules/params";
import { ageText } from "../../rules/priority";
import {
  KINDS,
  LIKELY_KINDS,
  listedHref,
  parseListedQuery,
  SECTIONS,
  type ListedQuery,
} from "../../rules/public-list";
import { appliedAt } from "../../rules/same-job";
import { AppliedHere } from "../../ui/job-entry";
import { ListedEntry } from "../../ui/job-list";
import Link from "../../ui/link";
import { NotReady, Pager, Tag } from "../../ui/parts";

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

/** One choice of two, such as all places or the preferred ones. */
function Choice({
  name,
  query,
  choices,
}: {
  name: string;
  query: ListedQuery;
  choices: { title: string; change: Partial<ListedQuery>; chosen: boolean }[];
}) {
  return (
    <nav className="tabs" aria-label={name}>
      {choices.map(({ title, change, chosen }) => (
        <Link
          key={title}
          href={listedHref({ ...query, ...change })}
          aria-current={chosen ? "true" : undefined}
        >
          {title}
        </Link>
      ))}
    </nav>
  );
}

function Filters({ query }: { query: ListedQuery }) {
  const { preferredOnly, restOnly } = query;
  return (
    <div className="toolbar">
      <Form className="search" action="/listed" prefetch={false}>
        {query.section !== "main" ? (
          <input type="hidden" name="section" value={query.section} />
        ) : null}
        {preferredOnly ? <input type="hidden" name="preferred" value="1" /> : null}
        {restOnly ? <input type="hidden" name="rest" value="1" /> : null}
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
      <Choice
        name="Which places"
        query={query}
        choices={[
          { title: "All places", change: { preferredOnly: false }, chosen: !preferredOnly },
          { title: "Preferred places", change: { preferredOnly: true }, chosen: preferredOnly },
        ]}
      />
      <Choice
        name="On Apply next or not"
        query={query}
        choices={[
          { title: "All jobs", change: { restOnly: false }, chosen: !restOnly },
          { title: "Not on Apply next", change: { restOnly: true }, chosen: restOnly },
        ]}
      />
    </div>
  );
}

function Jobs({
  owner,
  data,
  query,
  now,
}: {
  owner: boolean;
  data: PublicListPage;
  query: ListedQuery;
  now: Date;
}) {
  const at = appliedAt(data.applied);
  const entry = (job: ListedJob) => (
    <li key={job.postingId} className="entry">
      <ListedEntry
        owner={owner}
        job={job}
        margin={<span title={shortDay(job.postedAt, now)}>{ageText(job.postedAt, now)}</span>}
        tags={query.kinds.length > 1 ? <Tag>{KINDS[job.kind]}</Tag> : null}
        notes={<AppliedHere applications={at(job.company)} now={now} />}
        note={data.notes.get(job.postingId) ?? null}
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
  const owner = await ownerIsHere();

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
        newest first. They are on <Link href="/">Apply next</Link> too, apart from those that do
        not look like your kinds of role. Read {agoText(data.readAt, now)}.
      </p>
      <Sections query={query} data={data} />
      <Filters query={query} />
      {data.rows.length > 0 ? (
        <Jobs owner={owner} data={data} query={query} now={now} />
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
        <summary>What is left out, and what a rough score is</summary>
        <p>
          Left out: jobs you applied to or put aside, and jobs this tool judged itself, which are on
          Apply next when they match.
        </p>
        <p>
          Nobody has read the postings here. A rough score is Claude&apos;s estimate from the
          company, the title and the list&apos;s section alone. A job not scored yet is on Apply
          next only when it is in {LIKELY_KINDS.map((kind) => KINDS[kind]).join("; ")}. Apply next
          shows a role once, however often it is here.
        </p>
      </details>
    </>
  );
}
