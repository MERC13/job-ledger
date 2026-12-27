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
      "src/app/applications/import/page.tsx",
      "src/app/applications/page.tsx",
      "src/app/companies/page.tsx",
      "src/app/decisions/page.tsx",
      "src/app/layout.tsx",
      "src/app/listed/page.tsx",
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
    const data = SOURCES.filter((file) => file.name.startsWith("src/data/"));
    expect(data.length).toBeGreaterThan(10);
    for (const file of data) {
      expect(file.text, file.name).toMatch(/^import "server-only";$/m);
    }
  });

  it("keeps the rules apart from the database: they take only types from it", () => {
    for (const file of SOURCES.filter((item) => item.name.startsWith("src/rules/"))) {
      const imports = file.text.match(/^import (?!type )[^;]*;/gm) ?? [];
      expect(imports.filter((line) => line.includes("/data/")), file.name).toEqual([]);
    }
  });

  it("has few client components, which import no data module", () => {
    const client = SOURCES.filter((file) => /^["']use client["'];?$/m.test(file.text));
    expect(client.map((file) => file.name).sort()).toEqual([
      "src/app/error.tsx",
      "src/ui/add-job.tsx",
      "src/ui/apply-day.tsx",
      "src/ui/filter-list.tsx",
      "src/ui/import-form.tsx",
      "src/ui/note-control.tsx",
      "src/ui/saved-notice.tsx",
      "src/ui/site-nav.tsx",
      "src/ui/stage-control.tsx",
      "src/ui/use-save-stage.ts",
    ]);
    for (const file of client) {
      expect(file.text, file.name).not.toMatch(/\/data\//);
    }
  });

  it("writes in one place: five Server Functions, which check who calls and their input before the database", () => {
    const server = SOURCES.filter((file) => /["']use server["']/.test(file.text));
    expect(server.map((file) => file.name)).toEqual(["src/app/actions.ts"]);
    const text = server[0]?.text ?? "";
    const functions = text.split(/^(?=export )/m).slice(1);
    expect(functions.map((body) => /^export async function (\w+)\(/.exec(body)?.[1])).toEqual([
      "saveStage",
      "undoStage",
      "importJobs",
      "addJob",
      "saveNote",
    ]);
    const checks = ["stageChangeFrom(input", "stageUndoFrom(input", "outsideJobsFrom(input", "addedJobFrom(input", "noteChangeFrom(input"];
    for (const [index, check] of checks.entries()) {
      const body = functions[index] ?? "";
      expect(body.indexOf(check), check).toBeGreaterThan(0);
      expect(body.indexOf(check), check).toBeLessThan(body.indexOf("openSource()"));
      // First of all, that the owner calls (A144).
      expect(body.replace(/^.*\n(  const refused .*\n)?/, ""), check).toMatch(/^  if \(!\(await ownerIsHere\(\)\)\) \{\n    return /);
    }
    // Only writes.ts writes, and only adds rows to these four tables.
    const writes = SOURCES.flatMap((file) =>
      [...file.text.matchAll(/\b(insert into|update|delete from|truncate) (job_ledger\.\w+)/g)].map(
        (found) => `${file.name}: ${found[1]} ${found[2]}`,
      ),
    );
    expect([...new Set(writes)].sort()).toEqual([
      "src/data/writes.ts: insert into job_ledger.job_notes",
      "src/data/writes.ts: insert into job_ledger.outside_jobs",
      "src/data/writes.ts: insert into job_ledger.outside_status",
      "src/data/writes.ts: insert into job_ledger.owner_status",
    ]);
    const callers = SOURCES.filter((file) => /withWrite\(/.test(file.text) && file.name !== "src/data/db.ts");
    expect(callers.map((file) => file.name)).toEqual(["src/data/source.ts"]);
  });

  it("shows a control, a note or a reason for a chance only where it has asked who is looking", () => {
    for (const file of SOURCES.filter((item) => item.name.startsWith("src/app/") && item.name.endsWith(".tsx"))) {
      if (/<(AddJob|ApplyDay|ImportForm|JobList|ListedEntry|NoteOf|Scores|StageOf)\b|\.notes?\b/.test(file.text)) {
        expect(file.text, file.name).toMatch(/await ownerIsHere\(\)/);
      }
    }
    // Each control has one component around it, which asks for "owner".
    const users = (control: string) =>
      SOURCES.filter((file) => file.text.includes(`<${control} `)).map((file) => file.name);
    expect(users("StageControl")).toEqual(["src/ui/stage.tsx"]);
    expect(users("NoteControl")).toEqual(["src/ui/note.tsx"]);
  });

  it("renders every page and the layout for each request", () => {
    for (const file of PAGES) {
      expect(file.text, file.name).toMatch(/^export const dynamic = "force-dynamic";$/m);
      expect(file.text, file.name).toMatch(/await openSource\(\)/);
    }
    const open = SOURCES.find((file) => file.name === "src/data/open.ts");
    expect(open?.text).toMatch(/await connection\(\);/);
  });

  it("opens the database in one place, after asking who is looking (A147)", () => {
    const makers = SOURCES.filter((file) => /new Source\(/.test(file.text));
    expect(makers.map((file) => file.name)).toEqual(["src/data/open.ts"]);
    const text = makers[0]?.text ?? "";
    const visitor = text.indexOf("if (!(await ownerIsHere())) {\n    return { state: \"ready\", source: new DemoSource(");
    expect(visitor).toBeGreaterThan(0);
    expect(visitor).toBeLessThan(text.indexOf("readSettings();"));
    // Pages and the shared parts reach data only through openSource().
    for (const file of SOURCES.filter((item) => /^src\/(app|ui)\//.test(item.name))) {
      expect(file.text, file.name).not.toMatch(/^import (?!type )[^;]*\/data\/(db|source|settings|writes|today)"/m);
    }
    // The demo takes nothing but types from the files that query the database.
    for (const name of ["src/data/demo.ts", "src/data/demo-jobs.ts"]) {
      const demo = SOURCES.find((file) => file.name === name)?.text ?? "";
      const imports = demo.match(/^import (?!type )[^;]*;/gm) ?? [];
      const from = imports.map((line) => /"([^"]+)";$/.exec(line)?.[1] ?? "");
      expect(from.filter((path) => !/^(server-only|\.\/demo-jobs|\.\.\/rules\/[a-z-]+)$/.test(path)), name).toEqual([]);
    }
  });

  it("links to its own pages through ui/link.tsx, which loads none ahead of time", () => {
    const importers = SOURCES.filter((file) => /from "next\/link"/.test(file.text));
    expect(importers.map((file) => file.name)).toEqual(["src/ui/link.tsx"]);
    expect(importers[0]?.text).toMatch(/<NextLink \{\.\.\.props\} prefetch=\{false\} \/>/);
  });

  it("searches without loading a new document, which would lose the notice with its Undo", () => {
    const forms = SOURCES.filter((file) => /<form\b[^>]*\baction="/.test(file.text));
    expect(forms.map((file) => file.name)).toEqual([]);
    const searches = SOURCES.filter((file) => /from "next\/form"/.test(file.text));
    expect(searches.map((file) => file.name).sort()).toEqual(["src/app/decisions/page.tsx", "src/app/listed/page.tsx"]);
    for (const file of searches) {
      expect(file.text, file.name).toMatch(/prefetch=\{false\}/);
    }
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
