// The owner's notes on jobs (SPEC.md, A145): the check, and the lines with their links.
import { describe, expect, it } from "vitest";

import { LONGEST_NOTE, noteChangeFrom, noteLines, noteText } from "../../src/rules/notes";

const sent = (note: unknown, postingId: unknown = "outside:7") => noteChangeFrom({ postingId, note });

describe("a note the browser sent", () => {
  it("keeps its lines, and loses spaces and empty lines around them", () => {
    expect(sent("  First  \r\nsecond\t\n\n\n\nthird\n ")).toEqual({
      postingId: "outside:7",
      note: "First\nsecond\n\nthird",
    });
  });

  it("can be empty, which takes the note away", () => {
    expect(sent(" \n ")).toEqual({ postingId: "outside:7", note: "" });
  });

  it("holds as many characters as the database does", () => {
    // An emoji is two UTF-16 units, and one character to PostgreSQL.
    expect(sent("\u{1F600}".repeat(LONGEST_NOTE))).toHaveProperty("note");
    expect(sent("x".repeat(LONGEST_NOTE + 1))).toEqual({ problem: "Not saved: a note can have 2,000 characters." });
  });

  it.each([[undefined], [null], [7], [{ text: "x" }]])("is refused when it is %j", (note) => {
    expect(sent(note)).toHaveProperty("problem");
  });

  it.each([[undefined], [""], [7], ["a\nb"], ["x".repeat(1_001)]])("is refused for the job %j", (postingId) => {
    expect(sent("x", postingId === undefined ? null : postingId)).toHaveProperty("problem");
  });

  it("is refused when the call has no parts", () => {
    for (const input of [undefined, null, "x", 7]) {
      expect(noteChangeFrom(input)).toHaveProperty("problem");
    }
  });

  it("has no control characters", () => {
    expect(noteText("a\u0000b\u0085c\u007fd")).toBe("a b c d");
  });
});

describe("a note's lines", () => {
  const only = (line: string) => noteLines(line)[0];

  it("read as the name of a link when they have one", () => {
    expect(noteLines("My applications: https://jobs.example.com/me?a=1\n\nNew postings:   http://example.com/")).toEqual([
      [{ text: "My applications", href: "https://jobs.example.com/me?a=1" }],
      [{ text: "New postings", href: "http://example.com/" }],
    ]);
  });

  it("have links within a sentence, without its full stop", () => {
    expect(only("Ask (see https://www.example.com/faq/), then https://example.com/b.")).toEqual([
      { text: "Ask (see ", href: null },
      { text: "example.com/faq", href: "https://www.example.com/faq/" },
      { text: "), then ", href: null },
      { text: "example.com/b", href: "https://example.com/b" },
      { text: ".", href: null },
    ]);
  });

  it("cut a long address in the text, never in the link", () => {
    const address = `https://example.com/${"a".repeat(80)}`;
    expect(only(address)).toEqual([{ text: `example.com/${"a".repeat(47)}…`, href: address }]);
  });

  it("link to web addresses only", () => {
    for (const line of ["javascript:alert(1)", "Portal: javascript:alert(1)", "Call at 5:30", "https://", "data:text/html,x"]) {
      expect(only(line)).toEqual([{ text: line, href: null }]);
    }
  });
});
