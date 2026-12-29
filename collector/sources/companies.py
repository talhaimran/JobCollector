"""Companies to watch: which reader handles which careers system, and what is remembered between checks.

Every reader has listing(client, company), its newest jobs in the site's own form, and
fetch(conn, s, company, state, since, now, client) -> jobs. `state` is the company's own small dict, kept in the
kv table: etag, ok_at (last good check), fails (failures in a row),
retry_at (don't ask before then) and unread (job pages that failed, with the tries so far). A reader raises on any error."""
import json
import logging
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import requests

from .. import config, db, filters
from ..normalize import is_due, parse_dt
from ..settings import TargetCompany, valid_board
from . import OFFLINE, PAGE_ERRORS, JsonClient, http_status, dayforce, feeds, phenom, workday

READERS = {"greenhouse": feeds, "lever": feeds, "ashby": feeds, "workday": workday, "dayforce": dayforce, "phenom": phenom}
DETAILS = {"greenhouse": feeds.detail, "workday": workday.detail, "phenom": phenom.detail}  # the others' lists have it all
log = logging.getLogger(__name__)
LIST_PATH = Path(__file__).parent.parent / "companies.json"


def load() -> list[dict]:
    """The companies that ship with the app: name, group, system, board."""
    return json.loads(LIST_PATH.read_text(encoding="utf-8"))


def name(c) -> str:
    return f"{c.system}:{c.board}"


def key(c) -> str:
    return f"company:{name(c)}"


def _state(conn, c) -> dict:
    return json.loads(db.kv_get(conn, key(c)) or "{}")


def check(conn, s, c, now, client=None) -> tuple[list[dict], dict]:
    """(jobs, state to save once those jobs are saved)."""
    state = _state(conn, c)
    window = timedelta(hours=config.FEED_MAX_AGE_HOURS)
    if state.get("ok_at"):  # the computer may have slept; the cap is for a company ticked again after weeks
        window = min(max(window, now - parse_dt(state["ok_at"]) + timedelta(hours=1)), timedelta(hours=config.FEED_GAP_HOURS))
    jobs = READERS[c.system].fetch(conn, s, c, state, now - window, now, client or JsonClient())
    return jobs, {**state, "ok_at": now.isoformat(), "fails": 0, "retry_at": None}


def missing_descriptions(conn, s, c, now, client=None) -> dict:
    """{job id: fields from its page} for this company's saved jobs that fit by title but have no description: the page failed,
    or the title didn't fit back then. Asked after 0, 30, 90, 210... minutes, for as long as the job is recent."""
    out = {}
    if c.system not in DETAILS:
        return out
    since = (now - timedelta(hours=config.SECOND_CHANCE_HOURS)).isoformat()
    for row in conn.execute("SELECT * FROM jobs WHERE source = ? AND company = ? AND description IS NULL AND duplicate_of IS NULL "
                            "AND emailed_at IS NULL AND description_tries < 20 AND datetime(found_at) >= datetime(?) ORDER BY id",
                            (c.system, c.name, since)).fetchall():
        tries = row["description_tries"]
        if filters.title_reason(dict(row), s) or not is_due(row["found_at"], 30 * (2 ** tries - 1), now):
            continue
        client = client or JsonClient()
        try:
            out[row["id"]] = {k: v for k, v in DETAILS[c.system](client, c, s, dict(row)).items() if v is not None}
        except OFFLINE:
            raise
        except PAGE_ERRORS as e:
            if http_status(e) == 429:
                raise
            log.warning("job page %s: %s: %s", row["url"], type(e).__name__, str(e)[:150])
            tries = 99 if http_status(e) in (404, 410) else tries
        db.update_job(conn, row["id"], {"description_tries": tries + 1})
    return out


def after_failure(conn, c, now, error) -> dict:
    """A site that says no is asked half as often each time: after 30 minutes, 1 hour, 2, then every 4."""
    state = _state(conn, c)
    fails = state.get("fails", 0) + 1
    blocked = http_status(error) in (403, 429)
    retry_at = (now + timedelta(minutes=min(15 * 2 ** min(fails, 4), 240))).isoformat() if blocked else None
    return {**state, "fails": fails, "retry_at": retry_at}


def waiting(conn, c, now) -> bool:
    at = _state(conn, c).get("retry_at")
    return bool(at) and now < parse_dt(at) <= now + timedelta(hours=4)  # later than that: the clock moved back


def failing(conn) -> set[str]:
    """Companies that couldn't be read three times in a row, as "system:board"."""
    rows = conn.execute("SELECT key, value FROM kv WHERE key LIKE 'company:%'")
    return {r["key"].split(":", 1)[1] for r in rows if json.loads(r["value"]).get("fails", 0) >= 3}


# --- adding one by link ---------------------------------------------------------
def from_link(link: str) -> tuple[str, str]:
    """(system, board) from a careers page address. Raises ValueError with a message for the page."""
    link = link.strip()
    try:
        u = urlsplit(link if "://" in link else f"https://{link}")
        host = (u.hostname or "").lower()
    except ValueError:
        raise ValueError("That doesn't look like a link.") from None
    path = [unquote(p) for p in u.path.split("/") if p]
    if path and re.fullmatch(r"[a-z]{2}(-[A-Za-z]{2,4})?", path[0]) and ("workday" in host or "dayforce" in host):
        path = path[1:]  # the page's language, e.g. en-US
    system = board = ""
    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        system, board = "greenhouse", (parse_qs(u.query).get("for") or [""])[0] if path[:1] == ["embed"] else "".join(path[:1])
    elif host == "jobs.lever.co":
        system, board = "lever", "".join(path[:1])
    elif host == "jobs.ashbyhq.com":
        system, board = "ashby", "".join(path[:1])
    elif host.endswith(".myworkdayjobs.com"):
        system, board = "workday", f"{host.removesuffix('.myworkdayjobs.com')}/{''.join(path[:1])}"
    elif host == "jobs.dayforcehcm.com":
        system, board = "dayforce", "/".join(path[:2])
    else:
        raise ValueError("That company's careers system isn't supported yet. Links from Greenhouse, Lever, Ashby, Workday and "
                         "Dayforce work: open one of the company's jobs and copy its address.")
    if not valid_board(system, board):
        raise ValueError("That link doesn't name a company. Open one of its jobs and copy that address.")
    return system, board


def add(link: str, client=None) -> dict:
    """The company behind a careers link, once its list has been read. Raises ValueError with a message for the page."""
    system, board = from_link(link)
    known = next((i for i in load() if i["system"] == system and i["board"].lower() == board.lower()), None)
    if known:
        return {k: known[k] for k in ("name", "system", "board")}
    client, c = client or JsonClient(), TargetCompany("", system, board)
    try:
        READERS[system].listing(client, c)
        title = client.request("GET", feeds.URLS[system].format(board=board).removesuffix("/jobs")).json().get("name") \
            if system == "greenhouse" else None
    except (requests.RequestException, ValueError, KeyError, TypeError):
        raise ValueError("That company's job list couldn't be read. Check the link, or try again later.") from None
    title = title or re.sub(r"[-_]+", " ", re.split(r"[./]", board)[0]).title()
    return {"name": " ".join(re.sub(r"[;|]", " ", title).split()), "system": system, "board": board}
