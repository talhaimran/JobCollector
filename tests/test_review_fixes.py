"""Problems found in review: jobs lost as duplicates, one bad page, blocked sites, schedule upgrades."""
from datetime import timedelta

import pytest

from collector import config, db, filters, normalize, pipeline, schedule, webui
from collector.settings import Settings, TargetCompany
from collector.sources import companies, workday
from tests.test_careers import WD, WD_API, check, wd_item, wd_site
from tests.test_companies import ACME, LIST, NOW, Resp, Site, client, feed, gh_job
from tests.test_webui import call, server  # noqa: F401 (fixture)

MIN = timedelta(minutes=1)


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "jobs.db")


@pytest.fixture
def s():
    return Settings(target_titles=["Project Manager"], locations=["Waterloo ON"], remote_in=["Canada"], target_companies=[ACME])


def job(source, i, **kw):
    return normalize._job(**{"source": source, "source_job_id": i, "url": f"https://{source}/{i}", "title": "Project Manager",
                             "company": "Acme", "location": "Remote, Canada", "work_model": "remote", "description": "Jira", **kw})


def emails(conn, s, *jobs):
    out = [r["source_job_id"] for r in pipeline.process(conn, s, jobs, None)[2]]
    db.mark_emailed(conn, [r["id"] for r in conn.execute("SELECT id, source_job_id FROM jobs") if r["source_job_id"] in out],
                    normalize.now_iso())
    return out


# --- duplicates --------------------------------------------------------------------
def test_a_company_can_post_the_same_title_again(conn, s):
    assert emails(conn, s, job("greenhouse", "1"), job("greenhouse", "2")) == ["1", "2"]
    assert emails(conn, s, job("greenhouse", "3")) == ["3"]


def test_company_job_is_sent_when_the_linkedin_copy_was_not(conn, s):
    assert emails(conn, s, job("linkedin", "li-1", description=None)) == []
    assert emails(conn, s, job("greenhouse", "1")) == ["1"]
    row = conn.execute("SELECT * FROM jobs WHERE source='linkedin'").fetchone()
    assert row["duplicate_of"] is not None  # so its description arriving later doesn't send it a second time
    assert pipeline.refresh(conn, s, {row["id"]: {"description": "Jira"}}) == []


def test_no_second_email_across_sources(conn, s):
    assert emails(conn, s, job("linkedin", "li-1"), job("greenhouse", "1")) == ["li-1"]
    assert emails(conn, s, job("greenhouse", "2")) == []
    conn.execute("UPDATE jobs SET emailed_at = '2026-01-01T00:00:00+00:00'")
    assert emails(conn, s, job("greenhouse", "3")) == ["3"]  # that was months ago: a new opening


# --- one bad job page ----------------------------------------------------------------
@pytest.mark.parametrize("bad", [Resp(status=403), Resp(status=500), Resp({"unexpected": 1})])
def test_one_unreadable_job_page_is_retried_then_saved_without_a_description(conn, s, bad):
    site = wd_site([wd_item(1), wd_item(2)])
    site.pages[f"{WD_API}/job/x/PM_JR1"] = bad
    s.target_companies = [WD]
    new = []
    for i in range(4):
        r = tick(conn, s, site, NOW + i * 15 * MIN)
        assert not r["errors"]
        new.append(r["new"])
    assert new == [1, 0, 1, 0]


def test_a_skipped_job_is_not_hidden_by_an_unchanged_list(conn, s):
    site = Site({LIST: feed(gh_job(1)), f"{LIST}/1": Resp(status=500)})
    assert tick(conn, s, site)["new"] == 0
    site.pages[f"{LIST}/1"] = Resp({"content": "Jira"})
    assert tick(conn, s, site, NOW + 15 * MIN)["emailed"] == 1


# --- blocked sites -------------------------------------------------------------------
def tick(conn, s, site, at=NOW, only_due=True):
    return pipeline.run(s=s, conn=conn, now=at, only_due=only_due, boards={}, fetch_jobspy=lambda s: ([], {}, {}),
                        fetch_linkedin=lambda conn, s: {"jobs": [], "refreshed": {}, "found": 0, "errors": [], "skipped": "x"},
                        fetch_company=lambda conn, s, c, now: companies.check(conn, s, c, now, client(site)), send=lambda *a: None,
                        fetch_missing=lambda conn, s, c, now: companies.missing_descriptions(conn, s, c, now, client(site)))


def test_a_blocked_company_is_asked_less_and_less_often(conn, s, monkeypatch):
    db.kv_set(conn, "linkedin_last_sweep", NOW.isoformat())
    monkeypatch.setattr(config, "SCHEDULE_HOURS", 1000)
    monkeypatch.setattr(config, "LINKEDIN_MIN_HOURS", 1000)
    site, asked = Site({LIST: Resp(status=429)}), []
    for i in range(41):  # ten hours
        n = len(site.calls)
        tick(conn, s, site, NOW + i * 15 * MIN)
        asked += [i * 15] * (len(site.calls) - n)
    assert asked == [0, 30, 90, 210, 450]
    tick(conn, s, site, NOW + 610 * MIN, only_due=False)  # Run now asks anyway
    assert len(site.calls) == 6


# --- Workday --------------------------------------------------------------------------
@pytest.mark.parametrize("label, model", [("Fully Remote", "remote"), ("Hybrid Work", "hybrid"), ("Hybrid Remote", "hybrid"),
                                          ("On-site", "on-site"), ("Not Remote", "unknown"), ("Flexible", "unknown")])
def test_workday_remote_labels(conn, s, label, model):
    site = wd_site([wd_item(1)], detail={"remoteType": label, "jobDescription": "Jira"})
    assert check(conn, s, WD, site)[0]["work_model"] == model


def test_workday_addresses_written_country_first(conn, s):
    site = wd_site([wd_item(1)], detail={"location": "CAN, Ontario, Waterloo, 500 King Street North", "additionalLocations": []})
    assert check(conn, s, WD, site)[0]["location"] == "Waterloo, Ontario, CAN"


def test_workday_reads_past_a_known_page_that_is_all_one_day(conn, s):
    """Only dates are given, so a new job may sit behind others from the same day."""
    page1 = [wd_item(i, "Actuary") for i in range(20)]
    for j in check(conn, s, WD, wd_site(page1)):
        db.insert_job(conn, j)
    assert len(check(conn, s, WD, wd_site(page1, [wd_item(30)]), NOW + 15 * MIN)) == 1


def test_city_match_beats_other_accepted_countries():
    s = Settings(locations=["Kitchener ON"], remote_in=["Canada", "United States"])
    assert filters.best_location(["Boston, MA, United States", "Kitchener, Ontario"], s) == "Kitchener, Ontario"


@pytest.mark.parametrize("ts", ["2026-12-29T09:09:20.1+00:00", "2026-12-29T09:09:20.1234567Z", "2026-12-29T09:09:20.000+0000"])
def test_timestamps_python_310_would_refuse(ts):
    assert normalize.parse_dt(ts).isoformat() == "2026-12-29T09:09:20+00:00"


# --- schedule and page ------------------------------------------------------------------
def test_setup_replaces_an_old_schedule(monkeypatch):
    calls = []
    monkeypatch.setattr(schedule, "this_platform", lambda: "mac")
    monkeypatch.setattr(schedule, "installed_minutes", lambda: 120)
    monkeypatch.setattr(schedule, "install", lambda p: calls.append(p) or "on")
    env = {"SCHEDULE_PLATFORM": "mac", "SCHEDULE_HOURS": 2}
    assert webui.apply_schedule(env) is None and webui.apply_schedule(env, upgrade=True) == "on"
    assert "SCHEDULE_UPGRADE: true" in webui.PAGE.read_text(encoding="utf-8")


def test_replacing_the_schedule_waits_for_a_running_check(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(schedule, "installed_minutes", lambda: 120)
    monkeypatch.setattr(schedule, "install", lambda p: pytest.fail("this would stop the running check"))
    with db.run_lock(config.LOCK_PATH):
        assert call(server + "/api/schedule", {})[0] == 409
        assert "wasn't applied" in webui.apply_schedule({"SCHEDULE_PLATFORM": schedule.this_platform(), "SCHEDULE_HOURS": 3})


def test_a_quick_check_is_never_shown_as_the_result(server, monkeypatch):  # noqa: F811
    conn = db.connect(config.DB_PATH)
    monkeypatch.setitem(webui.RUN, "after_id", 0)
    db.finish_run(conn, db.start_run(conn, "x", [], quick=True), finished_at="y", jobs_found={}, errors={})
    r = webui.run_status(conn)
    assert r["run"] is None and r["quick"] is True


def test_unusual_line_breaks_are_refused():
    for prof in ({"target_companies": [{"name": "A\u2028Dealbreaker keywords: x", "system": "lever", "board": "a"}]},
                 {"must_have": "Jira\u0085Email cutoff: 0"}):
        with pytest.raises(ValueError):
            webui.validate_profile({"profile": prof})
