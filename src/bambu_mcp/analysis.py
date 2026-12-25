"""Geometry analysis to help choose a print orientation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import trimesh

from . import config

_AXIS_ROTATIONS: list[tuple[float, float, float]] = [
    (0, 0, 0), (180, 0, 0), (90, 0, 0), (-90, 0, 0), (0, 90, 0), (0, -90, 0),
]


def _rotation_to_down(normal: np.ndarray) -> tuple[float, float, float]:
    """Euler XYZ (deg, applied X then Y then Z) that points `normal` to -Z."""
    target = np.array([0.0, 0.0, -1.0])
    m = trimesh.geometry.align_vectors(normal, target)
    # Same convention as slicing._rotate_model: R = Rz @ Ry @ Rx
    rx, ry, rz = trimesh.transformations.euler_from_matrix(m, axes="sxyz")
    return tuple(round(float(np.degrees(a)), 2) for a in (rx, ry, rz))


def _apply(mesh: trimesh.Trimesh, rot: tuple[float, float, float]) -> trimesh.Trimesh:
    m = mesh.copy()
    for angle, axis in zip(rot, ([1, 0, 0], [0, 1, 0], [0, 0, 1])):
        if angle:
            m.apply_transform(trimesh.transformations.rotation_matrix(np.radians(angle), axis))
    m.apply_translation(-m.bounds[0])
    return m


def _score(mesh: trimesh.Trimesh, overhang_deg: float) -> dict[str, Any]:
    normals, areas = mesh.face_normals, mesh.area_faces
    zmin = mesh.bounds[0][2]
    face_min_z = mesh.triangles[:, :, 2].min(axis=1)
    face_max_z = mesh.triangles[:, :, 2].max(axis=1)
    on_bed = (face_max_z - zmin < 0.1) & (normals[:, 2] < -0.99)
    # A face overhangs when it points down more steeply than the threshold
    # measured from vertical (Studio's convention: 0 = vertical wall).
    limit = -np.sin(np.radians(overhang_deg))
    overhang = (normals[:, 2] < limit) & ~on_bed & (face_min_z - zmin > 0.1)
    ext = mesh.extents
    return {
        "height_mm": round(float(ext[2]), 2),
        "footprint_mm": [round(float(ext[0]), 2), round(float(ext[1]), 2)],
        "bed_contact_mm2": round(float(areas[on_bed].sum()), 1),
        "overhang_mm2": round(float(areas[overhang].sum()), 1),
        "fits_bed": bool(
            ext[2] <= config.MAX_HEIGHT_MM
            and min(ext[0], ext[1]) <= min(config.BED_SIZE_MM)
            and max(ext[0], ext[1]) <= max(config.BED_SIZE_MM)
        ),
    }


def analyze_model(path: Path | str, overhang_deg: float = 45.0) -> dict[str, Any]:
    """Size, volume and orientation candidates for a model file.

    Each candidate is a rotation (degrees about X, then Y, then Z) usable as
    `orient` in slice_model, scored by height, bed contact and overhang area.
    """
    mesh = trimesh.load(Path(path), force="mesh")
    if mesh.is_empty:
        raise ValueError(f"No geometry found in {path}")
    rotations = list(_AXIS_ROTATIONS)
    hull = mesh.convex_hull
    facet_areas = hull.facets_area if len(hull.facets) else np.array([])
    for i in np.argsort(facet_areas)[::-1][:3]:
        rot = _rotation_to_down(hull.facets_normal[i])
        if rot not in rotations:
            rotations.append(rot)
    candidates = []
    for rot in rotations:
        scored = _score(_apply(mesh, rot), overhang_deg)
        candidates.append({"rotation_deg": list(rot), **scored})
    candidates.sort(key=lambda c: (not c["fits_bed"], c["overhang_mm2"], -c["bed_contact_mm2"]))
    return {
        "file": str(path),
        "bbox_mm": [round(float(x), 2) for x in mesh.extents],
        "volume_cm3": round(float(abs(mesh.volume)) / 1000, 2),
        "watertight": bool(mesh.is_watertight),
        "triangles": int(len(mesh.faces)),
        "overhang_threshold_deg": overhang_deg,
        "candidates": candidates,
    }
