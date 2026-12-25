"""Stuck nozzle cleaning at the start of a print on the A1: cancel and restart it.

The A1 sometimes keeps "Cleaning nozzle tip" before the first layer for a long time, and eventually
pauses itself with HMS 1200-8016 "The extruder is not extruding normally". Cancelling and starting the
same print again on the same filament slot fixes it. Part of the bed guard, so off unless the user
switches that on in setup, where this is explained.

A start can clean for 17 minutes and still print fine, so "stuck" means 20 minutes in that stage, or
the 1200-8016 box, before layer 1.

How it restarts:
- a job this server sent (data/active_print.json names it): sent again from its job folder;
- anything else: printed again from the printer's own storage (studio_ui/storage.py), on the slot that
  was loaded. Single-filament prints only. Everything is checked BEFORE cancelling (the file is found,
  its Print dialog opens, one filament, the time agrees): if anything is unclear, nothing is cancelled
  and the user is told.

Guardrails:
- only before the first layer: nothing has been printed yet, so the plate is as it was at the start;
- at most MAX_RESTARTS per job within RESTART_WINDOW_H, then leave it and notify.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from . import config

STUCK_STAGE = "cleaning nozzle tip"
STUCK_S = 20 * 60
EXTRUDE_FAULT = ("1200-8016", "not extruding normally")
MAX_RESTARTS = 2
RESTART_WINDOW_H = 12
HISTORY_FILE = config.DATA_DIR / "stuck_restarts.json"


@dataclass
class StartWatch:
    job: str = ""
    since: float | None = None
    acted: bool = False

    def observe(self, s, dialog_texts: list[str], now: float) -> str | None:
        """Why this start looks stuck (time to cancel and restart), else None. `s` is a DeviceStatus."""
        if not s.in_print:
            self.job, self.since, self.acted = "", None, False
            return None
        if s.job != self.job:
            self.job, self.since, self.acted = s.job, None, False
        if self.acted or (s.layer or 0) > 0:
            return None
        if any(k in t for t in dialog_texts for k in EXTRUDE_FAULT):
            self.acted = True
            return "the printer reported HMS 1200-8016 (extruder not extruding normally) before the first layer"
        if s.stage.lower().startswith(STUCK_STAGE):
            if self.since is None:
                self.since = now
            if now - self.since >= STUCK_S:
                self.acted = True
                return f"cleaning the nozzle tip for {int((now - self.since) // 60)} min before the first layer"
        else:
            self.since = None
        return None


def close_fault_dialogs(page) -> int:
    """Close this Studio window's 1200-8016 boxes. Returns how many."""
    n = 0
    for h, _, texts in page.dialogs():
        if any(k in t for t in texts for k in EXTRUDE_FAULT):
            page.close_dialog(h)
            n += 1
    return n


# ---------------------------------------------------------------- restart limit


def _history() -> dict[str, list[float]]:
    try:
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _record_restart(job: str, now: float) -> int:
    hist = _history()
    cutoff = now - RESTART_WINDOW_H * 3600
    hist = {j: [t for t in ts if t >= cutoff] for j, ts in hist.items()}
    hist = {j: ts for j, ts in hist.items() if ts}
    hist.setdefault(job, []).append(now)
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(hist, indent=2), encoding="utf-8")
    return len(hist[job])


def restart_allowed(history: dict[str, list[float]], job: str, now: float) -> str | None:
    """None if the server may cancel and restart `job` now, else why not."""
    if not job or job == "N/A":
        return "the printer didn't report a job name"
    recent = [t for t in history.get(job, []) if t >= now - RESTART_WINDOW_H * 3600]
    if len(recent) >= MAX_RESTARTS:
        return f"already restarted {len(recent)} times in the last {RESTART_WINDOW_H} h"
    return None


def own_job(rec: dict | None, job: str) -> Path | None:
    """The job folder if `job` is one the server sliced and sent (can be sent again from it)."""
    if not rec or job not in (rec.get("job"), rec.get("printer_job")) or not rec.get("job_dir"):
        return None
    d = Path(rec["job_dir"])
    return d if (d / "job.json").exists() and (d / "sliced.3mf").exists() else None


def remaining_minutes(page) -> int | None:
    """The progress panel's remaining time, in minutes (before layer 1: the whole estimate)."""
    from .studio_ui.device import window_text
    from .studio_ui.storage import parse_minutes

    texts = [window_text(h) for h in page.progress]
    if "%" in texts and texts.index("%") + 1 < len(texts):
        return parse_minutes(texts[texts.index("%") + 1])
    return None


# ---------------------------------------------------------------- cancel + restart


def cancel_and_restart(job: str, reason: str) -> dict:
    """Cancel the current (stuck) start and start the same print again."""
    from .studio_ui.printer import device_page
    from .studio_ui.send import ACTIVE_FILE, AMS_SLOTS, active_print, send
    from .studio_ui.stop import press_stop, wait_ended

    now = time.time()
    why_not = restart_allowed(_history(), job, now)
    if why_not:
        return {"restarted": False, "cancelled": False, "why": why_not}

    rec = active_print()
    job_dir = own_job(rec, job)
    page = device_page()
    plan: dict = {"how": "sent again from its job folder" if job_dir else "printed again from the printer's storage"}
    if job_dir is None:
        # Everything is checked before anything is cancelled.
        from .studio_ui.storage import StorageError, check_card, read_loaded_slot

        slot = read_loaded_slot(page.pid)
        if slot not in AMS_SLOTS:
            return {"restarted": False, "cancelled": False, "why": f"couldn't tell which AMS slot the print uses (read: {slot})"}
        remaining = remaining_minutes(page)
        try:
            found = check_card(page.pid, job, remaining)
        except StorageError as e:
            return {"restarted": False, "cancelled": False, "why": str(e), "ams_slot": slot}
        plan.update(ams_slot=slot, file=found["card"].name, file_minutes=found["card"].minutes, remaining_min=remaining)
        page = device_page()  # check_card went to the Storage page and back

    dialogs, clicked = press_stop(page)
    page, end, stopped = wait_ended(page, 90)
    if not stopped:
        return {"restarted": False, "cancelled": False, "why": "the printer still reports the print after Stop", "confirm_dialogs": dialogs, **plan}
    close_fault_dialogs(page)  # else the restarted print would trigger at once
    n = _record_restart(job, now)
    time.sleep(15)  # let the printer settle before the new job

    if job_dir is not None:
        token = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))["confirm_token"]
        res = send(job_dir, token, ams_slot=rec.get("ams_slot", ""))
        new = json.loads(ACTIVE_FILE.read_text(encoding="utf-8"))
        new["auto_restarts"] = n
        new["first_sent_at"] = rec.get("first_sent_at", rec.get("sent_at"))
        ACTIVE_FILE.write_text(json.dumps(new, indent=2), encoding="utf-8")
    else:
        from .studio_ui.storage import print_card

        res = print_card(page.pid, found["page"], found["card"], plan["ams_slot"])
    return {
        "restarted": bool(res.get("printer_started")),
        "cancelled": True,
        "reason": reason,
        "clicked_in_dialog": clicked,
        "restart_number": n,
        "ams_slot": res.get("ams_slot"),
        "stage": res.get("stage"),
        **plan,
    }
