"""Render the sliced toolpaths up to a layer, as the printer camera would see them."""

from __future__ import annotations

import cv2
import numpy as np

from . import config
from .camera import Camera
from .gcode import VISIBLE_FEATURES, Toolpaths

BG = (40, 40, 40)
BED = (90, 90, 90)
PAST = np.array((200, 200, 200), dtype=float)  # light grey, shaded by height
CURRENT = (0, 165, 255)  # orange (BGR)
FULL_DETAIL_LAYERS = 3  # most recent layers drawn with every feature


def render_expected(
    tp: Toolpaths,
    layer: int,
    cam: Camera,
    bed_y: float | None = None,
    highlight_current: bool = True,
    background: np.ndarray | None = None,
    nozzle_z: float | None = None,
) -> np.ndarray:
    """BGR image of everything printed up to and including `layer` (0-based).

    nozzle_z: where the gantry (and the camera on it) is; defaults to the layer's height.
    """
    w, h = cam.size
    img = background.copy() if background is not None else np.full((h, w, 3), BG, np.uint8)
    if not tp.layers:
        return img
    layer = max(0, min(layer, len(tp.layers) - 1))
    if bed_y is None:
        bed_y = tp.layers[layer].end_y
    if nozzle_z is None:
        nozzle_z = tp.layers[layer].z

    # Bed outline
    bw, bh = config.BED_SIZE_MM
    corners = np.array([[0, 0, 0], [bw, 0, 0], [bw, bh, 0], [0, bh, 0]], float)
    px, depth = cam.project(corners, bed_y, nozzle_z)
    if (depth > 0).all():
        cv2.polylines(img, [px.astype(np.int32)], True, BED, 2, cv2.LINE_AA)

    # Line width: project a 0.45 mm extrusion at the part's centre
    centre = _centre(tp, layer)
    p, _ = cam.project(np.array([centre, centre + [0.45, 0, 0]]), bed_y, nozzle_z)
    thick = max(1, int(round(np.linalg.norm(p[1] - p[0]))))

    max_z = max(tp.layers[layer].z, 0.2)
    for i in range(layer + 1):
        L = tp.layers[i]
        if not len(L.segments):
            continue
        segs = L.segments
        if i < layer + 1 - FULL_DETAIL_LAYERS:
            mask = np.fromiter((f in VISIBLE_FEATURES for f in L.features), bool, len(L.features))
            segs = segs[mask]
            if not len(segs):
                continue
        flat = segs.reshape(-1, 3)
        px, depth = cam.project(flat, bed_y, nozzle_z)
        ok = (depth[0::2] > 0) & (depth[1::2] > 0)
        lines = px.reshape(-1, 2, 2)[ok].astype(np.int32)
        if not len(lines):
            continue
        if highlight_current and i == layer:
            color = CURRENT
        else:
            shade = 0.45 + 0.55 * (L.z / max_z)
            color = tuple(int(c) for c in PAST * shade)
        cv2.polylines(img, list(lines), False, color, thick, cv2.LINE_AA)
    return img


def _centre(tp: Toolpaths, layer: int) -> np.ndarray:
    segs = [L.segments.reshape(-1, 3) for L in tp.layers[: layer + 1] if len(L.segments)]
    if not segs:
        return np.array([128.0, 128.0, 0.0])
    allp = np.concatenate(segs)
    return (allp.min(0) + allp.max(0)) / 2


def side_by_side(live: np.ndarray, expected: np.ndarray, labels=("Camera", "Expected")) -> np.ndarray:
    h = max(live.shape[0], expected.shape[0])

    def fit(im):
        if im.shape[0] != h:
            im = cv2.resize(im, (int(im.shape[1] * h / im.shape[0]), h))
        return im

    a, b = fit(live), fit(expected)
    out = np.concatenate([a, np.zeros((h, 8, 3), np.uint8), b], axis=1)
    for x, text in ((10, labels[0]), (a.shape[1] + 18, labels[1])):
        cv2.putText(out, text, (x, 32), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(out, text, (x, 32), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, cv2.LINE_AA)
    return out


def overlay(
    live: np.ndarray, cam: Camera, tp: Toolpaths, layer: int, bed_y: float | None = None, nozzle_z: float | None = None
) -> np.ndarray:
    """Draw the expected toolpaths on top of the live frame (for calibration checks)."""
    live = cv2.resize(live, cam.size) if (live.shape[1], live.shape[0]) != tuple(cam.size) else live
    drawn = render_expected(tp, layer, cam, bed_y, background=live, nozzle_z=nozzle_z)
    return cv2.addWeighted(live, 0.4, drawn, 0.6, 0)
