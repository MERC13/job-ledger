// Jobs from the owner's own lists (A130 to A133). Every company and job here is invented.
import { describe, expect, it } from "vitest";

import {
  ADDABLE,
  addedJobFrom,
  appliedAt,
  changeLabel,
  companyKeys,
  givesWay,
  hasApplyDay,
  MAX_JOBS,
  outsideJobsFrom,
  parseCsv,
  planImport,
  sameJob,
  simplifyJobs,
  titleKey,
  type Candidate,
  type OutsideJob,
} from "../../src/rules/outside";
import { outsideJobId } from "../../src/rules/stages";

const NOW = new Date("2027-01-15T20:00:00Z");
const HEADER =
  "Job Title,Company Name,Location,Job URL,Applied Date,Status,Status Date,Archived,Date Archived,Notes,job_type";

function csv(...rows: string[]): string {
  return [HEADER, ...rows].join("\r\n");
}

function job(changes: Partial<OutsideJob> = {}): OutsideJob {
  return {
    key: "https://jobs.example.com/1",
    company: "Example Alpha",
    title: "Robotics Intern",
    location: "Example City",
    url: "https://jobs.example.com/1",
    stage: "applied",
    appliedOn: "2027-01-10",
    ...changes,
  };
}

function candidate(changes: Partial<Candidate> = {}): Candidate {
  return {
    postingId: "greenhouse:examplealpha:1",
    company: "Example Alpha",
    title: "Robotics Intern",
    stage: "cleared",
    ...changes,
  };
}

describe("a CSV text", () => {
  it("is read with quoted commas, quotes and line breaks", () => {
    expect(parseCsv('\ufeffa,b\r\n"1, 2","say ""hi"""\n"two\nlines",\n\n')).toEqual([
      ["a", "b"],
      ["1, 2", 'say "hi"'],
      ["two\nlines", ""],
    ]);
    expect(parseCsv("a,b")).toEqual([["a", "b"]]);
    expect(parseCsv("")).toEqual([]);
  });
});

describe("Simplify's export", () => {
  it("gives the jobs applied to and saved, and leaves out the archived ones", () => {
    const file = simplifyJobs(
      csv(
        'Robotics Intern,Example Alpha,"Example City, EX, USA",https://simplify.jobs/jobs/click/1,2027-01-10,APPLIED,2027-01-10,No,N/A,,Internship',
        "R&amp;D  Intern,Example Beta,,https://simplify.jobs/jobs/click/2,N/A,SAVED,2027-01-11,No,N/A,,Internship",
        "Old Intern,Example Gamma,,https://simplify.jobs/jobs/click/3,2025-11-05,APPLIED,2025-11-05,Yes,2026-07-07,,Internship",
        ",Example Delta,,https://simplify.jobs/jobs/click/4,N/A,SAVED,N/A,No,N/A,,Internship",
      ),
      NOW,
    );
    expect(file).toEqual({
      jobs: [
        {
          key: "https://simplify.jobs/jobs/click/1",
          company: "Example Alpha",
          title: "Robotics Intern",
          location: "Example City, EX, USA",
          url: "https://simplify.jobs/jobs/click/1",
          stage: "applied",
          appliedOn: "2027-01-10",
        },
        {
          key: "https://simplify.jobs/jobs/click/2",
          company: "Example Beta",
          title: "R&D Intern",
          location: null,
          url: "https://simplify.jobs/jobs/click/2",
          stage: "interested",
          appliedOn: null,
        },
      ],
      archived: 1,
      unreadable: 1,
      unknownStatus: 0,
    });
    // What the browser reads, the server takes.
    expect(outsideJobsFrom(file?.jobs, NOW)).toEqual(file?.jobs);
  });

  it("keeps a job applied to twice once, with the later day, and applied over saved", () => {
    const row = (day: string, status: string) =>
      `Robotics Intern,Example Alpha,,https://simplify.jobs/jobs/click/1,${day},${status},,No,,,Internship`;
    for (const rows of [
      [row("2027-01-10", "APPLIED"), row("2026-08-20", "APPLIED"), row("N/A", "SAVED")],
      [row("N/A", "SAVED"), row("2026-08-20", "APPLIED"), row("2027-01-10", "APPLIED")],
    ]) {
      const jobs = simplifyJobs(csv(...rows), NOW)?.jobs;
      expect(jobs).toHaveLength(1);
      expect(jobs?.[0]).toMatchObject({ stage: "applied", appliedOn: "2027-01-10" });
    }
    for (const rows of [
      [row("N/A", "SAVED"), row("N/A", "APPLIED")],
      [row("N/A", "APPLIED"), row("N/A", "SAVED")],
    ]) {
      expect(simplifyJobs(csv(...rows), NOW)?.jobs).toMatchObject([{ stage: "applied", appliedOn: null }]);
    }
  });

  it("counts a status it does not know, and never makes up a day", () => {
    const file = simplifyJobs(
      csv(
        "A Intern,Example Alpha,,https://jobs.example.com/1,2027-01-10,MYSTERY,,No,,,",
        "B Intern,Example Alpha,,https://jobs.example.com/2,N/A,constructor,,No,,,",
        "C Intern,Example Alpha,,https://jobs.example.com/3,2027-02-30,APPLIED,,No,,,",
        "D Intern,Example Alpha,,https://jobs.example.com/4,2027-01-09,rejected,,No,,,",
      ),
      NOW,
    );
    expect(file?.unknownStatus).toBe(2);
    expect(file?.jobs.map((each) => [each.stage, each.appliedOn])).toEqual([
      ["applied", "2027-01-10"],
      ["interested", null],
      ["applied", null],
      ["rejected", "2027-01-09"],
    ]);
  });

  it("drops the parts of a link that name the visitor, and links that are not to a page", () => {
    const urls = [
      "https://jobs.example.com/1?gh_jid=7&utm_source=Simplify&ref=Simplify&uid=me#apply",
      "javascript:alert(1)",
      "https://me:secret@jobs.example.com/2",
      "not a link",
    ];
    const jobs = simplifyJobs(
      csv(...urls.map((url, index) => `Role ${index},Example Alpha,,${url},N/A,SAVED,,No,,,`)),
      NOW,
    )?.jobs;
    expect(jobs?.map((each) => [each.key, each.url])).toEqual([
      ["https://jobs.example.com/1?gh_jid=7", "https://jobs.example.com/1?gh_jid=7"],
      ["Example Alpha | Role 1", null],
      ["https://jobs.example.com/2", "https://jobs.example.com/2"],
      ["Example Alpha | Role 3", null],
    ]);
  });

  it("is refused when it is another kind of file", () => {
    expect(simplifyJobs("name,stage\nExample Alpha,Applied\n", NOW)).toBeNull();
    expect(simplifyJobs("", NOW)).toBeNull();
  });
});

describe("jobs from the browser", () => {
  it("are taken when every part is allowed, and only the known parts are kept", () => {
    expect(outsideJobsFrom([{ ...job(), note: "x" }], NOW)).toEqual([job()]);
    expect(outsideJobsFrom([job({ location: null, url: null, stage: "interested", appliedOn: null })], NOW)).toHaveLength(1);
  });

  it.each([
    [null],
    [{}],
    [[]],
    [[null]],
    [[job(), job()]],
    [[job({ key: "" })]],
    [[job({ key: "x".repeat(601) })]],
    [[job({ company: " Example Alpha" })]],
    [[job({ company: "x".repeat(201) })]],
    [[job({ title: "two\nlines" })]],
    [[job({ title: 7 as unknown as string })]],
    [[job({ location: "" })]],
    [[job({ url: "javascript:alert(1)" })]],
    [[job({ url: "https://jobs.example.com/1?utm_source=x" })]],
    [[job({ stage: "shortlisted" })]],
    [[job({ stage: "cleared" })]],
    [[job({ stage: "toString" as unknown as OutsideJob["stage"] })]],
    [[job({ appliedOn: "yesterday" })]],
    [[job({ stage: "interested" })]],
    [Array.from({ length: MAX_JOBS + 1 }, (_, index) => job({ key: `k${index}` }))],
  ])("are refused otherwise (%#)", (input) => {
    expect(outsideJobsFrom(input, NOW)).toBeNull();
  });
});

describe("the same company and role", () => {
  it("are found under any name they go by", () => {
    expect(companyKeys("Example One / Two")).toEqual(["exampleonetwo", "exampleone", "two"]);
    expect(companyKeys("Example, Inc.")).toEqual(["example"]);
    expect(titleKey("Software Engineering Internship (Summer 2027)")).toBe(titleKey("Software Engineer Intern"));
    expect(titleKey("Intern, Software Engineer - '27")).toBe(titleKey("Software Engineer Intern"));
    expect(titleKey("Software Engineer Intern, iOS")).not.toBe(titleKey("Software Engineer Intern"));
    expect(titleKey("C++ Engineer")).not.toBe(titleKey("C Engineer"));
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
