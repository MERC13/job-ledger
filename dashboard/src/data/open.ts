// How a page gets its data. Every page and the layout call this first: it
// waits for a real request (connection()), so nothing is read at build time
// and a new run shows without a redeploy (A87).
//
// This is also where a visitor and the owner part (SPEC.md, A147): only the
// owner's address gets the database. Everyone else gets invented data, before
// the database address is even read, so no page can show a visitor a real row.
import "server-only";

import { connection } from "next/server";

import { ownerIsHere } from "./access";
import { DemoSource } from "./demo";
import { readSettings } from "./settings";
import { Source, type SourceApi } from "./source";

export type Opened =
  | { state: "unset" }
  | { state: "invalid"; reason: string }
  | { state: "ready"; source: SourceApi };

export async function openSource(): Promise<Opened> {
  await connection();
  if (!(await ownerIsHere())) {
    return { state: "ready", source: new DemoSource(new Date()) };
  }
  const settings = readSettings();
  if (settings.state !== "ready") {
    return settings;
  }
  return { state: "ready", source: new Source(settings.key, settings.connection) };
}
