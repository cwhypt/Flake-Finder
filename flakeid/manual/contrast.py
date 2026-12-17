"""Exploratory contrast candidates, with no material or thickness-model assumptions."""
from dataclasses import asdict
from pathlib import Path
import csv
import json

import cv2
import numpy as np

from .images import read_image, write_image
from .background import estimate_background, neighbour_noise
from .regions import rectangles_mask


def detect(image, settings, mask=None, substrate_roi=None, *, substrate_rois=None, exclude_rois=None):
    """BGR input, RGB signed contrast output. Threshold is the RGB vector norm."""
    settings.validate()
    rgb = image[..., ::-1].astype(np.float32)
    h, w = image.shape[:2]
    valid = np.ones((h, w), bool) if mask is None else np.asarray(mask, bool).copy()
    if valid.shape != (h, w):
        raise ValueError("Coverage mask must have the same dimensions as the photograph")
    if substrate_roi is not None and substrate_rois is not None:
        raise ValueError("Use substrate_roi or substrate_rois, not both")
    rois = substrate_rois if substrate_rois is not None else ([substrate_roi] if substrate_roi is not None else [])
    valid &= ~rectangles_mask((h, w), exclude_rois, "Exclusion ROI")
    valid &= (rgb.min(axis=2) > 3) & (rgb.max(axis=2) < 250)
    if settings.border_px:
        r = settings.border_px
        valid = cv2.erode(valid.astype(np.uint8), np.ones((2 * r + 1, 2 * r + 1), np.uint8),
                          borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
    if valid.sum() < 25:
        raise ValueError("Too few usable pixels (dark, clipped, masked or border-excluded)")
    background, substrate, method, warnings = estimate_background(rgb, valid, settings.background_sigma_px, rois)
    contrast = rgb / np.maximum(background, 1.0) - 1
    noise_rgb = neighbour_noise(rgb, background, substrate)
    warnings.append('Neighbour-difference noise on processed 8-bit photos is approximate and has a quantization floor')
    threshold = max(settings.min_contrast, settings.noise_sigma * float(np.linalg.norm(noise_rgb)))
    weights = cv2.GaussianBlur(valid.astype(np.float32), (0, 0), settings.smooth_sigma_px)
    smooth = cv2.GaussianBlur(contrast * valid[..., None], (0, 0), settings.smooth_sigma_px)
    smooth /= np.maximum(weights[..., None], 1e-6)
    magnitude = np.linalg.norm(smooth, axis=2)
    selected = valid & (magnitude >= threshold)
    n, labels, stats, centroids = cv2.connectedComponentsWithStats(selected.astype(np.uint8), 8)
    overlay = image.copy()
    candidates = []
    candidate_mask = np.zeros((h, w), np.uint8)
    for label in range(1, n):
        x, y, bw, bh, area = map(int, stats[label])
        if area < settings.min_area_px:
            continue
        sl = np.s_[y:y + bh, x:x + bw]
        region = labels[sl] == label
        med = np.median(contrast[sl][region], axis=0)
        row = dict(candidate_id=len(candidates) + 1, x_px=float(centroids[label, 0]), y_px=float(centroids[label, 1]),
                   area_px=area, area_um2=area * settings.pixel_um ** 2 if settings.pixel_um else None,
                   bbox_x=x, bbox_y=y, bbox_w=bw, bbox_h=bh,
                   contrast_r=float(med[0]), contrast_g=float(med[1]), contrast_b=float(med[2]),
                   contrast_norm=float(np.linalg.norm(med)))
        candidates.append(row)
        candidate_mask[sl][region] = 255
        contours, _ = cv2.findContours(region.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(overlay, [c + np.array([[[x, y]]]) for c in contours], -1, (0, 220, 255), 1)
        cv2.rectangle(overlay, (x, y), (x + bw - 1, y + bh - 1), (0, 220, 255), 1)
        cv2.putText(overlay, str(row['candidate_id']), (x, max(12, y)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 220, 255), 1)
    heat = cv2.applyColorMap(np.uint8(np.clip(magnitude / max(threshold * 3, 1e-6), 0, 1) * 255), cv2.COLORMAP_TURBO)
    heat[~valid] = 0
    contrast[~valid] = np.nan
    return dict(overlay=overlay, heatmap=heat, contrast=contrast, valid=valid, candidates=candidates,
                candidate_mask=candidate_mask, substrate_mask=substrate, background_method=method, warnings=warnings,
                threshold=threshold, noise_floor=settings.noise_sigma * float(np.linalg.norm(noise_rgb)), noise_rgb=noise_rgb.tolist())


def measure_regions(result, rectangles):
    measurements = []
    for rect in rectangles or []:
        selected = rectangles_mask(result['valid'].shape, [rect], 'Measurement ROI') & result['valid']
        values = result['contrast'][selected]
        measurements.append(dict(roi=rect, valid_pixels=int(selected.sum()),
                                 contrast_rgb=np.median(values, axis=0).tolist() if len(values) else None,
                                 contrast_iqr_rgb=(np.percentile(values, 75, axis=0) - np.percentile(values, 25, axis=0)).tolist() if len(values) else None,
                                 interpretation='Manual sample region; no layer or terrace-purity inference'))
    return measurements


def export(image_path, settings, output, mask_path=None, substrate_roi=None, *, substrate_rois=None, exclude_rois=None, measurement_rois=None):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("Choose an empty output folder to preserve existing results")
    image = read_image(image_path)
    mask = None
    if mask_path:
        mask = cv2.imdecode(np.fromfile(str(mask_path), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if mask is None:
            raise ValueError("Cannot read coverage mask")
    result = detect(image, settings, mask, substrate_roi, substrate_rois=substrate_rois, exclude_rois=exclude_rois)
    write_image(output / "candidates.png", result['overlay'])
    write_image(output / "contrast.png", result['heatmap'])
    write_image(output / "candidate_mask.png", result['candidate_mask'])
    np.savez_compressed(str(output / "contrast_rgb.npz"), contrast=result['contrast'], valid=result['valid'])
    columns = ["candidate_id", "x_px", "y_px", "area_px", "area_um2", "bbox_x", "bbox_y", "bbox_w", "bbox_h",
               "contrast_r", "contrast_g", "contrast_b", "contrast_norm"]
    with (output / "candidates.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(result['candidates'])
    report = dict(schema_version=2, algorithm="manual-contrast-v2", image=str(Path(image_path).resolve()),
                  mask=str(Path(mask_path).resolve()) if mask_path else None,
                  settings=asdict(settings), substrate_roi=substrate_roi,
                  substrate_rois=substrate_rois, exclude_rois=exclude_rois, background_method=result['background_method'],
                  noise_floor=result['noise_floor'], warnings=result['warnings'],
                  measurements=measure_regions(result, measurement_rois),
                  effective_threshold=result['threshold'], noise_rgb=result['noise_rgb'],
                  candidate_count=len(result['candidates']),
                  interpretation="Uncalibrated contrast candidates, not confirmed flakes or thickness measurements")
    (output / "analysis.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return report
