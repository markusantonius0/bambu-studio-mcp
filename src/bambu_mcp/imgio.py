"""Read and write pictures. OpenCV's own functions fail on paths with non-English letters on Windows."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def read(path: Path | str) -> np.ndarray | None:
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def write(path: Path | str, img: np.ndarray) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(path.suffix or ".png", img)
    if not ok:
        raise RuntimeError(f"Couldn't save the picture {path}")
    buf.tofile(str(path))
    return path
