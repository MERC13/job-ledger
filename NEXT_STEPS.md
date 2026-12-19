# Next steps

For the repository owner, in order. The indented notes are details added during setup.

1. Review SPEC.md and its "Assumptions to confirm"; put my resume in profile/.
   - Done 2026-12-18 for the resume: it is `profile/resume.pdf`, and `profile/` is gitignored. Milestone 3 starts by turning it into `profile/resume.yaml`, the one structured file that matching and resume rendering both read (SPEC.md section 2.2).
   - `profile/preferences.toml` already exists on this laptop as a draft written from the setup interview. Check it.
   - The applications spreadsheet was not visible to the Google Drive account connected during setup. To use it for the company list, export the tab that lists your applications as CSV into `profile/`.
2. Run: gh secret set ANTHROPIC_API_KEY
   - Done 2026-12-18. Nothing uses the key until milestone 3; milestone 1 makes no Claude calls.
   - Also set a monthly limit in the Claude Console, on a workspace used only for this project. The Console has no per-run limit, so the pipeline enforces that one itself.
3. Build the remaining milestones, locally or with claude --cloud after /web-setup.
   - They are listed in build order in SPEC.md, section 7. Node.js 26.15.1, which the dashboard milestone needs, was installed on this laptop on 2026-12-18.
4. Run /code-review on each pull request, then merge.
   - Milestone 1 is the draft pull request from the `milestone-1-discovery` branch.
   - Before merging on GitHub's website, turn on "Keep my email addresses private" and "Block command line pushes that expose my email" (profile picture > Settings > Emails), so the merge commit uses your no-reply address like the branch's commits, which were rewritten to it on 2026-12-18.
   - GitHub still serves the three commits from before that rewrite, with the old address, through this pull request's history and by their IDs. Before the code is made public, push only the cleaned branches to a new repository and publish that one, or first ask GitHub Support to remove the pull request's references to them.
5. Deploy to Vercel and Supabase while I watch.
   - This creates one Supabase project (Free) and one Vercel project (Hobby). The database belongs to milestone 2 and the site to milestone 4.
   - Supabase: Free plan; region "East US (North Virginia)", which cannot be changed later and sits next to Vercel's default function region; a generated database password kept in a password manager, because the dashboard does not show it again; and the Data API switched off (Integrations > Data API > Enable Data API), because nothing uses it. A Free project pauses after 7 days without database activity and can be resumed from the dashboard for 90 days.
   - After the database exists: `gh secret set DATABASE_URL`, pasting the URI from the project's Connect button > Session pooler with the password filled in. Any `@ : / ? # & %` or space in the password must be percent-encoded (`@` becomes `%40`). Once milestone 2 is merged, `gh variable set DAILY_RUN_ENABLED --body true` switches the daily schedule on. SPEC.md section 4 lists every secret and variable.
   - Vercel: only once the dashboard exists (milestone 4). Give the Vercel GitHub app access to this repository only and set Root Directory to the dashboard's folder. Before adding `DASHBOARD_DATABASE_URL` (type Secret), set Settings > Deployment Protection > Vercel Authentication to "All Deployments": the default, Standard Protection, leaves the production address public.
   - Before the first Vercel deploy, switch off the Hobby plan's use of your content for AI training in the account settings.
6. Label about 100 postings so the precision and recall numbers are real.
   - SPEC.md section 6.3 says which 100 and why they are labeled blind.
7. Before interviews: a README with screenshots and an architecture diagram, and INTERVIEW.md with the ten likeliest questions, answers left for me.
