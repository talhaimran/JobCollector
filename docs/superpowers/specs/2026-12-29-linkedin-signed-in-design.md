# Signed-in LinkedIn, running headless — design

Status: on hold. Fast alerts come first (2026-12-29-fast-alerts-design.md); the risk to a real account wasn't worth it.

## Why

LinkedIn is the biggest source and it is failing. From 7 to 29 December 2026, LinkedIn blocked 103 of 104 sweeps
(HTTP 429) after 3.6 requests on average, out of a budget of 40. 1,225 of the 1,776 LinkedIn jobs saved so far have no
description, so they can't be scored properly. The signed-out pages also don't say whether a job is on-site, hybrid or remote.

## Goals

- An optional signed-in mode that finishes its searches, gets descriptions and reads LinkedIn's own workplace type.
- Runs on the existing schedule with no visible window after the first sign-in.
- Guest mode stays the default and works as it does today.

## Non-goals

- Applying to jobs, messaging, reading profiles, or anything on LinkedIn other than searching and reading jobs.
- Letting an AI run Job Collector. That is part 2 (below), with its own design.

## Anti-goals (a failure even if it "works")

- The app seeing, typing or storing a LinkedIn password, or answering a security check or CAPTCHA.
- Disguising the browser: no stealth plugins, faked fingerprints or proxies. If LinkedIn objects, the app stops.
- Turning signed-in mode on without the person choosing it after reading the risk.
- A LinkedIn problem stopping the other sources.

## Rules this changes

Phase 1 said "Never log in to any job site". The owner lifted that for LinkedIn only, as an opt-in. The other rules hold:
no AI calls, polite limits, one failing source never stops a run, no secrets in git.

## The risk, said plainly

Automated use of a signed-in account is against LinkedIn's user agreement and can get the account restricted. Settings says
this next to the switch, before it can be turned on. Low limits reduce the risk; they don't remove it.

## Approaches

1. **A separate browser profile driven by Playwright (picked).** Runs on schedule without the person's Chrome being open.
   Costs a package of about 46 MB.
2. **Browser extension.** Nothing to sign in to again, but only works while Chrome is open, is awkward to install by hand,
   and is a second codebase that "Update now" wouldn't cover.
3. **Pasting a session cookie.** Light, but too technical for people who use the double-click launchers.

## Design

### Step 1: a throwaway trial

Before any product code: a script outside the repo opens a window, the owner signs in, and the window closes. The script
then reopens the same profile headless, runs one search and reads five jobs, with normal pauses. It answers:

- Does the sign-in survive from the visible window to headless?
- Does LinkedIn serve the search and job pages without a security check?
- Do the pages give title, company, location, workplace type and description reliably?

If the first two fail, stop and rethink. Don't work around it.

### Browser and session

- Use installed Google Chrome, else Microsoft Edge (Playwright's `channel`), else offer to download Chromium once.
- The profile is separate from the person's own browser. It lives in this computer's private app folder:
  `~/Library/Application Support/JobCollector/linkedin-browser` or `%LOCALAPPDATA%\JobCollector\linkedin-browser`.
  It isn't kept in the data folder, which may sit in Documents and be synced by iCloud or OneDrive. The session is as
  sensitive as a password. The folder is readable by the owner only, and is never logged or committed.
- Only one browser can use a profile at a time, so signing in takes the same run lock as a job check.

### Reading jobs

- `sweep()` keeps the schedule, budget, oldest-search-first order and saving. Only the part that fetches a search page and
  a job page is swapped: guest uses today's code, signed-in uses the new `collector/sources/linkedin_browser.py`.
- It opens the ordinary LinkedIn search and job pages and reads what they show. It doesn't call LinkedIn's private API.
- Job ids stay `li-<number>`, so switching modes never emails the same job twice.
- LinkedIn's workplace type goes in as the `hint` to `normalize.detect_work_model`, which already trusts such a field.

### Limits

At most one sweep every 4 hours, 20 pages per sweep, 80 pages a day, and 8 to 20 seconds between pages. These are cautious
starting numbers, not known-safe ones.

### When something goes wrong

- **Signed out, or a security check:** stop at once, pause signed-in LinkedIn, and say so on the page and in the next
  email. It stays paused until the person signs in again. It doesn't switch to guest mode by itself.
- **Browser missing or crashed:** report it as a LinkedIn error for that run. The other sources carry on.

### Settings page

A "LinkedIn" section: a Guest / Signed in choice, the risk text, **Sign in to LinkedIn**, a status line ("Signed in",
"Not signed in", "Paused: LinkedIn asked for a security check"), and **Sign out**, which deletes the profile folder.

### Tests

Saved, cleaned-up copies of the pages for the parsing, and a fake browser for limits, pausing and errors. No test signs in
or contacts LinkedIn. The sign-in itself is checked by hand on a Mac, and on Windows when a machine is available.

## Part 2, later: letting an AI run it

A small local connector (MCP server) so an assistant such as Claude can start a check, see its status, and list or open the
jobs found. Job Collector still makes no AI calls; the assistant calls it. LinkedIn limits apply however a check is started.
The assistant can't sign in, change settings or lift a pause. Job descriptions are text from strangers, so the connector
labels them as content and not instructions. An assistant that can run commands, such as Claude Code, can already use
`python -m collector run`.

## Open risks

- LinkedIn may challenge headless browsers. The trial is there to find out first.
- LinkedIn changes its pages; the reader will need fixing when it does.
- "Sign in with Google" may be refused in this window. Signing in with a LinkedIn email and password avoids that.
