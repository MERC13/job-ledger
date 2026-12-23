// How a page gets its data. Every page and the layout call this first: it
// waits for a real request (connection()), so nothing is read at build time
// and a new run shows without a redeploy (A87).
import "server-only";

import { connection } from "next/server";

import { readSettings } from "./settings";
import { Source } from "./source";

export type Opened =
  | { state: "unset" }
  | { state: "invalid"; reason: string }
  | { state: "ready"; source: Source };

export async function openSource(): Promise<Opened> {
  await connection();
  const settings = readSettings();
  if (settings.state !== "ready") {
    return settings;
  }
  return { state: "ready", source: new Source(settings.key, settings.connection) };
}
