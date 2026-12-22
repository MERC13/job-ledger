// How values are written on the pages (SPEC.md, A76 and A88).
import { describe, expect, it } from "vitest";

import { LOAD_ENV, ownerCommands } from "../../src/rules/commands";
import { percent, postingIdFrom, postingPath, safeHref, shellQuote, usd, utcTime } from "../../src/rules/format";
import { causeLabel, label } from "../../src/rules/labels";

describe("percent", () => {
  it.each([
    [0, "0%"],
    [0.196, "20%"],
    [0.994, "99%"],
    [1, "100%"],
  ])("writes %j as %j", (share, expected) => {
    expect(percent(share)).toBe(expected);
  });
});

describe("safeHref", () => {
  it.each([
    ["https://boards.example.com/jobs/1", "https://boards.example.com/jobs/1"],
    ["http://jobs.example.org/a?b=c", "http://jobs.example.org/a?b=c"],
    ["  https://jobs.example.net/x  ", "https://jobs.example.net/x"],
  ])("keeps %j", (address, expected) => {
    expect(safeHref(address)).toBe(expected);
  });

  it.each([
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    " javascript:alert(1)",
    "java\tscript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "vbscript:msgbox(1)",
    "mailto:jobs@example.com",
    "file:///etc/passwd",
    "/relative/path",
    "//jobs.example.com/protocol-relative",
    "jobs.example.com/no-scheme",
    "",
  ])("refuses %j", (address) => {
    expect(safeHref(address)).toBeNull();
  });

  it("refuses nothing given", () => {
    expect(safeHref(null)).toBeNull();
  });
});

describe("shellQuote", () => {
  it.each([
    ["greenhouse:exampleco:123", "'greenhouse:exampleco:123'"],
    ["has space", "'has space'"],
    ["it's", "'it'\\''s'"],
    ["$(rm -rf ~); `x` \"y\" \\z", "'$(rm -rf ~); `x` \"y\" \\z'"],
    ["", "''"],
  ])("quotes %j as one word", (word, expected) => {
    expect(shellQuote(word)).toBe(expected);
  });
});

describe("the owner's commands", () => {
  it("quote the posting ID and use the tool's own commands and options", () => {
    const commands = ownerCommands("lever:example co:a'b");
    const id = "'lever:example co:a'\\''b'";
    expect(LOAD_ENV).toBe("set -a; . ./.env; set +a");
    expect(commands.map((item) => item.command)).toEqual([
      `.venv/Scripts/python.exe -m job_ledger shortlist ${id}`,
      `.venv/Scripts/python.exe -m job_ledger applied ${id}`,
      `.venv/Scripts/python.exe -m job_ledger applied ${id} --on YYYY-MM-DD`,
      `.venv/Scripts/python.exe -m job_ledger dismiss ${id} --reason 'REASON'`,
      `.venv/Scripts/python.exe -m job_ledger unmark ${id}`,
      `.venv/Scripts/python.exe -m job_ledger marked ${id}`,
    ]);
  });
});

describe("other formats", () => {
  it("writes times in UTC", () => {
    expect(utcTime(new Date("2027-01-15T17:45:59Z"))).toBe("2027-01-15 17:45 UTC");
    expect(utcTime(null)).toBe("not set");
  });

  it("writes dollars to four places", () => {
    expect(usd("0.139200")).toBe("$0.1392");
    expect(usd("0")).toBe("$0.0000");
    expect(usd(null)).toBe("none");
  });

  it("encodes a posting ID as one path segment", () => {
    expect(postingPath("lever:example co:a/b?c#d%")).toBe(
      "/postings/lever%3Aexample%20co%3Aa%2Fb%3Fc%23d%25",
    );
  });

  it.each(["greenhouse:examplealpha:1001", "lever:example co:a/b?c#d%25e", "x%y", "ünï:cödé"])(
    "reads %j back from its own path",
    (postingId) => {
      const segment = postingPath(postingId).slice("/postings/".length);
      expect(postingIdFrom(segment)).toBe(postingId);
    },
  );

  it("reads no ID from a malformed segment", () => {
    expect(postingIdFrom("%E0%A4%A")).toBeNull();
  });

  it("labels codes", () => {
    expect(label("no_api_credit")).toBe("no API credit");
    expect(label("partial")).toBe("partly covered");
    expect(label("some_new_code")).toBe("some new code");
    expect(causeLabel(null)).toBe("no decision yet");
  });
});
