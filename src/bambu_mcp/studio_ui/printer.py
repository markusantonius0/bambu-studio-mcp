"""Printer status, camera and controls through the Device tab of the server's own Studio window.

Pause/resume share one toggle button, so every click is preceded by a status
read that says which state the printer is in, and followed by a read that
confirms the change.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .. import imgio, settings
from ..capture import grab_window  # sets DPI awareness before any UIA call
from ..hold import clear_hold, get_hold, set_hold
from .device import DevicePage, DeviceStatus, StudioNotReady, _click, studio_windows, window_text
from .preview import own_window, show_tab

FRAME_WIDTH = 1280  # camera frames are normalized to this width
STANDBY_MAX = 100  # a nozzle target this low during a print means it's paused (the A1 uses 90 C)


# ---------------------------------------------------------------- page


def device_page(timeout_s: float = 60) -> DevicePage:
    """The Device tab of the server's own Studio window. A minimized window is shown behind the
    user's windows first (its web Control panel is empty while minimized); the server's tools
    keep it at the back afterwards (server._tucked)."""
    from .. import power, printers
    from .device import show_behind

    printers.current()  # says so if none is chosen, before Studio is opened
    on = power.plug_is_on()
    if on is not True:  # with a smart plug set up: only while it's on
        why = "is switched off" if on is False else "may be off (Home Assistant can't tell)"
        raise StudioNotReady(f"The printer {why}, so Bambu Studio isn't opened: printer_power('on') first")
    pid = own_window()
    wins = studio_windows(pid)
    if wins and show_behind(wins[0].handle):
        time.sleep(2)
    show_tab(pid, "Device", settle_s=2)
    deadline = time.time() + timeout_s
    while True:
        try:
            page = DevicePage(pid=pid)
            page.read()  # the Control panel fills in a moment after the window is shown
            return page
        except StudioNotReady:
            if time.time() > deadline:
                raise
            show_device_section(pid, "Status")  # e.g. left on Storage
            time.sleep(2)


def show_device_section(pid: int, name: str) -> bool:
    """Click a Device tab side-bar entry (Status / Storage / Update / Assistant (HMS))."""
    from pywinauto import Desktop

    from .device import _click, studio_windows

    w = Desktop(backend="uia").window(handle=studio_windows(pid)[0].handle)
    wr = w.rectangle()
    hits = [e for e in w.descendants() if e.element_info.name == name and e.rectangle().left - wr.left < 400]
    if not hits:
        return False
    _click(hits[0].handle)
    return True


# ---------------------------------------------------------------- status


def is_paused(s: DeviceStatus) -> bool:
    if not s.in_print:
        return False
    if s.stage.lower().startswith("pause"):
        return True
    # Studio's stage text can lag; standby nozzle target means paused (0 = print ended).
    # also mid filament change: a bed fault at layer 0 paused it there
    return s.stage in ("Printing", "Changing filament") and bool(s.nozzle_target) and s.nozzle_target <= STANDBY_MAX


def status(page: DevicePage | None = None) -> dict:
    page = page or device_page()
    s = page.read()
    texts = [window_text(h) for h in page.progress]
    d = {
        "state": "paused" if is_paused(s) else ("printing" if s.in_print else (s.stage or "idle")),
        "stage": s.stage,
        "job": s.job,
        "layer": s.layer,
        "total_layers": s.total_layers,
        "percent": s.percent,
        "file": texts[4] if len(texts) > 4 and "%" in texts and texts.index("%") == 6 else None,
        "remaining": texts[texts.index("%") + 1] if "%" in texts and texts.index("%") + 1 < len(texts) else None,
        "finish_time": next((x for x in texts if x.startswith(("Estimated finish", "Finished"))), None),
        "nozzle": s.nozzle,
        "nozzle_target": s.nozzle_target,
        "bed": s.bed,
        "bed_target": s.bed_target,
        **({"nozzles": [{"now": n, "target": t} for n, t in s.nozzles]} if len(s.nozzles) > 1 else {}),
        **({} if s.temps_ok else {"temps_note": "The temperatures on the Device tab don't fit the chosen printer model, so they aren't shown."}),
        "messages": [{"title": t, "texts": x[:4]} for _, t, x in page.dialogs()],
    }
    hold = get_hold()
    if hold:
        d["hold"] = hold
    if settings.feature("auto_eject"):
        from ..eject import ejecting
        from .send import active_print

        active = active_print() or {}
        if s.job in (active.get("job"), active.get("printer_job")) and ejecting(s, active.get("eject")):
            d["auto_eject"] = (
                "The print is done. The bed is cooling, then the part gets pushed off the front, so a part that "
                "moves or is gone is expected: don't pause for it. Nothing may be in front of the printer."
            )
    if settings.feature("collection"):
        from ..makerworld import pending, track

        track(s)
        waiting = pending()
        if waiting:
            d["makerworld_to_collect"] = len(waiting)
            if not s.in_print:
                d["makerworld_hint"] = "Call makerworld_collect_pending() to add finished MakerWorld prints to the user's collection."
    if settings.feature("bed_guard") or settings.feature("plug"):
        from ..bedguard import recent_auto_events

        auto = recent_auto_events()
        if auto:
            d["auto_actions"] = [{k: v for k, v in e.items() if k not in ("confirm_dialogs",)} for e in auto]
    return d


# ---------------------------------------------------------------- camera


def _media(page: DevicePage):
    from pywinauto import Desktop

    w = Desktop(backend="uia").window(handle=page.window)
    mp = w.child_window(title="MediaPlayCtrl", control_type="Pane").wrapper_object()
    r = mp.rectangle()
    video = [c for c in mp.parent().children() if c.rectangle().bottom == r.top and c.rectangle().left == r.left]
    if not video:
        raise RuntimeError("Camera view not found on the Device tab")
    return w, mp, video[0]


def _camera_text(mp) -> str:
    return " | ".join(d.element_info.name for d in mp.descendants() if d.element_info.name)


def _trim(img: np.ndarray) -> np.ndarray:
    """Drop the black bars around the video."""
    bright = img.max(axis=2) > 8  # bars are pure black; a dark scene still has noise
    cols, rows = np.where(bright.any(axis=0))[0], np.where(bright.any(axis=1))[0]
    if len(cols) < 10 or len(rows) < 10:
        return img
    return img[rows[0] : rows[-1] + 1, cols[0] : cols[-1] + 1]


DARK_MEAN = 50  # mean grey level below which a frame counts as too dark
last_frame_info: dict = {}


class CameraMalfunction(RuntimeError):
    """The camera view says 'Printer camera is malfunctioning'."""


def camera_frame(page: DevicePage | None = None, timeout_s: float = 45, light: bool = True) -> np.ndarray:
    """Current camera image (BGR, FRAME_WIDTH wide). Starts the live view if needed.

    If the frame is too dark and `light`, switches the printer lamp on, waits for
    the camera's exposure to settle, takes the shot and switches the lamp off
    again (only if it was off before; the rule).
    """
    page = page or device_page()
    info: dict = {}
    try:
        img = _frame(page, timeout_s)
    except CameraMalfunction as e:
        # Only a restart clears this. With a smart plug set up the server may do that by itself, only
        # when the printer is idle and at most once an hour (power.restart checks both).
        from .. import power

        if not power.configured():
            raise RuntimeError(f"{e} Ask the user to switch the printer off and on again when nothing is printing.") from None
        try:
            res = power.restart(f"camera: {e}".split(". ")[0], automatic=True)
        except power.PowerError as pe:
            raise RuntimeError(f"{e} Restarting the printer through Home Assistant failed: {pe}") from None
        if not res.get("ok"):
            raise RuntimeError(f"{e} Not restarted automatically: {res['refused']} Tell the user.") from None
        page = device_page()
        img = _frame(page, timeout_s)
        info["auto_restart"] = res.get("tell_user")
    info.update(brightness=_brightness(img), lamp="not needed")
    if info["brightness"] < DARK_MEAN and light:
        if not page.has_lamp():
            info["lamp"] = "this printer shows no lamp button"
        elif lamp_is_on(page):
            info["lamp"] = "was already on"
        else:
            set_lamp(page, True)
            try:
                img = _settled_frame(page, timeout_s)
            finally:
                set_lamp(page, False)
            info.update(lamp="switched on for this shot, then off again", brightness=_brightness(img))
    last_frame_info.clear()
    last_frame_info.update(info)
    return img


def _brightness(img: np.ndarray) -> float:
    return round(float(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).mean()), 1)


def _settled_frame(page: DevicePage, timeout_s: float, max_wait_s: float = 25) -> np.ndarray:
    """After the lamp comes on: it takes a few seconds to show and longer for
    auto exposure to settle, so wait until brightness stops changing."""
    time.sleep(3)
    prev = _frame(page, timeout_s)
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        time.sleep(1)
        img = _frame(page, timeout_s)
        if abs(_brightness(img) - _brightness(prev)) < 2:
            return img
        prev = img
    return prev


def _frame(page: DevicePage, timeout_s: float = 45) -> np.ndarray:
    w, mp, video = _media(page)
    # The play button toggles, and Studio starts the view by itself when the
    # Device tab is shown, so only press it when the view is really stopped.
    deadline = time.time() + timeout_s
    pressed = False
    while "Playing" not in (text := _camera_text(mp)):
        if time.time() > deadline:
            if "malfunction" in text.lower():
                raise CameraMalfunction(
                    f"Camera didn't start: {text}. The printer's camera can get stuck like this until the printer is"
                    " restarted. Don't restart it during a print."
                )
            raise RuntimeError(f"Camera didn't start: {text or 'no status'}.")
        if "Loading" not in text and not pressed:
            time.sleep(3)  # Studio may be about to start it
            if not any(k in _camera_text(mp) for k in ("Playing", "Loading")):
                _click(mp.children()[0].handle)
                pressed = True
        time.sleep(1)
    time.sleep(2)  # first frames
    img = grab_window(page.window)
    if img is None:
        raise RuntimeError("Couldn't capture the Studio window")
    wr, vr = w.rectangle(), video.rectangle()
    crop = _trim(img[vr.top - wr.top : vr.bottom - wr.top, vr.left - wr.left : vr.right - wr.left])
    h = round(crop.shape[0] * FRAME_WIDTH / crop.shape[1])
    return cv2.resize(crop, (FRAME_WIDTH, h), interpolation=cv2.INTER_AREA)


# ---------------------------------------------------------------- lamp


def lamp_is_on(page: DevicePage) -> bool:
    return page.lamp_on()


def set_lamp(page: DevicePage, on: bool) -> bool:
    if page.lamp_on() != on:
        page.toggle_lamp()
        deadline = time.time() + 6
        while page.lamp_on() != on and time.time() < deadline:
            time.sleep(0.5)
    return page.lamp_on() == on


def save_frame(img: np.ndarray, folder: Path, prefix: str = "frame") -> Path:
    return imgio.write(folder / f"{prefix}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.png", img)


# ---------------------------------------------------------------- controls


def _wait(page: DevicePage, cond, timeout_s: float) -> DeviceStatus:
    deadline = time.time() + timeout_s
    while True:
        s = page.read()
        if cond(s) or time.time() > deadline:
            return s
        time.sleep(1)


def pause_and_hold(reason: str) -> dict:
    """Pause the print and keep the bed at its print temperature. Never stops the print."""
    settings.require_check("status")
    page = device_page()
    s = page.read()
    if not s.in_print:
        return {"ok": False, "error": "No print is running.", "status": status(page)}
    hold = get_hold()
    bed = s.bed_target or (hold or {}).get("bed_target")
    if bed:
        set_hold(bed, reason)  # first, so the bed guard never resumes this pause
    clicked = False
    if not is_paused(s):
        page.click_pause_resume()
        clicked = True
        s = _wait(page, is_paused, 60)
    if not is_paused(s):
        return {"ok": False, "error": "Clicked pause but the printer doesn't report paused after 60 s.", "status": status(page)}
    out = {"ok": True, "paused": True, "clicked_pause": clicked}
    if not bed or not settings.check("temps"):
        out["note"] = ("Paused, but the bed temperature can't be read or set here, so it may cool and the part may come loose. "
                       "Tell the user to check the bed temperature on the printer's screen.")
        return {**out, "status": status(page)}
    time.sleep(3)
    s = page.read()
    reheated = False
    if (s.bed_target or 0) < bed:
        page.set_bed_target(int(bed))
        reheated = True
        s = _wait(page, lambda x: (x.bed_target or 0) >= bed, 15)
    return {
        **out,
        "ok": (s.bed_target or 0) >= bed,
        "bed_target_held": bed,
        "bed_target_reset": reheated,
        "status": status(page),
        "note": "Use resume_print when the user says so.",
    }


def resume_print() -> dict:
    from ..bedguard import HMS_TEXT, RESUME_LABEL

    settings.require_check("status")
    page = device_page()
    s = page.read()
    # A bed fault before layer 1 pauses it at a stage is_paused doesn't know ("Homing
    # toolhead"): the fault dialog's own Resume button works there.
    for h, _, texts in page.dialogs():
        if any(HMS_TEXT in t for t in texts) and page.click_dialog_button(h, RESUME_LABEL):
            clear_hold()
            time.sleep(3)
            return {"ok": True, "resumed": True, "via": "fault dialog", "status": status(page)}
    if not is_paused(s):
        clear_hold()
        return {"ok": s.in_print, "resumed": False, "note": "The printer isn't paused.", "status": status(page)}
    page.click_pause_resume()
    s = _wait(page, lambda x: not is_paused(x), 60)
    ok = not is_paused(s)
    if ok:
        clear_hold()
    return {"ok": ok, "resumed": ok, "status": status(page)}


def limits() -> dict[str, int]:
    from .. import printers

    m = printers.current()
    return {"bed": m.bed_max, "nozzle": m.nozzle_max}


def set_temperature(heater: str, celsius: int, nozzle: int | None = None) -> dict:
    """nozzle: 1 or 2, in the order Studio shows them; required on printers with two."""
    from .. import printers

    lim, count = limits(), printers.current().nozzles
    if heater not in lim:
        raise ValueError("heater must be 'bed' or 'nozzle'")
    if not 0 <= celsius <= lim[heater]:
        raise ValueError(f"{heater} target must be 0-{lim[heater]} C on this printer")
    if heater == "nozzle" and count > 1 and nozzle not in range(1, count + 1):
        raise ValueError(f"this printer has {count} nozzles: say which one (nozzle=1 to {count}, in the order Bambu Studio shows them)")
    settings.require_check("temps")
    page = device_page()
    n = (nozzle or 1) - 1
    if heater == "bed":
        page.set_bed_target(celsius)
    else:
        page.set_nozzle_target(celsius, n)

    def target(x: DeviceStatus) -> float | None:
        return x.bed_target if heater == "bed" else (x.nozzles[n][1] if len(x.nozzles) > n else None)

    s = _wait(page, lambda x: target(x) == celsius, 15)
    return {"ok": target(s) == celsius, f"{heater}_target": target(s), "status": status(page)}
