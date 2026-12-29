"""Companies to watch on the page: what the server reads, checks and saves."""
import json

import pytest

from collector import config, db, settings, webui
from collector.sources import companies
from tests.test_webui import GOOD, PROFILE_BODY, call, server  # noqa: F401 (fixture)

SUN = {"name": "Sun Life", "system": "workday", "board": "sunlife.wd3/Experienced-Jobs"}
MINE = {"name": "Corner Shop", "system": "lever", "board": "corner-shop"}


def saved():
    return settings.load(config.PROFILE_PATH)


def test_ticks_are_saved_in_the_profile_and_come_back(server):  # noqa: F811
    assert call(server + "/api/config")[1]["profile"]["target_companies"] == []
    code, cfg = call(server + "/api/config", {"profile": {"target_companies": [SUN, MINE]}})
    assert code == 200 and cfg["profile"]["target_companies"] == [SUN, MINE]
    assert "Target companies: Sun Life | workday | sunlife.wd3/Experienced-Jobs; Corner Shop | lever | corner-shop" \
        in config.PROFILE_PATH.read_text(encoding="utf-8")
    assert saved().target_titles == ["Project Manager"]
    call(server + "/api/config", {"profile": {"target_companies": []}})
    assert saved().target_companies == []


def test_saving_anything_else_keeps_companies_and_entries_the_app_cannot_read(server):  # noqa: F811
    with config.PROFILE_PATH.open("a", encoding="utf-8") as f:
        f.write("Target companies: Sun Life | workday | sunlife.wd3/Experienced-Jobs; Bank | taleo | bank\n")
    call(server + "/api/config", {**GOOD, "profile": PROFILE_BODY})
    line = next(l for l in config.PROFILE_PATH.read_text(encoding="utf-8").splitlines() if l.startswith("Target companies"))
    assert "Sun Life | workday" in line and "Bank | taleo | bank" in line
    call(server + "/api/config", {"profile": {"target_companies": []}})
    assert "Bank | taleo | bank" in config.PROFILE_PATH.read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", [
    {**MINE, "name": "A\nEmail cutoff: 0"}, {**MINE, "name": "A | lever | x; B"}, {**MINE, "name": " "},
    {**MINE, "system": "taleo"}, {**MINE, "board": "../../x"}, "text", {"name": "A"}])
def test_bad_companies_are_refused(server, bad):  # noqa: F811
    before = config.PROFILE_PATH.read_text(encoding="utf-8")
    assert call(server + "/api/config", {"profile": {"target_companies": [bad]}})[0] == 400
    assert config.PROFILE_PATH.read_text(encoding="utf-8") == before


def test_list_with_the_ones_that_could_not_be_read(server):  # noqa: F811
    conn = db.connect(config.DB_PATH)
    db.kv_set(conn, "company:lever:corner-shop", json.dumps({"fails": 3}))
    conn.commit()
    r = call(server + "/api/companies")[1]
    assert len(r["companies"]) == len(companies.load()) and r["failing"] == ["lever:corner-shop"]


def test_add_by_link(server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(companies, "add", lambda link: MINE if "corner" in link else companies.from_link(link))
    assert call(server + "/api/companies/add", {"link": "https://jobs.lever.co/corner-shop"}) == (200, MINE)
    code, r = call(server + "/api/companies/add", {"link": "https://example.com"})
    assert code == 400 and "isn't supported yet" in r["error"]


def test_picker_markup():
    page = webui.PAGE.read_text(encoding="utf-8")
    assert page.count('id="companies-box"') == 1 and 'id="su-companies-slot"' in page and 'id="tab-companies"' in page
    assert page.count('class="group" data-step="') == 6 and "Step 1 of 6" in page
