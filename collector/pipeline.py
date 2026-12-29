"""One collector run: fetch -> dedupe -> filter -> score -> save -> email."""
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from . import config, db, emailer, filters, prescore, settings as settings_mod
from .dedupe import fingerprint
from .normalize import is_due, now_iso
from .sources import companies, jobspy_src, linkedin, randstad, roberthalf

log = logging.getLogger(__name__)
# staffing agencies rarely name the client, so company + title + city can't tell two of their jobs apart
AGENCY_SOURCES = {"randstad", "roberthalf"}
COMPANY_SOURCES = set(companies.READERS)  # the employer's own list, with exact job IDs
REPOST_DAYS = 30  # a company job is the same one another site brought only if that was emailed this recently


def collect(conn, s, now, fetch_jobspy, fetch_company, fetch_linkedin, boards, watched=None,
            fetch_missing=lambda *a: {}):
    """boards: {name: fetch(conn, s) -> jobs} for the boards with their own scraper (Randstad, Robert Half), or None when
    the job boards aren't due. The last result is what to remember about each company once its jobs are saved. watched: the companies to read (default: all)."""
    jobs, found, errors, refreshed, states = [], {}, {}, {}, {}
    for c in s.target_companies if watched is None else watched:
        key = f"{c.system}:{c.board}"
        try:
            got, states[c] = fetch_company(conn, s, c, now)
            jobs += got
            found[key] = len(got)
            refreshed.update(fetch_missing(conn, s, c, now))
            log.info("%s -> %d recent", key, len(got))
        except Exception as e:
            log.warning("%s failed: %s", key, e)
            errors[key] = [f"{key}: {type(e).__name__}: {str(e)[:200]}"]
            states[c] = companies.after_failure(conn, c, now, e)
    if s.target_titles:
        try:
            res = fetch_linkedin(conn, s)
            jobs += res["jobs"]
            refreshed.update(res["refreshed"])
            if not res["skipped"]:
                found["linkedin"] = res["found"]
            if res["errors"]:
                errors["linkedin"] = res["errors"]
        except Exception as e:
            log.exception("LinkedIn failed")
            errors["linkedin"] = [f"{type(e).__name__}: {e}"]
    if s.target_titles and boards is not None:
        try:
            js, f, e = fetch_jobspy(s)
            jobs += js
            found.update(f)
            errors.update(e)
        except Exception as e:
            log.exception("JobSpy failed")
            errors["jobspy"] = [f"{type(e).__name__}: {e}"]
        for name, fetch in boards.items():
            try:
                got = fetch(conn, s)
                jobs += got
                found[name] = len(got)
            except Exception as e:
                log.warning("%s failed: %s", name, e)
                errors[name] = [f"{name}: {type(e).__name__}: {str(e)[:200]}"]
    return jobs, found, errors, refreshed, states


def emailable(row, s) -> bool:
    """Passed, not a duplicate, and either scored at/above the cutoff or (option) only partly scored."""
    if not row["filter_passed"] or row["duplicate_of"] is not None:
        return False
    if row["score_partial"]:
        return config.SEND_PARTIAL_SCORES  # no description: keywords and dealbreakers weren't checked
    return s.email_cutoff is None or row["prescore_total"] >= s.email_cutoff


def _scored(job, s) -> dict:
    ok, reason = filters.check(job, s)
    empty = {"prescore_total": None, "prescore_keywords": None, "prescore_title": None, "matched_keywords": None}
    return {**(prescore.score(job, s) if ok else empty), "filter_passed": int(ok), "filter_reason": reason,
            "score_partial": int(ok and not job.get("description"))}


def process(conn, s, jobs, run_id):
    """Save every unseen job. Returns (new_count, passed_count, rows_to_email)."""
    new = passed = 0
    to_email = []
    for j in jobs:
        if db.seen(conn, j["source"], j["source_job_id"], j["url"]):
            continue
        if j["source"] in AGENCY_SOURCES:
            fp = f"{j['source']}|{j['source_job_id']}"  # shortcut: an agency's repost under a new ID is emailed again
        else:
            fp = fingerprint(j["company"], j["title"], j["location"])
        if j["source"] in COMPANY_SOURCES:
            # a new ID is a new job; only a copy from elsewhere that is, or is about to be, emailed makes it a duplicate
            dup = db.emailed_elsewhere(conn, fp, j["source"], REPOST_DAYS)
        else:
            # duplicate if any earlier row (any source, incl. same-source reposts) has this fingerprint
            dup = db.fingerprint_owner(conn, fp)
        row = {**j, **_scored(j, s), "fingerprint": fp, "duplicate_of": dup, "run_id": run_id}
        row["send_pending"] = int(emailable(row, s))
        try:
            row["id"] = db.insert_job(conn, row)
        except sqlite3.IntegrityError:
            continue  # same job twice in one batch with a NULL id but same url etc.
        new += 1
        passed += row["filter_passed"]
        if row["send_pending"]:
            to_email.append(row)
            if j["source"] in COMPANY_SOURCES:
                db.supersede(conn, fp, j["source"], row["id"])
    conn.commit()
    to_email.sort(key=lambda r: r["prescore_total"], reverse=True)
    return new, passed, to_email


def _reconsider(conn, s, job_id, fields) -> dict | None:
    """Filter and score a saved job again, with any new fields. Returns it if it should now be emailed and wasn't already
    waiting to be; one that was waiting is dropped if it no longer fits."""
    row = {**dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()), **fields}
    row.update(_scored(row, s))
    fits = row["emailed_at"] is None and emailable(row, s)
    send = fits and not row["send_pending"]
    if send and row["source"] in COMPANY_SOURCES:
        row["fingerprint"] = fingerprint(row["company"], row["title"], row["location"])  # the job page may name the city
        row["duplicate_of"] = db.emailed_elsewhere(conn, row["fingerprint"], row["source"], REPOST_DAYS)
        send = row["duplicate_of"] is None
        if send:
            db.supersede(conn, row["fingerprint"], row["source"], job_id)
    row["send_pending"] = int(send or (fits and bool(row["send_pending"])))
    db.update_job(conn, job_id, {k: row[k] for k in (*fields, "filter_passed", "filter_reason", "score_partial", "prescore_total",
                                                       "prescore_keywords", "prescore_title", "matched_keywords", "fingerprint",
                                                       "duplicate_of", "send_pending")})
    return row if send else None


def refresh(conn, s, refreshed: dict) -> list[dict]:
    """Re-filter and re-score saved jobs whose description arrived later. Returns the ones to email now."""
    out = [_reconsider(conn, s, job_id, fields) for job_id, fields in refreshed.items() if fields]
    conn.commit()
    return [r for r in out if r]


def _matching(s) -> str:
    """The settings that decide what is a match, to notice when they change. The cutoff comes first: see recheck()."""
    return json.dumps([s.email_cutoff, prescore.params(), config.SEND_PARTIAL_SCORES, *(getattr(s, a) for a in (
        "must_have", "target_titles", "exclude_titles", "locations", "remote_in", "work_model", "employment_type",
        "salary_floor", "dealbreakers", "excluded_companies"))])


def recheck(conn, s, now, was: str | None) -> list[dict]:
    """The settings changed (`was`: the old ones; None on the first run after updating the app). Recently found jobs that the
    old ones rejected, or scored below the old cutoff, get another go. Matches still waiting for their email are judged again,
    however old. Jobs unsent for another reason stay that way."""
    since = (now - timedelta(hours=config.SECOND_CHANCE_HOURS)).isoformat()
    old_cutoff = json.loads(was)[0] if was else None  # no cutoff: comparing with NULL below matches nothing
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM jobs WHERE send_pending OR ((filter_passed = 0 OR (NOT score_partial AND prescore_total < ?)) "
        "AND duplicate_of IS NULL AND emailed_at IS NULL AND datetime(found_at) >= datetime(?)) ORDER BY id", (old_cutoff, since))]
    return [r for r in (_reconsider(conn, s, i, {}) for i in ids) if r]


def run(dry_run=False, s=None, conn=None, fetch_jobspy=jobspy_src.fetch, fetch_company=companies.check,
        send=emailer.send, out=print, fetch_linkedin=None, boards=None, only_due=False, now=None,
        fetch_missing=companies.missing_descriptions) -> dict | None:
    """only_due: the scheduled 15-minute check. Watched companies are always due (or, with AUTO_CHECKS=boards, only together
    with the job boards), the boards every SCHEDULE_HOURS, and LinkedIn keeps its own wait either way. Returns None, leaving
    no run record, when nothing is due."""
    if only_due and config.AUTO_CHECKS == "off":
        return None  # the job couldn't be removed when checks were turned off
    now = now or datetime.now(timezone.utc)
    fetch_linkedin = fetch_linkedin or linkedin.sweep
    boards = {"randstad": randstad.fetch, "roberthalf": roberthalf.fetch} if boards is None else boards
    s = s or settings_mod.load(config.PROFILE_PATH)
    conn = conn or db.connect(config.DB_PATH)
    together = config.AUTO_CHECKS == "boards"
    quick = only_due and not ((s.target_titles or together and s.target_companies)
                              and is_due(db.kv_get(conn, "boards_checked"), config.SCHEDULE_HOURS * 60, now))
    watched = [] if quick and together else [c for c in s.target_companies if not (only_due and companies.waiting(conn, c, now))]
    was = db.kv_get(conn, "matching")
    changed = was != _matching(s)
    if quick and not watched and not changed and not db.outbox(conn) and not (s.target_titles and linkedin.due(conn, now)[0]):
        return None
    if not quick:
        log.info("Job Search Settings:\n%s", settings_mod.describe(s))
        db.kv_set(conn, "boards_checked", now.isoformat())  # before reading them: a crash mustn't retry every 15 minutes
    filters_off = s.filters_off()
    run_id = db.start_run(conn, now_iso(), filters_off, quick)
    log.info("Run %d started%s%s", run_id, " (dry run)" if dry_run else "", " (quick check)" if quick else "")

    jobs, found, errors, refreshed, states = collect(conn, s, now, fetch_jobspy, fetch_company, fetch_linkedin,
                                                     None if quick else boards, watched, fetch_missing)
    new, passed, to_email = process(conn, s, jobs, run_id)
    for c, state in states.items():  # only now that the jobs are saved: a crash before this reads the same list again
        db.kv_set(conn, companies.key(c), json.dumps(state))
    conn.commit()
    to_email += refresh(conn, s, refreshed)
    if changed:
        to_email += recheck(conn, s, now, was)
    db.kv_set(conn, "matching", _matching(s))
    this_run = {r["id"] for r in to_email}
    # everything still waiting, so an email that failed is sent at the next check; a dry run shows only its own
    to_email = [r for r in db.outbox(conn) if not dry_run or r["id"] in this_run]
    stats = {"found": len(jobs), "new": new, "passed": passed}

    emailed = 0
    if to_email or (config.SEND_WHEN_EMPTY and not quick):
        subject, html_body, text_body = emailer.build(to_email, stats, filters_off, errors)
        if dry_run:
            out(text_body)
            db.mark_emailed(conn, this_run, None)
        else:
            try:
                send(subject, html_body, text_body)
                emailed = len(to_email)
                db.mark_emailed(conn, [r["id"] for r in to_email], now_iso())
            except emailer.NotConfigured:
                log.info("Email not set up: %d matches are on the Jobs found page", len(to_email))
                db.mark_emailed(conn, [r["id"] for r in to_email], None)  # setting it up later mustn't send a pile
            except Exception as e:
                log.error("Email failed, trying again at the next check: %s", e)
                errors["email"] = [f"{type(e).__name__}: {e}"]
    else:
        log.info("No new matches; no email sent")

    db.finish_run(conn, run_id, finished_at=now_iso(), jobs_found=found, new_jobs=new,
                  passed_filters=passed, emailed=emailed, errors=errors)
    summary = {"run_id": run_id, **stats, "to_email": len(to_email), "emailed": emailed,
               "found_by_source": found, "errors": errors}
    log.info("Run %d done: %s", run_id, {k: v for k, v in summary.items() if k != "errors"})
    if errors:
        log.warning("Source errors: %s", sum(len(v) for v in errors.values()))
    return summary
