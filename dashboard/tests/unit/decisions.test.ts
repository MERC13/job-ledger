// The Decisions page's filters (SPEC.md, A83).
import { describe, expect, it } from "vitest";

import { decisionQueryString, parseDecisionQuery } from "../../src/rules/decisions";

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
