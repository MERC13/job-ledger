// What a database failure becomes before it is logged or thrown (SPEC.md, A88).
import { afterEach, describe, expect, it, vi } from "vitest";

import { DatabaseError, logFailure, sanitized, WrongRoleError } from "../../src/data/db";

afterEach(() => {
  vi.restoreAllMocks();
});

function serverError(message: string, code?: unknown): Error {
  return Object.assign(new Error(message), code === undefined ? {} : { code });
}

describe("sanitized", () => {
  it("keeps a SQLSTATE and drops the server's message", () => {
    const error = sanitized(
      serverError('permission denied for table postings (host pooler.example.com, value "Example Alpha")', "42501"),
    );
    expect(error).toBeInstanceOf(DatabaseError);
    expect(error.message).toBe("database error (SQLSTATE 42501)");
  });

  it("keeps a network error's code", () => {
    const error = sanitized(serverError("connect ECONNREFUSED 10.0.0.1:6543", "ECONNREFUSED"));
    expect(error.message).toBe("database connection failed (ECONNREFUSED)");
  });

  it.each([
    ["no code", serverError("password authentication failed for user job_ledger_dashboard.exampleref")],
    ["a code that is not a SQLSTATE", serverError("x", "postgresql://u:p@db.example.com/postgres")],
    ["a number for a code", serverError("x", 42)],
    ["a string thrown", "Example Alpha"],
    ["nothing thrown", undefined],
  ])("keeps nothing from %s", (_name, thrown) => {
    const error = sanitized(thrown);
    expect(error.message).toBe("database error");
  });

  it("passes its own errors through", () => {
    const wrong = new WrongRoleError();
    expect(sanitized(wrong)).toBe(wrong);
    expect(wrong.message).toBe("the database address does not log in as job_ledger_dashboard");
  });
});

describe("logFailure", () => {
  it("logs one line of fixed words and a code", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    logFailure(sanitized(serverError('duplicate key value "Example Alpha"', "23505")));
    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy.mock.calls[0]).toEqual(["dashboard: database error (SQLSTATE 23505)"]);
  });
});
