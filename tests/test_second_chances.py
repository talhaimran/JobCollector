"""Jobs that need another go: failed emails, failed job pages, and filters changed after a job was saved (no network)."""
from datetime import datetime, timedelta, timezone

import pytest

from collector import config, db, emailer, pipeline
from collector.settings import Settings, TargetCompany
from collector.sources import companies
from tests.test_careers import PH, PH_URL, WD, WD_API, ph_item, ph_page, ph_site, wd_item, wd_site
from tests.test_companies import ACME, LIST, Resp, Site, client, feed
from tests.test_review_fixes import job

NOW = datetime.now(timezone.utc).replace(microsecond=0)  # saved jobs carry the real time they were found
MIN = timedelta(minutes=1)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "jobs.db")
    db.kv_set(c, "linkedin_last_sweep", NOW.isoformat())
    return c


@pytest.fixture
def s():
    return Settings(target_titles=["Project Manager"], locations=["Waterloo ON"], remote_in=["Canada"], target_companies=[ACME])


def gh_job(i, title="Project Manager"):
    return {"id": i, "title": title, "absolute_url": f"https://gh/{i}", "updated_at": NOW.isoformat(), "location": {"name": "Remote, Canada"}}


class Mail(list):
    down = None

    def __call__(self, subject, html, text):
        if self.down:
            raise self.down
        self.append(text)


@pytest.fixture
def mail():
    return Mail()


def tick(conn, s, site, mail, at=0, **kw):
    fetch = lambda f: lambda conn, s, c, now: f(conn, s, c, now, client(site))
    return pipeline.run(**{**dict(s=s, conn=conn, now=NOW + at * MIN, only_due=True, boards={}, fetch_jobspy=lambda s: ([], {}, {}),
                        fetch_linkedin=lambda conn, s: {"jobs": [], "refreshed": {}, "found": 0, "errors": [], "skipped": "x"},
                        fetch_company=fetch(companies.check), fetch_missing=fetch(companies.missing_descriptions), send=mail), **kw})


def acme(*jobs, page=Resp({"content": "Jira"})):
    return Site({LIST: feed(*jobs), **{f"{LIST}/{j['id']}": page for j in jobs}})


# --- email -------------------------------------------------------------------------
def test_failed_email_is_sent_at_the_next_check_and_only_once(conn, s, mail):
    site = acme(gh_job(1))
    mail.down = OSError("smtp down")
    assert "email" in tick(conn, s, site, mail)["errors"]
    mail.down = None
    s.target_companies = []  # nothing else is due: the waiting email is reason enough to run
    assert tick(conn, s, site, mail, 15)["emailed"] == 1 and "https://gh/1" in mail[0]
    assert tick(conn, s, site, mail, 30) is None and len(mail) == 1


def test_crash_between_saving_and_sending_does_not_lose_the_job(conn, s, mail, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(emailer, "build", lambda *a: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            tick(conn, s, acme(gh_job(1)), mail)
    assert tick(conn, s, acme(gh_job(1)), mail, 15)["emailed"] == 1


def test_a_copy_is_not_sent_while_the_first_waits_for_its_email(conn, s, mail):
    mail.down = OSError("smtp down")
    tick(conn, s, acme(gh_job(1)), mail)
    mail.down = None
    s.target_titles.append("Scrum Master")
    copy = job("linkedin", "li-1", company="Acme")
    r = tick(conn, s, acme(gh_job(1)), mail, 15, fetch_linkedin=lambda conn, s: {
        "jobs": [copy], "refreshed": {}, "found": 1, "errors": [], "skipped": None})
    assert r["emailed"] == 1 and "https://gh/1" in mail[0] and "https://linkedin" not in mail[0]


def test_setting_up_email_later_does_not_send_a_pile_of_old_jobs(conn, s, mail):
    mail.down = emailer.NotConfigured("no password")
    tick(conn, s, acme(gh_job(1)), mail)
    mail.down = None
    assert tick(conn, s, acme(gh_job(1)), mail, 15)["emailed"] == 0


def test_dry_run_shows_only_its_own_jobs_and_sends_nothing_later(conn, s, mail):
    out = []
    tick(conn, s, acme(gh_job(1)), mail, dry_run=True, out=out.append)
    assert "https://gh/1" in out[0]
    assert tick(conn, s, acme(gh_job(1)), mail, 15)["emailed"] == 0 and mail == []


@pytest.mark.parametrize("change, sent", [
    (dict(email_cutoff=101), 0), (dict(excluded_companies=["Acme"]), 0), (dict(must_have=["Jira"]), 1)])
def test_a_waiting_email_follows_settings_changed_since(conn, s, mail, change, sent):
    mail.down = OSError("smtp down")
    tick(conn, s, acme(gh_job(1)), mail)
    conn.execute("UPDATE jobs SET found_at = ?", ((NOW - timedelta(days=5)).isoformat(),))  # however long it has waited
    mail.down = None
    for k, v in change.items():
        setattr(s, k, v)
    assert tick(conn, s, acme(gh_job(1)), mail, 15)["emailed"] == sent and len(mail) == sent
    assert db.outbox(conn) == []


# --- job pages ---------------------------------------------------------------------
@pytest.mark.parametrize("c, site, url, good", [
    (ACME, acme(gh_job(1)), f"{LIST}/1", Resp({"content": "Jira"})),
    (WD, wd_site([wd_item(1, where="2 Locations")]), f"{WD_API}/job/x/PM_JR1",
     Resp({"jobPostingInfo": {"location": "Waterloo, Ontario", "jobDescription": "Jira"}})),
    (PH, ph_site(ph_item("S1", posted=NOW.strftime("%Y-%m-%dT%H:%M:%S.000+0000"))), f"{PH_URL}/job/S1",
     ph_page(jobDetail={"data": {"job": {"description": "Jira"}}})),
], ids=["greenhouse", "workday", "phenom"])
def test_a_job_page_that_recovers_hours_later_is_scored_and_emailed(conn, s, mail, c, site, url, good):
    s.target_companies = [c]
    site.pages[url] = Resp(status=500)
    for at in range(0, 240, 15):
        assert tick(conn, s, site, mail, at)["emailed"] == 0
    asked = sum(call[1] == url for call in site.calls)
    assert 4 <= asked <= 8  # less and less often, not at all 16 checks
    site.pages[url] = good
    assert sum(tick(conn, s, site, mail, at)["emailed"] for at in range(240, 600, 15)) == 1
    row = conn.execute("SELECT * FROM jobs").fetchone()
    assert row["description"] == "Jira" and not row["score_partial"] and "partial" not in mail[0]


@pytest.mark.parametrize("page, asked", [(Resp(status=404), 2), (Resp(status=500), 12)])
def test_job_pages_are_not_asked_for_ever(conn, s, mail, page, asked):
    site = acme(gh_job(1), page=page)
    for at in range(0, 60 * 24 * 8, 60):
        tick(conn, s, site, mail, at)
    assert sum(call[1] == f"{LIST}/1" for call in site.calls) <= asked


# --- filters changed ------------------------------------------------------------------
def test_new_titles_find_jobs_saved_under_the_old_ones(conn, s, mail):
    s.target_titles = ["Scrum Master"]
    site = acme(gh_job(1), gh_job(2, "Chef"))
    assert tick(conn, s, site, mail)["emailed"] == 0
    s.target_titles = ["Scrum Master", "Project Manager"]
    assert tick(conn, s, site, mail, 15)["emailed"] == 1  # though the company's list hasn't changed
    assert "https://gh/1" in mail[0] and "gh/2" not in mail[0] and "partial" not in mail[0]
    assert tick(conn, s, site, mail, 30)["emailed"] == 0


def test_changed_filters_apply_to_every_site_but_only_to_recent_jobs(conn, s, mail):
    s.target_companies, s.locations = [], ["Kitchener ON"]
    here = dict(location="Waterloo, Ontario", work_model="hybrid")
    old = (NOW - timedelta(days=4)).isoformat()
    pipeline.process(conn, s, [job("indeed", "1", company="A", **here), job("indeed", "2", company="B", found_at=old, **here)], None)
    assert tick(conn, s, Site({}), mail)["emailed"] == 0
    assert tick(conn, s, Site({}), mail, 15) is None  # nothing changed, nothing due
    s.locations = ["Waterloo ON"]
    assert tick(conn, s, Site({}), mail, 30)["emailed"] == 1 and "https://indeed/1" in mail[0]


def test_first_check_after_updating_looks_back_once_at_recent_jobs(conn, s, mail):
    s.target_companies = []
    old = (NOW - timedelta(days=4)).isoformat()
    pipeline.process(conn, Settings(target_titles=["Chef"]), [job("indeed", "1", company="A"), job("indeed", "2", company="B", found_at=old)], None)
    assert tick(conn, s, Site({}), mail)["emailed"] == 1 and "https://indeed/1" in mail[0]
    assert tick(conn, s, Site({}), mail, 15) is None


def cutoff(s, m):
    s.email_cutoff = 30


def keywords(s, m):
    s.must_have = ["Jira"]


def full_marks(s, m):
    m.setattr(config, "KEYWORD_FULL_MARKS", 1)


@pytest.mark.parametrize("change, was_cutoff, was_keywords", [
    (cutoff, 50, ["Jira"]),      # scores 37: title 30, one keyword 7
    (keywords, 35, ["Kanban"]),  # 30, then 37
    (full_marks, 50, ["Jira"]),  # 37, then 100
])
def test_scoring_changes_reach_recent_jobs_that_scored_too_low(conn, s, mail, monkeypatch, change, was_cutoff, was_keywords):
    s.target_companies, s.email_cutoff, s.must_have = [], was_cutoff, was_keywords
    old = (NOW - timedelta(days=4)).isoformat()
    pipeline.process(conn, s, [job("indeed", "1", company="A"), job("indeed", "2", company="B", found_at=old)], None)
    assert tick(conn, s, Site({}), mail)["emailed"] == 0
    change(s, monkeypatch)
    assert tick(conn, s, Site({}), mail, 15)["emailed"] == 1 and "https://indeed/1" in mail[0]
    assert tick(conn, s, Site({}), mail, 30) is None


def test_scoring_changes_send_only_what_the_old_settings_held_back(conn, s, mail):
    """Not matches from before email was set up, and nothing when the cutoff goes up."""
    s.target_companies, s.email_cutoff = [], 50
    mail.down = emailer.NotConfigured("no password")
    tick(conn, s, Site({}), mail, fetch_linkedin=lambda conn, s: {
        "jobs": [job("linkedin", "1")], "refreshed": {}, "found": 1, "errors": [], "skipped": None})
    mail.down = None
    for s.email_cutoff in (90, 40):
        assert tick(conn, s, Site({}), mail, 15)["emailed"] == 0


def test_two_copies_that_now_fit_are_sent_once(conn, s, mail):
    s.target_companies, s.target_titles = [], ["Chef"]
    pipeline.process(conn, s, [job("indeed", "1"), job("greenhouse", "2")], None)
    tick(conn, s, Site({}), mail)
    s.target_titles = ["Project Manager"]
    assert tick(conn, s, Site({}), mail, 15)["emailed"] == 1
