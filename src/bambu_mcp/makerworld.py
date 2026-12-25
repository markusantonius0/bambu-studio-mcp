"""MakerWorld (Bambu Lab's model site): search and model details through its public JSON API.

- No sign-in here: search and model data are public. Downloads need the user's sign-in and go through
  Studio's built-in MakerWorld page (studio_ui/makerworld.py); the API's download endpoint is never called.
- Requests carry a generic browser User-Agent and nothing about the user.
- A profile "fits" when it lists the user's printer model with their nozzle size, either made for it or
  under "also runs on".
"""

from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import printers, settings

API = "https://makerworld.com/api/v1"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
TIMEOUT_S = 20
CACHE_S = 600
SORTS = ("relevance", "downloads", "likes", "prints")


class MakerWorldError(RuntimeError):
    pass


# ---------------------------------------------------------------- data


@dataclass
class Profile:
    id: int
    title: str
    made_for: str
    also_runs_on: list[str]
    time_s: int | None
    grams: float | None
    filaments: list[dict]
    needs_ams: bool
    is_default: bool
    downloads: int
    prints: int
    nozzle: float | None = None
    runs: list[tuple[str, float | None]] = field(default_factory=list)  # (printer code, nozzle); first: made for
    pictures: list[str] = field(default_factory=list)

    @property
    def fits(self) -> str | None:
        """"made for P1S" / "also runs on P1S" for the user's own printer and nozzle, else None."""
        me = printers.current()
        want = (me.code, _num(settings.load()["printer"]["nozzle"]))
        if want not in self.runs:
            return None
        return f"made for {me.short}" if self.runs[0] == want else f"also runs on {me.short}"


@dataclass
class Hit:
    id: int
    title: str
    creator: str
    cover: str
    likes: int
    downloads: int
    prints: int
    license: str
    blocked: str | None


@dataclass
class Model:
    id: int
    title: str
    creator: str
    license: str
    summary_text: str
    tags: list[str]
    cover: str
    pictures: list[str]
    profiles: list[Profile]
    blocked: str | None
    url: str

    def profile(self, profile_id: int) -> Profile | None:
        return next((p for p in self.profiles if p.id == profile_id), None)


# ---------------------------------------------------------------- parsing (pure)


def blocked_reason(d: dict) -> str | None:
    """Why a model can't be downloaded for the user (paid / points), else None.

    `isExclusive` is not a reason: it's MakerWorld's badge for models published only
    there, and those are free.
    """
    paid = d.get("paidSetting") or {}
    if isinstance(paid, dict) and paid.get("isPaid"):
        return "it's a paid model"
    if d.get("isPointRedeemable") or d.get("is_point_redeemable"):
        return "it's redeemed with MakerWorld points"
    return None


def _text(summary: str, limit: int = 1500) -> str:
    t = re.sub(r"<\s*(br|/p|/li|/h\d)\s*/?>", "\n", summary or "", flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", "", t))
    t = re.sub(r"\n\s*\n+", "\n", t).strip()
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "…"


def _num(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _profile(i: dict) -> Profile:
    mi = (i.get("extention") or {}).get("modelInfo") or {}
    comp = mi.get("compatibility") or {}
    others = mi.get("otherCompatibility") or []
    time_s = _num(i.get("prediction"))
    grams = _num(i.get("weight"))
    return Profile(
        id=int(i["id"]),
        title=i.get("title") or "",
        made_for=comp.get("devProductName") or "",
        also_runs_on=[c.get("devProductName") for c in others if c.get("devProductName")],
        time_s=int(time_s) if time_s is not None else None,
        grams=grams,
        filaments=[
            {"type": f.get("type"), "color": f.get("color"), "grams": _num(f.get("usedG"))}
            for f in i.get("instanceFilaments") or []
        ],
        needs_ams=bool(i.get("needAms")),
        is_default=bool(i.get("isDefault")),
        downloads=int(i.get("downloadCount") or 0),
        prints=int(i.get("printCount") or 0),
        nozzle=_num(comp.get("nozzleDiameter")),
        runs=[(c.get("devModelName") or "", _num(c.get("nozzleDiameter"))) for c in [comp, *others]],
        pictures=[p["url"] for p in i.get("pictures") or [] if isinstance(p, dict) and p.get("url")],
    )


def _order(p: Profile) -> tuple:
    fits = p.fits or ""
    return (0 if fits.startswith("made") else 1 if fits else 2, not p.is_default)


def parse_hit(d: dict) -> Hit | None:
    if d.get("nsfw"):
        return None
    return Hit(
        id=int(d["id"]),
        title=d.get("title") or "",
        creator=(d.get("designCreator") or {}).get("name") or "",
        cover=d.get("cover") or "",
        likes=int(d.get("likeCount") or 0),
        downloads=int(d.get("downloadCount") or 0),
        prints=int(d.get("printCount") or 0),
        license=d.get("license") or "",
        blocked=blocked_reason(d),
    )


def parse_model(d: dict) -> Model:
    profiles = sorted((_profile(i) for i in d.get("instances") or []), key=_order)
    pics = [d.get("coverUrl")] if d.get("coverUrl") else []
    for p in profiles:
        pics += [u for u in p.pictures if u not in pics]
    return Model(
        id=int(d["id"]),
        title=d.get("title") or "",
        creator=(d.get("designCreator") or {}).get("name") or "",
        license=d.get("license") or "",
        summary_text=_text(d.get("summary") or ""),
        tags=list(d.get("tags") or []),
        cover=d.get("coverUrl") or "",
        pictures=pics,
        profiles=profiles,
        blocked=blocked_reason(d),
        url=f"https://makerworld.com/en/models/{int(d['id'])}",
    )


def sort_hits(hits: list[Hit], sort: str) -> list[Hit]:
    if sort == "relevance":
        return list(hits)
    if sort not in SORTS:
        raise ValueError(f"sort must be one of {SORTS}")
    return sorted(hits, key=lambda h: getattr(h, sort), reverse=True)


# ---------------------------------------------------------------- network


def fetch_json(path: str, params: dict | None = None) -> dict:
    url = f"{API}/{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise MakerWorldError("MakerWorld has no such model (404)") from e
        raise MakerWorldError(f"MakerWorld answered HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise MakerWorldError(f"MakerWorld couldn't be reached: {getattr(e, 'reason', e)}") from e
    try:
        return json.loads(body)
    except ValueError as e:
        raise MakerWorldError("MakerWorld sent something that isn't JSON (the API may have changed)") from e


IMAGE_HOSTS = ("makerworld.bblmw.com", "public-cdn.bblmw.com")


def fetch_image(url: str):
    """A MakerWorld picture as a BGR array, or None (other hosts are never fetched)."""
    import cv2
    import numpy as np

    u = urllib.parse.urlparse(url or "")
    if u.scheme != "https" or u.hostname not in IMAGE_HOSTS:
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            data = r.read()
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        return img
    except Exception:  # noqa: BLE001 - a missing picture is not an error
        return None


def contact_sheet(images: list, cols: int = 5, cell: int = 220):
    """Numbered grid (1..n) of pictures, each fitted into a cell; grey where a picture is missing."""
    import cv2
    import numpy as np

    rows = max(1, -(-len(images) // cols))
    sheet = np.full((rows * cell, cols * cell, 3), 128, np.uint8)
    for n, img in enumerate(images):
        y0, x0 = (n // cols) * cell, (n % cols) * cell
        if img is not None and img.size:
            h, w = img.shape[:2]
            s = (cell - 8) / max(h, w)
            small = cv2.resize(img[..., :3], (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
            sh, sw = small.shape[:2]
            oy, ox = y0 + (cell - sh) // 2, x0 + (cell - sw) // 2
            sheet[oy : oy + sh, ox : ox + sw] = small
        label = str(n + 1)
        cv2.rectangle(sheet, (x0 + 4, y0 + 4), (x0 + 16 + 22 * len(label), y0 + 44), (255, 255, 255), -1)
        cv2.putText(sheet, label, (x0 + 10, y0 + 36), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 2, cv2.LINE_AA)
    return sheet


def search(query: str, limit: int = 10, offset: int = 0) -> tuple[int, list[Hit]]:
    d = fetch_json("search-service/select/design2", {"keyword": query, "limit": limit, "offset": offset})
    hits = [h for h in (parse_hit(x) for x in d.get("hits") or []) if h is not None]
    return int(d.get("total") or 0), hits


_cache: dict[int, tuple[float, Model]] = {}


def model(model_id: int) -> Model:
    hit = _cache.get(model_id)
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    try:
        m = parse_model(fetch_json(f"design-service/design/{int(model_id)}"))
    except (KeyError, TypeError) as e:
        raise MakerWorldError(f"MakerWorld's model data didn't look as expected ({e!r})") from e
    _cache[model_id] = (time.time(), m)
    return m


# ---------------------------------------------------------------- the user's collection (bookkeeping, optional)
#
# With this extra on, MakerWorld models printed through this server go into a collection the user names,
# once the print finishes. The finish is only written down here; the Studio work happens later
# (makerworld_collect_pending), never mid-print.


def collection() -> str:
    return settings.load()["collection_name"].strip()


_last_status = None


def track(s) -> None:
    """Called with every status read: notes a finished MakerWorld print. Never raises."""
    from .studio_ui.send import active_print

    global _last_status
    try:
        active = active_print()
        if not active or not active.get("makerworld"):
            return
        if s.in_print:
            _last_status = s
        elif _last_status is not None:
            note_pending(finished_print(_last_status, s, active))
            _last_status = None
    except (OSError, ValueError, KeyError):
        pass


def _pending_file():
    from . import config

    return config.DATA_DIR / "makerworld_pending.json"


def _collected_file():
    from . import config

    return config.DATA_DIR / "makerworld_collected.json"


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def finished_print(prev, s, active: dict | None) -> dict | None:
    """The pending entry when a MakerWorld print this server sent has just finished successfully, else None.

    `prev` and `s` are consecutive DeviceStatus reads; `active` is data/active_print.json.
    """
    if prev is None or s is None or not active or not active.get("makerworld"):
        return None
    if not prev.in_print or s.in_print:
        return None
    stage = (s.stage or "").lower()
    # A finish shows as "Finished", or a blank stage with all layers done.
    done = stage.startswith("finish") or (
        stage == "" and (s.percent or 0) >= 100 and s.layer is not None and s.layer == s.total_layers
    )
    if not done:
        return None
    # The printer may name the job after the project's title.
    if prev.job not in (active.get("job"), active.get("printer_job")):
        return None
    m = active["makerworld"]
    return {"model_id": m.get("model_id"), "title": m.get("title"), "job": active["job"],
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def pending() -> list[dict]:
    return _read(_pending_file(), [])


def note_pending(entry: dict | None) -> bool:
    """Remember a finished MakerWorld print for the collection. False if nothing new to do."""
    if not entry or entry.get("model_id") is None:
        return False
    mid = str(entry["model_id"])
    if mid in _read(_collected_file(), {}) or any(str(p.get("model_id")) == mid for p in pending()):
        return False
    _write(_pending_file(), [*pending(), entry])
    return True


def mark_collected(model_id: int) -> None:
    col = _read(_collected_file(), {})
    col[str(model_id)] = time.strftime("%Y-%m-%dT%H:%M:%S")
    _write(_collected_file(), col)
    _write(_pending_file(), [p for p in pending() if str(p.get("model_id")) != str(model_id)])
