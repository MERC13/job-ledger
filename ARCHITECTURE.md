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

1. `cli/discover.py` checks every setting, then takes the lock that keeps a second run out.
2. `discovery/` reads each board through `web/` and `boards/`, works out what is new, changed, closed or reopened (`discovery/sync.py`), and stores it.
3. `cli/steps.py` runs the steps after the boards: compare with the public list (`public_list/`), make prep packets (`prep/`), draft applications (`applying/`), decide the open postings and rate the matches (`matching/`). A fault in one step lets the next ones run, and still fails the run.
4. `report/` prints what was checked, what it cost and what was missed.

## Python: `src/job_ledger/`

| Folder | Holds |
| --- | --- |
| `cli/` | the command line: one file for each group of commands, and `cli/wiring.py`, the one place that opens the database, the web and the Claude API (tests replace them there) |
| `boards/` | one adapter for each job-board system, the company list, and reading a pasted link |
| `web/` | the limited HTTP client and robots.txt |
| `discovery/` | one run over the boards, the rules for what changed, and the counts |
| `matching/` | the profile, the preferences, the free rules, Claude's decision, and the rating of a match |
| `prep/` | prep packets: the pages read, what Claude is asked, and the check of every claim |
| `applying/` | drafted applications: the questions, the answers, and the check of each sentence against the resume |
| `public_list/` | the public list, its comparison with the boards, the estimated miss rate, and the boards it reveals |
| `claude/` | every call to Claude: the only module that loads the SDK (`claude/client.py`), prices, spending limits, and strict reading of answers |
| `storage/` | all of the run's SQL, one file for each feature; `storage/store.py` puts them together |
| `report/` | the run's report, one file for each section |
| `owner/` | what the owner's laptop commands do: marks, labels and their accuracy, the tailored resume |
| `maintenance/` | backups, removal of old text, and the roles' passwords |
| `migrations/` | the numbered SQL files, applied by `migrate.py`. Never edit one that has been applied: its checksum is stored |

The files beside the folders are shared by all of them: `models.py` (plain data types), `text.py` (cleaning and fingerprints), `stages.py` (the stages of an application), `errors.py` and `database.py` (which addresses are accepted). `__main__.py` starts the command line.

In a feature's folder the file with the feature's own name is the run (`prep/prep.py`, `applying/drafts.py`, `matching/decide.py`); the files beside it say what Claude is asked and check what it answers, without touching the database or the network.

## The site: `dashboard/`

| Folder | Holds |
| --- | --- |
| `dashboard/src/app/` | the pages, and `actions.ts`, the only way to store anything |
| `dashboard/src/ui/` | the parts that pages share |
| `dashboard/src/data/` | the queries, one file for each page |
| `dashboard/src/rules/` | what can be worked out without the database |
| `dashboard/src/styles/` | the look |

[dashboard/README.md](dashboard/README.md) says more, with its own list of where a change goes.

## Where a change goes

- **A new command.** A file in `cli/` with `add_commands`, and its name in `COMMAND_FILES` in `cli/app.py`.
- **A new step of the daily run.** A folder for the feature; a setting, a method and a place in the order in `cli/steps.py`; a file in `storage/` for its SQL; a section of the report.
- **A new section of the report.** A file in `report/`, and a mention in each of `to_dict`, `to_markdown` and `to_text` in `report/report.py`.
- **A new job-board system.** An adapter in `boards/`, listed in `boards/__init__.py`; its host in `web/http.py`; its links in `boards/links.py`; the shape of its posting IDs in `_ID_SHAPES` in `public_list/entries.py`, without which reading the public list fails; and a migration, because `second_source_entries` names the systems it accepts.
- **A new table or column.** A new numbered file in `migrations/`, the SQL that uses it in `storage/`, and the lists at the top of `tests/test_store_pg.py`. Merging it changes the live database.
- **A new stage of an application.** `stages.py`, `dashboard/src/rules/stages.ts` and a migration.

Some changes cost money: after a change to a prompt, an answer's schema or the text of the profile, the daily run judges every open posting again, or rates every match again. `tests/test_pins.py` fails when that would happen, and says what each change costs.

## Tests

`tests/` has a file for each feature, named after it. A file whose name ends in `_pg` needs PostgreSQL. `tests/fakes.py` has the stand-ins for the web and Claude, and `tests/scenario.py` a database of invented rows. `tests/test_repository.py` guards the repository itself: nothing private is tracked, every workflow is pinned, and this page names every folder.
