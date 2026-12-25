"""Search slicer settings: current effective values plus guide text."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .. import catalog, config, printers, profiles
from .. import settings as _settings

GUIDE_PATH = Path(__file__).with_name("guide.md")


def guide_text() -> str:
    """The guide, with the parts for other kinds of printer left out and the printer's values filled in."""
    m, nozzle = printers.current(), _settings.load()["printer"]["nozzle"]
    return _guide(m, nozzle, _settings.feature("auto_eject"))


@lru_cache(maxsize=4)
def _guide(m, nozzle: str, eject: bool) -> str:
    kinds = {"open": not m.enclosed, "enclosed": m.enclosed, "bed-y": m.bed_moves_y, "bed-z": not m.bed_moves_y, "eject": eject}
    text = re.sub(r"<!-- if ([\w-]+) -->\n(.*?)<!-- end -->\n", lambda x: x.group(2) if kinds[x.group(1)] else "",
                  GUIDE_PATH.read_text(encoding="utf-8"), flags=re.S)
    d = printers.defaults(m, nozzle if nozzle in m.nozzle_sizes else m.nozzle_sizes[0])
    machine = profiles.resolve("machine", d["machine"])
    first = lambda v: v[0] if isinstance(v, list) else v  # noqa: E731
    values = {
        "PRINTER": m.name, "NOZZLE": nozzle, "PROCESS": d["process"], "FILAMENT": d["filament"], "PLATE": m.plate,
        "SIZE": " × ".join(f"{v:g}" for v in (*m.bed_mm, m.height_mm)) + " mm", "NOZZLE_MAX": m.nozzle_max, "BED_MAX": m.bed_max,
        "ROD": f"{float(first(machine.get('extruder_clearance_height_to_rod', 0))):g}",
        "RADIUS": f"{float(first(machine.get('extruder_clearance_max_radius', 0))):g}",
        "PRESETS": ", ".join(f"`{x}`" for x in profiles.list_presets("process", d["machine"])),
    }
    return re.sub(r"\{\{(\w+)\}\}", lambda x: str(values[x.group(1)]), text)


def _sections() -> list[tuple[str, list[str], str]]:
    return _parse(guide_text())


@lru_cache(maxsize=4)
def _parse(text: str) -> list[tuple[str, list[str], str]]:
    """(title, keys, body) for each ### section of the guide."""
    out = []
    for block in re.split(r"^### ", text, flags=re.M)[1:]:
        title, _, body = block.partition("\n")
        m = re.search(r"^keys:\s*(.+)$", body, flags=re.M)
        keys = [k.strip() for k in m.group(1).split(",")] if m and not m.group(1).startswith("(") else []
        out.append((title.strip(), keys, body.strip()))
    return out


def _guide_for(key: str) -> tuple[str, str]:
    for title, keys, body in _sections():
        if key in keys:
            # The paragraph mentioning the key, else the whole section
            for para in body.split("\n\n"):
                if f"`{key}`" in para:
                    return title, para.strip()
            return title, body
    return "", ""


def lookup_setting(
    query: str,
    machine: str = "",
    process: str = "",
    filament: str = "",
    limit: int = 15,
) -> list[dict[str, Any]]:
    """Find settings whose key or guide text matches `query` (case-insensitive)."""
    q = query.lower().strip().replace(" ", "_")
    words = [w for w in re.split(r"[\s_]+", query.lower()) if w]
    m = profiles.resolve("machine", machine or config.DEFAULT_MACHINE)
    p = profiles.resolve("process", process or config.DEFAULT_PROCESS)
    f = profiles.resolve("filament", filament or config.DEFAULT_FILAMENT)
    full = catalog.catalog()

    def value(k):
        for src, d in (("process", p), ("filament", f), ("machine", m)):
            if k in d:
                return d[k], src
        return full.get(k), "default"

    scored: list[tuple[int, str]] = []
    for k in set(full) | set(p) | set(f):
        if k in ("name", "type", "from", "setting_id", "compatible_printers"):
            continue
        score = 0
        if k == q:
            score = 100
        elif q in k:
            score = 50
        elif words and all(w in k for w in words):
            score = 40
        else:
            title, para = _guide_for(k)
            text = (title + " " + para).lower()
            if words and all(w in text for w in words):
                score = 20
        if score:
            if _guide_for(k)[1]:
                score += 5
            scored.append((score, k))
    scored.sort(key=lambda s: (-s[0], s[1]))
    results = []
    for _, k in scored[:limit]:
        v, src = value(k)
        title, para = _guide_for(k)
        if isinstance(v, str) and len(v) > 200:
            v = v[:200] + "…"
        results.append({"key": k, "value": v, "source": src, "topic": title, "guide": para})
    return results
