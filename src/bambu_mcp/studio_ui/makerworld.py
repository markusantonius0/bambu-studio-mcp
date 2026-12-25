"""MakerWorld inside the server's own Studio window: downloads (and collecting, below) with Studio's sign-in.

Studio's Home tab is a web view with a full UIA tree. Posted mouse clicks don't
reach it; UIA Invoke / Value do. The web view only has contents while the
window isn't minimized, so the window is shown without activating it for the
work and minimized again afterwards if it was.

Only these get pressed: Home, Online Models, the search magnifier, a model's
title link, a print-profile entry, "Download and Open", and (collect_model)
the collect button and the user's chosen collection in its picker. Never Follow,
like, share, Boost, comment, rate (DENY is checked before every Invoke).
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

from .. import config
from .device import _click, studio_windows, window_text

u = ctypes.windll.user32
SW_SHOWNOACTIVATE, SW_SHOWMINNOACTIVE = 4, 7
DENY = ("follow", "like", "share", "boost", "comment", "report", "rate", "redeem", "buy", "print now")
DOWNLOAD_TIMEOUT_S = 180


class StudioMakerWorldError(RuntimeError):
    pass


# ---------------------------------------------------------------- pure helpers


def _norm(s: str) -> str:
    return " ".join((s or "").split()).lower()


def pick_hit(links: list[tuple[str, str]], title: str, creator: str) -> int | None:
    """Index of the one (title, creator) pair matching both, else None (none or several)."""
    hits = [i for i, (t, c) in enumerate(links) if _norm(t) == _norm(title) and _norm(c) == _norm(creator)]
    return hits[0] if len(hits) == 1 else None


def new_download_dir(title: str) -> Path:
    words = re.findall(r"[a-z0-9]+", title.lower())
    slug = "_".join(words)[:40].rstrip("_") or "model"
    d = config.JOBS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-mw-{slug}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def downloaded_file(folder: Path, since: float) -> Path | None:
    """The newest .3mf in `folder` written since `since` (a second's slack), else None."""
    new = [p for p in folder.glob("*.3mf") if p.stat().st_mtime >= since - 1]
    return max(new, key=lambda p: p.stat().st_mtime) if new else None


def is_unsaved_prompt(title: str, texts: list[str]) -> bool:
    """Studio asking whether to save the project already open in the server's window before
    loading the download. That project is always the server's own (a job or an
    earlier download), so it's answered "No"; nothing else is answered."""
    return title == "Bambu Studio - Save" and any("current project has unsaved changes" in t.lower() for t in texts)


def collection_ticks(boxes: list[tuple[str, bool]], target: str, saved_elsewhere: bool) -> tuple[list[str] | None, bool]:
    """Which collection boxes to flip in MakerWorld's "Add this model to a collection" picker.

    Returns (names to flip, already in target); (None, False) if `target` doesn't exist yet.
    The picker pre-ticks "Default Collection" for a model the user hasn't saved anywhere
   ; that suggestion is unticked so the model only goes into `target`. When the
    user had saved the model themselves (`saved_elsewhere`), their boxes are left alone.
    """
    states = dict(boxes)
    if target not in states:
        return None, False
    if states[target]:
        return [], True
    flips = [target]
    if not saved_elsewhere:
        flips += [n for n, on in boxes if on and n != target]
    return flips, False


def download_folder() -> Path:
    """Studio's download folder: only the `download_path` key of BambuStudio.conf is read."""
    conf = Path(os.environ.get("APPDATA", "")) / "BambuStudio" / "BambuStudio.conf"
    try:
        text = conf.read_text(encoding="utf-8")
        m = re.search(r'"download_path"\s*:\s*("(?:[^"\\]|\\.)*")', text)
        if m:
            p = Path(json.loads(m.group(1)))
            if p.is_dir():
                return p
    except OSError:
        pass
    return Path.home() / "Downloads"


# ---------------------------------------------------------------- window


class Shown:
    """Show the window without activating it; minimize it again afterwards if it was."""

    def __init__(self, hwnd: int):
        self.hwnd = hwnd
        self.was_min = False

    def __enter__(self):
        self.was_min = bool(u.IsIconic(self.hwnd))
        if self.was_min:
            u.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            time.sleep(3)
        return self

    def __exit__(self, *exc):
        if self.was_min:
            u.ShowWindow(self.hwnd, SW_SHOWMINNOACTIVE)
        return False


def _uia(hwnd: int):
    from pywinauto import Desktop

    return Desktop(backend="uia").window(handle=hwnd)


def _invocable(e) -> bool:
    try:
        e.iface_invoke
        return True
    except Exception:  # noqa: BLE001 - pywinauto raises its own error types
        return False


DENY_CLASS = ("boost", "follow", "like-entry", "share")


def _invoke(e) -> None:
    name = _norm(e.element_info.name or "")
    cls = (e.element_info.class_name or "").lower()
    if any(name == d or name.startswith(d + " ") for d in DENY) or any(d in cls for d in DENY_CLASS):
        raise StudioMakerWorldError(f"refusing to press '{e.element_info.name or cls}' on MakerWorld")
    try:
        e.invoke()
    except Exception as ex:  # noqa: BLE001
        # The web view sometimes reports "An event was unable to invoke any of the subscribers"
        # (-2147220991) although the click happened; every caller checks the result afterwards.
        if getattr(ex, "hresult", None) != -2147220991 and (not ex.args or ex.args[0] != -2147220991):
            raise


def _wait(fn, timeout: float, step: float = 1.0):
    deadline = time.time() + timeout
    while True:
        r = fn()
        if r:
            return r
        if time.time() > deadline:
            return r
        time.sleep(step)


def _texts(w, name: str) -> list:
    return [e for e in w.descendants(control_type="Text") if e.element_info.name == name]


def go_home(pid: int, w) -> None:
    from .preview import _tab_handle

    prep = _tab_handle(pid, "Prepare")
    tabs = [e for e in w.descendants(control_type="Pane") if e.handle == prep]
    home = [s for s in tabs[0].parent().children() if not (s.element_info.name or "").strip() and s.handle] if tabs else []
    if not home:
        raise StudioMakerWorldError("Studio's Home tab wasn't found")
    _click(home[-1].handle)
    if not _wait(lambda: _texts(w, "Online Models"), 20):
        raise StudioMakerWorldError("Studio's Home page didn't show (is the window able to draw?)")


def signed_in(w) -> bool:
    names = {_norm(e.element_info.name) for e in w.descendants(control_type="Text")}
    return not names & {"log in", "login", "sign in"}


def _model_view_open(w) -> bool:
    return any(e.element_info.name == "Download and Open" for e in w.descendants(control_type="Button"))


def _web_windows(hwnd: int) -> list[int]:
    """Visible Chromium windows under Studio's window (its web views)."""
    from ctypes import wintypes

    out: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(c, _):
        buf = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(c, buf, 64)
        if buf.value in ("Chrome_WidgetWin_1", "Chrome_RenderWidgetHostHWND") and u.IsWindowVisible(c):
            out.append(c)
        return True

    u.EnumChildWindows(hwnd, cb, 0)
    return out


class Disconnected(StudioMakerWorldError):
    """Studio's web pages say "Network disconnect" (it can after many page loads while the
    PC's internet was fine); restarting the server's Studio window fixed it."""


def _render_windows(hwnd: int) -> list[int]:
    out = []
    for c in _web_windows(hwnd):
        buf = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(c, buf, 64)
        if buf.value == "Chrome_RenderWidgetHostHWND":
            out.append(c)
    return out


def _post_key(hwnd: int, vk: int, scan: int) -> None:
    """A key press for the focused element of Studio's web pages (only their input windows,
    so it arrives once), without activating the window."""
    for c in _render_windows(hwnd):
        u.PostMessageW(c, 0x0100, vk, (scan << 16) | 1)
        time.sleep(0.05)
        u.PostMessageW(c, 0x0101, vk, 0xC0000001 | (scan << 16))


def _check_connected(w) -> None:
    if any("network disconnect" in (t.element_info.name or "").lower() for t in w.descendants(control_type="Text")):
        raise Disconnected("Studio's MakerWorld pages say the network is disconnected")


def open_model_page(pid: int, m, w=None):
    """Find `m` (a makerworld.Model) with Studio Home's "Search online models" box and open its page.

    Searching from Home starts a fresh results page every time (reusing the Online
    Models page was unreliable: stale model dialogs, blank result pages). Returns the window wrapper.
    """
    w = w or _uia(studio_windows(pid)[0].handle)
    go_home(pid, w)
    _check_connected(w)
    if not signed_in(w):
        raise StudioMakerWorldError("Bambu Studio isn't signed in: please sign in to Studio yourself")
    wr = w.rectangle()
    lib = [t for t in _texts(w, "Library") if t.rectangle().left - wr.left < 450]
    if lib:  # the box is on Home's Library view, not on Online Models
        _invoke(lib[0].parent())
    box = _wait(lambda: [e for e in w.descendants(control_type="Edit") if e.element_info.name == "Search online models"], 20)
    if not box:
        raise StudioMakerWorldError("Studio's Home search box didn't show")
    box[0].iface_value.SetValue(m.title)
    time.sleep(0.5)
    box[0].element_info.element.SetFocus()
    time.sleep(0.3)
    _post_key(w.handle, 0x0D, 0x1C)  # Enter

    def links():
        out, seen = [], set()
        for e in w.descendants(control_type="Hyperlink"):
            if _norm(e.element_info.name) != _norm(m.title):
                continue
            par = e.parent()
            key = tuple(par.element_info.runtime_id or ())
            if key in seen:
                continue  # each result has two links (picture, title)
            seen.add(key)
            texts = [_norm(t.element_info.name) for t in par.children() if t.element_info.control_type == "Text"]
            out.append((e, m.creator if _norm(m.creator) in texts else ""))
        return out

    found = _wait(links, 30)
    _check_connected(w)
    i = pick_hit([(e.element_info.name, c) for e, c in found], m.title, m.creator)
    if i is None:
        raise StudioMakerWorldError(f"Studio's MakerWorld search didn't show exactly one '{m.title}' by {m.creator} ({len(found)} matches)")
    _invoke(found[i][0])
    if not _wait(lambda: _model_view_open(w) and _texts(w, m.title), 30):
        raise StudioMakerWorldError("The model's page didn't open in Studio")
    return w


def download(pid: int, m, p, job_dir: Path) -> Path:
    """Download profile `p` of model `m` with Studio's sign-in; copy the 3MF to job_dir/model.3mf."""
    from .send import _top_windows

    hwnd = studio_windows(pid)[0].handle
    with Shown(hwnd):
        w = open_model_page(pid, m, _uia(hwnd))
        entries = _texts(w, p.title)
        if len(entries) != 1:
            raise StudioMakerWorldError(f"Expected one print profile named '{p.title}' on the page, found {len(entries)}")
        e = entries[0]
        for _ in range(5):
            e = e.parent()
            if _invocable(e):
                _invoke(e)
                break
        time.sleep(1.5)
        btn = [x for x in w.descendants(control_type="Button") if x.element_info.name == "Download and Open"]
        folder = download_folder()
        before_title = window_text(hwnd)
        before = set(_top_windows(pid))
        t0 = time.time()
        _invoke(btn[0])
        others: list[str] = []
        answered: set[int] = set()

        def done():
            for h in _top_windows(pid):
                t = window_text(h)
                if h in before or h == hwnd or not t or t == "Importing Model" or h in answered:
                    continue
                d = _uia(h)
                texts = [e.element_info.name for e in d.descendants(control_type="Text") if e.element_info.name]
                if is_unsaved_prompt(t, texts):
                    no = [e for e in d.descendants(control_type="Pane") if e.element_info.name == "No"]
                    if no:
                        _click(no[0].handle)  # don't save the server window's previous project
                        answered.add(h)
                        continue
                if t not in others:
                    others.append(t)
            f = downloaded_file(folder, t0)
            return f if f and window_text(hwnd) != before_title else None

        f = _wait(done, DOWNLOAD_TIMEOUT_S, 2)
        if not f:
            raise StudioMakerWorldError(f"The download didn't finish in {DOWNLOAD_TIMEOUT_S} s (other windows: {others})")
        size = -1
        while f.stat().st_size != size:  # still being written?
            size = f.stat().st_size
            time.sleep(1)
    dst = job_dir / "model.3mf"
    shutil.copy2(f, dst)
    return dst


# ---------------------------------------------------------------- the user's collection (optional)
#
# How the model page in Studio's MakerWorld view is built:
# - The collect button is a Group named "more" with class "collection-entry"; it has no Invoke,
#   but a mouse click posted to Chromium's input window (Chrome_RenderWidgetHostHWND) at its
#   centre opens the picker "Add this model to a collection".
# - The picker lists the user's collections as CheckBoxes named e.g.
#   "Default Collection Default Private 0 models" (Toggle pattern), plus "New Collection" and
#   "Done" buttons and a close Group (X) beside the title. For a model the user hasn't saved,
#   "Default Collection" comes pre-ticked; nothing is saved until "Done".
# - "New Collection" opens a form: Edit "Please input" (name, max 32), Public/Private radio
#   buttons (Public selected by default), CheckBox "Set As Default Collection", buttons
#   "Cancel" and "Create and Add to Collection".

_BOX = re.compile(r"^(?P<name>.*?)(?:\s+Default)?(?:\s+(?:Private|Public))?\s+(?P<n>\d+)\s+models?$")


def parse_box(label: str) -> tuple[str, int | None]:
    """(collection name, model count) from a picker CheckBox's label."""
    label = re.sub(r"^https?://\S+\s+", "", label.strip())  # a cover picture's URL comes first once it holds models
    m = _BOX.match(label)
    return (m.group("name"), int(m.group("n"))) if m else (label, None)


def saved_elsewhere(boxes: list[tuple[str, int | None, bool]]) -> bool:
    """Whether a ticked box may be the user's own save (so it must be left alone).

    An empty "Default Collection" can't hold this model: its tick is MakerWorld's suggestion.
    """
    return any(on and not (name == "Default Collection" and count == 0) for name, count, on in boxes)


def _web_click(hwnd: int, elem) -> bool:
    """A left click posted to the Chromium input window under `elem` (for elements without Invoke)."""
    from ctypes import wintypes

    r = elem.rectangle()
    cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    for c in _render_windows(hwnd):
        wr = wintypes.RECT()
        u.GetWindowRect(c, ctypes.byref(wr))
        if wr.left <= cx < wr.right and wr.top <= cy < wr.bottom:
            pt = wintypes.POINT(cx, cy)
            u.ScreenToClient(c, ctypes.byref(pt))
            lp = (pt.y << 16) | (pt.x & 0xFFFF)
            u.PostMessageW(c, 0x0200, 0, lp)
            time.sleep(0.2)
            u.PostMessageW(c, 0x0201, 1, lp)
            time.sleep(0.08)
            u.PostMessageW(c, 0x0202, 0, lp)
            return True
    return False


def _picker_boxes(w) -> list[tuple[str, int | None, bool, object]]:
    out = []
    for c in w.descendants(control_type="CheckBox"):
        name, count = parse_box(c.element_info.name or "")
        if name == "Set As Default Collection":
            continue
        out.append((name, count, bool(c.iface_toggle.CurrentToggleState), c))
    return out


def _close_picker(w) -> None:
    t = _texts(w, "Add this model to a collection")
    if not t:
        return
    box = t[0].parent()
    for _ in range(4):
        if any(b.element_info.name == "Done" for b in box.descendants(control_type="Button")):
            break
        box = box.parent()
    tr = t[0].rectangle()
    x = [b for b in box.descendants(control_type="Group")
         if abs(b.rectangle().top - tr.top) < 60 and b.rectangle().width() < 60 and _invocable(b)]
    if x:
        _invoke(x[0])


def _button(w, name: str):
    b = _wait(lambda: [e for e in w.descendants(control_type="Button") if e.element_info.name == name], 10)
    if not b:
        raise StudioMakerWorldError(f"MakerWorld's '{name}' button wasn't found")
    return b[0]


def _create_collection(w, hwnd: int, name: str) -> None:
    """Fill MakerWorld's "New Collection" form: `name`, private, not the default; create and add."""
    _invoke(_button(w, "New Collection"))
    field = _wait(lambda: [e for e in w.descendants(control_type="Edit") if e.element_info.name == "Please input"], 10)
    if not field:
        raise StudioMakerWorldError("MakerWorld's new collection form didn't open")
    field[0].iface_value.SetValue(name)
    private = [r for r in w.descendants(control_type="RadioButton") if r.element_info.name == "Private"]
    if not private:
        raise StudioMakerWorldError("The new collection form has no Private choice")
    private[0].iface_selection_item.Select()
    time.sleep(0.5)
    if not private[0].iface_selection_item.CurrentIsSelected:
        _web_click(hwnd, private[0])
        time.sleep(0.5)
    if not private[0].iface_selection_item.CurrentIsSelected:
        raise StudioMakerWorldError("Couldn't make the new collection private")
    default = [c for c in w.descendants(control_type="CheckBox") if c.element_info.name == "Set As Default Collection"]
    if default and default[0].iface_toggle.CurrentToggleState:
        default[0].iface_toggle.Toggle()
    _invoke(_button(w, "Create and Add to Collection"))
    time.sleep(3)


def add_to_collection(pid: int, m, name: str) -> str:
    """Put model `m` into the user's collection `name` (created private if missing).

    Returns "added" or "already there". Only for a model printed for the user.
    """
    hwnd = studio_windows(pid)[0].handle
    with Shown(hwnd):
        w = open_model_page(pid, m, _uia(hwnd))
        entry = [k for k in w.descendants(control_type="Group") if "collection-entry" in (k.element_info.class_name or "")]
        if not entry or not _web_click(hwnd, entry[0]):
            raise StudioMakerWorldError("The model page's collect button wasn't found")
        if not _wait(lambda: _texts(w, "Add this model to a collection"), 25):
            raise StudioMakerWorldError("MakerWorld's collection picker didn't open")
        try:
            # The list loads after the picker shows; there's always a Default Collection.
            boxes = _wait(lambda: [b for b in _picker_boxes(w) if b[0] == "Default Collection"] and _picker_boxes(w), 20)
            if not boxes:
                raise StudioMakerWorldError("MakerWorld's collection list didn't load")
            elsewhere = saved_elsewhere([(n, c, on) for n, c, on, _ in boxes])
            flips, already = collection_ticks([(n, on) for n, _, on, _ in boxes], name, elsewhere)
            if already:
                _close_picker(w)
                return "already there"
            if flips is None:
                # "Create and Add" also saves whatever is ticked (the pre-ticked
                # Default Collection too), so untick the suggestion first.
                if not elsewhere:
                    for n, _, on, e in boxes:
                        if on:
                            e.iface_toggle.Toggle()
                            time.sleep(0.4)
                    if any(on for _, _, on, _ in _picker_boxes(w)):
                        raise StudioMakerWorldError("Couldn't untick MakerWorld's suggested collection")
                _create_collection(w, hwnd, name)
                if not _texts(w, "Add this model to a collection"):
                    return "added"
                boxes = _picker_boxes(w)
                flips, already = collection_ticks([(n, on) for n, _, on, _ in boxes], name, elsewhere)
                if flips is None:
                    raise StudioMakerWorldError(f"The '{name}' collection didn't appear after creating it")
            elems = {n: e for n, _, _, e in boxes}
            for n in flips:
                elems[n].iface_toggle.Toggle()
                time.sleep(0.4)
            now = {n: on for n, _, on, _ in _picker_boxes(w)}
            if not now.get(name):
                raise StudioMakerWorldError(f"Couldn't tick '{name}' in MakerWorld's picker")
            _invoke(_button(w, "Done"))
            if not _wait(lambda: not _texts(w, "Add this model to a collection"), 10):
                raise StudioMakerWorldError("MakerWorld's collection picker didn't close after Done")
            return "added"
        except Exception:
            _close_picker(w)  # never leave it half-done; nothing is saved without Done
            raise
