# job-ledger

A job-search agent whose point is trust: it shows what it checked and estimates what it missed.

- `SPEC.md` is the source of truth for scope, data model, receipts, milestones and the test plan. Its first section, "Assumptions to confirm", lists the choices made for the owner and says which ones the owner has confirmed. Update that section when a choice is confirmed or changed.
- `NEXT_STEPS.md` is the owner's own to-do list.
- `ARCHITECTURE.md` says what each folder holds, what runs when, and where a change goes. Read it before changing code, and keep it true.

## About me and limits

- This is for my own job search. I don't need an interview demo (2026-12-22).
- Free tiers only, and a spending cap on every Claude API run. My Claude plan ends 1 March 2027, so the finished pipeline must run without Claude Code. Keep the model name configurable.
- Code that calls the Claude API with my key fails inside Anthropic's cloud sessions on default network settings. It runs in GitHub Actions or on my laptop, and tests mock it.
- My resume and preferences stay in gitignored profile/. No personal data in commits, logs or fixtures. The repo is public since 2026-12-26, and so are its pull requests and Actions logs; the public site shows only invented data, and my applications only to me, signed in (SPEC.md, A144 and A147).

## Standards

- Public job-board APIs only. No LinkedIn, no logged-in scraping, polite rate limits. Never submit an application; I do that.
- Never invent experience in a resume or answer. Every prep claim links to a source.
- Never call something done without the command and its output. Deploys and new cloud projects only when I say so.

## Working agreements

These come from the project brief and the owner's later instructions.

- The owner works on Windows with Git Bash. Write commands for them in Git Bash syntax.
- Python runs through the project virtual environment (`.venv`, Python 3.13), never a global interpreter. Ask before installing anything system-wide; installs inside the project are fine.
- `.env` must not be read: a permission rule in `.claude/settings.json` denies it. The same file denies reading `backup-passphrase.txt`, where the owner makes the backup passphrase; it must never appear in a session. `.env`, `.venv` and `profile/` are gitignored and stay that way.
- The daily run, and anything that calls the Claude API, runs in GitHub Actions with a repository secret. Agent sessions do not call paid APIs.
- Work on a branch and open a pull request. Nothing is pushed straight to `main`.

## Commands

Run these from the repository root in Git Bash. Each was run and its output checked on 2026-12-18.

- Install: `.venv/Scripts/python.exe -m pip install -c constraints.txt --build-constraint build-constraints.txt -e ".[dev]"`
- Tests: `.venv/Scripts/python.exe -m pytest`. Tests marked `postgres` are skipped when `TEST_DATABASE_URL` is unset; when it is set, it must name a database ending in `_test` on a throwaway server, or they fail: they make, change and drop the two database roles of milestone 4, which belong to the whole server, so they refuse a Supabase server and one where either role can already log in. CI runs them against a PostgreSQL service and fails if they are skipped.
- Lint and format: `.venv/Scripts/python.exe -m ruff check .` and `.venv/Scripts/python.exe -m ruff format .`
- Workflow check: `.venv/Scripts/actionlint.exe`
- Dry run, which reads the placeholder boards and stores nothing: `.venv/Scripts/python.exe -m job_ledger discover --companies config/companies.example.toml --dry-run --show-names`
- Turn a job-board link into a company-list entry, sending no request: `.venv/Scripts/python.exe -m job_ledger add-board LINK --company NAME`, with `--to profile/companies.toml` to append it. (Checked on 2026-12-18.)
- Build the profile text for matching, on the laptop only: `.venv/Scripts/python.exe -m job_ledger build-profile` reads `profile/resume.yaml` and `profile/preferences.toml`, writes `profile/profile_for_matching.md` and prints counts and the two upload commands, never resume or preferences text. (Checked on 2026-12-19.)
- For the owner only (a Claude session never runs these and never sources `.env`): the owner's statuses, in the owner's own Git Bash window after `set -a; . ./.env; set +a`, which loads `OWNER_DATABASE_URL`: `.venv/Scripts/python.exe -m job_ledger shortlist ID`, `applied ID [--on YYYY-MM-DD]`, `dismiss ID --reason TEXT`, `unmark ID` and `marked [ID]`. They log in only as `job_ledger_owner` and never read `DATABASE_URL`. (Checked on 2026-12-20 against a throwaway local database with invented data.)
- For the owner only, in the same window: `.venv/Scripts/python.exe -m job_ledger add-source ID ADDRESS` adds a public page for a shortlisted posting's prep packet to read, and `.venv/Scripts/python.exe -m job_ledger packet ID` prints the packet, which holds suggestions drawn from the profile. (Checked on 2026-12-21 against a throwaway local database with invented data.)
- For the owner only, in the same window: `.venv/Scripts/python.exe -m job_ledger draft ID` (with `--questions FILE` for a form that is not public) asks the next daily run for an application, `.venv/Scripts/python.exe -m job_ledger application ID` writes its tailored resume and answers under `profile/applications/` and prints what they rest on, and `.venv/Scripts/python.exe -m job_ledger approve ID` records the hash of those files. None of them submits anything. (Checked on 2026-12-21 against a throwaway local database with invented data.)
- For the owner only, in the same window: `.venv/Scripts/python.exe -m job_ledger label-sample` (`--anyway` with fewer than 40 matches, or when the last sample has labels) draws about 100 decided postings, `.venv/Scripts/python.exe -m job_ledger label` asks for a yes or no on each with the decision hidden, and `.venv/Scripts/python.exe -m job_ledger accuracy` prints precision and recall once all are labeled. (Checked on 2026-12-21 against a throwaway local database with invented data.)
- For the owner only: a database role's password line, in the owner's own window: `read -rs PW && printf '%s\n' "$PW" | .venv/Scripts/python.exe -m job_ledger role-password job_ledger_owner; unset PW` (or `job_ledger_dashboard`) reads the pasted password without showing it and prints one `alter role ... password 'SCRAM-SHA-256$...'` line for Supabase's SQL editor, never the password. (Checked on 2026-12-20 with an invented password on standard input.)
- Dashboard, from `dashboard/` with Node.js 26: `npm ci`, then `npm run lint`, `npm run typecheck` and `npm test`. `npm test` runs the data layer's tests only when `TEST_DATABASE_URL` names a throwaway `_test` database; they rebuild its schema and give `job_ledger_dashboard` a login, so never point it at Supabase. Build and check with the invented address from `.github/workflows/ci.yml` in `DASHBOARD_DATABASE_URL`: `npm run build`, then `npm run check:build`. Never give the dashboard the production address locally, and never write one into `dashboard/.env.local`. (Checked on 2026-12-20.)
- Workflows that write to Supabase: `daily.yml` (the daily run, switched on by the repository variable `DAILY_RUN_ENABLED`; it passes `--decide`, `--prep`, `--draft`, `--rate` and `--rough`, which call Claude only while the variable `CLAUDE_MONTHLY_BUDGET_USD` is above 0, and `--miss-rate`, which reads the public list at the variable `SECOND_SOURCE_URL` and the boards it revealed in earlier runs, and calls no paid API) and `migrate.yml` (runs when migrations reach `main`).

Test data is invented. Never copy a real job-board response into the repository.
