"""Paths and defaults.

The printer's values (DEFAULT_MACHINE, BED_SIZE_MM, ...) follow the user's settings: read them as
`config.NAME` when they are needed, never `from .config import NAME`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import settings, studio_paths

STUDIO_EXE = studio_paths.studio_exe()
PROFILES_DIR = studio_paths.profiles_dir()
JOBS_DIR = Path(os.environ.get("BAMBU_MCP_JOBS_DIR") or settings.home() / "jobs")
DATA_DIR = settings.data_dir()
CALIBRATION_FILE = DATA_DIR / "calibration.json"
SLICE_TIMEOUT_S = int(os.environ.get("BAMBU_MCP_SLICE_TIMEOUT_S", "600"))

PLATES = ("Textured PEI Plate", "Cool Plate", "Engineering Plate", "High Temp Plate", "Cool Plate (SuperTack)")
# What the bed guard restores if a fault comes before it has seen the print's own target (A1 only: PLA on textured PEI).
DEFAULT_BED_C = 65


def __getattr__(name: str) -> Any:
    from . import printers

    if name in ("DEFAULT_MACHINE", "DEFAULT_PROCESS", "DEFAULT_FILAMENT", "DEFAULT_PLATE"):
        return printers.chosen_presets()[name.removeprefix("DEFAULT_").lower()]
    if name == "BED_SIZE_MM":
        return printers.current().bed_mm
    if name == "MAX_HEIGHT_MM":
        return printers.current().height_mm
    raise AttributeError(f"module 'bambu_mcp.config' has no attribute '{name}'")
