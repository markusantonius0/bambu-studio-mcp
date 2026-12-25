"""Full catalogue of slicer settings with their effective values.

System preset JSONs only contain keys that differ from Bambu Studio's built-in
defaults, so the complete key set is taken from the CONFIG_BLOCK that Studio
writes into every G-code file. It is generated once (by slicing a tiny cube with
the default presets) and cached per Studio version.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from . import config, profiles
from .settings import write_json

_CUBE = Path(__file__).parent / "assets" / "cube.stl"


def parse_config_block(gcode: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    inside = False
    with gcode.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("; CONFIG_BLOCK_START"):
                inside = True
                continue
            if line.startswith("; CONFIG_BLOCK_END"):
                break
            if inside and line.startswith("; ") and " = " in line:
                k, v = line[2:].rstrip("\n").split(" = ", 1)
                out[k] = v
    return out


def _studio_version() -> str:
    try:
        return str(int(config.STUDIO_EXE.stat().st_mtime))
    except OSError:
        return "unknown"


def _cache_file(machine: str) -> Path:
    return config.DATA_DIR / "catalog" / f"{machine}.json"


def catalog() -> dict[str, str]:
    """All setting keys -> effective value for the user's default presets."""
    return _catalog(config.DEFAULT_MACHINE, config.DEFAULT_PROCESS, config.DEFAULT_FILAMENT)


@lru_cache(maxsize=4)
def _catalog(machine: str, process: str, filament: str) -> dict[str, str]:
    cache = _cache_file(machine)
    made_from = [_studio_version(), process, filament]
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("made_from") == made_from:
            return data["settings"]
    except (OSError, ValueError):
        pass
    settings = _generate(machine, process, filament)
    write_json(cache, {"made_from": made_from, "settings": settings})
    return settings


def _generate(machine: str, process: str, filament: str) -> dict[str, str]:
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        m = profiles.write_flat("machine", machine, None, t / "m.json")
        p = profiles.write_flat("process", process, None, t / "p.json")
        f = profiles.write_flat("filament", filament, None, t / "f.json")
        cmd = [
            str(config.STUDIO_EXE), "--slice", "0", "--arrange", "1",
            "--load-settings", f"{m};{p}", "--load-filaments", str(f),
            "--outputdir", str(t), str(_CUBE),
        ]
        subprocess.run(cmd, cwd=t, capture_output=True, timeout=config.SLICE_TIMEOUT_S)
        g = t / "plate_1.gcode"
        if not g.exists():
            raise RuntimeError("Could not generate settings catalogue: reference slice failed")
        return parse_config_block(g)


def kind_of(key: str, process: dict, filament: dict, machine: dict) -> str:
    """Which preset file an override for `key` belongs in."""
    if key in filament or key.startswith("filament_"):
        return "filament"
    if key in machine and key not in process:
        return "machine"
    return "process"
