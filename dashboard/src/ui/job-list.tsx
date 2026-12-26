// The jobs to apply to: the points in the margin, Claude's two estimates with
// why, and the controls that track the job. A match was read and rated; a job
// of the public list has a rough score at most (SPEC.md, A140 and A141).

import type { ReactNode } from "react";

import type { TrackedPosting } from "../data/applications";
import type { Notes } from "../data/notes";
import type { ListedJob, RoughScore } from "../data/public-list";
import type { Rating } from "../data/ratings";
import { postingPath, shortDay } from "../rules/format";
import type { Job, MatchJob } from "../rules/one-list";
import { address } from "../rules/outside";
import { ageText, pointsOf } from "../rules/priority";
import { placesText, titleHref } from "../rules/public-list";
import { appliedAt } from "../rules/same-job";
import { AppliedHere, JobEntry } from "./job-entry";
import Link from "./link";
import { NoteOf } from "./note";
import { JobTags, Tag } from "./parts";
import { StageOf } from "./stage";

/** Why the chance is what it is speaks of the owner's gaps, so only the owner reads it (A144). */
export function Scores({ rating, owner }: { rating: Rating; owner: boolean }) {
  const scores = [
    { name: "Experience", score: rating.experience, why: rating.experienceReason },
    { name: "Your chance", score: rating.chance, why: owner ? rating.chanceReason : null },
  ];
  return (
    <dl className="scores">
      {scores.map(({ name, score, why }) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd className="score">{score} of 5</dd>
          {why !== null ? <dd className="why">{why}</dd> : null}
        </div>
      ))}
    </dl>
  );
}

/** The two scores of a job whose posting nobody read, with one reason for both, for the owner. */
function RoughScores({ rough, owner }: { rough: RoughScore | null; owner: boolean }) {
  if (rough === null) {
    return <span className="quiet">Not scored yet</span>;
  }
  if (!rough.fits) {
    return <span className="quiet">Not one of your kinds of role: {rough.reason}</span>;
  }
  return (
    <dl className="scores">
      <div>
        <dt>Experience</dt>
        <dd className="score">{rough.experience} of 5</dd>
      </div>
      <div>
        <dt>Your chance</dt>
        <dd className="score">{rough.chance} of 5</dd>
      </div>
      {owner ? (
        <div>
          <dt>Why</dt>
          <dd className="why">{rough.reason}</dd>
        </div>
      ) : null}
    </dl>
  );
}

/** A job of the public list, here and on the list's own page. */
export function ListedEntry({
  owner,
  job,
  margin,
  tags,
  notes,
  note,
}: {
  /** False for a visitor, who sees no controls. */
  owner: boolean;
  job: ListedJob;
  margin: ReactNode;
  tags?: ReactNode;
  notes: ReactNode;
  /** The owner's own note. */
  note: string | null;
}) {
  return (
    <JobEntry
      margin={margin}
      title={job.title}
      href={job.held ? postingPath(job.postingId) : null}
      company={job.company}
      place={placesText(job.locations)}
      allPlaces={job.locations.join("; ")}
      tags={
        <>
          {job.preferredLocation ? <Tag kind="good">preferred place</Tag> : null}
          {job.rough?.fits === true ? (
            <Tag title="From the title, the company and the list's section alone: nobody has read the posting">
              Rough score
            </Tag>
          ) : null}
          {tags}
        </>
      }
      notes={
        <>
          {notes}
          <NoteOf owner={owner} job={{ ...job, note }} />
        </>
      }
      apply={{ href: address(job.url), text: "Apply", main: true }}
      controls={<StageOf owner={owner} job={toTrack(job)} />}
    >
      <RoughScores rough={job.rough} owner={owner} />
    </JobEntry>
  );
}

function MatchEntry({
  owner,
  job,
  margin,
  notes,
  note,
}: {
  owner: boolean;
  job: MatchJob;
  margin: ReactNode;
  notes: ReactNode;
  note: string | null;
}) {
  return (
    <JobEntry
      margin={margin}
      title={job.title}
      href={postingPath(job.postingId)}
      company={job.company}
      place={job.location}
      tags={<JobTags job={job} />}
      notes={
        <>
          {notes}
          <NoteOf owner={owner} job={{ ...job, note }} />
        </>
      }
      apply={{ href: job.applyUrl ?? job.url, text: "Apply", main: true }}
      controls={<StageOf owner={owner} job={toTrack(job)} />}
    >
      {job.rating !== null ? (
        <Scores rating={job.rating} owner={owner} />
      ) : (
        <span className="quiet">Not rated yet</span>
      )}
    </JobEntry>
  );
}

/** What the browser needs of a job to set its stage; one still to apply to has no day. */
function toTrack({ postingId, stage, title, company }: MatchJob | ListedJob) {
  return { postingId, stage, appliedOn: null, title, company };
}

function PointsMargin({ job, now }: { job: Job; now: Date }) {
  const points = pointsOf(job, now);
  const parts =
    `experience ${points.experience} + chance ${points.chance} + recent ${points.recent}` +
    ` + preferred place ${points.preferred}` +
    (points.rough > 0 ? ` - rough score ${points.rough}` : "");
  return (
    <>
      <strong title={parts}>
        {points.total}
        <span className="unseen"> points,</span>
      </strong>
      <span title={shortDay(job.postedAt, now)}>{ageText(job.postedAt, now)}</span>
    </>
  );
}

export function JobList({
  owner,
  jobs,
  applied,
  notes,
  now,
}: {
  owner: boolean;
  jobs: Job[];
  /** Every job applied to, at any company. */
  applied: TrackedPosting[];
  /** The owner's notes, which only the owner sees. */
  notes: Notes;
  now: Date;
}) {
  const at = appliedAt(applied);
  return (
    <ul className="ledger">
      {jobs.map((job) => {
        const margin = <PointsMargin job={job} now={now} />;
        const here = <AppliedHere applications={at(job.company)} now={now} />;
        const note = notes.get(job.postingId) ?? null;
        return (
          <li key={job.postingId} className="entry">
            {job.source === "match" ? (
              <MatchEntry owner={owner} job={job} margin={margin} notes={here} note={note} />
            ) : (
              <ListedEntry
                owner={owner}
                job={job}
                margin={margin}
                note={note}
                notes={
                  <>
                    {here}
                    {job.times > 1 ? (
                      <p>
                        The list has this role <Link href={titleHref(job.title)}>{job.times} times</Link>
                      </p>
                    ) : null}
                  </>
                }
              />
            )}
          </li>
        );
      })}
    </ul>
  );
}
