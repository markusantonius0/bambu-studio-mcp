"""Is the user updating Bambu Studio? Then nothing may start it.

Studio's updater closes Studio to replace its files; starting it again meanwhile breaks the update.
Before starting Studio, everything here asks `updating()` and waits while it answers.

An update is under way while a Bambu installer runs (the downloaded "Bambu_Studio_win-v*.exe",
any other Bambu setup, or NSIS's "Au_.exe" helper), for GRACE_S after one was last seen, and
for GRACE_S after Studio's own program file changed.
"""

from __future__ import annotations

import csv
import io
import subprocess
import time

from .. import config

GRACE_S = 180
STUDIO_PROCESS = "bambu-studio.exe"
NSIS_HELPERS = ("au_.exe", "un_a.exe")

_last_seen: float | None = None  # when an installer was last running (this process's view)


def installers(names: list[str]) -> list[str]:
    """The installer processes among running process names."""
    out = []
    for n in names:
        low = n.lower()
        if low == STUDIO_PROCESS:
            continue
        if low in NSIS_HELPERS or (low.startswith("bambu") and low.endswith(".exe")):
            out.append(n)
    return out


def update_reason(names: list[str], exe_mtime: float | None, now: float, last_seen: float | None) -> str | None:
    """Why Studio must not be started now, or None."""
    found = installers(names)
    if found:
        return f"Bambu Studio is being updated ({', '.join(found)} is running)"
    if last_seen is not None and now - last_seen < GRACE_S:
        return f"a Bambu Studio installer finished {int(now - last_seen)} s ago"
    if exe_mtime is not None and now - exe_mtime < GRACE_S:
        return f"Bambu Studio's program file changed {int(now - exe_mtime)} s ago"
    return None


def _process_names() -> list[str]:
    try:
        out = subprocess.run(
            ["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [row[0] for row in csv.reader(io.StringIO(out)) if row]


def updating() -> str | None:
    """Why Studio must not be started right now (an update is under way), or None."""
    global _last_seen
    names = _process_names()
    now = time.time()
    if installers(names):
        _last_seen = now
    try:
        mtime = config.STUDIO_EXE.stat().st_mtime
    except OSError:
        return "Bambu Studio's program file is missing (being replaced?)"
    return update_reason(names, mtime, now, _last_seen)


MAX_STARTS = 3
START_WINDOW_S = 600


def too_many_starts(starts: list[float], now: float) -> bool:
    """Studio started MAX_STARTS times within START_WINDOW_S and keeps going away: stop starting it
    for a while (an update or something else is closing it)."""
    return len([t for t in starts if now - t < START_WINDOW_S]) >= MAX_STARTS
