"""Workday career sites (*.myworkdayjobs.com), signed out: the public search behind each company's own careers page.

Asked with no search text it lists the newest first (with one it sorts by relevance), so one page usually covers every title.
Some companies (RBC, TD) pin featured jobs above that. Once a day the top of the list is read to see where the pins end, and
the other checks read there as well as the first page.
Dates are rough ("Posted 3 Days Ago"), and a job open in several places is listed only as "2 Locations"."""
import re
from datetime import date, datetime, timedelta

from .. import filters, normalize
from . import newest_first

PER_PAGE = 20
TOP_PAGES = 8  # what the daily look reads; the longest block of pins seen was Cisco's, 129 jobs


def _api(c) -> str:
    host, site = c.board.split("/")
    return f"https://{host}.myworkdayjobs.com/wday/cxs/{host.split('.')[0]}/{site}"


def listing(client, c, offset=0) -> list[dict]:
    body = {"appliedFacets": {}, "limit": PER_PAGE, "offset": offset, "searchText": ""}
    return client.request("POST", f"{_api(c)}/jobs", json=body).json()["jobPostings"]


def posted_date(text: str | None, now: datetime) -> str | None:
    """'Posted Today', 'Posted Yesterday', 'Posted 30+ Days Ago' -> a date."""
    text = (text or "").lower()
    days = 0 if "today" in text else 1 if "yesterday" in text else int(m[1]) if (m := re.search(r"(\d+)\+? day", text)) else None
    return None if days is None else (now - timedelta(days=days)).date().isoformat()


def _place(text: str) -> str:
    """'CAN, Ontario, Waterloo, 500 King Street North' -> 'Waterloo, Ontario, CAN', like everyone else writes it."""
    parts = text.split(", ")
    return ", ".join([*parts[1:3][::-1], parts[0]]) if len(parts) > 1 and re.fullmatch("[A-Z]{3}", parts[0]) else text


def _model(label: str | None) -> str | None:
    """Companies word this themselves: 'Fully Remote', 'Hybrid Work', ..."""
    label = (label or "").lower()
    if re.search(r"\bnot?\b|\bnon", label):
        return None
    return next((m for m in ("hybrid", "remote", "on-site") if m in label.replace("onsite", "on-site")), None)


def detail(client, c, s, job) -> dict:
    path = job["url"].split(".myworkdayjobs.com/" + c.board.split("/")[1], 1)[1]
    info = client.request("GET", _api(c) + path).json()["jobPostingInfo"]
    main, country = info.get("location") or "", (info.get("country") or {}).get("descriptor")
    if country and not filters.detect_country(main):
        main = f"{main}, {country}".strip(", ")
    where = filters.best_location([_place(p) for p in (main, *(info.get("additionalLocations") or [])) if p], s)
    desc = normalize.html_to_text(info.get("jobDescription"))
    return {"location": where, "description": desc, "employment_type": normalize.norm_employment(info.get("timeType")),
            "work_model": normalize.detect_work_model(job["title"], where, desc, hint=_model(info.get("remoteType")))}


def _pins(dates: list) -> int:
    """How many jobs come before the newest-first list starts. It can start only at the top or where the dates jump to newer
    ones; of those places it is the one with the newest date, and the last if several share it."""
    days = [date.fromisoformat(d) if d else date.min for d in dates]
    starts = [i for i in range(len(days)) if i == 0 or (days[i] - days[i - 1]).days > 1 and days[i - 1] > date.min]
    return max(starts, key=lambda i: (days[i], i), default=0)


def fetch(conn, s, c, state, since, now, client) -> list[dict]:
    host, site = c.board.split("/")

    def brief(raw):
        path, title, where = raw["externalPath"], raw.get("title"), _place(raw.get("locationsText") or "")
        return normalize._job(source="workday", source_job_id=f"{host}:{path.rsplit('/', 1)[-1]}", title=title, company=c.name,
                              url=f"https://{host}.myworkdayjobs.com/{site}{path}", location=where,
                              work_model=normalize.detect_work_model(title, where), posted_at=posted_date(raw.get("postedOn"), now))

    top, today = [], now.date().isoformat()
    if state.get("top_read") != today:
        for n in range(TOP_PAGES):
            top += (page := listing(client, c, n * PER_PAGE))
            if len(page) < PER_PAGE:
                break
        state.update(top_read=today, pins=_pins([posted_date(raw.get("postedOn"), now) for raw in top]))
    start = len(top) or max(0, state.get("pins", 0) - PER_PAGE // 2)  # half a page early, in case a few pins have gone

    def page(n):
        if top and n == 0:
            return top
        found = listing(client, c, start + (n - bool(top)) * PER_PAGE)
        if start and not top and n == 0:  # and the very top, in case the pins are gone
            found = list({raw["externalPath"]: raw for raw in listing(client, c) + found}.values())
        return found

    return newest_first(conn, s, state, since, page, brief, lambda j: detail(client, c, s, j))
