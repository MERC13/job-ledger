// The Decisions page's parameters and its search pattern (SPEC.md, A83).
import { describe, expect, it } from "vitest";

import {
  decisionQueryString,
  likePattern,
  parseDay,
  parseDecisionQuery,
  parsePage,
  parseRunId,
  parseSearch,
} from "../../src/rules/params";

describe("parseDecisionQuery", () => {
  it("reads every filter", () => {
    const query = parseDecisionQuery({
      q: "  robotics  ",
      outcome: "no_match",
      by: "rule",
      rule: "outside_country",
      cause: "cap_reached",
      category: "location",
      run: "42",
      current: "1",
      open: "1",
      page: "3",
    });
    expect(query).toEqual({
      q: "robotics",
      outcome: "no_match",
      decidedBy: "rule",
      rule: "outside_country",
      cause: "cap_reached",
      category: "location",
      runId: "42",
      currentOnly: true,
      openOnly: true,
      page: 3,
    });
    expect(decisionQueryString(query, 4)).toBe(
      "?q=robotics&outcome=no_match&by=rule&rule=outside_country&cause=cap_reached&category=location&run=42&current=1&open=1&page=4",
    );
  });

  it("drops values that are not allowed", () => {
    const query = parseDecisionQuery({
      q: "   ",
      outcome: "maybe",
      by: "person",
      rule: "drop table",
      cause: "x",
      category: "y",
      run: "1; select",
      current: "yes",
      open: "true",
      page: "-2",
    });
    expect(query).toEqual({
      q: null,
      outcome: null,
      decidedBy: null,
      rule: null,
      cause: null,
      category: null,
      runId: null,
      currentOnly: false,
      openOnly: false,
      page: 1,
    });
    expect(decisionQueryString(query, 1)).toBe("");
  });

  it("takes the first of a repeated parameter and cuts the search at 200 characters", () => {
    const query = parseDecisionQuery({ outcome: ["match", "no_match"], q: "x".repeat(300) });
    expect(query.outcome).toBe("match");
    expect(query.q).toHaveLength(200);
  });
});

describe("parseSearch", () => {
  it.each([
    ["a\u0000b", "a b"],
    ["\u0000", null],
    ["tab\there\r\nand\u007fdelete", "tab here  and delete"],
    ["  \u001f robotics \u0001 ", "robotics"],
    ["caf\u00e9 \u2013 \u{1F600}", "caf\u00e9 \u2013 \u{1F600}"],
  ])("reads %j as %j", (value, expected) => {
    expect(parseSearch(value)).toBe(expected);
  });
});

describe("likePattern", () => {
  it.each([
    ["plain", "%plain%"],
    ["50%", "%50\\%%"],
    ["a_b", "%a\\_b%"],
    ["back\\slash", "%back\\\\slash%"],
    ["%_\\", "%\\%\\_\\\\%"],
  ])("matches %j only as written", (text, pattern) => {
    expect(likePattern(text)).toBe(pattern);
  });
});

describe("the other parameters", () => {
  it.each([
    ["1", "1"],
    ["123456789012345678", "123456789012345678"],
    ["0", null],
    ["01", null],
    ["1234567890123456789", null],
    ["1e3", null],
    [undefined, null],
  ])("reads run %j as %j", (value, expected) => {
    expect(parseRunId(value)).toBe(expected);
  });

  it.each([
    ["2027-01-15", "2027-01-15"],
    ["2027-02-30", null],
    ["2027-1-15", null],
    ["yesterday", null],
    [undefined, null],
  ])("reads day %j as %j", (value, expected) => {
    expect(parseDay(value)).toBe(expected);
  });

  it.each([
    ["2", 2],
    ["0", 1],
    ["abc", 1],
    ["999999", 100_000],
    [undefined, 1],
  ])("reads page %j as %j", (value, expected) => {
    expect(parsePage(value)).toBe(expected);
  });
});
