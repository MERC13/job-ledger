// The stage of a job: the owner's menu, or only its name for a visitor
// (SPEC.md, A144).

import { stageLabel } from "../rules/stages";
import { Tag } from "./parts";
import { StageControl } from "./stage-control";
import type { TrackedJob } from "./use-save-stage";

export function StageOf({ owner, job }: { owner: boolean; job: TrackedJob }) {
  if (owner) {
    return <StageControl {...job} />;
  }
  return job.stage === "cleared" ? null : <Tag>{stageLabel(job.stage)}</Tag>;
}
