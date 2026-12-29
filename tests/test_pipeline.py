"""End-to-end run with fake sources and a temp DB (no network)."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from collector import config, db, emailer, normalize, pipeline
from collector.settings import Settings, TargetCompany
from collector.sources import feeds, jobspy_src, randstad, roberthalf

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def no_boards(monkeypatch):
    for mod in (randstad, roberthalf):
        monkeypatch.setattr(mod, "fetch", lambda conn, s: [])


@pytest.fixture
def s():
    return Settings(target_titles=["Project Manager"], exclude_titles=["Technical Project Manager"],
                    locations=["Kitchener ON"], remote_in=["Canada"], work_model=["Remote", "Hybrid"],
                    must_have=["Jira", "Agile"], email_cutoff=30,
                    target_companies=[TargetCompany("Acme", "greenhouse", "acme"),
                                      TargetCompany("Down", "lever", "down")])


def jobspy_row(i, **kw):
    r = {"site": "indeed", "id": f"li-{i}", "job_url": f"https://li/{i}", "title": "Project Manager",
         "company": "Acme Inc", "location": "Kitchener, ON, Canada", "is_remote": False,
         "description": "Hybrid role. Jira and Agile.", "date_posted": "2026-11-18"}
    r.update(kw)
    return r


ROWS = [jobspy_row(1),
        jobspy_row(2, title="Technical Project Manager"),
        jobspy_row(3, company="Other", description="Fully remote", location="Remote, US", is_remote=True)]


def fake_scrape(**kw):
    if kw["site_name"] == ["glassdoor"]:
        raise RuntimeError("403 blocked")
    return pd.DataFrame(ROWS if kw["site_name"] == ["indeed"] else [])


def fake_jobspy(s):
    return jobspy_src.fetch(s, scrape=fake_scrape, sleep=lambda _: None)


def no_linkedin(conn, s):
    return {"jobs": [], "refreshed": {}, "found": 0, "errors": [], "skipped": None}


def fake_feed(conn, s, c, now):
    if c.board == "down":
        raise ConnectionError("boom")
    raw = json.loads((FIX / "greenhouse.json").read_text())["jobs"]
    return [feeds.NORMALIZERS[c.system](j, c.name) for j in raw], {}  # same job as li-1 -> duplicate


def test_full_run_then_rerun(s, tmp_path):
    conn = db.connect(tmp_path / "jobs.db")
    sent, printed = [], []
    r = pipeline.run(False, s, conn, fake_jobspy, fake_feed, send=lambda *a: sent.append(a), fetch_linkedin=no_linkedin)

    # every query x site was tried; glassdoor failures and the lever feed didn't stop the run
    assert "glassdoor" in r["errors"] and "lever:down" in r["errors"]
    assert r["found_by_source"]["indeed"] == 6  # raw rows from 2 queries; dedupe happens after
    assert r["emailed"] == 2 and len(sent) == 1 and "https://li/1" in sent[0][2]  # li-1 + greenhouse 111

    rows = {x["source_job_id"]: x for x in conn.execute("SELECT * FROM jobs")}
    assert rows["li-2"]["filter_reason"] == "excluded title: Technical Project Manager"
    assert rows["li-3"]["filter_reason"] == "remote restricted to united states"
    assert rows["111"]["filter_passed"] == 1 and rows["111"]["duplicate_of"] is None
    assert rows["112"]["filter_reason"] == "title not in target titles"
    assert rows["li-1"]["emailed_at"] and json.loads(rows["li-1"]["matched_keywords"]) == ["Jira", "Agile"]

    run = conn.execute("SELECT * FROM runs").fetchone()
    assert json.loads(run["jobs_found"])["indeed"] == 6 and run["new_jobs"] == 5
    assert "salary floor" in json.loads(run["filters_off"])

    r2 = pipeline.run(True, s, conn, fake_jobspy, fake_feed, send=lambda *a: sent.append(a),
                      out=printed.append, fetch_linkedin=no_linkedin)
    assert r2["new"] == 0 and r2["emailed"] == 0 and len(sent) == 1 and printed == []


def test_cross_source_duplicate_not_emailed(s, tmp_path):
    conn = db.connect(tmp_path / "jobs.db")
    s.target_companies = [TargetCompany("Acme", "greenhouse", "acme")]
    gh = lambda conn, s, c, now: ([feeds.NORMALIZERS["greenhouse"](
        {"id": 9, "title": "Project Manager", "absolute_url": "https://gh/9",
         "location": {"name": "Kitchener, Ontario"}, "content": "Hybrid role. Jira"}, "ACME Ltd.")], {})
    printed = []
    pipeline.run(True, s, conn, fake_jobspy, gh, out=printed.append, fetch_linkedin=no_linkedin)
    dup = conn.execute("SELECT duplicate_of FROM jobs WHERE source_job_id='li-1'").fetchone()[0]
    first = conn.execute("SELECT id FROM jobs WHERE source='greenhouse'").fetchone()[0]  # companies are read first
    assert dup == first and "https://li/1" not in printed[0]


def test_agency_jobs_with_same_title_and_city_are_not_duplicates(s, tmp_path):
    conn = db.connect(tmp_path / "jobs.db")
    s.target_companies = []
    agency = lambda n: normalize._job(source="roberthalf", source_job_id=f"rh-{n}", url=f"https://rh/{n}",
                                      title="Project Manager", company="Robert Half (client not named)",
                                      location="Kitchener, ON, Canada", work_model="hybrid", description="Jira, Agile.")
    pipeline.run(False, s, conn, lambda s: ([], {}, {}), lambda *a: ([], {}), send=lambda *a: None, fetch_linkedin=no_linkedin,
                 boards={"roberthalf": lambda conn, s: [agency(1), agency(2)]})
    assert [r[0] for r in conn.execute("SELECT duplicate_of FROM jobs ORDER BY id")] == [None, None]


def test_lock_blocks_second_run(tmp_path):
    with db.run_lock(tmp_path / "l") as a:
        with db.run_lock(tmp_path / "l") as b:
            assert a is True and b is False


def test_feed_recent_filter():
    raw = json.loads((FIX / "greenhouse.json").read_text())["jobs"]
    assert [j["id"] for j in feeds.recent(raw, datetime(2026, 11, 17, 20, tzinfo=timezone.utc))] == [111]


def test_jobspy_query_shapes(s):
    s.locations, s.target_titles = ["Kitchener ON", "Waterloo ON"], ["PM", "Senior PM", "Scrum Master"]
    assert jobspy_src.search_titles(s.target_titles) == ["PM", "Scrum Master"]  # 'Senior PM' covered by 'PM'
    assert len(jobspy_src.build_queries(s)) == 2 * 2 + 2 * 1
    remote = {"title": "PM", "location": "Canada", "remote": True}
    assert "is_remote" not in jobspy_src.scrape_kwargs("indeed", remote)
    assert jobspy_src.scrape_kwargs("glassdoor", remote)["is_remote"] is True


def test_email_content():
    now = datetime(2026, 11, 18, 12, tzinfo=timezone.utc)
    j = {"title": "PM <x>", "url": "https://a", "company": "A", "location": "Kitchener", "work_model": "unknown",
         "source": "indeed", "posted_at": "2026-11-18T09:30:00+00:00", "prescore_total": 72.5,
         "prescore_keywords": 60, "prescore_title": 100, "matched_keywords": ["Jira"],
         "salary_max": 100000, "salary_currency": "USD", "salary_interval": "yearly"}
    subj, html, text = emailer.build([j], {"found": 9, "new": 3, "passed": 2}, ["salary floor"],
                                     {"glassdoor": ["glassdoor: blocked"]}, now)
    assert subj.startswith("[Jobs] 1 new matches – 2026-11-18")
    assert "2h ago" in text and "work model unknown" in text and "salary in USD" in text
    assert "PM &lt;x&gt;" in html and "href='https://a'" in html
    assert "Filters off: salary floor" in text and "glassdoor: blocked" in text
    assert "found 9 / new 3 / passed 2 / emailed 1" in text
    assert emailer.ago("2026-11-16", now) == "2d ago"


def test_jobspy_logged_errors_count_as_errors_with_backoff(s):
    import logging
    s.target_titles, s.locations = ["PM"], ["A ON", "B ON", "C ON", "D ON"]  # 5 queries
    s.remote_in = ["Canada"]

    def scrape(**kw):
        if kw["site_name"] == ["indeed"]:
            logging.getLogger("jobspy.indeed").error("response status code 429 (blocked: use a proxy)")
            return pd.DataFrame([jobspy_row(kw["location"].replace(" ", ""))])  # partial rows kept
        return pd.DataFrame([])

    sleeps = []
    jobs, found, errors = jobspy_src.fetch(s, scrape=scrape, sleep=sleeps.append)
    assert found["indeed"] == 3                         # 3 attempts, then skipped
    assert len(errors["indeed"]) == 4 and "429" in errors["indeed"][0]
    assert "skipped for rest of run" in errors["indeed"][-1]
    assert 30 in sleeps and 60 in sleeps                # backoff
    assert "glassdoor" not in errors
    assert logging.getLogger("jobspy").handlers == []   # capture handler removed


def test_partial_scores_held_or_sent(s, tmp_path, monkeypatch):
    """No description: title-only 'partial' score; emailed only with SEND_PARTIAL_SCORES, whatever the cutoff."""
    conn = db.connect(tmp_path / "jobs.db")
    s.target_companies, s.email_cutoff = [], 90
    li = lambda conn, s: {**no_linkedin(conn, s), "jobs": [{**jobspy_src.normalize.from_jobspy(jobspy_row(7, description=None)),
                                                          "source": "linkedin"}]}
    r = pipeline.run(False, s, conn, lambda s: ([], {}, {}), fake_feed, send=lambda *a: None, fetch_linkedin=li)
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["filter_passed"] == 1 and row["score_partial"] == 1 and r["emailed"] == 0

    monkeypatch.setattr(config, "SEND_PARTIAL_SCORES", True)
    sent = []
    li2 = lambda conn, s: {**no_linkedin(conn, s), "jobs": [{**jobspy_src.normalize.from_jobspy(jobspy_row(8, description=None,
                                                           company="Beta")), "source": "linkedin"}]}
    r = pipeline.run(False, s, conn, lambda s: ([], {}, {}), fake_feed, send=lambda *a: sent.append(a), fetch_linkedin=li2)
    assert r["emailed"] == 1 and "[30 partial]" in sent[0][2] and "partial score" in sent[0][2]


def test_description_from_later_sweep_rescored_and_emailed(s, tmp_path):
    conn = db.connect(tmp_path / "jobs.db")
    s.target_companies, s.email_cutoff = [], 30
    li = lambda conn, s: {**no_linkedin(conn, s), "jobs": [{**jobspy_src.normalize.from_jobspy(jobspy_row(7, description=None)),
                                                          "source": "linkedin"}]}
    pipeline.run(False, s, conn, lambda s: ([], {}, {}), fake_feed, send=lambda *a: None, fetch_linkedin=li)
    job_id = conn.execute("SELECT id FROM jobs").fetchone()[0]
    sent = []
    later = lambda conn, s: {**no_linkedin(conn, s), "refreshed": {job_id: {"description": "Jira, Agile. 3 days in office",
                                                                           "work_model": "hybrid"}}}
    r = pipeline.run(False, s, conn, lambda s: ([], {}, {}), fake_feed, send=lambda *a: sent.append(a), fetch_linkedin=later)
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["score_partial"] == 0 and row["prescore_keywords"] == 20 and row["emailed_at"]  # 2 of 10 for full marks
    assert r["emailed"] == 1 and "partial" not in sent[0][2]


def test_old_database_gets_new_columns(tmp_path):
    import sqlite3
    p = tmp_path / "old.db"
    old = sqlite3.connect(p)
    old.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, source TEXT NOT NULL, source_job_id TEXT, url TEXT, "
                "found_at TEXT, fingerprint TEXT, duplicate_of INTEGER)")
    old.commit(); old.close()
    cols = {r["name"] for r in db.connect(p).execute("PRAGMA table_info(jobs)")}
    assert {"score_partial", "description_tries"} <= cols


def test_run_without_email_records_no_error(s, tmp_path, monkeypatch):
    for k in ("EMAIL_FROM", "EMAIL_TO", "SMTP_USER", "SMTP_APP_PASSWORD"):
        monkeypatch.setattr(config, k, "")
    conn = db.connect(tmp_path / "jobs.db")
    r = pipeline.run(False, s, conn, fake_jobspy, lambda *a: ([], {}), send=emailer.send, fetch_linkedin=no_linkedin)
    assert "email" not in r["errors"] and r["emailed"] == 0 and r["to_email"] > 0
