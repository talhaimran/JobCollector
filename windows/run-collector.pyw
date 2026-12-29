# Run by Task Scheduler through pythonw, which opens no window; set up with: .venv\Scripts\python -m collector schedule install
import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
os.chdir(root)
sys.path.insert(0, str(root))
if sys.stdout is None:  # pythonw has no output streams: keep crashes in a file, like the Mac schedule does
    (root / "logs").mkdir(exist_ok=True)
    sys.stdout = open(os.devnull, "w")
    sys.stderr = open(root / "logs" / "collector.err.log", "a", encoding="utf-8")

from collector.cli import main

main(sys.argv[1:] or ["run", "--due"])
