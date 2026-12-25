"""Privacy screen: black, click-through, capture-excluded overlay that swallows
physical keyboard/mouse input until the user's key combo is pressed.

Software-injected input (UI automation from the MCP server) passes through.
It is a privacy screen, not a security boundary: Ctrl+Alt+Del always works.

Usage:
  bambu-privacy --set-combo   record the unlock combo (run at the PC or over RDP)
  bambu-privacy --test        arm for 30 s, then exit (safe trial)
  bambu-privacy --arm         ask a running instance to arm now
  bambu-privacy               run (normally started at logon)
"""

from __future__ import annotations

import argparse
import ctypes
import sys
import time
from ctypes import wintypes

from .. import config
from .logic import ComboMatcher, State, combo_hash, load_combo_hash, save_combo_hash, should_block, validate_combo

COMBO_FILE = config.DATA_DIR / "privacy_combo.json"
ARM_FLAG = config.DATA_DIR / "privacy_arm.flag"

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_TIMER, WM_DESTROY, WM_SYSCOMMAND, WM_CLOSE = 0x113, 0x2, 0x112, 0x10
SC_MONITORPOWER = 0xF170
LLKHF_INJECTED, LLKHF_LOWER_IL_INJECTED, LLMHF_INJECTED = 0x10, 0x02, 0x01
WS_POPUP = 0x80000000
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_NOACTIVATE = 0x8, 0x80, 0x80000, 0x20, 0x08000000
LWA_ALPHA = 0x2
WDA_EXCLUDEFROMCAPTURE = 0x11
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
SM_REMOTESESSION = 0x1000
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x10, 0x40
BLACK_BRUSH = 4
TICK_MS = 2000
MONITOR_OFF_MIN_INTERVAL = 5.0


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetAsyncKeyState.restype = ctypes.c_short
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
gdi32.GetStockObject.restype = wintypes.HGDIOBJ


class PrivacyScreen:
    def __init__(self, combo: str, test_seconds: float | None = None):
        self.matcher = ComboMatcher(combo)
        self.state = State()
        self.state.on_physical_input(time.monotonic())
        self.test_deadline = time.monotonic() + test_seconds if test_seconds else None
        self.hwnd = None
        self.shown = False
        self.last_monitor_off = 0.0
        # Keep references so ctypes callbacks are not garbage-collected
        self._kb_proc = HOOKPROC(self._on_keyboard)
        self._ms_proc = HOOKPROC(self._on_mouse)
        self._wnd_proc = WNDPROC(self._on_window)

    # ---------------------------------------------------------------- hooks
    def _on_keyboard(self, code, wparam, lparam):
        if code == 0:
            info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            injected = bool(info.flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED))
            if not injected:
                now = time.monotonic()
                self.state.on_physical_input(now)
                down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                if self.matcher.feed(info.vkCode, down):
                    self.state.on_combo(now)
                    self.matcher.reset()
                    self._apply()
                    return 1
                if should_block(False, self.state.armed):
                    self._monitor_off()
                    return 1
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _on_mouse(self, code, wparam, lparam):
        if code == 0:
            info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            injected = bool(info.flags & LLMHF_INJECTED)
            if not injected:
                self.state.on_physical_input(time.monotonic())
                if should_block(False, self.state.armed):
                    self._monitor_off()
                    return 1
        return user32.CallNextHookEx(None, code, wparam, lparam)

    # ---------------------------------------------------------------- window
    def _on_window(self, hwnd, msg, wparam, lparam):
        if msg == WM_TIMER:
            self._tick()
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _create_window(self):
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wnd_proc
        wc.hInstance = hinst
        wc.hbrBackground = gdi32.GetStockObject(BLACK_BRUSH)
        wc.lpszClassName = "BambuPrivacyScreen"
        user32.RegisterClassW(ctypes.byref(wc))
        ex = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
        self.hwnd = user32.CreateWindowExW(ex, wc.lpszClassName, "Privacy", WS_POPUP,
                                           0, 0, 1, 1, None, None, hinst, None)
        user32.SetLayeredWindowAttributes(self.hwnd, 0, 255, LWA_ALPHA)
        # Hidden from screenshots/screen capture so automation sees Bambu Studio
        if not user32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE):
            print("warning: could not exclude overlay from capture", file=sys.stderr)
        user32.SetTimer(self.hwnd, 1, TICK_MS, None)

    def _apply(self):
        armed = self.state.armed
        if armed and not self.shown:
            g = user32.GetSystemMetrics
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, g(SM_XVIRTUALSCREEN), g(SM_YVIRTUALSCREEN),
                                g(SM_CXVIRTUALSCREEN), g(SM_CYVIRTUALSCREEN), SWP_NOACTIVATE | SWP_SHOWWINDOW)
            self.shown = True
            self._monitor_off(force=True)
        elif not armed and self.shown:
            user32.ShowWindow(self.hwnd, SW_HIDE)
            self.shown = False

    def _monitor_off(self, force: bool = False):
        now = time.monotonic()
        if force or now - self.last_monitor_off > MONITOR_OFF_MIN_INTERVAL:
            self.last_monitor_off = now
            user32.PostMessageW(self.hwnd, WM_SYSCOMMAND, SC_MONITORPOWER, 2)

    def _tick(self):
        now = time.monotonic()
        if self.test_deadline and now > self.test_deadline:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            return
        requested = ARM_FLAG.exists()
        if requested:
            try:
                ARM_FLAG.unlink()
            except OSError:
                pass
        remote = bool(user32.GetSystemMetrics(SM_REMOTESESSION))
        self.state.on_tick(now, remote=remote, arm_requested=requested)
        if self.test_deadline and not remote:
            self.state.armed = True
        self._apply()
        if self.shown:  # stay above windows that became topmost since
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, 0x1 | 0x2 | SWP_NOACTIVATE)

    # ---------------------------------------------------------------- run
    def run(self):
        self._create_window()
        kb = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc, kernel32.GetModuleHandleW(None), 0)
        ms = user32.SetWindowsHookExW(WH_MOUSE_LL, self._ms_proc, kernel32.GetModuleHandleW(None), 0)
        if not kb or not ms:
            raise OSError(ctypes.get_last_error(), "Could not install input hooks")
        try:
            self._tick()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(kb)
            user32.UnhookWindowsHookEx(ms)


def record_combo() -> set[int]:
    """Poll the keyboard; return the largest set of keys held at once."""
    print("Hold your unlock combo (e.g. Ctrl+Alt+Shift+B), then release all keys...")
    best: set[int] = set()
    started = False
    while True:
        held = {vk for vk in range(0x08, 0xFF) if vk not in range(0xA0, 0xA6) and user32.GetAsyncKeyState(vk) & 0x8000}
        if held:
            started = True
            if len(held) > len(best):
                best = held
        elif started:
            return best
        time.sleep(0.02)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bambu-privacy", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set-combo", action="store_true")
    ap.add_argument("--test", action="store_true", help="arm for 30 seconds, then exit")
    ap.add_argument("--arm", action="store_true", help="ask the running instance to arm now")
    args = ap.parse_args(argv)

    if args.arm:
        ARM_FLAG.parent.mkdir(parents=True, exist_ok=True)
        ARM_FLAG.touch()
        return 0
    if args.set_combo:
        time.sleep(0.5)  # let the Enter key from launching the command be released
        vks = record_combo()
        validate_combo(vks)
        print("Now hold the same combo again to confirm...")
        if combo_hash(record_combo()) != combo_hash(vks):
            print("Didn't match. Nothing saved.")
            return 1
        save_combo_hash(COMBO_FILE, combo_hash(vks))
        print(f"Saved ({len(vks)} keys).")
        return 0
    combo = load_combo_hash(COMBO_FILE)
    if not combo:
        print("No unlock combo set. Run: bambu-privacy --set-combo", file=sys.stderr)
        return 2
    PrivacyScreen(combo, test_seconds=30 if args.test else None).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
