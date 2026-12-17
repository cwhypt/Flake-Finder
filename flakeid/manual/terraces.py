"""Inspectable terrace proposals in one selected target or the current image."""
from pathlib import Path
import csv
import json

import cv2
import numpy as np

from ..segment import SegmentParams, segment
from .images import write_image
from .regions import rectangles_mask


def analyze(image, detection, settings, roi=None, target_id=None, model=None, image_hash=None):
    settings.validate()
    ih, iw = image.shape[:2]
    roi = [0, 0, iw, ih] if roi is None else list(roi)
    rectangles_mask((ih, iw), [roi], 'Terrace scope')
    x, y, w, h = roi
    sl = np.s_[y:y + h, x:x + w]
    valid = detection['valid'][sl]
    foreground = valid & (detection['candidate_mask'][sl] > 0)
    contrast = np.nan_to_num(detection['contrast'][sl], nan=0.0).astype(np.float32)
    scale = settings.terrace_scale
    size = (max(2, round(w * scale)), max(2, round(h * scale)))
    small = cv2.resize(contrast, size, interpolation=cv2.INTER_AREA)
    chip = cv2.resize(foreground.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST).astype(bool)
    params = SegmentParams(fg_sigma=0, fg_min=0, grad_max=settings.terrace_gradient_max,
                           tol_abs=settings.terrace_colour_tolerance, tol_rel=0,
                           core_erode_px=1, min_core_px=4, min_region_px=max(4, int(settings.terrace_min_area_px * scale ** 2)),
                           max_hole_px=0)
    _, _, labels_small = segment(small, chip, np.zeros_like(small, bool), np.asarray(detection['noise_rgb']),
                                 params, min_parent_px=params.min_region_px)
    yy = np.minimum((np.arange(h) * size[1] / h).astype(int), size[1] - 1)
    xx = np.minimum((np.arange(w) * size[0] / w).astype(int), size[0] - 1)
    proposals = labels_small[yy[:, None], xx[None, :]]
    proposals[~foreground] = 0
    labels = np.zeros((h, w), np.int32)
    overlay = image.copy()
    rows = []
    for original_id in np.unique(proposals):
        if original_id == 0:
            continue
        ys, xs = np.nonzero(proposals == original_id)
        bx, by, bw, bh = int(xs.min()), int(ys.min()), int(np.ptp(xs)) + 1, int(np.ptp(ys)) + 1
        local = np.s_[by:by + bh, bx:bx + bw]
        mask = proposals[local] == original_id
        if settings.terrace_edge_px:
            radius = settings.terrace_edge_px
            mask = cv2.erode(mask.astype(np.uint8), np.ones((2 * radius + 1, 2 * radius + 1), np.uint8),
                             borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(bool)
        if mask.sum() < settings.terrace_min_area_px:
            continue
        median = np.median(contrast[local][mask], axis=0)
        mask &= np.linalg.norm(contrast[local] - median, axis=2) <= settings.terrace_colour_tolerance
        if mask.sum() < settings.terrace_min_area_px:
            continue
        # Refinement may disconnect a proposal: each connected island remains a separate region.
        count, components, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), 8)
        for k in range(1, count):
            area = int(stats[k, cv2.CC_STAT_AREA])
            if area < settings.terrace_min_area_px:
                continue
            region = components == k
            values = contrast[local][region]
            med = np.median(values, axis=0)
            iqr = np.percentile(values, 75, axis=0) - np.percentile(values, 25, axis=0)
            terrace_id = len(rows) + 1
            labels[local][region] = terrace_id
            py, px = np.nonzero(region)
            contours, _ = cv2.findContours(region.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            polygons = [(cv2.approxPolyDP(c, 0.8, True) + [[[x + bx, y + by]]]).reshape(-1, 2).tolist() for c in contours]
            flags = []
            if np.linalg.norm(iqr) > settings.terrace_colour_tolerance:
                flags.append('non_uniform')
            if bx + int(px.min()) <= 1 or by + int(py.min()) <= 1 or bx + int(px.max()) >= w - 2 or by + int(py.max()) >= h - 2:
                flags.append('scope_edge')
            row = dict(terrace_id=terrace_id, target_id=target_id, area_px=area,
                       area_um2=area * settings.pixel_um ** 2 if settings.pixel_um else None,
                       x_px=x + bx + float(px.mean()), y_px=y + by + float(py.mean()),
                       contrast_rgb=med.tolist(), contrast_iqr_rgb=iqr.tolist(),
                       share_of_foreground_pct=100 * area / max(1, int(foreground.sum())),
                       flags=flags, contours_px=polygons)
            if model is not None:
                row['layers'] = (dict(status='non_uniform', verified=False, N_cont=None, candidate_layers=[])
                                 if 'non_uniform' in flags else model.estimate(med, settings.objective, image_hash))
            rows.append(row)
            colour = ((37 * terrace_id + 80) % 220 + 35, (97 * terrace_id) % 220 + 35, (157 * terrace_id) % 220 + 35)
            cv2.drawContours(overlay, [c + [[[x + bx, y + by]]] for c in contours], -1, colour, 2)
            cv2.putText(overlay, 'T%d' % terrace_id, (x + bx + int(px.min()), max(12, y + by + int(py.min()))),
                        cv2.FONT_HERSHEY_SIMPLEX, .45, colour, 1)
    cv2.rectangle(overlay, (x, y), (x + w - 1, y + h - 1), (255, 255, 0), 1)
    foreground_count = int(foreground.sum())
    report = dict(schema_version=1, algorithm='manual-terraces-v1', roi=roi, target_id=target_id,
                  foreground_pixels=foreground_count, assigned_pixels=int((labels > 0).sum()),
                  unassigned_foreground_pixels=int((foreground & (labels == 0)).sum()), terraces=rows,
                  layer_model=model.data if model is not None else None,
                  interpretation='Uniform-colour proposals, not verified terrace or layer ground truth')
    return dict(overlay=overlay, labels=labels, report=report)


def export(result, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError('Choose an empty terrace output folder')
    write_image(output / 'terraces.png', result['overlay'])
    np.savez_compressed(str(output / 'terrace_labels.npz'), labels=result['labels'], roi=result['report']['roi'])
    (output / 'terraces.json').write_text(json.dumps(result['report'], indent=2, allow_nan=False) + '\n', encoding='utf-8')
    columns = ['terrace_id', 'target_id', 'area_px', 'area_um2', 'share_of_foreground_pct', 'contrast_r', 'contrast_g', 'contrast_b', 'layer_status', 'N_cont', 'candidate_layers', 'flags']
    with (output / 'terraces.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for terrace in result['report']['terraces']:
            row = {k: terrace[k] for k in columns if k in terrace}
            row.update(zip(('contrast_r', 'contrast_g', 'contrast_b'), terrace['contrast_rgb']))
            row['flags'] = ';'.join(terrace['flags'])
            prediction = terrace.get('layers', {})
            row.update(layer_status=prediction.get('status', 'not_requested'), N_cont=prediction.get('N_cont'),
                       candidate_layers=';'.join(map(str, prediction.get('candidate_layers', []))))
            writer.writerow(row)


def overlay_report(image, report):
    """Restore saved boundaries without pretending the full label mask was persisted."""
    overlay = image.copy()
    for row in report['terraces']:
        contours = [np.asarray(p, np.int32).reshape(-1, 1, 2) for p in row['contours_px'] if p]
        cv2.drawContours(overlay, contours, -1, (0, 220, 255), 2)
        cv2.putText(overlay, 'T%d' % row['terrace_id'], (round(row['x_px']), round(row['y_px'])),
                    cv2.FONT_HERSHEY_SIMPLEX, .45, (0, 220, 255), 1)
    return overlay
