// Checks on the source itself: the database address stays on the server
// (SPEC.md, A75, A87 and A88).
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

const ROOT = fileURLToPath(new URL("../..", import.meta.url));
const SRC = join(ROOT, "src");

function files(folder: string): string[] {
  return readdirSync(folder).flatMap((name) => {
    const path = join(folder, name);
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

const SOURCES = files(SRC)
  .filter((path) => /\.(ts|tsx)$/.test(path))
  .map((path) => ({
    name: relative(ROOT, path).replaceAll("\\", "/"),
    text: readFileSync(path, "utf8"),
  }));

const PAGES = SOURCES.filter((file) => /^src\/app\/(.+\/)?(page|layout)\.tsx$/.test(file.name));

describe("the source", () => {
  it("has the pages", () => {
    expect(PAGES.map((file) => file.name).sort()).toEqual([
      "src/app/companies/page.tsx",
      "src/app/decisions/page.tsx",
      "src/app/layout.tsx",
      "src/app/page.tsx",
      "src/app/postings/[id]/page.tsx",
      "src/app/receipts/page.tsx",
    ]);
  });

  it("never names a public environment variable", () => {
    for (const file of SOURCES) {
      expect(file.text, file.name).not.toMatch(/NEXT_PUBLIC_/);
    }
  });

  it("reads the environment and names the address only in settings.ts", () => {
    for (const file of SOURCES) {
      if (file.name === "src/data/settings.ts") {
        continue;
      }
      expect(file.text, file.name).not.toMatch(/process\.env/);
      expect(file.text, file.name).not.toMatch(/DASHBOARD_DATABASE_URL/);
    }
  });

  it("marks every module that reaches the database as server only", () => {
    for (const name of ["db.ts", "open.ts", "pg-source.ts", "settings.ts"]) {
      const file = SOURCES.find((item) => item.name === `src/data/${name}`);
      expect(file?.text, name).toMatch(/^import "server-only";$/m);
    }
  });

  it("has one client component, the error page, which imports no data module", () => {
    const client = SOURCES.filter((file) => /^["']use client["'];?$/m.test(file.text));
    expect(client.map((file) => file.name)).toEqual(["src/app/error.tsx"]);
    expect(client[0]?.text).not.toMatch(/from "\.\.\/data\//);
  });

  it("renders every page and the layout for each request", () => {
    for (const file of PAGES) {
      expect(file.text, file.name).toMatch(/^export const dynamic = "force-dynamic";$/m);
      expect(file.text, file.name).toMatch(/await openSource\(\)/);
    }
    const open = SOURCES.find((file) => file.name === "src/data/open.ts");
    expect(open?.text).toMatch(/await connection\(\);/);
  });

  it("never renders text from the database as HTML", () => {
    for (const file of SOURCES) {
      expect(file.text, file.name).not.toMatch(/dangerouslySetInnerHTML/);
    }
  });

  it("logs only through logFailure", () => {
    for (const file of SOURCES) {
      const calls = file.text.match(/console\.\w+\(/g) ?? [];
      if (file.name === "src/data/db.ts") {
        expect(calls).toEqual(["console.error("]);
      } else {
        expect(calls, file.name).toEqual([]);
      }
    }
  });
});
