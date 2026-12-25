"""Window capture with PrintWindow(PW_RENDERFULLCONTENT).

Works while the window is covered (including by the privacy screen) and while
the user is disconnected; screen grabs (mss) don't.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

import numpy as np

u, g = ctypes.windll.user32, ctypes.windll.gdi32
try:
    u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2: real pixel sizes
except (AttributeError, OSError):
    pass


class _BIH(ctypes.Structure):
    _fields_ = [("s", wintypes.DWORD), ("w", ctypes.c_long), ("h", ctypes.c_long), ("p", wintypes.WORD),
                ("bc", wintypes.WORD), ("c", wintypes.DWORD), ("si", wintypes.DWORD), ("a", ctypes.c_long),
                ("b", ctypes.c_long), ("cu", wintypes.DWORD), ("ci", wintypes.DWORD)]


def grab_window(hwnd: int) -> np.ndarray | None:
    """BGR image of a top-level window, or None if it can't be captured."""
    r = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        return None
    hdc = u.GetWindowDC(hwnd)
    mem = g.CreateCompatibleDC(hdc)
    bmp = g.CreateCompatibleBitmap(hdc, w, h)
    g.SelectObject(mem, bmp)
    ok = u.PrintWindow(hwnd, mem, 2)  # PW_RENDERFULLCONTENT
    bi = _BIH(ctypes.sizeof(_BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    g.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
    u.ReleaseDC(hwnd, hdc)
    g.DeleteDC(mem)
    g.DeleteObject(bmp)
    if not ok:
        return None
    return np.frombuffer(buf, np.uint8).reshape(h, w, 4)[:, :, :3].copy()
