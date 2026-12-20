# job-ledger specification

A job-search agent for one person. Its point is trust: every day it shows what it checked and estimates what it missed, so the owner can stop searching by hand.

This file is the source of truth for scope, data model, receipts, milestones and tests. Section 1 lists the choices made for the owner and says which ones the owner has confirmed. External facts were checked against the linked pages on 2026-12-17, and the facts about Claude API credits and workspaces on 2026-12-19. "Observed" means seen in a live response but not documented by the vendor.

Rules that hold in every milestone:

- Public job-board APIs only, read with GET requests. No LinkedIn. No site that needs a login. Polite rate limits.
- The agent never submits an application, and no code path exists that could.
- It never invents experience. Every factual claim in a prep packet links to a stored source.
- The resume, the preferences and the real company list stay out of the repository, its logs and its test fixtures.
- Free plans only, and a spending cap on every run that calls the Claude API. Claude calls are paid only from the API credits the owner's Claude plan includes, never by card, and this project uses at most $40 of them a month (A48). The model name is one configuration value.
- The finished pipeline runs without Claude Code.

Contents: 1 Assumptions to confirm, 2 Core flows, 3 Out of scope, 4 Where it runs and its secrets, 5 Data model, 6 How each receipt is computed, 7 Milestones in build order, 8 Test plan, 9 Done checklist, 10 Sources.

## 1. Assumptions to confirm

Already decided by the owner: the scope is the approved company list plus a wider sweep; matches are built before the other receipts; the daily run and every Claude API call happen in GitHub Actions. Role types, terms, locations and work authorization are recorded in `profile/preferences.toml` on the laptop and are deliberately not written here; the owner confirmed that file on 2026-12-19. The same day the owner decided that nothing is paid out of pocket (A2, A48), that a free filter on the kind of employment runs before the model (A49), and that the remaining milestones are built as fast as possible, with 2027-03-01 as the hard deadline (A50).

The owner read A1 to A47 on 2026-12-19 and replied "looks good", so they are confirmed as written, except where the decisions of the same day (A48 to A50) changed A2, A13, A14, A16, A17, A22, A32, A33 and A38. A48 to A50 say which of their parts the owner confirmed; the rest of each is the option chosen and is not confirmed yet. Most entries were open when the questions stopped, and each of those is the simpler option; later ones were made during the build and are the option chosen. Most entries end with the alternative, and each names the first milestone it affects. Edit this section when a choice is confirmed or changed. The numbers are fixed labels, so an entry added later (A36) sits out of order.

### Where things run

- **A1. Only GitHub Actions calls Claude or writes daily data.** Two instructions differ slightly ("not on my laptop" and "GitHub Actions or on my laptop"). This spec takes the stricter one. The laptop runs tests with Claude mocked, dry runs of discovery, the owner's command-line tool (A28) and resume rendering. The brief's "key in `.env`" is therefore not needed: the laptop holds no Claude key. *Alternative:* allow paid runs from the laptop too. (M3)
- **A2. Free plans only, never upgraded.** Supabase Free, Vercel Hobby and GitHub's included Actions minutes, with no payment card. Changed on 2026-12-19, when the owner ruled out paying anything: the earlier triggers for considering a paid upgrade are gone. Storage is kept under the Free plan's 500 MB by the text cleanup (A32) and by trimming the company list. A paused project is resumed by hand from the Supabase dashboard, and a restore comes from the weekly backups (A33). The text cleanup and the backups are built right after matching (A50). (M2)
- **A3. Daily run at 13:17 UTC.** Off the hour on purpose, because GitHub delays scheduled runs at busy times. *Alternative:* any other time. (M2)
- **A39. Merging a change to the migrations applies it to the Supabase database.** The migration workflow runs on every push to `main` that touches a migration, the migration runner or the workflow itself, and can be started by hand. Merging such a pull request is therefore also a database change. The migrations still waiting run together in one transaction, so a failure leaves the database as it was. Only `main`'s code writes to the database: both workflows refuse other branches, because a migration applied from a branch is recorded with its checksum and would break `main`'s runs. The daily run also applies any migration still waiting before it reads, because GitHub cancels a waiting run when another joins the same concurrency group. *Alternative:* start the migration workflow by hand only. (M2)
- **A48. Claude calls are paid only from the plan's included API credits, and this project takes at most $40 of them a month.** Confirmed by the owner on 2026-12-19: nothing is paid out of pocket; the $200 of Claude API credits the owner's plan includes each billing cycle pay for every call; this project gets $40 a month of them, because other projects share them. The credits go to one Console organization with no payment method, no purchased credits and no auto-reload, so a call that finds no credit fails and is never charged. The owner checked the billing and created this project's own workspace there, and a key in it, on 2026-12-19; the key was uploaded as `ANTHROPIC_API_KEY` (GitHub shows the secret updated at 04:57 UTC on 2026-12-20). The rest of this entry is the option chosen. The workspace gets a monthly spend limit of $40, which the owner sets in the Console (NEXT_STEPS.md, step 2). The code keeps its own, lower budget: `CLAUDE_MONTHLY_BUDGET_USD`, $35 for all purposes together, of which matching may use `MATCH_MONTHLY_CAP_USD`, $25 when unset and never more than the budget, so at least $10 stays for prep, applying and the quality check. Before each call it adds the call's reserve (section 2.2) to the cost of every call stored in the last 31 days and makes the call only if the totals stay within these limits. The window is 31 days because the Console limit resets on the 1st of each month while the credits refresh on the billing day, and no month or billing cycle is longer than 31 days. An unset budget counts as 0, so merging the code makes no paid call before the owner sets it. Every workflow that calls Claude takes the run lock, so two runs cannot spend the same room. When the code's budget or the matching share is reached, the items left are logged "not decided" with that cause and wait for a later run with room, in the order of A16 for matching and A22 for prep; this does not fail the run. When the API refuses a call because the workspace limit was reached ("Console limit reached") or the credits ran out ("no API credit": "Your credit balance is too low to access the Anthropic API"), the run stops calling Claude, carries on with discovery and the rules, and exits 5 so GitHub emails the owner (section 6.1): other projects can use up the shared credits before this one reaches its limit. Postings that pass the rules but are not judged are listed apart from matches, so the daily list stays usable without Claude. New credits stop when the plan ends on 2027-03-01, and the last ones expire at the end of their billing cycle. The owner then sets `CLAUDE_MONTHLY_BUDGET_USD` to 0: the pipeline runs on discovery and the rules alone, with no further failed-run emails. *Alternative:* a different share; counting calendar months, which lets one billing cycle carry two months' budget. (M3, M4)
- **A50. The remaining milestones are built as fast as possible, and 2027-03-01 is the hard deadline.** Confirmed by the owner on 2026-12-19; the rest of this entry is the option chosen, and the owner did not object to the build order. The plan ends that day, and with it Claude Code and the API credits (A48), so anything not merged by then is built by hand, and nothing that calls Claude runs after the last credits expire. The build order recommended on 2026-12-19 is: matching (milestone 3); storage, that is the text cleanup (A32) and weekly backups (A33), moved out of milestone 9 because a paid upgrade is ruled out (A2); the dashboard (4); prep (7) and applying (8), while applications are open and credits last; the quality check (6), whose paid check must run before the credits end; the miss rate (5); and the demo (9). Section 7 lists them in this order. *Alternative:* the earlier order, 3 to 9. (M3)

### Discovery

- **A4. Three systems are read: Greenhouse, Lever and Ashby.** A company on any other system (Workday, Oracle, iCIMS, its own site) is shown every day as "not covered, check by hand". In one public list of about 5,200 open postings sampled on 2026-12-17, the three systems held 25% of postings and Workday alone 33%, so this gap is large and is always displayed. *Alternative:* add other documented feeds (Gem, Pinpoint, Personio, Teamtailor, Workable) once two target companies use one. (M1)
- **A5. The sweep is the list's boards plus boards the second method reveals.** No rotation through open directories of tens of thousands of boards. *Alternative:* a slow, titles-only rotation under a fixed daily request cap. (M5)
- **A6. "Closed" means "no longer listed".** A posting closes as soon as one complete, successful read of its board does not contain it, and reopens if it returns. A failed or partial read closes nothing. It never means "filled". *Alternative:* wait for two reads in a row. (M1)
- **A7. The client identifies itself with a generic name and version and no contact address.** No personal address lands in other companies' server logs. *Alternative:* set `JOB_LEDGER_USER_AGENT` to include a dedicated alias address, which is the more courteous form. (M1)
- **A8. The committed company list is a placeholder.** It holds Greenhouse's and Ashby's own job boards and Lever's public demo board on both of Lever's hosts. They exercise the code and are unrelated to the owner's search. (M1)
- **A9. Every posting copy gets its own row and decision.** Counts are postings. Copies of one Greenhouse job (same internal job ID) are grouped only when the miss rate is estimated. (M1, M5)
- **A36. A posting a company keeps off its public list is stored, flagged and decided like any other.** Ashby's feed marks such postings `isListed: false` ("only available via direct link"). Wherever one is shown it carries the tag "not publicly listed". *Alternative:* store them but never show them. (M1, M3)
- **A37. Ashby compensation is stored only when the company displays it.** Asked for compensation, Ashby's feed returns it for every posting, with a flag, `shouldDisplayCompensationOnJobPostings`, saying whether the company shows it on its own page. The flag is undocumented, so compensation is kept only when the flag is exactly `true`; any other value, or none, keeps nothing and does not fail the read. *Alternative:* keep it whatever the flag says, tagged "not shown by the company". (M1)
- **A40. A board requested less than 6 hours ago is not requested again. It counts as read only if that request ended in a complete read.** The floor counts from the last stored run that sent the board any request, successful or not, so a failing host is not asked again within 6 hours either. If that last request ended in a complete read, the outcome is `recent`: the postings stand as that run left them, and the board counts as covered and as read in the unread share and the run status. Otherwise there is no read to stand in, and the board is skipped with the error kind `too_soon`. Dry runs store nothing, so they have no floor. *Alternative:* count a `recent` board as skipped too. (M2)
- **A41. A robots.txt that cannot be read skips its host for the run.** RFC 9309 says to assume complete disallow when robots.txt is unreachable because of a server or network error. Here a redirect, a block or a timeout counts the same way, because the client follows no redirects. HTTP 4xx means no rules, as the RFC says. *Alternative:* follow up to five redirects, as the RFC recommends. (M2)
- **A42. A `Crawl-delay` above 60 seconds skips the host for the run.** Up to 60 seconds, it becomes the least gap between requests to that host when it is longer than the usual 2 seconds. `Crawl-delay` is not part of RFC 9309. *Alternative:* honour any delay and accept a slow run. (M2)
- **A43. A company is identified by its name exactly as the list writes it.** Renaming a company in the list makes a new company row. Its boards move to the new name, and past runs keep the name they had. *Alternative:* a stable company key in the list. (M2)
- **A44. `add-board` reads only the link's text and never requests the page.** It recognises Greenhouse, Lever and Ashby board and posting addresses. For Workday, SmartRecruiters, Workable, iCIMS, BambooHR, SuccessFactors and a few other systems it writes an entry that is reported as not covered. A company's own careers page that embeds a board is refused, with a hint to use the posting's application form address. Links to Greenhouse's EU host, which is not read yet, and Workable's `/j/` short links, which name only a posting, are refused too. *Alternative:* fetch the page to find the board. (M2)
- **A45. A board's one response may be up to 128 MiB.** Greenhouse sends a whole board, descriptions included, in one response and has no paging. The first cap, 32 MiB, refused SpaceX's and Anduril's boards (34 and 38 MiB on 2026-12-19). 128 MiB leaves about three times that room and fits easily in a GitHub runner's memory. *Alternative:* read such a board without descriptions, then each posting on its own, which costs thousands of requests a day. (M2)
- **A46. On Ashby, a read that would empty a board, or close at least 5 and more than half of its open postings, waits for the next read.** Ashby's feed has no total to check a read against, so section 2.1 takes a read that parses as complete, and a faulty response looks just like a company closing most of its roles at once. Such a read is recorded as an error, `unconfirmed`, and nothing from it is stored: not its closures, and not its new or changed postings either. The next read of the board, normally the next day, is applied whatever it finds: the same loss is applied then, and a board that recovered closes nothing. A failed request in between reads nothing, so it does not count as that next read. A real mass closure on Ashby is therefore recorded a day late. Greenhouse and Lever reads have a check that proves them complete, so they are applied at once. *Alternative:* apply such a read at once with a warning, as before. (M2)
- **A47. A board that leaves the company list stops counting as open.** A run that recorded every board of its list marks each stored board it did not record as no longer listed (`boards.listed`); a run that stopped early changes nothing. The board's postings keep the status their last read left, because nothing has read them since, and the view `open_postings` leaves them out. Later milestones take open postings from that view. A board put back in the list is marked listed again once a read of it is applied, or, on a system that is not read, once it is recorded, so its stale postings never count as open. Only boards of the owner's list (`origin` = `list`) are marked; boards that milestone 5 finds another way are not. *Alternative:* close such postings with a `closed` event, which would record a closure that never happened. (M2)

### Profile and decisions

- **A10. Private inputs reach GitHub Actions as repository secrets.** `PROFILE_TEXT`, `PREFERENCES_TOML` and `COMPANIES_TOML` are written from files in `profile/` with `gh secret set`. The profile text has no name, email, phone or address, and the owner reads it before uploading. Every decision stores a fingerprint of the profile it used. GitHub hides each line of a secret wherever it appears in a run's log, so a line of 1 to 3 characters, such as a lone `#`, hides those characters throughout the log: the daily run warns about such a line in `COMPANIES_TOML` (seen on 2026-12-19), and M3 must keep the profile text clear of them. Option chosen for M3: `PROFILE_TEXT` and `PREFERENCES_TOML` are uploaded as one line of base64 each (`base64 -w0 FILE | gh secret set NAME`, which `build-profile` prints), so no short line exists; the run decodes them in memory and never prints the decoded text. *Alternative:* versioned rows in the private database, which lets the dashboard show the profile text. (M2, M3)
- **A11. One resume source file: `profile/resume.yaml` in RenderCV's format.** It feeds matching (without contact details) and resume rendering. *Alternative:* plain Markdown for matching and a separate file for rendering. (M3)
- **A12. A match is a posting in one of the owner's role types, in an acceptable location and term, for which the owner is eligible.** It does not mean "I would apply". The daily list is ordered by a fixed rule (preferred locations first, then newest), not by a model score. *Alternatives:* "worth reading in full", or the stricter "I would apply"; a model fit rank. (M3)
- **A13. Three logged outcomes, not two.** Match, no-match, and "not decided" with its cause (cap reached, monthly budget reached, matching share reached, Console limit reached, no API credit, model refused, output cut off, output invalid, no description). This changes the brief's "match or no-match" wording so that a posting nobody judged is never recorded as a no-match. (M3)
- **A14. Fixed rules run before the model.** They log a no-match with the rule's name, at no cost, when a posting is not a student role by the A49 filter, when a title has none of the words for the wanted kind of role, or when the location is clearly outside the wanted country. Anything doubtful goes to the model. Options chosen in M3: the title rule runs only when the preferences list its words in the optional key `roles.title_words`, which the owner writes; without it the rule is off, and each word also matches a longer word it begins ("engineer" matches "Engineering"). The location rule splits each location into places (at `;`, `|`, `/`, `&`, `+`, "or" and "and") and fires only when every place names another country from a fixed table and none names the wanted country, a US state or state code (when the wanted country is the United States) or a place in `locations.areas`; "Remote", an empty location or a city with no country goes to the model. A word counts wherever no letter continues it, so "Intern_2027" has the word "Intern". The rules read only text that is part of the content fingerprint. *Alternative:* a title rule with built-in words. (M3)
- **A15. A posting that fits but does not state a term or year is a match tagged "term not stated".** One that names only another term is a no-match with that reason. (M3)
- **A16. Model `claude-opus-5-5` by default, in one variable, with a $1.00 cap per matching run and at most $25 of the monthly budget for matching (A48).** Postings past a limit are logged "not decided" with that limit as the cause. The model takes new and changed postings first, then postings waiting from earlier runs, newest first, because recent postings are the ones still open for applications. Opus is the default because current guidance for new code is to use it unless the owner names another model, and trading quality for cost is the owner's call. The cost difference is large: about $13.80 per 1,000 postings on Opus 5.5, $6.90 on Sonnet 5.5 and $0.35 on Haiku 5.5, before caching, from token sizes that are assumed and not yet measured. A $1 run therefore judges roughly 70, 140 or 2,900 postings. With the A49 filter at most about 1,220 of the 21,310 postings stored on 2026-12-19 reach the model, so judging that backlog costs at most about $17 on Opus. Milestone 3 measures real token counts first and milestone 6 compares models on the labeled set. *Alternative:* `claude-haiku-5-5` or `claude-sonnet-5-5`; a different cap. (M3)
- **A17. When the profile, the instructions or the model changes, only open postings are decided again, under the cap and the monthly budget.** Old decisions are kept as history. With the A49 filter, deciding them again costs roughly $17 on Opus each time, by the 2026-12-19 figures. (M3)
- **A49. A free employment-type filter runs before the model.** Confirmed by the owner on 2026-12-19. When every employment type the preferences ask for is a student role (an internship, co-op or apprenticeship), a posting is logged as a no-match by the rule "not a student role", at no cost, unless its title or employment type has a word for such a role (intern, internship, co-op, apprentice, student, undergraduate, university, campus, summer, a term named in the preferences, new grad, graduate, PhD, residency, fellow or fellowship) or its description says intern, internship or co-op. Measured on the 21,310 open postings of 2026-12-19, 1,220 (5.7%) would pass: 566 with intern or co-op in the title, 227 more through another of these words in the title or through the employment type, and 427 through the description alone. The filter would therefore cut the model's work by about 94%. As built in M3 (`rules.py`), the title and employment-type words also match plurals and spellings such as "co op", "undergrad" and "Ph.D.", and the season word of each term ("Fall"); the description words are singular only, because "interns" and "internships" in a description mostly belong to full-time roles that mention interns. Checked with the built patterns on the same 21,310 postings: 1,219 pass (791 by title, 1 by employment type alone, 427 by description alone); with plurals in descriptions it would have been 1,546. A student role that names none of these words is missed; the 20 audited rule rejects of A20 (section 6.3) measure how often. *Alternative:* send every posting that passes the other rules to the model. (M3)

### Receipts

- **A18. The second discovery method is a public community list of openings on GitHub, used only as a checker.** Its address is configuration, not code. Search APIs were ruled out: Brave's terms forbid storing results, Google's search API closes on 2027-01-01 and Bing's is retired. The list has no licence, so it is used privately and only totals and outbound links are ever shown. *Alternative:* add a logged weekly hand search as a third method. (M5)
- **A19. The miss rate is shown as a floor over a rolling 28 days.** With fewer than 7 postings found by both methods, only the counts are shown, marked "not enough data", with no range and no percentage. With none, it reads "not estimable". *Alternative:* show the range from the first overlap, marked "not enough data". (M5)
- **A20. 100 hand labels, once.** 40 random predicted matches, 40 random model no-matches and 20 random rule rejects, labeled blind with yes or no plus an "unsure" tick. No daily labeling. With this size the check on rejected postings is weak (section 6.3). *Alternative:* 160 labels plus about 3 blind labels a day. (M6)
- **A21. No pass or fail stop rule yet.** The receipts show the numbers with their ranges and the owner decides. A suggested bar to adopt later: the lower limit of recall at least 70%, and no match found among audited rejects. (M6)

### Prep and applying

- **A22. Shortlisting queues a prep packet for the next daily run,** or sooner if the owner starts the workflow by hand. Prep has its own cap of $3.00 per run and draws on the monthly budget (A48); a packet that does not fit waits, with the cause, and goes first in the next run with room. (M7)
- **A38. Applying has its own cap of $1.00 per run,** and the paid quality check its $2.00 (section 6.3), so every purpose that calls Claude has a cap and a variable (section 4). These caps hold per run, and nothing limits how many runs are started by hand, so the monthly budget (A48) is what bounds a month. *Alternative:* one shared daily cap. (M6, M8)
- **A23. Prep sources are the posting, pages on the company's own site and addresses the owner adds.** The pipeline fetches and stores its own copies. No web search in the first version. (M7)
- **A24. Resume tailoring selects and reorders the owner's own bullets, wording unchanged.** Answers are drafted only from facts in the profile, each sentence tied to the fact it uses, and the owner edits and approves them. *Alternative:* allow rephrasing, shown side by side for approval. (M8)
- **A25. Employer rules on AI-assisted applications are not checked automatically.** Each application packet carries a reminder and a field for the policy link. Some employers restrict this, so the check is the owner's. *Alternative:* a per-employer policy flag that switches the tool to critique-only. (M8)
- **A26. Work-authorization answers are copied word for word from the preferences file and never generated.** Salary, demographic, equal-opportunity and legal questions are always left for the owner. (M8)
- **A27. Application questions come from Greenhouse's public form data where it exists.** For Lever and Ashby the owner pastes them, because those feeds do not expose them. (M8)

### Dashboard and operations

- **A28. The dashboard is view-only.** The owner shortlists, marks applied, dismisses, labels, pastes questions and approves drafts with a small command-line tool on the laptop, which can write only to those owner-action tables. *Alternative:* buttons in the dashboard, which needs a sign-in and write rules. (M4)
- **A29. The dashboard is locked with Vercel Authentication on every deployment.** Vercel documents this as free on Hobby, production included. It is the "All Deployments" setting; Vercel's default for new projects, Standard Protection, leaves the production address public. It is tested at the first deploy by opening the production address in a private window. If the test fails, a sign-in is added before any real data is shown. (M4)
- **A30. The interview demo is a separate deployment that reads only invented fixtures and holds no database credentials.** The real dashboard is never shown. (M9)
- **A31. Node.js is installed on the laptop.** Confirmed by the owner on 2026-12-18; `winget install OpenJS.NodeJS.LTS` installed Node.js 26.15.1, so the dashboard is built and run on the laptop as well as in CI. (M4)
- **A32. Posting text is kept while a posting is listed and for 90 days after.** Rows, decisions and dates are permanent, and labeled postings keep their text. Built in the storage milestone, right after matching (A50). (storage)
- **A33. A weekly encrypted database dump is made in GitHub Actions and kept 90 days.** The free database has no backups, and a paid plan is ruled out (A2). Built in the storage milestone, right after matching (A50). (storage)
- **A34. The owner learns of trouble from GitHub's failed-run email and a "data is stale" banner on the dashboard.** No other alerts. (M4)
- **A35. The applications spreadsheet is not imported.** The owner turns it into the company list by hand, or exports it to `profile/` for a later session to help. (M2)

## 2. Core flows

Terms used below. A **board** is one company's job listing on one system. A **posting** is one entry on a board. A **run** is one execution of the pipeline. A **complete read** is a successful response that passes its system's completeness check in section 2.1. A **receipt** is a figure the owner can check, with the counts it was computed from.

### 2.1 Discovery

The run reads each board in the company list with one request to the vendor's documented feed, or two for Lever, whose feed gives no total to check against.

| System | Request | Complete when | Documented at |
| --- | --- | --- | --- |
| Greenhouse | `GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true` | the number of jobs equals `meta.total` | [Job Board API](https://docs.greenhouse.io/job-board.html) |
| Lever | `GET https://api.lever.co/v0/postings/{site}?mode=json` (EU: `api.eu.lever.co`) | a follow-up request with `skip` set to the number received returns an empty list | [Postings API](https://github.com/lever/postings-api) |
| Ashby | `GET https://api.ashbyhq.com/posting-api/job-board/{name}?includeCompensation=true` | the response parses and has a `jobs` list; a read that would empty the board, or close at least 5 and more than half of its open postings, waits for the next read to confirm it (A46) | [Job postings API](https://developers.ashbyhq.com/docs/public-job-posting-api) |

None of the three needs credentials for these requests. Behaviour relied on but only observed: all three answer an unknown board with HTTP 404; Lever returns a whole board when no `limit` is given, which is why the follow-up request exists, and a board that ignores `skip` and sends back postings it already sent is recorded as an incomplete read; Ashby's `id` field is absent from its field table, so the last segment of `jobUrl` is the fallback when it is shaped like Ashby's IDs. Lever site names are case-sensitive, so the list stores them exactly. Three undocumented fields are used as optional extras only, never for identity or completeness, so a value of an unexpected type is left out instead of failing the read: Greenhouse's `first_published`, Lever's `createdAt` and Ashby's `shouldDisplayCompensationOnJobPostings` (A37).

**Stable ID.** `<system>:<board token in lower case>:<vendor posting ID>`, for example `greenhouse:exampleco:4012345`. A board on Lever's EU host uses `lever.eu` as its system, because the two hosts name boards separately. Titles, links and requisition numbers are never identity. Vendors do not promise that an ID survives a repost, so a role can return under a new ID. That is counted as a new posting.

**What is stored per posting.** Title, link, apply link, location text and list, workplace type (onsite, remote, hybrid), employment type as the vendor words it, department, team, country where the feed has one, compensation summary where the feed has one and the company displays it, description as plain text, whether the vendor lists it publicly, the vendor's own date (labelled as theirs, never used for "new"), and the group key for copies of one Greenhouse job. Greenhouse sends descriptions as escaped HTML, which is unescaped and stripped to text.

**Content fingerprint.** SHA-256 over the cleaned title, locations, workplace type, employment type and description, with a version prefix. A changed fingerprint is how an edit is detected, because Lever and Ashby give no edit date and Greenhouse's is unreliable. A second fingerprint covers the details that can change without the role changing (links, department, team, country, compensation, the listed flag, the group key, the vendor's date): when only that one differs, the row is refreshed and no event is written. The same happens when the fingerprint's own version changes, so a change to the code is never reported as an edit by the company.

**Sync.** Each complete read is compared with what is stored for that board:

| Case | Result |
| --- | --- |
| ID not stored | new posting, event `first_seen` (marked `backlog` on a board's first complete read) |
| Stored open, fingerprint differs | fields updated, event `changed` |
| Stored open, same fingerprint, other details differ | fields updated, no event |
| Stored open, nothing differs | `last_seen` updated, no event |
| Stored open, absent from this read | closed, event `closed` |
| Stored closed, present again | reopened with its fields updated, event `reopened` |

A read that fails, or that cannot be shown to be complete, changes nothing for that board's postings and is recorded as an error with a reason. A feed entry that cannot be parsed fails the whole read: skipping it would make its posting look closed. So does a field the vendor documents that is missing where it is always sent (a Greenhouse job's `content`, a Lever or Ashby description) or has the wrong type, such as an object where text belongs: read as empty, it would erase stored text and log false edits after a vendor changes its format. Text is cleaned of NUL characters and unpaired surrogates before it is fingerprinted and stored. A board where at least 5 and more than half of the open postings change in one read gets a warning, because that is how an unnoticed format change shows. Each board's changes are written in one transaction together with that board's row for the run, so the counts and the rows they describe always agree. Events are append-only: the database rejects updates, deletes and truncation on them.

**Politeness.** Requests are sequential, with at least 2 seconds between requests to one host (Lever's robots.txt asks for 1; the others state nothing). Only GET exists in the client, and only the three API hosts (plus Lever's EU host) are allowed. Redirects are not followed. Up to 3 attempts are made on a network error, a timeout or HTTP 429, 500, 502, 503 or 504, waiting longer each time (2 to 4 seconds, then 4 to 8) or as long as `Retry-After` asks. A `Retry-After` above 60 seconds is taken as "come back later": nothing more is sent to that host in the run and its remaining boards are skipped. No other answer is retried. HTTP 401 or 403, or a challenge page, is recorded as blocked and never worked around. A run sends at most twice as many requests as there are boards plus 20, retries included, and at most 200 to one host. A response over 128 MiB once decompressed, a response compressed more than once, or one that takes more than 120 seconds, is an error. Each board is read in one response, so 128 MiB is also the largest board that can be read (A45). On 2026-12-19 the two largest boards in the owner's list, SpaceX with about 3,600 postings and Anduril with about 2,600, both on Greenhouse, sent 34 and 38 MiB. A larger board fails as `too_large` on every run, in plain view, and nothing on it is closed. Proxy, certificate and `.netrc` settings in the environment are ignored, so they cannot change where requests go or what they carry. After 3 boards in a row fail on one host for a reason that belongs to the host (network, timeout, rate limit, block, HTTP 5xx), the rest of that host's boards are skipped for the run. Cookies are discarded after every request, and error text never contains an address.

**robots.txt.** Before the first board on a host, a run reads that host's robots.txt once: one request, counted against the cap, of at most 512 KiB. Rules are read as RFC 9309 describes them. The groups that name the client's product token apply; the token is `job-board-reader`, the first word of the User-Agent. If no group names it, the `*` groups apply. Among the rules that match an address, the longest wins and `allow` wins a tie. Every request to the host is checked, not only a board's first address: a disallowed follow-up, such as a Lever page with `skip`, is not sent, and the board is skipped with the error kind `robots`. Matching takes time in proportion to the rule's length times the address's, however many `*` a rule holds. HTTP 4xx means no rules. A server error, a network failure, a block or a redirect skips every board on that host for the run (A41). A board whose address a rule disallows is skipped with the error kind `robots`. A `Crawl-delay` of up to 60 seconds widens the gap between requests to that host, counted from the end of the robots.txt request itself; a longer one skips the host (A42). Checked on 2026-12-18: Greenhouse's API host disallows only `/embed/`; both Lever hosts allow everything, with `Crawl-delay: 1`; and Ashby's API host answers HTTP 401, which means no rules.

**Unchanged boards.** Each complete read stores the ETag of its first response, together with the read version (the fingerprint version and the parsing version). The next read sends the ETag back in `If-None-Match`. All three systems answer an unchanged board with an empty HTTP 304 (observed, not documented). Every open posting then counts as seen and unchanged, and the board's row is marked `not_modified`. For Lever, an ETag is kept only when the first response held the whole board, because a 304 vouches for the first response only and postings removed from later pages would otherwise never close. After a 304 the follow-up request, with `skip` set to the stored size of the first response, must still come back empty; otherwise the board is read again in full. The ETag is sent back only when the stored read version equals the code's, so a change to how a feed is parsed forces a full read. A 304 to a request that named no ETag is an invalid response.

**The floor.** A board that a stored run sent a request to less than 6 hours earlier is not requested again. If that request ended in a complete read, the outcome is `recent` and the earlier read stands. If not, the board is skipped with the error kind `too_soon` and counts as not read (A40). The floor is checked before the host pause, so a recently read board is reported as `recent` even on a paused host.

**Company list.** A TOML file of `[[board]]` entries: `company`, `ats`, `token`, and optionally `region` (`eu` for Lever's EU host) and `enabled`. A token may hold only letters, digits, spaces, dots, hyphens and underscores, so it can never change the address that is requested. A list with an unknown key, a repeated board or no enabled board is refused before any request is sent. Any other one-word `ats` is accepted and reported as not covered; one close to, but not the same as, the name of a system that is read, such as `greenhose`, also gets a warning naming that system, so a misspelling does not go unread unnoticed. The committed `config/companies.example.toml` is the placeholder. The real list is private (A10). `python -m job_ledger add-board LINK [--company NAME] [--to PATH]` turns a board or posting link into an entry checked against these rules. With `--to` it appends the entry to a list file, and refuses a board the file already holds (A44).

**Every board is accounted for.** Each board ends a run with exactly one outcome: `ok`, `ok_empty`, `recent`, `not_found`, `error`, `skipped` or `unsupported` (a system with no adapter). The report's board counts always add up to the number listed. A run's status is `failed` when no board was read or recently read, `complete_with_errors` when some boards failed or were skipped, and `complete` otherwise.

**Every company is accounted for.** Each company in the list gets one coverage state per run, from the outcomes of its boards:

| State | When |
| --- | --- |
| covered | every board was read in this run, or recently (`ok`, `ok_empty` or `recent`) |
| partly covered | some boards were read and others were not |
| not read | none of its boards was read, and at least one is on a supported system |
| not covered | every board is on a system that is not read |

### 2.2 Decisions

Every posting gets a logged decision against the owner's profile with a one-line reason. Nothing is silently dropped.

**Private inputs** (all in gitignored `profile/`):

| File | Holds | Leaves the laptop as |
| --- | --- | --- |
| `resume.yaml` | the resume in RenderCV's format, contact details included | never in full |
| `profile_for_matching.md` | built from `resume.yaml` by `build-profile`, on the laptop: everything above the resume's sections (name, email, phone, address, links, photo) is left out, as are links, email addresses, phone numbers and the names in "(w/ ...)" notes anywhere in it; the owner reads it first, because names in ordinary sentences are not found | secret `PROFILE_TEXT`, one line of base64 (A10) |
| `preferences.toml` | what counts as in scope | secret `PREFERENCES_TOML`, one line of base64 (A10) |
| `companies.toml` | the real company list | secret `COMPANIES_TOML` |
| `rubric.md` | the written definition of a match, with worked examples | never (only its fingerprint) |

`preferences.toml` keys: `search.employment_types` and `search.seasons` (the kind of role and the terms wanted), `roles.families` (role types that count), the optional `roles.title_words` (words a title must contain, for the title rule of A14), `education.degree_level`, `education.degree` and `education.expected_graduation` (for roles open only to students of a given level or graduation year), `locations.country`, `locations.preferred`, `locations.areas` (for each preferred area, the place names that count as inside it), `locations.anywhere_in_country_ok`, `locations.remote_ok`, `locations.hybrid_ok`, `work_authorization.statement`, and the yes-or-no facts `work_authorization.authorized_to_work_in_us`, `work_authorization.requires_sponsorship_now_or_in_future` and `work_authorization.us_citizen`. The work-authorization values are copied word for word into answers and never generated. `build-profile` refuses a key not in this list and names the key, never a value. `search.employment_types`, `roles.families` and `locations.country` are required. The preferences fingerprint is taken over the parsed values, so comments and key order do not change it; the model reads every value except `roles.title_words` and `work_authorization.statement`.

**Steps for each posting that is new, changed, or not yet decided under the current matcher version:**

1. Rules. Conservative, written rules can log a no-match with the rule's name and no model call (A14).
2. Model. Remaining postings go to Claude with the matching instructions, the profile and the preferences as a cached prefix and the posting after it. The rubric of section 6.3 stays on the laptop. The answer is structured: outcome, a fixed reason category, one sentence under 200 characters that cites a fact from the posting (never from the resume), and tags such as "term not stated".
3. Log. One new row per decision, stamped with the posting's fingerprint, the matcher version, the full model ID, token usage, cost and stop reason. Decisions are never overwritten.

The **matcher version** is a hash of the model ID, the instructions, the rules, the output schema, the profile fingerprint and the preferences fingerprint. A refusal, a cut-off answer or an answer that fails validation becomes "not decided" with that cause, is counted in the report and is retried in a later run, in the order of A16. There is no automatic switch to another model, so measured precision and recall describe one model. Current models reject sampling settings such as temperature, so repeatability comes from stored decisions, not from re-running.

**Spending cap.** Before each call the pipeline reserves the worst case (counted input tokens at the input price plus the maximum output at the output price). If that would cross the cap, the posting is logged "not decided: cap reached" and the run stops calling the model. After each call the exact cost from the response's usage is added. Prices live in a table keyed by model ID, and a model with no price entry stops the run before it starts. The same reserve is then checked against the monthly budget (A48): added to the cost stored for the last 31 days, it must stay within `CLAUDE_MONTHLY_BUDGET_USD`, and for matching within `MATCH_MONTHLY_CAP_USD`. If the budget would be crossed, the item is logged "not decided: monthly budget reached" and the run stops calling the model for every purpose; if only the matching share would be crossed, it is logged "not decided: matching share reached" and only matching stops. The Claude Console offers only monthly limits, so the owner also sets one there, on this project's own workspace, as a backstop: $40, above the code's $35, so the code stops first. If the API answers that the credits ran out or the workspace limit was reached, that item and the rest are logged "not decided: no API credit" or "not decided: Console limit reached", no further call is made, and the run exits 5 (A48, section 6.1).

### 2.3 Receipts

Five receipts, each defined in section 6: the daily coverage report, the estimated miss rate, the matcher's precision and recall, the receipt inside each prep packet, and the spending receipt.

### 2.4 Prep

For each match the owner shortlists, a packet on the company and the role.

1. The pipeline fetches each source itself with the polite client: GET only, robots.txt respected, nothing behind a login. It stores the text, its SHA-256, the address and the fetch time.
2. Claude extracts claims with citations switched on over the stored text. Citations cannot be combined with structured output in one request, so this call returns lines of text, and any line without a citation is dropped and counted.
3. Code checks that each quoted passage is present in the stored copy. A miss becomes "quote not found".
4. A second pass is a fresh request that sees only the claim, the quoted sentence with its neighbours, and the source's title and date. It returns supported, partly supported, not supported or not checkable.
5. The packet shows supported claims with quote, link and fetch time. Partly supported claims are flagged. Everything else stays visible in a "dropped" list with its reason.
6. A separate section, marked "not source-checked", holds suggestions drawn only from the profile and the posting.

What this does not catch: a source that is wrong, stale or self-promotional; a real quote about a namesake; a fact nobody extracted; pages that need JavaScript. Published audits found automatic claim checkers right about four times in five, so the packet shows its dropped claims instead of hiding them.

### 2.5 Applying

The agent prepares; the owner submits.

- Questions come from Greenhouse's public single-job request (`questions=true`) or from the owner's paste (A27).
- The tailored resume is a selection and ordering of bullet IDs from `resume.yaml`. Code copies the text, so nothing can be invented. It is rendered on the laptop, where the contact details are.
- Each answer sentence carries the ID of the fact it rests on. Code rejects a sentence with no fact, or with a number, date, employer or tool name that its fact does not contain.
- Sensitive questions follow A26.
- The owner approves the exact text. The approval is logged with a hash of what was approved.
- There is no submit path. A test asserts that the only HTTP method the job-board client can send is GET.

### 2.6 Dashboard

A view-only Next.js site on Vercel, reading the database server-side.

- **Today.** One of three plain verdicts, then today's matches in the A12 order. "Complete" needs a run finished today, every board read and every posting decided. "Complete with gaps" lists each gap: failed boards, companies not covered, postings not decided. Postings that passed the rules but were not judged are listed apart from matches (A48). "No complete run today" appears 3 hours after the scheduled time.
- **Decisions.** Every decision with its reason, searchable, including no-matches.
- **Receipts.** The figures of section 6 with their counts and dates.
- **Companies.** One coverage state per company per day.
- **Posting.** Its text, decision history and events.

## 3. Out of scope

- LinkedIn in any form, and any site that needs a login or a paywall bypass.
- Submitting applications, filling web forms, or any request other than GET to a job-board host.
- Undocumented, internal or robots-disallowed feeds. Workday, Oracle, iCIMS and company-own sites are reported as not covered.
- Search-engine scraping and search APIs.
- Reading email, finding referrals or contacts, scheduling interviews, tracking stages after "applied".
- Standalone cover letters. One is drafted only when a posting's own form asks for it.
- Measuring the claim checker's own accuracy with hand labels. It is listed as a risk instead.
- More than one user, a mobile app, or alerts beyond A34.
- Any public deployment that holds real data.

## 4. Where it runs and its secrets

| Place | Runs | Holds |
| --- | --- | --- |
| GitHub Actions | CI, the daily run, every Claude call, migrations, the paid quality check, backups | repository secrets and variables |
| Laptop | tests, discovery dry runs, the owner's command-line tool, resume rendering | `profile/`, `.env` |
| Supabase (Free) | Postgres | the data |
| Vercel (Hobby) | the dashboard | one read-only database address |

| Name | Kind | Used by | From |
| --- | --- | --- | --- |
| `DATABASE_URL` | GitHub secret | daily run, migrations | M2 |
| `COMPANIES_TOML` | GitHub secret | daily run | M2 |
| `DAILY_RUN_ENABLED` | GitHub variable | switches the schedule on when `true` | M2 |
| `ANTHROPIC_API_KEY` | GitHub secret | matching, prep, applying, quality check; a key from this project's own Console workspace (A48) | M3 |
| `PROFILE_TEXT`, `PREFERENCES_TOML` | GitHub secrets | matching and later | M3 |
| `CLAUDE_MODEL` | GitHub variable | every Claude call (A16) | M3 |
| `MATCH_RUN_CAP_USD` | GitHub variable | matching: $1.00 per run (A16) | M3 |
| `CLAUDE_MONTHLY_BUDGET_USD` | GitHub variable | every Claude call: $35 in any 31 days, all purposes together; unset or 0 means no call (A48) | M3 |
| `MATCH_MONTHLY_CAP_USD` | GitHub variable | matching: at most $25 of that budget in any 31 days; $25 when unset, never more than the budget (A48) | M3 |
| `QUALITY_CHECK_CAP_USD` | GitHub variable | the paid quality check: $2.00 per run (section 6.3) | M6 |
| `PREP_RUN_CAP_USD` | GitHub variable | prep: $3.00 per run (A22) | M7 |
| `APPLY_RUN_CAP_USD` | GitHub variable | applying: $1.00 per run (A38) | M8 |
| `DASHBOARD_DATABASE_URL` | Vercel variable, server-only | dashboard | M4 |
| `OWNER_DATABASE_URL` | laptop `.env` | owner's command-line tool | M4 |
| `SECOND_SOURCE_URL` | GitHub variable | miss rate | M5 |
| `BACKUP_PASSPHRASE` | GitHub secret | backups | storage (A50) |
| `JOB_LEDGER_USER_AGENT` | optional, anywhere | discovery (A7) | M1 |
| `TEST_DATABASE_URL` | optional, laptop and CI | Postgres tests; the database name must end in `_test` | M1 |
| `REQUIRE_POSTGRES_TESTS` | set to `1` in the CI workflow | turns skipped Postgres tests into failures | M1 |

Facts that shape this. Supabase's direct database host is IPv6-only on the Free plan and GitHub Actions and Vercel reach it over IPv4, so both use the shared pooler: session mode on port 5432 for the pipeline, with the host copied from Supabase's Connect dialog. A project's region cannot be changed later. The project is in East US (Ohio), `us-east-2`, so the dashboard's Vercel functions are to be set to Cleveland, `cle1`, the nearest Vercel region, instead of Vercel's default, Washington, D.C. The daily run and the migrations share one concurrency group in GitHub Actions, so only one of them writes at a time. Free projects pause after about a week of low activity, hold 500 MB and have no automatic backups. GitHub can delay or drop a scheduled run and always runs the workflow file from the default branch. A private repository's free Actions allowance is $12 a month, about 2,000 minutes on the standard Linux runner, and with no payment method on file usage stops when it is used up. The owner's Claude plan includes $200 of Claude API credits each billing cycle, given to one Console organization and shared by every workspace in it. They expire at the end of the cycle, do not pay for Claude Code, and stop coming when the plan ends on 2027-03-01. A workspace's spend limit resets on the 1st of each calendar month. With no credit left and no payment method, the API answers "Your credit balance is too low to access the Anthropic API" and nothing is charged. Vercel Hobby functions stop at 300 seconds, which is why Vercel serves only the dashboard. GitHub masks secret values in logs, but not reliably once a value is transformed, so the pipeline never prints them.

The code reads environment variables and does not load `.env` by itself. `.claude/settings.json` denies Claude Code any read of `.env`.

## 5. Data model

Postgres, in a schema named `job_ledger`, not `public`, so Supabase's HTTP API does not expose it. Every table has row-level security switched on and no policy, which denies every row to roles that neither own the table nor bypass row-level security. The pipeline is the only writer of everything except the owner-action tables of milestone 4. Migrations are numbered SQL files applied by `python -m job_ledger migrate`, which records each file's checksum and refuses to continue if an applied file has changed. `discover` refuses to run while a migration is waiting. Only one run writes at a time: a run takes a database lock, and a run that a later run finds still marked `running` is marked `failed`. The lock belongs to one database session, so the pipeline connects directly or through a session-mode pooler. A run that finds at its end that it no longer held the lock (as through a transaction-mode pooler), or that another run marked it failed, is stored as `failed` and exits with a database error, because another run may have written at the same time. A run that stops early on any other error marks itself `failed` if the database still answers, and otherwise the next run does. A migration file may not commit or roll back the transaction it runs in. Supabase's three API roles, `anon`, `authenticated` and `service_role`, are stripped of every privilege on the schema, whatever a project's defaults grant; this matters most for `service_role`, which bypasses row-level security.

Tables built in milestone 1:

| Table | One row per | Main columns |
| --- | --- | --- |
| `schema_migrations` | applied migration | `version`, `name`, `checksum`, `applied_at` |
| `boards` | board | `board_id`, `ats`, `region`, `token`, `token_key` (lower case), `api_host` (where it was last read), `company_name`, `vendor_company_name`, `origin`, `created_at`, `first_read_at`, `last_read_at`; unique on (`ats`, `region`, `token_key`), the parts of its postings' stable IDs |
| `runs` | run | `run_id`, `started_at`, `finished_at`, `status` (running, complete, complete_with_errors, failed), `triggered_by`, `code_version`, `boards_listed`, `requests_sent` |
| `board_fetches` | board per run | `run_id`, `board_id`, `fetched_at`, `outcome`, `error_kind`, `error_detail`, `http_status`, `first_read`, `requests_sent`, the six posting counts, `warnings` |
| `postings` | posting | `posting_id` (the stable ID), `board_id`, `external_id`, `group_key`, the stored fields of section 2.1, `content_hash`, `meta_hash`, `status` (open, closed), `first_seen_at`, `last_seen_at`, `closed_at`, first and last run |
| `posting_events` | change | `event_id`, `posting_id`, `run_id`, `event_type` (first_seen, changed, closed, reopened), `occurred_at`, `detail` |

A view, `run_totals`, sums `board_fetches` per run, so the totals have one source.

Built in milestone 2 (migration `0002_daily_run`):

| Object | Change |
| --- | --- |
| `companies` | new table, one row per company in the list, including companies with no readable board: `company_id`, `name` (exactly as the list writes it, unique), `created_at` |
| `boards` | gains `company_id`; `etag`, `etag_items` (Lever's first-response size) and `etag_version` from the latest complete read |
| `board_fetches` | gains `company_id` (the company at the time of the run), `not_modified`, and the outcome `recent` |
| `run_totals` | gains `boards_not_modified` and `boards_recent` |
| `company_coverage` | new view: each company's board counts and coverage state per run, by the rules of section 2.1 |

Built after milestone 2 (migration `0003_listed_boards`):

| Object | Change |
| --- | --- |
| `boards` | gains `listed`: false once a run that recorded its whole list did not hold the board, true again once the board is back and a read of it is applied (A47) |
| `open_postings` | new view: open postings on boards the list still holds; later milestones read open postings from here |

Tables planned for later milestones. Their columns are fixed when each milestone is built.

| Milestone | Table | Purpose |
| --- | --- | --- |
| M3 | `decisions` | one row per decision: posting, fingerprint, outcome, decided by rule or model, reason category, reason, tags, matcher version, model ID, usage, cost, stop reason |
| M3 | `api_calls` | one row per Claude call: purpose, model, token counts by kind, cost, run |
| M4 | `owner_status` | shortlisted, applied (with date) or dismissed (with reason), kept apart from the agent's decision |
| M5 | `second_source_entries` | each entry of the public list: its link, the parsed system, board and posting ID, dates listed, and the posting it was linked to and by which rule |
| M5 | `miss_rate_snapshots` | each computed estimate with its counts, window and status |
| M6 | `label_sets`, `label_items` | the frozen sample: stratum, sampling probability, rubric fingerprint, the label and the unsure tick |
| M6 | `evaluation_runs` | each paid quality check: matcher version, counts, figures, cost |
| M7 | `sources`, `prep_packets`, `claims` | stored source copies, packets with their receipt, and each claim with quote, checks and verdict |
| M8 | `application_questions`, `application_packets` | questions with their origin, and the selected bullets, answers, checks and the approval hash |

## 6. How each receipt is computed

Every figure is shown with the counts it came from and the date it was computed. A figure that cannot be computed says why instead of showing a number.

### 6.1 Daily coverage report

Computed from the run's `board_fetches` rows.

| Figure | Definition |
| --- | --- |
| Boards listed | enabled entries in the company list |
| Boards checked | boards with a complete read in this run (`ok` or `ok_empty`) |
| Boards unchanged | checked boards that the server said had not changed (HTTP 304); part of the checked count |
| Boards recently read | not requested because a run requested them less than 6 hours earlier (`recent`); the earlier read stands, and they count as read |
| Boards failed | `not_found` or `error`, each with its reason |
| Boards skipped | not read because the request cap was reached, the host was paused, the host's robots.txt disallows an address the board needs or could not be read, or the board's last request, less than 6 hours earlier, did not end in a complete read (`too_soon`); boards on a system with no adapter are counted separately as not covered |
| Companies | each company's coverage state (section 2.1): covered, partly covered, not read or not covered |
| Postings seen | postings returned by the complete reads |
| New | IDs not stored before, on boards that already had a complete read |
| Backlog | IDs first stored on a board's first complete read, kept apart so day one does not look like a flood of new postings |
| Changed | stored open postings whose fingerprint differs |
| Closed | stored open postings absent from a complete read |
| Reopened | stored closed postings present again |
| Errors | every failed or skipped board with one reason: not found, HTTP error, network, timeout, rate limited, blocked, incomplete, invalid response, too large, redirect, request cap, host paused, robots, too soon, unconfirmed (A46), internal (a fault in this program, recorded by its type only) |
| Warnings | a board that lost at least 5 and more than half of its open postings in one read; a board where at least 5 and more than half of its open postings changed in one read; duplicate IDs in a feed; a system name that looks like a misspelling of one that is read |

Checked, recently read, failed, skipped and not covered always add up to listed, and the four company states add up to the companies listed. In a dry run there is no database, so only boards and postings seen are computed and the others read "not computed". The report is written as JSON and as a Markdown summary. Company names, board tokens and the vendor's own name for a company appear in logs and reports only when `--show-names` is given, which is used for the placeholder list and on the laptop. Without it a board is named by its system and its position in the list, such as `greenhouse #3`, and a system outside the known list of job-board systems is shown as `other`, because in a private list that field could hold a company's name. A scheduled run with the private list therefore shows which systems the list uses, each board's position, outcome and counts, but no name.

The run exits with an error when no board was read or recently read, or when more than a fifth of the boards on supported systems were not read (failed or skipped), so GitHub sends its failed-run email. The share is set with `--max-unread-share`. Exit codes: 0 success, 1 this rule, 2 a usage or configuration error (an output file that cannot be written included), 3 a database error, 4 an unexpected error in this program, and from milestone 3, 5 when the API refused Claude calls for a missing credit or the Console limit while the monthly budget is above 0 (A48). When both happen, too many boards unread and a refused Claude call, the run exits 1.

### 6.2 Estimated miss rate

Question answered: of the in-scope postings on boards the agent is able to read, what share did the agent's own discovery miss?

- **Population.** Postings on the three supported systems that pass the scope rule (the same written rule as A14, applied identically to both methods; its A49 filter reads titles only here, because entries on the public list have no description or employment type) and were open during the window. The unit is one job: copies of one Greenhouse job count once.
- **Method one.** The daily feed reads of boards the agent knew from its own sources. `n1` is the number of in-scope jobs it saw in the window.
- **Method two.** The public list (A18). Each entry's link is parsed into system, board and posting ID. `n2` is the number of parsed, in-scope entries listed in the window. Entries on other systems are counted as "outside reach". Entries whose link cannot be parsed are listed for the owner as "unlinked".
- **Overlap.** `m` is the number of jobs found by both, matched on the parsed ID only.
- **Estimate.** Chapman's estimator of the total: `N = (n1 + 1)(n2 + 1) / (m + 1) - 1`.
- **Range.** A 95% transformed-logit interval. With `a = n1 - m + 0.5`, `b = n2 - m + 0.5`, `c = m + 0.5` and `s² = 1/a + 1/b + 1/c + c/(ab)`, the limits are `(n1 + n2 - m) - 0.5 + (ab/c) · exp(∓1.96 · s)`.
- **Figures shown.** Missed by the feeds, `1 - n1/N`, with the range from the two limits. Missed by both methods, `(N - (n1 + n2 - m)) / N`.
- **Guards.** With `m = 0` the report reads "not estimable" and shows the counts. With `m` from 1 to 6 it shows only the counts, marked "not enough data", with no range and no percentage (A19). Seven is a chosen rule of thumb: Chapman's estimator is described as nearly unbiased from about seven overlaps.
- **Window.** Jobs are pooled over a rolling 28 days and counted once each, never by adding daily counts. A dated snapshot is stored weekly.

Worked example, used as a test: `n1 = 40`, `n2 = 25`, `m = 20` gives `N = 49.76`, range 46.0 to 65.3, missed by the feeds 20% (13% to 39%), missed by both 10%.

Why it is a floor. The estimate assumes the two methods find postings independently. They do not: the list's maintainers index the same public career pages, so a posting one method finds is more likely to be found by the other. That kind of dependence makes the estimated total too low and the miss rate too small. The range covers sampling error only. Three things keep the figure honest. Boards learned from the list are tagged and join method one's population only for later windows, never the one that revealed them. Every posting found only by the list is shown to the owner by name as a concrete miss. And companies the agent cannot read are reported on their own line, never folded into this number.

### 6.3 Matcher precision and recall

Measured on about 100 postings labeled by hand (A20).

- **Sample.** Drawn at random within three groups from one frozen set of decisions: 40 from predicted matches, 40 from postings the model rejected, 20 from postings the rules rejected. The size of each group at that moment is stored. If a group is smaller than its share, all of it is taken and the rest goes to the model-rejected group.
- **Blind labels.** The labeling tool shows only the posting, in shuffled order. The agent's decision and reason stay hidden until the label is saved. The rubric is written before any label and its fingerprint is stored with each one.
- **Precision.** Labeled-yes among the sampled predicted matches, with a 95% Wilson interval. Example: 36 of 40 gives 77% to 96%.
- **Recall.** Estimated true matches found, divided by estimated true matches in the pool the model judged. Found is the precision times the number of predicted matches. Missed is the share labeled yes among sampled model rejects times the number of model rejects. The range comes from 10,000 seeded draws of both shares from beta distributions with a half prior. With fewer than 10 labeled true matches the report reads "insufficient data".
- **Rule-reject audit.** Reported apart from recall: "0 matches in 20 audited rule rejects, so at most 13.9% of rule rejects are matches (95%)". Any match found there is a rule defect and is shown.
- **Unsure and not decided.** A second figure excludes labels ticked "unsure". Postings that were not decided are excluded and counted beside the figures.
- **Staleness.** Each figure carries the matcher version, rubric fingerprint and date. When the matcher version changes, the figures are marked out of date until the paid check is run again. That check is started only by hand, has its own $2.00 cap and caches results by matcher version and posting fingerprint.

What 100 labels can show: precision to within about 10 to 12 points, and recall only coarsely. Finding 18 of 20 labeled true matches gives 70% to 97%. The frozen set is never used to tune the instructions; tuning examples come from postings outside it.

### 6.4 Prep packet receipt

Per packet: sources attempted, fetched, blocked (by robots.txt or a login wall) and failed; claims extracted; claims dropped for having no citation; quote checks passed and failed; counts for each second-pass verdict; claims shown and dropped with reasons; model IDs; cost.

### 6.5 Spending receipt

Per run and per purpose (matching, prep, applying, quality check): calls made, tokens by kind (input, output including thinking, cache writes, cache reads), cost computed from usage, the cap, postings deferred by the cap, refusals and cut-off answers. The total of the last 31 days is shown beside the monthly budget and the matching share (A48). The calendar month to date is shown too, for comparison with the Console limit. The receipt counts the postings and packets waiting for each cause: monthly budget reached, matching share reached, Console limit reached, no API credit.

## 7. Milestones in build order

Each milestone is one pull request and is not merged until the checks of its done-checklist section that can run before a merge pass. The rest are checked on `main` afterwards.

| # | Milestone | Builds | Needs from the owner |
| --- | --- | --- | --- |
| 1 | Discovery foundation | project setup, CI, the polite client, the three adapters, sync rules, the database schema and store, the coverage report, a dry-run workflow | nothing |
| 2 | Live daily run | Supabase connection, migration workflow, the schedule, the private company list, per-company coverage states, robots.txt and 304 handling, the 6-hour floor, a command that turns a board or job link into a list entry | create the Supabase project; set `DATABASE_URL` and `COMPANIES_TOML`; the company list |
| 3 | Decisions | profile builder, rules, the Claude matcher behind a small interface, the decision log, the cap and spending receipt | resume and preferences in `profile/`; this project's Console workspace with a $40 monthly limit and `ANTHROPIC_API_KEY` from it; then `CLAUDE_MONTHLY_BUDGET_USD` (A48) |
| S | Storage | text retention (A32), weekly encrypted backups and a restore test (A33) | the backup passphrase |
| 4 | Dashboard | the view-only site, the three verdicts, the owner's command-line tool for shortlist, applied and dismiss | create the Vercel project |
| 7 | Prep packets | source fetching and storage, claim extraction, the quote check, the second pass, the packet receipt | shortlist something |
| 8 | Applying | question intake, bullet selection, answer drafts with fact IDs, the checks, approval, local rendering | approve drafts; submit |
| 6 | Matcher quality | the rubric, sampling, blind labeling, the estimators, the paid check | write the rubric; label 100 postings |
| 5 | Miss rate | reading the public list, link parsing, linking, the estimator and its guards, the list of concrete misses | confirm the list's address |
| 9 | Demo and hardening | the fixture-only demo, a check that fails when no run finished | README and INTERVIEW.md |

Milestone 1 depends on nothing private. The numbers are fixed labels, and the rows are in build order (A50): matches, then the storage work moved out of milestone 9, the dashboard, prep and applying while applications are open and credits last, and then the receipts of 6 and 5. Milestones 3 and 4 still put matches in front of the owner before the receipts, as chosen. Everything is to be merged by 2027-03-01.

## 8. Test plan

Principles: tests never touch the network or a paid API; fixtures are invented; each receipt's arithmetic is checked against a worked example in this file.

| Layer | What is tested | How |
| --- | --- | --- |
| Text and fingerprint | escaped HTML to text, whitespace, stable fingerprints, version prefix | unit tests |
| Polite client | GET is the only method; hosts outside the allow-list and plain HTTP are refused; spacing per host, and a wider gap from `Crawl-delay`, counted from the robots.txt request; every request checked against the host's robots.txt rules; retry and no-retry statuses; both `Retry-After` forms; the caps; host pause; size limit; redirects refused; the default User-Agent holds no contact detail; `If-None-Match` and 304; which ETags are sent back; robots.txt statuses and its size cap | unit tests on a fake transport with a fake clock |
| robots.txt | group choice by product token, merged groups, longest match, `allow` on a tie, `*` and `$`, escaped addresses, `Crawl-delay`; a rule with many `*` is matched quickly | unit tests against the examples of RFC 9309 |
| Adapters | field mapping for each system; completeness checks; 404; missing IDs; missing or wrongly typed fields fail the read; Lever paging, a board that ignores `skip`, and the EU host; Ashby ID fallback, the compensation flag and unlisted postings; ETags kept, sent back and refused when from an older read version; a 304, and Lever's follow-up and full re-read after one; no Lever ETag kept for a board longer than its first response | unit tests on invented responses shaped like the documented ones |
| Links | board and posting links of each system, systems not read yet, links that name no board, fixed address parts before a board's name, a link with no scheme that holds a URL in its query, entries that the company list accepts; `add-board` appends, keeps line endings and refuses a repeat | unit tests, and the command line on temporary files |
| Sync | the cases of section 2.1, backlog, duplicates, a fingerprint version change, the mass-closure and mass-change warnings, a read that empties a board | unit tests of a pure function |
| Run | one failing board does not stop the others; a failed read closes nothing; every board has one outcome; the host pause; a store failure marks the run failed; a broken console does not stop the run; names hidden unless asked for; exit code rules; the 6-hour floor, the `recent` outcome, a board whose last request failed (`too_soon`), the floor before the host pause; robots.txt asked once per host, a disallowed board, an unreadable robots.txt, a cap that stopped it, a long `Crawl-delay`; an unchanged board; company coverage states; a large Ashby closure waits for the next read, which is applied whatever it finds, also after the 6-hour floor, a failed request or an HTTP 304; a board that leaves the list stops counting as open, unless the run stopped early, and counts again once a read of it is applied; a misspelt system name gets a warning | unit tests with a fake store, and the command line on a fake transport and against Postgres |
| Database | migrations apply twice without change; migration 0002 carries existing boards and runs over; ETags kept with a complete read and cleared without one; `recent` and `not_modified` rows; the company coverage view agrees with the report; a changed migration is refused; a failed migration leaves nothing behind; a four-day story produces the expected rows, events and totals; a board is written completely or not at all; events cannot be updated, deleted or truncated; row-level security is on for every table and the three API roles hold no privilege; a migration that commits is refused; one run writes at a time, and a run that lost its lock is stored as failed | integration tests against Postgres 17, run in CI; skipped locally without `TEST_DATABASE_URL` |
| Repository | no email-shaped text in tracked files, in UTF-8, Latin-1, UTF-16 or UTF-32; `.env` and other env files, `.venv`, `profile/`, a real company list, run reports and documents ignored, and no ignored file or document tracked; every action pinned to a commit and every container image to a digest; workflows cannot write to the repository; secrets reach single steps only, never with `--show-names`; the schedule waits for `DAILY_RUN_ENABLED`; the daily run and migrations never overlap, run only from `main`, and the daily run applies waiting migrations first; test data is small and invented | unit tests |
| Matcher (M3) | rules, the employment-type filter (A49) among them; request building; every stop reason; cap arithmetic including the reserve; the 31-day budget and the matching share, across runs started by hand too; an unset budget makes no call; a "credit balance is too low" answer and a spend-limit answer stop the calls and give exit code 5; decision logging; no secret text in logs | unit tests with the Claude client replaced by a fake transport |
| Receipts (M5, M6) | Chapman and its interval against the worked example; the guards (`m = 0`, `m` below 7, fewer than 10 labeled true matches); Wilson (18 of 20 gives 69.9% to 97.2%); the zero-of-n bound (0 of 100 gives 3.0%); seeded recall range | unit tests |
| Prep and applying (M7, M8) | quote check with non-ASCII and whitespace-heavy text; uncited claims dropped; an answer with an unsupported number is rejected; the client cannot send anything but GET | unit tests |
| Dashboard (M4) | verdict rules; a visitor who is not signed in sees no data; a new run appears without a redeploy | unit tests and one test against a preview deployment |
| Workflows | syntax of every workflow file | `actionlint` in CI |

CI runs lint, format check, the full test suite with Postgres, and `actionlint` on every pull request. Model quality is never asserted in CI: it is measured by the paid check of section 6.3, which only the owner starts.

## 9. Done checklist

Commands are for Git Bash in the repository folder.

### Milestone 1

- [x] `.venv/Scripts/python.exe -m pytest` ends with no failures. Postgres tests are reported as skipped unless `TEST_DATABASE_URL` is set.
- [x] `.venv/Scripts/python.exe -m ruff check .` prints `All checks passed!`, and `.venv/Scripts/python.exe -m ruff format --check .` reports nothing to reformat.
- [x] `.venv/Scripts/python.exe -m job_ledger discover --companies config/companies.example.toml --dry-run --show-names` prints one row per board, each `ok`, and totals where checked equals listed.
- [x] `.venv/Scripts/actionlint.exe` prints nothing.
- [x] `gh pr checks` shows `Lint and test` and `Read the placeholder boards` passed. The first one's log shows no skipped test, so the Postgres tests ran.
- [x] `git check-ignore .env .venv profile/` prints all three paths.
- [x] `git grep -n -i -e "YOUR NAME" -e "YOUR EMAIL"` prints nothing, with your own name and address substituted.
- [ ] Before the repository is made public, two history checks. Identities: `git log --all --format='%an <%ae>%n%cn <%ce>' | sort -u` lists only identities you are willing to publish, such as your GitHub no-reply address and GitHub's own committer. Content: `git log -p --all --format=%B | grep -n -i -e "YOUR NAME" -e "YOUR EMAIL"` prints nothing. That search cannot read files git treats as binary, such as UTF-16 text, so also run `git log --all --numstat --format= | grep "^-" | sort -u`, which lists every such file in the history, and check each one by hand. GitHub keeps commits that a force-push replaced, reachable by their IDs and through pull requests, so these checks cover only what the branches hold now: publish from a new repository that holds only the checked branches, or first have GitHub Support remove the old references.

### Milestone 2

- [x] The checks of milestone 1 pass again. The dry run's last line reads `Requests: 10 sent of at most 28`: four robots.txt files, four boards and two Lever follow-ups.
- [x] `.venv/Scripts/python.exe -m job_ledger add-board https://jobs.lever.co/leverdemo --company "Lever demo"` prints a `[[board]]` entry and sends no request.
- [x] After the merge, the Actions page shows "Migrate the database" passed, and its log lists `applied 0001_discovery` and `applied 0002_daily_run`.
- [ ] With `COMPANIES_TOML` set, `gh workflow run daily.yml` finishes. Its summary has a Companies line, and neither its log nor its summary holds a company name.
- [ ] Started again within 6 hours, it shows every board read in the first run as recently read, any board that failed as skipped (`too_soon`), and `Requests: 0 sent`, unless the first run skipped a board before requesting it: one skipped by the request cap or a host pause is requested, and for one that robots.txt disallowed the host's robots.txt is read again.
- [ ] A run the next day shows unchanged boards as `ok (unchanged)` and adds no duplicate postings.
- [x] A company on an unsupported system is listed as not covered.
- [ ] After `gh variable set DAILY_RUN_ENABLED --body true`, the Actions page shows a scheduled run that finished, and the database holds its run row.

### Later milestones

- [ ] M3: every posting from the latest run has exactly one current outcome; the run's spending receipt is at or under the cap; a run with the cap set to $0.00 logs every posting as "not decided: cap reached" and makes no call; a run with `CLAUDE_MONTHLY_BUDGET_USD` unset or 0 logs every posting that passes the rules as "not decided: monthly budget reached" and makes no call.
- [ ] Storage: one backup restores into a local database; text past the retention window is gone and its rows remain.
- [ ] M4: the production address opened in a private window shows a login and no data; today's verdict matches the run; a shortlist made with the command-line tool appears on the site.
- [ ] M7: opening three claims in a packet, each quote is found on the linked page; the packet lists what it dropped.
- [ ] M8: every bullet in a tailored resume is word for word in `resume.yaml`; no answer exists for a sensitive question; nothing was submitted.
- [ ] M6: 100 labels are stored with the decision hidden at labeling time; precision and recall are shown with ranges and the matcher version.
- [ ] M5: the miss-rate receipt shows `n1`, `n2`, `m` and a range, or says why not; every list-only posting is named.
- [ ] M9: the demo address shows only invented data.

## 10. Sources

- Greenhouse Job Board API: <https://docs.greenhouse.io/job-board.html>
- Lever Postings API: <https://github.com/lever/postings-api>; robots.txt with `Crawl-delay: 1`: <https://api.lever.co/robots.txt>; Greenhouse's API robots.txt: <https://boards-api.greenhouse.io/robots.txt>
- Ashby public job postings API: <https://developers.ashbyhq.com/docs/public-job-posting-api>
- Robots Exclusion Protocol, RFC 9309: <https://www.rfc-editor.org/rfc/rfc9309.html>; `Retry-After`, RFC 9110: <https://www.rfc-editor.org/rfc/rfc9110.html>
- Chapman's estimator and its variance: <https://arxiv.org/abs/2510.27580>; the transformed-logit interval: <https://arxiv.org/abs/2307.11705>; the seven-overlap rule of thumb: <https://www.zoology.ubc.ca/~krebs/downloads/krebs_chapter_02_2021.pdf>
- Wilson interval: <https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm>; recall intervals from stratified samples: <https://arxiv.org/abs/1202.2880>
- Claude API credits included with Claude plans, and workspace spend limits (checked 2026-12-19): <https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers>, <https://platform.claude.com/docs/en/manage-claude/workspaces>
- Claude API pricing, structured outputs and citations: <https://platform.claude.com/docs/en/about-claude/pricing>, <https://platform.claude.com/docs/en/build-with-claude/structured-outputs>, <https://platform.claude.com/docs/en/build-with-claude/citations>
- Supabase connections and the Free plan: <https://supabase.com/docs/guides/database/connecting-to-postgres>, <https://supabase.com/docs/guides/platform/free-project-pausing>
- GitHub Actions schedules, limits and billing: <https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows>, <https://docs.github.com/en/billing/concepts/product-billing/github-actions>
- Vercel function limits and deployment protection: <https://vercel.com/docs/functions/limitations>, <https://vercel.com/docs/deployment-protection>
- Supabase regions and the Data API switch: <https://supabase.com/docs/guides/platform/regions>, <https://supabase.com/docs/guides/api/securing-your-api>
- GitHub on commits left behind by a force-push, and commit email privacy: <https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository>, <https://docs.github.com/en/account-and-profile/setting-up-and-managing-your-personal-account-on-github/managing-email-preferences/setting-your-commit-email-address>
