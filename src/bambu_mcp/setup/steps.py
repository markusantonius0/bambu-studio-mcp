"""What the setup pages can do. Everything that touches the printer runs in one worker thread (server.py)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


from .. import calibration, config, imgio, monitor, printers, settings, studio_paths, uilock

FRAMES = config.DATA_DIR / "calibration"
SHEET_FILE = FRAMES / "sheet.json"


class StepError(RuntimeError):
    """Something the user can act on; shown as it is."""


# ---------------------------------------------------------------- overview


def _studio_conf() -> dict[str, Any]:
    """Bambu Studio's own settings file. Only the language and the last chosen printer are used."""
    f = Path(os.environ.get("APPDATA", "")) / "BambuStudio" / "BambuStudio.conf"
    try:
        d, _ = json.JSONDecoder().raw_decode(f.read_text(encoding="utf-8"))
        return {"language": (d.get("app") or {}).get("language") or "", "machine": (d.get("presets") or {}).get("machine") or ""}
    except (OSError, ValueError, AttributeError):
        return {"language": "", "machine": ""}


def _version(exe: Path) -> str:
    try:
        import win32api

        i = win32api.GetFileVersionInfo(str(exe), "\\")
        return "{}.{}.{}.{}".format(i["FileVersionMS"] >> 16, i["FileVersionMS"] & 0xFFFF, i["FileVersionLS"] >> 16, i["FileVersionLS"] & 0xFFFF)
    except Exception:  # noqa: BLE001 - only shown
        return ""


def studio() -> dict[str, Any]:
    exe, conf = studio_paths.studio_exe(), _studio_conf()
    lang = conf["language"]
    return {"installed": exe.exists(), "path": str(exe), "version": _version(exe) if exe.exists() else "",
            "language": lang, "english": not lang or lang.lower().startswith("en"), "machine": conf["machine"]}


def progress(s: dict[str, Any]) -> dict[str, str]:
    """"done", "skipped", "attention" or "" for each step."""
    marks, checks, cal = dict(s["steps"]), s["checks"], s["calibration"]
    out = {k: marks.get(k, "") for k in ("studio", "printer", "check", "calibration", "apps", "extras")}
    if not s["printer"]["model"]:
        out["printer"] = ""
    if all(checks.values()):
        out["check"] = "done"
    elif out["check"] == "done":
        out["check"] = "attention"
    if all(cal.values()):
        out["calibration"] = "skipped" if set(cal.values()) == {"skipped"} else "done"
    elif out["calibration"] == "done":
        out["calibration"] = ""
    return out


def state() -> dict[str, Any]:
    s = settings.load()
    m = printers.chosen() if s["printer"]["model"] and studio_paths.studio_exe().exists() else None
    cam = None
    if config.CALIBRATION_FILE.exists():
        cam = {"picture": _url(FRAMES / "fit.png") if (FRAMES / "fit.png").exists() else None}
    return {
        "studio": studio(), "printer": s["printer"], "model": m.as_dict() if m else None, "checks": s["checks"],
        "calibration": s["calibration"], "progress": progress(s), "camera_fit": cam,
        "presets": printers.chosen_presets() if m else None,
        "plate_photos": {k: _url(p) if p.exists() else None for k, p in monitor.PLATE_PHOTOS.items()},
        "sheet": _sheet(), "folder": str(settings.home()),
    }


def models() -> list[dict[str, Any]]:
    return [m.as_dict() for m in printers.models()]


def presets(model: str, nozzle: str) -> dict[str, Any]:
    from .. import profiles

    m = printers.model(model)
    d = printers.defaults(m, nozzle)
    return {"defaults": d, "process": profiles.list_presets("process", d["machine"]), "filament": profiles.list_presets("filament", d["machine"]),
            "plates": list(config.PLATES)}


def mark(step: str, value: str) -> dict[str, Any]:
    if step not in ("studio", "printer", "check", "calibration", "apps", "extras") or value not in ("done", "skipped", ""):
        raise StepError("Unknown step")
    settings.save({"steps": {step: value}})
    return {"ok": True}


def save_printer(model: str, nozzle: str, plate: str = "", process: str = "", filament: str = "") -> dict[str, Any]:
    m = printers.model(model)
    if nozzle not in m.nozzle_sizes:
        raise StepError(f"The {m.short} has no {nozzle} mm nozzle in Bambu Studio.")
    d = printers.defaults(m, nozzle)
    old = settings.load()["printer"]
    keep = {"plate": plate if plate in config.PLATES else d["plate"], "process": process or d["process"], "filament": filament or d["filament"]}
    patch: dict[str, Any] = {"printer": {"model": model, "nozzle": nozzle, **keep}, "steps": {"printer": "done"}}
    if old["model"] != model:  # another printer: nothing checked on the old one counts
        patch["checks"] = dict.fromkeys(("status", "temps", "camera", "send"), False)
        patch["calibration"] = dict.fromkeys(("printer", "plate_photos", "camera"), "")
        patch["steps"]["check"] = patch["steps"]["calibration"] = ""
        patch["features"] = {"auto_eject": False, "bed_guard": False}
        for p in monitor.PLATE_PHOTOS.values():
            p.unlink(missing_ok=True)
        SHEET_FILE.unlink(missing_ok=True)
    settings.save(patch)
    return {"ok": True}


# ---------------------------------------------------------------- printer check (step 3)


def _url(p: Path) -> str:
    return f"/picture/{p.relative_to(config.DATA_DIR).as_posix()}?t={int(p.stat().st_mtime * 1000)}"


def _tuck() -> None:
    from ..studio_ui.preview import tuck_away

    tuck_away()


def check_status() -> dict[str, Any]:
    """Read the printer. The user compares it with the printer's own screen before the numbers are trusted."""
    from ..studio_ui import printer

    with uilock.studio("the printer check"):
        try:
            page = printer.device_page()
            st = printer.status(page)
            s = page.read()
        finally:
            _tuck()
    settings.save({"checks": {"status": page.pause_btn is not None}})
    m = printers.current()
    return {"status": st, "buttons": page.pause_btn is not None, "temps_ok": s.temps_ok, "nozzles": [list(n) for n in s.nozzles],
            "expected_nozzles": m.nozzles}


def confirm_temps(ok: bool) -> dict[str, Any]:
    settings.save({"checks": {"temps": bool(ok)}})
    return {"ok": True}


def check_camera() -> dict[str, Any]:
    from ..studio_ui import printer

    with uilock.studio("the camera check"):
        try:
            img = printer.camera_frame()
        finally:
            _tuck()
    p = imgio.write(FRAMES / "check.png", img)
    settings.save({"checks": {"camera": True}})
    return {"picture": _url(p), "info": dict(printer.last_frame_info)}


def check_send() -> dict[str, Any]:
    """Slice a small cube, open the send window, read it and close it. Nothing is sent."""
    from .. import slicing
    from ..studio_ui.send import look_at_dialog

    cube = Path(__file__).resolve().parents[1] / "assets" / "cube.stl"
    res = slicing.slice_model(slicing.SliceRequest(models=[cube], name="send_window_check"))
    with uilock.studio("the send window check"):
        try:
            d = look_at_dialog(res.job_dir)
        finally:
            _tuck()
    settings.save({"checks": {"send": bool(d["send_button"])}})
    return {**{k: d[k] for k in ("can_send", "send_button", "errors", "switches")}, "picture": _url(Path(d["picture"])) if d["picture"] else None}


# ---------------------------------------------------------------- calibration (step 4)


def set_calibration(part: str, value: str) -> dict[str, Any]:
    if part not in ("printer", "plate_photos", "camera") or value not in ("done", "skipped", ""):
        raise StepError("Unknown part")
    if part == "camera" and value == "done":
        raise StepError("The camera is done once a fit is accepted.")
    settings.save({"calibration": {part: value}})
    return {"ok": True}


def _photo(name: str) -> tuple[Path, dict[str, Any]]:
    from ..studio_ui import printer

    with uilock.studio("a camera picture"):
        try:
            page = printer.device_page()
            st = printer.status(page)
            img = printer.camera_frame(page)
        finally:
            _tuck()
    return imgio.write(FRAMES / name, img), st


def plate_photo(which: str) -> dict[str, Any]:
    if which not in monitor.PLATE_PHOTOS:
        raise StepError("Unknown photo")
    p, st = _photo(f"plate_{which}_new.png")
    if st["state"] in ("printing", "paused"):
        raise StepError("A print is running. Take these photos when the printer is idle.")
    return {"picture": _url(p), "which": which}


def keep_plate_photo(which: str) -> dict[str, Any]:
    new = FRAMES / f"plate_{which}_new.png"
    if which not in monitor.PLATE_PHOTOS or not new.exists():
        raise StepError("Take the photo first.")
    os.replace(new, monitor.PLATE_PHOTOS[which])
    if all(p.exists() for p in monitor.PLATE_PHOTOS.values()):
        settings.save({"calibration": {"plate_photos": "done"}})
    return {"ok": True}


def _sheet() -> dict[str, Any] | None:
    try:
        d = json.loads(SHEET_FILE.read_text(encoding="utf-8"))
        return d if Path(d["job_dir"]).is_dir() and d.get("printer") == settings.load()["printer"]["model"] else None
    except (OSError, ValueError, KeyError):
        return None


def sheet_slice() -> dict[str, Any]:
    res = calibration.slice_sheet()
    s = res.summary()
    d = {"job_dir": str(res.job_dir), "token": res.confirm_token, "time": s["time_human"], "grams": round(sum(res.filament_g), 1),
         "filament": s["settings_used"]["filaments"][0], "plate": config.DEFAULT_PLATE, "printer": settings.load()["printer"]["model"], "sent": False}
    settings.write_json(SHEET_FILE, d)
    return d


def plate_look() -> dict[str, Any]:
    """The camera picture for the check right before a print."""
    st, _, path = _plate()
    return {"picture": _url(path), "file": path.name, "state": st["state"], "checklist": monitor.plate_checklist(),
            "references": {k: _url(p) for k, p in monitor.PLATE_PHOTOS.items() if p.exists()}}


def _plate():
    with uilock.studio("the build plate check"):
        try:
            return monitor.take_plate_photo()
        finally:
            _tuck()


def plate_confirm(file: str) -> dict[str, Any]:
    """The user ticked: the plate is on and empty."""
    p = config.DATA_DIR / "plate_checks" / Path(file).name
    if not p.exists() or time.time() - p.stat().st_mtime > monitor.PLATE_CHECK_MAX_AGE_S:
        raise StepError("That picture is too old. Take a new one.")
    monitor.user_confirmed_plate(p)
    return {"ok": True}


def sheet_print(yes: bool, plate_ok: bool, file: str) -> dict[str, Any]:
    from ..studio_ui.send import SendError, send

    d = _sheet()
    if d is None:
        raise StepError("Prepare the sheet first.")
    if yes is not True or plate_ok is not True:
        raise StepError("Tick both boxes first.")
    plate_confirm(file)
    problem = monitor.verify_plate_check("user")
    if problem:
        raise StepError(problem)
    with uilock.studio("sending the calibration sheet"):
        try:
            res = send(Path(d["job_dir"]), d["token"])
        except SendError as e:
            raise StepError(str(e)) from None
        finally:
            _tuck()
    monitor.used_plate_check()
    settings.write_json(SHEET_FILE, {**d, "sent": True, "started": res["printer_started"]})
    return {"started": res["printer_started"], "stage": res["stage"]}


def sheet_photo() -> dict[str, Any]:
    d = _sheet()
    if d is None:
        raise StepError("Prepare the sheet first.")
    p, st = _photo("sheet.png")
    if st["state"] in ("printing", "paused"):
        return {"printing": True, "percent": st["percent"], "remaining": st["remaining"], "picture": _url(p)}
    img = imgio.read(p)
    return {"printing": False, "picture": _url(p), "width": img.shape[1], "height": img.shape[0]}


_fits: dict[str, calibration.Fit] = {}


def camera_fit(clicks: list[list[float]], corners: bool = False) -> dict[str, Any]:
    from ..gcode import parse_gcode

    d, img = _sheet(), imgio.read(FRAMES / "sheet.png")
    if d is None or img is None:
        raise StepError("Take the photo first.")
    tp = parse_gcode(Path(d["job_dir"]) / "plate_1.gcode")
    pts = [(float(u), float(v)) for u, v in clicks]
    size = (img.shape[1], img.shape[0])
    try:
        f = (calibration.fit_corners if corners else calibration.fit)(pts, size, tp)
    except calibration.CalibrationError as e:
        raise StepError(str(e)) from None
    marks = [] if corners else calibration.sheet_marks(tp, config.BED_SIZE_MM)
    imgio.write(FRAMES / "fit.png", calibration.draw(img, f.cam, [] if corners else pts, marks))
    _fits["last"] = f
    return {"picture": _url(FRAMES / "fit.png"), "error": round(f.rms, 1), "good": f.good, "worst": f.worst, "approximate": corners}


def camera_accept() -> dict[str, Any]:
    f = _fits.get("last")
    if f is None:
        raise StepError("Click the marks first.")
    f.cam.save()
    settings.save({"calibration": {"camera": "approximate" if f.cam.approximate else "done"}})
    return {"ok": True}


def corners_photo() -> dict[str, Any]:
    """The no-print way still slices the sheet: its last moves tell where the printer parks."""
    if _sheet() is None:
        sheet_slice()
    return sheet_photo()


