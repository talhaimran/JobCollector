"""LinkedIn's public (signed-out) job search, with a request budget.

One sweep at most every LINKEDIN_MIN_HOURS. Each sweep:
1. fetches job pages for jobs saved without a description last time (oldest first),
2. runs the searches whose last success is oldest. After each search page it fetches the job pages of that
   page's new jobs that pass the filters a description can't change, then moves on to the next page or search.
   Job pages stop when the budget left only covers page 1 of each search still to come.
Every request counts against LINKEDIN_REQUEST_BUDGET. The first 429 ends the sweep; the next one comes after
the usual LINKEDIN_MIN_HOURS (a blocked sweep costs only a request or two, so there's no back-off).

With LINKEDIN_LIGHT on, a check is instead one search (every title at once, places taking turns, newest first) and up to two
job pages, every 30 minutes. A block doubles that wait, up to 4 hours; a clean check halves it again.
"""
import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

from .. import config, db, filters, normalize
from .jobspy_src import search_titles

log = logging.getLogger(__name__)
BASE = "https://www.linkedin.com"
SEARCH = f"{BASE}/jobs-guest/jobs/api/seeMoreJobPostings/search"
PER_PAGE = 10
HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "accept-language": "en-US,en;q=0.9",
    "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/130.0.0.0 Safari/537.36",
}
CURRENCIES = {"$": "USD", "CA$": "CAD", "£": "GBP", "€": "EUR"}
INTERVALS = {"/hr": "hourly", "/mo": "monthly", "/yr": "yearly"}


class Blocked(Exception):
    pass


class OutOfBudget(Exception):
    pass


class Client:
    def __init__(self, budget, get=None, sleep=time.sleep):
        self.left, self.used = budget, 0
        self._get = get or requests.Session().get
        self._sleep = sleep

    def get(self, url, params=None):
        if self.left <= 0:
            raise OutOfBudget
        if self.used:
            self._sleep(random.uniform(*config.LINKEDIN_DELAY_SECONDS))
        self.left -= 1
        self.used += 1
        r = self._get(url, params=params, headers=HEADERS, timeout=config.HTTP_TIMEOUT)
        if r.status_code in (429, 999):  # 999 is LinkedIn's other "too many requests"
            raise Blocked(f"status {r.status_code}")
        r.raise_for_status()
        return r


# --- parsing ------------------------------------------------------------------
def parse_cards(html: str, remote: bool) -> list[dict]:
    jobs = []
    for card in BeautifulSoup(html, "html.parser").select(".base-search-card"):
        job_id = str(card.get("data-entity-urn", "")).rsplit(":", 1)[-1]
        title, company = card.select_one(".base-search-card__title"), card.select_one(".base-search-card__subtitle")
        if not job_id.isdigit() or title is None:
            continue
        loc, when = card.select_one(".job-search-card__location"), card.find("time")
        title, loc = title.get_text(strip=True), loc.get_text(strip=True) if loc else None
        jobs.append(normalize._job(
            source="linkedin", source_job_id=f"li-{job_id}", url=f"{BASE}/jobs/view/{job_id}",
            title=title, company=company.get_text(strip=True) if company else None, location=loc,
            # provisional until the job page arrives (see _detail): only so the job page gets fetched
            work_model=normalize.detect_work_model(title, loc, is_remote=remote),
            posted_at=when.get("datetime") if when else None))
    return jobs


def _criteria(soup, heading):
    for h in soup.select(".description__job-criteria-subheader"):
        if heading.lower() in h.get_text(strip=True).lower():
            span = h.find_next_sibling(class_="description__job-criteria-text")
            return span.get_text(strip=True) if span else None
    return None


def parse_salary(text: str | None) -> dict:
    """'CA$80,000.00/yr - CA$100,000.00/yr' -> min, max, currency, interval."""
    m = re.fullmatch(r"([^\d\s]+) ?([\d,]+(?:\.\d\d)?)(/\w+) ?- ?[^\d\s]+ ?([\d,]+(?:\.\d\d)?)/\w+", " ".join((text or "").split()))
    if not m:
        return {}
    cur, lo, interval, hi = m.groups()
    return {"salary_min": float(lo.replace(",", "")), "salary_max": float(hi.replace(",", "")),
            "salary_currency": CURRENCIES.get(cur, cur), "salary_interval": INTERVALS.get(interval)}


def parse_detail(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    body = soup.select_one(".show-more-less-html__markup")
    desc = normalize.html_to_text(body.decode_contents()) if body else None
    salary = soup.select_one(".compensation__salary")
    return {"description": desc, "employment_type": normalize.norm_employment(_criteria(soup, "Employment type")),
            **parse_salary(salary.get_text() if salary else None)}


# --- queries and state ----------------------------------------------------------
def build_queries(s) -> list[dict]:
    titles = search_titles(s.target_titles)
    if config.LINKEDIN_LIGHT:
        titles = [" OR ".join('"%s"' % t.replace('"', "") for t in titles)]
    qs = [{"title": t, "location": l, "remote": False, "distance": s.radius()} for t in titles for l in s.search_where()]
    qs += [{"title": t, "location": c, "remote": True} for t in titles for c in s.remote_in]
    for q in qs:
        q["key"] = f"{q['title']}|{q['location']}|{'remote' if q['remote'] else 'local'}"
    return qs


def _params(q, since_seconds, start):
    p = {"keywords": q["title"], "location": q["location"], "f_TPR": f"r{since_seconds}", "sortBy": "DD", "start": start}
    if q["remote"]:
        p["f_WT"] = "2"
    else:
        p["distance"] = q["distance"]
    return p


def due(conn, now) -> tuple[bool, datetime | None]:
    last = db.kv_get(conn, "linkedin_last_sweep")
    if not last:
        return True, None
    minutes = _light_wait(conn) if config.LINKEDIN_LIGHT else config.LINKEDIN_MIN_HOURS * 60
    return normalize.is_due(last, minutes, now), normalize.parse_dt(last) + timedelta(minutes=minutes)


def _light_wait(conn) -> int:
    return int(db.kv_get(conn, "linkedin_wait", config.LINKEDIN_LIGHT_WAIT[0]))


def pending_rows(conn) -> list:
    """Jobs saved without a description that are still worth a job-page fetch."""
    return conn.execute(
        "SELECT * FROM jobs WHERE source = 'linkedin' AND description IS NULL AND filter_passed = 1 "
        "AND duplicate_of IS NULL AND emailed_at IS NULL AND description_tries < ? ORDER BY id",
        (config.LINKEDIN_DESCRIPTION_TRIES,)).fetchall()


# --- the sweep -------------------------------------------------------------------
def sweep(conn, s, now=None, get=None, sleep=time.sleep) -> dict:
    """Returns {"jobs": new jobs, "refreshed": {job id: fields from its job page}, "found", "errors", "skipped"}."""
    now = now or datetime.now(timezone.utc)
    out = {"jobs": [], "refreshed": {}, "found": 0, "errors": [], "skipped": None}
    ok, nxt = due(conn, now)
    if not ok:
        out["skipped"] = f"next LinkedIn sweep after {nxt.astimezone():%H:%M}"
        log.info("linkedin: %s", out["skipped"])
        return out
    budget = config.LINKEDIN_LIGHT_BUDGET if config.LINKEDIN_LIGHT else config.LINKEDIN_REQUEST_BUDGET
    client = Client(budget, get, sleep)
    blocked = None
    try:
        if config.LINKEDIN_LIGHT:
            _light_search(conn, client, s, now, out)
        # 1. descriptions still missing from earlier sweeps
        for row in pending_rows(conn):
            out["refreshed"][row["id"]] = _detail(client, row["url"], row["title"], row["location"])
            conn.execute("UPDATE jobs SET description_tries = description_tries + 1 WHERE id = ?", (row["id"],))
        # 2. searches, least recently successful first
        queries = [] if config.LINKEDIN_LIGHT else _oldest_first(conn, s, now)
        for i, (q, seconds) in enumerate(queries):
            new, done = _search(conn, client, s, q, seconds, out, later_searches=len(queries) - i - 1)
            log.info("linkedin: %s @ %s%s -> %d new%s", q["title"], q["location"], " (remote)" if q["remote"] else "",
                     new, "" if done else " (more pages next sweep)")
            if not done:
                continue  # not a success: it goes first next sweep, from the same start time
            _succeeded(conn, q, now)
    except OutOfBudget:
        log.info("linkedin: request budget of %d used; the rest waits for the next sweep", budget)
    except Blocked as e:
        blocked = str(e)
    except requests.RequestException as e:
        out["errors"].append(f"linkedin: {type(e).__name__}: {str(e)[:200]}")
    hours = config.LINKEDIN_MIN_HOURS
    if config.LINKEDIN_LIGHT:
        shortest, longest = config.LINKEDIN_LIGHT_WAIT
        wait = _light_wait(conn)
        # other errors (offline, say) are no sign of a block, so they leave the wait as it is
        wait = min(wait * 2, longest) if blocked else wait if out["errors"] else max(wait // 2, shortest)
        db.kv_set(conn, "linkedin_wait", wait)
        hours = wait / 60
    if blocked:
        out["errors"].append(f"linkedin: blocked ({blocked}) after {client.used} requests; next sweep in {hours:g} h")
        log.warning(out["errors"][-1])
    db.kv_set(conn, "linkedin_last_sweep", now.isoformat())
    conn.commit()
    log.info("linkedin: %d requests used, %d new jobs, %d job pages refreshed",
             client.used, out["found"], sum(1 for v in out["refreshed"].values() if v))
    return out


def _oldest_first(conn, s, now) -> list[tuple[dict, int]]:
    """(query, seconds to look back), least recently successful first."""
    last = {r["key"]: r["last_success"] for r in conn.execute("SELECT * FROM linkedin_queries")}
    out = []
    for q in sorted(build_queries(s), key=lambda q: last.get(q["key"]) or ""):
        since = normalize.parse_dt(last[q["key"]]) if last.get(q["key"]) else now - timedelta(hours=config.HOURS_OLD)
        out.append((q, min(int((now - since).total_seconds()) + 3600, 30 * 86400)))  # one hour of overlap
    return out


def _succeeded(conn, q, now):
    conn.execute("INSERT INTO linkedin_queries(key, last_success) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET last_success = excluded.last_success", (q["key"], now.isoformat()))


def _light_search(conn, client, s, now, out):
    for q, seconds in _oldest_first(conn, s, now)[:1]:
        cards = parse_cards(client.get(SEARCH, _params(q, seconds, 0)).text, q["remote"])
        out["jobs"] = fresh = [j for j in cards if not db.seen(conn, j["source"], j["source_job_id"], j["url"])]
        out["found"] = len(fresh)
        _succeeded(conn, q, now)
        if len(fresh) == PER_PAGE:
            # shortcut: the 11th newest job onwards is missed; read page 2 at the next check if the trial shows this often
            log.warning("linkedin: %s (light) filled the page with new jobs; older ones may be missed", q["location"])
        for j in fresh:
            if filters.check(j, s)[0]:
                j.update(_detail(client, j["url"], j["title"], j["location"]))


def _search(conn, client, s, q, seconds, out, later_searches) -> int:
    """One query: pages newest first, until a page brings nothing new or runs short
    (not 'stop at the first known job': promoted posts aren't in date order).
    Each page's new jobs go into out["jobs"] at once, so a later block or budget end keeps them;
    their job pages are fetched before the next page. Returns (new jobs found, finished all its pages)."""
    known = {j["source_job_id"] for j in out["jobs"]}
    found = 0
    for page in range(config.LINKEDIN_MAX_PAGES):
        if page and client.left <= later_searches:
            return found, False  # the rest of the budget is for page 1 of the later searches
        r = client.get(SEARCH, _params(q, seconds, page * PER_PAGE))
        cards = parse_cards(r.text, q["remote"])
        fresh = [j for j in cards if j["source_job_id"] not in known
                 and not db.seen(conn, j["source"], j["source_job_id"], j["url"])]
        known.update(j["source_job_id"] for j in fresh)
        out["jobs"] += fresh
        out["found"] += len(fresh)
        found += len(fresh)
        for j in fresh:
            # keep one request for page 1 of every later search; skipped jobs get theirs next sweep
            if client.left > later_searches and filters.check(j, s)[0]:
                j.update(_detail(client, j["url"], j["title"], j["location"]))
        if not fresh or len(cards) < PER_PAGE:
            break
    return found, True


def _detail(client, url, title, location) -> dict:
    try:
        r = client.get(url)
    except requests.RequestException as e:
        log.warning("linkedin: job page %s: %s", url, e)
        return {}
    if not r.url.split("?")[0].rstrip("/").startswith(f"{BASE}/jobs/view"):
        log.warning("linkedin: job page %s redirected to %s", url, r.url)
        return {}
    d = parse_detail(r.text)
    if d.get("description"):
        # not the search's remote flag: LinkedIn's logged-out remote filter returns on-site jobs too
        d["work_model"] = normalize.detect_work_model(title, location, d["description"])
    return {k: v for k, v in d.items() if v is not None}
