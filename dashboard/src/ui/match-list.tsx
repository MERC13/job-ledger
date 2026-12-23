// The matches to apply to: the score in the margin, Claude's two estimates
// with their reasons, and the controls that track the job.

import type { TrackedPosting } from "../data/applications";
import type { Rating } from "../data/ratings";
import type { OpenMatch } from "../data/today";
import { postingPath, shortDay } from "../rules/format";
import { ageText, pointsOf } from "../rules/priority";
import { appliedAt } from "../rules/same-job";
import { AppliedHere, JobEntry } from "./job-entry";
import { JobTags } from "./parts";
import { StageControl } from "./stage-control";

export function Scores({ rating }: { rating: Rating }) {
  const scores = [
    { name: "Experience", score: rating.experience, why: rating.experienceReason },
    { name: "Your chance", score: rating.chance, why: rating.chanceReason },
  ];
  return (
    <dl className="scores">
      {scores.map(({ name, score, why }) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd className="score">{score} of 5</dd>
          <dd className="why">{why}</dd>
        </div>
      ))}
    </dl>
  );
}

export function MatchList({
  matches,
  applied,
  now,
}: {
  matches: OpenMatch[];
  /** Every job applied to, at any company. */
  applied: TrackedPosting[];
  now: Date;
}) {
  const at = appliedAt(applied);
  return (
    <ul className="ledger">
      {matches.map((match) => {
        const points = pointsOf(match, now);
        return (
          <li key={match.postingId} className="entry">
            <JobEntry
              margin={
                <>
                  <strong
                    title={`experience ${points.experience} + chance ${points.chance} + recent ${points.recent} + preferred place ${points.preferred}`}
                  >
                    {points.total}
                    <span className="unseen"> points,</span>
                  </strong>
                  <span title={shortDay(match.postedAt, now)}>{ageText(match.postedAt, now)}</span>
                </>
              }
              title={match.title}
              href={postingPath(match.postingId)}
              company={match.company}
              place={match.location}
              tags={<JobTags job={match} />}
              notes={<AppliedHere applications={at(match.company)} now={now} />}
              apply={{ href: match.applyUrl ?? match.url, text: "Apply", main: true }}
              controls={
                <StageControl
                  postingId={match.postingId}
                  stage={match.stage}
                  appliedOn={null}
                  title={match.title}
                  company={match.company}
                />
              }
            >
              {match.rating !== null ? (
                <Scores rating={match.rating} />
              ) : (
                <span className="quiet">Not rated yet</span>
              )}
            </JobEntry>
          </li>
        );
      })}
    </ul>
  );
}
