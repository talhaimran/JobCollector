"""Greenhouse, Lever and Ashby public job-board feeds. Each is one list of every open job; its ETag makes an unchanged list
almost free. Greenhouse's list has no descriptions, so those come one by one for new jobs whose title fits."""
from datetime import datetime
from urllib.parse import quote

from .. import db, filters, normalize
from . import open_page

URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
    "lever": "https://api.lever.co/v0/postings/{board}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{board}",
}
NORMALIZERS = {"greenhouse": normalize.from_greenhouse, "lever": normalize.from_lever,
               "ashby": normalize.from_ashby}


def recent(raw: list, since: datetime) -> list:
    """Keep postings created or updated since then; keep undated ones."""
    stamps = [normalize.feed_timestamp(j) for j in raw]
    return [j for j, ts in zip(raw, stamps) if ts is None or normalize.parse_dt(ts) >= since]


def listing(client, c, etag=None):
    """(every open job, the list's ETag), or (None, etag) when the list hasn't changed since that ETag."""
    r = client.request("GET", URLS[c.system].format(board=quote(c.board)), headers={"If-None-Match": etag} if etag else None)
    if r.status_code == 304:
        return None, etag
    data = r.json()
    return data if c.system == "lever" else data["jobs"], r.headers.get("ETag")


def detail(client, c, s, job) -> dict:
    """Greenhouse only: the others' lists have the descriptions."""
    url = f"{URLS['greenhouse'].format(board=quote(c.board))}/{job['source_job_id']}"
    desc = normalize.html_to_text(client.request("GET", url).json()["content"])
    return {"description": desc, "work_model": normalize.detect_work_model(job["title"], job["location"], desc)}


def fetch(conn, s, c, state, since, now, client) -> list[dict]:
    raw, etag = listing(client, c, state.get("etag"))
    jobs = []
    for j in recent(raw or [], since):
        job = NORMALIZERS[c.system](j, c.name)
        if c.system == "greenhouse" and not filters.title_reason(job, s) \
                and not db.seen(conn, job["source"], job["source_job_id"], job["url"]):
            job = open_page(state, job["source_job_id"], lambda: {**job, **detail(client, c, s, job)}, job)
        jobs.append(job)
    if None not in jobs:  # a job left for next time needs the full list again
        state["etag"] = etag
    return [j for j in jobs if j]
