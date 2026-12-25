"""Send a sliced job to the printer through Studio's "Send print job" dialog.

Only ever called after the user said yes; `confirm_token` (a hash of the sliced 3MF, issued by
slice_model) ties that yes to this exact file.

The dialog (Studio 02.09): title "Send print job"; Static texts for the job name, time, grams,
printer, plate type and any error ("The printer is busy with another print job."). The switches
(Timelapse, Auto Bed Leveling, Flow Dynamics Calibration) are drawn, so their state is read from a
picture of the window: the selected half has a green frame. Newer printers have other switches;
one that can't be read is left as Studio has it. "Send" is disabled while the printer can't take a job.

The toolbar's main button has a mode, picked from the arrow left of it ("Print plate", "Send", ...).
"Send" mode opens "Send to Printer storage": it only uploads the file (works while another job
prints). Studio remembers the mode, so it's set back to "Print plate" afterwards.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import shutil
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

import numpy as np

from .. import config, imgio, settings
from ..capture import grab_window
from .device import _click, studio_windows, window_text
from .preview import own_window, show_tab

u = ctypes.windll.user32
ACTIVE_FILE = config.DATA_DIR / "active_print.json"
SWITCHES = {"bed_leveling": "Auto Bed Leveling", "timelapse": "Timelapse", "flow_calibration": "Flow Dynamics Calibration"}
# Words in the dialog that mean the print shouldn't be sent.
ERROR_WORDS = ("busy", "offline", "error", "not ", "fail", "mismatch", "please", "incompatib", "unsupported",
               "cannot", "can't", "unable", "different", "is full", "insufficient")


class SendError(RuntimeError):
    pass


def check_token(job_dir: Path, token: str) -> dict:
    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    actual = hashlib.sha256((job_dir / "sliced.3mf").read_bytes()).hexdigest()[:16]
    if not token or token != job.get("confirm_token") or token != actual:
        raise SendError("confirm_token doesn't match this job's sliced file. Show the user the summary and get a yes first.")
    return job


def _top_windows(pid: int) -> list[int]:
    out: list[int] = []
    p = wintypes.DWORD()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and u.IsWindowVisible(h):
            out.append(h)
        return True

    u.EnumWindows(cb, 0)
    return out


# ---------------------------------------------------------------- switches


def switch_state(img: np.ndarray, band: tuple[int, int], x_range: tuple[int, int]) -> str | None:
    """'on'/'off' for a drawn On|Off switch inside img[band, x_range], or None if not found.

    The switch has a light grey background; the selected half has a green frame.
    """
    y0, y1 = band
    x0, x1 = x_range
    reg = img[max(0, y0) : y1, max(0, x0) : x1].astype(int)
    if reg.size == 0:
        return None
    b, g, r = reg[..., 0], reg[..., 1], reg[..., 2]
    green = (g > 130) & (r < 100) & (g - r > 70) & (g - b > 40)
    grey = (abs(r - g) < 6) & (abs(g - b) < 6) & (r > 215) & (r < 248)
    gcols, scols = np.where(green.any(axis=0))[0], np.where(grey.sum(axis=0) > 3)[0]
    if len(gcols) < 5 or len(scols) < 5:
        return None
    mid = (scols.min() + scols.max()) / 2
    return "on" if gcols.mean() < mid else "off"


def _read_switches(dlg, img: np.ndarray) -> dict[str, dict]:
    dr = dlg.rectangle()
    items = [(e.element_info.name, e.rectangle(), e.element_info.control_type) for e in dlg.descendants()]
    labels = {n: r for n, r, t in items if t == "Text" and n in SWITCHES.values()}
    buttons = [r for n, r, t in items if t == "Button" and r.top > dr.top + 80]
    out = {}
    for name, lr in labels.items():
        row = [b for b in buttons if abs(b.top - lr.top) < 15 and b.left >= lr.right - 5]
        start = min(row, key=lambda b: b.left).right if row else lr.right
        nxt = [r.left for n, r in labels.items() if abs(r.top - lr.top) < 15 and r.left > lr.right]
        end = min(nxt) if nxt else dr.right
        band = (lr.top - dr.top - 20, lr.bottom - dr.top + 20)
        xr = (start - dr.left, end - dr.left)
        out[name] = {"state": switch_state(img, band, xr), "band": band, "x": xr}
    return out


def _click_screen(top: int, x: int, y: int) -> None:
    """Post a click at screen (x, y) to the deepest child window of `top` there."""
    best, area = top, None
    p = wintypes.DWORD()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        nonlocal best, area
        r = wintypes.RECT()
        u.GetWindowRect(h, ctypes.byref(r))
        if u.IsWindowVisible(h) and r.left <= x < r.right and r.top <= y < r.bottom:
            a = (r.right - r.left) * (r.bottom - r.top)
            if area is None or a < area:
                best, area = h, a
        return True

    u.EnumChildWindows(top, cb, 0)
    pt = wintypes.POINT(x, y)
    u.ScreenToClient(best, ctypes.byref(pt))
    lp = (pt.y << 16) | (pt.x & 0xFFFF)
    u.PostMessageW(best, 0x0201, 1, lp)
    time.sleep(0.05)
    u.PostMessageW(best, 0x0202, 0, lp)


def _fix_switches(dlg, hwnd: int, wanted: dict[str, str]) -> dict[str, str | None]:
    img = grab_window(hwnd)
    sw = _read_switches(dlg, img)
    dr = dlg.rectangle()
    for name, s in sw.items():
        if name in wanted and s["state"] is not None and s["state"] != wanted[name]:
            # The grey switch spans its two halves; click the centre of the wanted half.
            reg = img[s["band"][0] : s["band"][1], s["x"][0] : s["x"][1]].astype(int)
            grey = (abs(reg[..., 0] - reg[..., 1]) < 6) & (reg[..., 0] > 215) & (reg[..., 0] < 248)
            cols, rows = np.where(grey.sum(axis=0) > 3)[0], np.where(grey.sum(axis=1) > 3)[0]
            x_l, x_r = cols.min(), cols.max()
            x = (x_l + (x_r - x_l) * (0.25 if wanted[name] == "on" else 0.75)) + s["x"][0] + dr.left
            y = (rows.min() + rows.max()) / 2 + s["band"][0] + dr.top
            _click_screen(hwnd, int(x), int(y))
            time.sleep(1)
    img = grab_window(hwnd)
    return {n: s["state"] for n, s in _read_switches(dlg, img).items()}


def _is_by_object_timelapse_note(text: str) -> bool:
    """Studio's note on open-frame printers for a print-by-object job:
    "The current printer does not support timelapse in Instant Mode when printing By-Object."
    Studio then greys the Timelapse switch out with Off selected, so no timelapse is recorded."""
    t = " ".join(text.lower().split())
    return "does not support timelapse" in t and "by-object" in t


def dialog_problems(send_enabled: bool, errors: list[str], switches: dict[str, str | None], wanted: dict[str, str]) -> list[str]:
    """What stops the send, from what the dialog shows. Empty list: OK to click Send.

    Only the switches asked for (`wanted`) matter; the others stay as Studio has them. One allowance:
    on a print-by-object job some printers can't record a timelapse, Studio says so and greys the
    switch out (read as None). That note isn't an error, and the greyed switch counts as "off".
    """
    by_object_no_timelapse = any(_is_by_object_timelapse_note(e) for e in errors)
    problems = [] if send_enabled else ["Send is disabled"]
    problems += [e for e in errors if not _is_by_object_timelapse_note(e)]
    for n, want in wanted.items():
        v = switches.get(n)
        if v == want:
            continue
        if n == "Timelapse" and v is None and want == "off" and by_object_no_timelapse:
            continue
        if n not in switches:
            problems.append(f"the dialog has no '{n}' switch, so it can't be set to {want}")
        else:
            problems.append(f"{n} is {v or 'unreadable'}, wanted {want}")
    return problems


def wanted_switches(bed_leveling: str = "studio", timelapse: str = "studio", flow_calibration: str = "studio") -> dict[str, str]:
    """The switches to set. "studio" leaves one as it is."""
    asked = {"bed_leveling": bed_leveling, "timelapse": timelapse, "flow_calibration": flow_calibration}
    for k, v in asked.items():
        if v not in ("studio", "on", "off"):
            raise SendError(f"{k} must be studio, on or off, not {v!r}")
    return {SWITCHES[k]: v for k, v in asked.items() if v != "studio"}


# ---------------------------------------------------------------- toolbar mode

MODES = ("Print plate", "Print all", "Send", "Send all", "Export plate sliced file", "Export all sliced file")


def _main_button(pid: int):
    from pywinauto import Desktop

    w = Desktop(backend="uia").window(handle=studio_windows(pid)[0].handle)
    wr = w.rectangle()
    btns = [e for e in w.descendants(control_type="Pane") if e.element_info.name in MODES and e.rectangle().top < wr.top + 250]
    if not btns:
        raise SendError("Studio's print/send button wasn't found (is the Preview tab showing?)")
    return btns[0]


def select_mode(pid: int, mode: str) -> None:
    """Set the toolbar's main button to `mode` via its dropdown."""
    from pywinauto import Desktop

    btn = _main_button(pid)
    if btn.element_info.name == mode:
        return
    r = btn.rectangle()
    arrow = [c for c in btn.parent().children() if not c.element_info.name and c.rectangle().right <= r.left + 5]
    if not arrow:
        raise SendError("The print button's dropdown arrow wasn't found")
    before = set(_top_windows(pid))
    _click(arrow[0].handle)
    item = None
    for _ in range(10):
        time.sleep(0.5)
        for h in _top_windows(pid):
            if h not in before:
                found = [e for e in Desktop(backend="uia").window(handle=h).descendants() if e.element_info.name == mode]
                if found:
                    item = found[0]
        if item:
            break
    if item is None:
        raise SendError(f"'{mode}' isn't in the print button's menu")
    _click(item.handle)
    time.sleep(1.5)
    if _main_button(pid).element_info.name != mode:
        raise SendError(f"Couldn't switch the print button to '{mode}'")


def _open_dialog(pid: int, title: str):
    from pywinauto import Desktop

    before = set(_top_windows(pid))
    _click(_main_button(pid).handle)
    for _ in range(30):
        time.sleep(1)
        new = [h for h in _top_windows(pid) if h not in before and window_text(h) == title]
        if new:
            return new[0], Desktop(backend="uia").window(handle=new[0])
    raise SendError(f"The '{title}' dialog didn't open")


def _dialog_texts(dlg) -> list[str]:
    return [e.element_info.name for e in dlg.descendants(control_type="Text") if e.element_info.name]


# ---------------------------------------------------------------- AMS slot

AMS_SLOTS = ("A1", "A2", "A3", "A4")


def filament_boxes(dlg) -> list:
    """The send dialog's filament boxes (one per filament the job uses).

    About 70x55 px when sending a sliced job, 150x117 when printing from the
    printer's storage; the row around them is much wider.
    """
    label = next((e for e in dlg.descendants(control_type="Text") if e.element_info.name == "Filament"), None)
    if label is None:
        raise SendError("The send dialog's Filament section wasn't found")
    lt = label.rectangle().bottom
    return [
        e for e in dlg.descendants(control_type="Pane")
        if lt < e.rectangle().top < lt + 120 and 50 <= e.rectangle().width() <= 180 and 40 <= e.rectangle().height() <= 140
    ]


def _select_slot(pid: int, dlg, slot: str) -> None:
    """Pick the AMS slot for a single-filament job in the "Send print job" dialog.

    The filament box (under "Filament") opens a popup with the unit's four slot
    panes in a row (A1..A4, left to right) above an "External" row; the panes
    have no names, so they're picked by position. With any other number of slots
    the position says nothing certain, so Studio's own choice has to do.
    """
    from pywinauto import Desktop

    if slot not in AMS_SLOTS:
        raise SendError(f"ams_slot must be one of {AMS_SLOTS}, not {slot!r}")
    boxes = filament_boxes(dlg)
    if len(boxes) != 1:
        raise SendError(f"Choosing a slot only works for single-filament jobs; found {len(boxes)} filament boxes")
    main = studio_windows(pid)[0].handle
    before = set(_top_windows(pid))
    _click(boxes[0].handle)
    popup = None
    for i in range(10):
        time.sleep(0.5)
        for h in _top_windows(pid):
            # A picker closed earlier can come back as the same window, so after a
            # moment any visible picker counts, not only new windows.
            if h in (main, dlg.handle) or (h in before and i < 4):
                continue
            w = Desktop(backend="uia").window(handle=h)
            if any(e.element_info.name == "AMS" for e in w.descendants(control_type="Text")):
                popup = w
        if popup:
            break
    if popup is None:
        raise SendError("The filament slot picker didn't open")
    ext = next((e for e in popup.descendants(control_type="Text") if e.element_info.name == "External"), None)
    ext_top = ext.rectangle().top if ext else 10**6
    # Slot panes: ~50x60 px from a sliced-job send, 108x135 from a storage print.
    panes = sorted(
        (e for e in popup.descendants(control_type="Pane")
         if 40 <= e.rectangle().width() <= 130 and 50 <= e.rectangle().height() <= 150 and e.rectangle().bottom < ext_top),
        key=lambda e: e.rectangle().left,
    )
    if len(panes) != len(AMS_SLOTS):
        u.PostMessageW(popup.handle, 0x10, 0, 0)
        raise SendError(
            f"A slot can only be picked by name with one four-slot unit; the picker shows {len(panes)}. "
            "Leave ams_slot empty to use Bambu Studio's own choice, or let the user pick it in Studio.")
    _click(panes[AMS_SLOTS.index(slot)].handle)
    time.sleep(1.5)
    if u.IsWindowVisible(popup.handle):
        u.PostMessageW(popup.handle, 0x10, 0, 0)
        raise SendError(f"Clicking slot {slot} didn't close the picker")


# ---------------------------------------------------------------- send


def _prepare(job_dir: Path, token: str) -> tuple[dict, int]:
    job = check_token(job_dir, token)
    named = job_dir / f"{job_dir.name}.3mf"  # the printer shows this name
    if not named.exists():
        shutil.copyfile(job_dir / "sliced.3mf", named)
    return job, own_window(named)


def upload(job_dir: Path, token: str) -> dict:
    """Upload the sliced job to the printer's storage without starting it."""
    job, pid = _prepare(job_dir, token)
    show_tab(pid, "Preview")
    select_mode(pid, "Send")
    try:
        hwnd, dlg = _open_dialog(pid, "Send to Printer storage")
        send_btn = None
        for _ in range(20):
            time.sleep(1)
            send_btn = next((e for e in dlg.descendants() if e.element_info.name == "Send"), None)
            if send_btn is not None and send_btn.is_enabled():
                break
        shot = grab_window(hwnd)
        if shot is not None:
            imgio.write(job_dir / "upload_dialog.png", shot)
        if send_btn is None or not send_btn.is_enabled():
            texts = _dialog_texts(dlg)
            u.PostMessageW(hwnd, 0x10, 0, 0)
            raise SendError(f"Not uploaded: Send is disabled. Dialog says: {texts}")
        _click(send_btn.handle)
        seen: list[str] = []
        for _ in range(300):
            time.sleep(1)
            if not u.IsWindow(hwnd) or not u.IsWindowVisible(hwnd):
                break
            try:
                for t in _dialog_texts(dlg):
                    if t not in seen:
                        seen.append(t)
            except Exception:  # dialog closing under us
                break
        else:
            raise SendError(f"The upload dialog was still open after 5 min. It showed: {seen}")
        ok = any("successfully sent" in x.lower() for x in seen)
        if not ok:
            raise SendError(f"Upload didn't report success. The dialog showed: {seen}")
        # The user may start it from the printer later; check_print matches it by name + layers.
        settings.write_json(ACTIVE_FILE, {
            "job": job_dir.name, "job_dir": str(job_dir), "sent_at": datetime.now().isoformat(timespec="seconds"),
            "time_s": job.get("time_s"), "layers": job.get("layers"), "started_by": "user (uploaded only)",
            "eject": job.get("eject"),
        })
        return {"uploaded": True, "started": False, "file": f"{job_dir.name}.3mf", "dialog_texts": seen, "time_s": job.get("time_s")}
    finally:
        try:
            select_mode(pid, "Print plate")
        except SendError:
            pass


def _shown_machine(job: dict) -> str:
    return (job.get("settings_used") or {}).get("machine") or ""


def wrong_printer(job: dict) -> str | None:
    """Why this job doesn't belong on the chosen printer, or None."""
    machine = _shown_machine(job)
    if machine and machine != config.DEFAULT_MACHINE:
        return f"This job was sliced for '{machine}', but the chosen printer is '{config.DEFAULT_MACHINE}'. Slice it again."
    return None


def send(job_dir: Path, token: str, bed_leveling: str = "studio", ams_slot: str = "",
         timelapse: str = "studio", flow_calibration: str = "studio") -> dict:
    """bed_leveling, timelapse, flow_calibration: "studio" (leave as it is), "on" or "off".
    ams_slot: "" keeps Studio's own mapping; "A1".."A4" picks that slot (single-filament jobs)."""
    from .printer import device_page

    settings.require_check("status")
    settings.require_check("send")
    wanted = wanted_switches(bed_leveling, timelapse, flow_calibration)
    why = wrong_printer(check_token(job_dir, token))
    if why:
        raise SendError(why)
    job, pid = _prepare(job_dir, token)
    page = device_page()
    s = page.read()
    if s.in_print:
        raise SendError(f"The printer is busy: {s.stage} {s.layer}/{s.total_layers} of '{s.job}'.")

    show_tab(pid, "Preview")
    select_mode(pid, "Print plate")
    reaches = eject_reaches_printer(pid, job)
    before = set(_top_windows(pid))
    hwnd, dlg = _open_dialog(pid, "Send print job")
    res = drive_dialog(pid, hwnd, dlg, before, job_dir / "send_dialog.png", wanted, ams_slot)
    started = res.pop("started")
    active = active_record(job_dir, res["sent_at"], ams_slot)
    if started is not None and started.job and started.job != job_dir.name:
        active["printer_job"] = started.job  # e.g. a MakerWorld project prints under its own title
    settings.write_json(ACTIVE_FILE, active)
    return {
        **res,
        "printer_job_name": started.job if started else None,
        **active,
        **({"eject_check": reaches} if reaches else {}),
    }


def look_at_dialog(job_dir: Path) -> dict:
    """Open the send window for a sliced job, read it, and close it without sending (the printer check)."""
    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    _, pid = _prepare(job_dir, job["confirm_token"])
    show_tab(pid, "Preview")
    select_mode(pid, "Print plate")
    hwnd, dlg = _open_dialog(pid, "Send print job")
    try:
        btn, errors = _wait_dialog(dlg)
        switches = {n: s["state"] for n, s in _read_switches(dlg, grab_window(hwnd)).items()}
        shot = grab_window(hwnd)
        path = imgio.write(config.DATA_DIR / "frames" / "send_window_check.png", shot) if shot is not None else None
        texts = _dialog_texts(dlg)
    finally:
        u.PostMessageW(hwnd, 0x10, 0, 0)  # close without sending
    return {"can_send": btn is not None and btn.is_enabled(), "send_button": btn is not None, "errors": errors,
            "switches": switches, "texts": texts, "picture": str(path) if path else None}


def eject_reaches_printer(pid: int, job: dict) -> str | None:
    """What to say about the eject in the G-code Studio is about to send. None if the job has no eject."""
    import tempfile

    from ..eject import in_studio_copy

    if not (job.get("eject") or {}).get("added"):
        return None
    try:
        found = in_studio_copy(pid, Path(tempfile.gettempdir()))
    except OSError:
        found = None
    if found is None:
        return "Couldn't check that the eject is in the file Studio sent. Tell the user to expect the part may stay on the bed."
    if not found:
        return "Studio sliced the job again, so the eject is NOT in what was sent: the part stays on the bed. Tell the user."
    return "The eject is in the file Studio sent."


def active_record(job_dir: Path, sent_at: str, ams_slot: str) -> dict:
    """What data/active_print.json holds for a print the server sent."""
    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    rec = {
        "job": job_dir.name,
        "job_dir": str(job_dir),
        "sent_at": sent_at,
        "time_s": job.get("time_s"),
        "layers": job.get("layers"),
        "ams_slot": ams_slot,  # a restart (stuckstart.py) uses the same slot
    }
    if job.get("eject"):
        rec["eject"] = job["eject"]  # so checks near the end expect the part to be pushed off
    if job.get("makerworld"):
        rec["makerworld"] = job["makerworld"]  # for the user's collection, if that's switched on
    return rec


def _wait_dialog(dlg):
    """Wait for Studio to check the printer and enable Send (or show an error). (button, error texts)"""
    send_btn, errors = None, []
    for _ in range(20):
        time.sleep(1)
        items = dlg.descendants()
        send_btn = next((e for e in items if e.element_info.name == "Send"), None)
        errors = [
            e.element_info.name for e in items
            if e.element_info.control_type == "Text" and any(k in e.element_info.name.lower() for k in ERROR_WORDS)
        ]
        if send_btn is not None and send_btn.is_enabled():
            break
    return send_btn, errors


def drive_dialog(pid: int, hwnd: int, dlg, before: set[int], shot_path: Path, wanted: dict[str, str], ams_slot: str = "") -> dict:
    """Finish an open "Send print job" dialog: slot, switches, Send, then wait for the printer to start.

    Shared by send() and printing from the printer's storage (storage.py).
    Closes the dialog without sending if anything is off.
    """
    from .printer import device_page

    send_btn, errors = _wait_dialog(dlg)
    if ams_slot:
        try:
            _select_slot(pid, dlg, ams_slot)
        except SendError:
            u.PostMessageW(hwnd, 0x10, 0, 0)  # close without sending
            raise
    switches = _fix_switches(dlg, hwnd, wanted)
    shot = grab_window(hwnd)
    if shot is not None:
        imgio.write(shot_path, shot)

    problems = dialog_problems(send_btn is not None and send_btn.is_enabled(), errors, switches, wanted)
    if problems:
        u.PostMessageW(hwnd, 0x10, 0, 0)  # close without sending
        raise SendError("Not sent: " + "; ".join(problems) + f". Dialog screenshot: {shot_path}")

    _click(send_btn.handle)
    sent_at = datetime.now()
    popups: list[str] = []
    for _ in range(180):
        time.sleep(1)
        if not u.IsWindow(hwnd) or not u.IsWindowVisible(hwnd):
            break
        for h in _top_windows(pid):
            if h not in before and h != hwnd:
                t = window_text(h)
                if t and t not in popups:
                    popups.append(t)
    else:
        raise SendError(f"The send dialog was still open after 3 min. Other windows: {popups}")

    # Confirm the printer took it.
    # Look the page up again each round: the progress panel's controls change
    # once a job loads, and a page found while idle kept reading the idle ones
    #.
    started, s = None, None
    deadline = time.time() + 180
    while time.time() < deadline:
        s = device_page().read()
        if s.in_print or (s.stage and s.stage.lower() not in ("", "idle", "finish", "finished")):
            started = s
            break
        time.sleep(3)
    return {
        "ams_slot": ams_slot or "Studio's own mapping",
        "sent": True,
        "sent_at": sent_at.isoformat(timespec="seconds"),
        "printer_started": started is not None,
        "stage": started.stage if started else (s.stage if s else None),
        "started": started,
        "switches": switches,
        "left_as_studio_has_it": [n for n in switches if n not in wanted],
        "popups": popups,
        "dialog_screenshot": str(shot_path),
    }


def active_print() -> dict | None:
    try:
        return json.loads(ACTIVE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
