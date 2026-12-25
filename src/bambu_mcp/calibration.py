"""Camera calibration: a thin printed sheet with nine numbered marks, clicked in a photo.

The marks' real places come from the sliced G-code (Studio may shift the sheet), and the bed and nozzle
position at the end of the print from its last moves. From the clicks the camera's place and lens are fitted.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from . import camera, config, printers
from .gcode import Toolpaths, parse_gcode

AT = (0.2, 0.5, 0.8)  # where the marks sit, as parts of the bed's width and depth
ARM, BAR, HEIGHT = 14.0, 2.0, 0.4  # mm: size of a mark, thickness of its lines, two layers
DIGIT_W, DIGIT_H, DIGIT_X = 5.0, 10.0, 11.0
GOOD_PX = 5.0  # above this, suggest clicking again
SIZE_TOLERANCE = 1.5  # mm

# Seven-segment digits: a top, b upper right, c lower right, d bottom, e lower left, f upper left, g middle
_SEGMENTS = {1: "bc", 2: "abged", 3: "abgcd", 4: "fgbc", 5: "afgcd", 6: "afgedc", 7: "abc", 8: "abcdefg", 9: "abfgcd"}


class CalibrationError(RuntimeError):
    pass


@dataclass
class Fit:
    cam: camera.Camera
    rms: float
    worst: int  # the mark (1-9) that fits worst

    @property
    def good(self) -> bool:
        return self.rms <= GOOD_PX


# ---------------------------------------------------------------- the sheet


def layout(bed_mm: tuple[float, float]) -> list[tuple[float, float]]:
    """The marks' centres in order 1-9: front row first, left to right."""
    return [(bed_mm[0] * x, bed_mm[1] * y) for y in AT for x in AT]


def _digit(n: int, x: float, y: float) -> list[tuple[float, float, float, float]]:
    """Bars (x0, y0, x1, y1) of digit `n` with its lower left corner at (x, y)."""
    w, h, b = DIGIT_W, DIGIT_H, 1.4
    mid = y + h / 2
    parts = {
        "a": (x, y + h - b, x + w, y + h), "d": (x, y, x + w, y + b), "g": (x, mid - b / 2, x + w, mid + b / 2),
        "b": (x + w - b, mid, x + w, y + h), "c": (x + w - b, y, x + w, mid),
        "f": (x, mid, x + b, y + h), "e": (x, y, x + b, mid),
    }
    return [parts[s] for s in _SEGMENTS[n]]


def bars(bed_mm: tuple[float, float]) -> list[tuple[float, float, float, float]]:
    out = []
    for n, (x, y) in enumerate(layout(bed_mm), 1):
        out += [(x - ARM / 2, y - BAR / 2, x + ARM / 2, y + BAR / 2), (x - BAR / 2, y - ARM / 2, x + BAR / 2, y + ARM / 2)]
        out += _digit(n, x + DIGIT_X, y - DIGIT_H / 2)
    return out


def make_sheet(path: Path, bed_mm: tuple[float, float]) -> Path:
    import trimesh

    boxes = []
    for x0, y0, x1, y1 in bars(bed_mm):
        b = trimesh.creation.box(extents=(x1 - x0, y1 - y0, HEIGHT))
        b.apply_translation(((x0 + x1) / 2, (y0 + y1) / 2, HEIGHT / 2))
        boxes.append(b)
    path.parent.mkdir(parents=True, exist_ok=True)
    trimesh.util.concatenate(boxes).export(path)
    return path


def slice_sheet():
    """Slice the sheet for the user's printer with their default filament. Nothing is sent."""
    from . import slicing

    m = printers.current()
    stl = make_sheet(config.DATA_DIR / "calibration" / "camera_calibration_sheet.stl", m.bed_mm)
    res = slicing.slice_model(slicing.SliceRequest(
        models=[stl], orient="as_is", name="camera_calibration",
        overrides={"brim_type": "no_brim", "enable_support": 0, "skirt_loops": 0, "raft_layers": 0},
    ))
    sheet_marks(parse_gcode(res.gcode), m.bed_mm)  # raises if the marks aren't where they should be
    return res


def sheet_marks(tp: Toolpaths, bed_mm: tuple[float, float]) -> list[tuple[float, float, float]]:
    """Where the nine marks really are on the bed, from the sliced sheet."""
    if not tp.layers:
        raise CalibrationError("the sliced sheet is empty")
    first = tp.layers[0]
    keep = np.array([f not in ("Skirt", "Brim", "Prime tower") for f in first.features], bool)
    pts = first.segments[keep].reshape(-1, 3)[:, :2]
    if not len(pts):
        raise CalibrationError("the sliced sheet has no marks")
    b = np.array(bars(bed_mm))
    want = np.array([b[:, :2].min(0), b[:, 2:].max(0)])
    got = np.array([pts.min(0), pts.max(0)])
    if np.abs((got[1] - got[0]) - (want[1] - want[0])).max() > SIZE_TOLERANCE:
        raise CalibrationError(f"the sliced sheet measures {np.round(got[1] - got[0], 1)} mm instead of {np.round(want[1] - want[0], 1)} mm")
    shift = got.mean(0) - want.mean(0)
    out = []
    for n, (x, y) in enumerate(layout(bed_mm), 1):
        c = np.array([x, y]) + shift
        near = pts[np.abs(pts - c).max(1) < ARM / 2 + 1]
        if len(near) < 4 or np.abs(near.mean(0) - c).max() > ARM / 4:
            raise CalibrationError(f"mark {n} isn't where it should be in the sliced sheet")
        out.append((float(c[0]), float(c[1]), float(tp.max_z)))
    return out


# ---------------------------------------------------------------- fitting


def fit(clicks: list[tuple[float, float]], size: tuple[int, int], tp: Toolpaths) -> Fit:
    """Fit the camera from the nine marks clicked (in order) in a photo taken after the sheet finished."""
    m = printers.current()
    marks = sheet_marks(tp, m.bed_mm)
    if len(clicks) != len(marks):
        raise CalibrationError(f"click all {len(marks)} marks")
    return _fit(clicks, marks, size, tp.end_y, tp.end_z, m)


def fit_corners(clicks: list[tuple[float, float]], size: tuple[int, int], tp: Toolpaths) -> Fit:
    """Without printing: the build plate's corners (front left, front right, back right, back left).
    Only approximate: the plate isn't exactly the bed's size, and the printer is assumed to stand where
    the end of a print leaves it."""
    m = printers.current()
    w, d = m.bed_mm
    if len(clicks) != 4:
        raise CalibrationError("click the four corners")
    f = _fit(clicks, [(0, 0, 0), (w, 0, 0), (w, d, 0), (0, d, 0)], size, tp.end_y, tp.end_z, m)
    f.cam.approximate = True
    return f


def _fit(clicks, marks, size, end_y, end_z, m) -> Fit:
    w, h = size
    if any(not (0 <= u <= w and 0 <= v <= h) for u, v in clicks):
        raise CalibrationError("a click lies outside the picture")
    best = None
    for fov in (60, 80, 100, 120):  # the lens isn't known; start from several and keep the best
        try:
            cam, rms = camera.solve_pose(clicks, marks, size, bed_ref_y=end_y, fov_guess_deg=fov, ref_z=end_z)
        except (cv2.error, ValueError):
            continue
        if np.isfinite(rms) and _plausible(cam, marks) and (best is None or rms < best[1]):
            best = (cam, rms)
    if best is None:
        raise CalibrationError("These clicks don't fit any camera position. Check the order of the numbers and click again.")
    cam, rms = best
    cam.moves_y, cam.printer = m.bed_moves_y, m.name
    px, _ = cam.project(np.array(marks, float))
    err = np.linalg.norm(px - np.array(clicks, float), axis=1)
    return Fit(cam, rms, int(err.argmax()) + 1)


def _plausible(cam: camera.Camera, marks) -> bool:
    """In front of the camera, and the camera above the bed."""
    _, depth = cam.project(np.array(marks, float))
    R, _ = cv2.Rodrigues(cam.rvec)
    eye = (-R.T @ cam.tvec).ravel()
    return bool((depth > 0).all() and eye[2] > 0)


def draw(frame: np.ndarray, cam: camera.Camera, clicks=(), marks=()) -> np.ndarray:
    """The photo with the fitted bed grid (green), the clicks (red rings) and where they should be (green dots)."""
    vis = frame.copy()
    w, d = config.BED_SIZE_MM
    xs, ys = np.linspace(0, w, 9), np.linspace(0, d, 9)
    lines = [np.stack([np.full(20, x), np.linspace(0, d, 20), np.zeros(20)], 1) for x in xs]
    lines += [np.stack([np.linspace(0, w, 20), np.full(20, y), np.zeros(20)], 1) for y in ys]
    for pts in lines:
        px, depth = cam.project(pts)
        ok = (depth > 0) & (np.abs(px) < 1e5).all(1)
        if ok.all():
            cv2.polylines(vis, [px.astype(np.int32)], False, (0, 255, 0), 1, cv2.LINE_AA)
    for (u, v), p in zip(clicks, marks):
        q, _ = cam.project(np.array([p], float))
        cv2.circle(vis, (int(u), int(v)), 7, (0, 0, 255), 2, cv2.LINE_AA)
        cv2.circle(vis, tuple(int(c) for c in q[0]), 3, (0, 255, 0), -1, cv2.LINE_AA)
    return vis
