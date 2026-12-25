"""Bambu Lab printer models, read from Bambu Studio's own files, so new models work when Studio knows them."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any

from . import profiles, settings, studio_paths

MAX_NOZZLE_C, MAX_BED_C = 300, 100  # if Studio's files give no limit


@dataclass(frozen=True)
class PrinterModel:
    name: str  # "Bambu Lab A1"
    code: str
    arch: str  # "i3": the bed moves front to back; "core_xy": the bed moves up and down
    enclosed: bool
    nozzles: int
    nozzle_max: int
    bed_max: int
    bed_mm: tuple[float, float]
    height_mm: float
    nozzle_sizes: tuple[str, ...]
    plate: str  # the plate it comes with
    calibrations: tuple[str, ...]  # what the printer can calibrate by itself

    @property
    def short(self) -> str:
        return self.name.removeprefix("Bambu Lab ")

    @property
    def bed_moves_y(self) -> bool:
        return self.arch == "i3"

    def machine(self, nozzle: str) -> str:
        return f"{self.name} {nozzle} nozzle"

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "short": self.short, "bed_moves_y": self.bed_moves_y}


def _first(v: Any) -> Any:
    return v[0] if isinstance(v, list) and v else v


def _device_files() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for f in sorted(studio_paths.printers_dir().glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8")).get("00.00.00.00") or {}
        except (OSError, ValueError, AttributeError):
            continue
        if d.get("display_name") and d.get("printer_arch"):
            out[d["display_name"]] = {**d, "code": f.stem}
    return out


def _calibrations(p: dict) -> tuple[str, ...]:
    out = ["bed leveling", "vibration compensation"]
    if p.get("support_lidar_calibration"):
        out.append("micro lidar calibration")
    if p.get("support_motor_noise_cali"):
        out.append("motor noise cancellation")
    if p.get("support_nozzle_offset_calibration"):
        out.append("nozzle offset calibration")
    if p.get("support_high_tempbed_calibration"):
        out.append("high-temperature heatbed calibration")
    return tuple(out)


def bed_of(machine: dict) -> tuple[tuple[float, float], float]:
    pts = [tuple(float(v) for v in x.split("x")) for x in machine.get("printable_area") or []]
    if len(pts) < 3:
        raise ValueError("the machine preset has no printable area")
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (max(xs) - min(xs), max(ys) - min(ys)), float(_first(machine["printable_height"]))


@lru_cache(maxsize=1)
def models() -> tuple[PrinterModel, ...]:
    """Every printer model this copy of Bambu Studio can slice for and connect to."""
    dev, out = _device_files(), []
    machines = set(profiles.list_presets("machine"))
    for name, d in dev.items():
        sizes = tuple(s for s in ("0.2", "0.4", "0.6", "0.8") if f"{name} {s} nozzle" in machines)
        if not sizes:
            continue
        pr = d.get("print") or {}
        preset = profiles.resolve("machine", f"{name} {'0.4' if '0.4' in sizes else sizes[0]} nozzle")
        bed, height = bed_of(preset)
        info = profiles.machine_model(name)
        out.append(PrinterModel(
            name=name, code=d["code"], arch=d["printer_arch"], enclosed=bool(d.get("printer_is_enclosed")),
            nozzles=int(pr.get("default_extruder_count") or 1),
            nozzle_max=int((pr.get("nozzle_temp_range") or [0, MAX_NOZZLE_C])[1]),
            bed_max=int((pr.get("bed_temp_range") or [0, pr.get("bed_temperature_limit") or MAX_BED_C])[1]),
            bed_mm=bed, height_mm=height, nozzle_sizes=sizes,
            plate=info.get("default_bed_type") or "Textured PEI Plate", calibrations=_calibrations(pr),
        ))
    return tuple(sorted({m.name: m for m in out}.values(), key=lambda m: m.name))


def model(name: str) -> PrinterModel:
    m = next((m for m in models() if m.name == name), None)
    if m is None:
        raise settings.SetupNeeded(f"Bambu Studio on this PC doesn't know the printer '{name}'. Choose the model in Setup and calibration.")
    return m


def chosen() -> PrinterModel | None:
    name = settings.load()["printer"]["model"]
    return model(name) if name else None


def current() -> PrinterModel:
    m = chosen()
    if m is None:
        raise settings.SetupNeeded("No printer is chosen yet. Ask the user to open 'Setup and calibration' from the Start menu.")
    return m


def defaults(m: PrinterModel, nozzle: str) -> dict[str, str]:
    """Bambu's own default presets for a model and nozzle size."""
    machine = m.machine(nozzle)
    preset = profiles.resolve("machine", machine)
    return {
        "machine": machine,
        "process": _first(preset["default_print_profile"]),
        "filament": _first(preset["default_filament_profile"]),
        "plate": m.plate,
    }


def chosen_presets() -> dict[str, str]:
    """The presets to use: the user's choices, else Bambu's defaults for the printer."""
    p, m = settings.load()["printer"], current()
    d = defaults(m, p["nozzle"] if p["nozzle"] in m.nozzle_sizes else m.nozzle_sizes[0])
    return {**d, **{k: p[k] for k in ("process", "filament", "plate") if p.get(k)}}
