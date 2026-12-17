"""Measured objective pixel calibration, scoped to image resolution."""
import math
from dataclasses import asdict


def line_scale(points, length_um):
    if len(points) != 2:
        raise ValueError('Choose two endpoints on the image')
    values = [float(v) for p in points for v in p] + [float(length_um)]
    if len(values) != 5 or not all(math.isfinite(v) for v in values) or values[-1] <= 0:
        raise ValueError('Coordinates and known length must be finite; length must be positive')
    distance = math.hypot(values[2] - values[0], values[3] - values[1])
    if distance < 5:
        raise ValueError('Calibration line must be at least 5 original-image pixels long')
    return values[-1] / distance


def save_calibration(project, settings, pixel_um, width, height, source):
    from .config import Settings
    data = asdict(settings)
    data['pixel_um'] = float(pixel_um)
    Settings(**data).validate()
    if min(width, height) < 1:
        raise ValueError('Open a photo at this objective before calibrating')
    record = dict(pixel_um=float(pixel_um), width=int(width), height=int(height), source=source)
    old = project.data.get('objective_calibrations', {}).get(settings.objective)
    if old != record:
        for image in project.data['images']:
            if image['settings']['objective'] == settings.objective:
                for key in ('detail_analysis', 'detail_warning', 'detail_review', 'colour_diagnostics', 'original_analysis', 'screening_summary', 'screening_warning',
                            'detection_proposals', 'blob_proposals', 'analysis_summary'):
                    image.pop(key, None)
    project.data.setdefault('objective_calibrations', {})[settings.objective] = record
    project.data.setdefault('capture_profiles', {})[settings.objective] = data
    return record


def calibrated_settings(project, settings, width, height):
    from .config import Settings
    data = asdict(settings)
    cal = project.data.get('objective_calibrations', {}).get(settings.objective)
    if cal:
        # A resized or binned photo cannot silently inherit a different pixel scale.
        data['pixel_um'] = cal['pixel_um'] if (cal['width'], cal['height']) == (width, height) else None
    return Settings(**data).validate()
