"""Slice models with Bambu Studio's headless CLI using flattened presets."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from . import catalog, config, eject, profiles

Orient = Literal["auto", "as_is"] | tuple[float, float, float]


class SliceError(RuntimeError):
    def __init__(self, message: str, studio_message: str = "", job_dir: Path | None = None):
        super().__init__(message)
        self.studio_message = studio_message
        self.job_dir = job_dir


@dataclass
class SliceRequest:
    models: list[Path]
    machine: str = field(default_factory=lambda: config.DEFAULT_MACHINE)
    process: str = field(default_factory=lambda: config.DEFAULT_PROCESS)
    filaments: list[str] = field(default_factory=lambda: [config.DEFAULT_FILAMENT])
    overrides: dict[str, Any] = field(default_factory=dict)
    orient: Orient = "auto"
    name: str | None = None
    # Studio's command line would use the Cool Plate, which sets the wrong bed temperature.
    plate: str = field(default_factory=lambda: config.DEFAULT_PLATE)
    eject: str = "off"  # A1 only, and only when the user switched it on


@dataclass
class SliceResult:
    job_dir: Path
    three_mf: Path
    gcode: Path
    time_s: float
    filament_g: list[float]
    filament_m: list[float]
    layers: int
    max_z: float
    warnings: list[str]
    settings_used: dict[str, Any]
    thumbnail: Path | None
    confirm_token: str
    eject: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("job_dir", "three_mf", "gcode", "thumbnail"):
            d[k] = str(d[k]) if d[k] else None
        h, m = divmod(round(self.time_s / 60), 60)
        d["time_human"] = f"{h}h {m}m" if h else f"{m}m"
        if self.eject.get("mode") == "off":
            d.pop("eject")
        if self.eject.get("added"):
            d["time_note"] = f"plus about {self.eject['extra_minutes']} min to cool and push the part off"
        return d


# ---------------------------------------------------------------- overrides

_NUM_RE = re.compile(r"^-?\d+(\.\d+)?%?$")


def validate_overrides(overrides: dict[str, Any], flat: dict[str, Any]) -> dict[str, Any]:
    """Check override keys exist and values look like their current type.

    Returns the overrides normalised to Studio's string/list-of-string form.
    """
    errors, out = [], {}
    for key, value in overrides.items():
        if key not in flat:
            import difflib

            close = difflib.get_close_matches(key, flat.keys(), n=3)
            errors.append(f"'{key}' is not a setting" + (f" (did you mean {', '.join(close)}?)" if close else ""))
            continue
        current = flat[key]
        sample = current[0] if isinstance(current, list) and current else current
        values = value if isinstance(value, list) else [value]
        strs = [_to_str(v) for v in values]
        if isinstance(sample, str) and _NUM_RE.match(sample):
            bad = [s for s in strs if not _NUM_RE.match(s)]
            if bad:
                errors.append(f"'{key}' expects a number like '{sample}', got {bad[0]!r}")
                continue
        if isinstance(current, list):
            # Per-extruder/per-filament lists: broadcast a scalar to the list length
            out[key] = strs * len(current) if len(strs) == 1 and len(current) > 1 else strs
        else:
            out[key] = strs[0]
    if errors:
        raise ValueError("Invalid overrides: " + "; ".join(errors))
    return out


def _to_str(v: Any) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


# ---------------------------------------------------------------- auto-eject


def _add_eject(job: Path, three_mf: Path, gcode: Path, mode: str, plate_index: int = 1) -> dict[str, Any]:
    """Add the push-off to a fresh slice. If it can't be added the print stays a normal one, and why is returned.

    Parts too far back for the head to come down behind them are moved forward and sliced again.
    """
    if mode not in eject.MODES:
        raise ValueError(f"eject must be one of {', '.join(eject.MODES)}")
    if mode == "off":
        return {"added": False, "mode": "off"}
    dry = mode == "dry_run"
    try:
        try:
            return eject.add_to_job(three_mf, gcode, plate_index, dry)
        except eject.TooFarBack as e:
            if not e.shift:
                raise
            moved = round(e.shift + 1, 1)
            _slice_moved(job, three_mf, gcode, moved, plate_index)
            rec = eject.add_to_job(three_mf, gcode, plate_index, dry)
            rec["moved_forward_mm"] = moved
            return rec
    except eject.EjectError as e:
        return {"added": False, "mode": mode, "why": str(e)}


def _slice_moved(job: Path, three_mf: Path, gcode: Path, forward: float, plate_index: int) -> None:
    """Slice the job again with its models `forward` mm nearer the front, replacing its output files."""
    if "; FEATURE: Prime tower" in gcode.read_text(encoding="utf-8", errors="replace"):
        raise eject.EjectError("the parts sit too far back, and with a prime tower on the plate they aren't moved automatically")
    d = job / "moved"
    d.mkdir(exist_ok=True)
    inp = eject.move_models(three_mf, d / "input.3mf", forward, plate_index)
    cmd = [str(config.STUDIO_EXE), "--slice", str(plate_index), "--outputdir", str(d), "--export-3mf", "sliced.3mf", str(inp)]
    try:
        subprocess.run(cmd, cwd=d, capture_output=True, timeout=config.SLICE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise eject.EjectError("slicing again with the parts moved forward timed out") from None
    result = _read_result(d)
    out, new = d / "sliced.3mf", d / f"plate_{plate_index}.gcode"
    if result.get("return_code", -1) != 0 or not out.exists() or not new.exists():
        raise eject.EjectError(f"slicing again with the parts moved forward failed: {result.get('error_string', 'no output')}")
    if not _xml_ok(out):
        fix_3mf_for_gui(out)
    out.replace(three_mf)
    new.replace(gcode)
    shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- slicing


def _new_job_dir(name: str) -> Path:
    safe = re.sub(r"[^\w\-]+", "_", name).strip("_")[:40] or "job"
    d = config.JOBS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{safe}"
    n = 1
    while d.exists():
        d = d.with_name(f"{d.name}-{n}")
        n += 1
    d.mkdir(parents=True)
    return d


def _rotate_model(src: Path, rot_deg: tuple[float, float, float], dest: Path) -> Path:
    import numpy as np
    import trimesh

    mesh = trimesh.load(src, force="mesh")
    rx, ry, rz = (np.radians(a) for a in rot_deg)
    for angle, axis in ((rx, [1, 0, 0]), (ry, [0, 1, 0]), (rz, [0, 0, 1])):
        if angle:
            mesh.apply_transform(trimesh.transformations.rotation_matrix(angle, axis))
    mesh.apply_translation(-mesh.bounds[0])  # sit on the bed
    mesh.export(dest)
    return dest


def slice_model(req: SliceRequest) -> SliceResult:
    if not config.STUDIO_EXE.exists():
        raise SliceError(f"Bambu Studio not found at {config.STUDIO_EXE}")
    models = [Path(m).expanduser().resolve() for m in req.models]
    for m in models:
        if not m.exists():
            raise SliceError(f"Model file not found: {m}")
    if not req.filaments:
        raise SliceError("At least one filament preset is required")

    machine = profiles.resolve("machine", req.machine)
    process = profiles.resolve("process", req.process)
    fil0 = profiles.resolve("filament", req.filaments[0])
    for fname in req.filaments[1:]:
        profiles.resolve("filament", fname)  # raises UnknownPreset early

    # Validate against the full settings catalogue (preset JSONs only hold
    # non-default keys), then route each override to the right preset file.
    full = catalog.catalog()
    requested = {"curr_bed_type": req.plate, **(req.overrides or {})}
    if requested["curr_bed_type"] not in config.PLATES:
        raise ValueError(f"Unknown plate '{requested['curr_bed_type']}'. Options: {', '.join(config.PLATES)}")
    overrides = validate_overrides(requested, {**full, **process, **fil0, **machine})
    proc_over, fil_over, mach_over = {}, {}, {}
    for k, v in overrides.items():
        kind = catalog.kind_of(k, process, fil0, machine)
        {"process": proc_over, "filament": fil_over, "machine": mach_over}[kind][k] = v

    job = _new_job_dir(req.name or models[0].stem)
    try:
        mach_json = profiles.write_flat("machine", req.machine, mach_over, job / "machine.json")
        proc_json = profiles.write_flat("process", req.process, proc_over, job / "process.json")
        fil_jsons = [
            profiles.write_flat("filament", f, fil_over, job / f"filament_{i + 1}.json")
            for i, f in enumerate(req.filaments)
        ]

        orient_flag = "1" if req.orient == "auto" else "0"
        inputs: list[Path] = []
        for i, m in enumerate(models):
            local = job / f"input_{i + 1}{m.suffix.lower()}"
            if isinstance(req.orient, (tuple, list)):
                local = _rotate_model(m, tuple(req.orient), local.with_suffix(".stl"))
            else:
                shutil.copy2(m, local)
            inputs.append(local)

        out_name = "sliced.3mf"
        cmd = [
            str(config.STUDIO_EXE),
            "--slice", "0",
            "--arrange", "1",
            "--orient", orient_flag,
            "--load-settings", f"{mach_json};{proc_json}",
            "--load-filaments", ";".join(str(f) for f in fil_jsons),
            "--outputdir", str(job),
            "--export-3mf", out_name,
            *[str(p) for p in inputs],
        ]
        (job / "command.json").write_text(json.dumps(cmd, indent=1), encoding="utf-8")
        try:
            subprocess.run(cmd, cwd=job, capture_output=True, timeout=config.SLICE_TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            raise SliceError(f"Slicing timed out after {config.SLICE_TIMEOUT_S}s", job_dir=job) from e

        result = _read_result(job)
        if result.get("return_code", -1) != 0:
            raise SliceError(
                f"Bambu Studio could not slice: {result.get('error_string', 'unknown error')}",
                studio_message=result.get("error_string", ""),
                job_dir=job,
            )
        three_mf = job / out_name
        gcode = job / "plate_1.gcode"
        if not three_mf.exists() or not gcode.exists():
            raise SliceError("Slicing reported success but produced no output", job_dir=job)

        fix_3mf_for_gui(three_mf)
        eject_info = _add_eject(job, three_mf, gcode, req.eject)  # before the token: it changes the file
        header = _gcode_header(gcode)
        plate = (result.get("sliced_plates") or [{}])[0]
        thumb = _extract(three_mf, "Metadata/plate_1.png", job / "preview.png")
        token = hashlib.sha256(three_mf.read_bytes()).hexdigest()[:16]
        warnings = [w for w in [plate.get("warning_message", "")] if w]
        settings_used = {
            "machine": req.machine,
            "process": req.process,
            "filaments": req.filaments,
            "overrides": {**proc_over, **fil_over, **mach_over},
            "orient": req.orient if isinstance(req.orient, str) else list(req.orient),
        }
        res = SliceResult(
            job_dir=job,
            three_mf=three_mf,
            gcode=gcode,
            time_s=float(plate.get("total_predication") or header.get("time_s") or 0),
            filament_g=header.get("filament_g", []),
            filament_m=[round(x / 1000, 2) for x in header.get("filament_mm", [])],
            layers=int(header.get("layers", 0)),
            max_z=float(header.get("max_z", 0)),
            warnings=warnings,
            settings_used=settings_used,
            thumbnail=thumb,
            confirm_token=token,
            eject=eject_info,
        )
        (job / "job.json").write_text(json.dumps(res.summary(), indent=2), encoding="utf-8")
        return res
    except SliceError as e:
        e.job_dir = e.job_dir or job
        raise


# ---------------------------------------------------------------- downloaded projects (MakerWorld)

PROJECT_SETTINGS = "Metadata/project_settings.config"


def set_project_plate_type(src: Path, dst: Path, plate: str) -> None:
    """Copy project 3MF `src` to `dst` with its plate type (curr_bed_type) set to `plate`."""
    if plate not in config.PLATES:
        raise ValueError(f"Unknown plate '{plate}'. Options: {', '.join(config.PLATES)}")
    with zipfile.ZipFile(src) as zi:
        if PROJECT_SETTINGS not in zi.namelist():
            raise SliceError(f"{src.name} has no project settings, so it can't be sliced as designed")
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zo:
            for item in zi.infolist():
                data = zi.read(item.filename)
                if item.filename == PROJECT_SETTINGS:
                    cfg = json.loads(data)
                    cfg["curr_bed_type"] = plate
                    data = json.dumps(cfg, indent=4).encode("utf-8")
                zo.writestr(item, data)


def _xml_ok(three_mf: Path) -> bool:
    import xml.dom.minidom

    with zipfile.ZipFile(three_mf) as z:
        if "Metadata/model_settings.config" not in z.namelist():
            return True
        try:
            xml.dom.minidom.parseString(z.read("Metadata/model_settings.config"))
            return True
        except Exception:  # noqa: BLE001 - any parse error means the GUI can't load it
            return False


def slice_project(three_mf: Path, plate: str | None = None, plate_index: int = 1, name: str | None = None, eject_mode: str = "off") -> SliceResult:
    """Slice a downloaded project 3MF with its own (the designer's) settings; only the plate type is set.

    A `makerworld.json` next to the 3MF (from makerworld_download) is copied into the job and
    noted in job.json, so the print can be added to the user's collection.
    """
    if not config.STUDIO_EXE.exists():
        raise SliceError(f"Bambu Studio not found at {config.STUDIO_EXE}")
    plate = plate or config.DEFAULT_PLATE
    three_mf = Path(three_mf).expanduser().resolve()
    if not three_mf.exists() or three_mf.suffix.lower() != ".3mf":
        raise SliceError(f"Not a 3MF project: {three_mf}")
    meta_file = three_mf.parent / "makerworld.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else None
    stem = three_mf.stem if three_mf.stem != "model" else three_mf.parent.name.split("-mw-")[-1]
    job = _new_job_dir(name or stem)
    try:
        inp = job / "input_1.3mf"
        set_project_plate_type(three_mf, inp, plate)
        if meta:
            shutil.copy2(meta_file, job / "makerworld.json")
        out_name = "sliced.3mf"
        cmd = [str(config.STUDIO_EXE), "--slice", str(plate_index), "--outputdir", str(job), "--export-3mf", out_name, str(inp)]
        (job / "command.json").write_text(json.dumps(cmd, indent=1), encoding="utf-8")
        try:
            subprocess.run(cmd, cwd=job, capture_output=True, timeout=config.SLICE_TIMEOUT_S)
        except subprocess.TimeoutExpired as e:
            raise SliceError(f"Slicing timed out after {config.SLICE_TIMEOUT_S}s", job_dir=job) from e
        result = _read_result(job)
        if result.get("return_code", -1) != 0:
            raise SliceError(
                f"Bambu Studio could not slice: {result.get('error_string', 'unknown error')}",
                studio_message=result.get("error_string", ""), job_dir=job,
            )
        out = job / out_name
        gcode = job / f"plate_{plate_index}.gcode"
        if not out.exists() or not gcode.exists():
            raise SliceError(f"Slicing reported success but produced no plate {plate_index}", job_dir=job)
        warnings = []
        if not _xml_ok(out):  # the CLI quirk fix_3mf_for_gui exists for; else keep the designer's per-object settings
            fix_3mf_for_gui(out)
            warnings.append("per-object settings were dropped from the sliced file so Studio can open it")
        eject_info = _add_eject(job, out, gcode, eject_mode, plate_index)
        header = _gcode_header(gcode)
        sliced = (result.get("sliced_plates") or [{}])[0]
        warnings += [w for w in [sliced.get("warning_message", "")] if w]
        res = SliceResult(
            job_dir=job,
            three_mf=out,
            gcode=gcode,
            time_s=float(sliced.get("total_predication") or header.get("time_s") or 0),
            filament_g=header.get("filament_g", []),
            filament_m=[round(x / 1000, 2) for x in header.get("filament_mm", [])],
            layers=int(header.get("layers", 0)),
            max_z=float(header.get("max_z", 0)),
            warnings=warnings,
            settings_used={"project_settings": True, "plate": plate, "plate_index": plate_index,
                           "machine": read_config_value(gcode, "printer_settings_id") or ""},
            thumbnail=_extract(out, f"Metadata/plate_{plate_index}.png", job / "preview.png"),
            confirm_token=hashlib.sha256(out.read_bytes()).hexdigest()[:16],
            eject=eject_info,
        )
        summary = res.summary()
        if meta:
            summary["makerworld"] = {k: meta.get(k) for k in ("model_id", "profile_id", "title")}
        (job / "job.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return res
    except SliceError as e:
        e.job_dir = e.job_dir or job
        raise


_OBJ_SETTING = re.compile(r'\s*<metadata key="(?!name"|extruder")[^"]+" value=.*?/>')


def fix_3mf_for_gui(three_mf: Path) -> None:
    """Make a CLI-exported 3MF loadable by the Bambu Studio app.

    The CLI repeats every setting as per-object metadata in
    Metadata/model_settings.config, and writes list values with unescaped
    quotes (value=""Bambu Lab A1 0.4 nozzle""). That is invalid XML, so the
    app reports "The file does not contain any geometry data". The per-object
    copies equal the global settings, so they are removed (name/extruder kept).
    """
    import xml.dom.minidom

    member = "Metadata/model_settings.config"
    with zipfile.ZipFile(three_mf) as zi:
        if member not in zi.namelist():
            return
        items = [(it, zi.read(it.filename)) for it in zi.infolist()]

    def fix_object(m: re.Match) -> str:
        head, sep, rest = m.group(0).partition("<part ")
        return _OBJ_SETTING.sub("", head) + sep + rest

    tmp = three_mf.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        for it, data in items:
            if it.filename == member:
                text = re.sub(r"<object id=.*?</object>", fix_object, data.decode("utf-8"), flags=re.S)
                xml.dom.minidom.parseString(text)  # raises if still invalid
                data = text.encode("utf-8")
            zo.writestr(it, data)
    tmp.replace(three_mf)


def _read_result(job: Path) -> dict[str, Any]:
    p = job / "result.json"
    if not p.exists():
        return {"return_code": -1, "error_string": "Bambu Studio produced no result.json"}
    return json.loads(p.read_text(encoding="utf-8"))


def _floats(s: str) -> list[float]:
    return [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", s)]


def _gcode_header(gcode: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    with gcode.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("; total layer number:"):
                out["layers"] = int(_floats(line)[0])
            elif line.startswith("; max_z_height:"):
                out["max_z"] = _floats(line)[0]
            elif line.startswith("; total filament weight [g]"):
                out["filament_g"] = _floats(line.split(":", 1)[1])
            elif line.startswith("; total filament length [mm]"):
                out["filament_mm"] = _floats(line.split(":", 1)[1])
            elif line.startswith("; HEADER_BLOCK_END"):
                break
    return out


def _extract(three_mf: Path, member: str, dest: Path) -> Path | None:
    try:
        with zipfile.ZipFile(three_mf) as z:
            dest.write_bytes(z.read(member))
        return dest
    except (KeyError, zipfile.BadZipFile):
        return None


def read_config_value(gcode: Path, key: str) -> str | None:
    """Read `; key = value` from the G-code CONFIG_BLOCK."""
    prefix = f"; {key} = "
    with gcode.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith(prefix):
                return line[len(prefix):].rstrip("\n")
    return None
