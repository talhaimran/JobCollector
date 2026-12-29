"""Local audit + settings UI: `python -m collector ui`. Listens on 127.0.0.1 only."""
import errno
import json
import logging
import os
import re
import smtplib
import subprocess
import sys
import tempfile
import threading
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from dotenv import dotenv_values

from . import config, db, emailer, filters, folder, normalize, prescore, schedule, settings, update
from .sources import companies

log = logging.getLogger(__name__)
ENV_PATH = config.ROOT / ".env"
PAGE = Path(__file__).parent / "web" / "index.html"
_page_html = None


def _page() -> bytes:
    """The page as it was when the server started: after an update, the old server keeps serving the page that
    matches its own API until it is restarted."""
    global _page_html
    if _page_html is None:
        _page_html = PAGE.read_bytes()
    return _page_html
EMAIL_KEYS = ["EMAIL_FROM", "EMAIL_TO", "SMTP_USER"]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LIST_FIELDS = ["target_titles", "exclude_titles", "search_locations", "locations", "remote_in", "work_model", "employment_type",
               "must_have", "dealbreakers", "excluded_companies"]
CHOICES = {"work_model": ["Remote", "Hybrid", "On-site"], "employment_type": ["Full-time", "Contract", "Part-time"]}
SECTION = "## Job Search Settings\n"
JOB_FIELDS = ("id, source, title, company, location, work_model, employment_type, posted_at, found_at, "
              "filter_passed, filter_reason, prescore_total, prescore_keywords, prescore_title, score_partial, "
              "matched_keywords, duplicate_of, emailed_at, url, run_id, description IS NOT NULL AS description")


# --- file writers -----------------------------------------------------------
def _atomic_write(path: Path, text: str, mode: int | None = None):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def update_env(path: Path, updates: dict):
    """Set KEY=value lines in .env, keeping comments, order and every other key."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    left = dict(updates)
    for i, line in enumerate(lines):
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if m and m.group(1) in left:
            lines[i] = f"{m.group(1)}={left.pop(m.group(1))}"
    lines += [f"{k}={v}" for k, v in left.items()]
    _atomic_write(path, "\n".join(lines) + "\n", mode=0o600)


# --- config read / validate / save -----------------------------------------
def profile_text() -> str:
    """The profile, or a bare settings section when there's no profile (or it has no section yet)."""
    p = config.PROFILE_PATH
    text = p.read_text(encoding="utf-8") if p.exists() else ""
    try:
        settings.extract_section(text)
        return text
    except ValueError:
        return (text.rstrip("\n") + "\n\n" if text.strip() else "") + SECTION


def read_config() -> dict:
    env = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    s = settings.parse(profile_text())
    out = {k: env.get(k) or "" for k in EMAIL_KEYS}
    out["has_password"] = bool(env.get("SMTP_APP_PASSWORD"))
    out["SEND_WHEN_EMPTY"] = (env.get("SEND_WHEN_EMPTY") or "false").lower() == "true"
    out["SEND_PARTIAL_SCORES"] = (env.get("SEND_PARTIAL_SCORES") or "false").lower() == "true"
    out["SCHEDULE_PLATFORM"] = env.get("SCHEDULE_PLATFORM") or config.SCHEDULE_PLATFORM
    out["this_platform"] = schedule.this_platform()  # .env may have come from another computer
    out["SCHEDULE_HOURS"] = float(env.get("SCHEDULE_HOURS") or 2)
    out["AUTO_CHECKS"] = config.auto_checks(env.get("AUTO_CHECKS"))
    for k, d in config.SCORE_DEFAULTS.items():
        out[k] = float(env[k]) if env.get(k) else d
    out["email_cutoff"] = s.email_cutoff
    out["profile"] = {a: ", ".join(getattr(s, a)) for a in LIST_FIELDS}
    out["profile"]["target_companies"] = [asdict(c) for c in s.target_companies]
    out["profile"]["salary_floor"] = s.salary_floor
    out["profile"]["search_radius"] = s.search_radius
    out["default_radius"] = settings.DEFAULT_RADIUS_MILES
    out["job_folder"] = str(config.JOB_FOLDER)
    out["suggested_folder"] = str(Path.home() / "Documents" / "Job Collector")
    out["profile_path"] = str(config.PROFILE_PATH)
    out["profile_exists"] = config.PROFILE_PATH.exists()
    return out


def _num(body, key, lo, hi, integer=False):
    v = body.get(key)
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number")
    if not lo <= v <= hi or (integer and v != int(v)):
        raise ValueError(f"{key} must be {'a whole number ' if integer else ''}between {lo} and {hi}")
    return int(v) if integer else v


def validate(body: dict) -> tuple[dict, float | None]:
    """Returns (env updates, email cutoff or None). Raises ValueError with a readable message."""
    env = {"SCORE_WEIGHT_KEYWORDS": round(_num(body, "SCORE_WEIGHT_KEYWORDS", 0, 1), 4),
           "KEYWORD_FULL_MARKS": _num(body, "KEYWORD_FULL_MARKS", 1, 100, True),
           "TITLE_EXACT_SCORE": _num(body, "TITLE_EXACT_SCORE", 0, 100, True),
           "TITLE_CONTAINED_SCORE": _num(body, "TITLE_CONTAINED_SCORE", 0, 100, True),
           "SEND_WHEN_EMPTY": "true" if body.get("SEND_WHEN_EMPTY") else "false",
           "SEND_PARTIAL_SCORES": "true" if body.get("SEND_PARTIAL_SCORES") else "false"}
    if "SCHEDULE_PLATFORM" in body:
        if body["SCHEDULE_PLATFORM"] not in ("mac", "windows"):
            raise ValueError("SCHEDULE_PLATFORM must be mac or windows")
        env["SCHEDULE_PLATFORM"] = body["SCHEDULE_PLATFORM"]
    if "SCHEDULE_HOURS" in body:
        env["SCHEDULE_HOURS"] = _num(body, "SCHEDULE_HOURS", 1, 23, True)
    if "AUTO_CHECKS" in body:
        if body["AUTO_CHECKS"] not in config.AUTO_CHOICES:
            raise ValueError(f"AUTO_CHECKS must be one of {', '.join(config.AUTO_CHOICES)}")
        env["AUTO_CHECKS"] = body["AUTO_CHECKS"]
    for k in EMAIL_KEYS:
        v = str(body.get(k) or "").strip()
        if v and not EMAIL_RE.match(v):
            raise ValueError(f"{k} doesn't look like an email address")
        env[k] = v
    pw = re.sub(r"\s", "", str(body.get("SMTP_APP_PASSWORD") or ""))  # Google shows it in 4 groups
    if pw:
        env["SMTP_APP_PASSWORD"] = pw  # blank means keep the saved one
    cutoff = body.get("email_cutoff")
    cutoff = None if cutoff in (None, "") else _num(body, "email_cutoff", 0, 100)
    return env, cutoff


def _company_entry(c) -> str:
    """One company from the page as it is written in the profile."""
    values = [str(c.get(k) or "").strip() for k in ("name", "system", "board")] if isinstance(c, dict) else [""]
    if not values[0] or re.search(r"[;|]", values[0]) or len(values[0].splitlines()) > 1 or not settings.valid_board(*values[1:]):
        raise ValueError(f"This company can't be saved: {values[0] or 'no name'}")
    return " | ".join(values)


def validate_profile(body: dict) -> dict:
    """Profile settings from the page -> {attr: value text}. Empty if the page sent none."""
    prof = body.get("profile")
    if not isinstance(prof, dict):
        return {}
    out = {}
    for a in LIST_FIELDS:
        v = str(prof.get(a) or "")
        if len(v.splitlines()) > 1:
            raise ValueError(f"{a} must be one line")  # a newline would write a new profile line
        items = [x.strip() for x in v.split(",") if x.strip()]
        if a in CHOICES:
            allowed = {c.lower(): c for c in CHOICES[a]}
            bad = [x for x in items if x.lower() not in allowed]
            if bad:
                raise ValueError(f"{a}: {', '.join(bad)} isn't one of {', '.join(CHOICES[a])}")
            items = [allowed[x.lower()] for x in items]
        out[a] = ", ".join(items)
    if "target_companies" in prof:
        out["target_companies"] = "; ".join(_company_entry(c) for c in prof["target_companies"])
    rad = prof.get("search_radius")
    out["search_radius"] = "" if rad in (None, "") else f"{_num(prof, 'search_radius', 1, 100, True)}"
    sal = prof.get("salary_floor")
    out["salary_floor"] = "" if sal in (None, "") else f"{_num(prof, 'salary_floor', 0, 10_000_000):g}"
    return out


def apply_profile(text: str, prof: dict, cutoff) -> str:
    for a, v in prof.items():
        text = settings.set_value(text, a, v)
    return settings.set_value(text, "email_cutoff", "" if cutoff is None else f"{cutoff:g}")


OFF_MESSAGE = "Automatic checks are off. Nothing runs until you start a check yourself."


def apply_schedule(env: dict, upgrade=False) -> str | None:
    """Install this computer's scheduled job if it's missing, or remove it if automatic checks are off. The hours, and whether
    companies wait for the job boards, are read from .env at each check, so only a schedule from version 0.2 or older, which
    runs every N hours, needs replacing: when they change, or when a choice was just made on the page or in setup (upgrade).
    Returns a message for the page, or None when nothing changed."""
    platform, hours = env.get("SCHEDULE_PLATFORM"), env.get("SCHEDULE_HOURS")
    auto = config.auto_checks(env.get("AUTO_CHECKS"))
    off = auto == "off"
    if platform is None or hours is None:
        return None
    if platform != schedule.this_platform():
        return (f"Schedule saved for {platform} but not applied: this computer is {schedule.this_platform()}. "
                f"Run `python -m collector schedule {'uninstall' if off else 'install'}` on the {platform} computer.")
    have = schedule.installed_minutes()
    if off and have is None:
        return OFF_MESSAGE if upgrade else None
    if not off and (have == config.TICK_MINUTES or (have == hours * 60 and auto == "15min" and not upgrade)):
        return None  # reinstalling would start an unneeded run
    if _lock_held():  # replacing or removing the job would stop a check it started
        return ("Settings saved, but the schedule wasn't applied: a check is running, and it will finish. "
                "Save again in a few minutes.")
    try:
        if off:
            schedule.uninstall()
            return OFF_MESSAGE
        return schedule.install(platform)
    except (SystemExit, subprocess.CalledProcessError, OSError) as e:
        detail = getattr(e, "stderr", None) or e
        return f"Settings saved, but the schedule wasn't applied: {str(detail).strip()[:200]}"


def schedule_state() -> dict:
    """old: a schedule from before the 15-minute checks; the page offers to replace it."""
    have = schedule.installed_minutes()
    return {"minutes": have, "old": have is not None and have != config.TICK_MINUTES}


def upgrade_schedule() -> dict:
    if read_config()["AUTO_CHECKS"] == "off":
        raise ValueError("Automatic checks are off. Turn them on in Settings, under This computer.")
    if _lock_held():  # replacing the job would stop a check it started, and lose what that check found
        raise Busy("A check is running. Try again in a few minutes.")
    try:
        msg = schedule.install(schedule.this_platform())
    except (SystemExit, subprocess.CalledProcessError, OSError) as e:
        raise ValueError(f"The schedule wasn't changed: {str(getattr(e, 'stderr', None) or e).strip()[:200]}") from None
    return {**schedule_state(), "message": msg}


def save_config(body: dict) -> str | None:
    """Saves what the page sent on top of what's saved, so a setup step can send just its own fields.
    The schedule is (re)applied only when the page sends SCHEDULE_HOURS or AUTO_CHECKS."""
    cur = read_config()
    merged = {**cur, **body, "profile": {**cur["profile"], **(body.get("profile") or {})}}
    env, cutoff = validate(merged)
    prof = validate_profile(merged)
    unread = settings.parse(profile_text()).unread_companies  # hand-written entries the page can't show
    prof["target_companies"] = "; ".join(filter(None, [prof["target_companies"], *unread]))
    update_env(ENV_PATH, env)
    _atomic_write(config.PROFILE_PATH, apply_profile(profile_text(), prof, cutoff))
    if not body.keys() & {"SCHEDULE_HOURS", "AUTO_CHECKS"}:
        return None
    return apply_schedule(env, bool(body.get("SCHEDULE_UPGRADE")) or env["AUTO_CHECKS"] != cur["AUTO_CHECKS"])


# --- queries ------------------------------------------------------------------
def query_jobs(conn, start=None, end=None, field="found"):
    col = "date(found_at, 'localtime')" if field == "found" else "date(posted_at)"
    where, args = [], []
    if start:
        where.append(f"{col} >= ?"); args.append(start)
    if end:
        where.append(f"{col} <= ?"); args.append(end)
    sql = f"SELECT {JOB_FIELDS} FROM jobs {'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY found_at DESC, id DESC"
    rows = [dict(r) for r in conn.execute(sql, args)]
    for r in rows:
        r["remote_unconfirmed"] = normalize.remote_unconfirmed(r)
        del r["description"]  # only whether there is one; the text comes with /api/jobs/<id>
    return rows


def preview(conn, body: dict, start=None, end=None):
    """Re-filter and re-score non-duplicate jobs in the date range with the proposed (unsaved) values."""
    merged = {**read_config(), **body}
    env, cutoff = validate(merged)
    p = {k: env[k] for k in config.SCORE_DEFAULTS}
    s = settings.parse(apply_profile(profile_text(), validate_profile(merged), cutoff))
    ids = [j["id"] for j in query_jobs(conn, start, end) if j["duplicate_of"] is None]
    out = []
    for i in ids:
        row = dict(conn.execute("SELECT * FROM jobs WHERE id=?", (i,)).fetchone())
        if not filters.check(row, s)[0]:
            continue
        new = prescore.score(row, s, p)["prescore_total"]
        partial = not row["description"]
        emailed = env["SEND_PARTIAL_SCORES"] == "true" if partial else cutoff is None or new >= cutoff
        out.append({"id": i, "title": row["title"], "company": row["company"],
                    "old": row["prescore_total"] if row["filter_passed"] else None,
                    "new": new, "partial": partial, "emailed": emailed})
    out.sort(key=lambda r: r["new"], reverse=True)
    return {"cutoff": cutoff, "jobs": out}


def send_test_email():
    env = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    for k in EMAIL_KEYS + ["SMTP_APP_PASSWORD"]:
        setattr(config, k, env.get(k) or "")
    text = "This is a test from the job collector's settings page. If you can read it, email works."
    try:
        emailer.send("[Jobs] Test email", f"<p>{text}</p>", text)
    except smtplib.SMTPAuthenticationError:
        raise ValueError("Gmail didn't accept that password. Use an app password (16 letters from Google), "
                         "not your normal Gmail password.") from None
    except emailer.NotConfigured:
        raise ValueError("Fill in the email addresses and the app password first, then save.") from None


# --- run now ------------------------------------------------------------------
class Busy(Exception):
    pass


ON_WINDOWS = os.name == "nt"
RUN = {"proc": None, "offset": 0, "watching": False, "after_id": 0}  # the check this page started or joined; where its log lines begin
_LOG_LINE = re.compile(r"^\S+ \S+ \w+ [\w.]+: ")  # "2026-11-25 10:00:01,000 INFO collector.x: "


def _log_path():
    return config.LOGS_DIR / "collector.log"


def _lock_held() -> bool:
    # shortcut: probing takes the lock for an instant; a scheduled run starting in that instant skips one turn
    with db.run_lock(config.LOCK_PATH) as got:
        return not got


_STARTING = threading.Lock()  # the server is threaded: two clicks at once must start one check


def start_run() -> bool:
    """Starts a check, or follows the one already running (e.g. saving the schedule just started one).
    Returns True if this started it."""
    with _STARTING:
        return _start_run()


def _start_run() -> bool:
    if RUN["proc"] is not None and RUN["proc"].poll() is None:
        raise Busy("A check is already running.")
    RUN["offset"] = _log_path().stat().st_size if _log_path().exists() else 0
    RUN["watching"] = True
    last = db.last_runs(db.connect(config.DB_PATH), 1)
    RUN["after_id"] = last[0]["id"] if last else 0  # only a run newer than this is "the" result
    if _lock_held():
        if last and last[0]["quick"] and not last[0]["finished_at"]:
            RUN["watching"] = False
            raise Busy("A quick check is running. Try again in a few minutes.")
        RUN["proc"] = None
        if last and not last[0]["finished_at"]:  # the check we join already wrote its run row
            RUN["after_id"] -= 1
        return False
    # the child must see the settings saved since this page started (load_dotenv never overrides os.environ)
    env = {**os.environ, **{k: v for k, v in dotenv_values(ENV_PATH).items() if v is not None},
           "JOB_FOLDER": str(config.JOB_FOLDER)}
    _log_path().parent.mkdir(parents=True, exist_ok=True)
    with _log_path().open("a", encoding="utf-8") as err:  # a crash before logging starts still leaves a trace
        RUN["proc"] = subprocess.Popen(
            [sys.executable, "-m", "collector", "run"], cwd=config.ROOT, env=env,
            stdout=subprocess.DEVNULL, stderr=err,
            # closing the launcher window mustn't kill the check: on Windows no console at all (DETACHED_PROCESS
            # 0x8; a new group 0x200 alone still gets CTRL_CLOSE), elsewhere its own session
            **({"creationflags": 0x8 | 0x200} if ON_WINDOWS else {"start_new_session": True}))
    return True


def run_status(conn) -> dict:
    code = RUN["proc"].poll() if RUN["proc"] is not None else None
    if code not in (None, 0, 75):  # crashed (75: lost the lock to a check starting then, which we follow)
        RUN["after_id"] = None  # so no later run is passed off as its result
    if RUN["proc"] is not None and code != 75:
        running = code is None  # our own check: done when it exits, whoever takes the lock next
    else:
        running = RUN["watching"] and _lock_held()  # a check we joined
    lines = []
    if RUN["watching"] and _log_path().exists():
        with _log_path().open("rb") as f:
            f.seek(RUN["offset"])
            text = f.read().decode("utf-8", "replace")
        # one line per log entry, for people: skip multi-line blocks (the settings summary), their "...:" headers
        # and raw data dumps like "Run 1 done: {...}"
        lines = [m for m in (_LOG_LINE.sub("", l) for l in text.splitlines() if _LOG_LINE.match(l))
                 if not m.endswith(":") and "{'" not in m]
    # the first run after the click is ours (or the one we joined); a later scheduled one never is
    row = None if RUN["after_id"] is None else conn.execute(
        "SELECT * FROM runs WHERE id > ? AND NOT COALESCE(quick, 0) ORDER BY id LIMIT 1", (RUN["after_id"],)).fetchone()
    quick = row is None and RUN["after_id"] is not None and conn.execute(
        "SELECT 1 FROM runs WHERE id > ? AND quick", (RUN["after_id"],)).fetchone() is not None
    mine = row is not None and row["finished_at"]
    return {"running": running, "lines": lines[-8:], "run": dict(row) if mine and not running else None,
            "quick": quick}  # quick: a scheduled check got there first, so the full one didn't run


# --- HTTP ---------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "collector-ui"

    def log_message(self, fmt, *args):
        log.debug(fmt, *args)

    def _allowed(self, post=False) -> bool:
        # Host check blocks DNS rebinding; Origin + JSON content type block cross-site POSTs
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:
            return False
        if post:
            origin = self.headers.get("Origin")
            if origin and origin not in {f"http://{h}" for h in hosts}:
                return False
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return False
        return True

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._allowed():
            return self._send(403, {"error": "forbidden"})
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/":
                return self._send(200, _page(), "text/html; charset=utf-8")
            if u.path == "/api/update":
                return self._send(200, update.status())
            conn = db.connect(config.DB_PATH)
            if u.path == "/api/jobs":
                return self._send(200, query_jobs(conn, q.get("from"), q.get("to"), q.get("field", "found")))
            if m := re.fullmatch(r"/api/jobs/(\d+)", u.path):
                row = conn.execute("SELECT * FROM jobs WHERE id=?", (int(m.group(1)),)).fetchone()
                return self._send(200, dict(row)) if row else self._send(404, {"error": "no such job"})
            if u.path == "/api/runs":
                return self._send(200, [dict(r) for r in db.last_runs(conn, 1000)])
            if u.path == "/api/config":
                return self._send(200, read_config())
            if u.path == "/api/run":
                return self._send(200, run_status(conn))
            if u.path == "/api/schedule":
                return self._send(200, schedule_state())
            if u.path == "/api/companies":
                return self._send(200, {"companies": companies.load(), "failing": sorted(companies.failing(conn))})
            if u.path == "/api/folder":
                return self._send(200, folder.describe(q.get("path", "")))
            return self._send(404, {"error": "not found"})
        except Exception as e:
            log.exception("GET %s", self.path)
            return self._send(500, {"error": str(e)})

    def do_POST(self):
        if not self._allowed(post=True):
            return self._send(403, {"error": "forbidden"})
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            length = min(int(self.headers.get("Content-Length") or 0), 100_000)
            body = json.loads(self.rfile.read(length) or b"{}")
            if u.path == "/api/config":
                msg = save_config(body)
                return self._send(200, {**read_config(), "schedule_message": msg})
            if u.path == "/api/run":
                return self._send(200, {"started": start_run()})
            if u.path == "/api/schedule":
                return self._send(200, upgrade_schedule())
            if u.path == "/api/companies/add":
                return self._send(200, companies.add(str(body.get("link") or "")))
            if u.path == "/api/folder/choose":
                return self._send(200, {"path": folder.choose_native()})
            if u.path == "/api/folder":
                msg = folder.switch(str(body.get("path") or ""), str(body.get("mode") or ""))
                return self._send(200, {**read_config(), "message": msg})
            if u.path == "/api/preview":
                return self._send(200, preview(db.connect(config.DB_PATH), body, q.get("from"), q.get("to")))
            if u.path == "/api/update":
                return self._send(200, {"ok": True, "message": update.install()})
            if u.path == "/api/test-email":
                send_test_email()
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})
        except (Busy, update.Busy) as e:
            return self._send(409, {"error": str(e)})
        except update.UpdateError as e:
            return self._send(400, {"error": str(e)})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:
            log.exception("POST %s", self.path)
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})


def _is_job_collector(url: str) -> bool:
    """True if the server at url is ours: every reply carries our Server header."""
    import urllib.error
    import urllib.request
    try:
        resp = urllib.request.urlopen(url, timeout=3)
    except urllib.error.HTTPError as e:
        resp = e
    except OSError:
        return False
    return (resp.headers.get("Server") or "").startswith(Handler.server_version + " ")


class _Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second server bind a port that's in use, so a second launcher
    # would start a duplicate instead of finding the open one.
    allow_reuse_address = os.name != "nt"


def serve(port: int = 8765, open_browser: bool = True):
    url = f"http://127.0.0.1:{port}/"
    _page()
    try:
        httpd = _Server(("127.0.0.1", port), Handler)
    except OSError as e:
        if e.errno not in (errno.EADDRINUSE, 10048):  # 10048: Windows' "address in use"
            raise
        if not _is_job_collector(url):
            print(f"Port {port} is used by another program, so Job Collector can't open. "
                  "Close that program and try again.")
            raise SystemExit(1)
        print(f"Job Collector is already open at {url}")  # launcher double-clicked again
        import webbrowser
        webbrowser.open(url)
        return
    print(f"Collector UI on {url}  (Ctrl+C to stop)")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
