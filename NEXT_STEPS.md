# Next steps

For the repository owner, in order. The indented notes are details added during setup.

1. Review SPEC.md and its "Assumptions to confirm"; put my resume in profile/.
   - `profile/` is gitignored. Any format works for now (the PDF is fine). Milestone 3 starts by turning it into `profile/resume.yaml`, the one structured file that matching and resume rendering both read (SPEC.md section 2.2).
   - `profile/preferences.toml` already exists on this laptop as a draft written from the setup interview. Check it.
   - The applications spreadsheet was not visible to the Google Drive account connected during setup. To use it for the company list, export the tab that lists your applications as CSV into `profile/`.
2. Run: gh secret set ANTHROPIC_API_KEY
   - The command asks for the key and does not echo it. Nothing uses the key until milestone 3; milestone 1 makes no Claude calls.
   - Also set a monthly limit in the Claude Console, on a workspace used only for this project. The Console has no per-run limit, so the pipeline enforces that one itself.
3. Build the remaining milestones, locally or with claude --cloud after /web-setup.
   - They are listed in build order in SPEC.md, section 7. The dashboard milestone needs Node.js 20.9 or later, which is not installed on this laptop; a cloud session has it.
4. Run /code-review on each pull request, then merge.
   - Milestone 1 is the draft pull request from the `milestone-1-discovery` branch.
5. Deploy to Vercel and Supabase while I watch.
   - This creates one Supabase project (Free) and one Vercel project (Hobby). The database belongs to milestone 2 and the site to milestone 4.
   - After the database exists: `gh secret set DATABASE_URL` with the session-pooler connection string, then `gh variable set DAILY_RUN_ENABLED --body true` to switch the daily schedule on. SPEC.md section 4 lists every secret and variable.
   - Before the first Vercel deploy, switch off the Hobby plan's use of your content for AI training in the account settings.
6. Label about 100 postings so the precision and recall numbers are real.
   - SPEC.md section 6.3 says which 100 and why they are labeled blind.
7. Before interviews: a README with screenshots and an architecture diagram, and INTERVIEW.md with the ten likeliest questions, answers left for me.
