"""The Automatic checks choice (AUTO_CHECKS): every 15 minutes, together with the job boards, or off."""
import subprocess
from datetime import timedelta

import pytest
from dotenv import dotenv_values

from collector import cli, config, db, pipeline, schedule, webui
from collector.settings import TargetCompany
from tests.test_timing import MIN, NOW, world  # noqa: F401 (fixture)
from tests.test_webui import GOOD, PROFILE_BODY, call, server  # noqa: F401 (fixture)


@pytest.fixture
def job(monkeypatch):
    """This computer's scheduled job, faked. job[0]: its minutes (None: not installed); job.calls: what was done to it."""
    class Job(list):
        calls = []
    job = Job([15])
    job.calls = []
    monkeypatch.setattr(config, "SCHEDULE_PLATFORM", "mac")
    monkeypatch.setattr(schedule, "this_platform", lambda: "mac")
    monkeypatch.setattr(schedule, "installed_minutes", lambda: job[0])
    monkeypatch.setattr(schedule, "install", lambda p=None: (job.calls.append("install"), job.__setitem__(0, 15), "on")[2])
    monkeypatch.setattr(schedule, "uninstall", lambda: (job.calls.append("uninstall"), job.__setitem__(0, None), "removed")[2])
    return job


def save(server, **body):  # noqa: F811
    code, r = call(server + "/api/config", body)
    assert code == 200, r
    return r


SCHED = {"SCHEDULE_PLATFORM": "mac", "SCHEDULE_HOURS": 2}  # the page always sends these with the settings


def test_without_the_setting_it_is_every_15_minutes(server, job):  # noqa: F811
    assert call(server + "/api/config")[1]["AUTO_CHECKS"] == "15min"
    save(server, **SCHED)
    assert job.calls == [] and job[0] == 15


def test_off_removes_the_job_and_it_stays_off(server, job):  # noqa: F811
    r = save(server, **SCHED, AUTO_CHECKS="off")
    assert r["AUTO_CHECKS"] == "off" and "Automatic checks are off" in r["schedule_message"]
    assert job.calls == ["uninstall"] and dotenv_values(webui.ENV_PATH)["AUTO_CHECKS"] == "off"
    save(server, **GOOD, **SCHED, profile=PROFILE_BODY)  # a page from before the setting
    save(server, **SCHED, AUTO_CHECKS="off", SCHEDULE_UPGRADE=True)  # setup again, nothing chosen
    save(server, profile={"target_titles": "Scrum Master"})
    assert job.calls == ["uninstall"] and call(server + "/api/config")[1]["AUTO_CHECKS"] == "off"
    assert call(server + "/api/schedule", {})[0] == 400 and job[0] is None  # an old page's upgrade button
    save(server, **SCHED, AUTO_CHECKS="15min")
    assert job.calls == ["uninstall", "install"]


def test_no_15_minute_checks_leaves_the_job_alone(server, job):  # noqa: F811
    assert save(server, **SCHED, AUTO_CHECKS="boards")["AUTO_CHECKS"] == "boards"
    assert job.calls == []


@pytest.mark.parametrize("choice, calls", [("boards", ["install"]), ("off", ["uninstall"]), ("15min", [])])
def test_choosing_replaces_a_schedule_from_an_old_version(server, job, choice, calls):  # noqa: F811
    job[0] = 120  # 15min isn't a change here: the page offers that upgrade with its own button
    save(server, **SCHED, AUTO_CHECKS=choice)
    assert job.calls == calls


def test_off_during_a_check_does_not_kill_it_or_claim_success(server, job):  # noqa: F811
    with db.run_lock(config.LOCK_PATH):
        r = save(server, **SCHED, AUTO_CHECKS="off")
    assert job.calls == [] and "wasn't applied" in r["schedule_message"] and "check is running" in r["schedule_message"]
    assert call(server + "/api/schedule")[1]["minutes"] == 15  # what the page shows as still there
    save(server, **SCHED, AUTO_CHECKS="off")  # saved again later
    assert job.calls == ["uninstall"]


def test_off_says_when_the_job_could_not_be_removed(server, job, monkeypatch):  # noqa: F811
    def fail():
        raise subprocess.CalledProcessError(1, "schtasks", stderr="Access is denied.")
    monkeypatch.setattr(schedule, "uninstall", fail)
    assert "wasn't applied: Access is denied" in save(server, **SCHED, AUTO_CHECKS="off")["schedule_message"]


def test_off_for_another_computer_is_not_applied_here(server, job):  # noqa: F811
    r = save(server, SCHEDULE_PLATFORM="windows", SCHEDULE_HOURS=2, AUTO_CHECKS="off")
    assert job.calls == [] and "not applied" in r["schedule_message"] and "schedule uninstall" in r["schedule_message"]


def test_unknown_choice_is_refused(server, job):  # noqa: F811
    assert call(server + "/api/config", {"AUTO_CHECKS": "off\nEVIL=1"})[0] == 400
    assert config.auto_checks("Off") == "off" and config.auto_checks("nonsense") == config.auto_checks(None) == "15min"


def test_together_with_the_boards(world, monkeypatch):  # noqa: F811
    conn, s, tick = world
    monkeypatch.setattr(config, "AUTO_CHECKS", "boards")
    s.target_companies = [TargetCompany("Acme", "greenhouse", "acme")]
    assert tick(NOW)[1] == ["Acme", "jobspy", "board"]
    r, calls = tick(NOW + 15 * MIN)
    assert r is None and calls == [] and len(db.last_runs(conn)) == 1
    assert tick(NOW + 30 * MIN, only_due=False)[1] == ["Acme", "jobspy", "board"]  # Find jobs now
    assert tick(NOW + 150 * MIN)[1] == ["Acme", "jobspy", "board"]


def test_together_an_email_that_failed_goes_out_at_the_next_tick_without_reading_companies(world, monkeypatch):  # noqa: F811
    conn, s, tick = world
    monkeypatch.setattr(config, "AUTO_CHECKS", "boards")
    s.target_companies = [TargetCompany("Acme", "greenhouse", "acme")]
    tick(NOW)
    db.insert_job(conn, {"source": "indeed", "source_job_id": "1", "url": "u", "title": "Project Manager", "company": "X",
                         "location": "Toronto, ON", "work_model": "remote", "send_pending": 1,
                         "found_at": NOW.isoformat(), "filter_passed": 1, "prescore_total": 90, "prescore_keywords": 90, "prescore_title": 90})
    conn.commit()
    assert tick(NOW + 15 * MIN)[1] == ["mail"]


def test_together_companies_are_checked_without_job_titles_too(world, monkeypatch):  # noqa: F811
    conn, s, tick = world
    monkeypatch.setattr(config, "AUTO_CHECKS", "boards")
    s.target_titles, s.target_companies = [], [TargetCompany("Acme", "greenhouse", "acme")]
    assert tick(NOW)[1] == ["Acme"]
    assert tick(NOW + 15 * MIN)[1] == []
    assert tick(NOW + timedelta(hours=2))[1] == ["Acme"]


def test_off_a_leftover_job_checks_nothing_but_find_jobs_now_does(world, monkeypatch):  # noqa: F811
    conn, s, tick = world
    monkeypatch.setattr(config, "AUTO_CHECKS", "off")
    s.target_companies = [TargetCompany("Acme", "greenhouse", "acme")]
    assert tick(NOW) == (None, []) and db.last_runs(conn) == []
    assert tick(NOW, only_due=False)[1] == ["Acme", "jobspy", "board"]


def test_command_line_agrees_with_the_setting(job, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(webui, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(cli.folder, "migrate_legacy", lambda: None)
    monkeypatch.setattr(schedule, "status", lambda: "Not installed.")

    def run(action, setting):
        monkeypatch.setattr(config, "AUTO_CHECKS", setting)
        cli.main(["schedule", action])
        return dotenv_values(webui.ENV_PATH).get("AUTO_CHECKS") if webui.ENV_PATH.exists() else None
    assert run("install", "boards") is None  # already on: which kind is left alone
    assert run("uninstall", "15min") == "off"
    assert run("install", "off") == "15min"
    assert job.calls == ["install", "uninstall", "install"]
    capsys.readouterr()
    run("status", "off")
    assert "Automatic checks: off" in (out := capsys.readouterr().out) and "Not installed." in out


def test_command_line_refused_for_another_computer_changes_nothing(job, tmp_path, monkeypatch):
    monkeypatch.setattr(webui, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(cli.folder, "migrate_legacy", lambda: None)
    monkeypatch.setattr(config, "SCHEDULE_PLATFORM", "windows")
    with pytest.raises(SystemExit, match="SCHEDULE_PLATFORM"):
        cli.main(["schedule", "uninstall"])
    assert not webui.ENV_PATH.exists() and job.calls == []


def test_uninstall_on_windows_when_there_is_no_task(monkeypatch):
    monkeypatch.setattr(config, "SCHEDULE_PLATFORM", "windows")
    monkeypatch.setattr(schedule, "this_platform", lambda: "windows")

    def no_task(cmd, check=False, **kw):
        if check:
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "ERROR: The system cannot find the file specified.")
    monkeypatch.setattr(schedule.subprocess, "run", no_task)
    assert "JobCollector" in schedule.uninstall()


def test_page_has_the_choice_in_settings_and_setup():
    page = webui.PAGE.read_text(encoding="utf-8")
    for bit in ('<label for="auto">Automatic checks</label>', 'id="su-auto"', 'AUTO_CHECKS: $("auto").value',
                'AUTO_CHECKS: $("su-auto").value', 'id="co-when"'):
        assert bit in page
    assert page.count('value="boards"') == page.count('value="15min"') == page.count('value="off"') == 2
