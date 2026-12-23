// What the notice of a saved change says, and what is left of it after an
// Undo (SPEC.md, A138). An Undo can end after the owner changed another job:
// the newer notice, with its own Undo, then stays.

import { shortDay } from "./format";
import { stageLabel, undoSteps, type SavedChange, type StageResult, type StageState } from "./stages";

export interface NamedChange extends SavedChange {
  /** The job's title and company. */
  name: string;
}

export interface Notice {
  message: string;
  /** The change that Undo puts back; null when there is none to put back. */
  change: NamedChange | null;
}

const NO_ANSWER = "the site did not answer. Try again.";

function stateText({ stage, appliedOn }: StageState, now: Date): string {
  const day = stage === "applied" && appliedOn !== null ? `, ${shortDay(appliedOn, now)}` : "";
  return `${stageLabel(stage)}${day}`;
}

export function savedNotice(change: NamedChange, now: Date): Notice {
  return {
    message: `${change.name}: ${stateText(change.after, now)}.`,
    change: undoSteps(change.before, change.after).length > 0 ? change : null,
  };
}

/** The notice after undoing "change" gave "result", or no answer at all. */
export function afterUndo(
  shown: Notice | null,
  change: NamedChange,
  result: StageResult | null,
  now: Date,
): Notice | null {
  const isShown = shown?.change === change;
  if (result?.saved === true) {
    const message = `Undone. ${change.name}: ${stateText(result.after, now)}.`;
    return isShown || shown === null ? { message, change: null } : shown;
  }
  const failure = `${change.name}: not undone, ${result?.message ?? NO_ANSWER}`;
  return isShown || shown === null
    ? { message: failure, change }
    : { ...shown, message: `${shown.message} ${failure}` };
}
