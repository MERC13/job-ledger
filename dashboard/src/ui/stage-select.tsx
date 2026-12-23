"use client";

// The stage menu of one posting. It saves as soon as a stage is chosen, shows
// the choice at once, and goes back to the stored stage if the save fails.

import { useOptimistic, useState, useTransition } from "react";

import { saveStage } from "../app/actions";
import { OFFERED, stageLabel, type Stage } from "../rules/stages";

/** Today's date where the browser is, as the day an application was sent. */
export function localDay(): string {
  const now = new Date();
  const two = (value: number) => String(value).padStart(2, "0");
  return `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
}

export function StageSelect({
  postingId,
  stage,
  appliedOn,
  title,
}: {
  postingId: string;
  stage: Stage;
  /** The day the application was sent, if it is known, whatever the stage is now. */
  appliedOn: string | null;
  title: string;
}) {
  const [pending, startTransition] = useTransition();
  const [shown, show] = useOptimistic({ stage, appliedOn });
  const [problem, setProblem] = useState<string | null>(null);

  function save(next: Stage, day: string | null): void {
    setProblem(null);
    startTransition(async () => {
      show({ stage: next, appliedOn: day ?? appliedOn });
      let message: string | null = "Not saved: the site did not answer. Try again.";
      try {
        message = (await saveStage({ postingId, stage: next, appliedOn: day })).message;
      } catch {
        // The message above says it; nothing about the failure is known here.
      }
      setProblem(message);
    });
  }

  const options = OFFERED.includes(shown.stage) ? OFFERED : [shown.stage, ...OFFERED];
  return (
    <div className="stage" aria-busy={pending}>
      <select
        aria-label={`Stage of ${title}`}
        className={`stage-menu stage-${shown.stage}`}
        value={shown.stage}
        onChange={(event) => {
          const next = event.target.value as Stage;
          // Going back to "Applied" keeps the day already stored.
          save(next, next === "applied" ? (appliedOn ?? localDay()) : null);
        }}
      >
        {options.map((option) => (
          <option key={option} value={option}>
            {stageLabel(option)}
          </option>
        ))}
      </select>
      {shown.stage === "applied" ? (
        <label className="applied-on">
          on{" "}
          <input
            type="date"
            key={shown.appliedOn}
            defaultValue={shown.appliedOn ?? ""}
            max={localDay()}
            aria-label={`Day you applied to ${title}`}
            onBlur={(event) => {
              const day = event.target.value;
              if (day !== "" && day !== shown.appliedOn) {
                save("applied", day);
              }
            }}
          />
        </label>
      ) : null}
      {problem !== null ? (
        <p className="problem" role="alert">
          {problem}
        </p>
      ) : null}
    </div>
  );
}
