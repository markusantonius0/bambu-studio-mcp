"""Parse Bambu Studio G-code into per-layer extrusion toolpaths."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# Features that are not part of the printed object (purge line, end moves, ...)
EXCLUDED_FEATURES = {"Custom"}
# Features visible from outside the part; used to keep big renders fast
VISIBLE_FEATURES = {"Outer wall", "Overhang wall", "Top surface", "Bottom surface", "Brim", "Skirt", "Support", "Support interface", "Prime tower", "Ironing"}

_WORD = re.compile(r"([GXYZEIJF])(-?\d*\.?\d+)")


@dataclass
class Layer:
    index: int
    z: float
    segments: np.ndarray  # (N, 2, 3) float32
    features: list[str]  # feature name per segment
    end_y: float  # nozzle Y (= the bed position where the bed moves front to back) when the layer ends


@dataclass
class Toolpaths:
    layers: list[Layer] = field(default_factory=list)
    end_y: float = 0.0  # where the last move leaves the nozzle: the position after the print has ended
    end_z: float = 0.0

    @property
    def max_z(self) -> float:
        return self.layers[-1].z if self.layers else 0.0

    def layer_for_progress(self, layer_number_1based: int) -> int:
        return max(0, min(len(self.layers) - 1, layer_number_1based - 1))


def _arc_points(x0, y0, x1, y1, i, j, clockwise: bool, step_mm: float = 1.0):
    cx, cy = x0 + i, y0 + j
    r = math.hypot(i, j)
    a0 = math.atan2(y0 - cy, x0 - cx)
    a1 = math.atan2(y1 - cy, x1 - cx)
    if clockwise:
        if a1 >= a0:
            a1 -= 2 * math.pi
    elif a1 <= a0:
        a1 += 2 * math.pi
    n = max(2, int(abs(a1 - a0) * r / step_mm) + 1)
    angles = np.linspace(a0, a1, n)
    pts = np.stack([cx + r * np.cos(angles), cy + r * np.sin(angles)], axis=1)
    pts[-1] = (x1, y1)
    return pts


def parse_gcode(path: Path | str) -> Toolpaths:
    tp = Toolpaths()
    x = y = z = 0.0
    e_abs = 0.0
    relative_e = True  # Bambu uses M83
    relative_xyz = False
    started = False
    feature = "Custom"
    layer_z = 0.0
    segs: list[tuple] = []
    feats: list[str] = []

    def close_layer():
        if started:
            arr = np.array(segs, dtype=np.float32).reshape(-1, 2, 3)
            tp.layers.append(Layer(len(tp.layers), layer_z, arr, list(feats), y))

    with Path(path).open("r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            if raw.startswith(";"):
                if raw.startswith("; CHANGE_LAYER"):
                    close_layer()
                    started = True
                    segs, feats = [], []
                elif raw.startswith("; Z_HEIGHT:"):
                    layer_z = float(raw.split(":", 1)[1])
                elif raw.startswith("; FEATURE:"):
                    feature = raw.split(":", 1)[1].strip()
                continue
            line = raw.split(";", 1)[0].strip()
            if not line:
                continue
            cmd = line.split(None, 1)[0]
            if cmd == "M83":
                relative_e = True
                continue
            if cmd == "M82":
                relative_e = False
                continue
            if cmd == "G90":
                relative_xyz = False
                continue
            if cmd == "G91":
                relative_xyz = True
                continue
            if cmd == "G92":
                w = dict(_WORD.findall(line))
                if "E" in w:
                    e_abs = float(w["E"])
                continue
            if cmd == "G380" and "S2" in line:  # a Z move that stops if it touches something (some printers' end G-code)
                w = dict(_WORD.findall(line))
                if "Z" in w:
                    z = z + float(w["Z"]) if relative_xyz else float(w["Z"])
                continue
            if cmd not in ("G0", "G1", "G2", "G3"):
                continue
            w = {k: float(v) for k, v in _WORD.findall(line[len(cmd):])}
            nx, ny, nz = x, y, z
            if relative_xyz:
                nx += w.get("X", 0.0)
                ny += w.get("Y", 0.0)
                nz += w.get("Z", 0.0)
            else:
                nx = w.get("X", x)
                ny = w.get("Y", y)
                nz = w.get("Z", z)
            extruding = False
            if "E" in w:
                if relative_e:
                    extruding = w["E"] > 0
                else:
                    extruding = w["E"] > e_abs
                    e_abs = w["E"]
            if extruding and started and feature not in EXCLUDED_FEATURES and cmd != "G0":
                if cmd in ("G2", "G3") and ("I" in w or "J" in w):
                    pts = _arc_points(x, y, nx, ny, w.get("I", 0.0), w.get("J", 0.0), cmd == "G2")
                    zs = np.linspace(z, nz, len(pts))
                    for k in range(len(pts) - 1):
                        segs.append(((pts[k][0], pts[k][1], zs[k]), (pts[k + 1][0], pts[k + 1][1], zs[k + 1])))
                        feats.append(feature)
                else:
                    segs.append(((x, y, z), (nx, ny, nz)))
                    feats.append(feature)
            x, y, z = nx, ny, nz
    close_layer()
    tp.end_y, tp.end_z = y, z
    # Drop trailing layers with nothing printed (end G-code)
    while tp.layers and len(tp.layers[-1].segments) == 0 and tp.layers[-1].z <= (tp.layers[-2].z if len(tp.layers) > 1 else 0):
        tp.layers.pop()
    return tp
