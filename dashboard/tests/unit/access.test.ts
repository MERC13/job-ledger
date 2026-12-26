// Who may edit, and that a visitor's call to any Server Function stores
// nothing (SPEC.md, A144).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { isOwnerHost } from "../../src/rules/access";

const asked = vi.hoisted(() => ({ host: null as string | null, opened: 0 }));

vi.mock("next/headers", () => ({
  headers: async () => new Headers(asked.host === null ? {} : { host: asked.host }),
}));
vi.mock("next/cache", () => ({ refresh: () => undefined }));
vi.mock("../../src/data/open", () => ({
  openSource: async () => {
    asked.opened += 1;
    return { state: "unset" };
  },
}));

const { addJob, importJobs, saveNote, saveStage, undoStage } = await import("../../src/app/actions");

const OWNER = "example-abc123-team.vercel.app";
const BRANCH = "example-git-main-team.vercel.app";
const PUBLIC = "example.vercel.app";
const VERCEL = { onVercel: true, ownerHost: OWNER };
const LAPTOP = { onVercel: false, ownerHost: null };

describe("the owner's address", () => {
  it("is the one behind Vercel's login, however it is written", () => {
    expect(isOwnerHost(OWNER, VERCEL)).toBe(true);
    expect(isOwnerHost(` ${OWNER.toUpperCase()} `, VERCEL)).toBe(true);
  });

  it.each([
    PUBLIC,
    BRANCH,
    "example-team.vercel.app",
    "example-def456-team.vercel.app",
    `${OWNER}.example.com`,
    `x${OWNER}`,
    `${OWNER}:443`,
    `${OWNER}, ${PUBLIC}`,
    "localhost",
    "localhost:3000",
    "127.0.0.1",
    "",
    null,
  ])("is not %j on Vercel", (host) => {
    expect(isOwnerHost(host, VERCEL)).toBe(false);
  });

  it("is no address at all when Vercel names none", () => {
    for (const host of [OWNER, PUBLIC, "", "null", null]) {
      expect(isOwnerHost(host, { onVercel: true, ownerHost: null })).toBe(false);
    }
  });

  it("is this machine when the site runs here, and no other", () => {
    for (const host of ["localhost", "localhost:3000", "127.0.0.1:3000", "[::1]:3000"]) {
      expect(isOwnerHost(host, LAPTOP)).toBe(true);
    }
    for (const host of [PUBLIC, OWNER, "localhost.example.com", "192.168.1.5:3000", "", null]) {
      expect(isOwnerHost(host, LAPTOP)).toBe(false);
    }
  });
});

describe("a call to a Server Function", () => {
  const calls = {
    saveStage: () => saveStage({ postingId: "greenhouse:example:1", stage: "interested", appliedOn: null }),
    undoStage: () =>
      undoStage({
        postingId: "greenhouse:example:1",
        before: { stage: "cleared", appliedOn: null },
        after: { stage: "interested", appliedOn: null },
      }),
    importJobs: () => importJobs([], true),
    planJobs: () => importJobs([], false),
    addJob: () => addJob({ company: "Example", title: "Intern", url: "", note: "", stage: "interested", appliedOn: null }),
    saveNote: () => saveNote({ postingId: "greenhouse:example:1", note: "An invented note" }),
  };

  beforeEach(() => {
    vi.stubEnv("VERCEL", "1");
    vi.stubEnv("VERCEL_URL", OWNER);
    // Vercel leaves these two open to everyone, so neither may be the owner's.
    vi.stubEnv("VERCEL_BRANCH_URL", BRANCH);
    vi.stubEnv("VERCEL_PROJECT_PRODUCTION_URL", PUBLIC);
    asked.opened = 0;
  });
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it.each(Object.entries(calls))("%s is refused at the open addresses, before the database", async (_name, call) => {
    for (const host of [PUBLIC, BRANCH, "localhost:3000", null]) {
      asked.host = host;
      expect(await call()).toMatchObject({ message: expect.stringMatching(/this address is view only\.$/) });
    }
    expect(asked.opened).toBe(0);
  });

  it("goes on to the database at the owner's address", async () => {
    asked.host = OWNER;
    expect(await calls.saveStage()).toEqual({ saved: false, message: "Not saved: the database address is not set." });
    expect(await calls.undoStage()).toEqual({ saved: false, message: "the database address is not set." });
    expect(await calls.saveNote()).toEqual({ saved: false, message: "Not saved: the database address is not set." });
    expect(asked.opened).toBe(3);
  });
});
