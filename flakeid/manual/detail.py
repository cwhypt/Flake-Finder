"""50x processed-RGB adapter for the original high-magnification quality analysis."""
import cv2
import numpy as np

from .screening import ScreeningUnavailable, applied, validate_profile


def analyze(photo, settings, sample_info, detection, profile=None, seed_xy=None):
    from .. import hundred, screen100
    settings.validate()
    if settings.objective.lower() != '50x':
        raise ScreeningUnavailable('Detailed analysis is configured for the actual 50x objective')
    if settings.pixel_um is None:
        raise ScreeningUnavailable('Set the measured 50x pixel size (um/px) before detailed analysis')
    material = (sample_info or {}).get('material', '').lower()
    if material != 'graphite':
        raise ScreeningUnavailable('50x detailed analysis currently requires graphite sample information')
    if min(photo.shape[:2]) < 200:
        raise ScreeningUnavailable('50x detail photo must be at least 200 pixels on each side')
    profile = validate_profile(profile or {})
    # Do not invent RAW16 values, gamma or white balance. The legacy geometric quality
    # functions accept float RGB, but their results on processed RGB remain experimental.
    rgb = photo[..., ::-1].astype(np.float32)
    valid = detection['valid']
    if seed_xy is not None:
        point = np.asarray(seed_xy, float)
        h, w = valid.shape
        if point.shape != (2,) or not np.isfinite(point).all() or not (0 <= point[0] < w and 0 <= point[1] < h):
            raise ScreeningUnavailable('Manual seed must be inside the original photograph')
        if not valid[int(point[1]), int(point[0])]:
            raise ScreeningUnavailable('Manual seed is excluded, clipped or outside valid image coverage')
    substrate_mask = detection['substrate_mask'] & valid
    if substrate_mask.sum() < 25:
        raise ScreeningUnavailable('Too few usable substrate pixels; mark bare substrate regions')
    substrate = np.median(rgb[substrate_mask], axis=0)
    # Invalid coverage, clipped pixels and explicit exclusions do not become flakes.
    # The target camera has substantial shading. Reuse the manual substrate
    # surface (or its explicit bare-substrate ROIs) before legacy seed search;
    # otherwise a bright patch of substrate can be selected as the terrace.
    prepared = np.where(valid[..., None], (np.nan_to_num(detection['contrast'])+1)*substrate, substrate).astype(np.float32)
    feat, reg, extra = screen100.features(prepared, material, (sample_info or {}).get('oxide_nm', 285),
                                         0.0, substrate=substrate,
                                         pixel_um=settings.pixel_um, model_features=False, seed_xy=seed_xy)
    # Preserve the legacy clean mask but keep invalid/excluded pixels and their
    # physical safety margin out of the measured connected area.
    previous = reg.get('score100') or {}
    clean_mask = np.zeros(valid.shape, np.uint8)
    for poly in previous.get('poly', []):
        cv2.fillPoly(clean_mask, [np.round(np.array(poly).reshape(-1, 2)).astype(np.int32)], 1)
    gap = max(1, int(round(screen100.CLEAN_GAP_UM / settings.pixel_um)))
    bad = cv2.dilate((~valid).astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*gap+1,)*2))
    clean_mask &= 1-bad
    n, labels, stats, _ = cv2.connectedComponentsWithStats(clean_mask, connectivity=4)
    if n > 1:
        best = (labels == 1+int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))).astype(np.uint8)
        from ..outline import polygons
        reg['score100'] = dict(clean_um2=min(float(previous.get('clean_um2', 0)), round(float(best.sum())*settings.pixel_um**2, 1)),
                               clean_d_um=min(float(previous.get('clean_d_um', 0)), round(2*float(cv2.distanceTransform(np.pad(best, 1), cv2.DIST_L2, 5).max())*settings.pixel_um, 1)),
                               poly=polygons(best, 0, 0, 1.0))
    else:
        reg['score100'] = dict(clean_um2=0.0, clean_d_um=0.0, poly=[])
    clean = float((reg.get('score100') or {}).get('clean_um2', 0))
    verdict = dict(layers=None, score=None, tier='review', path_distance=None)
    warnings = ['Processed 8-bit RGB; quality thresholds are experimental for this 50x camera.',
                'RAW16 thickness sensitivity and the original learned quality classifier are disabled.']
    found = bool(reg.get('seed', {}).get('found')) and bool(reg.get('terrace'))
    # The original camera's global hue test is not a calibration for this one.
    # Require the selected terrace to have measurable local substrate contrast.
    terrace_mask = np.zeros(valid.shape, np.uint8)
    for poly in reg.get('terrace', []):
        cv2.fillPoly(terrace_mask, [np.round(np.array(poly).reshape(-1, 2)).astype(np.int32)], 1)
    selected = (terrace_mask > 0) & valid
    contrast_norm = float(np.linalg.norm(np.median(detection['contrast'][selected], axis=0))) if selected.any() else 0.0
    if not found or contrast_norm < detection['threshold']:
        found = False
        clean = 0.0
        reg['score100'] = dict(clean_um2=0.0, clean_d_um=0.0, poly=[])
        warnings.append('Selected region has insufficient substrate contrast; no clean-area or layer verdict accepted.')
    if found and '50x' in (profile.get('path') or {}):
        # Only an explicitly supplied 50x path is eligible; never use PATH['100x'].
        with applied(profile) as RH:
            c = np.array([feat.get('con_r', 0), feat.get('con_g', 0), feat.get('con_b', 0)])
            dist, n = RH._project(c, RH.PATH['50x'], RH.PATH_LAYERS['50x'])
            tolerance = (profile.get('tol') or {}).get('50x', 0.06)
            from .colourcal import within_support
            supported = not profile.get('support_guard') or bool(within_support(c, RH.PATH['50x']))
            n = float(n) if float(dist) <= tolerance and supported else None
            verdict.update(layers=n, path_distance=float(dist), score=RH.score100(clean, n),
                           tier=RH.tier100(clean, n))
        warnings.append('50x colour-path verdict is experimental and requires independent validation.')
    else:
        warnings.append('No local 50x colour path or no terrace found: layer verdict withheld; review manually.')
    feat.pop('t_nm', None)
    feat['clean_um2'] = clean
    feat['clean_d_um'] = float(reg['score100']['clean_d_um'])
    report = dict(schema_version=1, status='complete', objective='50x',
                  engine='hundred.analyse + screen100.features/clean_score',
                  input_encoding='processed_rgb8', pixel_um=settings.pixel_um,
                  selection=dict(method='manual_seed' if seed_xy is not None else 'automatic',
                                 seed_xy=None if seed_xy is None else list(seed_xy)),
                  background_method=detection['background_method'], selected_contrast_norm=contrast_norm,
                  model_features=False, verified=False, found=found,
                  features={k: float(v) if np.isfinite(v) else None for k, v in feat.items()}, regions=reg,
                  clean_um2=clean, verdict=verdict, warnings=warnings)
    overlay = hundred.overlay(photo[..., ::-1].copy(), reg)
    return dict(report=report, overlay=overlay,
                enhanced=cv2.cvtColor(extra['c8'], cv2.COLOR_RGB2BGR))
