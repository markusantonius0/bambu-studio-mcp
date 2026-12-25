"""MCP server: slicing, printing and watching a Bambu Lab printer through Bambu Studio."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import analysis, calibration, camera, config, imgio, instructions, printers, profiles, render, settings, slicing, uilock
from .gcode import parse_gcode
from .knowledge import settings as knowledge

mcp = MCPServer("bambu-studio", instructions=instructions.build())


def tool(**kw):
    """mcp.tool, but the AI gets to read why something failed (the library hides other exceptions' texts)."""
    import functools

    def register(fn):
        @functools.wraps(fn)
        def shown(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except ToolError:
                raise
            except Exception as e:
                raise ToolError(str(e) or repr(e)) from e

        mcp.tool(**kw)(shown)
        return fn

    return register


def _on(name: str) -> bool:
    """Tools of an extra exist only when it's on as the server starts."""
    try:
        return settings.feature(name)
    except settings.SettingsBroken:
        return False


def _tool_if(on: bool, **kw):
    return tool(**kw) if on else (lambda fn: fn)


def _tucked(fn):
    """For tools that use Studio's window: one program at a time, and the window goes back behind
    the user's own windows afterwards."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with uilock.studio(fn.__name__.replace("_", " ")):
            try:
                return fn(*args, **kwargs)
            finally:
                from .studio_ui.preview import tuck_away

                tuck_away()

    return wrapper


def _png(img: np.ndarray) -> Image:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise RuntimeError("Could not encode image")
    return Image(data=buf.tobytes(), format="png")


def _job_dir(job: str) -> Path:
    p = Path(job)
    if not p.is_absolute():
        p = config.JOBS_DIR / job
    if p.is_file():
        p = p.parent
    if not (p / "job.json").exists():
        recent = sorted((d.name for d in config.JOBS_DIR.glob("*") if (d / "job.json").exists()), reverse=True)[:5]
        raise ValueError(f"No sliced job at {p}. Recent jobs: {', '.join(recent) or 'none'}")
    return p


def _jpg(img: np.ndarray, quality: int = 85) -> Image:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("Could not encode image")
    return Image(data=buf.tobytes(), format="jpeg")


# ---------------------------------------------------------------- MakerWorld


def _hm(seconds: float | None) -> str | None:
    if not seconds:
        return None
    h, m = divmod(round(seconds / 60), 60)
    return f"{h}h {m}m" if h else f"{m}m"


def _profile_dict(p: "makerworld.Profile") -> dict:
    return {
        "id": p.id, "title": p.title, "fits": p.fits, "made_for": p.made_for, "nozzle": p.nozzle,
        "also_runs_on": p.also_runs_on, "time": _hm(p.time_s), "grams": p.grams,
        "filaments": p.filaments, "needs_ams": p.needs_ams, "default": p.is_default,
        "downloads": p.downloads, "prints": p.prints,
    }


@tool(structured_output=False)
def makerworld_search(
    query: str,
    fits_only: bool = True,
    sort: Literal["relevance", "downloads", "likes", "prints"] = "relevance",
    limit: int = 10,
    offset: int = 0,
) -> list[Any]:
    """Search MakerWorld (Bambu Lab's model site). Returns a numbered list and one picture sheet
    of the covers (same numbers), so the user can pick by number.

    fits_only: keep models with a print profile for the user's printer and nozzle size.
    Then makerworld_model(id) for the profiles, and makerworld_download only for a model the user
    asked for or agreed to.
    """
    from concurrent.futures import ThreadPoolExecutor

    from . import makerworld as mw

    limit = max(1, min(int(limit), 20))
    try:
        total, hits = mw.search(query, limit=limit, offset=offset)
        models: dict[int, Any] = {}
        if fits_only and hits:
            with ThreadPoolExecutor(8) as ex:
                for h, m in zip(hits, ex.map(lambda h: _try_model(mw, h.id), hits)):
                    models[h.id] = m
    except mw.MakerWorldError as e:
        return [{"error": str(e)}]
    results, skipped = [], 0
    for h in mw.sort_hits(hits, sort):
        m = models.get(h.id)
        best = next((p for p in m.profiles if p.fits), None) if m else None
        if fits_only and m is not None and best is None:
            skipped += 1
            continue
        results.append({
            "n": len(results) + 1, "id": h.id, "title": h.title, "creator": h.creator,
            "likes": h.likes, "downloads": h.downloads, "prints": h.prints, "license": h.license,
            "fits": best.fits if best else None, "time": _hm(best.time_s) if best else None,
            "grams": best.grams if best else None,
            "can_download": h.blocked is None, "why_not": h.blocked,
            "cover": h.cover,
        })
    out: list[Any] = [{"total": total, "shown": len(results), "skipped_no_fitting_profile": skipped, "offset": offset, "results": results}]
    if results:
        with ThreadPoolExecutor(8) as ex:
            imgs = list(ex.map(mw.fetch_image, [r.pop("cover") for r in results]))
        out.append(_jpg(mw.contact_sheet(imgs)))
    return out


def _try_model(mw, model_id: int):
    try:
        return mw.model(model_id)
    except mw.MakerWorldError:
        return None


@tool(structured_output=False)
def makerworld_model(model_id: int) -> list[Any]:
    """A MakerWorld model: description, license, tags and every print profile (fitting ones first:
    time, grams, filaments and colours, needs AMS, printers), with the cover and a few pictures."""
    from concurrent.futures import ThreadPoolExecutor

    from . import makerworld as mw

    try:
        m = mw.model(model_id)
    except mw.MakerWorldError as e:
        return [{"error": str(e)}]
    d = {
        "id": m.id, "title": m.title, "creator": m.creator, "url": m.url, "license": m.license,
        "tags": m.tags[:15], "description": m.summary_text,
        "can_download": m.blocked is None, "why_not": m.blocked,
        "profiles": [_profile_dict(p) for p in m.profiles],
        "next": "makerworld_download(model_id, profile_id) once the user has picked; prefer one that fits.",
    }
    with ThreadPoolExecutor(4) as ex:
        imgs = [i for i in ex.map(mw.fetch_image, m.pictures[:4]) if i is not None]
    return [d, *(_jpg(i) for i in imgs)]


def _studio_mw(fn):
    """Run fn(pid) in the server's Studio window; if its MakerWorld pages report a network
    disconnect, restart that window once and try again."""
    from .studio_ui import makerworld as smw
    from .studio_ui.preview import open_own_window, own_window

    try:
        return fn(own_window())
    except smw.Disconnected:
        return fn(open_own_window())


@tool()
@_tucked
def makerworld_download(model_id: int, profile_id: int) -> dict:
    """Download a MakerWorld model's print profile as a 3MF into a new job folder, through Studio's
    built-in MakerWorld page (Studio's own sign-in; the user's login is never handled here).

    Only for a model the user asked for or agreed to. Nothing is printed: next, slice it and
    show the user the summary (see "next" in the result).
    """
    from dataclasses import asdict
    from datetime import datetime

    from . import makerworld as mw
    from .studio_ui import makerworld as smw

    try:
        m = mw.model(model_id)
    except mw.MakerWorldError as e:
        return {"error": str(e)}
    if m.blocked:
        return {"error": f"Not downloaded: {m.blocked}."}
    p = m.profile(profile_id)
    if p is None:
        return {"error": f"Model {model_id} has no print profile {profile_id}. Profiles: {[x.id for x in m.profiles]}"}
    job = smw.new_download_dir(m.title)
    try:
        path = _studio_mw(lambda pid: smw.download(pid, m, p, job))
    except smw.StudioMakerWorldError as e:
        if not any(job.iterdir()):
            job.rmdir()
        return {"error": str(e)}
    info = {
        "model_id": m.id, "profile_id": p.id, "title": m.title, "creator": m.creator, "license": m.license,
        "url": m.url, "profile": asdict(p), "downloaded_at": datetime.now().isoformat(timespec="seconds"),
    }
    (job / "makerworld.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    if (p.fits or "").startswith("made"):
        nxt = f'slice_model(["{path}"], use_project_settings=True): the designer\'s own settings for this printer.'
    else:
        nxt = f'slice_model(["{path}"]) with the user\'s presets: this profile is for {p.made_for or "another printer"}.'
    return {"job_dir": str(job), "model_3mf": str(path), "title": m.title, "profile": p.title, "fits": p.fits,
            "license": m.license, "next": nxt + " Then show the user the summary and get a yes before printing."}


@_tool_if(_on("collection"))
@_tucked
def makerworld_collect_pending() -> dict:
    """Add finished MakerWorld prints to the user's own MakerWorld collection (they switched this on).

    get_status shows "makerworld_to_collect" while some are waiting. Not while printing.
    """
    from . import makerworld as mw
    from .studio_ui import makerworld as smw
    from .studio_ui.printer import device_page

    todo = mw.pending()
    if not mw.collection():
        return {"error": "No collection name is set in Setup and calibration > Extras."}
    if not todo:
        return {"added": [], "failed": [], "left": 0}
    if device_page().read().in_print:
        return {"error": "The printer is printing; this waits until it's idle.", "left": len(todo)}
    added, failed = [], []
    for entry in todo:
        try:
            m = mw.model(int(entry["model_id"]))
            how = _studio_mw(lambda pid: smw.add_to_collection(pid, m, mw.collection()))
            mw.mark_collected(m.id)
            added.append({"title": entry.get("title"), "model_id": m.id, "result": how})
        except (mw.MakerWorldError, smw.StudioMakerWorldError) as e:
            failed.append({"title": entry.get("title"), "model_id": entry.get("model_id"), "why": str(e)})
    return {"added": added, "failed": failed, "left": len(mw.pending()), "collection": mw.collection()}


# ---------------------------------------------------------------- knowledge


@tool()
def list_presets(kind: Literal["machine", "process", "filament"], compatible_with: str = "") -> list[str]:
    """List Bambu Studio's presets of a kind that work with the user's printer (or the given machine preset)."""
    return profiles.list_presets(kind, compatible_with or config.DEFAULT_MACHINE)


@tool()
def lookup_setting(query: str, process: str = "", filament: str = "") -> list[dict]:
    """Search slicer settings by key or topic (e.g. 'brim', 'support angle', 'ironing').

    Returns each matching setting key, its current value for the given presets, which preset
    it comes from, and guidance on when/how to change it. Use the keys in slice_model overrides.
    process, filament: preset names; empty means the user's defaults.
    """
    return knowledge.lookup_setting(query, process=process, filament=filament)


@tool()
def read_guide(section: str = "") -> str:
    """Read the slicing and control guide for the user's printer. Pass a section title (e.g. 'Supports', 'Orientation',
    'Print sequence', 'Materials', 'Spotting print failures') or leave empty for the table of contents."""
    sections = knowledge._sections()
    if not section:
        return "Sections:\n" + "\n".join(f"- {t}" for t, _, _ in sections)
    for title, _, body in sections:
        if section.lower() in title.lower():
            return f"### {title}\n{body}"
    return "No such section. Sections: " + ", ".join(t for t, _, _ in sections)


@mcp.resource("bambu://guide", mime_type="text/markdown")
def guide() -> str:
    """The whole slicing and control guide."""
    return knowledge.guide_text()


# ---------------------------------------------------------------- models & slicing


@tool()
def analyze_model(path: str, overhang_deg: float = 45.0) -> dict:
    """Measure a model (STL/3MF/OBJ) and score orientation candidates.

    Candidates are rotations in degrees (about X, then Y, then Z) usable as slice_model `orient`,
    sorted best-first by: fits the bed, least overhang area, most bed contact.
    """
    return analysis.analyze_model(path, overhang_deg)


SLICE_DOC = """Slice model file(s) with Bambu Studio for the user's printer. Nothing is sent to the printer.

    - process: process preset name (list_presets 'process'); empty: the user's default.
    - filaments: one filament preset per filament used; empty: the user's default.
    - plate: Textured PEI Plate | Cool Plate | Engineering Plate | High Temp Plate | Cool Plate (SuperTack);
      empty: the user's usual plate. It sets the bed temperature, so it must be the plate on the printer.
    - overrides: setting key -> value, e.g. {"enable_support": 1, "support_type": "tree(auto)",
      "brim_type": "outer_only", "brim_width": 8, "print_sequence": "by object", "wall_loops": 3}.
    - orient: "auto" (Studio decides), "as_is", or [x, y, z] rotation in degrees.
    - use_project_settings: for one downloaded project .3mf (makerworld_download) made for this printer
      model: slice it with the designer's own settings. Only `plate` is applied; process, filaments,
      overrides and orient are ignored. plate_index picks the plate (1-based).
{eject}
    Returns a summary (time, grams, layers, settings used, job folder, confirm_token) and a preview image.
    Show this to the user and get a clear yes before printing.
    """
EJECT_DOC = """    - eject: "on" (the user switched this on) cools the bed after the print and pushes the part off the
      front. "off" when the user says no for this print. "dry_run" makes the same moves above the part
      without touching it. If it can't be done safely, the summary's "eject" says why and the job is a
      normal print. Parts too far back are moved forward and sliced again.
"""


def _failed(e: slicing.SliceError) -> list[Any]:
    return [{"error": str(e), "studio_message": e.studio_message, "job_dir": str(e.job_dir) if e.job_dir else None}]


def _slice(models, process, filaments, plate, overrides, orient, name, use_project_settings, plate_index, eject) -> list[Any]:
    try:
        if use_project_settings:
            if len(models) != 1 or not models[0].lower().endswith(".3mf"):
                return [{"error": "use_project_settings needs exactly one .3mf project"}]
            res = slicing.slice_project(Path(models[0]), plate=plate or None, plate_index=plate_index, name=name, eject_mode=eject)
            summary = json.loads((res.job_dir / "job.json").read_text(encoding="utf-8"))
            ignored = [k for k, v in (("process", process), ("filaments", filaments), ("overrides", overrides),
                                      ("orient", orient != "auto")) if v]
            if ignored:
                summary["ignored"] = f"{', '.join(ignored)}: the project's own settings were used"
            made_for = summary["settings_used"].get("machine")
            if made_for and made_for != config.DEFAULT_MACHINE:
                summary["wrong_printer"] = (f"This project is for '{made_for}', not '{config.DEFAULT_MACHINE}', so it can't be "
                                            "sent. Slice it again without use_project_settings.")
            if summary.get("makerworld") and settings.feature("collection"):
                summary["on_finish"] = "it's added to the user's MakerWorld collection when it finishes (say so when asking for the yes)"
        else:
            res = slicing.slice_model(slicing.SliceRequest(
                models=[Path(m) for m in models],
                process=process or config.DEFAULT_PROCESS,
                filaments=filaments or [config.DEFAULT_FILAMENT],
                overrides=overrides or {},
                orient=tuple(orient) if isinstance(orient, list) else orient,  # type: ignore[arg-type]
                name=name,
                plate=plate or config.DEFAULT_PLATE,
                eject=eject,
            ))
            summary = res.summary()
    except slicing.SliceError as e:
        return _failed(e)
    out: list[Any] = [summary]
    if res.thumbnail:
        out.append(Image(path=res.thumbnail))
    return out


if _on("auto_eject"):
    @tool(structured_output=False, description=SLICE_DOC.replace("{eject}", EJECT_DOC))
    def slice_model(
        models: list[str], process: str = "", filaments: list[str] | None = None, plate: str = "",
        overrides: dict[str, Any] | None = None, orient: str | list[float] = "auto", name: str | None = None,
        use_project_settings: bool = False, plate_index: int = 1, eject: Literal["on", "dry_run", "off"] = "on",
    ) -> list[Any]:
        return _slice(models, process, filaments, plate, overrides, orient, name, use_project_settings, plate_index, eject)
else:
    @tool(structured_output=False, description=SLICE_DOC.replace("{eject}", ""))
    def slice_model(
        models: list[str], process: str = "", filaments: list[str] | None = None, plate: str = "",
        overrides: dict[str, Any] | None = None, orient: str | list[float] = "auto", name: str | None = None,
        use_project_settings: bool = False, plate_index: int = 1,
    ) -> list[Any]:
        return _slice(models, process, filaments, plate, overrides, orient, name, use_project_settings, plate_index, "off")


@tool()
def open_in_studio(job: str) -> str:
    """Open a sliced job's 3MF in the Bambu Studio window so the user can inspect it."""
    d = _job_dir(job)
    subprocess.Popen([str(config.STUDIO_EXE), str(d / "sliced.3mf")], close_fds=True)
    return f"Opened {d / 'sliced.3mf'} in Bambu Studio."


@tool(structured_output=False)
@_tucked
def studio_preview(job: str, tab: Literal["Preview", "Prepare"] = "Preview") -> list[Any]:
    """Screenshot of Bambu Studio's own 3D view of a sliced job (Preview = toolpaths, Prepare = model).

    Uses a separate Studio window of the server's own, never the user's. Takes about a minute when
    that window has to (re)start.
    """
    from .studio_ui.preview import preview_screenshot

    d = _job_dir(job)
    img = preview_screenshot(d / "sliced.3mf", tab)
    h, w = img.shape[:2]
    if w > 1600:
        img = cv2.resize(img, (1600, int(h * 1600 / w)), interpolation=cv2.INTER_AREA)
    return [f"Bambu Studio {tab} of {d.name}", _png(img)]


@tool()
def list_jobs(limit: int = 10) -> list[dict]:
    """Most recent sliced jobs with their summaries."""
    out = []
    for d in sorted(config.JOBS_DIR.glob("*"), reverse=True):
        f = d / "job.json"
        if f.exists():
            s = json.loads(f.read_text(encoding="utf-8"))
            out.append({"job": d.name, **{k: s.get(k) for k in ("time_human", "filament_g", "layers", "settings_used")}})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- printer


MONITOR_EVERY_MIN = 90


def _monitoring_plan(job: str, time_s: float | None) -> dict:
    ask = "Tell the user they can ask you for a check at any time (check_print)."
    if (time_s or 0) > 2 * 3600:
        return {
            "plan": f"a check every {MONITOR_EVERY_MIN} minutes, if this app can run scheduled tasks",
            "instruction": (
                f"If you can create scheduled tasks here, offer the user one that runs every {MONITOR_EVERY_MIN} minutes "
                f"with this prompt: 'Run check_print(job=\"{job}\") on the bambu-studio MCP server and follow its rules. "
                "If it reports no print in progress, tell the user the print ended and delete this scheduled task.' "
                f"If you can't, say so. {ask}"
            ),
        }
    return {"plan": "on request", "instruction": ask}


@tool()
@_tucked
def send_print(
    job: str, confirm_token: str, start: bool = True, plate_check: str = "",
    ams_slot: Literal["", "A1", "A2", "A3", "A4"] = "",
    bed_leveling: Literal["studio", "on", "off"] = "studio",
    timelapse: Literal["studio", "on", "off"] = "studio",
    flow_calibration: Literal["studio", "on", "off"] = "studio",
) -> dict:
    """Send a sliced job to the printer. ONLY after the user clearly said yes to this job's summary.

    confirm_token comes from slice_model and must match the sliced file.
    start=True prints it now. Fails, without sending, if the printer is busy or the send window shows
      a problem; its picture is saved in the job folder.
    start=False only uploads it to the printer's storage (works while another job prints); the user
      can start it later from the printer or the Handy app.
    plate_check: check_id from check_build_plate (at most 15 min old), after you've looked at its
      picture and seen the build plate on and empty; or "user" after ask_user_plate_check. Needed when start=True.
    ams_slot: "A1".."A4" prints a single-filament job from that slot of a four-slot AMS. "" lets
      Bambu Studio match the filaments.
    bed_leveling, timelapse, flow_calibration: "studio" leaves them as they are in Bambu Studio;
      "on"/"off" only if the user asks.
    """
    from .monitor import used_plate_check, verify_plate_check
    from .studio_ui.send import SendError, send, upload

    d = _job_dir(job)
    try:
        if not start:
            return upload(d, confirm_token)
        problem = verify_plate_check(plate_check)
        if problem:
            return {"sent": False, "error": problem}
        res = send(d, confirm_token, bed_leveling, ams_slot, timelapse, flow_calibration)
    except (SendError, settings.SetupNeeded) as e:
        return {"sent": False, "error": str(e)}
    used_plate_check()
    res["monitoring"] = _monitoring_plan(d.name, res.get("time_s"))
    return res


@tool()
def ask_user_plate_check() -> dict:
    """For AIs that can't see pictures: opens a page on this PC with the camera picture, where the user
    checks that the build plate is on and empty. Once they say they've ticked it, call
    send_print(..., plate_check="user") within 15 minutes."""
    from .setup import open_page

    open_page("plate")
    return {"opened": True, "next": "Ask the user to look at the page that opened on the PC, tick it if the plate is on and empty, and "
            "tell you. Then send_print(..., plate_check=\"user\")."}


@tool(structured_output=False)
@_tucked
def check_build_plate() -> list[Any]:
    """Camera image to check before starting a print: is the build plate on (not the bare heatbed) and
    empty? Returns a check_id that send_print needs, and the user's own photos of the bed with and
    without the plate, if they took them in setup."""
    from .monitor import plate_check, plate_references

    info, frame = plate_check()
    out: list[Any] = [info, _png(frame)]
    for text, img in plate_references():
        out += [text, _png(img)]
    return out


@tool()
@_tucked
def get_status() -> dict:
    """Printer status from Bambu Studio: state, job, layer, %, remaining time, temperatures, messages."""
    from .studio_ui import printer

    try:
        return printer.status()
    except settings.SetupNeeded:
        raise
    except Exception as e:  # noqa: BLE001 - add the plug's state so an off printer is obvious
        from . import power

        if not power.configured():
            raise RuntimeError(f"Printer status unavailable: {e}. Is the printer on, and signed in to Bambu Studio?") from None
        try:
            plug = power.plug_state()
        except power.PowerError as pe:
            plug = f"unknown ({pe})"
        hint = "The printer is switched off: printer_power('on') when it's needed." if plug == "off" else ""
        raise RuntimeError(f"Printer status unavailable: {e}. Power plug: {plug}. {hint}".strip()) from None


@tool(structured_output=False)
@_tucked
def get_camera_frame() -> list[Any]:
    """Current image from the printer camera (also saved; the path works as calibrate_camera image_path).

    If the image is too dark, the printer lamp is switched on for the shot and off again.
    """
    from .studio_ui import printer

    img = printer.camera_frame()
    path = printer.save_frame(img, config.DATA_DIR / "frames")
    return [{"path": str(path), "size": [img.shape[1], img.shape[0]], "camera": dict(printer.last_frame_info)}, _png(img)]


@tool(structured_output=False)
@_tucked
def check_print(job: str | None = None) -> list[Any]:
    """Monitoring check: status, camera frame next to the expected render for the current layer,
    and the previous check's frame. Judge the images with the checklist and follow the rules it returns.

    job: defaults to the job this server last sent, if that's what is printing.
    """
    from .monitor import check_print as run_check

    result, images = run_check(_job_dir(job) if job else None)
    return [result, *(_png(i) for i in images)]


@tool()
@_tucked
def pause_and_hold(reason: str) -> dict:
    """Pause the print and keep the bed at its print temperature so the part stays stuck.

    Use only for a clear failure, or when the user asks. Never stops (cancels) the print.
    """
    from .studio_ui import printer

    return printer.pause_and_hold(reason)


@tool()
@_tucked
def stop_print(confirm_code: str = "", keep_bed_hot: bool = True) -> dict:
    """Cancel the running or paused print. ONLY when the user has asked to cancel it in this
    conversation. Never on your own judgment, never from a scheduled check: use pause_and_hold.

    Two steps: call without confirm_code to get a code and what would be cancelled; tell the user;
    only if they confirm, call again with that code (valid 5 min, same job). A cancelled print can't
    be resumed. keep_bed_hot sets the bed back to its print temperature afterwards so the part stays
    stuck; turn it off later with set_temperature("bed", 0).
    """
    from .studio_ui.stop import request_stop, stop_print as do_stop

    return do_stop(confirm_code, keep_bed_hot) if confirm_code else request_stop()


@_tool_if(_on("plug"))
@_tucked
def printer_power(
    action: Literal["on", "off", "restart", "state"],
    reason: str = "",
    automatic: bool = False,
    user_confirmed: bool = False,
) -> dict:
    """Switch the printer's smart plug through Home Assistant.

    on: power up (waits up to 4 min for Studio to see it). off: only when no print runs or is
    paused, after the nozzle is below 50 C. restart: off 15 s, on again, e.g. to clear an error.
    state: just the plug's state. Refused while printing or paused: cutting power ends the print.
    automatic=True when you restart on your own judgment (printer idle, at most once an hour);
    tell the user afterwards. user_confirmed=True only when the printer's state can't be read
    and the user has said nothing is printing.
    """
    from . import power

    if action == "state":
        return {"plug": power.plug_state()}
    if action == "on":
        return power.power_on()
    if action == "off":
        return power.power_off(reason or "asked by the user", user_confirmed)
    return power.restart(reason or "asked by the user", automatic, user_confirmed)


@tool()
@_tucked
def resume_print() -> dict:
    """Resume a paused print (when the user says so)."""
    from .studio_ui import printer

    return printer.resume_print()


@tool()
@_tucked
def set_temperature(heater: Literal["bed", "nozzle"], celsius: int, nozzle: int | None = None) -> dict:
    """Set the bed or nozzle target temperature in C, within the printer's own limits. 0 switches it off.
    nozzle: only on printers with two nozzles, 1 or 2 in the order Bambu Studio shows them."""
    from .studio_ui import printer

    return printer.set_temperature(heater, celsius, nozzle)


# ---------------------------------------------------------------- rendering & calibration


@tool(structured_output=False)
def render_expected_view(job: str, layer: int, bed_y: float | None = None, camera_image: str | None = None) -> list[Any]:
    """Render what a sliced job should look like from the printer camera after `layer` (1-based).

    If camera_image (a saved camera frame) is given, returns it side by side with the render.
    bed_y: where the bed is (G-code Y), on printers whose bed moves front to back; defaults to where it is
      at the end of that layer.
    """
    d = _job_dir(job)
    tp = parse_gcode(d / "plate_1.gcode")
    cam = camera.current_camera()
    idx = tp.layer_for_progress(layer)
    img = render.render_expected(tp, idx, cam, bed_y)
    note = {
        "layer": idx + 1,
        "total_layers": len(tp.layers),
        "z_mm": round(tp.layers[idx].z, 2) if tp.layers else 0,
        "camera_calibrated": cam.calibrated,
    }
    if not cam.calibrated:
        note["warning"] = "Camera not calibrated yet: the view angle is a rough guess. The user can do that in Setup and calibration."
    elif cam.approximate:
        note["warning"] = "The camera was calibrated from the plate corners only: compare shapes loosely."
    if camera_image:
        live = imgio.read(camera_image)
        if live is None:
            raise ValueError(f"Could not read image {camera_image}")
        img = render.side_by_side(live, img)
    return [note, _png(img)]


@tool(structured_output=False)
def calibrate_camera(
    image_path: str,
    image_points: list[list[float]],
    world_points: list[list[float]],
    bed_y: float,
    nozzle_z: float | None = None,
    save: bool = True,
) -> list[Any]:
    """Fit the printer camera's position from a camera frame. Setup and calibration does this for the
    user with a printed sheet; use this only if they ask.

    image_points: pixel [u, v] of reference points in the frame (4+; 6+ also fits focal length).
    world_points: matching [x, y, z] in mm in bed coordinates (0,0 is the front left corner of the bed,
      X right, Y towards the back, Z up).
    bed_y: the nozzle's G-code Y when the frame was taken (matters where the bed moves front to back).
    nozzle_z: the nozzle's Z then, needed for renders at other heights.
    Returns the reprojection error and the frame with the fitted bed grid drawn on it.
    """
    frame = imgio.read(image_path)
    if frame is None:
        raise ValueError(f"Could not read image {image_path}")
    h, w = frame.shape[:2]
    cam, rms = camera.solve_pose(
        [tuple(p) for p in image_points], [tuple(p) for p in world_points], (w, h), bed_ref_y=bed_y, ref_z=nozzle_z
    )
    cam.moves_y, cam.printer = printers.current().bed_moves_y, printers.current().name
    vis = calibration.draw(frame, cam, image_points, world_points)
    result = {"rms_error_px": round(rms, 2), "saved": False}
    if save:
        result["saved"] = str(cam.save())
    result["hint"] = "Green grid should sit on the bed; red circles = your points, green dots = fitted. Under ~5 px is good."
    return [result, _png(vis)]


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
