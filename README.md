# job-ledger

A job-search agent for one person. Its point is trust: it shows what it checked and estimates what it missed.

[SPEC.md](SPEC.md) is the source of truth for scope, data model, receipts, milestones and the test plan. Its first section lists the choices that are still to be confirmed.

## Status

Milestone 1 of 9, discovery, is built. The code reads public job boards on Greenhouse, Lever and Ashby, gives every posting a stable ID, and reports for each run which boards were checked and which postings were seen, new, changed, closed and reopened. Matching against a profile, the other receipts, prep packets, application drafts and the dashboard are later milestones (SPEC.md, section 7).

## Set up

On Windows with Git Bash and Python 3.13:

```bash
py -3.13 -m venv .venv
.venv/Scripts/python.exe -m pip install -c constraints.txt -e ".[dev]"
```

## Try it

A dry run reads the boards in the placeholder list and prints a coverage report. It needs no account, key or database, and it stores nothing.

```bash
.venv/Scripts/python.exe -m job_ledger discover --companies config/companies.example.toml --dry-run --show-names
```

The same dry run can be started from the repository's Actions page ("Discovery dry run"), and it runs on pull requests that change the discovery code.

A run that stores its results needs PostgreSQL: set `DATABASE_URL`, run `python -m job_ledger migrate` once, then run `discover` without `--dry-run`. The daily run belongs in GitHub Actions and arrives with milestone 2.

## Check it

```bash
.venv/Scripts/python.exe -m pytest
.venv/Scripts/python.exe -m ruff check .
.venv/Scripts/python.exe -m ruff format --check .
.venv/Scripts/actionlint.exe
```

Tests use invented data and cannot open a network connection. The tests that need PostgreSQL are skipped unless `TEST_DATABASE_URL` names a database whose name ends in `_test`; CI always runs them.

## How it treats the job boards

- It sends GET requests only, to four documented public API hosts, and never follows a redirect. Nothing in it can submit an application.
- It waits at least 2 seconds between requests to one host, retries at most twice, and does what `Retry-After` asks. A block is recorded and never worked around.
- A read that fails, or cannot be shown to be complete, closes nothing.
- No LinkedIn, and no site that needs a login.

## Privacy

The resume, the preferences and the real company list live in `profile/`, which git ignores, as it does `.env`. Logs and reports name a board by its position in the list unless `--show-names` is given. The default User-Agent holds no name or address.

## Layout

| Path | Holds |
| --- | --- |
| `src/job_ledger/http.py` | the limited HTTP client |
| `src/job_ledger/boards/` | one adapter per job-board system |
| `src/job_ledger/sync.py` | the rules for new, changed, closed and reopened |
| `src/job_ledger/store.py`, `migrate.py`, `migrations/` | PostgreSQL storage |
| `src/job_ledger/discovery.py`, `report.py`, `cli.py` | the run, its report and the command line |
| `config/companies.example.toml` | the placeholder company list |
| `tests/` | the tests |
| `.github/workflows/` | CI and the dry run |
