# JobCollector: Self-Hosted Job Search Automation for LinkedIn, Indeed and Glassdoor

**Get the jobs that match you emailed as they appear: companies you choose are checked every 15 minutes (or less often, if you like), and LinkedIn, Indeed, Glassdoor, Randstad and Robert Half every few hours. No login, no AI, no subscription.**

[![tests](https://github.com/talhaimran/JobCollector/actions/workflows/tests.yml/badge.svg)](https://github.com/talhaimran/JobCollector/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/talhaimran/JobCollector)](https://github.com/talhaimran/JobCollector/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.13](https://img.shields.io/badge/python-3.13-blue.svg?logo=python&logoColor=white)](https://www.python.org/)
[![SQLite](https://img.shields.io/badge/storage-SQLite-003B57.svg?logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![Platforms](https://img.shields.io/badge/platform-macOS%20%7C%20Windows-lightgrey.svg)](#scheduling-macos-or-windows)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](#contributing)

![JobCollector Jobs found page: every collected job with the first filter it failed, grouped by rejection reason](docs/audit.png)

## Table of Contents

- [Why use JobCollector?](#why-use-jobcollector)
- [Features](#features)
- [Tech stack](#tech-stack)
- [Quick start](#quick-start)
- [Usage](#usage)
- [Configuration](#configuration)
- [How it works](#how-it-works)
  - [LinkedIn](#linkedin)
  - [Randstad Canada](#randstad-canada)
  - [Robert Half Canada](#robert-half-canada)
  - [Pipeline](#pipeline)
  - [How the pre-score works](#how-the-pre-score-works)
- [Jobs found and settings page](#jobs-found-and-settings-page)
- [Scheduling (macOS or Windows)](#scheduling-macos-or-windows)
- [Checking the filters](#checking-the-filters)
- [Project layout](#project-layout)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)

## Why use JobCollector?

Checking LinkedIn, Indeed, Glassdoor and a dozen company career pages every day takes time, and the built-in job alerts are noisy: they ignore your salary floor, mix in titles you don't want and send the same reposted job three times.

JobCollector is a **self-hosted job scraper and job alert tool** written in Python. By default it checks the career pages of the companies you picked every 15 minutes, and the job boards every 2 hours. It removes duplicates across sites, applies your hard filters (title, location, remote / hybrid / on-site, salary, dealbreakers), gives each job a keyword match score and **emails you only the new jobs worth reading**. Everything is stored in a local SQLite database you own, so you can see why each job was rejected.

It never logs in to any site and uses no AI or paid API. It runs on your own Mac or Windows PC.

## Features

- **Multi-source job aggregation:** LinkedIn (its own rate-limited client), Indeed and Glassdoor via [JobSpy](https://github.com/speedyapply/JobSpy), Randstad and Robert Half Canada, and the public career pages of the companies you pick, on **Greenhouse, Lever, Ashby, Workday, Dayforce and Phenom**.
- **Companies to watch:** tick employers from a list of over 120, or add one by pasting a link to its careers page. New jobs there reach you in about 15 minutes, unless you turn the 15-minute checks off.
- **Cross-site de-duplication:** a company + title + city fingerprint catches the same job on two boards and reposts.
- **Hard filters:** target and excluded titles, accepted cities, "remote in" countries, work model, employment type, CAD salary floor, excluded companies and dealbreaker phrases. Every rejected job keeps its `filter_reason`.
- **Keyword pre-score (0–100):** must-have keyword matches plus title match, with weights you tune from a live preview.
- **Email digest:** HTML + text email over Gmail SMTP with only new, passing, non-duplicate jobs above your cutoff.
- **No-terminal setup:** double-click a launcher, then six setup screens in your browser (data folder, job, companies, email, schedule, first check).
- **Local web page:** *Jobs found* lists every saved job and why it was filtered out; *Settings* changes everything, with a live match-score preview. At `http://127.0.0.1:8765`, on your computer only.
- **One data folder:** your settings, database and logs together, so you can back them up, sync them or move computers.
- **Scheduler built in:** installs itself into macOS launchd or Windows Task Scheduler.
- **Polite by design:** request budgets, random pauses and back-off, so it doesn't get your IP blocked.

Sites not used: ZipRecruiter and hiring.cafe block scripts outright, and Google for Jobs needs a real browser.

## Tech stack

| Area | Used |
|---|---|
| Language | Python 3.13 (standard library `sqlite3`, `smtplib`, `http.server`) |
| Job boards | [python-jobspy](https://pypi.org/project/python-jobspy/) 1.4.1 (Indeed, Glassdoor), `requests` + `beautifulsoup4` (LinkedIn, Randstad, Robert Half) |
| Company feeds | Greenhouse, Lever and Ashby public JSON APIs |
| Storage | SQLite (`data/jobs.db` in your data folder) |
| Config | `python-dotenv` (`.env`) + a Markdown profile (`candidate-profile.md`) |
| Scheduling | macOS launchd, Windows Task Scheduler |
| Tests / CI | pytest (no network, HTML/JSON fixtures), GitHub Actions |

## Quick start

No terminal needed.

1. **Download** the latest release: on GitHub open **[Releases](https://github.com/talhaimran/JobCollector/releases/latest)** and click **Source code (zip)** under Assets, then unzip it somewhere you'll keep it and can save files, such as Documents. Not inside Program Files or Applications, or on a read-only drive: the launcher stores its setup inside that folder.
2. **Double-click the launcher** in the unzipped folder:
   - **Mac:** `Launch JobCollector Mac.command`. The first time, macOS blocks files from the internet: right-click it → **Open** → **Open**.
   - **Windows:** `Launch JobCollector Windows.bat`. If SmartScreen appears, click **More info → Run anyway**.

   It checks for Python 3.10 or newer (and opens the download page if it's missing), installs what it needs the first time (a few minutes, needs internet: the packages in `requirements.txt` come from [PyPI](https://pypi.org) through pip), then opens Job Collector in your browser. Keep the small window open while you use the page; scheduled checks keep running after you close it.

   If the window says *Job Collector can't save files in this folder*, move the whole folder somewhere you own (such as Documents). If it says *Port 8765 is used by another program*, close that program and double-click again.
3. **Follow the six setup screens** that open the first time:
   1. where your job data lives (a folder in Documents is suggested);
   2. the job titles you want, where, and remote / hybrid / on-site;
   3. companies to watch, if you like (you can skip this);
   4. your Gmail details, with a Gmail [app password](https://myaccount.google.com/apppasswords) (not your normal password) and a *Send test email* button. You can skip email, but then Job Collector won't send you any updates: new jobs only show on the page;
   5. automatic checks: companies every 15 minutes, companies together with the job boards, or off; and how often to check the job boards (every 2 hours by default). This sets up the schedule on your computer;
   6. **Find jobs now** runs the first check while you watch.

   Everything can be changed later under **Settings** (and **Run setup again** is there too).

To open the page again later, double-click the launcher again; if the page is already open, it just opens it in your browser. Close the launcher window to stop the page.

### Updating

When a new release is out, a banner at the top of the page says so (the page asks GitHub at most once a day). Open **Settings → This computer** and click **Update now**, or run `.venv/bin/python -m collector update` (Windows: `.venv\Scripts\python -m collector update`; add `--check` to only see whether there's a newer version). Then close the launcher window and double-click the launcher again to finish.

An update replaces Job Collector's own files with the release's. Your `.env` (Gmail details), job search settings, saved jobs and logs stay as they are, and automatic checks stay as you set them, on or off. The replaced files are kept in `.update-backup/` until the next update. If an update is interrupted (the computer shuts down or the app is force-closed partway), open `.update-backup/<old version>/` and move everything in it back into the Job Collector folder, replacing what's there; or download the latest release by hand and copy your `.env`, `candidate-profile.md` and `data/` folder across. It won't update while a job check is running, or in a folder cloned with git (use `git pull` there). Version 0.1.0 can't update itself: download the latest release once by hand (step 1), then copy your `.env`, `candidate-profile.md` and `data/` folder from the old folder into the new one before you open it.

### For developers

```bash
git clone https://github.com/talhaimran/JobCollector.git
cd JobCollector
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

On Windows use `py -m venv .venv`, `.venv\Scripts\pip` and `.venv\Scripts\python`, and `copy` instead of `cp`. Put your Gmail details in `.env` (see [Configuration](#configuration)).

Start the page with `.venv/bin/python -m collector ui`: the first time it opens the same setup screens. Or describe the jobs you want in `candidate-profile.md` (in your data folder; the project folder by default):

```markdown
## Job Search Settings
- Target titles: Project Manager, Program Manager
- Exclude titles: Intern, Junior
- Search locations: Kitchener ON
- Search radius (miles): 25
- Locations: Kitchener ON, Waterloo ON, Cambridge ON
- Remote in: Canada
- Work model: Remote, Hybrid
- Employment type: Full-time
- Salary floor (CAD/year): 90000
- Must-have keywords: Agile, Jira, stakeholder management, AI/ML
- Dealbreaker keywords: security clearance required
- Excluded companies: Example Staffing Inc
- Target companies: Example Co | greenhouse | exampleco; Acme | lever | acme
- Email cutoff: 60
```

Target companies are `Name | system | board`, separated by `;` (see [Companies to watch](#companies-to-watch)); the page's *Companies* tab writes this line for you. Only the `## Job Search Settings` section is read. A blank setting turns that filter off, and each email lists the filters that were off.

Try it, then schedule it:

```bash
.venv/bin/python -m collector run --dry-run          # everything except sending; prints the email
.venv/bin/python -m collector schedule install       # check what is due every 15 minutes from now on
```

## Usage

```bash
.venv/bin/python -m collector settings        # show parsed settings
.venv/bin/python -m collector run --dry-run   # everything except sending; prints the email
.venv/bin/python -m collector run             # real run
.venv/bin/python -m collector report          # last 10 runs + which source is fastest
.venv/bin/python -m collector ui              # Jobs found + Settings page at http://127.0.0.1:8765
.venv/bin/python -m collector update          # install the latest release (--check: only check)
.venv/bin/pytest -q                           # tests (no network)
```

A dry run still saves jobs to the database. Those jobs count as "seen", so a later real run won't email them again.

A run searches each location and "Remote in" country once per search title. Target titles that contain another target title are not searched separately, so "Senior Project Manager" is covered by the "Project Manager" search. Indeed and Glassdoor are searched every run with a 3–8 s pause between queries. When one errors, the collector waits 30 s, then 60 s. After 3 errors in a row it skips that site for the rest of the run.

## Configuration

### Environment variables (`.env`)

| Key | Default | Meaning |
|---|---|---|
| `JOB_FOLDER` | this project folder | the data folder: `candidate-profile.md`, `data/jobs.db` and `logs/` (set it from the settings page, *This computer* tab) |
| `EMAIL_FROM`, `EMAIL_TO`, `SMTP_USER` | – | your Gmail address(es) |
| `SMTP_APP_PASSWORD` | – | a Gmail **app password** (Google Account → Security → 2-Step Verification → App passwords) |
| `RESULTS_WANTED` | `25` | results per JobSpy query |
| `SEND_WHEN_EMPTY` | `false` | `true` to get an email even with 0 matches |
| `SEND_PARTIAL_SCORES` | `false` | `true` to also email passing jobs that have no description, tagged *partial score* |
| `LINKEDIN_MIN_HOURS` | `4` | at most one LinkedIn sweep per this many hours |
| `LINKEDIN_REQUEST_BUDGET` | `40` | at most this many LinkedIn requests per sweep |
| `SCHEDULE_PLATFORM` | `mac` | `mac` or `windows`; the setup screens use the computer you're on, and *This computer* tab can change it |
| `LINKEDIN_LIGHT` | `false` | trial: one small LinkedIn search every 30 minutes instead of a big sweep every 4 hours |
| `SCHEDULE_HOURS` | `2` | how often to check the job boards; also on the settings page |
| `AUTO_CHECKS` | `15min` | `15min`: watched companies every 15 minutes; `boards`: together with the job boards; `off`: no automatic checks. Change it on the settings page or with `collector schedule`, which also install or remove the scheduled job |
| `SCORE_WEIGHT_KEYWORDS` | `0.7` | keyword share of the pre-score (title gets the rest) |
| `KEYWORD_FULL_MARKS` | `10` | keyword matches that give 100 |
| `TITLE_EXACT_SCORE`, `TITLE_CONTAINED_SCORE` | `100`, `70` | title scores; easiest to set from the settings page |

### Searching vs accepting a location

Two separate settings:

| Profile line | Settings page | Used for |
|---|---|---|
| `Search locations: Kitchener ON` and `Search radius (miles): 25` | Search locations, Search radius (miles); *Near* and *Within* on the setup screen | Where LinkedIn, Indeed and Glassdoor look. Each board applies the radius itself, so one city also covers its neighbours. Blank search locations fall back to Locations; a blank radius means 25 miles. |
| `Locations: Kitchener ON, Waterloo ON, Cambridge ON` | Accepted cities | The filter: hybrid and on-site jobs pass only in one of these cities. |

Search wide, accept narrowly. Jobs from inside the radius but outside your accepted cities (Guelph, Brantford, ...) are saved and shown on the *Jobs found* page as "Location not in your cities", so you can spot a city worth adding.

## How it works

### Timing

The scheduled job wakes every 15 minutes and checks only what is due: companies you watch every time, the job boards every `SCHEDULE_HOURS`, LinkedIn by its own wait. **Settings → This computer → Automatic checks** changes that:

- **On: companies every 15 minutes** (the default).
- **On: companies with the job boards**: both every `SCHEDULE_HOURS`. The job still wakes every 15 minutes, to resend an email that failed, apply changed settings or do a LinkedIn search that is due, but it doesn't read the companies' pages in between.
- **Off**: the scheduled job is removed, and nothing is checked or emailed until you click **Find jobs now** or run `collector run`. It stays off when you save other settings or update the app.

If nothing is due it stops at once and leaves no run record. An email that couldn't be sent goes out at the next check, without any jobs your settings have since ruled out. After you change titles, filters, keywords, scoring or the cutoff, jobs found in the last 3 days that the old settings rejected or scored too low are checked again, and new matches are emailed. The first check after updating the app does the same once for rejected jobs. **Find jobs now** and `collector run` check everything, except that LinkedIn keeps its own wait. The computer must be on and awake; after sleep, the next check covers everything that is due.

Updating from version 0.2 or older? Your schedule keeps its old timing until you click **Turn on 15-minute checks** in Settings, choose another kind of automatic checks there, or turn them off (or run `collector schedule install`).

### Companies to watch

Pick them in **Settings → Companies**. The list ships in `collector/companies.json`; a company that isn't there can be added with a link to its careers page. In the profile each one is written like this:

| System | Entry | How it is read |
|---|---|---|
| Greenhouse, Lever, Ashby | `Acme \| greenhouse \| acme` | the public list of open jobs. If it hasn't changed, the site answers with one line |
| Workday | `Manulife \| workday \| manulife.wd3/MFCJH_Jobs` | the careers page's own search, newest first. Once a day the top of the list is read to skip any jobs the company pins there |
| Dayforce | `OTIP \| dayforce \| ogc/CANDIDATEPORTAL` | the job board's own search |
| Phenom | `OpenText \| phenom \| careers.opentext.com/us/en` | the search results page (from the list or by hand; not by link) |

- Job pages are opened only for new jobs whose title fits.
- A company's first check covers today and yesterday. After that, each check reaches back to the last one that worked, up to 3 days.
- A job page that can't be read is tried again, less and less often, for 3 days. The job is scored and emailed when it can.
- A company site that refuses requests is asked less often: after 30 minutes, 1 hour, 2, then every 4.
- Every job a company lists counts as new, even with the same title as an earlier one. A copy on another site isn't emailed twice.
- A company that fails three times in a row shows **Couldn't be read** in the list. The others carry on.

### LinkedIn

LinkedIn rate-limits hard (429 "blocked" after a few dozen requests), so it has its own client with a request budget:

- **At most one sweep every 4 hours** (`LINKEDIN_MIN_HOURS`), whatever the run schedule.
- **At most 40 requests per sweep** (`LINKEDIN_REQUEST_BUDGET`): search pages and job pages both count. 5–12 s between requests.
- **Order:** first the job pages of jobs still missing a description, then the searches whose last success is oldest. A search that didn't finish stays oldest, so it goes first next time. Each search covers the time since its own last success plus an hour, so a skipped search misses nothing.
- **Search page, then its job pages:** each search page (10 jobs, newest first) is followed straight away by the job pages (descriptions) of its new jobs that pass the title, location, work model and company checks, then the next page or search. A search stops at the first page with nothing new. Jobs from finished pages are kept even if a later request is blocked.
- **Every search gets at least its first page:** job pages and extra pages stop once the budget left only covers page 1 of each search still to come. Jobs left without a description are saved and fetched first next sweep (up to 3 tries). A search cut short goes first next sweep.
- **The first 429 ends the sweep** with no retries. The next sweep comes after the usual 4 h; there's no growing back-off, since a blocked sweep costs only a request or two.
- Searches use your Search locations and radius, like Indeed and Glassdoor.
- **Remote not confirmed:** LinkedIn's signed-out remote filter also returns on-site jobs. When a job's own page hasn't been read, the email and the page say so instead of calling it remote.
- **Light checks (`LINKEDIN_LIGHT=true`, a trial):** one search for all your titles at once every 30 minutes, taking turns between places, plus up to two job pages. A block doubles the wait, up to 4 hours; a clean check halves it.

In the `runs` table, LinkedIn's count is new jobs only (known ones are dropped before parsing).

### Randstad Canada

randstad.ca's search pages carry their results as JSON, 30 per page. Its robots.txt allows the plain keyword search but not the radius, sort or date filters, so each run:

- searches **Canada-wide once per search title** (`/jobs/q-project-manager/`), paging by relevance up to 5 pages (`RANDSTAD_MAX_PAGES`), 3–8 s between requests;
- keeps jobs dated today or yesterday (postings have a date but no time) and undated ones; Accepted cities and Remote in do the location filtering;
- fetches the job page for the full description, only for new jobs that pass the filters. The search results give just its first few lines.

Any HTTP error (403, 429) ends Randstad for that run and is recorded in the `runs` table. The next run tries again. Most postings are Randstad's own, so the company shows as "Randstad Canada".

### Robert Half Canada

`roberthalf.com/ca/en/jobs/all/<title>` is a keyword search across Canada, newest first, 25 per page. The page carries the results as JSON with everything needed: full description, remote/hybrid/on-site, pay and posting date. So each run:

- searches **once per search title**, usually a single request, paging (`?pagenumber=2`, up to 4 pages) only until it reaches a job dated before yesterday (undated jobs are kept and don't stop the paging);
- fetches no job pages;
- reads the work model from Robert Half's own remote/hybrid/on-site field, and "Contract to Permanent" counts as both contract and full-time.

Like Randstad, it waits 3–8 s between requests, and an HTTP error ends Robert Half for that run only. Robert Half doesn't name its clients, so the company shows as "Robert Half (client not named)".

### Partial scores

A job with no description can't be keyword-scored or checked for dealbreakers, so its score is title-only and it's marked `score_partial`. Glassdoor never gives descriptions, and LinkedIn jobs over the budget wait for theirs. By default these aren't emailed until a description arrives. Turn on `SEND_PARTIAL_SCORES` (or the checkbox on the settings page) to email them straight away, tagged *partial score*, whatever the cutoff.

### Work model

Taken from the source's own field when there is one, then the title and location, then the description. In the description it looks for phrases such as "3 days a week in the office", "2–3 days on-site", "days in office", "Workplace type: Hybrid", "fully remote" and "fully on-site". Five days in the office counts as on-site. Plain "hybrid" next to words like *delivery*, *cloud* or *agile* is ignored.

### Pipeline

1. **Normalize** every posting into one shape (see `collector/normalize.py`).
2. **De-duplicate:** a job already stored with the same `(source, source_job_id)` or URL is skipped. Otherwise the collector builds a fingerprint from company + title + city, with suffixes like Inc and Ltd stripped. If an earlier row (from any source, reposts included) has the same fingerprint, the new row is saved with `duplicate_of` set and is never emailed. Randstad and Robert Half jobs are the exception: those agencies rarely name the client, so two of their jobs with the same title and city would look identical. They're matched by their own job ID only, which means an agency repost under a new ID is emailed again.
3. **Hard filters**, in order. The first failure is saved in `filter_reason`:
   1. excluded company
   2. exclude titles (whole word)
   3. target titles (whole word)
   4. work model and location:
      - Remote jobs pass unless their location names a country outside "Remote in".
      - Hybrid and on-site jobs must match one of your "Locations" (accepted cities).
      - Jobs with an unknown work model must match a location and are flagged in the email.
      - Work models you didn't list (e.g. on-site) fail.
   5. employment type (an unknown type passes)
   6. salary floor: hourly ×2080, daily ×260, weekly ×52 and monthly ×12. Only CAD (or no currency) is checked. Other currencies pass and are flagged in the email.
   7. dealbreaker phrases in the title or description.
4. **Pre-score** (0–100), for jobs that pass.
5. **Save** everything, filtered-out jobs included.
6. **Email** only new, passing, non-duplicate jobs scoring at least "Email cutoff". Jobs without a description wait for one, or are emailed as *partial score* if you turn that on. A LinkedIn job whose description arrives in a later sweep is filtered and scored again then.

### How the pre-score works

```
keywords = min(100, matched_must_have / KEYWORD_FULL_MARKS * 100)     # default 10 matches = 100
title    = 100 if title == a target title
           70  if a target title appears inside the title
           0   otherwise
total    = keywords * 0.70 + title * 0.30
```

Keywords match case-insensitively as whole words or phrases in the title and description, so `AI/ML` and `Monday.com` work. When "Must-have keywords" is blank, total = title score.

**Tuning:** open the page (double-click the launcher), go to **Settings → Match score**. Move the keyword/title slider, the full-marks count, the two title scores or *Lowest match score to email*, and the preview re-scores recent passing jobs and shows which would be emailed, before you save. Saving writes the scoring values to `.env` and the cutoff to your profile. Defaults live in `SCORE_DEFAULTS` in `collector/config.py`. Saved changes apply from the next check, which also re-scores unsent jobs from the last 3 days that were below the old cutoff; other saved scores don't change.

Note that Glassdoor returns no descriptions (JobSpy 1.4.1), so Glassdoor jobs score on title only and dealbreakers are checked against the title alone.

## Jobs found and settings page

The launcher (or `.venv/bin/python -m collector ui`) serves a page on `http://127.0.0.1:8765`. It listens only on your own computer and rejects requests from other sites. Close the launcher window (or press Ctrl+C) to stop it.

- **Setup**: opens by itself the first time, when there's no profile yet. Six screens: the data folder, the job you want (titles, *Near*, *Within (miles)*, remote / hybrid / on-site), companies to watch, email (with *Send test email*; *Skip email* warns that you then get no updates), automatic checks and how often (this installs the schedule on this computer, or removes it if you choose *Off*), and **Find jobs now**, which runs the first check and shows its progress and result. **Run setup again** on the Settings page reopens it with your current settings filled in.

- **Jobs found**: every saved job, filtered by date found or date posted (Today, Since yesterday, 7 days, 30 days, All, or a custom range). Click a rejection reason to list those jobs, and click *description* to read the text the keyword and dealbreaker checks saw. *Recent runs* lists per-source counts and errors.
![JobCollector settings page with a live preview of which jobs would be emailed](docs/settings.png)

- **Settings**: six tabs, saved together with one **Save settings** button (a dot marks tabs with unsaved changes):
  - *Search*: job titles to look for, titles to skip, search locations and radius.
  - *Companies*: the employers whose careers pages are checked, and when. Search or open a group and tick them, tick a whole group with *Select all*, or add one by link.
  - *Filters*: accepted cities, remote jobs allowed in, work model, employment type, salary floor, jobs and companies to skip.
  - *Match score*: keywords, weights, title scores and the lowest score to email.
  - *Email*: send from / send to, the Gmail address and app password, and *Send test email*. If email isn't set up, a note says Job Collector won't send updates.
  - *This computer*: the data folder, updates, and the schedule (automatic checks on or off, computer and hours).

  The app password is never sent back to the page: leave the field blank to keep the saved one. The preview beside the tabs re-runs the filters and scores on saved jobs with your unsaved values.

### Data folder

The profile, the database (`data/jobs.db`) and the run log (`logs/collector.log`) live together in one **data folder**, so you can back it up, keep it in iCloud Drive, Dropbox or OneDrive, or move to a new computer by copying one folder. `.env`, with your Gmail app password, stays in the app folder and is never copied.

On the *This computer* tab, **Choose folder…** opens your computer's own folder picker (paste a path instead if it can't open). Then:

- the folder already has Job Collector data → **Use the data already there** (nothing is overwritten);
- otherwise → **Copy my data there** or **Start fresh there**.

Nothing is ever deleted: the old folder stays as it was. Switching is refused while a check is running. Scheduled runs pick up the new folder on their next start. Before this version the database lived in `<app folder>/data`; the first run after upgrading copies it into the data folder and leaves the original.

The page uses plain names for the profile's settings:

| On the page | In `candidate-profile.md` |
|---|---|
| Job titles to look for | Target titles |
| Skip titles containing | Exclude titles |
| Remote jobs allowed in | Remote in |
| Skip jobs that mention | Dealbreaker keywords |
| Skip these companies | Excluded companies |
| Keywords that raise the match score | Must-have keywords |
| Lowest match score to email | Email cutoff |
| Companies (tab) | Target companies |
| Match score (tab) | the pre-score |

No profile yet? The setup screens (or saving *Settings*) create `candidate-profile.md` with just a `## Job Search Settings` section. If the profile has no such section, one is added at the end. Base resume is still edited in the file.

## Scheduling (macOS or Windows)

The setup screens install the schedule for you. It wakes every 15 minutes and checks [what is due](#timing), so changing the hours in *Settings → This computer* needs no reinstall. Choosing *Off* there removes it; while a check is running that has to wait, and the page says so. From a terminal, set `SCHEDULE_PLATFORM` in `.env`, then:

```bash
.venv/bin/python -m collector schedule install      # turns automatic checks on (macOS: launchd, runs once now too)
.venv/bin/python -m collector schedule status       # the setting, and what is installed
.venv/bin/python -m collector schedule uninstall    # turns them off, and they stay off
```

On Windows run the same with `.venv\Scripts\python`. That creates a Task Scheduler task called *JobCollector* that runs `windows\run-collector.pyw` every 15 minutes without opening a window. Installing again replaces the old schedule. If `SCHEDULE_PLATFORM` doesn't match the computer, the command refuses.

Watch the log, which is in your data folder: `tail -f "<data folder>/logs/collector.log"` (macOS) or `type "<data folder>\logs\collector.log"` (Windows). Errors from before logging starts go to `logs/collector.err.log` in the app folder.

A lock file (`data/collector.lock` in the data folder) stops two runs from overlapping on both systems; a run that finds it taken skips its turn. The OS releases the lock if a run crashes. When the Mac is asleep, launchd runs the missed job once it wakes. Task Scheduler skips runs missed while Windows was off unless you tick *Run task as soon as possible after a scheduled start is missed* in the task's settings.

**macOS privacy:** if the app folder or the data folder lives under `~/Documents` (the setup screens suggest `~/Documents/Job Collector`), which macOS protects, and `logs/collector.err.log` shows `Operation not permitted`, there are two fixes:
- Give `.venv/bin/python`'s target (for example `/Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13`) Full Disk Access in System Settings → Privacy & Security.
- Or move it out of `~/Documents` (the data folder can be switched on *This computer*).

## Checking the filters

The *Jobs found* page shows the same thing grouped by reason. From a terminal, in your data folder:

```bash
sqlite3 data/jobs.db "SELECT filter_reason, COUNT(*) FROM jobs WHERE filter_passed=0 GROUP BY 1 ORDER BY 2 DESC"
sqlite3 data/jobs.db "SELECT title, company, location, work_model, filter_reason FROM jobs WHERE filter_passed=0 ORDER BY id DESC LIMIT 30"
sqlite3 data/jobs.db "SELECT prescore_total, title, company, matched_keywords FROM jobs WHERE filter_passed=1 ORDER BY id DESC LIMIT 30"
```

### Test checklist (definition of done)

1. `collector settings` prints the settings from your profile correctly.
2. `collector run --dry-run` completes and logs job counts per source in `runs`. Any source errors are logged without stopping the run.
3. Running it again right away finds 0 new jobs.
4. A real run sends you one email with correct links, and a run with nothing new sends nothing.
5. `jobs` shows a clear `filter_reason` for every job that was filtered out (see the queries above).
6. The scheduled job (launchd or Task Scheduler) runs on schedule and writes to `logs/`.

## Project layout

```
collector/
  config.py        knobs: weights, delays, sites, results per query
  settings.py      Job Search Settings parser
  sources/         linkedin.py (own client, request budget), jobspy_src.py (Indeed, Glassdoor),
                   randstad.py, roberthalf.py; companies.py (companies to watch) with feeds.py
                   (Greenhouse/Lever/Ashby), workday.py, dayforce.py, phenom.py
  companies.json   the list of companies on the page
  normalize.py     one job shape, work-model detection, phrase matching
  dedupe.py        fingerprints
  filters.py       hard filters
  prescore.py      keyword pre-score
  db.py            SQLite schema, lock
  emailer.py       HTML + text email, Gmail SMTP
  pipeline.py      a run, end to end
  schedule.py      launchd / Task Scheduler install
  folder.py        the data folder: switching, copying, the native folder picker
  update.py        check for and install the latest GitHub release
  webui.py, web/   Jobs found, Settings and setup page; Find jobs now
  cli.py           run / settings / report / ui / schedule / update
Launch JobCollector Mac.command, Launch JobCollector Windows.bat
                   double-click launchers
launchd/           macOS plist template
windows/           run-collector.pyw for Task Scheduler (run-collector.cmd: schedules from 0.2 and older)
tests/             pytest suite with offline fixtures
```

## Roadmap

JobCollector is in **Phase 1**: collect, filter, keyword-score and email. Ideas for what comes next:

- [ ] AI scoring of each job against your resume (the profile's `Base resume` is already parsed)
- [ ] Salary filters in currencies other than CAD
- [ ] More company job board feeds (Workday, SmartRecruiters, Recruitee)
- [ ] Linux scheduling (cron / systemd timer)
- [ ] Notifications beyond email (Slack, Telegram, Discord)

Have an idea? [Open an issue](https://github.com/talhaimran/JobCollector/issues).

## Contributing

Bug reports, new job sources and filter improvements are welcome.

1. Fork the repo and create a branch: `git checkout -b my-change`
2. Install and run the tests: `.venv/bin/pytest -q` (they use saved fixtures and never touch the network)
3. Add a test for your change, keep the diff small, and open a pull request.

When adding a source, please respect the site's limits: no logins, a request budget and pauses between requests.

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 Talha Imran.

This project is for personal job searching. You are responsible for following the terms of service of each site it reads from.
