"""Measured objective pixel calibration, scoped to image resolution."""
import math
from copy import deepcopy
from dataclasses import asdict


# Measured from the shared marker layer, not inferred from objective ratios.
A5_PIXEL_UM = {'10x': 0.607, '20x': 0.305, '50x': 0.1214}
A5_CALIBRATION_SOURCE = dict(
    method='gds_marker_array', camera_setup='Moticam A5 / current microscope adapter',
    measured_on='2026-12-22', gds_file='Allen_alignment_marker——2.GDS',
    layer=12, datatype=0, pitch_um=40.0, resolution=[2560, 1920],
    basis='GDS design pitch; fabricated pitch assumed equal to design',
    photos='Documents/test/disk_captures',
    representative_photos={
        '10x': '10x_746796b83a594c8bb30925a31696510f.png',
        '20x': '10x_5c63b428ef484299b5f6b8642ef646e2.png',
        '50x': '10x_667aeec6ca53490592381e1a61df72d4.png'},
    objective_labels='Operator-provided magnifications, verified by image-scale ratios; source filenames all say 10x')


def install_a5_calibrations(project):
    """Seed real live projects without replacing measurements or editing old photos."""
    if project.data.get('simulation') or project.data.get('offline_replay'):
        return
    calibrations = project.data.setdefault('objective_calibrations', {})
    for objective, pixel_um in A5_PIXEL_UM.items():
        calibrations.setdefault(objective, dict(pixel_um=pixel_um, width=2560, height=1920,
                                                source=deepcopy(A5_CALIBRATION_SOURCE)))


def calibrated_capture_context(project, context, width, height):
    """Freeze the effective scale and its provenance with the original capture intent."""
    from .config import Settings
    frozen = deepcopy(context)
    settings = calibrated_settings(project, Settings(**context['settings']), width, height)
    frozen['settings'] = asdict(settings)
    cal = project.data.get('objective_calibrations', {}).get(settings.objective)
    if cal:
        frozen['pixel_calibration'] = dict(deepcopy(cal), applied=settings.pixel_um is not None)
    return frozen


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
