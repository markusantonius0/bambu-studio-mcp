"""Pinhole camera model for the printer camera, and pose calibration.

Coordinates: the *bed frame* (G-code X/Y/Z, mm) at the moment the calibration picture was taken.

- Printers whose bed moves front to back (A1 and the like): a point printed at bed Y=b appears, when
  the nozzle is at Y, where bed point b + (bed_ref_y - Y) was in the calibration picture. Their camera
  rides on the gantry, so it also moves with Z.
- Printers whose bed moves up and down (P1, X1, H2 and the like): the camera is fixed and the bed sinks
  as Z grows. There is no Y movement (`moves_y` is false).

Either way, at nozzle height z the part sits (z - ref_z) lower in the camera's view than at calibration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from . import config


@dataclass
class Camera:
    K: np.ndarray
    dist: np.ndarray
    rvec: np.ndarray
    tvec: np.ndarray
    size: tuple[int, int]  # (w, h)
    bed_ref_y: float = 128.0
    calibrated: bool = True
    ref_z: float | None = None  # nozzle Z at calibration (None: ignore Z moves)
    moves_y: bool = True  # the bed moves front to back
    approximate: bool = False  # from the plate corners only
    printer: str = ""

    def project(
        self, pts_bed: np.ndarray, bed_y: float | None = None, nozzle_z: float | None = None
    ) -> tuple[np.ndarray, np.ndarray]:
        """Project (N,3) bed-frame points. Returns (N,2) pixels and (N,) camera depth."""
        pts = np.asarray(pts_bed, dtype=np.float64).reshape(-1, 3).copy()
        if bed_y is not None and self.moves_y:
            pts[:, 1] += self.bed_ref_y - bed_y
        if nozzle_z is not None and self.ref_z is not None:
            pts[:, 2] -= nozzle_z - self.ref_z
        px, _ = cv2.projectPoints(pts, self.rvec, self.tvec, self.K, self.dist)
        R, _ = cv2.Rodrigues(self.rvec)
        depth = (pts @ R.T + self.tvec.reshape(1, 3))[:, 2]
        return px.reshape(-1, 2), depth

    def save(self, path: Path | None = None) -> Path:
        path = path or config.CALIBRATION_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "K": self.K.tolist(),
                    "dist": self.dist.ravel().tolist(),
                    "rvec": self.rvec.ravel().tolist(),
                    "tvec": self.tvec.ravel().tolist(),
                    "size": list(self.size),
                    "bed_ref_y": self.bed_ref_y,
                    "ref_z": self.ref_z,
                    "moves_y": self.moves_y,
                    "approximate": self.approximate,
                    "printer": self.printer,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return path

    @classmethod
    def load(cls, path: Path | None = None) -> "Camera":
        d = json.loads((path or config.CALIBRATION_FILE).read_text(encoding="utf-8"))
        return cls(
            K=np.array(d["K"], dtype=np.float64),
            dist=np.array(d["dist"], dtype=np.float64),
            rvec=np.array(d["rvec"], dtype=np.float64).reshape(3, 1),
            tvec=np.array(d["tvec"], dtype=np.float64).reshape(3, 1),
            size=tuple(d["size"]),
            bed_ref_y=float(d.get("bed_ref_y", 128.0)),
            ref_z=d.get("ref_z"),
            moves_y=bool(d.get("moves_y", True)),
            approximate=bool(d.get("approximate")),
            printer=d.get("printer", ""),
        )


def intrinsics_from_fov(size: tuple[int, int], fov_deg: float) -> np.ndarray:
    w, h = size
    f = (w / 2) / np.tan(np.radians(fov_deg) / 2)
    return np.array([[f, 0, w / 2], [0, f, h / 2], [0, 0, 1]], dtype=np.float64)


def look_at(eye, target, size=(1280, 720), fov_deg=80.0, bed_ref_y=128.0) -> Camera:
    """Build a camera at `eye` looking at `target` (bed frame, Z up)."""
    eye, target = np.asarray(eye, float), np.asarray(target, float)
    fwd = target - eye
    fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, [0, 0, 1.0])
    right /= np.linalg.norm(right)
    down = np.cross(fwd, right)
    R = np.stack([right, down, fwd])  # rows: camera x, y, z axes in world
    rvec, _ = cv2.Rodrigues(R)
    tvec = (-R @ eye).reshape(3, 1)
    return Camera(intrinsics_from_fov(size, fov_deg), np.zeros(5), rvec, tvec, size, bed_ref_y)


def default_camera() -> Camera:
    """Rough guess (front left, above the bed) until calibrated."""
    from . import printers

    m = printers.current()
    w, d = m.bed_mm
    cam = look_at(eye=(-0.16 * w, -0.23 * d, 1.02 * w), target=(w / 2, d / 2, 20), bed_ref_y=d / 2)
    cam.calibrated, cam.moves_y = False, m.bed_moves_y
    return cam


def current_camera() -> Camera:
    """The calibrated camera, if it was calibrated for the printer that's chosen now."""
    from . import printers

    if config.CALIBRATION_FILE.exists():
        cam = Camera.load()
        if cam.printer in ("", printers.current().name):
            return cam
    return default_camera()


def solve_pose(
    image_pts: list[tuple[float, float]],
    world_pts: list[tuple[float, float, float]],
    size: tuple[int, int],
    bed_ref_y: float,
    fov_guess_deg: float = 80.0,
    ref_z: float | None = None,
) -> tuple[Camera, float]:
    """Fit the camera pose from matched points. Returns (camera, RMS reprojection error px).

    With 6+ points the focal length is refined too, with 8+ also radial distortion k1;
    with 4-5 only the pose.
    """
    img = np.asarray(image_pts, dtype=np.float64).reshape(-1, 2)
    obj = np.asarray(world_pts, dtype=np.float64).reshape(-1, 3)
    if len(img) != len(obj) or len(img) < 4:
        raise ValueError("Need at least 4 matching image/world points")
    K = intrinsics_from_fov(size, fov_guess_deg)
    dist = np.zeros(5)
    if len(img) >= 6:
        flags = (
            cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_FIX_ASPECT_RATIO | cv2.CALIB_FIX_PRINCIPAL_POINT
            | cv2.CALIB_ZERO_TANGENT_DIST | cv2.CALIB_FIX_K2 | cv2.CALIB_FIX_K3
        )
        if len(img) < 8:  # wide lenses bend straight lines; fit that (k1) when there are enough points
            flags |= cv2.CALIB_FIX_K1
        try:
            _, K, dist, rvecs, tvecs = cv2.calibrateCamera(
                [obj.astype(np.float32)], [img.astype(np.float32)], size, K, dist, flags=flags
            )
            rvec, tvec = rvecs[0], tvecs[0]
        except cv2.error:
            ok, rvec, tvec = cv2.solvePnP(obj, img, K, dist, flags=cv2.SOLVEPNP_ITERATIVE)
    else:
        ok, rvec, tvec = cv2.solvePnP(obj, img, K, dist, flags=cv2.SOLVEPNP_ITERATIVE)
    cam = Camera(K, np.asarray(dist).ravel()[:5], rvec.reshape(3, 1), tvec.reshape(3, 1), size, bed_ref_y, ref_z=ref_z)
    proj, _ = cam.project(obj)
    rms = float(np.sqrt(np.mean(np.sum((proj - img) ** 2, axis=1))))
    return cam, rms
