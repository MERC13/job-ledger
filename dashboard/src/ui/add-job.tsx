"use client";

// Adds one job by hand (SPEC.md, A137): what the owner found somewhere this
// site does not look. The server checks every part again.

import { useState, useTransition } from "react";

import { addJob } from "../app/actions";
import { ADDABLE, MAX_NOTE } from "../rules/outside";
import { hasApplyDay, stageLabel, type SaveResult, type Stage } from "../rules/stages";
import { localDay } from "./use-save-stage";

const EMPTY = { company: "", title: "", url: "", note: "" };

export function AddJob() {
  const [pending, startTransition] = useTransition();
  const [job, setJob] = useState(EMPTY);
  const [stage, setStage] = useState<Stage>("interested");
  // Null until the owner picks a day; an application is from today until then.
  const [day, setDay] = useState<string | null>(null);
  const [result, setResult] = useState<SaveResult | null>(null);

  function add(): void {
    setResult(null);
    const appliedOn = hasApplyDay(stage) ? (day ?? (stage === "applied" ? localDay() : "")) : "";
    startTransition(async () => {
      let answer: SaveResult = {
        saved: false,
        message: "The site did not answer. Look below whether the job is there, then try again.",
      };
      try {
        answer = await addJob({ ...job, stage, appliedOn: appliedOn === "" ? null : appliedOn });
      } catch {
        // The message above says it; nothing about the failure is known here.
      }
      setResult(answer);
      if (answer.saved) {
        setJob(EMPTY);
        setStage("interested");
        setDay(null);
      }
    });
  }

  const field = (name: keyof typeof EMPTY, longest: number) => ({
    name,
    value: job[name],
    maxLength: longest,
    onChange: (event: { target: { value: string } }) => {
      setJob({ ...job, [name]: event.target.value });
    },
  });

  return (
    <form
      className="form"
      aria-busy={pending}
      onSubmit={(event) => {
        event.preventDefault();
        add();
      }}
    >
      <label>
        Company <input type="text" required {...field("company", 200)} />
      </label>
      <label>
        Role <input type="text" required {...field("title", 300)} />
      </label>
      <label>
        Link (optional) <input type="text" inputMode="url" {...field("url", 2_000)} />
      </label>
      <label>
        Stage{" "}
        <select
          name="stage"
          value={stage}
          onChange={(event) => {
            setStage(event.target.value as Stage);
          }}
        >
          {ADDABLE.map((each) => (
            <option key={each} value={each}>
              {stageLabel(each)}
            </option>
          ))}
        </select>
      </label>
      {hasApplyDay(stage) ? (
        <label>
          Day you applied{stage === "applied" ? "" : " (optional)"}{" "}
          <input
            type="date"
            name="appliedOn"
            max={localDay()}
            value={day ?? (stage === "applied" ? localDay() : "")}
            onChange={(event) => {
              setDay(event.target.value);
            }}
          />
        </label>
      ) : null}
      <label>
        Note (optional) <input type="text" {...field("note", MAX_NOTE)} />
      </label>
      <button type="submit" className="main" disabled={pending}>
        {pending ? "Adding" : "Add this job"}
      </button>
      {result !== null ? (
        <p className={result.saved ? "" : "problem"} role={result.saved ? "status" : "alert"}>
          {result.message}
        </p>
      ) : null}
    </form>
  );
}
