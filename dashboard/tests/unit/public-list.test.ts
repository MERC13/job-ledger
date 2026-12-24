// The public list's page and what a listed job is tracked as (A134 to A136). Invented jobs.
import { describe, expect, it } from "vitest";

import {
  jobFromEntry,
  KINDS,
  listedHref,
  MAIN_KINDS,
  parseListedQuery,
  placesText,
  REST_HREF,
  SECTIONS,
  titleHref,
} from "../../src/rules/public-list";
import { outsideJobsFrom } from "../../src/rules/simplify";
import { listEntryId, outsideJobId, stageChangeFrom } from "../../src/rules/stages";

const NOW = new Date("2027-01-15T20:00:00Z");

const ID = "55555555-aaaa-4bbb-8ccc-000000000001";

describe("the list page's address", () => {
  it("shows software and AI/ML unless it says otherwise", () => {
    const usual = {
      section: "main",
      kinds: ["software", "data"],
      q: null,
      preferredOnly: false,
      restOnly: false,
      page: 1,
    };
    expect(parseListedQuery({})).toEqual(usual);
    expect(parseListedQuery({ section: "nonsense", preferred: "yes", rest: "0", page: "-1", q: " " })).toEqual(usual);
    expect(parseListedQuery({ section: "quant", preferred: "1", rest: "1", page: "3", q: "robot" })).toEqual({
      section: "quant",
      kinds: ["quant"],
      q: "robot",
      preferredOnly: true,
      restOnly: true,
      page: 3,
    });
    expect(parseListedQuery({ section: "all" }).kinds).toEqual(Object.keys(KINDS));
  });

  it("is written back the same", () => {
    expect(listedHref(parseListedQuery({}))).toBe("/listed");
    for (const params of [
      { section: "data", q: "a b&c", preferred: "1", page: "2" },
      { section: "all", rest: "1", page: "2" },
      { q: "100%" },
    ]) {
      const query = parseListedQuery(params);
      const address = new URL(listedHref(query, query.page), "https://site.example.com");
      expect(parseListedQuery(Object.fromEntries(address.searchParams))).toEqual(query);
    }
    // Another section starts at its first page.
    expect(listedHref({ ...parseListedQuery({ page: "4" }), section: "quant" })).toBe("/listed?section=quant");
  });

  it("has the jobs that Apply next leaves out, and every job with one title", () => {
    expect(REST_HREF).toBe("/listed?section=all&rest=1");
    expect(titleHref("C++ & Rust Intern")).toBe("/listed?section=all&q=C%2B%2B+%26+Rust+Intern");
  });

  it("has every kind in a section of its own and in the last one", () => {
    expect(SECTIONS[0]?.kinds).toBe(MAIN_KINDS);
    for (const kind of Object.keys(KINDS)) {
      expect(SECTIONS.filter((section) => section.key === kind).map((section) => section.kinds)).toEqual([[kind]]);
    }
    expect(new Set(SECTIONS.map((section) => section.key)).size).toBe(SECTIONS.length);
  });
});

describe("a listed job", () => {
  const entry = {
    entryId: ID,
    company: "Example Sigma",
    title: "Robotics Intern",
    locations: ["Example City", "Farville", "Harbor City", "Hill Town"],
    url: "https://jobs.example.com/1?utm_source=list&id=7",
  };

  it("is tracked under its link in Simplify's tracker, with the employer's own link", () => {
    const change = { postingId: `listed:${ID}`, stage: "applied", appliedOn: "2027-01-15" } as const;
    const job = jobFromEntry(entry, change);
    expect(job).toEqual({
      key: `https://simplify.jobs/jobs/click/${ID}`,
      company: "Example Sigma",
      title: "Robotics Intern",
      location: "Example City; Farville; Harbor City; and 1 more",
      url: "https://jobs.example.com/1?id=7",
      stage: "applied",
      appliedOn: "2027-01-15",
    });
    // As an import would send it, so the database takes it.
    expect(outsideJobsFrom([job], NOW)).toEqual([job]);
    const long = jobFromEntry({ ...entry, company: "a".repeat(300), title: " \n", locations: [], url: "x" }, change);
    expect(long).toMatchObject({ company: "a".repeat(200), title: "(no title)", location: null, url: null });
  });

  it("names its places briefly", () => {
    expect(placesText([])).toBe("");
    expect(placesText(["A", "B", "C"])).toBe("A; B; C");
    expect(placesText(["A", "B", "C", "D", "E"])).toBe("A; B; C; and 2 more");
  });

  it("has an ID told from the other kinds", () => {
    expect(listEntryId(`listed:${ID}`)).toBe(ID);
    for (const other of ["listed:", `listed:${"a".repeat(301)}`, "outside:7", "greenhouse:exampleco:123", `x listed:${ID}`]) {
      expect(listEntryId(other), other).toBeNull();
    }
    expect(outsideJobId(`listed:${ID}`)).toBeNull();
    expect(stageChangeFrom({ postingId: `listed:${ID}`, stage: "interested" }, NOW)?.postingId).toBe(`listed:${ID}`);
  });
});
