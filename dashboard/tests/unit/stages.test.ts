// The stages of an application and the check of what a browser sends (A123 to A125).
import { describe, expect, it } from "vitest";

import {
  dayToSave,
  GROUPS,
  isApplyDay,
  MENU,
  OFFERED,
  stageChangeFrom,
  stageUndoFrom,
  STAGES,
  TO_APPLY,
  undoSteps,
  usualNext,
  type Stage,
} from "../../src/rules/stages";

const NOW = new Date("2027-01-15T20:00:00Z");
const ID = "greenhouse:exampleco:123";

describe("the stages", () => {
  it("are the ones the owner asked for, and a few more", () => {
    const labels = OFFERED.map((stage) => STAGES[stage]);
    for (const asked of [
      "Interested",
      "Applied",
      "OA TODO",
      "OA complete",
      "Upcoming interview",
      "Interview 1 complete",
      "Interview 2 complete",
      "Interview 3 complete",
      "Waiting for offer",
      "Rejected",
      "Offer given",
      "Offer accepted",
    ]) {
      expect(labels).toContain(asked);
    }
    expect(new Set(labels).size).toBe(labels.length);
  });

  it("are each in one group, but for the one that means no stage", () => {
    const grouped = GROUPS.flatMap((group) => group.stages);
    expect([...grouped, "cleared"].sort()).toEqual(Object.keys(STAGES).sort());
  });

  it("are each on the menu once, but for the one only the command line sets", () => {
    expect(MENU.flatMap((group) => group.stages).sort()).toEqual([...OFFERED].sort());
  });

  it.each([
    ["cleared", ["applied", "dismissed"]],
    ["interested", ["applied", "dismissed"]],
    ["shortlisted", ["applied", "dismissed"]],
    ["applied", ["oa_todo", "rejected"]],
    ["oa_todo", ["oa_done"]],
    ["oa_done", ["interview_upcoming", "rejected"]],
    // The first or the third: the menu has them all.
    ["interview_upcoming", []],
    ["interview_1_done", ["interview_upcoming", "rejected"]],
    ["interview_2_done", ["interview_upcoming", "rejected"]],
    ["interview_3_done", ["offer_waiting", "rejected"]],
    ["offer_waiting", ["offer_given", "rejected"]],
    ["offer_given", ["offer_accepted", "offer_declined"]],
    ["offer_accepted", []],
    ["offer_declined", []],
    ["rejected", []],
    ["withdrawn", []],
    ["dismissed", []],
  ] as [Stage, Stage[]][])("offer after %s, as buttons, %j", (stage, next) => {
    expect(usualNext(stage)).toEqual(next);
  });

  it("never offer the one that asks for a prep packet", () => {
    expect(OFFERED).not.toContain("shortlisted");
    expect(TO_APPLY).toContain("shortlisted");
  });
});

describe("a change from the browser", () => {
  it("is taken when every part is allowed", () => {
    expect(stageChangeFrom({ postingId: ID, stage: "oa_todo", appliedOn: null }, NOW)).toEqual({
      postingId: ID,
      stage: "oa_todo",
      appliedOn: null,
    });
    expect(stageChangeFrom({ postingId: ID, stage: "applied", appliedOn: "2027-01-15" }, NOW)).toEqual({
      postingId: ID,
      stage: "applied",
      appliedOn: "2027-01-15",
    });
    // An application whose day is not known, as when a later stage is undone.
    expect(stageChangeFrom({ postingId: ID, stage: "applied", appliedOn: null }, NOW)).toEqual({
      postingId: ID,
      stage: "applied",
      appliedOn: null,
    });
    // Only the known parts are kept.
    expect(stageChangeFrom({ postingId: ID, stage: "rejected", reason: "x" }, NOW)).toEqual({
      postingId: ID,
      stage: "rejected",
      appliedOn: null,
    });
  });

  it.each([
    null,
    undefined,
    "applied",
    [],
    {},
    { postingId: "", stage: "oa_todo" },
    { postingId: "x".repeat(1_001), stage: "oa_todo" },
    { postingId: "a\u0000b", stage: "oa_todo" },
    { postingId: 7, stage: "oa_todo" },
    { postingId: ID, stage: "shortlisted" },
    { postingId: ID, stage: "hired" },
    { postingId: ID, stage: "toString" },
    { postingId: ID, stage: ["oa_todo"] },
    { postingId: ID, stage: "oa_todo", appliedOn: "2027-01-15" },
    { postingId: ID, stage: "applied" },
    { postingId: ID, stage: "applied", appliedOn: "yesterday" },
  ])("is refused when it is %j", (input) => {
    expect(stageChangeFrom(input, NOW)).toBeNull();
  });

  it.each([
    ["2027-01-15", true],
    ["2026-09-01", true],
    // Tomorrow in UTC can be today where the browser is; later cannot.
    ["2027-01-16", true],
    ["2027-01-17", false],
    ["2027-02-30", false],
    ["2027-1-5", false],
    ["1999-12-31", false],
    ["2027-01-15T00:00", false],
  ])("may name the day %j: %j", (day, allowed) => {
    expect(isApplyDay(day, NOW)).toBe(allowed);
  });
});

describe("the day saved with a stage", () => {
  const today = "2027-01-15";

  it("is today for a job not applied to until now, and only for that stage", () => {
    for (const stage of [...TO_APPLY, "dismissed"] as const) {
      expect(dayToSave("applied", { stage, appliedOn: null }, today), stage).toBe(today);
    }
    expect(dayToSave("oa_todo", { stage: "interested", appliedOn: null }, today)).toBeNull();
    expect(dayToSave("rejected", { stage: "applied", appliedOn: "2027-01-05" }, today)).toBeNull();
  });

  it("is kept when it is known, and never made up when it is not", () => {
    expect(dayToSave("applied", { stage: "rejected", appliedOn: "2027-01-05" }, today)).toBe("2027-01-05");
    expect(dayToSave("applied", { stage: "rejected", appliedOn: null }, today)).toBeNull();
    expect(dayToSave("applied", { stage: "oa_todo", appliedOn: null }, today)).toBeNull();
  });
});

describe("undoing a change", () => {
  const day = "2027-01-10";
  const none = { stage: "cleared", appliedOn: null } as const;

  it("puts the stage back, with the day only where that stage has one", () => {
    expect(undoSteps(none, { stage: "applied", appliedOn: day })).toEqual([none]);
    expect(undoSteps({ stage: "applied", appliedOn: day }, { stage: "rejected", appliedOn: day })).toEqual([
      { stage: "applied", appliedOn: day },
    ]);
    // No day is made up.
    expect(undoSteps({ stage: "applied", appliedOn: null }, { stage: "oa_todo", appliedOn: null })).toEqual([
      { stage: "applied", appliedOn: null },
    ]);
    expect(undoSteps({ stage: "oa_done", appliedOn: day }, { stage: "rejected", appliedOn: day })).toEqual([
      { stage: "oa_done", appliedOn: null },
    ]);
  });

  it("takes away a day that only the change gave", () => {
    const today = { stage: "applied", appliedOn: day } as const;
    expect(undoSteps({ stage: "interested", appliedOn: null }, today)).toEqual([
      none,
      { stage: "interested", appliedOn: null },
    ]);
    expect(undoSteps(none, today)).toEqual([none]);
  });

  it("says in one row that an application has no day, or another one", () => {
    const undated = { stage: "applied", appliedOn: null } as const;
    const dated = { stage: "applied", appliedOn: day } as const;
    expect(undoSteps(undated, dated)).toEqual([undated]);
    expect(undoSteps(dated, { stage: "applied", appliedOn: "2027-01-12" })).toEqual([dated]);
    expect(undoSteps(dated, none)).toEqual([dated]);
  });

  it("is not offered when nothing changed", () => {
    expect(undoSteps({ stage: "applied", appliedOn: day }, { stage: "applied", appliedOn: day })).toEqual([]);
  });

  it("stores the day again when the stage was taken away, which forgets it", () => {
    expect(undoSteps({ stage: "rejected", appliedOn: day }, { stage: "cleared", appliedOn: day })).toEqual([
      { stage: "applied", appliedOn: day },
      { stage: "rejected", appliedOn: null },
    ]);
  });

  it("is not offered for the stage only the command line sets", () => {
    expect(undoSteps({ stage: "shortlisted", appliedOn: null }, { stage: "applied", appliedOn: day })).toEqual([]);
  });

  it("sends only what this site takes", () => {
    for (const stage of OFFERED) {
      const steps = undoSteps({ stage, appliedOn: day }, none);
      expect(steps.length).toBeGreaterThan(0);
      for (const step of steps) {
        expect(stageChangeFrom({ postingId: ID, ...step }, NOW), stage).toEqual({ postingId: ID, ...step });
      }
    }
  });
});

describe("an undo from the browser", () => {
  const before = { stage: "interested", appliedOn: null };
  const after = { stage: "applied", appliedOn: "2027-01-15" };

  it("is taken with what to save for it", () => {
    expect(stageUndoFrom({ postingId: ID, before, after, steps: ["x"] }, NOW)).toEqual({
      postingId: ID,
      before,
      after,
      steps: [{ stage: "cleared", appliedOn: null }, before],
    });
  });

  it.each([
    null,
    "undo",
    {},
    { postingId: ID, before },
    { postingId: ID, before, after: null },
    { postingId: "", before, after },
    { postingId: 7, before, after },
    { postingId: ID, before: { stage: "hired", appliedOn: null }, after },
    { postingId: ID, before: { stage: "toString", appliedOn: null }, after },
    { postingId: ID, before: { stage: "interested" }, after },
    { postingId: ID, before: { stage: "applied", appliedOn: "2027-02-30" }, after },
    { postingId: ID, before, after: { stage: "applied", appliedOn: "2027-02-30" } },
    { postingId: ID, before, after: { stage: "applied", appliedOn: 20270115 } },
    // The site cannot store it, and nothing changed.
    { postingId: ID, before: { stage: "shortlisted", appliedOn: null }, after },
    { postingId: ID, before: after, after },
  ])("is refused when it is %j", (input) => {
    expect(stageUndoFrom(input, NOW)).toBeNull();
  });
});
