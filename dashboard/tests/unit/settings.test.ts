// Reading DASHBOARD_DATABASE_URL (SPEC.md, A75). Every address here is invented.
import { afterEach, describe, expect, it, vi } from "vitest";

import { readSettings, settingsFrom } from "../../src/data/settings";

const PASSWORD = "Invented0Password1For2Tests";
const REMOTE = `postgresql://job_ledger_dashboard.exampleref:${PASSWORD}@pooler.example.com:6543/postgres`;

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("settingsFrom", () => {
  it.each([undefined, "", "   "])("treats %j as not set", (value) => {
    expect(settingsFrom(value)).toEqual({ state: "unset" });
  });

  it("connects to a remote host with TLS, without checking the certificate (A75)", () => {
    const settings = settingsFrom(REMOTE);
    expect(settings).toEqual({
      state: "ready",
      key: REMOTE,
      connection: {
        host: "pooler.example.com",
        port: 6543,
        user: "job_ledger_dashboard.exampleref",
        password: PASSWORD,
        database: "postgres",
        ssl: { rejectUnauthorized: false },
      },
    });
  });

  it("accepts postgres:// too and decodes the password", () => {
    const settings = settingsFrom(
      "postgres://job_ledger_dashboard.exampleref:a%40b%3Ac@db.example.com/postgres",
    );
    expect(settings.state).toBe("ready");
    if (settings.state === "ready") {
      expect(settings.connection.password).toBe("a@b:c");
      expect(settings.connection.port).toBe(5432);
      expect(settings.connection.ssl).toEqual({ rejectUnauthorized: false });
    }
  });

  it.each(["localhost", "127.0.0.1", "[::1]", "LOCALHOST"])(
    "connects to %s on this machine without TLS",
    (host) => {
      const settings = settingsFrom(`postgresql://job_ledger_dashboard:x@${host}:5432/db_test`);
      expect(settings.state).toBe("ready");
      if (settings.state === "ready") {
        expect(settings.connection.ssl).toBe(false);
        expect(settings.connection.host).toBe(host === "[::1]" ? "::1" : host);
      }
    },
  );

  it("allows an empty password only on this machine", () => {
    expect(settingsFrom("postgresql://job_ledger_dashboard@localhost/db_test").state).toBe("ready");
    expect(settingsFrom("postgresql://job_ledger_dashboard@db.example.com/postgres")).toEqual({
      state: "invalid",
      reason: "it has no password",
    });
  });

  it.each([
    "sslmode=disable",
    "sslmode=no-verify",
    "sslrootcert=/tmp/x.crt",
    "sslcert=/tmp/x.crt",
    "sslkey=/tmp/x.key",
    "uselibpqcompat=true&sslmode=require",
    "options=-c%20default_transaction_read_only%3Doff",
    "",
  ])("refuses parameters after the database name: ?%s", (parameters) => {
    expect(settingsFrom(`${REMOTE}?${parameters}`)).toEqual({
      state: "invalid",
      reason: "it has something after the database name; end it with /postgres",
    });
  });

  it("refuses a fragment", () => {
    expect(settingsFrom(`${REMOTE}#x`).state).toBe("invalid");
  });

  it.each([
    ["not an address", "it is not an address of the form postgresql://USER:PASSWORD@HOST:PORT/postgres"],
    ["mysql://job_ledger_dashboard:x@db.example.com/postgres", "it does not start with postgresql://"],
    ["https://job_ledger_dashboard:x@db.example.com/postgres", "it does not start with postgresql://"],
    [`postgresql://postgres.exampleref:${PASSWORD}@pooler.example.com:5432/postgres`, "it does not log in as job_ledger_dashboard"],
    [`postgresql://job_ledger_owner.exampleref:${PASSWORD}@pooler.example.com:5432/postgres`, "it does not log in as job_ledger_dashboard"],
    [`postgresql://job_ledger_dashboardx:${PASSWORD}@pooler.example.com:5432/postgres`, "it does not log in as job_ledger_dashboard"],
    [`postgresql://job_ledger_dashboard.exampleref:${PASSWORD}@pooler.example.com:6543/`, "it names no database"],
    [`postgresql://job_ledger_dashboard.exampleref:%E0%A4%A@pooler.example.com/postgres`, "it has a % that does not start an encoded character"],
  ])("refuses %s", (value, reason) => {
    expect(settingsFrom(value)).toEqual({ state: "invalid", reason });
  });

  it("never repeats the address, its password or its host in a reason", () => {
    const values = [
      `${REMOTE}?sslmode=disable`,
      REMOTE.replace("job_ledger_dashboard", "postgres"),
      REMOTE.replace("/postgres", "/"),
      REMOTE.replace("postgresql:", "mysql:"),
    ];
    for (const value of values) {
      const settings = settingsFrom(value);
      expect(settings.state).toBe("invalid");
      const reason = settings.state === "invalid" ? settings.reason : "";
      expect(reason).not.toContain(PASSWORD);
      expect(reason).not.toContain("pooler.example.com");
      expect(reason).not.toContain("exampleref");
    }
  });
});

describe("readSettings", () => {
  it("reads DASHBOARD_DATABASE_URL from the environment on each call", () => {
    vi.stubEnv("DASHBOARD_DATABASE_URL", "");
    expect(readSettings()).toEqual({ state: "unset" });
    vi.stubEnv("DASHBOARD_DATABASE_URL", REMOTE);
    expect(readSettings().state).toBe("ready");
  });
});
