"use client";

// The stage of one job: a button for each stage that usually comes next, and
// the menu with all of them. A choice is saved at once.

import type { KeyboardEvent } from "react";

import {
  dayToSave,
  MENU,
  OFFERED,
  stageLabel,
  usualNext,
  type Stage,
} from "../rules/stages";
import { localDay, nameOf, useSaveStage, type TrackedJob } from "./use-save-stage";

/** Keys that change a closed menu in some browsers, one saved stage for each press. */
const STEPS_THROUGH = /^(Arrow(Up|Down|Left|Right)|Home|End|Page(Up|Down)|[a-z0-9])$/i;

/**
 * Opens the menu instead, so that a stage is saved only when it is chosen
 * there. A browser that cannot open it from here handles the key itself.
 */
function openMenu(event: KeyboardEvent<HTMLSelectElement>): void {
  const plain = !event.ctrlKey && !event.metaKey && !event.altKey;
  if (plain && STEPS_THROUGH.test(event.key) && "showPicker" in HTMLSelectElement.prototype) {
    event.preventDefault();
    event.currentTarget.showPicker();
  }
}

export function StageControl(job: TrackedJob) {
  const name = nameOf(job);
  const { pending, shown, problem, save } = useSaveStage(job);
  const choose = (next: Stage) => save(next, dayToSave(next, job, localDay()));

  return (
    <div className="stage" aria-busy={pending}>
      {usualNext(shown.stage).map((next) => {
        const words = next === "applied" ? "Mark applied" : stageLabel(next);
        return (
          <button
            key={next}
            type="button"
            aria-label={`${words}: ${name}`}
            disabled={pending}
            onClick={() => choose(next)}
          >
            {words}
          </button>
        );
      })}
      <select
        aria-label={`Stage of ${name}`}
        value={shown.stage}
        disabled={pending}
        onKeyDown={openMenu}
        onChange={(event) => choose(event.target.value as Stage)}
      >
        {OFFERED.includes(shown.stage) ? null : (
          <option value={shown.stage}>{stageLabel(shown.stage)}</option>
        )}
        {MENU.map((group) => (
          <optgroup key={group.title} label={group.title}>
            {group.stages.map((each) => (
              <option key={each} value={each}>
                {stageLabel(each)}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
      {problem !== null ? (
        <p className="problem" role="alert">
          {problem}
        </p>
      ) : null}
    </div>
  );
}
