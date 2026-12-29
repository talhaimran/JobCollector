"""Shared HTTP helpers: a client for the companies' careers systems, a browser-like one for the boards."""
import logging
import random
import time

import requests

from .. import config, db, filters
from ..normalize import parse_dt

log = logging.getLogger(__name__)
HEADERS = {"User-Agent": "job-collector/1.0 (personal job search; low volume)"}


class JsonClient:
    """Requests to the companies' careers systems, with a short random pause before each. Errors raise: the company is
    tried again at the next check."""

    def __init__(self, session=None, sleep=time.sleep):
        self._session, self._sleep = session or requests.Session(), sleep

    def request(self, method, url, headers=None, **kw):
        self._sleep(random.uniform(*config.COMPANY_DELAY_SECONDS))
        r = self._session.request(method, url, headers={**HEADERS, **(headers or {})}, timeout=config.HTTP_TIMEOUT, **kw)
        r.raise_for_status()
        return r


OFFLINE = (requests.ConnectionError, requests.Timeout)
PAGE_ERRORS = (requests.RequestException, ValueError, KeyError, TypeError, AttributeError)


def http_status(e) -> int | None:
    return getattr(getattr(e, "response", None), "status_code", None)


def open_page(state, key, fetch, fallback) -> dict | None:
    """The job from its own page. One bad page mustn't stop the company's other jobs: None means leave the job for the next
    check, and after three tries, or when the page is gone, it is the fallback (see companies.missing_descriptions). Being offline or told to slow down raises."""
    unread = state.setdefault("unread", {})
    try:
        job = fetch()
    except OFFLINE:
        raise
    except PAGE_ERRORS as e:
        status = http_status(e)
        if status == 429:
            raise
        unread[key] = unread.get(key, 0) + 1
        if status not in (404, 410) and unread[key] < 3:
            log.warning("job page of %s: %s: %s", key, type(e).__name__, str(e)[:150])
            return None
        job = fallback
    unread.pop(key, None)
    return job


def newest_first(conn, s, state, since, page, brief, detail=None) -> list[dict]:
    """New jobs from a careers site that lists its newest first, one page at a time. It stops at the first page with nothing
    new. page(n) -> raw jobs; brief(raw) -> job; detail(job) -> its fields from its own page, for
    titles that fit."""
    since, jobs = since.replace(hour=0, minute=0, second=0, microsecond=0), {}  # some sites give only a date
    for n in range(config.COMPANY_MAX_PAGES):
        found = [(raw, brief(raw)) for raw in page(n)]
        new = [(raw, j) for raw, j in found if (not j["posted_at"] or parse_dt(j["posted_at"]) >= since)
               and j["source_job_id"] not in jobs and not db.seen(conn, j["source"], j["source_job_id"], j["url"])]
        for _, j in new:
            jobs[j["source_job_id"]] = j if not detail or filters.title_reason(j, s) else open_page(
                state, j["source_job_id"], lambda: {**j, **detail(j)}, j)
        dates = {j["posted_at"] for _, j in found}
        # a whole page from one day, with no times: a new job may still sit behind it
        same_day = len(dates) == 1 and len(day := dates.pop() or "") == 10 and parse_dt(day) >= since
        if not new and not same_day:
            break
    else:
        log.warning("stopped after %d pages of new jobs; older ones may be missed", config.COMPANY_MAX_PAGES)
    return [j for j in jobs.values() if j]


class PoliteClient:
    """Browser-like GETs with a random pause between requests. Any HTTP error (403/429 included) raises:
    the source stops for this run and the next run tries again."""
    BROWSER = {
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "accept-language": "en-US,en;q=0.9",
        "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/130.0.0.0 Safari/537.36",
    }

    def __init__(self, delay, get=None, sleep=time.sleep):
        self._delay, self._get, self._sleep, self.used = delay, get or requests.Session().get, sleep, 0

    def get(self, url):
        if self.used:
            self._sleep(random.uniform(*self._delay))
        self.used += 1
        r = self._get(url, headers=self.BROWSER, timeout=config.HTTP_TIMEOUT)
        r.raise_for_status()
        return r
