"use server";

// What this site writes: the stage of an application (SPEC.md, A123), jobs
// from the owner's own list (A131), a job the owner types in (A137), and the
// owner's note on a job (A145).
//
// A Server Function is a public address of its own, so each call is checked
// here, whatever page it came from. Anyone may open the production address, so
// the first check is that the call came to the owner's address, which only the
// owner's Vercel login opens (A144); Next.js refuses a call whose Origin is not
// the address it came to. What a call can do is settled after: the database
// role may add rows to owner_status, outside_jobs, outside_status and
// job_notes, and write nothing else (migration 0018).

import { refresh } from "next/cache";

import { ownerIsHere } from "../data/access";
import { openSource } from "../data/open";
import { noteChangeFrom, type NoteResult } from "../rules/notes";
import { addedJobFrom } from "../rules/outside";
import { outsideJobsFrom, type ImportResult } from "../rules/simplify";
import {
  stageChangeFrom,
  stageLabel,
  stageUndoFrom,
  type SaveResult,
  type StageResult,
} from "../rules/stages";

const VIEW_ONLY = "this address is view only.";

function notSaved(message: string): { saved: false; message: string } {
  return { saved: false, message };
}

export async function saveStage(input: unknown): Promise<StageResult> {
  if (!(await ownerIsHere())) {
    return notSaved(`Not saved: ${VIEW_ONLY}`);
  }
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
  if (result.state === "unknown_posting" || result.state === "changed_since") {
    return notSaved("Not saved: this job is not in the database.");
  }
  // The page is read again, so its lists and counts agree with the change.
  refresh();
  return { saved: true, before: result.before, after: result.after };
}

/** Puts a job back as it was before a change, unless it has changed again since. */
export async function undoStage(input: unknown): Promise<StageResult> {
  if (!(await ownerIsHere())) {
    return notSaved(VIEW_ONLY);
  }
  const undo = stageUndoFrom(input, new Date());
  if (undo === null) {
    return notSaved("this site cannot store the stage it had.");
  }
  const opened = await openSource();
  if (opened.state !== "ready") {
    return notSaved("the database address is not set.");
  }
  let result;
  try {
    result = await opened.source.undoStage(undo.postingId, undo.steps, undo.after);
  } catch {
    return notSaved("the database did not take it. Try again in a minute.");
  }
  if (result.state === "unknown_posting") {
    return notSaved("this job is not in the database.");
  }
  refresh();
  if (result.state === "changed_since") {
    return notSaved(`it has changed since, to "${stageLabel(result.now.stage)}".`);
  }
  return { saved: true, before: result.before, after: result.after };
}

/** Says what importing these jobs would store, and stores it when asked to. */
export async function importJobs(input: unknown, save: unknown): Promise<ImportResult> {
  const refused = (message: string): ImportResult => ({ state: "refused", message });
  if (!(await ownerIsHere())) {
    return refused(`Nothing was saved: ${VIEW_ONLY}`);
  }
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

/** Stores a job the owner typed in, or says why not. */
export async function addJob(input: unknown): Promise<SaveResult> {
  if (!(await ownerIsHere())) {
    return notSaved(`Not added: ${VIEW_ONLY}`);
  }
  const job = addedJobFrom(input, new Date());
  if ("problem" in job) {
    return notSaved(job.problem);
  }
  const opened = await openSource();
  if (opened.state !== "ready") {
    return notSaved("Not added: the database address is not set.");
  }
  let result;
  try {
    result = await opened.source.addJob(job);
  } catch {
    return notSaved("Not added: the database did not take it. Try again in a minute.");
  }
  if (result.state === "already") {
    return notSaved(
      `Not added: ${result.title} at ${result.company} is here already, as "${stageLabel(result.stage)}". ` +
        "Change its stage below. If this is another job, say how it differs in the role, such as its place.",
    );
  }
  refresh();
  return { saved: true, message: `Added: ${job.title} at ${job.company}.` };
}

/** Stores the owner's note on a job, or takes it away when it is empty. */
export async function saveNote(input: unknown): Promise<NoteResult> {
  if (!(await ownerIsHere())) {
    return notSaved(`Not saved: ${VIEW_ONLY}`);
  }
  const change = noteChangeFrom(input);
  if ("problem" in change) {
    return notSaved(change.problem);
  }
  const opened = await openSource();
  if (opened.state !== "ready") {
    return notSaved("Not saved: the database address is not set.");
  }
  let result;
  try {
    result = await opened.source.setNote(change);
  } catch {
    return notSaved("Not saved: the database did not take it. Try again in a minute.");
  }
  if (result.state === "unknown_posting") {
    return notSaved("Not saved: this job is not in the database.");
  }
  refresh();
  return { saved: true };
}
