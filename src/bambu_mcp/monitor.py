"""check_print: one monitoring check (status, camera frame, expected render, previous frame).

The judgment (is the print failing?) is the AI's or the user's, from the images. Rules:
- clear failure (spaghetti, part detached, big layer shift, no extrusion) -> pause_and_hold, then tell the user;
- unsure -> tell the user and ask, don't pause;
- fine -> nothing to report.
Never stop (cancel) a print.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from . import camera, config, imgio, render, settings
from .gcode import Toolpaths, parse_gcode

CHECKLIST = [
    "Is the part there and stuck to the bed (not knocked over or dragged)?",
    "Does its outline and height roughly match the expected render?",
    "Any spaghetti / loose strands or a blob on the nozzle?",
    "Any visible layer shift?",
    "Is plastic still coming out (does the part grow between checks)?",
]
RULES = (
    "Clear failure -> call pause_and_hold(reason), then tell the user with the images. "
    "Unsure -> tell the user and ask; don't pause. Fine -> nothing to report. Never stop a print."
)

_tp_cache: dict[tuple[str, float], Toolpaths] = {}


def _toolpaths(gcode: Path) -> Toolpaths:
    key = (str(gcode), gcode.stat().st_mtime)
    if key not in _tp_cache:
        _tp_cache.clear()
        _tp_cache[key] = parse_gcode(gcode)
    return _tp_cache[key]


def _folder(job_dir: Path | None, printer_job: str) -> Path:
    if job_dir:
        return job_dir / "checks"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", printer_job or "unknown")[:60]
    return config.DATA_DIR / "checks" / safe


def match_job(st: dict, explicit: Path | None) -> Path | None:
    """The job folder of the print in progress, if it's one this server sent."""
    if explicit:
        return explicit
    from .studio_ui.send import active_print

    a = active_print()
    names = f"{st.get('job') or ''} | {st.get('file') or ''}"
    if a and a.get("layers") == st.get("total_layers") and a["job"] in names:
        return Path(a["job_dir"])
    return None


def check_print(job_dir: Path | None = None) -> tuple[dict, list[np.ndarray]]:
    from .studio_ui import printer

    page = printer.device_page()
    st = printer.status(page)
    frame = printer.camera_frame(page)
    job_dir = match_job(st, job_dir)
    folder = _folder(job_dir, st.get("job", ""))
    previous = sorted(folder.glob("frame-*.png"))
    prev_path = previous[-1] if previous else None
    saved = printer.save_frame(frame, folder)

    result: dict = {"status": st, "frame": str(saved), "camera": dict(printer.last_frame_info)}
    images: list[np.ndarray] = []
    if st["state"] not in ("printing", "paused"):
        result["note"] = "No print in progress. If a scheduled monitoring task is running for this print, delete it."
        images.append(frame)
        return result, images

    if job_dir and st.get("layer") and (job_dir / "plate_1.gcode").exists():
        tp = _toolpaths(job_dir / "plate_1.gcode")
        cam = camera.current_camera()
        idx = tp.layer_for_progress(st["layer"])
        expected = render.render_expected(tp, idx, cam)
        images.append(render.side_by_side(frame, expected))
        result["job"] = job_dir.name
        result["expected_layer"] = {"layer": idx + 1, "of": len(tp.layers), "z_mm": round(tp.layers[idx].z, 2)}
        if not cam.calibrated:
            result["camera_calibrated"] = False
            result["calibration_note"] = "The render's angle is a rough guess until the camera is calibrated in setup; compare shapes loosely."
        elif cam.approximate:
            result["calibration_note"] = "The camera was calibrated from the plate corners only; compare shapes loosely."
    else:
        images.append(frame)
        result["note"] = "Not a job this server sliced and sent, so there's no expected render; judge from the camera alone."

    if prev_path is not None:
        p = imgio.read(prev_path)
        if p is not None:
            images.append(cv2.resize(p, (640, int(p.shape[0] * 640 / p.shape[1]))))
            result["previous_frame"] = {"path": str(prev_path), "taken": prev_path.stem.removeprefix("frame-")}
    if st.get("auto_eject"):
        result["rules"] = st["auto_eject"]  # the failure checklist would call an ejected part a failure
    else:
        result["checklist"] = CHECKLIST
        result["rules"] = RULES
    with (folder / "checks.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), "frame": str(saved), "status": st}) + "\n")
    return result, images


# ---------------------------------------------------------------- build plate check before printing

PLATE_CHECK_FILE = config.DATA_DIR / "plate_check.json"
PLATE_CHECK_MAX_AGE_S = 15 * 60
PLATE_PHOTOS = {"on": config.DATA_DIR / "plate_on.png", "off": config.DATA_DIR / "plate_off.png"}


def plate_checklist() -> list[str]:
    ref = " Compare with the user's own photos." if PLATE_PHOTOS["off"].exists() else ""
    return [
        f"Is the removable build plate on the bed? The user's usual one: {config.DEFAULT_PLATE}. A bare heatbed (metal "
        f"with printed warnings, screws, or rows of rectangular magnets) means the plate is missing: do NOT print.{ref}",
        "Is the plate empty: no finished part, purge line, blob or debris left on it?",
        "Is anything else in the way (tools, filament, a hand)?",
        "If the picture is too dark or blurry to be sure, the answer is no: ask the user.",
    ]


def take_plate_photo(page=None) -> tuple[dict, np.ndarray, Path]:
    from .studio_ui import printer

    page = page or printer.device_page()
    st = printer.status(page)
    frame = printer.camera_frame(page)
    return st, frame, printer.save_frame(frame, config.DATA_DIR / "plate_checks", "plate")


def plate_check() -> tuple[dict, np.ndarray]:
    """Camera frame for the pre-print build plate check. Returns (info with check_id, frame)."""
    from .studio_ui import printer

    st, frame, path = take_plate_photo()
    check_id = path.stem.removeprefix("plate-")
    _record(check_id, path, by="ai")
    info = {
        "check_id": check_id,
        "frame": str(path),
        "printer_state": st["state"],
        "camera": dict(printer.last_frame_info),
        "checklist": plate_checklist(),
        "next": "Only if every answer is right: send_print(..., plate_check=<check_id>) within 15 minutes. "
        "Otherwise tell the user what you see and don't print.",
    }
    return info, frame


def _record(check_id: str, path: Path, by: str) -> None:
    settings.write_json(PLATE_CHECK_FILE, {"check_id": check_id, "time": datetime.now().timestamp(), "frame": str(path), "by": by})


def user_confirmed_plate(path: Path) -> str:
    """The user looked at this picture and ticked "on and empty"."""
    check_id = path.stem.removeprefix("plate-")
    _record(check_id, path, by="user")
    return check_id


def plate_references() -> list[tuple[str, np.ndarray]]:
    """The user's own photos of the bed with and without the build plate (setup > Calibration)."""
    out = []
    for key, text in (("on", "Reference: the user's EMPTY build plate, as it should look:"),
                      ("off", "Reference: the user's bed with the build plate MISSING:")):
        img = imgio.read(PLATE_PHOTOS[key]) if PLATE_PHOTOS[key].exists() else None
        if img is not None:
            out.append((text, cv2.resize(img, (640, int(img.shape[0] * 640 / img.shape[1])))))
    return out


def verify_plate_check(check_id: str) -> str | None:
    """None if `check_id` is the latest plate check and recent enough, else the reason it isn't.
    "user" stands for the user's own tick."""
    try:
        rec = json.loads(PLATE_CHECK_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    if check_id == "user":
        if rec.get("by") != "user":
            return "The user hasn't ticked the build plate check yet. Call ask_user_plate_check and wait until they say it's done."
    elif not check_id or check_id != rec.get("check_id"):
        return "No matching build plate check. Run check_build_plate, look at the camera image, then pass its check_id."
    if datetime.now().timestamp() - rec.get("time", 0) > PLATE_CHECK_MAX_AGE_S:
        return "The build plate check is over 15 minutes old. Check it again."
    return None


def used_plate_check() -> None:
    """A check counts for one print: the next one needs a new look."""
    PLATE_CHECK_FILE.unlink(missing_ok=True)
