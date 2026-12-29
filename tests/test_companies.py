"""Companies to watch: feeds, what is remembered between checks, links, the shipped list (no network)."""
from datetime import datetime, timedelta, timezone

import pytest
import requests

from collector import db, pipeline, settings
from collector.settings import Settings, TargetCompany
from collector.sources import JsonClient, companies

NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
ACME = TargetCompany("Acme", "greenhouse", "acme")
LIST = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"


class Resp:
    def __init__(self, data=None, status=200, headers=None, text=""):
        self.data, self.status_code, self.headers, self.text = data, status, headers or {}, text

    def json(self):
        return self.data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class Site:
    """Fake session. pages: {url: Resp, or a function of the request's arguments}."""
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def request(self, method, url, headers=None, timeout=None, **kw):
        self.calls.append((method, url, headers, kw))
        r = self.pages.get(url, Resp(status=404))
        return r(headers=headers, **kw) if callable(r) else r


def client(site):
    return JsonClient(site, sleep=lambda _: None)


def gh_job(i, title="Project Manager", ago=1):
    ts = (NOW - timedelta(hours=ago)).isoformat()
    return {"id": i, "title": title, "absolute_url": f"https://gh/{i}", "updated_at": ts, "location": {"name": "Remote, Canada"}}


def feed(*jobs):
    def answer(headers, **kw):
        return Resp(status=304) if headers.get("If-None-Match") == "v1" else Resp({"jobs": list(jobs)}, headers={"ETag": "v1"})
    return answer


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "jobs.db")


@pytest.fixture
def s():
    return Settings(target_titles=["Project Manager"], remote_in=["Canada"], target_companies=[ACME])


def tick(conn, s, site, at=NOW):
    return pipeline.run(s=s, conn=conn, now=at, only_due=True, boards={}, fetch_jobspy=lambda s: ([], {}, {}),
                        fetch_linkedin=lambda conn, s: {"jobs": [], "refreshed": {}, "found": 0, "errors": [], "skipped": "x"},
                        fetch_company=lambda conn, s, c, now: companies.check(conn, s, c, now, client(site)),
                        send=lambda *a: None)


def test_descriptions_only_for_new_jobs_whose_title_fits(conn, s):
    site = Site({LIST: feed(gh_job(1), gh_job(2, "Chef"), gh_job(3, ago=50)),
                 f"{LIST}/1": Resp({"content": "<p>Fully remote. Jira.</p>"})})
    assert tick(conn, s, site)["emailed"] == 1
    assert [c[1] for c in site.calls] == [LIST, f"{LIST}/1"]
    rows = {r["source_job_id"]: r for r in conn.execute("SELECT * FROM jobs")}
    assert "Jira" in rows["1"]["description"] and rows["2"]["description"] is None and "3" not in rows


def test_unchanged_feed_is_one_small_request(conn, s):
    site = Site({LIST: feed(gh_job(1)), f"{LIST}/1": Resp({"content": "x"})})
    tick(conn, s, site)
    site.calls.clear()
    assert tick(conn, s, site, NOW + timedelta(minutes=15))["found"] == 0
    assert len(site.calls) == 1 and site.calls[0][2]["If-None-Match"] == "v1"


def test_a_crash_before_saving_reads_the_list_again(conn, s, monkeypatch):
    site = Site({LIST: feed(gh_job(1)), f"{LIST}/1": Resp({"content": "x"})})
    with monkeypatch.context() as m:
        m.setattr(pipeline, "process", lambda *a: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            tick(conn, s, site)
    assert tick(conn, s, site, NOW + timedelta(minutes=15))["new"] == 1


def test_a_job_page_that_is_gone_does_not_block_the_company(conn, s):
    site = Site({LIST: feed(gh_job(1), gh_job(2)), f"{LIST}/2": Resp({"content": "x"})})  # job 1's page: 404
    assert tick(conn, s, site)["new"] == 2


@pytest.mark.parametrize("asleep_hours, posted_hours_ago, found", [
    (0.25, 40, 0),
    (54, 50, 1),            # a weekend asleep: nothing is missed
    (24 * 21, 24 * 10, 0),  # ticked again after three weeks: no pile of old jobs
])
def test_jobs_posted_while_the_computer_slept(conn, s, asleep_hours, posted_hours_ago, found):
    tick(conn, s, Site({LIST: Resp({"jobs": []})}))
    later = NOW + timedelta(hours=asleep_hours)
    job = {**gh_job(1), "updated_at": (later - timedelta(hours=posted_hours_ago)).isoformat()}
    assert tick(conn, s, Site({LIST: Resp({"jobs": [job]})}), later)["found"] == found


def test_three_failures_in_a_row_flag_only_that_company(conn, s):
    good = TargetCompany("Good", "lever", "good")
    s.target_companies = [ACME, good]
    site = Site({"https://api.lever.co/v0/postings/good?mode=json": Resp([])})
    for i in range(3):
        assert companies.failing(conn) == set()
        r = tick(conn, s, site, NOW + i * timedelta(minutes=15))
        assert list(r["errors"]) == ["greenhouse:acme"] and r["found_by_source"] == {"lever:good": 0}
    assert companies.failing(conn) == {"greenhouse:acme"}
    site.pages[LIST] = feed()
    tick(conn, s, site, NOW + timedelta(hours=1))
    assert companies.failing(conn) == set()


@pytest.mark.parametrize("link, system, board", [
    ("https://boards.greenhouse.io/dropbox/jobs/123?gh_jid=1", "greenhouse", "dropbox"),
    ("job-boards.greenhouse.io/faire", "greenhouse", "faire"),
    ("https://boards.greenhouse.io/embed/job_board?for=stripe", "greenhouse", "stripe"),
    ("https://jobs.lever.co/waabi/abc-def", "lever", "waabi"),
    (" https://jobs.ashbyhq.com/Neo%20Financial ", "ashby", "Neo Financial"),
    ("https://manulife.wd3.myworkdayjobs.com/en-US/MFCJH_Jobs/job/Toronto/PM_JR1", "workday", "manulife.wd3/MFCJH_Jobs"),
    ("https://manulife.wd3.myworkdayjobs.com/MFCJH_Jobs", "workday", "manulife.wd3/MFCJH_Jobs"),
    ("https://jobs.dayforcehcm.com/en-US/ogc/CANDIDATEPORTAL/jobs/969", "dayforce", "ogc/CANDIDATEPORTAL"),
])
def test_from_link(link, system, board):
    assert companies.from_link(link) == (system, board)


@pytest.mark.parametrize("link", ["", "https://example.com/careers", "https://jobs.lever.co/", "https://evil.com/boards.greenhouse.io/x",
                                  "https://boards.greenhouse.io/a;b|c", "http://[bad"])
def test_from_link_refuses_other_sites(link):
    with pytest.raises(ValueError):
        companies.from_link(link)


def test_add_uses_the_known_or_official_name_and_checks_the_feed():
    site = Site({"https://boards-api.greenhouse.io/v1/boards/newco/jobs": Resp({"jobs": [gh_job(1)]}),
                 "https://boards-api.greenhouse.io/v1/boards/newco": Resp({"name": "New | Co; Ltd"}),
                 "https://boards-api.greenhouse.io/v1/boards/stripe/jobs": Resp({"jobs": []}),
                 "https://api.lever.co/v0/postings/some-shop?mode=json": Resp([])})
    add = lambda link: companies.add(link, client(site))
    assert add("https://boards.greenhouse.io/newco") == {"name": "New Co Ltd", "system": "greenhouse", "board": "newco"}
    assert add("https://boards.greenhouse.io/Stripe")["name"] == "Stripe"
    assert add("https://jobs.lever.co/some-shop")["name"] == "Some Shop"
    with pytest.raises(ValueError, match="couldn't be read"):
        add("https://jobs.lever.co/nobody")


def test_shipped_list_is_valid_unique_and_fits_the_profile_line():
    items = companies.load()
    assert len(items) >= 52 and {i["name"] for i in items} >= {"Manulife", "OTIP", "OpenText", "Harris Computer", "NiCE", "OLIVER"}
    assert len({(i["system"], i["board"]) for i in items}) == len({i["name"] for i in items}) == len(items)
    line = "; ".join(f"{i['name']} | {i['system']} | {i['board']}" for i in items)
    parsed = settings.parse(f"## Job Search Settings\nTarget companies: {line}\n").target_companies
    assert [(c.name, c.system, c.board) for c in parsed] == [(i["name"], i["system"], i["board"]) for i in items]
    assert all(i["system"] in companies.READERS for i in items)


@pytest.mark.parametrize("system, board, ok", [
    ("greenhouse", "acme", True), ("greenhouse", "../x", False), ("workday", "a.wd3/Site_1", True),
    ("workday", "evil.com/x", False), ("workday", "a.wd3", False), ("dayforce", "ogc/CANDIDATEPORTAL", True),
    ("phenom", "careers.opentext.com/us/en", True), ("phenom", "localhost:8765/x", False), ("nope", "x", False)])
def test_valid_board(system, board, ok):
    assert settings.valid_board(system, board) is ok
