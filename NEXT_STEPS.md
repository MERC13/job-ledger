# Next steps

For the repository owner, in order. The indented notes are details added during setup.

1. Review SPEC.md and its "Assumptions to confirm"; put my resume in profile/.
   - Done 2026-12-18 for the resume: it is `profile/resume.pdf`, and `profile/` is gitignored. Milestone 3 starts by turning it into `profile/resume.yaml`, the one structured file that matching and resume rendering both read (SPEC.md section 2.2).
   - `profile/preferences.toml` already exists on this laptop as a draft written from the setup interview. Check it.
   - Done 2026-12-19: you read SPEC.md section 1 and the preferences and replied "looks good". The same day you decided the budget, the free filter before the model, and to build as fast as possible (SPEC.md, A48 to A50).
   - The applications spreadsheet's jobs/research tab was read on 2026-12-19 and turned into `profile/companies.toml` (step 6).
   - Done 2026-12-19: `profile/resume.yaml` was written from the PDF; every name, title, stack line and bullet was checked word for word against it by a script. Check the dates and layout, and fill in the LinkedIn and GitHub usernames if you want rendered resumes later.
   - Then, from the repository folder in Git Bash, build the text that matching reads and read all of it:
     1. `.venv/Scripts/python.exe -m pip install -c constraints.txt --build-constraint build-constraints.txt -e ".[dev]"` (once, for PyYAML).
     2. `.venv/Scripts/python.exe -m job_ledger build-profile` writes `profile/profile_for_matching.md` and checks `profile/preferences.toml`. It prints counts only.
     3. Read `profile/profile_for_matching.md`. It leaves out your name, email, phone, links and the names in "(w/ ...)" notes, but not a name in an ordinary sentence. Fix `resume.yaml` and run step 2 again until the text is right. Done 2026-12-20: you read it and replied "profile ok".
     4. Upload both, each as one line of base64 (SPEC.md, A10): `base64 -w0 profile/profile_for_matching.md | gh secret set PROFILE_TEXT`, then `base64 -w0 profile/preferences.toml | gh secret set PREFERENCES_TOML`. You can also type each at the Claude Code prompt with a leading `! `, as in `! base64 -w0 profile/profile_for_matching.md | gh secret set PROFILE_TEXT`: it runs in that session, and gh confirms that the secret was set without printing any of the file. Do this again after any change to either file; each change decides every open posting again (A17).
2. Run: gh secret set ANTHROPIC_API_KEY
   - Done 2026-12-18. Nothing uses the key until milestone 3; milestones 1 and 2 make no Claude calls.
   - Decided 2026-12-19: nothing is paid out of pocket. Claude calls are paid only from your plan's $200 of monthly API credits, and this project takes at most $40 a month of them (SPEC.md, A48). Done the same day: billing checked (no payment method, no purchased credits, auto-reload off), a workspace used only for job-ledger created, and a new key from it uploaded with `gh secret set ANTHROPIC_API_KEY` (GitHub shows the secret updated at 04:57 UTC on 2026-12-20).
   - Still to do:
     1. Set the workspace's monthly spend limit to $40: on platform.claude.com/spending/spend-limits, under Workspace limits, pick the workspace and click Set limit. Done 2026-12-20.
     2. Delete the key from 2026-12-18 in the Console; nothing uses it now. Done 2026-12-20.
     3. Optionally give your other projects' workspaces limits too, so they cannot use up the shared $200 this project relies on.
     4. Note the day your credits refresh: the paid quality check (milestone 6) must run before the last ones expire.
     5. Once milestone 3 part 3 is merged and both secrets are uploaded (item 1, step 4): `gh variable set CLAUDE_MONTHLY_BUDGET_USD --body 35`. Until it is set, nothing calls Claude.
     6. When the plan ends on 2027-03-01: `gh variable set CLAUDE_MONTHLY_BUDGET_USD --body 0`. Discovery keeps running; nothing calls Claude.
3. Make the backup passphrase, once the pull request with the weekly backups is merged (SPEC.md, A56).
   - Run these in a Git Bash window of your own, in the repository folder, not at the Claude Code prompt. The passphrase goes into a file in your home folder, outside the repository, and none of the commands prints it.
     1. `openssl rand -base64 32 > ~/backup-passphrase.txt` writes 44 random characters.
     2. Open `~/backup-passphrase.txt` (in your Windows user folder) in a text editor and save its one line in your password manager or another safe place. GitHub never shows a secret again, so that copy is the only one: losing it makes every backup unreadable.
     3. `gh secret set BACKUP_PASSPHRASE < ~/backup-passphrase.txt`. The file ends in a line break; gh 2.92.0 drops line breaks at the end of what it reads, and the backup would drop one itself, so the secret is the 44 characters either way.
     4. `rm ~/backup-passphrase.txt`.
     5. `gh workflow run backup.yml`, then open the run on the Actions page and read its summary: the encrypted dump's size (estimated 17 to 22 MB; above 30 MB the run fails and keeps nothing, SPEC.md, A55) and the restore test, one line per table, ending "result: the backup restores, and it matches what was dumped".
   - After that, a backup runs every Sunday. A failed one sends GitHub's failed-run email; a cancelled or dropped one sends nothing (SPEC.md, A59).
   - Only if the database is ever lost: restore the newest backup into a new Supabase project. This needs Docker Desktop running: pg_restore 17 comes from the PostgreSQL image CI pins, since the PostgreSQL in `.venv` cannot read the dump's compression. Run these in a Git Bash window of your own, not at the Claude Code prompt. The decrypted dump holds the postings' text, so it stays outside the repository and is deleted at the end.
     1. In the repository folder, `gh run list --workflow backup.yml --status success --limit 5` lists the newest backups; note the first one's ID.
     2. `IMAGE=$(grep -o 'postgres:17@sha256:[0-9a-f]*' .github/workflows/ci.yml | head -n 1)` notes CI's image. Then `gh run download RUN_ID -n database-backup --dir ~/job-ledger-restore`, with that ID, and `cd ~/job-ledger-restore`.
     3. `sha256sum -c SHA256SUMS` must say OK for both files.
     4. `gpg --no-symkey-cache --output job_ledger.dump --decrypt job_ledger.dump.gpg`, and type the passphrase from your password manager at gpg's prompt.
     5. Create the new Supabase project (Free) and copy its session pooler address from the Connect dialog, as for `DATABASE_URL`. Before the restore, create in it any role of your own the old database had (none so far; the dashboard's, once milestone 4 adds one).
     6. `read -rs NEW_DATABASE_URL && export NEW_DATABASE_URL`, then paste the address and press Enter. It is not shown, and it stays out of the shell's history.
     7. `MSYS_NO_PATHCONV=1 docker run --rm --env NEW_DATABASE_URL --env PGSSLMODE=require --mount "type=bind,source=$(pwd -W),target=/backup,readonly" "$IMAGE" sh -c 'pg_restore --no-owner --no-privileges --exit-on-error --single-transaction --dbname="$NEW_DATABASE_URL" /backup/job_ledger.dump'` restores everything or nothing. `MSYS_NO_PATHCONV=1` keeps Git Bash from rewriting `/backup` as a Windows path.
     8. `--no-privileges` leaves out every grant and revoke. In the new project's SQL editor, run the `do $$ ... $$` block at the end of the newest file in `src/job_ledger/migrations/`, so Supabase's API roles get nothing in the schema, then grant your own roles their access again.
     9. In the repository folder, `gh secret set DATABASE_URL` and paste the new address at its prompt. Then `rm -r ~/job-ledger-restore`.
4. Build the remaining milestones, locally or with claude --cloud after /web-setup.
   - They are listed in build order in SPEC.md, section 7 (A50): matching, storage, the dashboard, prep, applying, the quality check, the miss rate, the demo. Build them as fast as possible; 2027-03-01 is the hard deadline, when Claude Code and the API credits end. Node.js 26.15.1, which the dashboard milestone needs, was installed on this laptop on 2026-12-18.
5. Run /code-review on each pull request, then merge.
   - Milestone 1 was merged on 2026-12-18 (pull request #1).
   - Milestone 2 was merged on 2026-12-19 (pull request #2). "Migrate the database" then applied `0001_discovery` and `0002_daily_run` to Supabase (SPEC.md, A39).
   - Follow-ups merged since: #3 raised the response size limit to 128 MiB (A45); #4 warns about company-list lines that GitHub would hide.
   - #5 holds back unconfirmed Ashby closures (A46), stops counting boards that left the list (A47) and warns about misspelt system names. Its merge applied migration `0003_listed_boards` to Supabase: "Migrate the database" logged `applied 0003_listed_boards`.
   - Merged since: #6, record the owner's budget, filter and build-order decisions; #7, milestone 3 part 1, build the matching profile, read the preferences, add the free rules; #8, milestone 3 part 2, decide open postings with Claude inside the budget. #8's merge applied migration `0004_decisions` to Supabase: "Migrate the database" logged `applied 0004_decisions`. #9, milestone 3 part 3, the daily run decides open postings. #10, storage part 1, the weekly encrypted backup and its restore test; it changes nothing in the database. #11, storage part 2, removes posting text 90 days after it stops being listed. Its merge applied migration `0005_text_retention` to Supabase: "Migrate the database" logged `applied 0005_text_retention`. Nothing is old enough to remove before 2027-03-20.
   - Before merging on GitHub's website, turn on "Keep my email addresses private" and "Block command line pushes that expose my email" (profile picture > Settings > Emails), so the merge commit uses your no-reply address like the branch's commits, which were rewritten to it on 2026-12-18.
   - GitHub still serves the three commits from before that rewrite, with the old address, through this pull request's history and by their IDs. Before the code is made public, push only the cleaned branches to a new repository and publish that one, or first ask GitHub Support to remove the pull request's references to them.
6. Deploy to Vercel and Supabase while I watch.
   - This creates one Supabase project (Free) and one Vercel project (Hobby). The database belongs to milestone 2 and the site to milestone 4.
   - Supabase: done 2026-12-18. Project "Job Agent" on the Free plan, region East US (Ohio), with the Data API switched off, and `DATABASE_URL` set as a repository secret (session pooler). A Free project pauses after 7 days without database activity and can be resumed from the dashboard for 90 days.
   - After milestone 2 is merged, in this order:
     1. On the Actions page, check that "Migrate the database" passed. Done 2026-12-19.
     2. Write `profile/companies.toml`, the real company list. Done 2026-12-19: 178 companies, from the spreadsheet plus a wider sweep of companies in your five areas, marked in two sections. 111 are on boards the tool reads; 67 are on other systems and are reported as "not covered". Its dry run read 15,088 postings. Check the list, especially the wider-sweep section, and remove what you don't want. `.venv/Scripts/python.exe -m job_ledger add-board LINK --company NAME --to profile/companies.toml` turns a link to a company's job board, or to one of its postings, into an entry. Then check it with a dry run: `.venv/Scripts/python.exe -m job_ledger discover --companies profile/companies.toml --dry-run`.
     3. `gh secret set COMPANIES_TOML < profile/companies.toml`. Do this again whenever the list changes. Done 2026-12-19. Leave no line that is only `#`: GitHub would hide every `#` in the run's log (SPEC.md, A10).
     4. `gh workflow run daily.yml`, then open the run on the Actions page and read its summary. Done 2026-12-19: 111 boards read, 21,310 postings stored, and the database then used 122 MB of the Free plan's 500 MB.
     5. `gh variable set DAILY_RUN_ENABLED --body true` switches the daily schedule on (13:17 UTC). Done 2026-12-19. SPEC.md section 4 lists every secret and variable.
   - Vercel: only once the dashboard exists (milestone 4). Give the Vercel GitHub app access to this repository only and set Root Directory to the dashboard's folder. Set the function region to Cleveland (`cle1`), the nearest to the database in Ohio. Before adding `DASHBOARD_DATABASE_URL` (type Secret), set Settings > Deployment Protection > Vercel Authentication to "All Deployments": the default, Standard Protection, leaves the production address public.
   - Before the first Vercel deploy, switch off the Hobby plan's use of your content for AI training in the account settings.
7. Label about 100 postings so the precision and recall numbers are real.
   - SPEC.md section 6.3 says which 100 and why they are labeled blind.
8. Before interviews: a README with screenshots and an architecture diagram, and INTERVIEW.md with the ten likeliest questions, answers left for me.
