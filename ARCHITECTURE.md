# How the code fits together

Where things are, and where a change goes. What the tool must do, and why, is in [SPEC.md](SPEC.md); how to run it is in [README.md](README.md).

## The parts

```
job boards ─┐
public list ├─► the daily run (Python, GitHub Actions) ─► PostgreSQL (Supabase) ─► the site (Next.js, Vercel)
Claude API ─┘                                                  ▲                         │
                              the owner's laptop commands ─────┴──── stages and jobs ◄───┘
```

The database is the only thing the parts share. The Python code owns its tables: every change to them is a numbered file in `src/job_ledger/migrations/`. The site and the laptop commands log in as roles of their own, which may read and only add the owner's stages, jobs, requests and labels.

## What runs when

| Workflow in `.github/workflows/` | When | What |
| --- | --- | --- |
| `daily.yml` | 13:17 UTC each day, often later | the daily run, then the removal of old posting text |
| `backup.yml` | Sunday 02:23 UTC | an encrypted dump, then a restore that is compared with it |
| `migrate.yml` | a migration reaches `main` | applies it to the database |
| `ci.yml` | every pull request, and `main` | all tests and checks, Python and site |
| `discover.yml` | a pull request that changes what requests are sent | a dry run on the placeholder boards |
| `backup-round-trip.yml` | a pull request that changes the backup or the tables | the backup commands on invented data |

Vercel builds the site for every pull request and puts `main` live.

## The daily run, in order

1. `cli/discover.py` checks every setting, before any request.
2. `discovery/` starts the run, which takes the lock that keeps a second one out. It reads each board through `web/` and `boards/`, works out what is new, changed, closed or reopened (`discovery/sync.py`), and stores it.
3. `cli/steps.py` runs the steps after the boards: compare with the public list (`public_list/`), make prep packets (`prep/`), draft applications (`applying/`), decide the open postings, rate the matches and score the public list's jobs from their titles (`matching/`). A fault in one step lets the next ones run, and still fails the run.
4. `report/` prints what was checked, what it cost and what was missed.

## Python: `src/job_ledger/`

| Folder | Holds |
| --- | --- |
| `cli/` | the command line: one file for each group of commands, and `cli/wiring.py`, where commands get the database, the web and the Claude API, and where tests replace them. Only the backup commands open their own connections, in `maintenance/backup.py` |
| `boards/` | one adapter for each job-board system, the company list, and reading a pasted link |
| `web/` | the limited HTTP client and robots.txt |
| `discovery/` | one run over the boards, the rules for what changed, and the counts |
| `matching/` | the profile, the preferences, the free rules, Claude's decision, the rating of a match, and the rough scores of the public list's jobs |
| `prep/` | prep packets: the pages read, what Claude is asked, and the check of every claim |
| `applying/` | drafted applications: the questions, the answers, and the check of each sentence against the resume |
| `public_list/` | the public list, its comparison with the boards, the estimated miss rate, and the boards it reveals |
| `claude/` | every call to Claude: the only module that loads the SDK (`claude/client.py`), prices, spending limits, and strict reading of answers |
| `storage/` | the run's SQL, one file for each feature; `storage/store.py` puts them together. The public list's SQL is in its own folder |
| `report/` | the run's report, one file for each section |
| `owner/` | what the owner's laptop commands do: marks, labels and their accuracy, the tailored resume |
| `maintenance/` | backups, removal of old text, and the roles' passwords |
| `migrations/` | the numbered SQL files, applied by `migrate.py`. Never edit one that has been applied: its checksum is stored |

The files beside the folders are shared by all of them: `models.py` (plain data types), `text.py` (cleaning and fingerprints), `stages.py` (the stages of an application), `errors.py` and `database.py` (which addresses are accepted). `__main__.py` starts the command line.

Each step that calls Claude has one file that runs it: `matching/decide.py`, `matching/rating.py`, `matching/rough.py`, `prep/prep.py` and `applying/drafts.py`. Beside it are the files that say what Claude is asked and check what it answers, which touch neither the database nor the network, and the files that read pages from the web: `prep/sources.py` and `applying/forms.py`.

## The site: `dashboard/`

| Folder | Holds |
| --- | --- |
| `dashboard/src/app/` | the pages, and `actions.ts`, the only way to store anything, which only the owner's address may use (SPEC.md, A144) |
| `dashboard/src/ui/` | the parts that pages share |
| `dashboard/src/data/` | the queries, one file for each page; `dashboard/src/data/open.ts` gives them to the owner alone, and everyone else the invented data of `dashboard/src/data/demo.ts` (SPEC.md, A147) |
| `dashboard/src/rules/` | what can be worked out without the database |
| `dashboard/src/styles/` | the look |

[dashboard/README.md](dashboard/README.md) says more, with its own list of where a change goes.

## Where a change goes

- **A new command.** A file in `cli/` with `add_commands`, and its name in `COMMAND_FILES` in `cli/app.py`.
- **A new step of the daily run.**
  1. A folder for the feature, and a file in `storage/` for its SQL, added to `PgStore` in `storage/store.py`.
  2. In `cli/steps.py`: its setting in `prepare`, a method, its place in `run_all`, and its result in `for_report` and `exit_code`.
  3. The option that switches it on, in `cli/discover.py` and in `daily.yml`.
  4. A section of the report.
  5. If it calls Claude: a migration that adds its purpose to the check on `api_calls`, and a spending cap of its own.
- **A new section of the report.** A file in `report/`, a mention in each of `to_dict`, `to_markdown` and `to_text` in `report/report.py`, and a higher `REPORT_VERSION` there and in the tests that name it.
- **A new job-board system.** An adapter in `boards/`, listed in `boards/__init__.py`; its host in `web/http.py`; its links in `boards/links.py`; the shape of its posting IDs in `_ID_SHAPES` in `public_list/entries.py`, without which reading the public list fails; and a migration, because `second_source_entries` names the systems it accepts.
- **A new table or column.** A new numbered file in `migrations/`, and the SQL that uses it. A new table also goes in the lists at the top of `tests/test_store_pg.py` and `tests/test_backup_pg.py`, gets an invented row in `tests/scenario.py` or `tests/backup_seed.py`, and, when rows are only ever added, a place in `APPEND_ONLY_TABLES` in `maintenance/backup.py`. Merging it changes the live database.
- **A new stage of an application.** `stages.py`, with the sets below the names that it belongs to; `dashboard/src/rules/stages.ts`, with its place in the menu and in a group; and a migration that adds it to the checks on `owner_status` and `outside_status`.

Some changes cost money: after a change to a prompt, an answer's schema or the preferences, the daily run judges every open posting again, rates every match again, or scores every job of the public list again. A new resume does none of these: it counts for what is new or changed (SPEC.md, A139). `tests/test_pins.py` fails when that would happen, and says what each change costs.

## Tests

`tests/` has a file for each feature, named after it. A file whose name ends in `_pg` needs PostgreSQL. `tests/fakes.py` has the stand-ins for the web and Claude, and `tests/scenario.py` a database of invented rows. `tests/test_repository.py` guards the repository itself: nothing private is tracked, every workflow is pinned, and this page names every folder.
