// The stages of an application (SPEC.md, A123 to A125): the words the owner
// asked for, how the Applications page groups them, and the check of what a
// browser sends. A stage is a row of job_ledger.owner_status; the codes are
// migration 0012's, and owner.STAGE_LABELS on the Python side (a test there
// compares the two).

export const STAGES = {
  cleared: "Not tracked",
  interested: "Interested",
  shortlisted: "Interested (prep packet asked for)",
  applied: "Applied",
  oa_todo: "OA TODO",
  oa_done: "OA complete",
  interview_upcoming: "Upcoming interview",
  interview_1_done: "Interview 1 complete",
  interview_2_done: "Interview 2 complete",
  interview_3_done: "Interview 3 complete",
  offer_waiting: "Waiting for offer",
  offer_given: "Offer given",
  offer_accepted: "Offer accepted",
  offer_declined: "Offer declined",
  rejected: "Rejected",
  withdrawn: "Withdrew",
  dismissed: "Not interested",
} as const;

export type Stage = keyof typeof STAGES;

const CODES = Object.keys(STAGES) as Stage[];

/** The menu's stages, in order: all but "shortlisted", which only the command-line tool sets. */
export const OFFERED: readonly Stage[] = CODES.filter((code) => code !== "shortlisted");

/** No application yet and not put aside, so still a job to apply to (owner.UNDECIDED_STAGES). */
export const TO_APPLY: readonly Stage[] = ["cleared", "interested", "shortlisted"];

export interface StageGroup {
  key: string;
  title: string;
  stages: readonly Stage[];
}

/** The Applications page's groups, the most pressing first. */
export const GROUPS: readonly StageGroup[] = [
  {
    key: "action",
    title: "Needs you",
    stages: ["offer_given", "interview_upcoming", "oa_todo"],
  },
  {
    key: "waiting",
    title: "Waiting to hear back",
    stages: [
      "offer_waiting",
      "interview_3_done",
      "interview_2_done",
      "interview_1_done",
      "oa_done",
      "applied",
    ],
  },
  { key: "interested", title: "Interested, not applied yet", stages: ["interested", "shortlisted"] },
  {
    key: "finished",
    title: "Finished",
    stages: ["offer_accepted", "offer_declined", "rejected", "withdrawn"],
  },
  { key: "dismissed", title: "Not interested", stages: ["dismissed"] },
];

export function stageLabel(stage: Stage): string {
  return STAGES[stage];
}

/** The number of a job from the owner's own list, or null when the ID is a posting's. */
export function outsideJobId(postingId: string): string | null {
  return /^outside:([1-9]\d{0,17})$/.exec(postingId)?.[1] ?? null;
}

/** The public list's ID of a job that is only on it, or null when the ID is another kind. */
export function listEntryId(postingId: string): string | null {
  return /^listed:(.{1,300})$/.exec(postingId)?.[1] ?? null;
}

/** What the browser asks to save, once checked. */
export interface StageChange {
  /** A posting's ID, "outside:N" (outsideJobId), or "listed:ID" (listEntryId). */
  postingId: string;
  stage: Stage;
  /** YYYY-MM-DD for "applied", and null for every other stage. */
  appliedOn: string | null;
}

/** What the save action answers; the message is for the owner. */
export interface SaveResult {
  saved: boolean;
  message: string | null;
}

// As owner.MAX_ID.
const MAX_ID = 1_000;
const CONTROL = /[\u0000-\u001f\u007f-\u009f]/;
const DAY_MS = 86_400_000;

/** A calendar day from 2000 on, and at most tomorrow in UTC: a browser can be a day ahead. */
export function isApplyDay(value: string, now: Date): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return false;
  }
  const at = new Date(`${value}T00:00:00Z`);
  if (Number.isNaN(at.getTime()) || at.toISOString().slice(0, 10) !== value) {
    return false;
  }
  return value >= "2000-01-01" && at.getTime() <= now.getTime() + DAY_MS;
}

/**
 * The change a browser sent, or null when any part of it is not allowed. A
 * Server Function can be called with anything, so nothing is taken on trust.
 */
export function stageChangeFrom(input: unknown, now: Date): StageChange | null {
  if (typeof input !== "object" || input === null) {
    return null;
  }
  const { postingId, stage, appliedOn } = input as Record<string, unknown>;
  if (
    typeof postingId !== "string" ||
    postingId === "" ||
    postingId.length > MAX_ID ||
    CONTROL.test(postingId)
  ) {
    return null;
  }
  const offered = OFFERED.find((code) => code === stage);
  if (offered === undefined) {
    return null;
  }
  if (offered !== "applied") {
    return appliedOn === null || appliedOn === undefined
      ? { postingId, stage: offered, appliedOn: null }
      : null;
  }
  return typeof appliedOn === "string" && isApplyDay(appliedOn, now)
    ? { postingId, stage: offered, appliedOn }
    : null;
}
