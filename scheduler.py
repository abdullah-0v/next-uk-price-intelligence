import subprocess
import sys
from pathlib import Path

TASK_NAME = "NextUKPriceTracker"


def install_daily_schedule(time_hhmm: str, base_dir: Path) -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "Windows Task Scheduler is only supported on Windows."

    if getattr(sys, "frozen", False):
        cmd_target = f'"{sys.executable}" --scheduled'
    else:
        script_path = base_dir / "main.py"
        cmd_target = f'"{sys.executable}" "{script_path}" --scheduled'

    args = [
        "schtasks",
        "/Create",
        "/TN",
        TASK_NAME,
        "/TR",
        cmd_target,
        "/SC",
        "DAILY",
        "/ST",
        time_hhmm,
        "/F",
    ]
    res = subprocess.run(args, capture_output=True, text=True)
    if res.returncode == 0:
        return True, f"Scheduled daily run at {time_hhmm} (Local PC Time) under task '{TASK_NAME}'."
    return False, f"Failed to schedule task: {res.stderr.strip() or res.stdout.strip()}"


def remove_daily_schedule() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "Windows Task Scheduler is only supported on Windows."

    res = subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], capture_output=True, text=True)
    if res.returncode == 0:
        return True, f"Removed scheduled task '{TASK_NAME}'."
    return False, f"Could not remove task (may not exist): {res.stderr.strip()}"