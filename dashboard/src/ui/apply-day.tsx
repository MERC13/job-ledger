"use client";

// The day of an application, which opens a date field when it is pressed. It is
// saved on Enter or on leaving the field; Escape leaves it as it was.

import { useState } from "react";

import { shortDay } from "../rules/format";
import { localDay, nameOf, useSaveStage, type TrackedJob } from "./use-save-stage";

export function ApplyDay({ job, now }: { job: TrackedJob; now: Date }) {
  const { shown, problem, save } = useSaveStage(job);
  /** The day the field was opened with, "" when none was known; null when it is closed. */
  const [opened, setOpened] = useState<string | null>(null);
  const text = shown.appliedOn === null ? "Add day" : shortDay(shown.appliedOn, now);
  return (
    <span className="apply-day">
      <button
        type="button"
        className="plain"
        title="Change the day you applied"
        aria-label={`${text}: change the day you applied to ${nameOf(job)}`}
        onClick={() => setOpened(shown.appliedOn ?? "")}
      >
        {text}
      </button>
      {opened !== null ? (
        <input
          type="date"
          autoFocus
          aria-label={`The day you applied to ${nameOf(job)}`}
          defaultValue={opened}
          max={localDay()}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.currentTarget.value = "";
            }
            if (event.key === "Enter" || event.key === "Escape") {
              event.currentTarget.blur();
            }
          }}
          onBlur={(event) => {
            const day = event.target.value;
            setOpened(null);
            if (day !== "" && day !== opened) {
              save("applied", day);
            }
          }}
        />
      ) : null}
      {problem !== null ? (
        <span className="problem" role="alert">
          {problem}
        </span>
      ) : null}
    </span>
  );
}
