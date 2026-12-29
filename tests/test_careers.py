"""Workday, Dayforce and Phenom readers (no network)."""
import json
from datetime import timedelta

import pytest

from collector import db, filters
from collector.settings import Settings, TargetCompany
from collector.sources import companies, workday
from tests.test_companies import NOW, Resp, Site, client


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "jobs.db")


@pytest.fixture
def s():
    return Settings(target_titles=["Project Manager"], locations=["Waterloo ON"], remote_in=["Canada"])


def check(conn, s, c, site, at=NOW):
    return companies.check(conn, s, c, at, client(site))[0]


# --- Workday ---------------------------------------------------------------------
WD = TargetCompany("Manulife", "workday", "manulife.wd3/Jobs")
WD_API = "https://manulife.wd3.myworkdayjobs.com/wday/cxs/manulife/Jobs"


def wd_item(i, title="Project Manager", posted="Posted Today", where="Waterloo, Ontario"):
    return {"title": title, "externalPath": f"/job/x/PM_JR{i}", "locationsText": where, "postedOn": posted}


def wd_site(*pages, detail=None):
    info = {"location": "Boston, Massachusetts", "additionalLocations": ["Waterloo, Ontario"], "timeType": "Full time",
            "jobDescription": "<p>Hybrid role. Jira.</p>", "country": {"descriptor": "United States of America"}, **(detail or {})}

    def listing(json, **kw):
        assert json["searchText"] == ""  # with a search text Workday sorts by relevance, not date
        n = json["offset"] // 20
        return Resp({"total": 99, "jobPostings": pages[n] if n < len(pages) else []})
    return Site({f"{WD_API}/jobs": listing, **{f"{WD_API}/job/x/PM_JR{i}": Resp({"jobPostingInfo": info}) for i in range(40)}})


def test_workday_opens_only_new_fitting_jobs_and_finds_canada_among_several_places(conn, s):
    site = wd_site([wd_item(1, where="2 Locations"), wd_item(2, "Actuary"), wd_item(3, posted="Posted 4 Days Ago")])
    jobs = check(conn, s, WD, site)
    assert [(j["title"], j["posted_at"]) for j in jobs] == [("Project Manager", "2026-12-29"), ("Actuary", "2026-12-29")]
    j = jobs[0]
    assert j["location"] == "Waterloo, Ontario" and j["work_model"] == "hybrid" and "Jira" in j["description"]
    assert j["employment_type"] == "full-time" and filters.check(j, s) == (True, None)
    assert j["url"] == "https://manulife.wd3.myworkdayjobs.com/Jobs/job/x/PM_JR1"
    assert sum("PM_JR" in c[1] for c in site.calls) == 1


def test_workday_first_check_takes_today_and_yesterday_only(conn, s):
    posted = ["Posted Today", "Posted Yesterday", "Posted 2 Days Ago", "Posted 30+ Days Ago"]
    jobs = check(conn, s, WD, wd_site([wd_item(i, posted=p) for i, p in enumerate(posted)]))
    assert [j["posted_at"] for j in jobs] == ["2026-12-29", "2026-12-28"]


def test_workday_reads_on_while_pages_bring_new_jobs_then_one_page_is_enough(conn, s):
    pages = [[wd_item(i, "Actuary") for i in range(20)], [*(wd_item(i, "Actuary") for i in range(20, 25)), wd_item(26, posted="Posted 9 Days Ago")]]
    site = wd_site(*pages)
    jobs, state = companies.check(conn, s, WD, NOW, client(site))
    db.kv_set(conn, companies.key(WD), json.dumps(state))
    assert len(jobs) == 25
    for j in jobs:
        db.insert_job(conn, j)
    site.calls.clear()
    pages[0].insert(1, wd_item(27, posted="Posted 9 Days Ago"))
    assert check(conn, s, WD, site, NOW + timedelta(minutes=15)) == [] and len(site.calls) == 1


def test_workday_job_page_gone_keeps_the_job(conn, s):
    site = wd_site([wd_item(77)])
    assert [j["title"] for j in check(conn, s, WD, site)] == ["Project Manager"]


@pytest.mark.parametrize("places, picked", [
    (["Boston, MA", "Waterloo, Ontario", "Toronto, Ontario"], "Waterloo, Ontario"),
    (["Boston, MA", "Austin, TX"], "Boston, MA / Austin, TX"),
    (["CAN, Ontario, Waterloo, 500 King Street North"], "CAN, Ontario, Waterloo, 500 King Street North"), ([], None)])
def test_best_location(s, places, picked):
    assert filters.best_location(places, s) == picked


# --- Dayforce --------------------------------------------------------------------
DF = TargetCompany("OTIP", "dayforce", "ogc/CANDIDATEPORTAL")


def df_site(*items):
    def search(json, headers, **kw):
        assert headers["X-CSRF-TOKEN"] == "tok" and json["clientNamespace"] == "ogc" and json["jobBoardCode"] == "CANDIDATEPORTAL"
        return Resp({"maxCount": len(items), "jobPostings": list(items)[json["paginationStart"]:][:25]})
    return Site({"https://jobs.dayforcehcm.com/api/auth/csrf": Resp({"csrfToken": "tok"}),
                 "https://jobs.dayforcehcm.com/api/geo/ogc/jobposting/search": search})


def df_item(i, days, **kw):
    return {"jobPostingId": i, "jobTitle": "Project Manager", "jobDescription": "What You&rsquo;ll Do:<br>Hybrid role",
            "postingStartTimestampUTC": (NOW - timedelta(days=days)).isoformat(), "hasVirtualLocation": False,
            "postingLocations": [{"formattedAddress": "OTIP/RAEO, Waterloo, Ontario, Canada"}], **kw}


def test_dayforce(conn, s):
    jobs = check(conn, s, DF, df_site(df_item(969, 0), df_item(950, 9)))
    assert len(jobs) == 1 and filters.check(jobs[0], s) == (True, None)
    assert jobs[0]["url"] == "https://jobs.dayforcehcm.com/en-US/ogc/CANDIDATEPORTAL/jobs/969"
    assert "You’ll" in jobs[0]["description"] and jobs[0]["work_model"] == "hybrid" and jobs[0]["company"] == "OTIP"


def test_dayforce_virtual_job_is_remote(conn, s):
    assert check(conn, s, DF, df_site(df_item(1, 0, hasVirtualLocation=True, jobDescription="Jira")))[0]["work_model"] == "remote"


# --- Phenom ----------------------------------------------------------------------
PH = TargetCompany("OpenText", "phenom", "careers.opentext.com/us/en")
PH_URL = "https://careers.opentext.com/us/en"


def ph_page(**ddo):
    return Resp(text=f"<script>var x; phApp.ddo = {json.dumps(ddo)}; phApp.other = 1;</script>")


def ph_site(*items):
    def search(params, **kw):
        assert params["sortBy"] == "Most recent" and "s" not in params  # with s=1 the live site drops the date order
        return ph_page(eagerLoadRefineSearch={"data": {"jobs": list(items)[params["from"]:][:10]}})
    return Site({f"{PH_URL}/search-results": search,
                 f"{PH_URL}/job/S1": ph_page(jobDetail={"data": {"job": {"description": "<p>Jira</p>"}}})})


def ph_item(seq, title="Marketing Project Manager", places=("Virtual, CAN",), posted="2026-12-29T09:09:20.000+0000"):
    return {"jobSeqNo": seq, "title": title, "multi_location": list(places), "postedDate": posted, "type": "Regular"}


def test_phenom(conn, s):
    site = ph_site(ph_item("S1"), ph_item("S2", "Developer", ["Hyderabad, Telangana, IND"]),
                   ph_item("S3", posted="2026-12-20T09:09:20.000+0000"))
    jobs = check(conn, s, PH, site)
    assert [j["title"] for j in jobs] == ["Marketing Project Manager", "Developer"]
    assert jobs[0]["description"] == "Jira" and jobs[0]["work_model"] == "remote" and filters.check(jobs[0], s) == (True, None)
    assert jobs[0]["url"] == f"{PH_URL}/job/S1" and jobs[0]["posted_at"] == "2026-12-29T09:09:20+00:00"


def test_phenom_layout_change_is_an_error_not_an_empty_list(conn, s):
    with pytest.raises(ValueError, match="layout"):
        check(conn, s, PH, Site({f"{PH_URL}/search-results": Resp(text="<html>maintenance</html>")}))


@pytest.mark.parametrize("place, country", [("Remote UK", "united kingdom"), ("US Remote", "united states"), ("Remote in Canada", "canada"),
                                            ("Remote", None), ("Remote - Ontario", "canada")])
def test_country_next_to_the_word_remote(place, country):
    assert filters.detect_country(place) == country


def test_virtual_job_in_another_country_is_rejected(s):
    ok, why = filters.check({"title": "Project Manager", "work_model": "remote", "location": "Virtual, IND"}, s)
    assert not ok and "india" in why


def test_workday_finds_new_jobs_below_a_block_of_pinned_ones(conn, s):
    """RBC, TD and others list featured jobs first, then everything else newest first."""
    pinned = [wd_item(i, "Actuary", f"Posted {8 + i} Days Ago") for i in range(25)]
    rest = [wd_item(100 + i, "Actuary", f"Posted {5 + i // 20} Days Ago") for i in range(100)]
    site = wd_site()
    site.pages[f"{WD_API}/jobs"] = lambda json, **kw: Resp({"jobPostings": (pinned + rest)[json["offset"]:][:20]})
    def look(minutes):
        at = NOW + timedelta(minutes=minutes)
        jobs, state = companies.check(conn, s, WD, at, client(site))
        for j in jobs:
            db.insert_job(conn, j)
        db.kv_set(conn, companies.key(WD), json.dumps(state))
        return [j["source_job_id"].split("JR")[1] for j in jobs]
    assert look(0) == []
    site.calls.clear()
    rest.insert(0, wd_item(30))
    assert look(15) == ["30"]
    del pinned[:4]  # a few pins come and go during the day
    rest.insert(0, wd_item(31))
    assert look(30) == ["31"]
    assert sum(c[1].endswith("/jobs") for c in site.calls) <= 6  # not the whole list each time
    pinned.insert(0, wd_item(32))
    assert look(60 * 24) == ["32"]  # a new job that is itself pinned: found by the daily look at the whole top


@pytest.mark.parametrize("days_ago, pins", [
    ([1, 5, 6, 9, 9], 0),                   # plain newest first
    ([8, 12, 30, 30, 0, 1, 5], 4),          # RBC: pins, then today's
    ([1, 1, 6, 15, 30, 1, 1, 5], 5),        # TD: a pinned job can be as new as the rest
    ([1, 4, 8, 15, 20, 17, 18], 0),         # dates can wobble deep in the list; the newest are on top
    ([None, 3, None, 5], 0), ([], 0)])
def test_workday_where_the_pins_end(days_ago, pins):
    dates = [None if d is None else (NOW - timedelta(days=d)).date().isoformat() for d in days_ago]
    assert workday._pins(dates) == pins


def test_workday_still_reads_the_top_when_there_are_pins(conn, s):
    db.kv_set(conn, companies.key(WD), json.dumps({"top_read": NOW.date().isoformat(), "pins": 60}))
    site = wd_site([wd_item(1)])
    assert len(check(conn, s, WD, site)) == 1
