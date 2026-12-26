// The owner's notes on jobs (SPEC.md, A145): the check of one the browser sent,
// and its lines with their links. Nothing here touches the network or the
// database.

import { safeHref } from "./format";
import { isJobId } from "./stages";

/** As job_notes.note. */
export const LONGEST_NOTE = 2_000;

/** What the browser asks to save, once checked; an empty note takes the note away. */
export interface NoteChange {
  /** As StageChange.postingId. */
  postingId: string;
  note: string;
}

/** What a save says to the browser. */
export type NoteResult = { saved: true } | { saved: false; message: string };

/** Plain text in lines, without control characters, or spaces and empty lines around it. */
export function noteText(value: string): string {
  return value
    .replace(/\r\n?/g, "\n")
    .replace(/[\u0000-\u0009\u000b-\u001f\u007f-\u009f]/g, " ")
    .replace(/ +$/gm, "")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

/** The note a browser sent, or what the owner should correct. */
export function noteChangeFrom(input: unknown): NoteChange | { problem: string } {
  const { postingId, note } = (typeof input === "object" && input !== null ? input : {}) as Record<string, unknown>;
  if (!isJobId(postingId) || typeof note !== "string") {
    return { problem: "Not saved: that note is not one this site can store." };
  }
  const text = noteText(note.slice(0, 10 * LONGEST_NOTE));
  // Counted as PostgreSQL does, by character and not by UTF-16 unit.
  if ([...text].length > LONGEST_NOTE) {
    return { problem: `Not saved: a note can have ${LONGEST_NOTE.toLocaleString("en-US")} characters.` };
  }
  return { postingId, note: text };
}

/** A part of a note's line; with an address, a link. */
export interface NotePart {
  text: string;
  href: string | null;
}

const LINK = /https?:\/\/[^\s<>"]+/gi;
const LONGEST_LINK_TEXT = 60;

/** An address as a reader wants it: without its start, and cut when long. */
function linkText(address: string): string {
  const text = address.replace(/^https?:\/\/(www\.)?/i, "").replace(/\/$/, "");
  return text.length > LONGEST_LINK_TEXT ? `${text.slice(0, LONGEST_LINK_TEXT - 1)}…` : text;
}

/** One line in parts. "My applications: https://…" is a link that reads "My applications". */
function lineParts(line: string): NotePart[] {
  const named = /^(.*\S)\s*:\s+(https?:\/\/[^\s<>"]+)$/i.exec(line.trim());
  const [, name, only] = named ?? [];
  if (name !== undefined && only !== undefined && !/https?:\/\//i.test(name) && safeHref(only) !== null) {
    return [{ text: name, href: only }];
  }
  const parts: NotePart[] = [];
  let end = 0;
  for (const found of line.matchAll(LINK)) {
    // A full stop or a bracket after an address belongs to the sentence.
    const address = found[0].replace(/[.,;:!?)\]]+$/, "");
    if (safeHref(address) === null) {
      continue;
    }
    if (found.index > end) {
      parts.push({ text: line.slice(end, found.index), href: null });
    }
    parts.push({ text: linkText(address), href: address });
    end = found.index + address.length;
  }
  if (end < line.length) {
    parts.push({ text: line.slice(end), href: null });
  }
  return parts;
}

/** The note's lines, each in parts, without the empty ones. */
export function noteLines(note: string): NotePart[][] {
  return note.split("\n").map(lineParts).filter((parts) => parts.length > 0);
}
