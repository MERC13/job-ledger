// The connection pool and the one way pages query the database (SPEC.md, A75
// and A88). Server only. Queries go through Supabase's transaction pooler:
// plain parameterized queries, never a named prepared statement, and no
// session state kept between transactions.
import "server-only";

import { attachDatabasePool } from "@vercel/functions";
import { Pool, type PoolClient } from "pg";

import { DASHBOARD_ROLE, type ConnectionSettings } from "./settings";

/**
 * A database failure, with nothing from the server's message: messages can
 * name hosts and users, and values from rows. Only the SQLSTATE, or the
 * network error's code, is kept.
 */
export class DatabaseError extends Error {
  readonly code: string | null;

  constructor(code: string | null) {
    super(
      code === null
        ? "database error"
        : /^E[A-Z]+$/.test(code)
          ? `database connection failed (${code})`
          : `database error (SQLSTATE ${code})`,
    );
    this.name = "DatabaseError";
    this.code = code;
  }
}

/** The dashboard logged in as a role other than its own (A72). */
export class WrongRoleError extends Error {
  constructor() {
    super(`the database address does not log in as ${DASHBOARD_ROLE}`);
    this.name = "WrongRoleError";
  }
}

/** A failure turned into one that carries no text from the server. */
export function sanitized(error: unknown): DatabaseError | WrongRoleError {
  if (error instanceof DatabaseError || error instanceof WrongRoleError) {
    return error;
  }
  const code =
    typeof error === "object" && error !== null && "code" in error ? error.code : undefined;
  const kept =
    typeof code === "string" && (/^[0-9A-Z]{5}$/.test(code) || /^E[A-Z]+$/.test(code))
      ? code
      : null;
  return new DatabaseError(kept);
}

/** The one line logged for a failure: fixed words and a code, never a row or an address. */
export function logFailure(error: DatabaseError | WrongRoleError): void {
  console.error(`dashboard: ${error.message}`);
}

export type Query = <Row>(text: string, values?: readonly unknown[]) => Promise<Row[]>;

let current: { key: string; pool: Pool } | null = null;

function poolFor(key: string, settings: ConnectionSettings): Pool {
  if (current !== null && current.key === key) {
    return current.pool;
  }
  if (current !== null) {
    void current.pool.end().catch(() => undefined);
  }
  const pool = new Pool({
    host: settings.host,
    port: settings.port,
    user: settings.user,
    password: settings.password,
    database: settings.database,
    ssl: settings.ssl,
    // Small: Vercel runs many instances, and the Free plan's pooler takes 200 clients.
    max: 2,
    idleTimeoutMillis: 10_000,
    connectionTimeoutMillis: 10_000,
    // The role stops a statement after 20 seconds; this stops waiting too.
    query_timeout: 25_000,
  });
  // An idle connection that fails must not end the process; it is logged
  // without the server's message and the pool makes a new one.
  pool.on("error", (error) => logFailure(sanitized(error)));
  // Closes idle connections before Vercel suspends the function.
  attachDatabasePool(pool);
  current = { key, pool };
  return pool;
}

/**
 * Runs the reads of one page in one read-only transaction, so they all see
 * the same snapshot.
 */
export function withSnapshot<T>(
  key: string,
  settings: ConnectionSettings,
  read: (query: Query) => Promise<T>,
): Promise<T> {
  return inTransaction(key, settings, "isolation level repeatable read read only", read);
}

/**
 * Runs one change. The role's transactions are read-only unless they ask to
 * write, as this one does; its grants then allow one table's new rows (A123).
 */
export function withWrite<T>(
  key: string,
  settings: ConnectionSettings,
  write: (query: Query) => Promise<T>,
): Promise<T> {
  return inTransaction(key, settings, "isolation level read committed read write", write);
}

/**
 * One transaction, after checking that the login is the dashboard's role.
 * Any failure comes out as a DatabaseError or WrongRoleError.
 */
async function inTransaction<T>(
  key: string,
  settings: ConnectionSettings,
  mode: "isolation level repeatable read read only" | "isolation level read committed read write",
  work: (query: Query) => Promise<T>,
): Promise<T> {
  let client: PoolClient | null = null;
  let failed = false;
  // A connection that breaks while it is checked out (a reset between Vercel
  // and the pooler, say) also emits "error" on the client, besides failing
  // the query. The pool listens only while a client is idle, so without this
  // the event would end the process. The read fails, and is logged, below.
  const onError = (): void => {
    failed = true;
  };
  try {
    client = await poolFor(key, settings).connect();
    client.on("error", onError);
    const held = client;
    const query: Query = async <Row,>(text: string, values: readonly unknown[] = []) => {
      // A text and its values only: pg makes a named prepared statement
      // only when given a name, which the transaction pooler cannot keep.
      const result = await held.query(text, values as unknown[]);
      return result.rows as Row[];
    };
    await query(`begin ${mode}`);
    const [who] = await query<{ user: string }>("select current_user as user");
    if (who?.user !== DASHBOARD_ROLE) {
      throw new WrongRoleError();
    }
    const value = await work(query);
    await query("commit");
    return value;
  } catch (error) {
    failed = true;
    const clean = sanitized(error);
    logFailure(clean);
    throw clean;
  } finally {
    if (client !== null) {
      client.removeListener("error", onError);
      // A failed connection is closed rather than handed to the next page.
      client.release(failed);
    }
  }
}

/** Closes the pool; for tests. */
export async function closePool(): Promise<void> {
  if (current !== null) {
    const { pool } = current;
    current = null;
    await pool.end();
  }
}

/** A jsonb array of texts, as a query returns it. */
export function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}
