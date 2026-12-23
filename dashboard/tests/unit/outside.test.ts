// A job from elsewhere, and one typed in (SPEC.md, A130 and A137).
import { describe, expect, it } from "vitest";

import { ADDABLE, addedJobFrom } from "../../src/rules/outside";
import { sameJob } from "../../src/rules/same-job";
import { hasApplyDay, outsideJobId } from "../../src/rules/stages";

const NOW = new Date("2027-01-15T20:00:00Z");

describe("a job typed in", () => {
  const typed = (changes: Record<string, unknown> = {}) =>
    addedJobFrom(
      { company: " Example  Alpha ", title: "Robotics Intern", url: "", stage: "interested", appliedOn: null, note: "", ...changes },
      NOW,
    );

  it("needs a company, a role and a stage, and no more", () => {
    expect(typed()).toEqual({
      key: "Example Alpha | Robotics Intern",
      company: "Example Alpha",
      title: "Robotics Intern",
      location: null,
      url: null,
      stage: "interested",
      appliedOn: null,
      note: null,
    });
    for (const missing of [{ company: " " }, { title: "" }, { title: 7 }, { company: undefined }]) {
      expect(typed(missing)).toEqual({ problem: "Not added: it needs a company and a role." });
    }
    for (const input of [null, "text", 7, [], {}]) {
      expect(addedJobFrom(input, NOW)).toHaveProperty("problem");
    }
  });

  it("takes a link as people type it, without the parts that name the visitor", () => {
    for (const [url, stored] of [
      ["https://jobs.example.com/1?utm_source=x&id=7#top", "https://jobs.example.com/1?id=7"],
      ["jobs.example.com/1", "https://jobs.example.com/1"],
    ]) {
      expect(typed({ url })).toMatchObject({ key: stored, url: stored });
    }
    for (const url of ["javascript:alert(1)", "see email", "ftp://example.com/1", "intranet", `https://example.com/${"a".repeat(2_000)}`]) {
      expect(typed({ url }), url).toHaveProperty("problem", expect.stringContaining("not a web address"));
    }
  });

  it("is never cut short", () => {
    expect(typed({ company: "a".repeat(200), title: "b".repeat(300), note: "c".repeat(199) })).toHaveProperty("key");
    for (const long of [{ company: "a".repeat(201) }, { title: "b".repeat(301) }, { note: "c".repeat(200) }]) {
      expect(typed(long)).toHaveProperty("problem", expect.stringContaining("too long"));
    }
  });

  it("has a day only with a stage after applying", () => {
    expect(typed({ stage: "applied", appliedOn: "2027-01-10" })).toMatchObject({ appliedOn: "2027-01-10" });
    expect(typed({ stage: "applied" })).toMatchObject({ appliedOn: null });
    expect(typed({ stage: "oa_todo", appliedOn: "2027-01-10" })).toMatchObject({ stage: "oa_todo", appliedOn: "2027-01-10" });
    for (const wrong of [
      { appliedOn: "2027-01-10" },
      { stage: "dismissed", appliedOn: "2027-01-10" },
      { stage: "applied", appliedOn: "2027-02-01" },
      { stage: "applied", appliedOn: "" },
      { stage: "applied", appliedOn: 7 },
    ]) {
      expect(typed(wrong), JSON.stringify(wrong)).toHaveProperty("problem", expect.stringContaining("that day"));
    }
    for (const stage of ["cleared", "shortlisted", "other", null]) {
      expect(typed({ stage })).toHaveProperty("problem", expect.stringContaining("that stage"));
    }
    expect(ADDABLE.filter((stage) => !hasApplyDay(stage))).toEqual(["interested", "dismissed"]);
  });

  it("is the same job by its link, or by its company and role", () => {
    const one = { company: "Example Alpha", title: "Robotics Intern", url: "https://jobs.example.com/1" };
    expect(sameJob(one, { ...one, company: "Other", title: "Other" })).toBe(true);
    expect(sameJob(one, { company: "Example Alpha, Inc.", title: "robotics  intern", url: null })).toBe(true);
    expect(sameJob({ ...one, url: null }, { company: "Other", title: "Other", url: null })).toBe(false);
    expect(sameJob(one, { ...one, title: "Robotics Intern, Example City", url: null })).toBe(false);
    // The same role elsewhere is another job.
    expect(sameJob(one, { ...one, company: "Example Beta", url: "https://jobs.example.com/2" })).toBe(false);
    // Another year is another job.
    expect(sameJob({ ...one, title: "Intern 2026", url: null }, { ...one, title: "Intern 2027" })).toBe(false);
    expect(sameJob({ ...one, title: "C Intern", url: null }, { ...one, title: "C++ Intern" })).toBe(false);
  });
});

describe("the ID of a job from elsewhere", () => {
  it("is told from a posting's", () => {
    expect(outsideJobId("outside:12")).toBe("12");
    for (const id of ["outside:0", "outside:", "outside:1 ", "outside:x", "greenhouse:outside:12", "outside:1234567890123456789"]) {
      expect(outsideJobId(id), id).toBeNull();
    }
  });
});
