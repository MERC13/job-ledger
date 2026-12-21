// The guard of the data layer's tests (tests/db/database.ts): they drop a
// schema and change a role's password, so they run only against a database
// whose name ends in _test (SPEC.md, section 4).
import { afterEach, describe, expect, it, vi } from "vitest";

import { adminUrl } from "../db/database";

afterEach(() => {
  vi.unstubAllEnvs();
});

function withEnv(url: string, required: string): void {
  vi.stubEnv("TEST_DATABASE_URL", url);
  vi.stubEnv("REQUIRE_POSTGRES_TESTS", required);
}

describe("adminUrl", () => {
  it.each([
    "postgresql://admin:example@127.0.0.1:5432/postgres",
    "postgresql://admin:example@127.0.0.1:5432/job_ledger",
    "postgresql://admin:example@127.0.0.1:5432/x_test_copy",
    "postgresql://admin:example@127.0.0.1:5432/",
  ])("refuses %s, whose database name does not end in _test", (url) => {
    withEnv(url, "");
    expect(() => adminUrl()).toThrow("TEST_DATABASE_URL must name a database whose name ends in _test");
  });

  it("accepts a database whose name ends in _test", () => {
    const url = "postgresql://admin:example@127.0.0.1:5432/x_test";
    withEnv(url, "1");
    expect(adminUrl()).toBe(url);
  });

  it("skips the tests without an address", () => {
    withEnv("  ", "");
    expect(adminUrl()).toBeNull();
  });

  it("fails without an address when REQUIRE_POSTGRES_TESTS=1, as in CI", () => {
    withEnv("", "1");
    expect(() => adminUrl()).toThrow("REQUIRE_POSTGRES_TESTS is set but TEST_DATABASE_URL is not");
  });
});
