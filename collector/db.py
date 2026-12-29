"""SQLite storage."""
import json
import sqlite3
import os
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL, source_job_id TEXT, url TEXT,
  title TEXT, company TEXT, location TEXT, work_model TEXT, employment_type TEXT,
  salary_min REAL, salary_max REAL, salary_currency TEXT, salary_interval TEXT,
  posted_at TEXT, found_at TEXT NOT NULL, description TEXT,
  fingerprint TEXT, duplicate_of INTEGER REFERENCES jobs(id),
  filter_passed INTEGER, filter_reason TEXT,
  prescore_total REAL, prescore_keywords REAL, prescore_title REAL, matched_keywords TEXT,
  score_partial INTEGER DEFAULT 0, description_tries INTEGER DEFAULT 0,
  emailed_at TEXT, send_pending INTEGER DEFAULT 0, status TEXT DEFAULT 'New', run_id INTEGER REFERENCES runs(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_source_id ON jobs(source, source_job_id);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_url ON jobs(url);
CREATE INDEX IF NOT EXISTS jobs_fingerprint ON jobs(fingerprint);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT,
  jobs_found TEXT, new_jobs INTEGER, passed_filters INTEGER, emailed INTEGER,
  errors TEXT, filters_off TEXT, quick INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS linkedin_queries (key TEXT PRIMARY KEY, last_success TEXT);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""
# columns added after the first release: (table, column, definition)
MIGRATIONS = [("jobs", "score_partial", "INTEGER DEFAULT 0"), ("jobs", "description_tries", "INTEGER DEFAULT 0"),
              ("jobs", "send_pending", "INTEGER DEFAULT 0"),  # 1 from being saved as a match until its email has gone out
              ("runs", "quick", "INTEGER DEFAULT 0")]  # quick: a scheduled check that skipped the job boards

JOB_COLS = ["source", "source_job_id", "url", "title", "company", "location", "work_model",
            "employment_type", "salary_min", "salary_max", "salary_currency", "salary_interval",
            "posted_at", "found_at", "description", "fingerprint", "duplicate_of", "filter_passed",
            "filter_reason", "prescore_total", "prescore_keywords", "prescore_title",
            "matched_keywords", "score_partial", "send_pending", "run_id"]


def connect(path) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for table, col, ddl in MIGRATIONS:
        if col not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    conn.commit()
    return conn


@contextmanager
def run_lock(path):
    """Yields True if we got the lock, False if another run holds it. The OS frees it on crash."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:  # BlockingIOError on macOS/Linux, PermissionError on Windows
            yield False
            return
        yield True


def start_run(conn, started_at, filters_off, quick=False) -> int:
    cur = conn.execute("INSERT INTO runs(started_at, filters_off, quick) VALUES (?, ?, ?)",
                       (started_at, json.dumps(filters_off), int(quick)))
    conn.commit()
    return cur.lastrowid


def finish_run(conn, run_id, **kw):
    for k in ("jobs_found", "errors"):
        kw[k] = json.dumps(kw[k])
    sets = ", ".join(f"{k} = ?" for k in kw)
    conn.execute(f"UPDATE runs SET {sets} WHERE id = ?", (*kw.values(), run_id))
    conn.commit()


def seen(conn, source, source_job_id, url) -> bool:
    return conn.execute("SELECT 1 FROM jobs WHERE (source = ? AND source_job_id = ?) OR url = ? LIMIT 1",
                        (source, source_job_id, url)).fetchone() is not None


def fingerprint_owner(conn, fp) -> int | None:
    row = conn.execute("SELECT id FROM jobs WHERE fingerprint = ? AND duplicate_of IS NULL ORDER BY id LIMIT 1",
                       (fp,)).fetchone()
    return row["id"] if row else None


def emailed_elsewhere(conn, fp, source, days) -> int | None:
    """Another site's copy that was emailed recently, or is waiting to be."""
    row = conn.execute("SELECT id FROM jobs WHERE fingerprint = ? AND source != ? AND duplicate_of IS NULL "
                       "AND (send_pending OR datetime(emailed_at) >= datetime('now', ?)) LIMIT 1", (fp, source, f"-{days} days")).fetchone()
    return row["id"] if row else None


def supersede(conn, fp, source, job_id):
    """Other sites' copies that were never emailed become duplicates of this job, so they can't be sent later."""
    conn.execute("UPDATE jobs SET duplicate_of = ? WHERE fingerprint = ? AND source != ? AND emailed_at IS NULL "
                 "AND NOT COALESCE(send_pending, 0) AND duplicate_of IS NULL AND id != ?", (job_id, fp, source, job_id))


def insert_job(conn, job: dict) -> int:
    vals = [json.dumps(job[c]) if c == "matched_keywords" and job.get(c) is not None else job.get(c)
            for c in JOB_COLS]
    cur = conn.execute(f"INSERT INTO jobs({', '.join(JOB_COLS)}) VALUES ({', '.join('?' * len(JOB_COLS))})", vals)
    return cur.lastrowid


def update_job(conn, job_id, fields: dict):
    fields = {k: json.dumps(v) if k == "matched_keywords" and v is not None and not isinstance(v, str) else v
              for k, v in fields.items()}
    conn.execute(f"UPDATE jobs SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", (*fields.values(), job_id))


def outbox(conn) -> list[dict]:
    """Matches whose email hasn't gone out, best first."""
    rows = [dict(r) for r in conn.execute("SELECT * FROM jobs WHERE send_pending ORDER BY prescore_total DESC, id")]
    return [{**r, "matched_keywords": json.loads(r["matched_keywords"] or "[]")} for r in rows]


def mark_emailed(conn, ids, ts):
    """ts None: not sent, and not to be tried again."""
    conn.executemany("UPDATE jobs SET emailed_at = COALESCE(?, emailed_at), send_pending = 0 WHERE id = ?", [(ts, i) for i in ids])
    conn.commit()


def last_runs(conn, n=10):
    return conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (n,)).fetchall()


def posted_found_pairs(conn):
    return conn.execute("SELECT source, posted_at, found_at FROM jobs WHERE posted_at IS NOT NULL "
                        "AND duplicate_of IS NULL").fetchall()


def kv_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def kv_set(conn, key, value):
    conn.execute("INSERT INTO kv(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, str(value)))
