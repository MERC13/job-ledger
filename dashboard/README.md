# job-ledger dashboard

A Next.js site that reads the job-ledger database on the server, as the role `job_ledger_dashboard`, and renders every page for each request (SPEC.md, section 2.6, A75 to A89, A123 to A127, A130 to A138, A140, A141, A144, A145 and A147). It stores the jobs the owner tracks, their stages and the owner's notes, through the five Server Functions in `src/app/actions.ts`. The real data and the five work only at the running deployment's own address, which stays behind Vercel's login (A144). Anyone may open the production address, where the same pages show invented data and the database is not read (A147). The role may add rows to `owner_status`, `outside_jobs`, `outside_status` and `job_notes` and write nothing else.

| Page | Shows |
| --- | --- |
| Apply next (`/?show=catch-up&sort=chance`) | the open matches and the public list's jobs to apply to, in one order, best first, 30 a page, with the next steps as buttons; then the verdict on today's run with its gaps |
| Simplify list (`/listed?section=data&preferred=1&rest=1`) | for looking things up: every job of the public list that suits the owner and is still to apply to, the newest first, with its rough score |
| Applications (`/applications`) | every job with a stage, found here or elsewhere, in tabs by what it needs, with a search, and a form that adds one |
| Import (`/applications/import`) | what a Simplify tracker export would add, and a button that saves it |
| Decisions (`/decisions`) | every decision, newest first, 50 a page, with a search and filters |
| Receipts (`/receipts?run=ID`) | sections 6.1 and 6.5 for one run; what only GitHub holds reads "not computed here" |
| Companies (`/companies?day=YYYY-MM-DD`) | one coverage state per company for one day |
| Posting (`/postings/ID`) | one job: apply, set its stage, Claude's estimate, the text and the stage history; then its fields, decisions with their model calls, and events |

## Run the checks

From this folder in Git Bash, with Node.js 26:

```bash
npm ci
npm run lint
npm run typecheck
npm test
```

`npm test` runs the unit tests, and runs the data layer's tests only when `TEST_DATABASE_URL` names a throwaway PostgreSQL database whose name ends in `_test`: they drop and rebuild its `job_ledger` schema from `../src/job_ledger/migrations/`, fill it with invented rows, and log in as `job_ledger_dashboard` with a random password that they remove again. `REQUIRE_POSTGRES_TESTS=1` turns a missing database into a failure, as in CI.

The build check makes sure that nothing but Next.js's own `/_global-error`, which renders none of this app's layout, was rendered at build time, and that the build holds no database address. Build and check with the same invented address, the one in `.github/workflows/ci.yml`:

```bash
export DASHBOARD_DATABASE_URL='postgresql://job_ledger_dashboard.canary:canary0build1password@canary-host.example.com:6543/postgres'
npm run build
npm run check:build
unset DASHBOARD_DATABASE_URL
```

Never give a build or a local server the production address, and never write it into a `.env.local` here: Next.js would read it, and no deny rule in `.claude/settings.json` covers that file yet.

## Layout

| Path | Holds |
| --- | --- |
| `src/app/` | the layout, the pages, and `actions.ts`, which saves a stage, an import, a typed job or a note |
| `src/ui/` | the shared parts. `job-entry.tsx` is one job's row on every list, and `job-list.tsx` the rows of Apply next; `stage.tsx` shows a visitor its stage and the owner the menu of `stage-control.tsx`, `apply-day.tsx` its day, both through `use-save-stage.ts`, and `saved-notice.tsx` undoes it. `note.tsx` shows the owner the note of `note-control.tsx`, and a visitor nothing. The files that start with `"use client"` run in the browser, and `tests/unit/static.test.ts` lists them; `link.tsx` keeps a list of links from reading the database once for each |
| `src/styles/` | the look: `tokens.css` names every colour and size, `base.css` plain HTML, `layout.css` what stands around a page, `controls.css` buttons and fields, `ledger.css` a list of jobs, `records.css` tables and text |
| `src/data/` | every query, in one file for each page: its types, its queries and one function that reads it. `runs.ts`, `coverage.ts`, `ratings.ts` and `notes.ts` hold what several pages share |
| `src/data/writes.ts` | everything the site stores, and the only file with an insert |
| `src/data/source.ts` | the list of everything a page can read or store, each in one transaction |
| `src/data/open.ts` | what every page calls first: the database (`source.ts`) for the owner, the demo for anyone else |
| `src/data/demo.ts`, `demo-jobs.ts` | the demo, and its invented companies and jobs. Never copy anything real into them |
| `src/data/access.ts` | whether the owner is looking or a visitor, by the rule in `src/rules/access.ts` |
| `src/data/settings.ts`, `db.ts`, `open.ts` | the only code that reads `DASHBOARD_DATABASE_URL`, with the address rules, and `LOWEST_HOURLY_PAY` (SPEC.md, A148); the connection pool, the read-only transaction and the one that stores rows; and the source, or why there is none |
| `src/rules/` | what can be worked out without the database or the network: the order of the jobs, the one list of them, what a posting says it pays, the stages, whether two jobs are one, the reading of an export, a note and its links, the verdict, the schedule, words and formats, and the page addresses. It takes only types from `src/data/` |
| `tests/unit/`, `tests/db/` | unit tests, and the data layer's tests against PostgreSQL. `tests/db/site.ts` gives each file a database of the invented rows in `seed.ts` |
| `scripts/check-build.mjs` | the build check |
| `vercel.json` | the functions' region, Cleveland (`cle1`) |

## Change something

- **A field on a page.** Add it to the type and the query in that page's file in `src/data/`, then show it in `src/app/`. `npm run typecheck` names every place that has to follow.
- **A new page.** Add a file in `src/data/` with its types, its queries and its read function; a line in `src/data/source.ts`; a folder in `src/app/`, with its link in `src/ui/site-nav.tsx`; and its place in the lists of pages in `tests/unit/static.test.ts` and `scripts/check-build.mjs`.
- **A new control, or a new fact that is the owner's alone.** Show it only where `ownerIsHere()` said so, and start a new Server Function with the same question. To see the demo as a visitor does, start the built site with `VERCEL=1` in front.
- **A new read of the database.** Add it to `Source` and to `DemoSource` in `src/data/demo.ts` with invented data; the type check fails until both have it.
- **A new stage.** Add it to `src/rules/stages.ts`, to `../src/job_ledger/stages.py`, and, with a migration, to the check on both tables that store stages, `owner_status` and `outside_status`. In `stages.ts` it also needs its place in the menu and in a group. A test fails while the two lists differ.
- **Something new to store.** A function in `src/data/writes.ts`, a line in `src/data/source.ts`, and a Server Function in `src/app/actions.ts` that first checks what the browser sent, with a check from `src/rules/`. `tests/unit/static.test.ts` lists every one of these on purpose. The role needs the right to add the row, in a migration.
