"use server";

// The one thing this site writes: the stage of an application (SPEC.md, A123).
//
// A Server Function is a public address of its own, so each call is checked
// here, whatever page it came from. Who may call it is settled before this
// code runs: Vercel Authentication stands in front of every request to every
// address of this project (A29), and Next.js refuses a call whose Origin is
// not this site. What it can do is settled after: the database role may add a
// row to owner_status and write nothing else (migration 0012).

import { refresh } from "next/cache";

import { openSource } from "../data/open";
import { stageChangeFrom, type SaveResult } from "../rules/stages";

function notSaved(message: string): SaveResult {
  return { saved: false, message };
}

export async function saveStage(input: unknown): Promise<SaveResult> {
  const change = stageChangeFrom(input, new Date());
  if (change === null) {
    return notSaved("Not saved: that stage or date is not one this site can store.");
  }
  const opened = await openSource();
  if (opened.state !== "ready") {
    return notSaved("Not saved: the database address is not set.");
  }
  let result;
  try {
    result = await opened.source.setStage(change);
  } catch {
    // db.ts has logged the error's code; the server's message is never shown.
    return notSaved("Not saved: the database did not take it. Try again in a minute.");
  }
  if (result === "unknown_posting") {
    return notSaved("Not saved: this posting is not in the database.");
  }
  // The page is read again, so its lists and counts agree with the change.
  refresh();
  return { saved: true, message: null };
}
