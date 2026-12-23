// The search box of Applications.
import { describe, expect, it } from "vitest";

import { holdsWords } from "../../src/rules/search";

describe("the search", () => {
  it.each([
    ["", true],
    ["  ", true],
    ["robot", true],
    ["alpha ROBOTICS", true],
    ["robotics beta", false],
    ["montreal", true],
    ["Montréal", true],
    ["%", false],
    ["(", false],
  ])("for %j finds the job: %j", (typed, found) => {
    expect(holdsWords("Robotics Intern Example Alpha Montr\u00e9al", typed)).toBe(found);
  });
});
