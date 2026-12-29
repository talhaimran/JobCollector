# Fast Alerts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Email a matching job about 15 minutes after it appears on a watched company's careers page.

**Architecture:** One scheduled job runs `collector run --due` every 15 minutes. `pipeline.run(only_due=True)` works out what is
due (companies always, LinkedIn by its own wait, the other boards every `SCHEDULE_HOURS`) and exits silently if nothing is.
Every career system has a reader with one signature, `fetch(conn, s, company, state, client) -> jobs`; `state` is a small
per-company dict kept in the `kv` table (ETag, last good check, failures in a row).

**Tech Stack:** Python 3.10+, requests, SQLite, the existing local page (vanilla JS), pytest.

**Spec:** `docs/superpowers/specs/2026-12-29-fast-alerts-design.md`

## Global Constraints

- No AI or LLM calls. No sign-ins. One failing source never stops the run. Random pauses between requests.
- Never commit secrets, the database, the profile, or anything about a real candidate.
- Tests never use the network. Python: 3.10 syntax. Existing tests keep passing on Linux and Windows.
- Tick 15 min; LinkedIn light wait 30 min, doubling to at most 240 after a block, halving after a clean check.
- "Couldn't be read" after 3 failures in a row. Nothing ticked by default. Groups start closed.

## Decisions made while planning

- **Newest first, not by title.** With no search text, Workday and Phenom (`sortBy=Most recent`) list newest first; with search
  text Workday sorts by relevance. So one list request covers every title, and the reader stops at the first page of old jobs.
- **Age window** is 24 h, or the time since the company was last read if longer (at most 3 days), so a computer that slept over a
  weekend misses nothing.
- **LinkedIn light checks sit behind `LINKEDIN_LIGHT` (off).** The design makes them a trial; off means today's sweeps, unchanged.
- **Old Windows schedules keep running `run-collector.cmd` unchanged.** New ones run `run-collector.pyw` with `pythonw`, because
  a console window flashing every 15 minutes would take the keyboard focus.
- **"Send an email even when nothing matches"** applies only to checks that include the job boards, or it would send 96 a day.
- **A 15-minute check is marked `quick` in `runs`,** so "Run now" never reports one as its own full check.

- **A company's own jobs are never duplicates of each other** (review finding): each has an exact ID. A copy from another site
  counts only if it was emailed in the last 30 days; unsent copies are marked as duplicates of the company's job.
- **403 or 429 from a company's site** doubles that company's wait: 30 minutes, 1 hour, 2, then 4.

## Review Focus

1. A run that dies after reading a feed but before saving: the ETag must not be stored, or those jobs are lost.
2. A company unticked and ticked again weeks later: its window is capped at 3 days, not weeks of old jobs.
3. The computer's clock moving back: nothing may stay "not due" until the old time passes.
4. A profile with a hand-written company line the app can't read: saving Settings must not delete it.
5. A pasted link or company name containing `;`, `|`, a newline or HTML: refused or escaped, never a new profile line.

### Task 1: Timing
Files: `pipeline.py`, `cli.py`, `schedule.py`, `config.py`, `db.py`, `webui.py`, `launchd/*.plist`, `windows/run-collector.pyw`.
Produces: `config.TICK_MINUTES = 15`; `normalize.is_due(last: str | None, minutes: float, now) -> bool` (5 min slack; future
`last` counts as due); `pipeline.run(..., only_due=False, now=None) -> dict | None`; `schedule.installed_minutes() -> int | None`;
`schedule.mac_plist(root)`, `schedule.windows_create(root)`; `runs.quick`; `GET/POST /api/schedule`.
- [ ] Tests: due/not due/slack/future clock; nothing due leaves no run row; boards run at 2 h and not at 15 min; a failed board
  waits its turn; both plist and Windows command; hours change leaves a 15-min schedule alone, old schedule kept on unrelated save.
- [ ] Implement, suite green, commit.

### Task 2: Company list and feeds
Files: `collector/companies.json`, `sources/companies.py`, `sources/feeds.py`, `sources/__init__.py`, `settings.py`, `filters.py`.
Produces: `JsonClient(session=None, sleep=...)`.`request(method, url, **kw)`; `companies.READERS`, `companies.load()`,
`companies.check(conn, s, c, now, client) -> (jobs, state)`, `companies.failing(conn) -> set[str]`,
`companies.from_link(url) -> TargetCompany`; `settings.valid_board(system, board) -> bool`; `filters.title_reason(job, s)`.
- [ ] Tests: 304 returns nothing; ETag saved only after jobs are; Greenhouse opens only new fitting
  jobs; three failures flag, one success clears; links for five systems; every shipped entry valid and unique.
- [ ] Implement, suite green, commit.

### Task 3: Workday
File: `sources/workday.py`. Tests: rough dates, stop at old page, "2 Locations" opened, Canada chosen from many, first check.

### Task 4: LinkedIn light and unconfirmed remote
Files: `sources/linkedin.py`, `normalize.py`, `emailer.py`, `webui.py`, `index.html`.
Produces: `linkedin.light(...)`, `normalize.remote_unconfirmed(job) -> bool`.
Tests: OR query, rotation, two job pages at most, double/halve/cap, label in email and API.

### Task 5: Company picker
Files: `webui.py`, `index.html`. Produces: `GET /api/companies`, `POST /api/companies/add`; `profile.target_companies` as a list
of `{name, system, board}`. Checked in the browser: search, tags, show all, add, save, setup step, keyboard, phone width, dark.

### Task 6: Dayforce and Phenom
Files: `sources/dayforce.py`, `sources/phenom.py`. Tests: token then search; newest-first paging; description from the job page.

### Task 7: README, one live dry run in a temporary folder, independent review, PR (not merged).
