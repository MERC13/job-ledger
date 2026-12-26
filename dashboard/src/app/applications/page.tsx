import { ownerIsHere } from "../../data/access";
import type { TrackedPosting } from "../../data/applications";
import { openSource } from "../../data/open";
import { postingPath, shortDay } from "../../rules/format";
import { GROUPS, stageLabel } from "../../rules/stages";
import { AddJob } from "../../ui/add-job";
import { ApplyDay } from "../../ui/apply-day";
import { FilterList } from "../../ui/filter-list";
import { JobEntry, MarginDay } from "../../ui/job-entry";
import Link from "../../ui/link";
import { NotReady, Tag } from "../../ui/parts";
import { StageOf } from "../../ui/stage";

export const dynamic = "force-dynamic";
export const metadata = { title: "Applications" };

/** When the job was applied to, or else when its stage was last changed. */
function Day({ owner, job, now }: { owner: boolean; job: TrackedPosting; now: Date }) {
  const { postingId, title, company, stage, appliedOn } = job;
  if (owner && stage === "applied") {
    const control = <ApplyDay job={{ postingId, title, company, stage, appliedOn }} now={now} />;
    return <MarginDay day={control} what="applied" />;
  }
  return appliedOn !== null ? (
    <MarginDay day={shortDay(appliedOn, now)} what="applied" />
  ) : (
    <MarginDay day={shortDay(job.updatedAt, now)} what="last change" />
  );
}

function Tracked({ owner, job, now }: { owner: boolean; job: TrackedPosting; now: Date }) {
  const { postingId, title, company, stage, appliedOn } = job;
  return (
    <JobEntry
      margin={<Day owner={owner} job={job} now={now} />}
      title={title}
      href={job.outside ? null : postingPath(postingId)}
      company={company}
      place={job.location}
      tags={!job.isOpen ? <Tag>posting closed</Tag> : null}
      notes={owner && job.note !== null ? <p className="quiet">Your note: {job.note}</p> : null}
      apply={{ href: job.applyUrl ?? job.url, text: "Open", main: false }}
      controls={<StageOf owner={owner} job={{ postingId, title, company, stage, appliedOn }} />}
    />
  );
}

export default async function ApplicationsPage() {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return <NotReady {...opened} />;
  }
  const now = new Date();
  // A visitor is sent no note: not in a row, and not in the text its search reads.
  const owner = await ownerIsHere();
  const tracked = await opened.source.applications();
  const groups = GROUPS.map((group) => ({
    key: group.key,
    title: group.title,
    items: tracked
      .filter((job) => group.stages.includes(job.stage))
      .map((job) => ({
        id: job.postingId,
        text: [job.title, job.company, job.location, owner ? job.note : null, stageLabel(job.stage)].join(" "),
        row: <Tracked owner={owner} job={job} now={now} />,
      })),
  }));

  return (
    <>
      <div className="page-head">
        <h1>Applications</h1>
        {owner ? <Link href="/applications/import">Import from Simplify</Link> : null}
      </div>
      {owner ? (
        <details>
          <summary>Add a job</summary>
          <AddJob />
        </details>
      ) : null}
      {tracked.length > 0 ? (
        <>
          <p className="quiet">Each group shows its latest change first.</p>
          <FilterList groups={groups} label="Which applications" />
        </>
      ) : (
        <p>
          Nothing yet. Choose a stage next to a job on <Link href="/">Apply next</Link>, add one
          here, or import the jobs you track in Simplify.
        </p>
      )}
    </>
  );
}
