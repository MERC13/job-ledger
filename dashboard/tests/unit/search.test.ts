// The search box of Applications.
import { describe, expect, it } from "vitest";

import { chosenFrom, chosenQuery, holdsWords } from "../../src/rules/search";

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

describe("the choice kept in the address", () => {
  it.each([
    [{ group: null, words: "" }, ""],
    [{ group: null, words: "  " }, ""],
    [{ group: "waiting", words: "" }, "?show=waiting"],
    [{ group: "waiting", words: "50% & more" }, "?show=waiting&q=50%25+%26+more"],
  ])("writes %j as %j", (chosen, query) => {
    expect(chosenQuery(chosen)).toBe(query);
  });

  it("is read back", () => {
    for (const chosen of [
      { group: null, words: "" },
      { group: "action", words: "50% & more" },
    ]) {
      expect(chosenFrom(new URLSearchParams(chosenQuery(chosen)))).toEqual(chosen);
    }
  });
});
