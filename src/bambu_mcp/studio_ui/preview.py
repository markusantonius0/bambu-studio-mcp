"""The server's own Bambu Studio window, and screenshots of Studio's 3D preview.

Every MCP tool that drives Studio (preview, status, camera, pause/resume,
send) uses one Studio window started by the server itself. It never touches
the user's Studio windows or the bed guard's.

Finding: a Studio window keeps the graphics adapter it was
started on. A window started during an RDP session can't draw its 3D view
after the session moves to the console (lid closed, virtual display), and the
canvas stays blank or frozen. A window started on the console draws fine. So
the window's start mode ("remote" or "console") is recorded and the window is
restarted when the mode has changed. It is also restarted to open another file
(one file per window).
"""

from __future__ import annotations

import ctypes
import json
import subprocess
import time
from pathlib import Path

import numpy as np

from .. import config
from .device import _click, studio_windows

STATE_FILE = config.DATA_DIR / "preview_window.json"
SM_REMOTESESSION = 0x1000
LOAD_TIMEOUT_S = 120


def session_mode() -> str:
    return "remote" if ctypes.windll.user32.GetSystemMetrics(SM_REMOTESESSION) else "console"


def _alive(pid: int) -> bool:
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return code.value == 259  # STILL_ACTIVE


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _is_our_studio(pid: int | None) -> bool:
    """Windows gives the numbers of ended programs to new ones, so check what the number belongs to now."""
    from .device import _exe_name

    return bool(pid) and _alive(pid) and _exe_name(pid) == "bambu-studio.exe"


def _kill(pid: int) -> None:
    if _is_our_studio(pid):
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)


def _tab_handle(pid: int, name: str) -> int | None:
    from pywinauto import Desktop

    wins = studio_windows(pid)
    if not wins:
        return None
    w = Desktop(backend="uia").window(handle=wins[0].handle)
    tabs = [e for e in w.descendants(control_type="Pane") if e.element_info.name == f" {name}"]
    return tabs[0].handle if tabs else None


def _wait_loaded(pid: int, name: str | None) -> int:
    """Wait until the window has its tabs (and, with a file, the title '<name> - BambuStudio')."""
    deadline = time.time() + LOAD_TIMEOUT_S
    while time.time() < deadline:
        for w in studio_windows(pid):
            if name is None or w.window_text().startswith(name):
                if _tab_handle(pid, "Device"):
                    time.sleep(5)  # let the plate / login finish
                    return w.handle
        time.sleep(2)
    raise TimeoutError(f"Studio (pid {pid}) didn't finish starting within {LOAD_TIMEOUT_S} s")


class StudioUpdating(RuntimeError):
    """Bambu Studio is being updated: it must not be started now."""


def open_own_window(three_mf: Path | None = None) -> int:
    """(Re)start our Studio window in the current mode, optionally with a file. Returns its pid."""
    from .quiet import start_studio
    from .updating import updating

    reason = updating()
    if reason:  # never while the user updates Studio
        raise StudioUpdating(f"Not starting Bambu Studio: {reason}. Try again once the update has finished.")
    mode, state = session_mode(), _load_state()
    if state.get("pid") and _alive(state["pid"]):
        _kill(state["pid"])
    args = [str(config.STUDIO_EXE)] + ([str(three_mf)] if three_mf else [])
    proc = start_studio(args)
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps({"pid": proc.pid, "mode": mode, "file": str(three_mf) if three_mf else None}), encoding="utf-8"
    )
    _wait_loaded(proc.pid, three_mf.stem if three_mf else None)
    return proc.pid


def own_window(three_mf: Path | None = None) -> int:
    """Pid of our Studio window, usable in the current session mode.

    With `three_mf`, the window must show that file (restarted if it shows
    another). Without, any file is fine.
    """
    mode, state = session_mode(), _load_state()
    pid = state.get("pid")
    ok = bool(_is_our_studio(pid) and state.get("mode") == mode and studio_windows(pid))
    if ok and three_mf is not None and state.get("file") != str(three_mf):
        ok = False
    return pid if ok else open_own_window(three_mf)


def close_own_window() -> int | None:
    """Close the server's own Studio window (the printer was switched off). Returns its pid."""
    pid = _load_state().get("pid")
    if _is_our_studio(pid):
        _kill(pid)
        return pid
    return None


def tuck_away() -> None:
    """Put the server's own Studio window behind the user's windows. Never raises.

    Not minimized: its web Control panel empties while minimized, so every status read had to
    restore it and minimize it again, which flashed it on screen each time a monitoring session
    polled."""
    from .device import send_to_back

    try:
        pid = _load_state().get("pid")
        if pid and _alive(pid):
            for w in studio_windows(pid):
                send_to_back(w.handle)
    except Exception:  # noqa: BLE001 - tidying only
        pass


def open_preview_window(three_mf: Path) -> tuple[int, int]:
    """Open `three_mf` in our own Studio window. Returns (pid, hwnd)."""
    pid = open_own_window(three_mf)
    return pid, studio_windows(pid)[0].handle


def _tab(pid: int, name: str) -> int:
    h = _tab_handle(pid, name)
    if h is None:
        raise RuntimeError(f"Studio tab '{name}' not found")
    return h


def show_tab(pid: int, name: str, settle_s: float = 5) -> None:
    _click(_tab(pid, name))
    time.sleep(settle_s)


def preview_screenshot(three_mf: Path, tab: str = "Preview") -> np.ndarray:
    """BGR screenshot of our Studio window showing `three_mf` on the given tab."""
    from ..capture import grab_window

    pid = own_window(three_mf)
    show_tab(pid, tab)
    img = grab_window(studio_windows(pid)[0].handle)
    if img is None:
        raise RuntimeError("Couldn't capture the Studio window")
    return img
