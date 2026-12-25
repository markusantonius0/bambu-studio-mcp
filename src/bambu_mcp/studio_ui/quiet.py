"""Start Bambu Studio without it popping up in front of the user.

A new Studio comes up in front and takes the focus. Its windows can't be minimized (the web Control
panel empties, see device.py), so they are pushed behind everything from the moment they appear.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time
from ctypes import wintypes

SETTLE_S = 60  # Studio shows its splash, main window and dialogs during startup
STEP_S = 0.03
HWND_BOTTOM, HWND_TOPMOST, HWND_NOTOPMOST = 1, -1, -2
MOVE_FLAGS = 0x1 | 0x2 | 0x10 | 0x200  # no size, no move, no activate, no owner z-order (device.py)
SWP_ASYNCWINDOWPOS = 0x4000  # don't wait for the window: Studio doesn't answer while it loads
DWMWA_CLOAKED = 14
GWL_EXSTYLE, WS_EX_TOPMOST = -20, 0x8
user32 = ctypes.windll.user32
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _pid_of(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value


def _stack() -> list[tuple[int, int]]:
    """(hwnd, pid) of the windows on screen, front to back, without the desktop itself."""
    out: list[tuple[int, int]] = []
    desktop = _pid_of(user32.GetShellWindow())
    cloaked = wintypes.DWORD()

    def cb(h, _):
        hwnd = wintypes.HWND(h)
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            cloaked.value = 0  # e.g. on another virtual desktop
            ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), 4)
            if not cloaked.value and _pid_of(h) != desktop:
                out.append((h, _pid_of(h)))
        return True

    user32.EnumWindows(_ENUM(cb), 0)
    return out


def covering(stack: list[tuple[int, int]], pid: int) -> list[int]:
    """The windows of `pid` that are in front of another program's window, front to back."""
    others = [i for i, (_, p) in enumerate(stack) if p != pid]
    return [h for i, (h, p) in enumerate(stack) if p == pid and others and i < others[-1]]


def _move(hwnd: int, where: int, wait: bool) -> None:
    flags = MOVE_FLAGS if wait else MOVE_FLAGS | SWP_ASYNCWINDOWPOS
    user32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(where), 0, 0, 0, 0, flags)


def _focus(hwnd: int, taken_by: int) -> None:
    """Give the focus back. Windows only lets the thread that has it do so, hence the attach."""
    me = ctypes.windll.kernel32.GetCurrentThreadId()
    other = user32.GetWindowThreadProcessId(wintypes.HWND(taken_by), None)
    attached = user32.AttachThreadInput(me, other, True)
    try:
        user32.SetForegroundWindow(wintypes.HWND(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(me, other, False)


def keep_behind(proc: subprocess.Popen, seconds: float = SETTLE_S) -> None:
    """Keep every window of `proc` at the back while it starts (its splash screen comes back up
    after a single push), and give the focus back if it takes it."""
    lifted: set[int] = set()
    before = user32.GetForegroundWindow()
    deadline = time.time() + seconds
    while time.time() < deadline and proc.poll() is None:
        front = user32.GetForegroundWindow()
        took_focus = bool(front) and _pid_of(front) == proc.pid
        stack = _stack()
        mine = covering(stack, proc.pid)
        for h in mine:
            _move(h, HWND_BOTTOM, wait=False)
        # The splash screen can't be moved while Studio is busy loading (8 s): lift the others
        # over it instead, all of them and backmost first so that they keep their order.
        if any(h not in lifted for h in mine):
            lifted.update(mine)
            for h, pid in reversed(stack):
                if pid == proc.pid or user32.GetWindowLongW(wintypes.HWND(h), GWL_EXSTYLE) & WS_EX_TOPMOST:
                    continue
                # HWND_TOP is ignored from a background program; topmost and back works
                # (waiting for each, or they end up in a different order).
                if not user32.IsHungAppWindow(wintypes.HWND(h)):
                    _move(h, HWND_TOPMOST, wait=True)
                    _move(h, HWND_NOTOPMOST, wait=True)
        if took_focus:
            if before and user32.IsWindow(wintypes.HWND(before)):
                _focus(before, front)
        elif front:
            before = front
        time.sleep(STEP_S)


def start_studio(args: list[str]) -> subprocess.Popen:
    """Start Studio behind the user's windows; returns at once."""
    if os.environ.get("BAMBU_MCP_NO_STUDIO"):
        raise RuntimeError("Bambu Studio isn't opened during tests")
    proc = subprocess.Popen(args, close_fds=True)
    threading.Thread(target=keep_behind, args=(proc,), daemon=True).start()
    return proc
