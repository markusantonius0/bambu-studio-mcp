"""Resolve Bambu Studio system presets into flat, self-contained JSON.

Bambu Studio's CLI does not follow `inherits` / `include` for files passed on
the command line, so every preset handed to it must be fully merged first.
"""

from __future__ import annotations

import difflib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from . import config

Kind = Literal["machine", "process", "filament"]
_META_KEYS = {"inherits", "include", "instantiation"}


class UnknownPreset(KeyError):
    def __init__(self, kind: str, name: str, suggestions: list[str]):
        self.kind, self.name, self.suggestions = kind, name, suggestions
        hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
        super().__init__(f"Unknown {kind} preset '{name}'.{hint}")

    def __str__(self) -> str:  # KeyError quotes its arg; keep it readable
        return self.args[0]


@lru_cache(maxsize=3)
def _index(kind: str) -> dict[str, Path]:
    """Preset name -> file, for one kind (templates and includes too)."""
    idx: dict[str, Path] = {}
    for path in (config.PROFILES_DIR / kind).rglob("*.json"):
        try:
            name = json.loads(path.read_text(encoding="utf-8")).get("name")
        except (OSError, ValueError, AttributeError):
            continue
        if name:
            idx[name] = path
    return idx


@lru_cache(maxsize=4096)
def _load(kind: str, name: str) -> dict[str, Any]:
    path = _index(kind).get(name)
    if path is None:
        raise UnknownPreset(kind, name, difflib.get_close_matches(name, _index(kind), n=5, cutoff=0.4))
    return json.loads(path.read_text(encoding="utf-8"))


def resolve(kind: Kind, name: str) -> dict[str, Any]:
    """Return the fully merged preset (parents, then includes, then own keys)."""
    return _resolve(kind, name, ())


def _resolve(kind: str, name: str, seen: tuple[str, ...]) -> dict[str, Any]:
    if name in seen:
        raise ValueError(f"Preset inheritance cycle: {' -> '.join(seen + (name,))}")
    raw = _load(kind, name)
    merged: dict[str, Any] = {}
    if raw.get("inherits"):
        merged.update(_resolve(kind, raw["inherits"], seen + (name,)))
    for inc in raw.get("include", []) or []:
        merged.update({k: v for k, v in _resolve(kind, inc, seen + (name,)).items() if k not in ("name", "type")})
    merged.update({k: v for k, v in raw.items() if k not in _META_KEYS})
    for k in _META_KEYS:
        merged.pop(k, None)
    return merged


def list_presets(kind: Kind, compatible_with: str | None = None) -> list[str]:
    """Instantiable presets of a kind, optionally only those compatible with a machine preset."""
    out = []
    for name in _index(kind):
        raw = _load(kind, name)
        if str(raw.get("instantiation", "false")).lower() != "true":
            continue
        if compatible_with and kind != "machine":
            compat = resolve(kind, name).get("compatible_printers") or []
            if compat and compatible_with not in compat:
                continue
            if not compat and kind == "filament" and "@BBL" in name and not name.endswith(_suffix(compatible_with)):
                continue
        out.append(name)
    return sorted(out)


def _suffix(machine: str) -> str:
    # "Bambu Lab A1 0.4 nozzle" -> "@BBL A1" ; used only as a fallback filter
    model = machine.replace("Bambu Lab ", "").split(" 0.")[0]
    return f"@BBL {model}"


def machine_model(name: str) -> dict[str, Any]:
    """The model description behind the machine presets (its usual plate, unsupported plates)."""
    path = _index("machine").get(name)
    return json.loads(path.read_text(encoding="utf-8")) if path else {}


def write_flat(kind: Kind, name: str, overrides: dict[str, Any] | None, dest: Path) -> Path:
    """Write a flattened preset (with overrides applied).

    It keeps the system name and `"from": "system"`: Bambu Studio's CLI rejects
    flattened "user" presets as incompatible with the machine (return code -17).
    """
    data = resolve(kind, name)
    data.update(overrides or {})
    data["from"] = "system"
    data["name"] = name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return dest
