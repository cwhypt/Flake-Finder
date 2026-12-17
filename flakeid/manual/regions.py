"""Original-pixel rectangles shared by projects, analysis and registration."""
import numpy as np


def rectangles_mask(shape, rectangles, label="ROI"):
    h, w = shape[:2]
    mask = np.zeros((h, w), bool)
    for rect in rectangles or []:
        if not isinstance(rect, (list, tuple)) or len(rect) != 4 or any(type(v) is not int for v in rect):
            raise ValueError(label + " must contain integer X Y W H rectangles")
        x, y, rw, rh = rect
        if min(x, y) < 0 or min(rw, rh) <= 0 or x + rw > w or y + rh > h:
            raise ValueError(label + " must be inside the original photograph")
        mask[y:y + rh, x:x + rw] = True
    return mask
