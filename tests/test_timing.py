"""The 15-minute tick: each source is checked only when it's due (no network)."""
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from collector import config, db, pipeline, schedule, webui
from collector.normalize import is_due
from collector.settings import Settings, TargetCompany
from tests.test_webui import GOOD, call, server  # noqa: F401 (fixture)

NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
MIN = timedelta(minutes=1)


@pytest.mark.parametrize("ago, due", [(None, True), (0, False), (105, False), (116, True), (120, True), (-30, True)])
def test_is_due_with_slack_and_a_clock_that_moved_back(ago, due):
    last = None if ago is None else (NOW - ago * MIN).isoformat()
    assert is_due(last, 120, NOW) is due


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SCHEDULE_HOURS", 2.0)
    conn, calls = db.connect(tmp_path / "jobs.db"), []
    s = Settings(target_titles=["Project Manager"])

    def board(conn, s):
        calls.append("board")
        return []

    def tick(at, only_due=True, company=lambda *a: [], **kw):
        calls.clear()
        r = pipeline.run(s=s, conn=conn, now=at, only_due=only_due, boards={"randstad": board},
                         fetch_jobspy=lambda s: (calls.append("jobspy"), ([], {}, {}))[1],
                         fetch_company=lambda conn, s, c, now: (calls.append(c.name), (company(), {}))[1],
                         fetch_linkedin=lambda conn, s: {"jobs": [], "refreshed": {}, "found": 0, "errors": [], "skipped": "x"},
                         send=lambda *a: calls.append("mail"), **kw)
        return r, list(calls)
    db.kv_set(conn, "linkedin_last_sweep", NOW.isoformat())  # LinkedIn keeps its own wait: not due in these tests
    return conn, s, tick


def test_nothing_due_leaves_no_run_record(world):
    conn, s, tick = world
    assert tick(NOW)[1] == ["jobspy", "board"]
    r, calls = tick(NOW + 15 * MIN)
    assert r is None and calls == [] and len(db.last_runs(conn)) == 1


def test_companies_every_tick_and_boards_only_when_due(world):
    conn, s, tick = world
    s.target_companies = [TargetCompany("Acme", "greenhouse", "acme")]
    assert tick(NOW)[1] == ["jobspy", "board", "Acme"]
    assert tick(NOW + 15 * MIN)[1] == ["Acme"]
    assert tick(NOW + 120 * MIN)[1] == ["jobspy", "board", "Acme"]
    assert [r["quick"] for r in db.last_runs(conn)] == [0, 1, 0]


def test_run_now_checks_everything_and_restarts_the_boards_wait(world):
    conn, s, tick = world
    tick(NOW)
    assert tick(NOW + 15 * MIN, only_due=False)[1] == ["jobspy", "board"]
    assert tick(NOW + 120 * MIN)[0] is None  # the boards were read 105 minutes ago


def test_empty_email_is_not_sent_every_15_minutes(world, monkeypatch):
    conn, s, tick = world
    monkeypatch.setattr(config, "SEND_WHEN_EMPTY", True)
    s.target_companies = [TargetCompany("Acme", "greenhouse", "acme")]
    assert "mail" in tick(NOW)[1]
    assert "mail" not in tick(NOW + 15 * MIN)[1]


@pytest.mark.skipif(os.name == "nt", reason="the plist is built from Mac paths")
def test_mac_plist_ticks_every_15_minutes_and_asks_for_what_is_due():
    plist = schedule.mac_plist(Path("/x/proj"))
    assert "<string>/x/proj/.venv/bin/python</string>" in plist
    assert "<integer>900</integer>" in plist and "<string>--due</string>" in plist


def test_windows_command_ticks_every_15_minutes_without_a_console_window():
    cmd = schedule.windows_create(Path(r"C:\proj"))
    assert cmd[:4] == ["schtasks", "/Create", "/F", "/TN"]
    assert cmd[cmd.index("/SC") + 1] == "MINUTE" and cmd[cmd.index("/MO") + 1] == "15"
    assert "pythonw.exe" in cmd[-1] and cmd[-1].endswith('run-collector.pyw"')


def test_windows_runner_starts_the_app_from_any_folder(tmp_path):
    r = subprocess.run([sys.executable, str(config.ROOT / "windows" / "run-collector.pyw"), "--help"],
                       cwd=tmp_path, capture_output=True, text=True, env={**os.environ, "JOB_FOLDER": str(tmp_path)})
    assert r.returncode == 0 and "schedule" in r.stdout, r.stderr


@pytest.mark.parametrize("xml, minutes", [("<Interval>PT2H</Interval>", 120), ("<Interval>PT15M</Interval>", 15),
                                          ("<Interval>PT1H30M</Interval>", 90), ("", None)])
def test_installed_minutes_on_windows(monkeypatch, xml, minutes):
    monkeypatch.setattr(schedule, "this_platform", lambda: "windows")
    monkeypatch.setattr(schedule.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, xml, ""))
    assert schedule.installed_minutes() == minutes


@pytest.mark.parametrize("installed, hours, reinstalled", [
    (15, 3, False),     # the tick stays; the new hours are read from .env
    (120, 2, False),    # an older schedule is left alone when something else is saved
    (120, 3, True), (None, 2, True)])
def test_saving_reinstalls_only_when_needed(monkeypatch, installed, hours, reinstalled):
    calls = []
    monkeypatch.setattr(schedule, "this_platform", lambda: "mac")
    monkeypatch.setattr(schedule, "installed_minutes", lambda: installed)
    monkeypatch.setattr(schedule, "install", lambda p: calls.append(p) or "installed")
    webui.apply_schedule({"SCHEDULE_PLATFORM": "mac", "SCHEDULE_HOURS": hours})
    assert bool(calls) is reinstalled


def test_schedule_api_offers_the_upgrade_and_installs_it(server, monkeypatch):  # noqa: F811
    installed = [120]
    monkeypatch.setattr(schedule, "installed_minutes", lambda: installed[0])
    monkeypatch.setattr(schedule, "install", lambda p: installed.__setitem__(0, 15) or "on")
    assert call(server + "/api/schedule")[1] == {"minutes": 120, "old": True}
    assert call(server + "/api/schedule", {})[1] == {"minutes": 15, "old": False, "message": "on"}


def test_run_now_does_not_pass_off_a_quick_check_as_its_own(server, monkeypatch):  # noqa: F811
    conn = db.connect(config.DB_PATH)
    db.start_run(conn, NOW.isoformat(), [], quick=True)
    with db.run_lock(config.LOCK_PATH):
        code, r = call(server + "/api/run", {})
    assert code == 409 and "quick check" in r["error"]
