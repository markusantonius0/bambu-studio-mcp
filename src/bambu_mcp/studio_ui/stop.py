"""Cancel a print, only when the user asks, in two steps.

Never on the AI's own judgment and never from a scheduled check (those pause and hold instead).

Step 1, request_stop(): returns a short code plus what would be cancelled (job, layer, percent).
Step 2, stop_print(code): only that code, within 5 minutes, for the same job, actually presses Stop.
Afterwards the bed target is set back (by default) so the part stays stuck until the user takes it off.

One exception, on an A1 with the bed guard switched on: a print stuck cleaning the nozzle tip before
its first layer is cancelled and restarted by the bed guard (see stuckstart.py).

Studio may ask for confirmation after Stop; any new window it opens is read, saved as a picture, and
its confirming button clicked only if one is clearly named (Stop / Confirm / OK / Yes).
"""

from __future__ import annotations

import json
import secrets
import time

from .. import config, imgio, settings
from ..capture import grab_window
from ..hold import clear_hold
from .device import StudioNotReady, _click, window_text
from .printer import device_page, is_paused, status
from .send import _top_windows

REQUEST_FILE = config.DATA_DIR / "stop_request.json"
CODE_MAX_AGE_S = 5 * 60
CONFIRM_NAMES = ("stop", "confirm", "ok", "yes")


def request_stop() -> dict:
    settings.require_check("status")
    page = device_page()
    st = status(page)
    if st["state"] not in ("printing", "paused"):
        return {"ok": False, "error": "No print is running or paused, so there's nothing to cancel.", "status": st}
    code = secrets.token_hex(3)
    rec = {"code": code, "time": time.time(), "job": st["job"], "layer": st["layer"], "total_layers": st["total_layers"]}
    REQUEST_FILE.parent.mkdir(parents=True, exist_ok=True)
    REQUEST_FILE.write_text(json.dumps(rec), encoding="utf-8")
    return {
        "ok": True,
        "confirm_code": code,
        "would_cancel": {"job": st["job"], "layer": f"{st['layer']}/{st['total_layers']}", "percent": st["percent"], "state": st["state"]},
        "next": "Tell the user exactly what will be cancelled. Only if they confirm, call stop_print(confirm_code=...) within 5 minutes. A cancelled print can't be resumed.",
    }


def check_code(code: str, st: dict) -> str | None:
    """None if `code` is valid for the print in `st`, else why not."""
    try:
        rec = json.loads(REQUEST_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    if not code or code != rec.get("code"):
        return "Wrong or missing confirm_code. Call stop_print without a code first."
    if time.time() - rec.get("time", 0) > CODE_MAX_AGE_S:
        return "The confirm_code is over 5 minutes old. Ask again."
    if st.get("job") != rec.get("job") or st.get("total_layers") != rec.get("total_layers"):
        return f"A different print is running now ('{st.get('job')}'), not the one the code was for."
    return None


def press_stop(page) -> tuple[list[dict], str | None]:
    """Press Stop and confirm Studio's "Cancel print" box. Returns (dialogs seen, button clicked)."""
    from pywinauto import Desktop

    if page.stop_btn is None:
        raise StudioNotReady("Studio's stop button wasn't found on the Device tab. Use the printer's own screen.")
    before = set(_top_windows(page.pid))
    _click(page.stop_btn)
    dialogs, clicked = [], None
    deadline = time.time() + 8
    while time.time() < deadline:
        time.sleep(0.5)
        for h in _top_windows(page.pid):
            if h in before or any(d["hwnd"] == h for d in dialogs):
                continue
            dlg = Desktop(backend="uia").window(handle=h)
            items = dlg.descendants()
            texts = [e.element_info.name for e in items if e.element_info.name and e.element_info.name != "panel"]
            if not texts:
                # Studio's "Cancel print" box can be caught before it has any contents: read it again next round.
                continue
            shot = grab_window(h)
            path = config.DATA_DIR / "frames" / f"stop_dialog-{int(time.time())}.png"
            if shot is not None:
                imgio.write(path, shot)
            dialogs.append({"hwnd": h, "title": window_text(h), "texts": texts[:12], "screenshot": str(path)})
            btns = [e for e in items if (e.element_info.name or "").strip().lower() in CONFIRM_NAMES]
            if btns and clicked is None:
                _click(btns[0].handle)
                clicked = btns[0].element_info.name
        if clicked:
            break
    return [{k: v for k, v in d.items() if k != "hwnd"} for d in dialogs], clicked


def wait_ended(page, timeout_s: float = 60):
    """Wait for the print to end. Returns (page, last status, stopped)."""
    # Fresh page each round: the progress panel's controls change when the job
    # ends, and the old page would keep reading the printing ones.
    end = page.read()
    deadline = time.time() + timeout_s
    while (end.in_print and not end.stage.lower().startswith(("cancel", "fail"))) and time.time() < deadline:
        time.sleep(3)
        page = device_page()
        end = page.read()
    return page, end, not end.in_print or end.stage.lower().startswith(("cancel", "fail"))


def stop_print(code: str, keep_bed_hot: bool = True) -> dict:
    page = device_page()
    s = page.read()
    st = status(page)
    if st["state"] not in ("printing", "paused"):
        return {"ok": False, "error": "No print is running or paused.", "status": st}
    problem = check_code(code, st)
    if problem:
        return {"ok": False, "error": problem}
    REQUEST_FILE.unlink(missing_ok=True)  # one use
    bed = s.bed_target or 0

    dialogs, clicked = press_stop(page)
    page, end, stopped = wait_ended(page)
    reheated = False
    if stopped:
        clear_hold()
        if keep_bed_hot and bed and settings.check("temps") and (end.bed_target or 0) < bed:
            page.set_bed_target(int(bed))
            reheated = True
    return {
        "ok": stopped,
        "stopped": stopped,
        "confirm_dialogs": dialogs,
        "clicked_in_dialog": clicked,
        "bed_target_kept": int(bed) if reheated else None,
        "status": status(page),
        "note": None if stopped else "The printer still reports the print. Look at the confirm_dialogs screenshots and tell the user.",
        "was_paused": is_paused(s),
    }
