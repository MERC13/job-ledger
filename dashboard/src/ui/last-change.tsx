// The job whose stage was set last, so that a wrong choice can be put right
// though the job has left the list it was chosen in.

import type { TrackedPosting } from "../data/types";
import { postingPath } from "../rules/format";
import Link from "./link";
import { StageSelect } from "./stage-select";

export function LastChange({ change }: { change: TrackedPosting | null }) {
  if (change === null) {
    return null;
  }
  return (
    <div className="last-change">
      <span>
        Last change:{" "}
        {change.outside ? (
          change.title
        ) : (
          <Link href={postingPath(change.postingId)}>{change.title}</Link>
        )}
        , {change.company}
      </span>
      <StageSelect
        postingId={change.postingId}
        stage={change.stage}
        appliedOn={change.appliedOn}
        title={change.title}
      />
    </div>
  );
}
