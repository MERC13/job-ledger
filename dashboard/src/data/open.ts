// How a page gets its data. Every page and the layout call this first: it
// waits for a real request (connection()), so nothing is read at build time
// and a new run shows without a redeploy (A87).
import "server-only";

import { connection } from "next/server";

import { PgSource } from "./pg-source";
import { readSettings } from "./settings";
import type { DashboardSource } from "./source";

export type Opened =
  | { state: "unset" }
  | { state: "invalid"; reason: string }
  | { state: "ready"; source: DashboardSource };

export async function openSource(): Promise<Opened> {
  await connection();
  const settings = readSettings();
  if (settings.state !== "ready") {
    return settings;
  }
  return { state: "ready", source: new PgSource(settings.key, settings.connection) };
}
