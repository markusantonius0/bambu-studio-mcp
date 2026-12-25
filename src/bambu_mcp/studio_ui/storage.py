"""Print a file from the printer's own storage (Device > Storage > Model).

Used by the A1's bed guard to restart a stuck start of a print this server didn't send.

How the page is built (Studio 02.09.01):
- Storage has Timelapse / Model tabs; Model lists the printer's files as cards
  in one custom-drawn panel (no UIA per card), newest first, ~3 per row. Each
  card: a thumbnail, then a white band with the (truncated, "...") file name
  and a line with the print time ("1h37m") and grams.
- Clicking a thumbnail shows "Delete | Print" across the bottom of it (Delete
  left, Print right). Print opens the same "Send print job" dialog as a normal
  send: time, grams, one filament box per filament (Studio maps them to AMS
  slots by itself, e.g. A1 for a file whose filament was A2 when sent), and the
  Timelapse / Auto Bed Leveling / Flow Dynamics switches.
- Mouse-wheel messages posted to the card panel scroll it (~105 px a notch).
- Names and times are read with Windows' OCR (ocr.ps1). Underscores read as
  spaces and l/1, o/0 get mixed up, so names are compared loosely.
- The AMS drawing on the Status page is a web view: each spool is a UIA button
  ("A1 PLA", "A3", "Ext TPU"); the loaded slot's feed path is drawn thick
  black from that spool to the trunk between the two spool rows.

Never click Delete: Print is only clicked where OCR reads "Print", in the right
half of the selected card.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .. import imgio
from ..capture import grab_window
from .device import _click, studio_windows, window_text

OCR_PS1 = Path(__file__).with_name("ocr.ps1")
PAGE_NOTCHES = 10  # wheel notches per page (~1050 px, a bit less than a screenful)
MAX_PAGES = 8


class StorageError(RuntimeError):
    pass


# ---------------------------------------------------------------- OCR


@dataclass
class Line:
    left: int
    top: int
    right: int
    bottom: int
    text: str

    @property
    def cx(self) -> int:
        return (self.left + self.right) // 2

    @property
    def cy(self) -> int:
        return (self.top + self.bottom) // 2


def ocr(img: np.ndarray) -> list[Line]:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "ocr.png"
        imgio.write(p, img)
        out = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(OCR_PS1), str(p)],
            capture_output=True, text=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    lines = []
    for row in out.splitlines():
        parts = row.split("\t", 4)
        if len(parts) == 5 and all(x.lstrip("-").isdigit() for x in parts[:4]):
            lines.append(Line(*map(int, parts[:4]), parts[4].strip()))
    return lines


# ---------------------------------------------------------------- cards (pure)


@dataclass
class Card:
    name: str
    minutes: int | None
    info: tuple[int, int, int, int]  # white name band (left, top, right, bottom), window px
    time_text: str = ""

    @property
    def key(self) -> tuple[str, int | None]:
        return norm(self.name), self.minutes


def parse_minutes(text: str) -> int | None:
    """'1h37m', '@ lh37m', '(E) 22m', '14m48s', '-1h 5min' -> minutes."""
    t = re.sub(r"\s+", "", text.lower()).replace("l", "1").replace("o", "0").replace("i", "1")
    m = re.search(r"(?:(\d+)h)?(\d+)m", t) or re.search(r"(\d+)h()", t)
    if not m:
        return None
    return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)


def norm(name: str) -> str:
    """Loose form of a file / job name for comparing OCR text with Studio's job name."""
    n = name.strip().lower()
    n = re.sub(r"(\.\.\.|…)$", "", n)
    n = re.sub(r"(\.gcode)?\.3mf$|\.gcode$", "", n)
    n = n.translate(str.maketrans({"l": "1", "i": "1", "|": "1", "o": "0"}))
    return re.sub(r"[^a-z0-9]", "", n)


def name_matches(card_name: str, job: str) -> bool:
    truncated = card_name.strip().endswith(("...", "…"))
    c, j = norm(card_name), norm(job)
    if len(c) < 6 or not j:
        return False
    return j.startswith(c) if truncated else j == c


def find_info_bands(img: np.ndarray, top: int = 300) -> list[tuple[int, int, int, int]]:
    """The white name bands of the fully visible cards (left, top, right, bottom)."""
    white = (img[..., :3].min(axis=2) >= 250).astype(np.uint8)
    white[:top] = 0
    n, _, stats, _ = cv2.connectedComponentsWithStats(white, 8)
    h = img.shape[0]
    bands = []
    for i in range(1, n):
        x, y, w, hh, _ = stats[i]
        if w > 300 and 80 < hh < 260 and y + hh < h - 5:
            bands.append((int(x), int(y), int(x + w), int(y + hh)))
    return sorted(bands, key=lambda b: (b[1] // 50, b[0]))


def cards_from(lines: list[Line], bands: list[tuple[int, int, int, int]]) -> list[Card]:
    cards = []
    for b in bands:
        inside = sorted((ln for ln in lines if b[0] <= ln.cx < b[2] and b[1] <= ln.cy < b[3]), key=lambda ln: (ln.top, ln.left))
        if not inside:
            continue
        # Rows: OCR may split one name at a hyphen into two lines on the same row.
        rows: list[list[Line]] = []
        for ln in inside:
            if rows and abs(rows[-1][0].cy - ln.cy) < 15:
                rows[-1].append(ln)
            else:
                rows.append([ln])
        texts = ["".join(x.text for x in sorted(r, key=lambda x: x.left)) for r in rows]
        name = texts[0]
        time_text = " ".join(texts[1:])
        cards.append(Card(name=name, minutes=parse_minutes(time_text), info=b, time_text=time_text))
    return cards


def choose_card(cards: list[Card], job: str, remaining_min: int | None) -> tuple[Card | None, str]:
    """The card for `job`, or (None, why not). Cards with the same name and time count as one file."""
    cands = [c for c in cards if name_matches(c.name, job)]
    if not cands:
        return None, f"no file on the printer's storage matches '{job}'"
    if remaining_min is not None:
        near = [c for c in cands if c.minutes is not None and abs(c.minutes - remaining_min) <= max(2, remaining_min // 25)]
        if near:
            cands = near
    kinds = {c.key for c in cands}
    if len(kinds) > 1:
        seen = ", ".join(f"{c.name} ({c.time_text})" for c in cands)
        return None, f"more than one stored file could be '{job}': {seen}"
    return cands[0], "ok"


# ---------------------------------------------------------------- loaded AMS slot (pure)


def loaded_slot(img: np.ndarray, spools: dict[str, tuple[int, int, int, int]]) -> str | None:
    """Which AMS slot's feed path is drawn (thick black) on the Status page, or None.

    `spools`: slot name -> spool button rect (left, top, right, bottom) in window
    px, for the AMS slots (A1..A4) in two rows. The path leaves the loaded spool
    towards the gap between the rows, then runs along it: so the loaded slot's
    column has a long dark run from the gap to that spool, the others only the
    thin horizontal crossing.
    """
    if len(spools) < 2:
        return None
    mids = {k: (t + b) / 2 for k, (l, t, r, b) in spools.items()}
    split = (max(mids.values()) + min(mids.values())) / 2
    top_row = {k for k, m in mids.items() if m < split}
    gap0 = max(spools[k][3] for k in top_row)
    gap1 = min(spools[k][1] for k in spools if k not in top_row)
    gap = max(gap1 - gap0, 10)
    best, best_len = None, 0
    for x in sorted({(spools[k][0] + spools[k][2]) // 2 for k in spools}):
        col = img[:, x - 3 : x + 4, :3].max(axis=2).min(axis=1) < 70
        y0 = y1 = None
        for y in range(gap0 - 2, gap1 + 3):  # a dark run that touches the gap...
            if 0 <= y < len(col) and col[y]:
                y0 = y1 = y
                break
        if y0 is None:
            continue
        while y0 > 0 and col[y0 - 1]:  # ...extended both ways
            y0 -= 1
        while y1 < len(col) - 1 and col[y1 + 1]:
            y1 += 1
        length = y1 - y0
        # The crossing alone is the line's thickness (~0.18 of the gap on the real page);
        # a feed line to a spool is at least ~0.4 of it (a top-row spool sits close to the trunk).
        if length < 0.35 * gap or length <= best_len:
            continue
        down = (y1 - gap0) > (gap1 - y0)  # it reaches into the lower row
        row = [k for k in spools if (k in top_row) != down]
        hit = [k for k in row if spools[k][0] <= x < spools[k][2]]
        if hit:
            best, best_len = hit[0], length
    return best


# ---------------------------------------------------------------- Studio window


def _window(pid: int):
    from pywinauto import Desktop

    return Desktop(backend="uia").window(handle=studio_windows(pid)[0].handle)


def read_loaded_slot(pid: int) -> str | None:
    """The loaded slot from the server's Studio window (Device > Status must be showing)."""
    w = _window(pid)
    wr = w.rectangle()
    spools = {}
    for e in w.descendants(control_type="Button"):
        m = re.fullmatch(r"(A\d)( .*)?", e.element_info.name or "")
        r = e.rectangle()
        if m and r.height() > 100:
            spools[m.group(1)] = (r.left - wr.left, r.top - wr.top, r.right - wr.left, r.bottom - wr.top)
    img = grab_window(w.handle)
    if img is None:
        return None
    return loaded_slot(img, spools)


def _post_click(hwnd: int, x: int, y: int) -> None:
    """Click at window-client (x, y) of `hwnd` with posted messages (works lid closed)."""
    from .send import u

    lp = (y << 16) | (x & 0xFFFF)
    u.PostMessageW(hwnd, 0x0200, 0, lp)
    time.sleep(0.3)
    u.PostMessageW(hwnd, 0x0201, 1, lp)
    time.sleep(0.08)
    u.PostMessageW(hwnd, 0x0202, 0, lp)


class StoragePage:
    """The Model tab of Device > Storage in the server's own Studio window."""

    def __init__(self, pid: int):
        from .printer import show_device_section

        self.pid = pid
        if not show_device_section(pid, "Storage"):
            raise StorageError("Device > Storage wasn't found in Studio's side bar")
        time.sleep(3)
        w = _window(pid)
        self.top = w.handle
        wr = w.rectangle()
        self.origin = (wr.left, wr.top)
        model = [e for e in w.descendants() if e.element_info.name == "Model" and e.rectangle().left - wr.left > 400]
        if not model:
            raise StorageError("The Storage page's Model tab wasn't found")
        _click(model[0].handle)
        panes = [
            e for e in w.descendants(control_type="Pane")
            if e.rectangle().left - wr.left > 400 and e.rectangle().top - wr.top > 250 and e.rectangle().width() > 0.6 * wr.width()
        ]
        if not panes:
            raise StorageError("The Storage page's file panel wasn't found")
        self.panel = min(panes, key=lambda e: e.rectangle().width() * e.rectangle().height())
        self.panel_top = self.panel.rectangle().top - wr.top
        for _ in range(10):  # wait for the cards to load
            time.sleep(2)
            if self.cards():
                return
        raise StorageError("No files showed on the Storage page's Model tab")

    def shot(self) -> np.ndarray:
        img = grab_window(self.top)
        if img is None:
            raise StorageError("Couldn't capture Studio's window")
        return img

    def cards(self) -> list[Card]:
        img = self.shot()
        return cards_from(ocr(img), find_info_bands(img, self.panel_top))

    def scroll(self, notches: int) -> None:
        from .send import u

        r = self.panel.rectangle()
        cx, cy = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        step = -120 if notches > 0 else 120
        for _ in range(abs(notches)):
            u.PostMessageW(self.panel.handle, 0x020A, (step << 16) & 0xFFFFFFFF, (cy << 16) | cx)
            time.sleep(0.05)
        time.sleep(1.5)

    def to_top(self) -> None:
        self.scroll(-MAX_PAGES * PAGE_NOTCHES - 10)

    def scan(self) -> list[tuple[int, Card]]:
        """(page, card) for every card, page by page from the top."""
        self.to_top()
        out: list[tuple[int, Card]] = []
        last = None
        for page in range(MAX_PAGES):
            if page:
                self.scroll(PAGE_NOTCHES)
            cards = self.cards()
            keys = [c.key for c in cards]
            if keys == last:
                break  # the end of the list
            last = keys
            out += [(page, c) for c in cards]
        return out

    def find(self, job: str, remaining_min: int | None) -> tuple[int, Card]:
        found = self.scan()
        card, why = choose_card([c for _, c in found], job, remaining_min)
        if card is None:
            raise StorageError(why)
        page = next(p for p, c in found if c is card)
        return page, card

    def open_print_dialog(self, page: int, want: Card):
        """Select the card and press its Print. Returns (dialog hwnd, UIA dialog, before-set)."""
        from pywinauto import Desktop

        from .send import _top_windows

        self.to_top()
        if page:
            self.scroll(page * PAGE_NOTCHES)
        here = [c for c in self.cards() if c.key == want.key]
        if not here:
            raise StorageError(f"'{want.name}' wasn't on the Storage page any more")
        card = here[0]
        l, t, r, b = card.info
        ox, oy = self._panel_offset()
        _post_click(self.panel.handle, (l + r) // 2 - ox, t - 220 - oy)  # the thumbnail: selects the card
        time.sleep(1.5)
        img = self.shot()
        band = [ln for ln in ocr(img) if l <= ln.cx < r and t - 130 <= ln.cy < t]
        prints = [ln for ln in band if ln.text.strip().lower() == "print" and ln.cx > (l + r) // 2]
        if len(prints) != 1 or not any(ln.text.strip().lower() == "delete" and ln.cx < (l + r) // 2 for ln in band):
            raise StorageError(f"The card's Delete | Print buttons weren't where expected (saw {[x.text for x in band]})")
        before = set(_top_windows(self.pid))
        p = prints[0]
        _post_click(self.panel.handle, p.cx - ox, p.cy - oy)
        for _ in range(20):
            time.sleep(1)
            new = [h for h in _top_windows(self.pid) if h not in before and window_text(h) == "Send print job"]
            if new:
                return new[0], Desktop(backend="uia").window(handle=new[0]), before
        raise StorageError("Print on the storage card didn't open the 'Send print job' dialog")

    def _panel_offset(self) -> tuple[int, int]:
        r = self.panel.rectangle()
        return r.left - self.origin[0], r.top - self.origin[1]


# ---------------------------------------------------------------- restart steps


def check_card(pid: int, job: str, remaining_min: int | None) -> dict:
    """Before cancelling anything: find `job`'s file and open its Print dialog to check it.

    Returns {"page", "card", "dialog_minutes", "filaments"}; raises StorageError
    if the file can't be told apart, or isn't a single-filament job.
    """
    from .send import _dialog_texts, filament_boxes, u

    sp = StoragePage(pid)
    try:
        page_no, card = sp.find(job, remaining_min)
        hwnd, dlg, _ = sp.open_print_dialog(page_no, card)
        try:
            n = len(filament_boxes(dlg))
            texts = _dialog_texts(dlg)
        finally:
            u.PostMessageW(hwnd, 0x10, 0, 0)  # close: this is only a look
            time.sleep(1)
    finally:
        _back_to_status(pid)
    dmin = next((parse_minutes(t) for t in texts if re.fullmatch(r"\s*(\d+h)?\d+m(\d+s)?\s*", t)), None)
    if n != 1:
        raise StorageError(f"'{card.name}' uses {n} filaments; only single-filament prints are restarted")
    if dmin is not None and card.minutes is not None and abs(dmin - card.minutes) > 1:
        raise StorageError(f"The Print dialog says {dmin} min but the card said {card.minutes} min")
    return {"page": page_no, "card": card, "dialog_minutes": dmin, "filaments": n}


def print_card(pid: int, page_no: int, card: Card, ams_slot: str) -> dict:
    """Print a stored file (checked by check_card) on `ams_slot`."""
    from datetime import datetime

    from .. import config
    from .send import drive_dialog

    sp = StoragePage(pid)
    try:
        hwnd, dlg, before = sp.open_print_dialog(page_no, card)
        shot = config.DATA_DIR / "frames" / f"storage_send-{datetime.now():%Y%m%d-%H%M%S}.png"
        res = drive_dialog(pid, hwnd, dlg, before, shot, {}, ams_slot)
    finally:
        _back_to_status(pid)
    started = res.pop("started")
    return {**res, "file": card.name, "printer_job_name": started.job if started else None}


def _back_to_status(pid: int) -> None:
    from .printer import show_device_section

    try:
        show_device_section(pid, "Status")
    except Exception:  # noqa: BLE001 - device_page() also recovers from this
        pass
