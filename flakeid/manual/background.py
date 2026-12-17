"""Fast substrate surfaces and noise independent of foreground thresholds."""
import cv2
import numpy as np

from .regions import rectangles_mask


def _blur_background(rgb, selected, sigma):
    h, w = selected.shape
    scale = min(1.0, 384.0 / max(h, w), 12.0 / sigma)
    size = (max(2, round(w * scale)), max(2, round(h * scale)))
    weight = cv2.resize(selected.astype(np.float32), size, interpolation=cv2.INTER_AREA)
    signal = cv2.resize(rgb * selected[..., None], size, interpolation=cv2.INTER_AREA)
    sx, sy = max(0.5, sigma * size[0] / w), max(0.5, sigma * size[1] / h)
    weight = cv2.GaussianBlur(weight, (0, 0), sx, sigmaY=sy)
    signal = cv2.GaussianBlur(signal, (0, 0), sx, sigmaY=sy)
    background = signal / np.maximum(weight[..., None], 1e-6)
    # An unsupported neighbourhood uses a global substrate level, never a zero baseline.
    background[weight < 1e-5] = np.median(rgb[selected], axis=0)
    return cv2.resize(background, (w, h), interpolation=cv2.INTER_LINEAR)


def estimate_background(rgb, valid, sigma, rois):
    warnings = []
    if rois:
        samples, positions = [], []
        substrate = rectangles_mask(valid.shape, rois, "Substrate ROI") & valid
        for rect in rois:
            x, y, w, h = rect
            mask = valid[y:y + h, x:x + w]
            if mask.sum() < 25:
                raise ValueError("Each substrate ROI needs at least 25 usable pixels")
            samples.append(np.median(rgb[y:y + h, x:x + w][mask], axis=0))
            yy, xx = np.nonzero(mask)
            positions.append([1, (x + float(xx.mean())) / rgb.shape[1], (y + float(yy.mean())) / rgb.shape[0]])
        matrix = np.array(positions)
        if len(rois) >= 3 and np.linalg.matrix_rank(matrix) == 3:
            coefficients = np.linalg.lstsq(matrix, samples, rcond=None)[0].astype(np.float32)
            yy, xx = np.ogrid[:rgb.shape[0], :rgb.shape[1]]
            background = (coefficients[0] + xx[..., None] / rgb.shape[1] * coefficients[1]
                          + yy[..., None] / rgb.shape[0] * coefficients[2]).astype(np.float32)
            if not np.isfinite(background).all() or background[valid].min() < 1 or background[valid].max() > 255:
                raise ValueError("Substrate plane extrapolates outside the RGB range; choose better-spread bare regions")
            method = "manual_plane"
        else:
            background = np.broadcast_to(np.median(rgb[substrate], axis=0), rgb.shape).copy()
            method = "manual_constant"
            if len(rois) > 1:
                warnings.append("Need three non-collinear substrate regions for a plane; using a constant baseline")
        return background, substrate, method, warnings
    substrate = valid.copy()
    for _ in range(4):
        background = _blur_background(rgb, substrate, sigma)
        magnitude = np.linalg.norm(rgb / np.maximum(background, 1) - 1, axis=2)
        # Fixed robust trimming: changing a detection threshold never changes this model.
        values = magnitude[valid]
        middle = float(np.median(values))
        mad = float(1.4826 * np.median(np.abs(values - middle)))
        cutoff = max(0.045, min(float(np.percentile(values, 65)), middle + 2 * mad))
        substrate = valid & (magnitude <= cutoff)
        if substrate.sum() < 25:
            raise ValueError("Cannot estimate substrate; select bare-substrate regions")
    warnings.append("Automatic background assumes bare substrate dominates; verify with manual regions")
    return background, substrate, "automatic_smooth", warnings


def neighbour_noise(rgb, background, substrate):
    """MAD of adjacent differences / sqrt(2); slow illumination and terrace offsets are not noise."""
    level = np.maximum(np.median(background[substrate], axis=0), 1)
    diffs = []
    for axis in (0, 1):
        if axis == 0:
            pair = substrate[1:] & substrate[:-1]
            delta = rgb[1:] - rgb[:-1]
        else:
            pair = substrate[:, 1:] & substrate[:, :-1]
            delta = rgb[:, 1:] - rgb[:, :-1]
        diffs.append(delta[pair][::max(1, int(pair.sum()) // 200000)])
    values = np.concatenate(diffs)
    if len(values) < 20:
        raise ValueError("Substrate regions need more adjacent usable pixels for noise estimation")
    centre = np.median(values, axis=0)
    noise = 1.4826 / np.sqrt(2) * np.median(np.abs(values - centre), axis=0)
    # JPEG blocks / 8-bit plateaus can give a zero MAD, which does not imply a noiseless sensor.
    return (np.maximum(noise, 1 / np.sqrt(12)) / level).astype(np.float32)
