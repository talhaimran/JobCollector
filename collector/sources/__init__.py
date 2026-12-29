"""Shared HTTP helpers: a client for the companies' careers systems, a browser-like one for the boards."""
import random
import time

import requests

from .. import config, db, filters
from ..normalize import parse_dt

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


def unless_gone(fetch, fallback):
    """fetch(), or the fallback when that page no longer exists: one closed job mustn't stop the company's others."""
    try:
        return fetch()
    except requests.HTTPError as e:
        if e.response.status_code not in (404, 410):
            raise
        return fallback


def newest_first(conn, s, since, page, brief, full) -> list[dict]:
    """New jobs from a careers site that lists its newest first, one page at a time. It stops at the first page with nothing
    new. page(n) -> raw jobs; brief(raw) -> job; full(raw, job) -> job with its description, for titles that fit."""
    since, jobs = since.replace(hour=0, minute=0, second=0, microsecond=0), []  # some sites give only a date
    for n in range(config.COMPANY_MAX_PAGES):
        new = [(raw, j) for raw, j in ((raw, brief(raw)) for raw in page(n))
               if (not j["posted_at"] or parse_dt(j["posted_at"]) >= since)
               and not db.seen(conn, j["source"], j["source_job_id"], j["url"])]
        if not new:
            break
        jobs += [j if filters.title_reason(j, s) else unless_gone(lambda: full(raw, j), j) for raw, j in new]
    return jobs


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
