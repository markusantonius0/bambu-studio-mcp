"""Read and operate Bambu Studio's Device tab.

Controls are found once through UI Automation, then read and driven through their window handles
(fast, works while Studio is covered, never moves the real mouse or needs keyboard focus).

How the tab is built (Studio 02.09.02.62, checked in the page's own source):
- The Control panel is a web page. Its document holds one row per heater, in this order: every
  nozzle, the bed, then the chamber if the printer shows one. A row is Text "now", Text "/", and an
  Edit with the target (or a Text when it can't be changed). A target is committed when the box
  loses the focus.
- The readout of the current temperature lags a few seconds behind a new target.
- The progress panel is native: Static texts with name, time, grams, percent, "%", remaining,
  "Layer: n/N", stage and finish time, and two unnamed buttons, [pause/resume, stop].
- The stage text can lag; "paused" is also inferred from the nozzle target dropping to standby.
"""

from __future__ import annotations

import ctypes
import re
import time
from ctypes import wintypes
from dataclasses import dataclass

user32 = ctypes.windll.user32
WM_CLOSE, WM_SETTEXT, WM_GETTEXT = 0x10, 0x0C, 0x0D
WM_SETFOCUS, WM_KILLFOCUS, WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x7, 0x8, 0x100, 0x101, 0x102
VK_RETURN = 0x0D


def window_text(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def control_text(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.SendMessageW(hwnd, WM_GETTEXT, 256, buf)
    return buf.value


def _num(s: str | None) -> float | None:
    try:
        return float(s) if s not in (None, "", "_") else None
    except ValueError:
        return None


@dataclass
class DeviceStatus:
    nozzle: float | None
    nozzle_target: float | None
    bed: float | None
    bed_target: float | None
    layer: int | None
    total_layers: int | None
    percent: float | None
    stage: str
    job: str
    nozzles: tuple = ()  # (now, target) for each nozzle
    temps_ok: bool = True  # False: the page's temperature rows don't fit this printer model

    @property
    def in_print(self) -> bool:
        """A job is loaded and not yet complete."""
        if self.layer is None or not self.total_layers:
            return False
        if self.stage.lower().startswith(("finish", "idle", "failed", "cancel")):
            return False
        return (self.percent or 0) < 100


def parse_progress(texts: list[str]) -> tuple:
    """(layer, total_layers, percent, stage, job) from the progress panel's texts.

    Read by neighbours, not position: some jobs add a label (e.g. the file name
    before the percent on some multi-colour prints), which shifts
    everything after it. Order observed: name, time, grams, [file], percent,
    "%", remaining, "Layer: n/N", stage, finish time.
    """
    layer = total = None
    li = None
    for i, x in enumerate(texts):
        m = re.match(r"Layer:\s*(\d+)\s*/\s*(\d+)", x)
        if m:
            layer, total, li = int(m.group(1)), int(m.group(2)), i
    stage = texts[li + 1] if li is not None and li + 1 < len(texts) else ""
    if stage.startswith(("Estimated finish", "Finished")):
        stage = ""
    percent = None
    if "%" in texts:
        k = texts.index("%")
        percent = _num(texts[k - 1]) if k > 0 else None
    job = texts[1] if len(texts) > 1 else ""
    return layer, total, percent, stage, job


@dataclass(frozen=True)
class Temps:
    nozzles: tuple[tuple[float | None, float | None], ...]
    bed: tuple[float | None, float | None]
    chamber: tuple[float | None, float | None] | None = None


def temp_rows(items: list[tuple[str, str, str]]) -> list[tuple[float | None, float | None, int | None]]:
    """(now, target, index of the target's Edit or None) for each temperature row of the page's
    (control_type, name, value) items."""
    def is_temp(kind: str, name: str) -> bool:
        return kind == "Text" and (name == "_" or _num(name) is not None)

    rows = []
    for i, (kind, name, _) in enumerate(items):
        if kind != "Text" or name != "/" or i == 0 or not is_temp(*items[i - 1][:2]):
            continue
        nxt = items[i + 1] if i + 1 < len(items) else ("", "", "")
        if nxt[0] == "Edit":
            rows.append((_num(items[i - 1][1]), _num(nxt[2]), i + 1))
        else:
            rows.append((_num(items[i - 1][1]), _num(nxt[1]) if is_temp(*nxt[:2]) else None, None))
    return rows


def parse_temps(items: list[tuple[str, str, str]], nozzles: int = 1) -> Temps | None:
    """The temperatures, or None when the number of rows doesn't fit a printer with `nozzles` nozzles.
    Which row is the bed is never guessed."""
    rows = [(now, target) for now, target, _ in temp_rows(items)]
    if len(rows) not in (nozzles + 1, nozzles + 2):
        return None
    return Temps(tuple(rows[:nozzles]), rows[nozzles], rows[nozzles + 1] if len(rows) > nozzles + 1 else None)


def _nozzles() -> int:
    from .. import printers

    return printers.current().nozzles


def _control_panel(w):
    """The Control panel page's UIA Document element in Studio window `w`, or None."""
    for d in w.descendants(control_type="Document"):
        try:
            if "control_panel" in str(d.iface_value.CurrentValue):
                return d.element_info.element
        except Exception:  # noqa: BLE001
            continue
    return None


_CT = {50000: "Button", 50004: "Edit", 50006: "Image", 50020: "Text", 50026: "Group", 50030: "Document"}
_VALUE_PATTERN, _INVOKE_PATTERN = 10002, 10000


def _value_iface():
    from pywinauto.uia_defines import IUIA

    return IUIA().UIA_dll.IUIAutomationValuePattern


def _invoke_iface():
    from pywinauto.uia_defines import IUIA

    return IUIA().UIA_dll.IUIAutomationInvokePattern


def _pause_stop_buttons(panel):
    """[pause/resume, stop]: the two buttons on the progress bar's row.

    Usually the panel's only buttons, but after a MakerWorld file finishes Studio
    adds a 5-star rating row, so pick the pair whose row also holds
    the percent ("%") text, else any parent with exactly two buttons.
    """
    groups: dict[int, list] = {}
    for b in panel.descendants(control_type="Button"):
        groups.setdefault(b.parent().handle, []).append(b)
    pairs = [g for g in groups.values() if len(g) == 2]
    for g in pairs:
        if any(e.element_info.name == "%" for e in g[0].parent().descendants(control_type="Text")):
            return sorted(g, key=lambda b: b.rectangle().left)
    if len(pairs) == 1:
        return sorted(pairs[0], key=lambda b: b.rectangle().left)
    return None


class StudioNotReady(RuntimeError):
    pass


def _exe_name(pid: int) -> str:
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        n = wintypes.DWORD(520)
        return buf.value.rsplit("\\", 1)[-1].lower() if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""
    finally:
        k.CloseHandle(h)


def studio_windows(pid: int | None = None) -> list:
    """Top-level Studio main windows (UIA wrappers), largest first.

    Matched by process and window class, not title: a freshly started Studio
    on its Home page has an empty title.
    """
    from pywinauto import Desktop

    wins = [
        w
        for w in Desktop(backend="uia").windows(class_name="wxWindowNR", visible_only=True)
        if (pid is None or w.process_id() == pid) and _exe_name(w.process_id()) == "bambu-studio.exe"
    ]
    return sorted(wins, key=lambda w: -w.rectangle().width() * w.rectangle().height())


class DevicePage:
    """Handles to one Studio window's Device tab controls."""

    def __init__(self, pid: int | None = None, exclude: frozenset[int] = frozenset()):
        self.pid = pid
        self.exclude = exclude  # Studio pids not to use (e.g. the MCP server's own window)
        self.discover()

    # ------------------------------------------------------------ discovery
    def discover(self) -> None:
        for w in studio_windows(self.pid):
            if w.process_id() in self.exclude:
                continue
            texts = w.descendants(control_type="Text")
            pp = [e for e in texts if e.element_info.name == "Printing Progress"]
            if not pp:
                continue
            panel = pp[0].parent().parent()
            btns = _pause_stop_buttons(panel)
            doc = _control_panel(w)
            if doc is None:
                continue
            self.pid = w.process_id()
            self.window = w.handle
            self.panel = doc
            self.progress = [e.handle for e in panel.descendants(control_type="Text")]
            # Without them the printer can still be read, but not paused or stopped from here.
            self.pause_btn, self.stop_btn = (btns[0].handle, btns[1].handle) if btns else (None, None)
            return
        raise StudioNotReady("No Bambu Studio window with the Device tab loaded")

    def alive(self) -> bool:
        if not user32.IsWindow(self.window):
            return False
        try:
            self.panel.CurrentBoundingRectangle  # noqa: B018 - raises once the page is gone
            return True
        except Exception:  # noqa: BLE001 - COM error from a dead element
            return False

    def _panel_items(self) -> list:
        """(control_type, name, value, class, element) for everything in the Control panel page."""
        from pywinauto.uia_defines import IUIA

        arr = self.panel.FindAll(4, IUIA().true_condition)  # TreeScope_Descendants
        out = []
        for i in range(arr.Length):
            e = arr.GetElement(i)
            kind = _CT.get(e.CurrentControlType, str(e.CurrentControlType))
            value = ""
            if kind == "Edit":
                try:
                    value = e.GetCurrentPattern(_VALUE_PATTERN).QueryInterface(_value_iface()).CurrentValue
                except Exception:  # noqa: BLE001
                    value = ""
            out.append((kind, e.CurrentName, value, e.CurrentClassName, e))
        return out

    # ------------------------------------------------------------ reading
    def read(self) -> DeviceStatus:
        if not self.alive():
            self.discover()
        items = [(k, n, v) for k, n, v, _, _ in self._panel_items()]
        if not temp_rows(items):
            raise StudioNotReady("The Device tab's Control panel shows no temperatures (window minimized?)")
        t = parse_temps(items, _nozzles())
        progress = parse_progress([window_text(h) for h in self.progress])
        if t is None:
            return DeviceStatus(None, None, None, None, *progress, temps_ok=False)
        return DeviceStatus(*t.nozzles[0], *t.bed, *progress, nozzles=t.nozzles)

    def has_lamp(self) -> bool:
        return any(k == "Button" and n == "Lamp" for k, n, _, _, _ in self._panel_items())

    def lamp_on(self) -> bool:
        return any(k == "Button" and n == "Lamp" and "active" in c.split() for k, n, _, c, _ in self._panel_items())

    def toggle_lamp(self) -> None:
        lamp = next((e for k, n, _, _, e in self._panel_items() if k == "Button" and n == "Lamp"), None)
        if lamp is None:
            raise StudioNotReady("This printer shows no Lamp button on the Device tab")
        lamp.GetCurrentPattern(_INVOKE_PATTERN).QueryInterface(_invoke_iface()).Invoke()

    # ------------------------------------------------------------ actions
    def set_bed_target(self, celsius: int) -> None:
        self._set_target(_nozzles(), celsius)

    def set_nozzle_target(self, celsius: int, nozzle: int = 0) -> None:
        if not 0 <= nozzle < _nozzles():
            raise ValueError(f"this printer has {_nozzles()} nozzle(s)")
        self._set_target(nozzle, celsius)

    def _set_target(self, row: int, celsius: int) -> None:
        if not self.alive():
            self.discover()
        items = self._panel_items()
        plain = [(k, n, v) for k, n, v, _, _ in items]
        if parse_temps(plain, _nozzles()) is None:
            raise StudioNotReady("The temperature boxes on the Device tab don't fit this printer model, so none was changed")
        at = temp_rows(plain)[row][2]
        away = next((e for k, _, _, _, e in items if k == "Button"), None)
        if at is None or away is None:
            raise StudioNotReady("That temperature can't be changed right now")
        edit = items[at][4]
        edit.SetFocus()
        time.sleep(0.2)
        edit.GetCurrentPattern(_VALUE_PATTERN).QueryInterface(_value_iface()).SetValue(str(int(celsius)))
        time.sleep(0.2)
        away.SetFocus()  # the page commits the target when the box loses the focus

    def click_pause_resume(self) -> None:
        if self.pause_btn is None:
            raise StudioNotReady("Studio's pause button wasn't found on the Device tab. Use the printer's own screen.")
        _click(self.pause_btn)

    def dialogs(self) -> list[tuple[int, str, list[str]]]:
        """Visible message boxes of this Studio process: (hwnd, title, texts)."""
        found: list[tuple[int, str, list[str]]] = []
        pid = wintypes.DWORD()

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def top(h, _):
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value == self.pid and user32.IsWindowVisible(h):
                cls = ctypes.create_unicode_buffer(64)
                user32.GetClassNameW(h, cls, 64)
                if cls.value == "#32770":
                    texts: list[str] = []

                    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
                    def child(c, _):
                        t = window_text(c)
                        if t and t != "panel":
                            texts.append(t)
                        return True

                    user32.EnumChildWindows(h, child, 0)
                    found.append((h, window_text(h), texts))
            return True

        user32.EnumWindows(top, 0)
        return found

    def close_dialog(self, hwnd: int) -> None:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

    def click_dialog_button(self, hwnd: int, label: str) -> bool:
        """Click the button labelled `label` in a message box; False if it has none."""
        hits: list[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def child(c, _):
            if window_text(c).strip() == label:
                hits.append(c)
            return True

        user32.EnumChildWindows(hwnd, child, 0)
        if hits:
            _click(hits[0])
        return bool(hits)


# Keeping the server's Studio windows out of the way. Studio's web pages (the Control panel with the
# temperatures) empty out within seconds while the window is minimized or on another virtual desktop.
# Behind other windows they keep working, so the server's windows stay open at the back.
SW_SHOWNOACTIVATE, SW_SHOWMINNOACTIVE = 4, 7
HWND_BOTTOM = 1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
# Studio's main window owns dozens of hidden popups; without this flag, sending it to the back
# brings it to the FRONT of everything.
SWP_NOOWNERZORDER = 0x200


def send_to_back(hwnd: int) -> None:
    """Put a window behind all others without activating it."""
    flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_NOOWNERZORDER
    user32.SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, 0, 0, flags)


def show_behind(hwnd: int) -> bool:
    """Un-minimize a window behind all others, without activating it. True if it was minimized."""
    if not user32.IsIconic(hwnd):
        return False
    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    send_to_back(hwnd)
    return True


def minimize(hwnd: int) -> None:
    if user32.IsWindow(hwnd) and not user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_SHOWMINNOACTIVE)


def _click(hwnd: int) -> None:
    r = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    lp = ((r.bottom // 2) << 16) | (r.right // 2)
    user32.PostMessageW(hwnd, 0x0201, 1, lp)  # WM_LBUTTONDOWN
    time.sleep(0.05)
    user32.PostMessageW(hwnd, 0x0202, 0, lp)  # WM_LBUTTONUP
