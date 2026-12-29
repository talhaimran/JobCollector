"""LinkedIn's signed-out remote filter returns on-site jobs too, so "remote" needs the job page to back it up."""
from datetime import datetime, timezone

import pytest

from collector import config, db, emailer
from collector.normalize import remote_unconfirmed
from tests.test_webui import call, server  # noqa: F401 (fixture)

JOB = {"source": "linkedin", "title": "Scrum Master", "location": "Toronto, ON", "work_model": "remote", "description": None,
       "url": "https://li/1", "company": "X", "prescore_total": 70, "prescore_keywords": 0, "prescore_title": 70, "score_partial": 1}


@pytest.mark.parametrize("change, unconfirmed", [
    ({}, True), ({"description": "Fully remote"}, False), ({"title": "Scrum Master (Remote)"}, False),
    ({"source": "glassdoor"}, False), ({"work_model": "hybrid"}, False)])
def test_remote_unconfirmed(change, unconfirmed):
    assert remote_unconfirmed({**JOB, **change}) is unconfirmed


def test_email_says_so():
    _, html, text = emailer.build([JOB], {"found": 1, "new": 1, "passed": 1}, [], {}, datetime.now(timezone.utc))
    assert "Remote not confirmed" in html and "Remote not confirmed" in text and "· remote ·" not in text
    _, _, text = emailer.build([{**JOB, "description": "Remote role"}], {"found": 1, "new": 1, "passed": 1}, [], {})
    assert "· remote ·" in text and "not confirmed" not in text


def test_page_gets_the_flag(server):  # noqa: F811
    conn = db.connect(config.DB_PATH)
    db.insert_job(conn, {**JOB, "source_job_id": "9", "found_at": "2026-12-29T00:00:00+00:00", "filter_passed": 1})
    conn.commit()
    flags = {j["source"]: j["remote_unconfirmed"] for j in call(server + "/api/jobs")[1]}
    assert flags == {"linkedin": True, "indeed": False}
