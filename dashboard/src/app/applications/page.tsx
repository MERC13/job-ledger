import { openSource } from "../../data/open";
import type { TrackedPosting } from "../../data/types";
import { count, postingPath, utcDate } from "../../rules/format";
import { GROUPS } from "../../rules/stages";
import { AddJob } from "../../ui/add-job";
import Link from "../../ui/link";
import { ExternalLink, NotReady, Tag } from "../../ui/parts";
import { StageSelect } from "../../ui/stage-select";

export const dynamic = "force-dynamic";

function TrackedTable({ postings }: { postings: TrackedPosting[] }) {
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            <th>Job</th>
            <th>Stage</th>
            <th>Applied</th>
            <th>Last change</th>
            <th>Links</th>
          </tr>
        </thead>
        <tbody>
          {postings.map((posting) => (
            <tr key={posting.postingId}>
              <td>
                {posting.outside ? (
                  posting.title
                ) : (
                  <Link href={postingPath(posting.postingId)}>{posting.title}</Link>
                )}
                <div>
                  {posting.company}
                  {posting.location !== null ? (
                    <span className="quiet">, {posting.location}</span>
                  ) : null}
                </div>
                {!posting.isOpen ? <Tag>posting closed</Tag> : null}
                {posting.note !== null ? <div className="quiet">Note: {posting.note}</div> : null}
              </td>
              <td>
                <StageSelect
                  postingId={posting.postingId}
                  stage={posting.stage}
                  appliedOn={posting.appliedOn}
                  title={posting.title}
                />
              </td>
              <td className="nowrap">{posting.appliedOn ?? ""}</td>
              <td className="nowrap">{utcDate(posting.updatedAt)}</td>
              <td className="nowrap">
                <ExternalLink href={posting.applyUrl ?? posting.url}>
                  {posting.outside ? "Job page" : "Apply page"}
                </ExternalLink>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default async function ApplicationsPage() {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return <NotReady {...opened} />;
  }
  const tracked = await opened.source.applications();

  return (
    <>
      <h1>Applications</h1>
      <p className="quiet">
        Every job you gave a stage, the latest change first in each group. A new stage is saved as
        soon as you choose it; &quot;Not tracked&quot; takes a job off this page.
      </p>
      <details className="add-job">
        <summary>Add a job</summary>
        <AddJob />
      </details>
      <p>
        <Link href="/applications/import">Import from Simplify</Link>
      </p>
      {tracked.length === 0 ? (
        <p>
          Nothing yet. Choose a stage next to a job on <Link href="/">Today</Link> or the{" "}
          <Link href="/listed">Simplify list</Link>, add one here, or import the jobs you track in
          Simplify.
        </p>
      ) : null}
      {GROUPS.map((group) => {
        const postings = tracked.filter((posting) => group.stages.includes(posting.stage));
        if (postings.length === 0) {
          return null;
        }
        const title = `${group.title} (${count(postings.length)})`;
        return group.key === "dismissed" ? (
          <details key={group.key}>
            <summary>{title}</summary>
            <TrackedTable postings={postings} />
          </details>
        ) : (
          <section key={group.key}>
            <h2>{title}</h2>
            <TrackedTable postings={postings} />
          </section>
        );
      })}
    </>
  );
}
