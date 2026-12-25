"""Bed-fault watchdog for the A1. Off unless the user switches it on in setup.

Some A1 printers drop the heatbed target to 0 mid-print (HMS "Heatbed temperature malfunction",
0300-8009) and pause. Setting the bed back to its target and pressing Resume at once lets the print
go on; the printer itself waits for the bed to reheat.

Runs continuously, reads Studio's Device tab every second during a print, and does that fix.
Guardrails:
- never acts after the print has finished or been cancelled (the target is legitimately 0 then);
- won't reheat if the bed reads well above its target;
- gives up and notifies after 3 recoveries within 10 minutes;
- while a print is paused on purpose (data/hold.json), keeps the bed warm but never presses Resume.

It also cancels and restarts a print stuck cleaning the nozzle tip (see stuckstart.py).

Usage: python -m bambu_mcp.bedguard [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from . import config, settings
from .hold import get_hold

EVENTS_FILE = config.DATA_DIR / "bedguard_events.jsonl"
HMS_TEXT = "Heatbed temperature malfunction"
MAX_RECOVERIES, WINDOW_S = 3, 600
COOLDOWN_S = 20
OVERHEAT_MARGIN = 15
STANDBY_DROP = 50  # nozzle target this far below printing target => paused
STANDBY_MAX = 100  # A1 nozzle standby target while paused is 90 C
RESUME_LABEL = "Resume Printing"  # the fault dialog's own resume button
BED_TRIES, BED_CONFIRM_S = 3, 8  # set the bed target until it reads back
POST_RESUME_S = 5  # then check it once more after resuming
BLIND_RESTART_S = 120  # can't attach to its own Studio window this long: restart that window
BLIND_RESTART_GAP_S = 600
TRACE_S = 60  # seconds of samples logged with each recovery


@dataclass
class Action:
    kind: Literal["none", "recover", "give_up"]
    bed_target: int = 0
    reason: str = ""


@dataclass
class Guard:
    expected_bed: float | None = None
    expected_nozzle: float | None = None
    recoveries: list[float] = field(default_factory=list)
    last_action: float = float("-inf")
    gave_up: bool = False
    job: str = ""
    recall: Any = None  # job -> bed target remembered from before a restart (recall_bed)

    def observe(self, s, fault_dialog: bool, now: float) -> Action:
        """Decide what to do for one status sample (`s` is a DeviceStatus)."""
        if not s.in_print:
            if not fault_dialog:
                self._reset()
            return Action("none")
        if s.job != self.job:
            self._reset()
            self.job = s.job
            if self.recall is not None:
                self.expected_bed = self.recall(s.job)
        if s.bed_target and s.bed_target > 0:
            self.expected_bed = s.bed_target
        if s.nozzle_target and s.nozzle_target >= 150 and not self.paused(s):
            self.expected_nozzle = s.nozzle_target

        # As recorded. Fault: stage "Printing", layer 26/30, bed target 0,
        # nozzle target -> 90 (standby). Normal finish: stage "" (blank), layer
        # 30/30, bed target 0 while percent still 97, then nozzle target 0.
        nozzle_on = bool(s.nozzle_target)  # 0 = print ended / cancelled
        target_dropped = (
            s.bed_target == 0
            and s.stage == "Printing"
            and s.layer is not None
            and s.total_layers is not None
            and s.layer < s.total_layers
        )
        fault = nozzle_on and (fault_dialog or target_dropped)
        if not fault or self.gave_up:
            return Action("none")
        if not self.expected_bed:
            # Faulted before the print's target ever showed.
            self.expected_bed = float(config.DEFAULT_BED_C)
        if now - self.last_action < COOLDOWN_S:
            return Action("none")
        if s.bed is not None and s.bed > self.expected_bed + OVERHEAT_MARGIN:
            self.gave_up = True
            return Action("give_up", reason=f"bed reads {s.bed:.0f} C, above the {self.expected_bed:.0f} C target")
        self.recoveries = [t for t in self.recoveries if now - t < WINDOW_S] + [now]
        if len(self.recoveries) > MAX_RECOVERIES:
            self.gave_up = True
            return Action("give_up", reason=f"bed fault repeated {len(self.recoveries)} times in {WINDOW_S // 60} min")
        self.last_action = now
        return Action("recover", bed_target=int(self.expected_bed))

    def paused(self, s) -> bool:
        # Standby (e.g. 90 C) means paused; 0 means the print ended, not paused.
        if not s.nozzle_target:
            return False
        if self.expected_nozzle:
            return s.nozzle_target < self.expected_nozzle - STANDBY_DROP
        # Never saw the print temperature (fault before layer 1): the A1's standby is 90 C.
        return s.nozzle_target <= STANDBY_MAX

    def _reset(self) -> None:
        self.expected_bed = self.expected_nozzle = None
        self.recoveries.clear()
        self.gave_up = False
        self.last_action = float("-inf")
        self.job = ""


# ---------------------------------------------------------------- runtime


def log_event(kind: str, **data) -> None:
    rec = {"time": datetime.now().isoformat(timespec="seconds"), "event": kind, **data}
    EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with EVENTS_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    print(json.dumps(rec), flush=True)


def toast(title: str, body: str) -> None:
    """Best-effort Windows notification. The texts go through the environment, never into the
    command: a print's name can come from a downloaded file and could hold quotes or code."""
    import os
    import subprocess

    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null;"
        "$t=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$x=$t.GetElementsByTagName('text');$x.Item(0).AppendChild($t.CreateTextNode($env:BAMBU_TOAST_TITLE))>$null;"
        "$x.Item(1).AppendChild($t.CreateTextNode($env:BAMBU_TOAST_BODY))>$null;"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Bambu Studio MCP').Show([Windows.UI.Notifications.ToastNotification]::new($t))"
    )
    env = {**os.environ, "BAMBU_TOAST_TITLE": title, "BAMBU_TOAST_BODY": body}
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps], creationflags=0x08000000, env=env)
    except OSError:
        pass


def trace_entry(s, fault_dialog: bool, now: float) -> list:
    """Compact status sample kept for the recovery log: [time, bed, bed target, nozzle target, layer, stage, dialog]."""
    return [datetime.fromtimestamp(now).strftime("%H:%M:%S"), s.bed, s.bed_target, s.nozzle_target, s.layer, s.stage, fault_dialog]


def ensure_bed(page, celsius: int) -> int:
    """Set the bed target and wait until the page reads it back; retry. Returns tries used (0 = never took).

    Pressing Resume straight after setting it, without checking, can leave the target at 0.
    """
    for attempt in range(1, BED_TRIES + 1):
        page.set_bed_target(celsius)
        deadline = time.time() + BED_CONFIRM_S
        while True:
            if page.read().bed_target == celsius:
                return attempt
            if time.time() >= deadline:
                break
            time.sleep(0.5)
    return 0


def recover(page, guard: Guard, action: Action, dry_run: bool, trace: list | None = None) -> None:
    from .studio_ui.device import DeviceStatus  # noqa: F401

    before = page.read()
    held = get_hold() is not None
    closed, resume_dialog = [], None
    for h, title, texts in page.dialogs():
        if any(HMS_TEXT in t for t in texts):
            closed.append(texts)
            if resume_dialog is None and not held and RESUME_LABEL in texts:
                resume_dialog = h  # pressed below, after the bed target is set
            elif not dry_run:
                page.close_dialog(h)
    bed_tries = 0 if dry_run else ensure_bed(page, action.bed_target)
    resumed = False
    # The dialog's own "Resume Printing" also works at layer 0 while homing, where the
    # Device tab doesn't show the print as paused.
    if resume_dialog is not None:
        resumed = dry_run or page.click_dialog_button(resume_dialog, RESUME_LABEL)
        if not resumed:
            page.close_dialog(resume_dialog)
    # Otherwise the printer pauses itself on this fault; resume only if it looks paused,
    # otherwise the same button would pause a running print. Never resume a
    # print that was paused on purpose.
    deadline = time.time() + (0 if held or resumed else 15)
    while time.time() < deadline:
        s = page.read()
        if guard.paused(s):
            if not dry_run:
                page.click_pause_resume()
            resumed = True
            break
        time.sleep(0.5)
    # Resuming can leave the target at 0, so check once the printer has moved on.
    reapplied = 0
    if resumed and not dry_run:
        time.sleep(POST_RESUME_S)
        if page.read().bed_target != action.bed_target:
            reapplied = ensure_bed(page, action.bed_target)
    after = page.read()
    log_event(
        "recovered",
        dry_run=dry_run,
        bed_target=action.bed_target,
        bed_tries=bed_tries,
        bed_reapplied=reapplied,
        resumed=resumed,
        layer=f"{before.layer}/{before.total_layers}",
        bed_before=before.bed,
        bed_target_before=before.bed_target,
        bed_target_after=after.bed_target,
        dialogs=closed,
        held=held,
        trace=trace or [],
    )
    toast("Bed fault fixed", f"Bed set back to {action.bed_target} C at layer {before.layer}/{before.total_layers}" + (", resumed" if resumed else ""))


AUTO_EVENTS = ("stuck_start", "auto_restart", "power_restart")


def handle_stuck_start(page, s, reason: str, dry_run: bool) -> None:
    """User's rule: a start stuck cleaning the nozzle gets cancelled and sent again (stuckstart.py)."""
    from .stuckstart import cancel_and_restart, close_fault_dialogs

    log_event("stuck_start", reason=reason, job=s.job, stage=s.stage, layer=f"{s.layer}/{s.total_layers}", dry_run=dry_run)
    if dry_run:
        return
    try:
        from .uilock import studio

        with studio("restarting a stuck print", wait_s=300):
            res = cancel_and_restart(s.job, reason)
    except Exception as e:  # noqa: BLE001 - report, keep the watchdog alive
        res = {"restarted": False, "error": repr(e)}
    try:
        close_fault_dialogs(page)  # the user's window shows the same box
    except Exception:  # noqa: BLE001
        pass
    log_event("auto_restart", job=s.job, **res)
    if res.get("restarted"):
        toast("Print restarted", f"{s.job}: stuck cleaning the nozzle, cancelled and sent again")
    else:
        toast("Stuck print: needs you", f"{s.job}: {res.get('why') or res.get('error') or 'restart failed'}")


def _bed_state_file():
    from . import config

    return config.DATA_DIR / "bedguard_bed.json"


def remember_bed(guard: "Guard") -> None:
    """Keep the print's bed target on disk, so a restarted guard still knows it."""
    if guard.job and guard.expected_bed:
        f = _bed_state_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"job": guard.job, "bed_target": guard.expected_bed}), encoding="utf-8")


def recall_bed(job: str) -> float | None:
    try:
        d = json.loads(_bed_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d.get("bed_target") if d.get("job") == job else None


def note_finished_makerworld(prev, s) -> None:
    """A MakerWorld print the server sent just finished: note it for the user's collection.

    Only a note (data/makerworld_pending.json); the MCP server adds it to the collection later
    through Studio (makerworld_collect_pending). No UI work here.
    """
    from .makerworld import finished_print, note_pending
    from .studio_ui.send import active_print

    if not settings.feature("collection"):
        return
    try:
        entry = finished_print(prev, s, active_print())
        if entry and note_pending(entry):
            log_event("makerworld_finished", **entry)
    except Exception as e:  # noqa: BLE001 - never let this stop the watchdog
        log_event("makerworld_note_failed", error=repr(e))


def recent_auto_events(hours: float = 12) -> list[dict]:
    """Stuck-start and automatic printer-restart events from the log, newest last (for get_status)."""
    cutoff = datetime.fromtimestamp(time.time() - hours * 3600).isoformat(timespec="seconds")
    out = []
    try:
        with EVENTS_FILE.open(encoding="utf-8") as f:
            for line in f:
                if '"stuck_start"' in line or '"auto_restart"' in line or '"power_restart"' in line:
                    rec = json.loads(line)
                    if rec.get("event") in AUTO_EVENTS and rec.get("time", "") >= cutoff:
                        out.append(rec)
    except (OSError, ValueError):
        pass
    return out[-6:]


_own_studio = None  # Popen of the Studio window this watchdog opened
_starts: list[float] = []  # when this watchdog started Studio
_last_wait = ""


def _log_wait(reason: str) -> None:
    """Log why Studio isn't being started, once per reason."""
    global _last_wait
    kind = reason.split(" (")[0].split(" s ago")[0]
    if kind != _last_wait:
        _last_wait = kind
        log_event("studio_wait", reason=reason)


def _server_window() -> frozenset[int]:
    """The MCP server's own Studio window: it restarts on demand, so don't rely on it."""
    try:
        pid = json.loads((config.DATA_DIR / "preview_window.json").read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError):
        return frozenset()
    return frozenset([pid]) if pid else frozenset()


def blind_restart_due(reason: str, blind_for: float, since_last_restart: float) -> bool:
    """Restart the guard's own Studio window? Only when it can't even find the Device tab
   , not when the tab is there but
    shows no temperatures (printer off), and at most once per BLIND_RESTART_GAP_S."""
    lost_tab = "Device tab loaded" in reason or "no main window" in reason
    return lost_tab and blind_for >= BLIND_RESTART_S and since_last_restart >= BLIND_RESTART_GAP_S


def restart_own_studio(reason: str) -> bool:
    """Close the Studio window this watchdog opened (never the user's); the loop opens a new one."""
    global _own_studio
    if _own_studio is None or _own_studio.poll() is not None:
        return False
    log_event("restart_studio", pid=_own_studio.pid, reason=reason)
    _own_studio.kill()
    _own_studio = None
    return True


def plug_is_on() -> bool | None:
    """With a smart plug set up, Studio is opened only while it's on (True without a plug)."""
    from . import power

    return power.plug_is_on()


def close_studio_when_off() -> None:
    """The plug is off: close the server's Studio windows (the guard's and the MCP server's).
    The user's own Studio windows are never closed."""
    global _own_studio
    from .studio_ui.preview import close_own_window

    if _own_studio is not None and _own_studio.poll() is None:
        log_event("closed_studio", pid=_own_studio.pid, reason="the printer's plug is off")
        _own_studio.kill()
    _own_studio = None
    pid = close_own_window()
    if pid:
        log_event("closed_studio", pid=pid, reason="the printer's plug is off (MCP server's window)")


def ensure_device_page():
    """Attach to a Studio window showing the Device tab; open our own if needed.

    Never switches tabs in a Studio window the user is using.
    """
    global _own_studio
    from .studio_ui.device import DevicePage, StudioNotReady, _click, studio_windows
    from .studio_ui.quiet import start_studio

    try:
        return _to_back(DevicePage(exclude=_server_window()))
    except StudioNotReady:
        pass
    if _own_studio is None or _own_studio.poll() is not None:
        # Never while the user updates Studio.
        from .studio_ui import updating as upd

        reason = upd.updating()
        if reason is None:
            on = plug_is_on()
            if on is not True:
                reason = "the printer's plug is off" if on is False else "Home Assistant can't say whether the plug is on"
        if reason is None and upd.too_many_starts(_starts, time.time()):
            reason = f"Studio was started {upd.MAX_STARTS} times in {upd.START_WINDOW_S // 60} min and keeps closing"
        if reason:  # run() logs it, once
            raise StudioNotReady(f"Not starting Bambu Studio: {reason}")
        _starts.append(time.time())
        _own_studio = start_studio([str(config.STUDIO_EXE)])
        log_event("opened_studio", pid=_own_studio.pid)
        time.sleep(45)  # startup + login
    wins = studio_windows(_own_studio.pid)
    if not wins:
        raise StudioNotReady(f"Studio pid {_own_studio.pid} has no main window yet")
    w = wins[0]
    tabs = [e for e in w.descendants(control_type="Pane") if e.element_info.name == " Device"]
    if tabs:
        _click(tabs[0].handle)
        time.sleep(8)
    return _to_back(DevicePage(pid=_own_studio.pid))


def _to_back(page):
    """Keep the bed guard's own Studio window behind the user's windows (not minimized: its web
    Control panel empties while minimized). The user's own Studio windows are left alone."""
    from .studio_ui.device import send_to_back

    if _own_studio is not None and page.pid == _own_studio.pid:
        send_to_back(page.window)
    return page


def run(dry_run: bool = False) -> None:
    from .studio_ui.device import StudioNotReady

    from .stuckstart import StartWatch

    guard, page, start_watch = Guard(recall=recall_bed), None, StartWatch()
    remembered = None
    prev_s = None  # last status, to notice a print finishing
    trace: deque = deque(maxlen=TRACE_S)  # ~1 sample/s while printing
    last_hold_fix = 0.0
    attached_pid = None
    blind_since: float | None = None  # when reading the printer started failing
    last_blind_restart = float("-inf")
    log_event("started", dry_run=dry_run)
    while True:
        try:
            if not settings.feature("bed_guard"):  # switched off in setup, or another printer chosen
                log_event("stopped", reason="switched off in setup")
                return
            if page is None:
                page = ensure_device_page()
                if page.pid != attached_pid:  # with the printer off it re-attaches every 15 s
                    attached_pid = page.pid
                    log_event("attached", pid=page.pid)
            s = page.read()
            blind_since = None
            note_finished_makerworld(prev_s, s)
            prev_s = s
            dialogs = page.dialogs()
            fault_dialog = any(any(HMS_TEXT in t for t in texts) for _, _, texts in dialogs)
            now = time.time()
            stuck = start_watch.observe(s, [t for _, _, texts in dialogs for t in texts], now)
            if stuck:
                handle_stuck_start(page, s, stuck, dry_run)
                page = None  # the print was cancelled and resent: attach afresh
                continue
            if s.in_print:
                trace.append(trace_entry(s, fault_dialog, now))
            hold = get_hold()
            if hold and s.in_print and s.nozzle_target and (s.bed_target or 0) < hold["bed_target"] and now - last_hold_fix > COOLDOWN_S:
                last_hold_fix = now
                if not dry_run:
                    page.set_bed_target(int(hold["bed_target"]))
                log_event("hold_bed", bed_target=hold["bed_target"], was=s.bed_target, layer=f"{s.layer}/{s.total_layers}")
            action = guard.observe(s, fault_dialog, now)
            if (guard.job, guard.expected_bed) != remembered:
                remember_bed(guard)
                remembered = (guard.job, guard.expected_bed)
            if action.kind == "recover":
                recover(page, guard, action, dry_run, list(trace))
            elif action.kind == "give_up":
                log_event("gave_up", reason=action.reason, layer=f"{s.layer}/{s.total_layers}", bed=s.bed)
                toast("Bed fault: needs you", action.reason)
            time.sleep(1 if s.in_print else 5)
        except StudioNotReady as e:
            # Log why it can't read the printer, once per reason: it went blind for two days
            # without a trace.
            _log_wait(f"blind: {e}")
            if plug_is_on() is False:
                close_studio_when_off()
            now = time.time()
            blind_since = blind_since or now
            if blind_restart_due(str(e), now - blind_since, now - last_blind_restart) and restart_own_studio(str(e)):
                last_blind_restart, blind_since = now, None
            page = None
            time.sleep(15)
        except Exception as e:  # keep the watchdog alive
            log_event("error", error=repr(e))
            page = None
            time.sleep(5)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bambu-bedguard", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="log what it would do without touching Studio")
    args = ap.parse_args(argv)
    run(args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
