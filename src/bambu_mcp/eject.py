"""Auto-eject: push the finished part off the front of the bed.

Idea and G-code outline from bambu-autoeject by marcosz190 (MIT License, commit 1f84301,
https://github.com/marcosz190/bambu-autoeject). That project had not been run on a real
printer when this was written, and neither had this.

After the normal end of the print the printer turns the heaters off, waits for the bed to
cool so the part lets go, lowers the nozzle behind the parts and drives the bed back so the
nozzle and toolhead push them off the front.

What differs from upstream, and why:
- Head clearance. Upstream comes down 8 mm behind the first layer. The A1's head reaches up to
  `extruder_clearance_max_radius` (73 mm) from the nozzle and only `nozzle_height` (4.76 mm)
  above its tip, so it would land on any taller part. Here everything taller than that
  (overhangs and supports included) must be at least the radius in front of the nozzle.
- Short parts. The push height follows the shortest object, and parts too short to catch are refused.
- Brims. They count in the area to stay behind, the nozzle passes above them, and they add cooling time.
- The progress stays at 99 % until the push is over, so nothing treats the printer as idle.
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .gcode import Toolpaths, parse_gcode

MODES = ("on", "dry_run", "off")
MARK_START = "; ===== AUTO-EJECT START ====="
MARK_END = "; ===== AUTO-EJECT END ====="

PRINTER = "Bambu Lab A1"
PLATE = "Textured PEI Plate"
REFUSED_FILAMENTS = ("TPU",)  # grips PEI even when cold, and bends instead of sliding

Y_BACK_MAX = 254.0  # further back is the nozzle wiping area
Y_FRONT = -0.5  # the stock start G-code goes here too
MIN_Y_AFTER_SHIFT = 8.0  # keep clear of the purge line on the front edge
BEHIND = 8.0  # nozzle distance behind the rearmost plastic
HEAD_MARGIN = 0.8  # parts this much below nozzle_height count as passing under the head
PUSH_Z, MIN_PUSH_Z = 1.0, 0.5
MIN_HEIGHT, MAX_HEIGHT = 1.0, 240.0
Z_MAX = 250.0
COOL_MIN, COOL_MIN_BRIM = 20, 25  # minutes; timed, because some bed sensors read near 0 C
PUSH_F, SWEEP_F = 1500, 3000  # mm/min
CURRENTS = "M17 X0.65 Y1.2 Z0.6"  # stock start G-code defaults
PUSH_CURRENTS = "M17 X0.5 Y0.7"  # weaker: a stuck part makes the motor skip instead of forcing it


class EjectError(Exception):
    """Why an eject can't be added to this job."""


class TooFarBack(EjectError):
    def __init__(self, message: str, shift: float):
        super().__init__(message)
        self.shift = shift  # mm the parts would have to move forward


@dataclass
class EjectPlan:
    height: float
    push_z: float
    z_safe: float
    y_back: float
    first_lanes: list[float]  # through the middle of each object
    sweep_lanes: list[float]
    cool_min: int
    brim: bool
    dry_run: bool
    notes: list[str]

    @property
    def minutes(self) -> int:
        """Rough extra time: cooling plus moves."""
        lift = (self.z_safe - self.push_z) / 20 * 2
        back = (self.y_back - Y_FRONT) / 100
        moves = len(self.first_lanes) * (lift + back * (1 + 6000 / PUSH_F))
        moves += len(self.sweep_lanes) * (lift + back * (1 + 6000 / SWEEP_F))
        return self.cool_min + round(moves / 60) + 1

    def summary(self) -> dict:
        return {
            "added": True,
            "mode": "dry_run" if self.dry_run else "on",
            "extra_minutes": self.minutes,
            "cooling_minutes": self.cool_min,
            "push_height_mm": self.push_z,
            "brim": self.brim,
            "notes": self.notes,
        }


# ---------------------------------------------------------------- reading the job


def _config(text: str, key: str) -> str | None:
    m = re.search(rf"^; {re.escape(key)} = (.*)$", text, re.M)
    return m.group(1).strip() if m else None


def _number(text: str, key: str) -> float:
    try:
        return float((_config(text, key) or "").split(",")[0])
    except ValueError:
        raise EjectError(f"the sliced file doesn't say '{key}'") from None


def _object_heights(text: str) -> list[float]:
    m = re.search(r"^; object max height: (.*)$", text, re.M)
    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", m.group(1))] if m else []


def object_centers(three_mf: Path, plate_index: int = 1) -> list[float]:
    """X of the middle of each object, front object first."""
    try:
        with zipfile.ZipFile(three_mf) as z:
            boxes = [o["bbox"] for o in json.loads(z.read(f"Metadata/plate_{plate_index}.json"))["bbox_objects"]]
    except (KeyError, ValueError, OSError, zipfile.BadZipFile):
        return []
    return [(b[0] + b[2]) / 2 for b in sorted(boxes, key=lambda b: b[1])]


def plan(text: str, tp: Toolpaths, centers: list[float], dry_run: bool = False) -> EjectPlan:
    """Work out the push for a sliced job, or raise EjectError saying why it can't be done safely."""
    model = _config(text, "printer_model")
    if model != PRINTER:
        raise EjectError(f"it was sliced for {model or 'an unknown printer'}, not the {PRINTER}")
    bed = _config(text, "curr_bed_type")
    if bed != PLATE:
        raise EjectError(f"parts only let go reliably on the {PLATE}, and this job is for {bed or 'an unknown plate'}")
    filament = _config(text, "filament_type") or ""
    for f in REFUSED_FILAMENTS:
        if f in filament.upper():
            raise EjectError(f"{f} grips the plate even when cold and bends instead of sliding off")

    layers = [la for la in tp.layers if len(la.segments)]
    if not layers:
        raise EjectError("no printed lines were found in the G-code")
    height = max(la.z for la in layers)
    shortest = min([height, *_object_heights(text)])
    if shortest < MIN_HEIGHT:
        raise EjectError(f"a part is only {shortest:g} mm tall, too short for the nozzle to catch without scraping the plate")
    if height > MAX_HEIGHT:
        raise EjectError(f"the part is {height:g} mm tall, so the head can't lift over it")

    under_head = _number(text, "nozzle_height") - HEAD_MARGIN  # shorter than this passes under the head
    xmin = min(float(la.segments[..., 0].min()) for la in layers)
    xmax = max(float(la.segments[..., 0].max()) for la in layers)
    ymin = min(float(la.segments[..., 1].min()) for la in layers)
    need = max(float(la.segments[..., 1].max()) for la in layers) + BEHIND
    tall = [float(la.segments[..., 1].max()) for la in layers if la.z > under_head]
    if tall:
        need = max(need, max(tall) + _number(text, "extruder_clearance_max_radius"))
    if need > Y_BACK_MAX:
        shift = need - Y_BACK_MAX
        fits = ymin - shift >= MIN_Y_AFTER_SHIFT
        raise TooFarBack(
            f"the parts sit {shift:.0f} mm too far back for the head to come down behind them"
            + ("" if fits else ", and there's no room to move them forward (try turning them so the long side runs left to right)"),
            shift if fits else 0.0,
        )

    push_z = round(min(PUSH_Z, max(MIN_PUSH_Z, shortest / 2)), 2)
    # Below the head's height only the nozzle tip pushes, so lanes must be close together.
    spacing = 6.0 if shortest < 8 else 15.0
    lo, hi = max(xmin + 1, 0.0), min(xmax - 1, 256.0)
    if hi <= lo:
        lo = hi = (xmin + xmax) / 2
    n = int((hi - lo) / spacing) + 1
    sweep = [round(lo + (hi - lo) * i / n, 2) for i in range(n + 1)] if hi > lo else [round(lo, 2)]
    first: list[float] = []
    for c in centers or [(xmin + xmax) / 2]:
        c = round(min(max(c, lo), hi), 2)
        if c not in first:
            first.append(c)

    brim = any("Brim" in la.features for la in layers[:3])
    notes = []
    if brim:
        notes.append(
            "Has a brim: it holds on harder, so cooling is longer. It should leave with the part, but any bit "
            "that tears off is too thin to push. Look for it in the next build plate check."
        )
    if shortest < 5:
        notes.append(f"Short part ({shortest:g} mm): only the nozzle tip pushes it, at {push_z:g} mm.")
    return EjectPlan(
        height=height, push_z=push_z, z_safe=min(height + 8, Z_MAX), y_back=Y_BACK_MAX,
        first_lanes=first, sweep_lanes=sweep, cool_min=COOL_MIN_BRIM if brim else COOL_MIN,
        brim=brim, dry_run=dry_run, notes=notes,
    )


# ---------------------------------------------------------------- G-code


def block(p: EjectPlan) -> str:
    z_push = p.z_safe if p.dry_run else p.push_z
    total = p.minutes
    out = [
        MARK_START,
        "M400",
        "M140 S0 ; bed off",
        "M104 S0 ; nozzle off",
        "G90",
        CURRENTS,
        f"G1 Z{p.z_safe:.2f} F1200 ; above the parts",
        "G1 X128 Y128 F6000",
        "M106 S255 ; fan helps cooling",
    ]
    for i in range(p.cool_min):
        # 99 %: at 100 % the printer would look idle, and its power could be cut mid-push
        out += [f"M73 P99 R{total - i}", "M400 S60 ; cooling"]
    out += ["M106 S0", f"M73 P99 R{total - p.cool_min}"]

    def lanes(xs: list[float], feed: int) -> None:
        out.append(f"{PUSH_CURRENTS} ; weaker motors: a stuck part makes them skip")
        for x in xs:
            out.extend([
                f"G1 Z{p.z_safe:.2f} F1200",
                f"G1 X{x:.2f} Y{p.y_back:.2f} F6000",
                f"G1 Z{z_push:.2f} F1200",
                f"G1 Y{Y_FRONT:.2f} F{feed} ; push to the front",
            ])
        # Skipped steps would put every later move off, so find home again each time.
        out.extend([f"G1 Z{p.z_safe:.2f} F1200", "M400", CURRENTS, "G28 X ; re-home XY", "G90"])

    lanes(p.first_lanes, PUSH_F)
    lanes(p.sweep_lanes, SWEEP_F)
    out += ["G1 X-48 Y180 F3600 ; the stock parking spot", "M400", MARK_END]
    return "\n".join(out) + "\n"


def insert(text: str, eject_block: str) -> str:
    """Put the block at the end of the stock end G-code, just before the motors are released."""
    if MARK_START in text:
        raise EjectError("this job already has an eject")
    end = text.rfind("\n; MACHINE_END_GCODE_START")
    spots = [m.start() + 1 for m in re.finditer(r"\nM18 X Y Z[ \t]*(?=\r?\n)", text[end:])] if end >= 0 else []
    if len(spots) != 1:
        raise EjectError("the end G-code isn't the stock A1 one, so there's no safe place for the eject")
    at = end + spots[0]
    return text[:at] + eject_block + text[at:]


# ---------------------------------------------------------------- files


def rewrite_3mf(three_mf: Path, changes: dict[str, bytes], drop: tuple[str, ...] = (), dest: Path | None = None) -> Path:
    """Copy `three_mf` with some members replaced or dropped (in place unless `dest` is given)."""
    with zipfile.ZipFile(three_mf) as zi:
        items = [(i, changes.get(i.filename, None) or zi.read(i.filename)) for i in zi.infolist() if i.filename not in drop]
    out = dest or three_mf.with_suffix(".tmp")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
        for item, data in items:
            zo.writestr(item, data)
    if dest is None:
        out.replace(three_mf)
        return three_mf
    return out


def add_to_job(three_mf: Path, gcode: Path, plate_index: int = 1, dry_run: bool = False) -> dict:
    """Add the eject to a sliced job: the G-code file and the copy inside the 3MF. Returns its summary."""
    member = f"Metadata/plate_{plate_index}.gcode"
    raw = gcode.read_bytes()
    with zipfile.ZipFile(three_mf) as z:
        if member not in z.namelist() or z.read(member) != raw:
            raise EjectError("the G-code inside the 3MF isn't the one that was sliced")
    text = raw.decode("utf-8")
    p = plan(text, parse_gcode(gcode), object_centers(three_mf, plate_index), dry_run)
    data = insert(text, block(p)).encode("utf-8")
    rewrite_3mf(three_mf, {member: data, f"{member}.md5": hashlib.md5(data).hexdigest().upper().encode()})
    gcode.write_bytes(data)
    return p.summary()


_ITEM = re.compile(r'(<item\b[^>]*?\btransform=")([^"]+)(")')


def move_models(three_mf: Path, dest: Path, forward: float, plate_index: int = 1) -> Path:
    """Copy a single-plate project with every model moved `forward` mm, without its old G-code."""
    member = "3D/3dmodel.model"
    with zipfile.ZipFile(three_mf) as z:
        head, sep, build = z.read(member).decode("utf-8").partition("<build")
        gcodes = tuple(n for n in z.namelist() if re.fullmatch(r"Metadata/plate_\d+\.gcode(\.md5)?", n))
        plates = [n for n in z.namelist() if re.fullmatch(r"Metadata/plate_\d+\.json", n)]
    if len(plates) > 1 or plate_index != 1:
        raise EjectError("the project has several plates, so its parts can't be moved forward automatically")

    def move(m: re.Match) -> str:
        v = m.group(2).split()
        v[10] = f"{float(v[10]) - forward:.6f}"
        return m.group(1) + " ".join(v) + m.group(3)

    build, n = _ITEM.subn(move, build)
    if not n:
        raise EjectError("the models' positions weren't found in the project")
    return rewrite_3mf(three_mf, {member: (head + sep + build).encode("utf-8")}, drop=gcodes, dest=dest)


# ---------------------------------------------------------------- while printing


def ejecting(s, eject: dict | None) -> bool:
    """Is this print in its eject phase (cooling or pushing)? `s` is a DeviceStatus."""
    return bool(
        eject and eject.get("added") and s.in_print and s.total_layers and s.layer == s.total_layers
        and s.nozzle_target == 0 and (s.percent or 0) >= 97
    )


def in_studio_copy(pid: int, temp: Path) -> bool | None:
    """Does the G-code Studio (process `pid`) has loaded contain the eject? None if it can't be found.

    Studio keeps the opened file's G-code in %TEMP%/bamboo_model/<day>/<time>#<pid>#<n>/Metadata
    (identical to our file). A fresh slice in Studio adds a newer one there.
    """
    files = [f for f in (temp / "bamboo_model").glob(f"*/*#{pid}#*/Metadata/*") if f.name.endswith(".gcode")]
    if not files:
        return None
    # A fresh slice is ".<pid>.<n>.gcode"; the loaded file keeps its older date from the 3MF.
    newest = max(files, key=lambda f: (f.name.startswith("."), f.stat().st_mtime))
    with newest.open("rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 200_000))
        return MARK_END.encode() in f.read()
