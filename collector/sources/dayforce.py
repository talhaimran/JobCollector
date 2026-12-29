"""Dayforce career sites (jobs.dayforcehcm.com), signed out: the job board's own public search. It needs the anonymous token
that any visitor's browser gets, and gives full descriptions, every location and the exact posting time."""
from .. import filters, normalize
from . import newest_first

BASE = "https://jobs.dayforcehcm.com"


def listing(client, c, start=0) -> list[dict]:
    namespace, board = c.board.split("/")
    token = client.request("GET", f"{BASE}/api/auth/csrf").json()["csrfToken"]
    body = {"clientNamespace": namespace, "jobBoardCode": board, "cultureCode": "en-US", "distanceUnit": 0, "paginationStart": start}
    return client.request("POST", f"{BASE}/api/geo/{namespace}/jobposting/search", json=body,
                          headers={"X-CSRF-TOKEN": token}).json()["jobPostings"]


def fetch(conn, s, c, state, since, now, client) -> list[dict]:
    read = 0

    def page(_):
        nonlocal read
        raw = listing(client, c, read)
        read += len(raw)
        return raw

    def job(raw):
        title, desc = raw.get("jobTitle"), normalize.html_to_text(raw.get("jobDescription"))
        where = filters.best_location([p["formattedAddress"] for p in raw.get("postingLocations") or [] if p.get("formattedAddress")], s)
        return normalize._job(source="dayforce", source_job_id=f"{c.board}:{raw['jobPostingId']}", title=title, company=c.name,
                              url=f"{BASE}/en-US/{c.board}/jobs/{raw['jobPostingId']}", location=where, description=desc,
                              work_model=normalize.detect_work_model(title, where, desc, is_remote=raw.get("hasVirtualLocation")),
                              posted_at=raw.get("postingStartTimestampUTC"))

    return newest_first(conn, s, state, since, page, job, lambda raw, j: j)
