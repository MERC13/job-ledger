// Whether two jobs are one, and what an import would store (SPEC.md, A132).
import { describe, expect, it } from "vitest";

import type { OutsideJob } from "../../src/rules/outside";
import { appliedAt, companyKeys, givesWay, planImport, roleKeys, sameJob, titleKey } from "../../src/rules/same-job";
import { changeLabel } from "../../src/rules/simplify";
import { candidate, job } from "./jobs";

describe("the same company and role", () => {
  it("are found under any name they go by", () => {
    expect(companyKeys("Example One / Two")).toEqual(["exampleonetwo", "exampleone", "two"]);
    expect(companyKeys("Example, Inc.")).toEqual(["example"]);
    expect(titleKey("Software Engineering Internship (Summer 2027)")).toBe(titleKey("Software Engineer Intern"));
    expect(titleKey("Intern, Software Engineer - '27")).toBe(titleKey("Software Engineer Intern"));
    expect(titleKey("Software Engineer Intern, iOS")).not.toBe(titleKey("Software Engineer Intern"));
    expect(titleKey("C++ Engineer")).not.toBe(titleKey("C Engineer"));
  });

  it("have a key in common, one for each name of the company", () => {
    expect(roleKeys({ company: "Example One / Two", title: "Robotics Intern, C++" })).toEqual([
      "exampleonetwo|robotics intern c++",
      "exampleone|robotics intern c++",
      "two|robotics intern c++",
    ]);
    const one = { company: "Example One / Two", title: "Robotics Intern", url: null };
    expect(sameJob(one, { company: "Two, Inc.", title: "ROBOTICS - Intern", url: null })).toBe(true);
    expect(sameJob(one, { company: "Two, Inc.", title: "Robotics Intern, Arms", url: null })).toBe(false);
    expect(sameJob(one, { company: "Three", title: "Robotics Intern", url: null })).toBe(false);
    const link = "https://jobs.example.com/1";
    expect(sameJob({ ...one, url: link }, { company: "Three", title: "Other", url: link })).toBe(true);
  });

  it("list the owner's applications to a company, the latest first", () => {
    const at = appliedAt([
      { company: "Example One", appliedOn: null, id: 1 },
      { company: "Example One", appliedOn: "2026-10-02", id: 2 },
      { company: "Two", appliedOn: "2026-11-02", id: 3 },
      { company: "Example Three", appliedOn: "2026-12-02", id: 4 },
    ]);
    expect(at("Example One / Two").map((each) => each.id)).toEqual([3, 2, 1]);
    expect(at("Example Four")).toEqual([]);
  });
});

describe("the plan of an import", () => {
  it("links a job to the one open posting with its company and role", () => {
    const [planned] = planImport([job({ title: "Robotics Internship, Summer 2027" })], [], [candidate()]);
    expect(planned).toMatchObject({
      change: "add",
      posting: { postingId: "greenhouse:examplealpha:1", title: "Robotics Intern", stage: "cleared" },
    });
  });

  it("links none when two postings fit, or when company or role differ", () => {
    const two = [candidate(), candidate({ postingId: "greenhouse:examplealpha:2" })];
    expect(planImport([job()], [], two)[0]?.posting).toBeNull();
    expect(planImport([job()], [], [candidate({ company: "Example Beta" })])[0]?.posting).toBeNull();
    expect(planImport([job()], [], [candidate({ title: "Robotics Intern, Arms" })])[0]?.posting).toBeNull();
  });

  it("gives a posting to one job only", () => {
    const jobs = [job(), job({ key: "https://jobs.example.com/2" })];
    expect(planImport(jobs, [], [candidate()]).map((each) => each.posting !== null)).toEqual([true, false]);
  });

  it("adds nothing twice, moves a saved job on, and keeps the owner's own stages", () => {
    const change = (stage: Parameters<typeof planImport>[1][number]["stage"], next: Partial<OutsideJob> = {}) =>
      planImport([job(next)], [{ key: job().key, postingId: null, stage }], [candidate()])[0];
    expect(change("interested")).toMatchObject({ change: "advance", posting: null });
    expect(change("interested", { stage: "interested", appliedOn: null })?.change).toBe("none");
    for (const stage of ["applied", "oa_done", "rejected", "cleared", "dismissed"] as const) {
      expect(change(stage)?.change, stage).toBe("none");
    }
    const linked = planImport(
      [job()],
      [{ key: job().key, postingId: "greenhouse:examplealpha:1", stage: "interested" }],
      [],
    )[0];
    expect(linked).toMatchObject({
      change: "advance",
      posting: { postingId: "greenhouse:examplealpha:1", stage: "interested" },
    });
  });

  it("says what happens to each job", () => {
    const [added] = planImport([job()], [], []);
    expect(added && changeLabel(added)).toBe('Add as "Applied"');
    expect(added && changeLabel({ ...added, change: "advance" })).toBe('Change to "Applied"');
    expect(added && changeLabel({ ...added, change: "none" })).toBe("Already here");
  });

  it("lets a posting's own stage stand unless the list is further on", () => {
    expect(givesWay("cleared", "interested")).toBe(true);
    expect(givesWay("interested", "applied")).toBe(true);
    expect(givesWay("shortlisted", "rejected")).toBe(true);
    expect(givesWay("interested", "interested")).toBe(false);
    expect(givesWay("shortlisted", "interested")).toBe(false);
    expect(givesWay("oa_todo", "applied")).toBe(false);
    expect(givesWay("dismissed", "applied")).toBe(false);
  });
});
