// The table of matches to apply to: what the job is, how old the posting is,
// Claude's two estimates with their reasons, and the menu that tracks it.

import type { OpenMatch, Rating } from "../data/types";
import { postingPath, utcDate } from "../rules/format";
import { ageText, pointsOf } from "../rules/priority";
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

export function MatchTable({ matches, now }: { matches: OpenMatch[]; now: Date }) {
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
