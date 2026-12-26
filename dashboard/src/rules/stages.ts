// The stages of an application (SPEC.md, A123 to A125): the words the owner
// asked for, how the Applications page groups them, and the check of what a
// browser sends. A stage is a row of job_ledger.owner_status; the codes are
// migration 0012's, and STAGE_LABELS in src/job_ledger/stages.py (a test there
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

/** Whether a job at this stage was applied to, so that it can have the day. */
export function hasApplyDay(stage: Stage): boolean {
  return stage !== "dismissed" && !TO_APPLY.includes(stage);
}

/** The menu: every offered stage, under the part of an application it belongs to. */
export const MENU: readonly { title: string; stages: readonly Stage[] }[] = [
  { title: "Before applying", stages: ["cleared", "interested", "dismissed"] },
  {
    title: "Applied",
    stages: [
      "applied",
      "oa_todo",
      "oa_done",
      "interview_upcoming",
      "interview_1_done",
      "interview_2_done",
      "interview_3_done",
      "offer_waiting",
    ],
  },
  {
    title: "Result",
    stages: ["offer_given", "offer_accepted", "offer_declined", "rejected", "withdrawn"],
  },
];

/**
 * The stages that usually come next, each a button beside the menu, so that
 * the common change takes one click. Nothing is offered where the next stage
 * is a guess: an upcoming interview can be the first or the third.
 */
const USUAL_NEXT: Partial<Record<Stage, readonly Stage[]>> = {
  cleared: ["applied", "dismissed"],
  interested: ["applied", "dismissed"],
  shortlisted: ["applied", "dismissed"],
  applied: ["oa_todo", "rejected"],
  oa_todo: ["oa_done"],
  oa_done: ["interview_upcoming", "rejected"],
  interview_1_done: ["interview_upcoming", "rejected"],
  interview_2_done: ["interview_upcoming", "rejected"],
  interview_3_done: ["offer_waiting", "rejected"],
  offer_waiting: ["offer_given", "rejected"],
  offer_given: ["offer_accepted", "offer_declined"],
};

export function usualNext(stage: Stage): readonly Stage[] {
  return USUAL_NEXT[stage] ?? [];
}

/** No application yet and not put aside, so still a job to apply to (UNDECIDED_STAGES in stages.py). */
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
  { key: "interested", title: "Interested", stages: ["interested", "shortlisted"] },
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
  /** YYYY-MM-DD for "applied", or null when the day is not known; null for every other stage. */
  appliedOn: string | null;
}

/** A job's stage, and the day it was applied to when that is known, whatever the later stage. */
export interface StageState {
  stage: Stage;
  appliedOn: string | null;
}

/** A job's state from what is stored: one still to apply to has no day, though a mistake may have left one. */
export function stateOf(stage: Stage, appliedOn: string | null): StageState {
  return { stage, appliedOn: TO_APPLY.includes(stage) ? null : appliedOn };
}

/**
 * The day to save with a new stage: only "applied" has one. A stored day is
 * kept, none is made up for an application whose day is not known, and a job
 * not applied to until now gets today.
 */
export function dayToSave(next: Stage, now: StageState, today: string): string | null {
  if (next !== "applied") {
    return null;
  }
  return now.appliedOn ?? (hasApplyDay(now.stage) ? null : today);
}

/**
 * What to save, in order, to put a job back as it was. Empty when nothing
 * changed, or that stage is not one this site can store. Taking a stage away forgets the day of the
 * application: going back from there stores the day again first, and going back
 * to a job without a day takes the stage away first.
 */
export function undoSteps(before: StageState, after: StageState): StageState[] {
  const same = before.stage === after.stage && before.appliedOn === after.appliedOn;
  if (same || !OFFERED.includes(before.stage)) {
    return [];
  }
  const back: StageState = {
    stage: before.stage,
    appliedOn: before.stage === "applied" ? before.appliedOn : null,
  };
  // Both say all there is to say about the day.
  if (before.stage === "cleared" || before.stage === "applied") {
    return [back];
  }
  if (before.appliedOn === null && after.appliedOn !== null) {
    return [{ stage: "cleared", appliedOn: null }, back];
  }
  if (before.appliedOn !== null && after.stage === "cleared") {
    return [{ stage: "applied", appliedOn: before.appliedOn }, back];
  }
  return [back];
}

/** A saved change of one job, as the notice needs it to undo it. */
export interface SavedChange {
  postingId: string;
  before: StageState;
  after: StageState;
}

/** What adding a job answers; the message is for the owner. */
export interface SaveResult {
  saved: boolean;
  message: string | null;
}

/** What saving or undoing a stage answers: the states as the database has them. */
export type StageResult =
  | { saved: true; before: StageState; after: StageState }
  | { saved: false; message: string };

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

/** Whether a browser sent the ID of a job, as any page writes it. */
export function isJobId(value: unknown): value is string {
  return typeof value === "string" && value !== "" && value.length <= MAX_ID && !CONTROL.test(value);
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
  if (!isJobId(postingId)) {
    return null;
  }
  const offered = OFFERED.find((code) => code === stage);
  if (offered === undefined) {
    return null;
  }
  // "Applied" says it when its day is not known, so that a missing day is no slip.
  if (appliedOn === null || (appliedOn === undefined && offered !== "applied")) {
    return { postingId, stage: offered, appliedOn: null };
  }
  return offered === "applied" && typeof appliedOn === "string" && isApplyDay(appliedOn, now)
    ? { postingId, stage: offered, appliedOn }
    : null;
}

/** The change to undo that a browser sent, with what to save for it, or null when a part is not allowed. */
export function stageUndoFrom(
  input: unknown,
  now: Date,
): (SavedChange & { steps: StageState[] }) | null {
  if (typeof input !== "object" || input === null) {
    return null;
  }
  const { postingId, before, after } = input as Record<string, unknown>;
  const [was, is] = [before, after].map((state) => stateFrom(state, now));
  if (typeof postingId !== "string" || was == null || is == null) {
    return null;
  }
  const steps = undoSteps(was, is);
  const allowed = steps.every((step) => stageChangeFrom({ postingId, ...step }, now) !== null);
  return steps.length > 0 && allowed ? { postingId, before: was, after: is, steps } : null;
}

function stateFrom(input: unknown, now: Date): StageState | null {
  if (typeof input !== "object" || input === null) {
    return null;
  }
  const { stage, appliedOn } = input as Record<string, unknown>;
  const known = CODES.find((code) => code === stage);
  if (known === undefined) {
    return null;
  }
  if (appliedOn === null) {
    return { stage: known, appliedOn };
  }
  return typeof appliedOn === "string" && isApplyDay(appliedOn, now) ? { stage: known, appliedOn } : null;
}
