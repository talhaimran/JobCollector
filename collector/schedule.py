"""Install the scheduled job: launchd on macOS, Task Scheduler on Windows. It wakes every TICK_MINUTES and runs
`collector run --due`, which checks only what is due (versions up to 0.2 ran everything every N hours instead).
What is due, and whether the job is installed at all, is the user's choice: AUTO_CHECKS.
`python -m collector schedule install | uninstall | status`. The platform comes from SCHEDULE_PLATFORM."""
import os
import re
import subprocess
import sys
from pathlib import Path

from . import config

LABEL, TASK = "com.jobcollector.collector", "JobCollector"
PLIST_TEMPLATE = config.ROOT / "launchd" / f"{LABEL}.plist"


def this_platform() -> str:
    return "windows" if os.name == "nt" else "mac" if sys.platform == "darwin" else sys.platform


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def mac_plist(root: Path) -> str:
    text = PLIST_TEMPLATE.read_text().replace("__ROOT__", str(root))
    return re.sub(r"(<key>StartInterval</key>\s*<integer>)\d+(</integer>)", rf"\g<1>{config.TICK_MINUTES * 60}\g<2>", text)


def windows_create(root: Path) -> list[str]:
    return ["schtasks", "/Create", "/F", "/TN", TASK, "/SC", "MINUTE", "/MO", str(config.TICK_MINUTES),
            # pythonw: no console window popping up every 15 minutes
            "/TR", f'"{root / ".venv" / "Scripts" / "pythonw.exe"}" "{root / "windows" / "run-collector.pyw"}"']


def installed_minutes() -> int | None:
    """The interval of the job installed on this computer, or None if there isn't one."""
    if this_platform() == "windows":
        r = subprocess.run(["schtasks", "/Query", "/TN", TASK, "/XML"], capture_output=True, text=True)
        m = re.search(r"<Interval>PT(?:(\d+)H)?(?:(\d+)M)?</Interval>", r.stdout)
        return int(m[1] or 0) * 60 + int(m[2] or 0) if m else None
    path = plist_path()
    m = re.search(r"<key>StartInterval</key>\s*<integer>(\d+)</integer>", path.read_text()) if path.exists() else None
    return int(m[1]) // 60 if m else None


def check_platform(want=None):
    want, have = want or config.SCHEDULE_PLATFORM, this_platform()
    if want != have:
        raise SystemExit(f"SCHEDULE_PLATFORM is '{want}' but this computer is '{have}'. "
                         f"Run this on the {want} computer, or change the setting.")


def install(platform=None) -> str:
    """Install or replace the scheduled job (same name, so never a second one)."""
    platform = platform or config.SCHEDULE_PLATFORM
    check_platform(platform)
    (config.ROOT / "logs").mkdir(exist_ok=True)
    if platform == "windows":
        subprocess.run(windows_create(config.ROOT), check=True, capture_output=True)
        return "Automatic checks are on."
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(mac_plist(config.ROOT))
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)  # fine if not loaded
    subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True, capture_output=True)
    return "Automatic checks are on. If one is due, it started now."


def uninstall() -> str:
    check_platform()
    if config.SCHEDULE_PLATFORM == "windows":
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK], check=installed_minutes() is not None,
                       capture_output=True, text=True)  # no task: nothing to remove
        return f"Removed Task Scheduler task '{TASK}'."
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    plist_path().unlink(missing_ok=True)
    return f"Removed launchd job {LABEL}."


def status() -> str:
    check_platform()
    if config.SCHEDULE_PLATFORM == "windows":
        r = subprocess.run(["schtasks", "/Query", "/TN", TASK, "/V", "/FO", "LIST"], capture_output=True, text=True)
    else:
        r = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], capture_output=True, text=True)
    return r.stdout.strip() or "Not installed."
