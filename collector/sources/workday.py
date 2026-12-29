"""Workday career sites (*.myworkdayjobs.com), signed out: the public search behind each company's own careers page.

Asked with no search text it lists the newest first (with one it sorts by relevance), so one page usually covers every title.
Dates are rough ("Posted 3 Days Ago"), and a job open in several places is listed only as "2 Locations"."""
import re
from datetime import datetime, timedelta

from .. import filters, normalize
from . import newest_first

PER_PAGE = 20


def _api(c) -> str:
    host, site = c.board.split("/")
    return f"https://{host}.myworkdayjobs.com/wday/cxs/{host.split('.')[0]}/{site}"


def listing(client, c, page=0) -> list[dict]:
    body = {"appliedFacets": {}, "limit": PER_PAGE, "offset": page * PER_PAGE, "searchText": ""}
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


def fetch(conn, s, c, state, since, now, client) -> list[dict]:
    host, site = c.board.split("/")

    def job(raw, location, **kw):
        path = raw["externalPath"]
        return normalize._job(source="workday", source_job_id=f"{host}:{path.rsplit('/', 1)[-1]}", title=raw.get("title"),
                              url=f"https://{host}.myworkdayjobs.com/{site}{path}", company=c.name, location=location,
                              posted_at=posted_date(raw.get("postedOn"), now), **kw)

    def full(raw, _):
        info = client.request("GET", _api(c) + raw["externalPath"]).json()["jobPostingInfo"]
        main, country = info.get("location") or "", (info.get("country") or {}).get("descriptor")
        if country and not filters.detect_country(main):
            main = f"{main}, {country}".strip(", ")
        where = filters.best_location([_place(p) for p in (main, *(info.get("additionalLocations") or [])) if p], s)
        desc = normalize.html_to_text(info.get("jobDescription"))
        return job(raw, where, description=desc, employment_type=normalize.norm_employment(info.get("timeType")),
                   work_model=normalize.detect_work_model(raw.get("title"), where, desc, hint=_model(info.get("remoteType"))))

    return newest_first(conn, s, state, since, lambda n: listing(client, c, n),
                        lambda raw: job(raw, _place(raw.get("locationsText") or ""), work_model=normalize.detect_work_model(
                            raw.get("title"), raw.get("locationsText"))), full)
