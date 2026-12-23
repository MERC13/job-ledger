# job-ledger dashboard

A Next.js site that reads the job-ledger database on the server, as the role `job_ledger_dashboard`, and renders every page for each request (SPEC.md, section 2.6, A75 to A89, A123 to A127 and A130 to A137). It stores the jobs the owner tracks and their stages, through the three Server Functions in `src/app/actions.ts`. The role may add rows to `owner_status`, `outside_jobs` and `outside_status` and write nothing else.

| Page | Shows |
| --- | --- |
| Today (`/?show=catch-up&sort=chance`) | the open matches to apply to, best first, with a stage menu; then the verdict on today's run with its gaps, and the postings not judged |
| Simplify list (`/listed?section=data&preferred=1`) | the public list's jobs that suit the owner and are still to apply to, the newest first, with a stage menu |
| Applications (`/applications`) | every job with a stage, found here or elsewhere, grouped by what it needs, and a form that adds one |
| Import (`/applications/import`) | what a Simplify tracker export would add, and a button that saves it |
| Decisions (`/decisions`) | every decision, newest first, 50 a page, with a search and filters |
| Receipts (`/receipts?run=ID`) | sections 6.1 and 6.5 for one run; what only GitHub holds reads "not computed here" |
| Companies (`/companies?day=YYYY-MM-DD`) | one coverage state per company for one day |
| Posting (`/postings/ID`) | the fields, the text, the decisions with their model calls, the events, Claude's estimate, the stage menu and its history |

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
| `src/app/` | the layout, the pages, and `actions.ts`, which saves a stage, an import or a typed job |
| `src/ui/` | the shared parts. Only `stage-select.tsx`, `import-form.tsx` and `add-job.tsx`, and `src/app/error.tsx`, run in the browser; `link.tsx` keeps a list of links from reading the database once for each |
| `src/data/settings.ts` | the only code that reads `DASHBOARD_DATABASE_URL`, and the address rules |
| `src/data/db.ts` | the connection pool, the read-only transaction each page's reads run in, and the one that stores rows |
| `src/data/pg-source.ts` | every query |
| `src/rules/` | the order of the matches, the stages, jobs from elsewhere, the public list's page, the verdict, the schedule, the formats and labels, and the page parameters |
| `tests/unit/`, `tests/db/` | unit tests, and the data layer's tests against PostgreSQL |
| `scripts/check-build.mjs` | the build check |
| `vercel.json` | the functions' region, Cleveland (`cle1`) |
