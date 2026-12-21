// A real PostgreSQL for the data layer's tests. TEST_DATABASE_URL names a
// throwaway database whose name ends in _test; its job_ledger schema is
// dropped and made again from the repository's own migrations, and the
// dashboard's role is given a login and an invented password for the tests.
import { createHash, randomBytes } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { Client } from "pg";

const REPO = fileURLToPath(new URL("../../../", import.meta.url));
const MIGRATIONS = `${REPO}src/job_ledger/migrations/`;
const MIGRATE = `${REPO}src/job_ledger/migrate.py`;

export const ROLE = "job_ledger_dashboard";

/** The admin address, or null when these tests are to be skipped. */
export function adminUrl(): string | null {
  const url = (process.env.TEST_DATABASE_URL ?? "").trim();
  if (url === "") {
    if (process.env.REQUIRE_POSTGRES_TESTS === "1") {
      throw new Error("REQUIRE_POSTGRES_TESTS is set but TEST_DATABASE_URL is not");
    }
    return null;
  }
  const name = decodeURIComponent(new URL(url).pathname.replace(/^\//, ""));
  if (!name.endsWith("_test")) {
    throw new Error("TEST_DATABASE_URL must name a database whose name ends in _test");
  }
  return url;
}

/** The schema bootstrap of migrate.py, read from that file. */
export function bootstrapSql(): string {
  const match = /^_BOOTSTRAP = """\n([\s\S]*?)"""$/m.exec(readFileSync(MIGRATE, "utf8"));
  if (match === null || match[1] === undefined) {
    throw new Error("migrate.py has no _BOOTSTRAP");
  }
  return match[1];
}

export interface Migration {
  version: number;
  name: string;
  sql: string;
  checksum: string;
}

/** The migration files, in order, as migrate.py reads them. */
export function migrations(): Migration[] {
  return readdirSync(MIGRATIONS)
    .filter((name) => /^\d{4}_[a-z0-9_]+\.sql$/.test(name))
    .sort()
    .map((file) => {
      const sql = readFileSync(`${MIGRATIONS}${file}`, "utf8");
      return {
        version: Number(file.slice(0, 4)),
        name: file.replace(/\.sql$/, ""),
        sql,
        checksum: createHash("sha256").update(sql.replaceAll("\r\n", "\n"), "utf8").digest("hex"),
      };
    });
}

export async function connectAdmin(url: string): Promise<Client> {
  const client = new Client({ connectionString: url });
  await client.connect();
  return client;
}

/** Drops the schema and applies every migration in one transaction, as migrate.py does. */
export async function migrateFresh(admin: Client): Promise<void> {
  // Roles belong to the whole server, and these tests give the dashboard's
  // role a login and a password. Never on Supabase, whatever the database's name.
  const supabase = await admin.query<{ found: boolean }>(
    "select exists (select 1 from pg_roles where rolname = 'supabase_admin') as found",
  );
  if (supabase.rows[0]?.found === true) {
    throw new Error(
      "TEST_DATABASE_URL points at a Supabase server; these tests change server-wide roles " +
        "and run only on a throwaway server; nothing was changed",
    );
  }
  await admin.query("drop schema if exists job_ledger cascade");
  await admin.query("begin");
  try {
    await admin.query(bootstrapSql());
    for (const migration of migrations()) {
      await admin.query(migration.sql);
      await admin.query(
        "insert into job_ledger.schema_migrations (version, name, checksum) values ($1, $2, $3)",
        [migration.version, migration.name, migration.checksum],
      );
    }
    await admin.query("commit");
  } catch (error) {
    await admin.query("rollback");
    throw error;
  }
}

/** Lets the dashboard's role log in with a new invented password; returns its address. */
export async function allowDashboardLogin(admin: Client, url: string): Promise<string> {
  const password = randomBytes(18).toString("hex");
  await admin.query(`alter role ${ROLE} with login password '${password}'`);
  const address = new URL(url);
  address.username = ROLE;
  address.password = password;
  address.search = "";
  return address.toString();
}

/** Takes the login away again, as the role is made (A72). */
export async function endDashboardLogin(admin: Client): Promise<void> {
  await admin.query(`alter role ${ROLE} with nologin password null`);
}
