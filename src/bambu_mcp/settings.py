"""The user's own setup: printer, check results and switched-on extras, in <data>/settings.json.

Written by the setup pages, read by everything else. It is read again whenever the file changes,
so a change in setup reaches a server that is already running.
"""

from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "version": 1,
    "printer": {"model": "", "nozzle": "0.4", "plate": "", "process": "", "filament": ""},
    # What worked in the printer check, and what the user confirmed. Nothing here is assumed.
    "checks": {"status": False, "temps": False, "camera": False, "send": False},
    # Everything that acts by itself, or needs something extra, is off until the user turns it on.
    "features": {"plug": False, "auto_eject": False, "bed_guard": False, "collection": False},
    "collection_name": "",
    "plug": {"url": "", "entity": "", "token": ""},  # token: encrypted for this Windows user (secret.py)
    "calibration": {"printer": "", "plate_photos": "", "camera": ""},  # "", "done", "skipped", "approximate"
    "steps": {},
}

A1_ONLY = ("auto_eject", "bed_guard")


class SetupNeeded(RuntimeError):
    """Something has to be set in "Setup and calibration" first."""


class SettingsBroken(RuntimeError):
    pass


def home() -> Path:
    """The user's folder for settings, print jobs and photos.

    Not in AppData: programs started by the Microsoft Store build of Claude Desktop see a private copy
    of AppData, so the AI, the setup pages and the website would each get different settings.
    """
    return Path(os.environ.get("BAMBU_MCP_HOME") or Path.home() / "Bambu Studio MCP")


def data_dir() -> Path:
    return Path(os.environ.get("BAMBU_MCP_DATA_DIR") or home() / "data")


def path() -> Path:
    return data_dir() / "settings.json"


def merge(base: dict, patch: dict) -> dict:
    out = dict(base)
    for k, v in patch.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


_cache: tuple[tuple, dict] | None = None


def load() -> dict[str, Any]:
    global _cache
    p = path()
    try:
        st = p.stat()
    except OSError:
        return copy.deepcopy(DEFAULTS)
    key = (str(p), st.st_mtime_ns, st.st_size)
    if _cache is None or _cache[0] != key:
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                raise ValueError("not a settings file")
        except ValueError as e:
            raise SettingsBroken(f"The settings file {p} can't be read ({e}). Open Setup and calibration to repair it.") from None
        _cache = (key, merge(copy.deepcopy(DEFAULTS), raw))
    return copy.deepcopy(_cache[1])


def save(patch: dict[str, Any]) -> dict[str, Any]:
    """Merge `patch` into the settings. Unknown keys are kept."""
    new = merge(load(), patch)
    write_json(path(), new)
    return new


def repair() -> Path | None:
    """Put a broken settings file aside so setup can start again. Returns where it went."""
    try:
        load()
        return None
    except SettingsBroken:
        aside = path().with_name(f"settings-broken-{time.strftime('%Y%m%d-%H%M%S')}.json")
        path().replace(aside)
        return aside


def write_json(p: Path, data: Any) -> None:
    """Write through a temporary file, so a crash can't leave half a file behind."""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    for n in range(20):
        try:
            os.replace(tmp, p)
            return
        except PermissionError:  # another program is reading it this instant
            if n == 19:
                raise
            time.sleep(0.05)


def feature(name: str) -> bool:
    """Is an extra switched on (and possible on this printer)?"""
    s = load()
    if name in A1_ONLY and s["printer"]["model"] != "Bambu Lab A1":
        return False
    return bool(s["features"].get(name))


def check(name: str) -> bool:
    return bool(load()["checks"].get(name))


CHECK_TEXT = {
    "status": "reading the printer's status",
    "temps": "the temperatures",
    "camera": "the camera",
    "send": "the send window",
}


def require_check(name: str) -> None:
    """Refuse to act on something that hasn't been checked on this printer."""
    if not check(name):
        raise SetupNeeded(
            f"This is off until {CHECK_TEXT[name]} has been checked on this printer. Ask the user to open "
            "'Setup and calibration' from the Start menu and finish the Printer check step."
        )
