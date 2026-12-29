"""Phenom career sites (e.g. careers.opentext.com), signed out. Each page carries its jobs as data (phApp.ddo), ten at a time."""
import json
import re

from .. import filters, normalize
from . import newest_first

PER_PAGE = 10


def page_data(html: str) -> dict:
    m = re.search(r"phApp\.ddo\s*=\s*", html)
    if not m:
        raise ValueError("no job data in the page (layout changed?)")
    return json.JSONDecoder().raw_decode(html, m.end())[0]


def listing(client, c, page=0) -> list[dict]:
    r = client.request("GET", f"https://{c.board}/search-results", params={"sortBy": "Most recent", "from": page * PER_PAGE})
    return page_data(r.text)["eagerLoadRefineSearch"]["data"]["jobs"]


def _model(title, where, desc=None) -> str:
    return normalize.detect_work_model(title, where, desc, is_remote=(where or "").startswith("Virtual"))


def detail(client, c, s, job) -> dict:
    page = page_data(client.request("GET", job["url"]).text)
    desc = normalize.html_to_text(page["jobDetail"]["data"]["job"].get("description"))
    return {"description": desc, "work_model": _model(job["title"], job["location"], desc)}


def fetch(conn, s, c, state, since, now, client) -> list[dict]:
    def brief(raw):
        title, where = raw.get("title"), filters.best_location(raw.get("multi_location") or [raw.get("location") or ""], s)
        posted = raw.get("postedDate")  # 2026-12-29T09:09:20.000+0000, always UTC
        return normalize._job(source="phenom", source_job_id=f"{c.board.split('/')[0]}:{raw['jobSeqNo']}", title=title,
                              url=f"https://{c.board}/job/{raw['jobSeqNo']}", company=c.name, location=where,
                              work_model=_model(title, where), employment_type=normalize.norm_employment(raw.get("type")),
                              posted_at=posted and f"{posted[:19]}+00:00")

    return newest_first(conn, s, state, since, lambda n: listing(client, c, n), brief, lambda j: detail(client, c, s, j))
