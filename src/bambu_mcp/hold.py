"""'Paused on purpose' flag shared by the MCP server and the bed guard.

When the server pauses a print because it looks failed, the bed guard must keep
the bed hot but must never press Resume. The flag lives in a file because the
two run in separate processes.
"""

from __future__ import annotations

import json
import time

from . import config

HOLD_FILE = config.DATA_DIR / "hold.json"
MAX_AGE_S = 48 * 3600  # a stale flag from a forgotten print stops counting


def set_hold(bed_target: float, reason: str) -> dict:
    rec = {"since": time.time(), "bed_target": bed_target, "reason": reason}
    HOLD_FILE.parent.mkdir(parents=True, exist_ok=True)
    HOLD_FILE.write_text(json.dumps(rec), encoding="utf-8")
    return rec


def get_hold() -> dict | None:
    try:
        rec = json.loads(HOLD_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if time.time() - rec.get("since", 0) > MAX_AGE_S:
        return None
    return rec


def clear_hold() -> None:
    try:
        HOLD_FILE.unlink()
    except FileNotFoundError:
        pass
