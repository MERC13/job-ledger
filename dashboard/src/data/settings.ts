// The only module that reads the environment, and so the database address (SPEC.md, A75). It runs on
// the server only: the address never reaches the browser.
import "server-only";

import type { Place } from "../rules/access";

export const DATABASE_URL_NAME = "DASHBOARD_DATABASE_URL";

/** The database role the dashboard logs in as (A72). */
export const DASHBOARD_ROLE = "job_ledger_dashboard";

/** Hosts on this machine, where the test database runs without TLS. */
const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "::1"]);

export interface ConnectionSettings {
  host: string;
  port: number;
  user: string;
  password: string;
  database: string;
  /**
   * TLS for every host but this machine, without checking the certificate,
   * as the pipeline's sslmode=require does (A75). Never plain text to a
   * remote host: pg fails if the server refuses TLS.
   */
  ssl: false | { rejectUnauthorized: false };
}

export type Settings =
  | { state: "unset" }
  | { state: "invalid"; reason: string }
  | { state: "ready"; connection: ConnectionSettings; key: string };

function invalid(reason: string): Settings {
  return { state: "invalid", reason };
}

function decoded(part: string): string | null {
  try {
    return decodeURIComponent(part);
  } catch {
    return null;
  }
}

/**
 * Settings from the address. The reasons never repeat the address, which
 * holds a password. Parameters after the database name are refused, since a
 * driver would let sslmode, sslrootcert, sslcert or sslkey there replace the
 * TLS settings chosen here.
 */
export function settingsFrom(value: string | undefined): Settings {
  const text = (value ?? "").trim();
  if (text === "") {
    return { state: "unset" };
  }
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return invalid("it is not an address of the form postgresql://USER:PASSWORD@HOST:PORT/postgres");
  }
  if (url.protocol !== "postgresql:" && url.protocol !== "postgres:") {
    return invalid("it does not start with postgresql://");
  }
  if (url.search !== "" || url.hash !== "" || text.includes("?") || text.includes("#")) {
    return invalid("it has something after the database name; end it with /postgres");
  }
  const host = url.hostname.replace(/^\[(.*)\]$/, "$1");
  if (host === "") {
    return invalid("it names no host");
  }
  const port = url.port === "" ? 5432 : Number(url.port);
  const user = decoded(url.username);
  const password = decoded(url.password);
  const database = decoded(url.pathname.replace(/^\//, ""));
  if (user === null || password === null || database === null) {
    return invalid("it has a % that does not start an encoded character");
  }
  if (user !== DASHBOARD_ROLE && !user.startsWith(`${DASHBOARD_ROLE}.`)) {
    return invalid(`it does not log in as ${DASHBOARD_ROLE}`);
  }
  if (database === "" || database.includes("/")) {
    return invalid("it names no database");
  }
  const local = LOCAL_HOSTS.has(host.toLowerCase());
  if (!local && password === "") {
    return invalid("it has no password");
  }
  return {
    state: "ready",
    key: text,
    connection: {
      host,
      port,
      user,
      password,
      database,
      ssl: local ? false : { rejectUnauthorized: false },
    },
  };
}

/**
 * Where the site runs, from the names Vercel gives each deployment (A144).
 * VERCEL_URL is the deployment's own generated address. Not VERCEL_BRANCH_URL:
 * Standard Protection leaves the main branch's address open to everyone.
 */
export function readPlace(): Place {
  return {
    onVercel: process.env.VERCEL !== undefined,
    ownerHost: process.env.VERCEL_URL || null,
  };
}

/**
 * The owner's lowest pay in dollars an hour (A148), or null for none. It is a
 * preference of the owner's, so it is a setting and not in the code.
 */
export function readLowestPay(): number | null {
  const pay = Number((process.env.LOWEST_HOURLY_PAY ?? "").trim());
  return Number.isFinite(pay) && pay > 0 ? pay : null;
}

/** The settings from this server's environment, read on each request. */
export function readSettings(): Settings {
  return settingsFrom(process.env[DATABASE_URL_NAME]);
}
