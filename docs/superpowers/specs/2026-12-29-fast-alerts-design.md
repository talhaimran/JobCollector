# Fast alerts and companies to watch — design

Status: approved and built on 2026-12-29. LinkedIn's light checks are built but off until the two-day trial.
Details settled while building are in the plan, `docs/superpowers/plans/2026-12-29-fast-alerts.md`.

## Why

A job is only useful if the person can apply early. LinkedIn's alert emails arrive when a job already has hundreds of
applicants. Job Collector emails a match within a minute or two of finding it, but looks too rarely: every 2 hours, and every
4 for LinkedIn, which blocked 103 of 104 sweeps from 7 to 29 December 2026. Company career pages, often the first place a job
appears, are supported but nobody can set them up from the page, and none are set up.

## Goals

- An email about 15 minutes after a matching job appears on a watched company's career page.
- LinkedIn searched about hourly, signed out, if it tolerates that.
- Anyone can tick the companies they want from the settings page.

## Non-goals

- Signing in to LinkedIn (on hold), letting an AI run the app (later), phone notifications.
- Career systems other than Greenhouse, Lever, Ashby, Workday, Dayforce and Phenom.

## Anti-goals

- Hammering a site to be fast. Blocks make checks slower, never more frequent.
- Emailing a job as remote when that isn't confirmed.

## Approaches

1. **One 15-minute tick; each source has its own interval (picked).** One scheduled job, as now, that checks only what is due.
2. **A second scheduled job for fast sources.** Two jobs to install, remove and keep from colliding on the run lock.
3. **A program that is always running.** Fastest, but must be kept alive and restarted on two systems.

## Design

### Timing

- The scheduled job wakes every 15 minutes. Nothing due: it exits without a run record.
- Watched companies: every 15 minutes. LinkedIn: every 30. Everything else: the "How often" setting, as today (2 hours).
- "Run now" still checks everything, except that LinkedIn keeps its own wait.
- The computer must be on and awake. After sleep, the next tick checks everything that is due.
- People updating from an older version keep the old timing until the schedule is reinstalled; the page offers one button.

### Companies to watch (settings page, and a setup step that can be skipped)

    Companies to watch
    Checked every 15 minutes. Only jobs that match your settings are emailed.
    [ Search 52 companies                                        ]
    2 selected  Clear                                 Show all 52
    (Manulife x) (OpenText x)
    v Insurance and health                       1 of 11 selected
        [ ] Alan          [ ] Felix Health   [ ] Intact
        [x] Manulife      ...
    > Software                                   1 of 21 selected
    > Banking and payments                                      9
    Not listed?  [ Paste a link to its careers page      ] [Add]

- Two ways in: search by name, or browse. Groups open with a chevron, and "Show all" opens every group at once.
- Searching opens only the groups with a match. Ticks stay when the search changes, and selected companies show as removable
  tags at the top.
- The list ships in `collector/companies.json` (name, group, system, board) and grows with releases. Every entry is checked against
  the live feed before it goes in.
- Ticks are saved in the profile's existing `Target companies` line, so hand-edited entries keep working and show as ticked.
- Adding by link accepts Greenhouse, Lever, Ashby, Workday and Dayforce addresses, checks the feed works, and otherwise says that the company's
  system isn't supported yet.
- A company whose feed fails three times in a row shows "Couldn't be read" beside it. The others carry on.
- Nothing is ticked by default.

### Company feeds

Ask for the short job list first, and get descriptions only for new jobs whose title fits. Send the feed's version tag (ETag)
where supported, so an unchanged list costs almost nothing.

### Workday

Large insurers and other big employers use Workday, so it is part of this work. A new source, `collector/sources/workday.py`,
reads the same public job search that a company's own careers page uses, with no sign-in. It searches for the target titles,
newest first, and opens only new jobs that pass the filters. Workday gives rough dates ("Posted Today"), so a job counts as
new when it hasn't been seen before; the first check of a newly ticked company emails only jobs posted today or yesterday.
A profile entry looks like `Manulife | workday | manulife.wd3/MFCJH_Jobs`.

Some lists only say "12 Locations"; for those, open the job to see whether Canada is one of them before filtering.

Checked on 2026-12-29: Manulife, Sun Life, Intact and Harris Computer (`harriscomputer.wd3/1`) answer. Canada Life, Equitable, Definity, Co-operators, GreenShield and
TELUS Health didn't at the addresses tried; their real systems still need finding.

### Dayforce and Phenom

Two more systems, each added for one employer that matters here. Both show their jobs signed out, and neither site's
robots.txt forbids the pages used (checked 2026-12-29).

- **Dayforce** (`OTIP | dayforce | ogc/CANDIDATEPORTAL`): the job board's own public search, which gives full descriptions,
  all locations and an exact posting time.
- **Phenom** (`OpenText | phenom | careers.opentext.com/us/en`): the search results page carries its jobs as data, ten at a
  time, by relevance and not date. Search each target title, read up to three pages, and open only new jobs that fit.

Build these after Workday, so a problem with either doesn't hold up the rest.

### LinkedIn

- One search per check, newest first, combining the titles ("Project Manager" OR "Scrum Master"). With two places to search,
  each is covered about once an hour. More places take longer.
- Up to two job pages per check, only for new jobs that pass the other filters.
- After a block, the wait doubles: 30 minutes, 1 hour, 2, then 4. A clean check halves it.
- This is a two-day trial on one computer before release, compared with the December numbers. If it finds no more than
  today's 4-hour sweeps, the old timing stays.

### Unconfirmed remote jobs

83 of the 95 LinkedIn jobs that passed the filters in that period had no description, so "remote" rested only on LinkedIn's
unreliable filter. Such jobs are still sent quickly but say "Remote not confirmed", in the email and on the page.

### Tests

Which sources are due, reading Workday, Dayforce and Phenom lists, doubling and halving the LinkedIn wait, saving and loading ticks, adding by link, one failing company,
and the unconfirmed label. No test uses the network. Schedule changes are checked by hand on a Mac; the Windows command is
unit-tested and needs one check on a real Windows machine.

## Starting list (all read successfully on 2026-12-29)

Suggested, had a project, program or delivery manager job in Canada that day: Appspace, Bankjoy, Benevity, Cohere, Dropbox,
Faire, GitLab, Kepler, Konrad, Lightspeed, Magnet Forensics, Masabi, Okta, StackAdapt, Stripe.

Also readable, with jobs in Canada: 1Password, Achievers, Affirm, Auvik, Coinbase, D2L, Float, Geotab, Hootsuite, Instacart,
Jobber, League, Miovision, Neo Financial, PointClickCare, Samsara, Tailscale, Thinkific, Trulioo, Waabi, Wealthsimple.

Added after checking more employers, insurance and health first: PolicyMe, Zensurance, Alan, Felix Health, Maple, Absorb
Software, Capco, Jobgether (reposts other companies' jobs). With Workday: Manulife, Sun Life, Intact, Harris Computer.
With Dayforce: OTIP. With Phenom: OpenText. OLIVER is on Greenhouse, as `oliverusa`, its North American board.
NiCE is on Greenhouse, as `nice`.

Readable but with no Canadian jobs that day, so left out: KOHO, Mistplay, Super.com.
