"use client";

// Saving a job's stage or its day from the browser: shown at once, put back
// with a message if the save fails, and offered for Undo when it is stored.

import { useOptimistic, useState, useTransition } from "react";

import { saveStage } from "../app/actions";
import { stateOf, type Stage, type StageResult, type StageState } from "../rules/stages";
import { useSavedNotice } from "./saved-notice";

const NO_ANSWER: StageResult = {
  saved: false,
  message: "Not saved: the site did not answer. Try again.",
};

/** Today's date where the browser is, as the day an application was sent. */
export function localDay(): string {
  const now = new Date();
  const two = (value: number) => String(value).padStart(2, "0");
  return `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
}

export interface TrackedJob extends StageState {
  postingId: string;
  title: string;
  company: string;
}

/** A job by its title and company: many companies have a "Software Engineer Intern". */
export function nameOf({ title, company }: Pick<TrackedJob, "title" | "company">): string {
  return `${title}, ${company}`;
}

export function useSaveStage(job: TrackedJob) {
  const { postingId, stage, appliedOn } = job;
  const [pending, startTransition] = useTransition();
  const [shown, show] = useOptimistic<StageState>({ stage, appliedOn });
  const [problem, setProblem] = useState<string | null>(null);
  const notify = useSavedNotice();

  /** "day" is the day of the application, for the stage "applied" only. */
  function save(next: Stage, day: string | null): void {
    setProblem(null);
    startTransition(async () => {
      show(stateOf(next, next === "applied" ? day : appliedOn));
      // Nothing is known here about why a call got no answer.
      const result = await saveStage({ postingId, stage: next, appliedOn: day }).catch(() => NO_ANSWER);
      if (result.saved) {
        // What the database had, not this page: it can be older than that.
        notify({ postingId, name: nameOf(job), before: result.before, after: result.after });
      } else {
        setProblem(result.message);
      }
    });
  }

  return { pending, shown, problem, save };
}
