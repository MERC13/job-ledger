// The table of matches to apply to: what the job is, how old the posting is,
// Claude's two estimates with their reasons, and the menu that tracks it.

import type { OpenMatch, Rating, TrackedPosting } from "../data/types";
import { postingPath, utcDate } from "../rules/format";
import { appliedAt } from "../rules/outside";
import { ageText, pointsOf } from "../rules/priority";
import { stageLabel } from "../rules/stages";
import Link from "./link";
import { ExternalLink, Tag } from "./parts";
import { StageSelect } from "./stage-select";

export function Score({ score, reason }: { score: number; reason: string }) {
  return (
    <>
      <strong className="score">{score}/5</strong> <span className="why">{reason}</span>
    </>
  );
}

function RatingCells({ rating }: { rating: Rating | null }) {
  if (rating === null) {
    return (
      <td colSpan={2} className="quiet">
        Not rated yet
      </td>
    );
  }
  return (
    <>
      <td>
        <Score score={rating.experience} reason={rating.experienceReason} />
      </td>
      <td>
        <Score score={rating.chance} reason={rating.chanceReason} />
      </td>
    </>
  );
}

/** The owner's other applications to the same company, so none is sent twice by mistake. */
export function AppliedHere({ applications }: { applications: TrackedPosting[] }) {
  const [latest, ...others] = applications;
  if (latest === undefined) {
    return null;
  }
  const details = [latest.appliedOn, latest.stage === "applied" ? null : stageLabel(latest.stage)];
  const text = details.filter((part) => part !== null).join(", ");
  return (
    <div className="applied-here">
      You applied here: {latest.title}
      {text !== "" ? ` (${text})` : ""}
      {others.length > 0 ? (
        <>
          {" "}
          and <Link href="/applications">{others.length} more</Link>
        </>
      ) : null}
    </div>
  );
}

export function MatchTable({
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
    <div className="scroll">
      <table className="matches">
        <thead>
          <tr>
            <th>Job</th>
            <th>Apply and track</th>
            <th>Posted</th>
            <th>Experience</th>
            <th>Your chance</th>
            <th>Points</th>
          </tr>
        </thead>
        <tbody>
          {matches.map((match) => {
            const points = pointsOf(match, now);
            return (
              <tr key={match.postingId}>
                <td>
                  <Link href={postingPath(match.postingId)}>{match.title}</Link>
                  <div>
                    {match.company}
                    {match.location !== null ? (
                      <span className="quiet">, {match.location}</span>
                    ) : null}
                  </div>
                  {match.preferredLocation ? <Tag kind="good">preferred location</Tag> : null}
                  {match.termNotStated ? <Tag kind="warn">term not stated</Tag> : null}
                  {match.notPubliclyListed ? <Tag kind="warn">not publicly listed</Tag> : null}
                  <AppliedHere applications={at(match.company)} />
                </td>
                <td>
                  <p className="apply">
                    <ExternalLink href={match.applyUrl ?? match.url}>Apply</ExternalLink>
                  </p>
                  <StageSelect
                    postingId={match.postingId}
                    stage={match.stage}
                    appliedOn={null}
                    title={match.title}
                  />
                </td>
                <td className="nowrap" title={utcDate(match.postedAt)}>
                  {ageText(match.postedAt, now)}
                </td>
                <RatingCells rating={match.rating} />
                <td
                  className="sum"
                  title={`experience ${points.experience} + chance ${points.chance} + recent ${points.recent} + preferred location ${points.preferred}`}
                >
                  {points.total}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
