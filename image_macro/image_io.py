from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def imread_unicode(path: str, flags: int = cv2.IMREAD_COLOR):
    """Read an image from a Unicode path on Windows/Linux/macOS."""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except (OSError, ValueError):
        return None
    if data.size == 0:
        return None
    return cv2.imdecode(data, flags)


def imwrite_unicode(path: str, image, params=None) -> bool:
    """Write an image to a Unicode path, avoiding cv2.imwrite Windows path limits."""
    suffix = Path(path).suffix or ".png"
    try:
        ok, encoded = cv2.imencode(suffix, image, params or [])
        if not ok:
            return False
        encoded.tofile(str(path))
        return True
    except (cv2.error, OSError, ValueError):
        return False
