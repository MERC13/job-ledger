// Reading Simplify's export, and checking what a browser sends (SPEC.md, A131).
import { describe, expect, it } from "vitest";

import type { OutsideJob } from "../../src/rules/outside";
import { MAX_JOBS, outsideJobsFrom, parseCsv, simplifyJobs } from "../../src/rules/simplify";
import { job } from "./jobs";

const NOW = new Date("2027-01-15T20:00:00Z");

const HEADER =
  "Job Title,Company Name,Location,Job URL,Applied Date,Status,Status Date,Archived,Date Archived,Notes,job_type";

function csv(...rows: string[]): string {
  return [HEADER, ...rows].join("\r\n");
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
