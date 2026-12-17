"""Unicode-safe, explicit 8-bit photograph IO. Raw acquisition needs its own calibration."""
from pathlib import Path

import cv2
import numpy as np


def read_image(path):
    image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None:
        raise ValueError("Cannot read image: " + str(path))
    if image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("Use 8-bit RGB photographs (JPEG/PNG/TIFF), not RAW, grayscale or alpha: " + str(path))
    return image


def write_image(path, image):
    path = Path(path)
    ok, encoded = cv2.imencode(path.suffix, image)
    if not ok:
        raise ValueError("Cannot encode: " + str(path))
    encoded.tofile(str(path))
