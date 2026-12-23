# job-ledger

A job-search agent for one person. Its point is trust: it shows what it checked and estimates what it missed.

[SPEC.md](SPEC.md) is the source of truth for scope, data model, receipts, milestones and the test plan. Its first section lists the choices that are still to be confirmed.

## Status

Milestones 1 and 2 are built. Milestone 3 (matching) is built and judged its first postings on 2026-12-22 (SPEC.md, section 9): the profile builder and free rules, the Claude matcher with its spending limits, and `--decide` in the daily run. The storage milestone is built: a weekly encrypted backup that is restored and compared as soon as it is made, and removal of posting text 90 days after a posting stops being listed. The code reads public job boards on Greenhouse, Lever and Ashby, gives every posting a stable ID, and reports for each run which boards were checked and which postings were seen, new, changed, closed and reopened, and whether each company was covered. A daily run in GitHub Actions stores the results in PostgreSQL and, once the profile and the preferences are uploaded, gives every open posting a decision: a no-match by a free rule, a match or no-match by Claude, or "not decided" with its cause. Claude is called only while the monthly budget is above 0. Milestone 4's first part is built: a command-line tool with which the owner shortlists, marks applied and dismisses postings, and two database roles of the project's own, one that may only read (for the dashboard) and one that may only add the owner's statuses. Its second part, the dashboard, is built and waits for its Vercel project (NEXT_STEPS.md, item 6): a view-only Next.js site in `dashboard/` that reads the database on the server as the read-only role and shows today's verdict and matches, every decision, the coverage and spending receipts of each run, each company's coverage by day, and each posting with the commands that mark it. Milestones 7 and 8 are built and wait for their first real use. For a posting the owner shortlists, the daily run makes a prep packet whose every claim is quoted and linked. For one the owner asks about, it chooses lines of the resume and drafts answers, and rejects every sentence that the profile does not support; the owner edits, approves and submits. Milestone 6 is built and waits for its labels: the owner labels about 100 decided postings with the decision hidden, and the tool works out the matcher's precision and recall with their ranges. Milestone 5 is built: each daily run compares the boards with a public list of internships kept by other people, estimates the share of jobs the tool's own reading missed, and names the ones it missed. The boards those are on join the next daily run, which stores only their postings that pass the free rules and counts them apart from the owner's list. The site also tracks applications made elsewhere, from a Simplify export the owner uploads there or typed in one by one, and has a page of the public list's internships that suit the owner, most of them on systems the tool cannot read.

## Set up

On Windows with Git Bash and Python 3.13:

```bash
py -3.13 -m venv .venv
.venv/Scripts/python.exe -m pip install -c constraints.txt --build-constraint build-constraints.txt -e ".[dev]"
```

`constraints.txt` pins every installed package, and `build-constraints.txt` pins what pip installs to build the two packages that come as source.

## Try it

A dry run reads the boards in the placeholder list and prints a coverage report. It needs no account, key or database, and it stores nothing.

```bash
.venv/Scripts/python.exe -m job_ledger discover --companies config/companies.example.toml --dry-run --show-names
```

The same dry run can be started from the repository's Actions page ("Discovery dry run"), and it runs on pull requests that change the discovery code.

A run that stores its results needs PostgreSQL. Set `DATABASE_URL`, apply the schema once, then run `discover` without `--dry-run`:

```bash
.venv/Scripts/python.exe -m job_ledger migrate
.venv/Scripts/python.exe -m job_ledger discover --companies config/companies.example.toml
```

The daily run happens in GitHub Actions ("Daily run"), with the private company list and the database address as repository secrets. Its schedule waits until the repository variable `DAILY_RUN_ENABLED` is `true`. Changes to the migrations are applied to the database by "Migrate the database" when they reach `main`.

The daily run passes `--decide`: after the last board it decides the open postings, with the free rules first and then Claude, within a cap per run and a 31-day budget. That needs the Claude key, the profile and the preferences as repository secrets, so it runs in GitHub Actions only; the laptop holds no Claude key. While `CLAUDE_MONTHLY_BUDGET_USD` is unset or 0, nothing calls Claude. SPEC.md lists the secrets and variables (section 4) and the spending rules (section 6.5).

After reading the boards, the daily run removes the description of every posting that closed, or whose board left the list, more than 90 days ago, and reports the database's size against the Supabase Free plan's 500 MB: a warning above 400 MB, a failed run above 450 MB. Rows, dates and decisions stay, and a posting read again gets its text back. With `DATABASE_URL` set, `prune-text --dry-run` shows what would be removed and changes nothing (SPEC.md, A32 and A60 to A67):

```bash
.venv/Scripts/python.exe -m job_ledger prune-text --dry-run
```

To add a company, give `add-board` a link to its job board or to one of its postings. It prints the list entry and sends no request; `--to` appends it to a list file:

```bash
.venv/Scripts/python.exe -m job_ledger add-board https://jobs.lever.co/leverdemo --company "Lever demo"
.venv/Scripts/python.exe -m job_ledger add-board LINK --company NAME --to profile/companies.toml
```

A link to a system that is not read yet, such as Workday, still gives an entry, so the company is reported every day as not covered. Links to Greenhouse's EU host and Workable's `/j/` short links are refused.

To stop tracking a company, delete its entry or set `enabled = false`, then set the `COMPANIES_TOML` secret again. After the next run its postings no longer count as open.

Matching reads a profile built from the resume, without contact details. `build-profile` runs on the laptop and sends nothing: it reads `profile/resume.yaml` (RenderCV's format) and `profile/preferences.toml`, writes `profile/profile_for_matching.md`, and prints counts and the commands that upload both files as secrets. Read the written file before uploading it.

```bash
.venv/Scripts/python.exe -m job_ledger build-profile
```

The owner tracks applications on the dashboard, with a menu beside each job. The same table can be written from the laptop. These commands read only `OWNER_DATABASE_URL`, an address that logs in as the role `job_ledger_owner`, and refuse any other login; the code does not read `.env`, so load it into the shell first. A shortlisted or applied posting keeps its text past the 90 days, and a repeat of the current status writes nothing (SPEC.md, A69 to A74):

```bash
set -a; . ./.env; set +a
.venv/Scripts/python.exe -m job_ledger shortlist ID
.venv/Scripts/python.exe -m job_ledger applied ID --on 2027-01-15
.venv/Scripts/python.exe -m job_ledger dismiss ID --reason "Too far to commute"
.venv/Scripts/python.exe -m job_ledger unmark ID
.venv/Scripts/python.exe -m job_ledger marked
```

Without `--on`, `applied` records today. `marked ID` shows one posting's history. These commands exit 0 when done, also when nothing needed writing, 2 on a usage or configuration error (such as an unknown ID or a login as another role) and 3 on a database error (such as a waiting migration or a refused password). The two roles cannot log in until the owner gives each a password: `role-password` reads it as one line on standard input and prints the one `alter role` line to run in Supabase's SQL editor, which holds a SCRAM secret made from the password and never the password itself (NEXT_STEPS.md, item 6). In Git Bash, `read -rs` takes the pasted password without showing it, and it never reaches the command line or the shell's history:

```bash
read -rs PW && printf '%s\n' "$PW" | .venv/Scripts/python.exe -m job_ledger role-password job_ledger_owner; unset PW
```

The bare command asks at a hidden prompt only in a terminal where Python can hide what is typed, such as Windows Terminal; Git Bash's own window gives Python no terminal, so there it would show what is pasted.

For a shortlisted posting, `add-source` adds a public page for its prep packet to read, and `packet` prints the packet once a daily run has made it (SPEC.md, sections 2.4 and 6.4):

```bash
.venv/Scripts/python.exe -m job_ledger add-source ID ADDRESS
.venv/Scripts/python.exe -m job_ledger packet ID
```

`draft` asks the next daily run for a tailored resume and drafted answers. `application` then writes them to `profile/applications/` as `resume.yaml`, `resume.pdf` and `answers.md`, and prints the lines of the profile each sentence rests on and the sentences that were rejected. The resume's text is copied word for word from `profile/resume.yaml`. `approve` records the SHA-256 of the files as they are. Nothing is ever submitted (SPEC.md, sections 2.5 and 6.6):

```bash
.venv/Scripts/python.exe -m job_ledger draft ID
.venv/Scripts/python.exe -m job_ledger draft ID --questions profile/questions.txt
.venv/Scripts/python.exe -m job_ledger application ID
.venv/Scripts/python.exe -m job_ledger approve ID
```

`label-sample` draws about 100 decided postings at random, `label` shows them one at a time with the decision hidden and saves a yes or no, and `accuracy` prints the matcher's precision and recall with their ranges once all are labeled (SPEC.md, section 6.3):

```bash
.venv/Scripts/python.exe -m job_ledger label-sample
.venv/Scripts/python.exe -m job_ledger label
.venv/Scripts/python.exe -m job_ledger accuracy
```

Every Sunday "Back up the database" dumps the database's `job_ledger` schema with pg_dump 17, encrypts it with gpg and the passphrase in the repository secret `BACKUP_PASSPHRASE`, and keeps it for 90 days as the run's artifact. A second job of the same run restores that backup into a throwaway database and compares every table's rows and digest with the counts taken at the dump; it never sees the database address. "Backup round trip" runs the same commands on invented data for pull requests that change them. The backup commands exit 1 when a step fails or the restore differs, 2 on a usage or configuration error, 3 on a database error and 4 on an unexpected error in the program. SPEC.md, A33 and A55 to A59, gives the details, and NEXT_STEPS.md, item 3, how to make the passphrase.

Exit codes: 0 the run succeeded; 1 no board was read or recently read, or more than a fifth of the boards on supported systems failed or were skipped (set with `--max-unread-share`), even if the run itself is stored as complete with errors; 2 a usage or configuration error; 3 a database error; 4 an unexpected error in the program (run again with `--verbose` for details), including a Claude API request the API rejected as faulty; 5 with `--decide`, the Claude API refused calls (no API credit, the Console spend limit, or the key) while `CLAUDE_MONTHLY_BUDGET_USD` is above 0. When several apply, the first in this order wins: 2, 1, 4, 5.

## Check it

```bash
.venv/Scripts/python.exe -m pytest
.venv/Scripts/python.exe -m ruff check .
.venv/Scripts/python.exe -m ruff format --check .
.venv/Scripts/actionlint.exe
```

Tests use invented data and cannot open a network connection. The tests that need PostgreSQL are skipped when `TEST_DATABASE_URL` is not set. When it is set, it must name a database whose name ends in `_test`, or those tests fail rather than touch another database. CI always runs them.

The dashboard has its own checks, run from `dashboard/` with Node.js 26; its README gives the build check's invented address:

```bash
cd dashboard
npm ci
npm run lint
npm run typecheck
npm test
npm run build
```

## How it treats the job boards

- It sends GET requests only, to four documented public API hosts, and never follows a redirect. Nothing in it can submit an application.
- It reads each host's robots.txt once per run and skips what it disallows, or the whole host if robots.txt cannot be read.
- It waits at least 2 seconds between requests to one host, or longer if robots.txt asks, retries at most twice, and does what `Retry-After` asks. A block is recorded and never worked around.
- A run that stores its results requests a board at most once every 6 hours, counted from the last stored run that sent it any request. Dry runs store nothing, so they are not held back. A run sends back the board's last ETag, so that an unchanged board costs an empty answer.
- Every request is checked against the host's robots.txt, not only a board's first address.
- A read that fails, or cannot be shown to be complete, closes nothing. A response that does not have the documented shape fails the read instead of being stored as empty fields.
- Ashby's feed has no total to check against, so an Ashby read that would empty a board, or close at least 5 and more than half of its open postings, stores nothing. The next read is applied, whatever it finds.
- Each board is read in one response of at most 128 MiB, several thousand postings. A larger board is reported as an error on every run.
- No LinkedIn, and no site that needs a login.

## Privacy

The resume, the preferences and the real company list live in `profile/`, which git ignores, as it does `.env`. Logs and reports name a board by its system and its position in the list unless `--show-names` is given, and a system that is not a known job-board system is shown as `other`. The default User-Agent holds no name or address.

## Layout

| Path | Holds |
| --- | --- |
| `src/job_ledger/http.py`, `robots.py` | the limited HTTP client and the robots.txt rules |
| `src/job_ledger/boards/` | one adapter per job-board system |
| `src/job_ledger/sync.py` | the rules for new, changed, closed and reopened |
| `src/job_ledger/store.py`, `migrate.py`, `migrations/` | PostgreSQL storage |
| `src/job_ledger/config.py`, `models.py`, `text.py` | the company list, the shared data types, and text cleaning and fingerprints |
| `src/job_ledger/discovery.py`, `report.py`, `cli.py`, `__main__.py` | the run, its report and the command line |
| `src/job_ledger/links.py` | turning a job-board link into a list entry |
| `src/job_ledger/profile.py`, `preferences.py`, `rules.py` | the profile builder, the preferences and the free rules |
| `src/job_ledger/decide.py`, `matcher.py`, `claude.py`, `budget.py`, `pricing.py` | decisions: the queue, the prompt and the answer, the only module that calls Claude, the spending limits, and the prices with the reserve |
| `src/job_ledger/prep.py`, `packet.py`, `sources.py`, `packet_view.py`, `metered.py` | prep packets: the run, the requests and checks, the page reader, how a packet is printed, and the metered Claude calls that prep and applying share |
| `src/job_ledger/drafts.py`, `application.py`, `grounding.py`, `questions.py`, `forms.py` | applications: the run, the requests, the check of each sentence against the lines it names, who may answer a question, and Greenhouse's public form |
| `src/job_ledger/tailor.py`, `application_view.py` | on the laptop: the tailored resume and its PDF, and an application's files and approval |
| `src/job_ledger/backup.py` | the weekly backup: the dump, the counts, encryption and the restore check |
| `src/job_ledger/retention.py` | removing old posting text, and the storage report |
| `src/job_ledger/second_source.py`, `estimate.py` | the public list, its comparison with the boards, and the estimated miss rate |
| `src/job_ledger/revealed.py` | the boards the public list reveals: which join a run, and which of their postings are stored |
| `src/job_ledger/labels.py`, `accuracy.py` | the owner's hand labels: the draw, the labeling screen, and precision and recall with their ranges |
| `src/job_ledger/owner.py`, `roles.py` | the owner's statuses, and the SCRAM password lines of the two database roles |
| `src/job_ledger/rating.py` | Claude's estimate, for each match, of the experience and of the owner's chance |
| `dashboard/` | the site on Vercel: what to apply to next, the tracker of applications, and the receipts, with its own tests and build check ([dashboard/README.md](dashboard/README.md)) |
| `config/companies.example.toml` | the placeholder company list |
| `tests/` | the tests |
| `.github/workflows/` | CI (with the dashboard's job), the dry run, the daily run, migrations, the weekly backup and its round trip on invented data |
