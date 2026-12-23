// Checks the output of `next build` (SPEC.md, A75 and A87):
//
// 1. No page was rendered at build time: each one reads the database for
//    each request, so a new run shows without a redeploy. Only Next.js's own
//    routes that render none of this app's layout may be, since the layout
//    reads the database too.
// 2. The browser's files hold no database address, and the whole build holds
//    nothing of the address it was built with.
//
// Run it after `npm run build`, with DASHBOARD_DATABASE_URL set to the same
// invented address the build had, as CI does. Never give it a real one.
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const NEXT = join(ROOT, ".next");
const PAGES = ["/", "/applications", "/applications/import", "/listed", "/decisions", "/receipts", "/companies", "/postings/[id]"];
// Rendered at build time by Next.js itself, without the app's layout: the page
// shown when the root layout fails. /_not-found renders the layout, so it is
// not here.
const BUILD_TIME_ALLOWED = ["/_global-error"];
// Text that a database address, or code that reads one, would leave in the browser's files.
const BROWSER_NEVER = [
  "DASHBOARD_DATABASE_URL",
  "postgres://",
  "postgresql://",
  "pooler.supabase.com",
  "job_ledger_dashboard",
];

const problems = [];

function readJson(name) {
  const path = join(NEXT, name);
  if (!existsSync(path)) {
    problems.push(`.next/${name} is missing: run npm run build first`);
    return null;
  }
  return JSON.parse(readFileSync(path, "utf8"));
}

function files(folder) {
  if (!existsSync(folder)) {
    return [];
  }
  return readdirSync(folder).flatMap((name) => {
    const path = join(folder, name);
    return statSync(path).isDirectory() ? files(path) : [path];
  });
}

function shown(path) {
  return relative(ROOT, path).replaceAll("\\", "/");
}

// 1. Every page exists, and nothing but the allowed routes was prerendered.
const routes = readJson("app-path-routes-manifest.json");
if (routes !== null) {
  const built = new Set(Object.values(routes));
  for (const page of PAGES) {
    if (!built.has(page)) {
      problems.push(`the page ${page} is not in the build`);
    }
  }
}
const prerendered = readJson("prerender-manifest.json");
if (prerendered !== null) {
  const atBuild = [
    ...Object.keys(prerendered.routes ?? {}),
    ...Object.keys(prerendered.dynamicRoutes ?? {}),
  ];
  for (const route of atBuild) {
    if (!BUILD_TIME_ALLOWED.includes(route)) {
      problems.push(`the route ${route} was rendered at build time; it must be rendered per request`);
    }
  }
}

// 2a. The browser's files.
const browserFiles = files(join(NEXT, "static"));
if (browserFiles.length === 0) {
  problems.push(".next/static is empty: run npm run build first");
}
for (const path of browserFiles) {
  const text = readFileSync(path, "latin1");
  for (const word of BROWSER_NEVER) {
    if (text.includes(word)) {
      problems.push(`${shown(path)} holds "${word}"`);
    }
  }
}

// 2b. The whole build, for the address it was built with.
const address = (process.env.DASHBOARD_DATABASE_URL ?? "").trim();
if (address === "") {
  problems.push(
    "DASHBOARD_DATABASE_URL is not set: build and check with the same invented address, as CI does",
  );
} else {
  let parsed = null;
  try {
    parsed = new URL(address);
  } catch {
    problems.push("DASHBOARD_DATABASE_URL is not an address");
  }
  if (parsed !== null) {
    const secrets = [
      ["the address", address],
      ["its password", decodeURIComponent(parsed.password)],
      ["its host", parsed.hostname],
    ].filter(([, value]) => value.length >= 8);
    if (secrets.length < 3) {
      problems.push("give the check an invented address with a password and a host of 8 characters or more");
    }
    const everything = files(NEXT).filter((path) => !shown(path).startsWith(".next/cache/"));
    for (const path of everything) {
      const text = readFileSync(path, "latin1");
      for (const [name, value] of secrets) {
        if (text.includes(value)) {
          problems.push(`${shown(path)} holds ${name}`);
        }
      }
    }
    console.log(`checked ${everything.length} build files for the address`);
  }
}

console.log(`checked ${browserFiles.length} browser files and ${PAGES.length} pages`);
if (problems.length > 0) {
  for (const problem of problems) {
    console.error(`check-build: ${problem}`);
  }
  process.exit(1);
}
console.log("check-build: no page rendered at build time; no database address in the build");
