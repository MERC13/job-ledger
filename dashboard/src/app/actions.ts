"use server";

// The two things this site writes: the stage of an application (SPEC.md,
// A123), and jobs from the owner's own list (A131).
//
// A Server Function is a public address of its own, so each call is checked
// here, whatever page it came from. Who may call it is settled before this
// code runs: Vercel Authentication stands in front of every request to every
// address of this project (A29), and Next.js refuses a call whose Origin is
// not this site. What it can do is settled after: the database role may add
// rows to owner_status, outside_jobs and outside_status, and write nothing
// else (migration 0014).

import { refresh } from "next/cache";

import { openSource } from "../data/open";
import { outsideJobsFrom, type ImportResult } from "../rules/outside";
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

/** Says what importing these jobs would store, and stores it when asked to. */
export async function importJobs(input: unknown, save: unknown): Promise<ImportResult> {
  const refused = (message: string): ImportResult => ({ state: "refused", message });
  const jobs = outsideJobsFrom(input, new Date());
  if (jobs === null || typeof save !== "boolean") {
    return refused("Nothing was saved: a job in this file is not one this site can store.");
  }
  const opened = await openSource();
  if (opened.state !== "ready") {
    return refused("Nothing was saved: the database address is not set.");
  }
  let plan;
  try {
    plan = save ? await opened.source.importJobs(jobs) : await opened.source.planJobs(jobs);
  } catch {
    return refused("Nothing was saved: the database did not take it. Try again in a minute.");
  }
  if (save) {
    refresh();
  }
  return { state: save ? "saved" : "planned", jobs: plan };
}
