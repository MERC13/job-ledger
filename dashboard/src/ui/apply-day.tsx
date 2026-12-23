"use client";

// The day of an application, which opens a date field when it is pressed. It is
// saved on Enter or on leaving the field; Escape leaves it as it was.

import { useState } from "react";

import { localDay, nameOf, useSaveStage, type TrackedJob } from "./use-save-stage";

export function ApplyDay({ job, text }: { job: TrackedJob; /** The day as shown. */ text: string }) {
  const [open, setOpen] = useState(false);
  const { problem, save } = useSaveStage(job);
  return (
    <span className="apply-day">
      <button
        type="button"
        className="plain"
        title="Change the day you applied"
        aria-label={`${text}: change the day you applied to ${nameOf(job)}`}
        onClick={() => setOpen(true)}
      >
        {text}
      </button>
      {open ? (
        <input
          type="date"
          autoFocus
          aria-label={`The day you applied to ${nameOf(job)}`}
          defaultValue={job.appliedOn ?? ""}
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
            setOpen(false);
            if (day !== "" && day !== job.appliedOn) {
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
