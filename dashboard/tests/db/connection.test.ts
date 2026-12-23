// The one way the site reaches the database (SPEC.md, A75, A88): its role, its
// transactions, and what a failure says.
import { connect, createServer, type AddressInfo, type Socket } from "node:net";

import { Client } from "pg";
import { describe, expect, it, vi } from "vitest";

import { DatabaseError, withSnapshot, WrongRoleError } from "../../src/data/db";
import { settingsFrom, type ConnectionSettings } from "../../src/data/settings";
import { Source } from "../../src/data/source";
import { adminUrl, bootstrapSql, migrations, ROLE } from "./database";
import { P } from "./seed";
import { NO_DATABASE, useSite } from "./site";

/** A TCP proxy to the database whose connections can be reset (RST) at will. */
async function resettableProxy(host: string, port: number) {
  const sockets: Socket[] = [];
  const server = createServer((inbound) => {
    const outbound = connect(port, host);
    sockets.push(inbound, outbound);
    for (const socket of [inbound, outbound]) {
      socket.on("error", () => undefined);
    }
    inbound.pipe(outbound);
    outbound.pipe(inbound);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    port: (server.address() as AddressInfo).port,
    reset(): void {
      for (const socket of sockets) {
        socket.resetAndDestroy();
      }
    },
    close(): Promise<void> {
      return new Promise((resolve) => server.close(() => resolve()));
    },
  };
}

describe("the migration files", () => {
  it("are read with migrate.py's bootstrap", () => {
    expect(bootstrapSql()).toContain("create schema if not exists job_ledger;");
    const versions = migrations().map((item) => item.version);
    expect(versions.length).toBeGreaterThanOrEqual(15);
    expect(versions).toEqual(versions.map((_, at) => at + 1));
  });
});

describe.skipIf(NO_DATABASE)("the connection as job_ledger_dashboard", () => {
  const site = useSite();

  it("logs in as the dashboard's role, without TLS on this machine", async () => {
    const settings = settingsFrom(site.dashboardUrl);
    expect(settings.state === "ready" && settings.connection.user).toBe(ROLE);
    expect(settings.state === "ready" && settings.connection.ssl).toBe(false);
    const client = new Client({ connectionString: site.dashboardUrl });
    await client.connect();
    try {
      const { rows } = await client.query("select current_user as user, current_setting('default_transaction_read_only') as ro");
      expect(rows).toEqual([{ user: ROLE, ro: "on" }]);
      await expect(
        client.query("insert into job_ledger.owner_status (posting_id, status) values ($1, 'shortlisted')", [P.controls]),
      ).rejects.toMatchObject({ code: expect.stringMatching(/^(25006|42501)$/) });
    } finally {
      await client.end();
    }
  });

  it("reads in a read-only repeatable-read transaction, whatever the role's default", async () => {
    const settings = settingsFrom(site.dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    await site.admin.query(`alter role ${ROLE} set default_transaction_read_only = off`);
    try {
      const seen = await withSnapshot(`${site.dashboardUrl}#default-off`, settings.connection, (query) =>
        query(
          "select current_setting('transaction_read_only') as ro, current_setting('transaction_isolation') as isolation",
        ),
      );
      expect(seen).toEqual([{ ro: "on", isolation: "repeatable read" }]);
      const write = await withSnapshot(`${site.dashboardUrl}#default-off-write`, settings.connection, (query) =>
        query("insert into job_ledger.owner_status (posting_id, status) values ($1, 'shortlisted')", [P.controls]),
      ).catch((error: unknown) => error);
      expect(write).toBeInstanceOf(DatabaseError);
      expect((write as DatabaseError).code).toBe("25006");
    } finally {
      await site.admin.query(`alter role ${ROLE} set default_transaction_read_only = on`);
    }
  });

  it("refuses to read as any other role", async () => {
    const url = new URL(adminUrl() as string);
    const connection: ConnectionSettings = {
      host: url.hostname,
      port: Number(url.port || 5432),
      user: decodeURIComponent(url.username),
      password: decodeURIComponent(url.password),
      database: decodeURIComponent(url.pathname.slice(1)),
      ssl: false,
    };
    const other = new Source(`${url.href}#admin`, connection);
    await expect(other.freshness()).rejects.toBeInstanceOf(WrongRoleError);
  });

  it("gives a DatabaseError without the server's message when the login fails", async () => {
    const settings = settingsFrom(site.dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    const wrong = new Source(`${site.dashboardUrl}#wrong`, { ...settings.connection, database: "no_such_database_test" });
    const failure = await wrong.freshness().catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(DatabaseError);
    expect((failure as Error).message).toBe("database error (SQLSTATE 3D000)");
  });

  it("closes a connection whose read failed, so the next read on it works", async () => {
    const settings = settingsFrom(site.dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    const key = `${site.dashboardUrl}#after-failure`;
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      const failure = await withSnapshot(key, settings.connection, (query) => query("select 1/0")).catch(
        (error: unknown) => error,
      );
      expect(failure).toBeInstanceOf(DatabaseError);
      expect((failure as DatabaseError).code).toBe("22012");
      // Returned to the pool, the connection would still be in the failed
      // transaction, and this read would fail with 25P02.
      const after = await withSnapshot(key, settings.connection, (query) => query("select 1 as one"));
      expect(after).toEqual([{ one: 1 }]);
      expect(spy.mock.calls).toEqual([["dashboard: database error (SQLSTATE 22012)"]]);
    } finally {
      spy.mockRestore();
    }
  });

  it("fails a read whose connection is reset, with one line logged and no unhandled error", async () => {
    const settings = settingsFrom(site.dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    const proxy = await resettableProxy(settings.connection.host, settings.connection.port);
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      const failure = await withSnapshot(
        `${site.dashboardUrl}#reset`,
        { ...settings.connection, host: "127.0.0.1", port: proxy.port },
        (query) => {
          const sleeping = query("select pg_sleep(5)");
          setTimeout(() => proxy.reset(), 300);
          return sleeping;
        },
      ).catch((error: unknown) => error);
      expect(failure).toBeInstanceOf(DatabaseError);
      expect((failure as Error).message).toBe("database connection failed (ECONNRESET)");
      // The client's own "error" events come with the failure; an unhandled
      // one would fail this run (Vitest reports unhandled errors).
      await new Promise((resolve) => setTimeout(resolve, 200));
      expect(spy.mock.calls).toEqual([["dashboard: database connection failed (ECONNRESET)"]]);
    } finally {
      spy.mockRestore();
      await proxy.close();
    }
  });

  it("logs one line when the server closes an idle pooled connection, then reads again", async () => {
    const settings = settingsFrom(site.dashboardUrl);
    if (settings.state !== "ready") {
      throw new Error("unreachable");
    }
    const key = `${site.dashboardUrl}#idle`;
    const [held] = await withSnapshot(key, settings.connection, (query) =>
      query<{ pid: number }>("select pg_backend_pid() as pid"),
    );
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      // The connection waits idle in the pool; the pool's own "error"
      // listener must take the event, or it would end the process.
      await site.admin.query("select pg_terminate_backend($1)", [held?.pid]);
      await vi.waitFor(() => expect(spy).toHaveBeenCalled(), { timeout: 5_000, interval: 20 });
      await new Promise((resolve) => setTimeout(resolve, 200));
      expect(spy.mock.calls).toEqual([["dashboard: database error (SQLSTATE 57P01)"]]);
      const again = await withSnapshot(key, settings.connection, (query) =>
        query<{ pid: number }>("select pg_backend_pid() as pid"),
      );
      expect(again[0]?.pid).not.toBe(held?.pid);
    } finally {
      spy.mockRestore();
    }
  });
});
