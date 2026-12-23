// What the notice of a saved change says, before and after an Undo (A138).
import { describe, expect, it } from "vitest";

import { afterUndo, savedNotice, type NamedChange } from "../../src/rules/notice";
import type { StageState } from "../../src/rules/stages";

const NOW = new Date("2027-01-15T20:00:00Z");
const APPLIED: StageState = { stage: "applied", appliedOn: "2027-01-05" };
const REJECTED: StageState = { stage: "rejected", appliedOn: "2027-01-05" };

function change(name: string, before: StageState, after: StageState): NamedChange {
  return { postingId: name, name, before, after };
}

const first = change("Vision Intern, Example Alpha", APPLIED, REJECTED);
const second = change("Robotics Intern, Example Beta", { stage: "interested", appliedOn: null }, APPLIED);

describe("the notice of a saved change", () => {
  it("names the job and its stage, with the day it says it was applied to", () => {
    expect(savedNotice(first, NOW)).toEqual({ message: "Vision Intern, Example Alpha: Rejected.", change: first });
    expect(savedNotice(second, NOW).message).toBe("Robotics Intern, Example Beta: Applied, Jan 5.");
    const undated = change("x", REJECTED, { stage: "applied", appliedOn: null });
    expect(savedNotice(undated, NOW).message).toBe("x: Applied.");
  });

  it("offers no undo when there is nothing this site can put back", () => {
    const asked = change("x", { stage: "shortlisted", appliedOn: null }, APPLIED);
    expect(savedNotice(asked, NOW)).toEqual({ message: "x: Applied, Jan 5.", change: null });
  });

  it("says what the job is again, and ends", () => {
    const undone = afterUndo(savedNotice(first, NOW), first, { saved: true, before: REJECTED, after: APPLIED }, NOW);
    expect(undone).toEqual({ message: "Undone. Vision Intern, Example Alpha: Applied, Jan 5.", change: null });
  });

  it("keeps the undo when it failed, and says why", () => {
    const shown = savedNotice(first, NOW);
    expect(afterUndo(shown, first, null, NOW)).toEqual({
      message: "Vision Intern, Example Alpha: not undone, the site did not answer. Try again.",
      change: first,
    });
    expect(afterUndo(shown, first, { saved: false, message: "it is gone." }, NOW)?.message).toBe(
      "Vision Intern, Example Alpha: not undone, it is gone.",
    );
  });

  it("stays when another job was saved in the meantime, with its own undo", () => {
    const newer = savedNotice(second, NOW);
    expect(afterUndo(newer, first, { saved: true, before: REJECTED, after: APPLIED }, NOW)).toBe(newer);
    expect(afterUndo(newer, first, null, NOW)).toEqual({
      message:
        "Robotics Intern, Example Beta: Applied, Jan 5. " +
        "Vision Intern, Example Alpha: not undone, the site did not answer. Try again.",
      change: second,
    });
  });
});
