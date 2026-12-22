"""Empirical camera colour paths with image-separated fitting and validation."""
from copy import deepcopy
from dataclasses import asdict
import json
import math
import time
import uuid

import cv2
import numpy as np

from .config import Settings
from .images import read_image
from .regions import rectangles_mask
from .review import invalidate


def state(project):
    return project.data.setdefault('colour_calibration', dict(schema_version=1, samples=[], versions=[], active={}))


def scope(project, record):
    from .screening import sample_info_for
    settings = Settings(**record['settings']).validate()
    info = sample_info_for(project, record.get('sample_group', record.get('source_group', '')))
    if settings.objective not in ('10x', '50x') or info.get('material') != 'graphite' or not info.get('oxide_nm'):
        raise ValueError('Choose a 10x/50x graphite photo and apply sample/oxide information first')
    if settings.pixel_um is None:
        raise ValueError('Save the measured pixel size for this photo before collecting calibration samples')
    result=dict(objective=settings.objective, width=record['width'], height=record['height'],
                material=info['material'], oxide_nm=float(info['oxide_nm']), pixel_um=settings.pixel_um,
                camera_setup=project.data.get('camera_setup', 'local-microscope'),
                recipe='pipeline-halfscale-v1' if settings.objective == '10x' else 'detail-mode3-v1',
                background_sigma_px=settings.background_sigma_px if settings.objective == '50x' else None)
    if project.data.get('simulation'):
        result['simulation']=True
    return result


def extract(project, image_id, roi):
    """Extract using the same colour processing as each objective's analysis engine."""
    from .contrast import detect
    from .screening import prepare_input
    record = project.image(image_id)
    recipe_scope = scope(project, record)
    settings = Settings(**record['settings'])
    photo = read_image(project.asset(record['file']))
    mask = None
    if record.get('mask_file'):
        mask = cv2.imdecode(np.fromfile(str(project.asset(record['mask_file'])), np.uint8), cv2.IMREAD_GRAYSCALE)
        if mask is None:
            raise ValueError('Cannot read image coverage mask')
    selected = rectangles_mask(photo.shape[:2], [roi], 'Calibration terrace ROI')
    detection = detect(photo, settings, mask, substrate_rois=record.get('substrate_rois', []), exclude_rois=record.get('exclude_rois', []))
    if np.any(selected & ~detection['valid']):
        raise ValueError('Calibration terrace contains clipped, excluded or invalid pixels; choose its clean interior')
    if selected.sum() < 25:
        raise ValueError('Calibration terrace needs at least 25 valid original pixels')
    rgb = photo[..., ::-1].astype(np.float32)
    submask = detection['substrate_mask'] & detection['valid']
    substrate = np.median(rgb[submask], axis=0)
    raw_substrate = substrate.copy()
    raw_terrace = np.median(rgb[selected], axis=0)
    if settings.objective == '10x':
        from ..background import compute_contrast
        cm = compute_contrast(prepare_input(photo, detection)[..., ::-1], settings.pixel_um, work_scale=.5, max_value=255)
        small = cv2.resize(selected.astype(np.float32), (cm.contrast.shape[1], cm.contrast.shape[0]), interpolation=cv2.INTER_AREA) > .99
        valid = small & cm.chip_mask & ~cm.saturated.any(axis=2) & np.isfinite(cm.contrast).all(axis=2)
        if valid.sum() < 25 or valid.sum() < .9*small.sum():
            raise ValueError('Too few valid original-pipeline pixels in this ROI; move away from chip/frame edges')
        vector = np.median(cm.contrast[valid], axis=0)
        spread = np.percentile(cm.contrast[valid], 75, axis=0)-np.percentile(cm.contrast[valid], 25, axis=0)
        substrate = cm.substrate_rgb
    else:
        from ..hundred import _mode_rgb
        prepared = (np.nan_to_num(detection['contrast'])+1)*substrate
        colour = _mode_rgb(prepared[selected].reshape(-1, 1, 3), step=3)[0]
        vector = colour/np.maximum(substrate, 1)-1
        values = detection['contrast'][selected]
        spread = np.percentile(values, 75, axis=0)-np.percentile(values, 25, axis=0)
    if not np.isfinite(vector).all() or not np.isfinite(substrate).all() or substrate.min() <= 0:
        raise ValueError('Non-finite colour measurement; choose better substrate and terrace regions')
    return dict(scope=recipe_scope, contrast=np.asarray(vector, float).tolist(),
                substrate_rgb=np.asarray(substrate, float).tolist(), terrace_rgb=raw_terrace.tolist(),
                manual_substrate_rgb=raw_substrate.tolist(),
                contrast_iqr=np.asarray(spread, float).tolist(), pixel_count=int(selected.sum()),
                background_method=detection['background_method'], settings=asdict(settings),
                substrate_rois=deepcopy(record.get('substrate_rois', [])), exclude_rois=deepcopy(record.get('exclude_rois', [])))


def add_sample(project, image_id, roi, layers, role, trusted, source):
    if project.data.get('simulation') and trusted:
        raise ValueError('Synthetic demo cannot provide an independent physical layer reference')
    if role not in ('fit', 'validation') or type(trusted) is not bool:
        raise ValueError('Choose fit/validation and explicitly identify reference provenance')
    if isinstance(layers, bool) or not isinstance(layers, (int, float)) or not math.isfinite(layers) or layers <= 0:
        raise ValueError('Layer reference must be a finite positive number')
    if not isinstance(source, str) or not source.strip():
        raise ValueError('Record where the layer reference came from')
    record, data = project.image(image_id), state(project)
    # Different crops, copies and targets of the same source image cannot straddle
    # fitting and validation. Validation is held out at image-content level.
    if any(s['image_sha256'] == record['sha256'] and s['role'] != role for s in data['samples']):
        raise ValueError('This source image is already used in the other split; use an independent photo for validation')
    if any(s['image_sha256'] == record['sha256'] and s['roi'] == list(roi) for s in data['samples']):
        raise ValueError('This image ROI is already recorded; remove the old sample before replacing it')
    measured = extract(project, image_id, roi)
    sample = dict(id=uuid.uuid4().hex, image_id=image_id, image_sha256=record['sha256'], image_name=record['name'],
                  roi=list(roi), layers=float(layers), role=role, trusted=trusted, source=source.strip(), created_at=time.time(), **measured)
    data['samples'].append(sample)
    return sample


def within_support(c, path):
    """Colours not beyond either end of the path (kept here for the callers; the logic is flakeid.rhombo's)."""
    from ..rhombo import within_support as _within_support
    return _within_support(c, path)


def evaluate(vector, profile, objective):
    from ..rhombo import _project
    path = np.asarray(profile['path'][objective], np.float32)
    layers = np.asarray(profile['path_layers'][objective], np.float32)
    distance, predicted = _project(np.asarray(vector, np.float32), path, layers)
    supported = bool(within_support(vector, path))
    on_path = float(distance) <= profile['tol'][objective]
    status = 'outside_support' if not supported else ('on_path' if on_path else 'off_path')
    return dict(status=status, path_distance=float(distance), layers=float(predicted) if status == 'on_path' else None)


def drift(samples, reference, tolerance=.05):
    ref = np.asarray(reference['substrate_rgb'], float)
    rows = []
    for sample in samples:
        rgb = np.asarray(sample['substrate_rgb'], float)
        ratios, ref_ratios = rgb[[0, 2]]/rgb[1], ref[[0, 2]]/ref[1]
        change = ratios/ref_ratios-1
        intensity = float(rgb.mean()/ref.mean()-1)
        rows.append(dict(sample_id=sample['id'], image_name=sample['image_name'],
                         rg=float(ratios[0]), bg=float(ratios[1]), relative_change=change.tolist(),
                         intensity_change=intensity, warning=bool(np.max(np.abs(change)) > tolerance),
                         exposure_warning=bool(abs(intensity) > .15)))
    return rows


def build_version(project, recipe_scope, name, tolerance=.06, include_unverified=False):
    from .screening import validate_profile
    if not name.strip() or not isinstance(tolerance, (int, float)) or isinstance(tolerance, bool) or not 0 < tolerance < 1:
        raise ValueError('Name the profile and set a colour tolerance between 0 and 1')
    samples = [s for s in state(project)['samples'] if s['scope'] == recipe_scope]
    fit = [s for s in samples if s['role'] == 'fit' and (s['trusted'] or include_unverified)]
    levels = sorted({s['layers'] for s in fit})
    if len(levels) < 2:
        raise ValueError('Need at least two distinct positive layer anchors in this scope; unverified references are excluded by default')
    path = [[0., 0., 0.]] + [np.median([s['contrast'] for s in fit if s['layers'] == n], axis=0).tolist() for n in levels]
    objective = recipe_scope['objective']
    profile = validate_profile(dict(name=name.strip(), oxide_shift_nm=0,
                                    path={objective: path}, path_layers={objective: [0.]+levels},
                                    tol={objective: float(tolerance)}, support_guard=True))
    validation = [s for s in samples if s['role'] == 'validation']
    if {s['image_sha256'] for s in fit} & {s['image_sha256'] for s in validation}:
        raise ValueError('Fit/validation image leakage detected')
    evaluations = []
    for s in validation:
        row = dict(sample_id=s['id'], trusted=s['trusted'], reference_layers=s['layers'], **evaluate(s['contrast'], profile, objective))
        row['absolute_error_layers'] = None if row['layers'] is None else abs(row['layers']-s['layers'])
        evaluations.append(row)
    independent = [r for r in evaluations if r['trusted']]
    usable = [r['absolute_error_layers'] for r in independent if r['absolute_error_layers'] is not None]
    unverified = any(not s['trusted'] for s in fit)
    version = dict(id=uuid.uuid4().hex, name=name.strip(), created_at=time.time(), scope=deepcopy(recipe_scope),
                   profile=profile, anchor_layers=[levels[0], levels[-1]], verified=False, fit_ids=[s['id'] for s in fit], validation_ids=[s['id'] for s in validation],
                   source_samples=deepcopy(fit+validation), source_only=unverified,
                   allowed_image_sha256=sorted({s['image_sha256'] for s in fit+validation}) if unverified else [],
                   validation=evaluations, metrics=dict(independent_count=len(independent), on_path_count=len(usable),
                   independent_image_count=len({s['image_sha256'] for s in validation if s['trusted']}),
                   mean_absolute_error_layers=float(np.mean(usable)) if usable else None),
                   drift=drift(samples, fit[0]),
                   warnings=['Experimental empirical path; no independent accuracy claim.',
                             'Unverified fit anchors restrict use to source images.' if unverified else 'Independent validation coverage must be inspected before relying on this path.'])
    from . import captureconditions
    shas = {s['image_sha256'] for s in fit + validation}
    version['conditions'] = captureconditions.consensus(
        [captureconditions.conditions(r) for r in project.data['images'] if r['sha256'] in shas])
    if version['conditions'] and version['conditions']['mixed']:
        version['warnings'].append('The source photographs were taken with different camera settings (exposure / gain / white balance / resolution).')
    if any(max(s['contrast_iqr']) > .04 for s in fit):
        version['warnings'].append('Some fit ROIs have RGB contrast IQR > 0.04; inspect for mixed terraces or illumination gradients.')
    if any(row['warning'] or row['exposure_warning'] for row in version['drift']):
        version['warnings'].append('Substrate colour/intensity varies across source images; check acquisition settings before relying on the fitted path.')
    state(project)['versions'].append(version)
    return version


def set_active(project, objective, version_id):
    data = state(project)
    previous = data['active'].get(objective)
    if version_id is not None:
        version = next((v for v in data['versions'] if v['id'] == version_id), None)
        if version is None or version['scope']['objective'] != objective:
            raise ValueError('Choose a profile version for this objective')
        data['active'][objective] = version_id
    else:
        data['active'].pop(objective, None)
    data.setdefault('activation_history', []).append(dict(objective=objective, previous=previous,
                                                        selected=version_id, at=time.time()))
    for record in project.data['images']:
        if record['settings']['objective'] == objective:
            invalidate(record)


def resolve(project, record, base):
    data = project.data.get('colour_calibration', {})
    active = data.get('active', {}).get(record['settings']['objective'])
    if not active:
        return base
    version = next((v for v in data.get('versions', []) if v['id'] == active), None)
    if version is None or version['scope'] != scope(project, record):
        raise ValueError('Active camera colour profile does not match material, objective, resolution, pixel scale or camera setup')
    if version['source_only'] and record['sha256'] not in version['allowed_image_sha256']:
        raise ValueError('Experimental profile uses unverified references and is restricted to its source images')
    result = deepcopy(base)
    for key in ('path', 'path_layers', 'tol'):
        result.setdefault(key, {}).update(deepcopy(version['profile'][key]))
    # (the layer window of the screening is the original's 3-25, never the span of the labelled anchors)
    for key in ('name', 'oxide_shift_nm', 'support_guard'):
        result[key] = deepcopy(version['profile'][key])
    return result


def export_version(version, path):
    """Export a self-contained scoped bundle; never silently replace a profile file."""
    from pathlib import Path
    with Path(path).open('x', encoding='utf8') as stream:
        json.dump(dict(schema_version=1, kind='manual_colour_calibration', version=version), stream, ensure_ascii=False, indent=2, allow_nan=False)


def diagnose_record(project, record, photo, detection):
    data = project.data.get('colour_calibration', {})
    key = data.get('active', {}).get(record['settings']['objective'])
    version = next((v for v in data.get('versions', []) if v['id'] == key), None)
    if not version:
        return None
    reference = next(s for s in version['source_samples'] if s['id'] in version['fit_ids'])
    if record['settings']['objective'] == '10x':
        rgb = record.get('screening_summary', {}).get('substrate_rgb')
    else:
        valid = detection['substrate_mask'] & detection['valid']
        rgb = np.median(photo[..., ::-1][valid], axis=0).astype(float).tolist() if valid.any() else None
    if rgb is None or not np.isfinite(rgb).all() or min(rgb) <= 0:
        return None
    observed = dict(id=record['id'], image_name=record['name'], substrate_rgb=rgb)
    row = drift([observed], reference)[0]
    return dict(version_id=key, name=version['name'], experimental=True, source_only=version['source_only'],
                reference_image_sha256=reference['image_sha256'], substrate=row, warnings=deepcopy(version['warnings']))


def import_version(project, path):
    from pathlib import Path
    from .screening import validate_profile
    bundle = json.loads(Path(path).read_text(encoding='utf8'))
    if bundle.get('schema_version') != 1 or bundle.get('kind') != 'manual_colour_calibration':
        raise ValueError('Choose an exported manual colour calibration bundle')
    version = deepcopy(bundle.get('version'))
    if not isinstance(version, dict):
        raise ValueError('Bundle has no profile version')
    if not isinstance(version.get('profile'), dict):
        raise ValueError('Bundle has no profile parameters')
    validate_profile(version['profile'])
    required = {'objective', 'width', 'height', 'material', 'oxide_nm', 'pixel_um', 'camera_setup', 'recipe', 'background_sigma_px'}
    if not isinstance(version.get('scope'), dict) or set(version['scope']) not in (required,required|{'simulation'}):
        raise ValueError('Bundle needs the complete calibration scope')
    s = version['scope']
    if 'simulation' in s and s['simulation'] is not True:
        raise ValueError('Invalid simulation scope flag')
    if s['objective'] not in ('10x', '50x') or s['material'] != 'graphite' or not str(s['camera_setup']).strip():
        raise ValueError('Unsupported calibration scope')
    Settings(objective=s['objective'], pixel_um=s['pixel_um']).validate()
    if s['pixel_um'] is None or isinstance(s['oxide_nm'], bool) or not isinstance(s['oxide_nm'], (int, float)) or not math.isfinite(s['oxide_nm']) or not 0 < s['oxide_nm'] < 5000:
        raise ValueError('Invalid oxide or pixel calibration in bundle')
    if s['recipe'] != ('pipeline-halfscale-v1' if s['objective'] == '10x' else 'detail-mode3-v1'):
        raise ValueError('Unsupported colour processing recipe')
    if any(type(s[k]) is not int or s[k] <= 0 for k in ('width', 'height')):
        raise ValueError('Invalid calibration resolution')
    objective = s['objective']
    if set(version['profile'].get('path', {})) != {objective} or version['profile'].get('oxide_shift_nm') != 0 or not version['profile'].get('support_guard'):
        raise ValueError('Bundle must have one scoped path, fixed zero oxide shift and a support guard')
    samples = version.get('source_samples', [])
    fit_ids, val_ids = set(version.get('fit_ids', [])), set(version.get('validation_ids', []))
    if fit_ids & val_ids or not fit_ids or not isinstance(samples, list):
        raise ValueError('Invalid sample provenance')
    fit, validation = [r for r in samples if r.get('id') in fit_ids], [r for r in samples if r.get('id') in val_ids]
    if len(fit) != len(fit_ids) or len(validation) != len(val_ids) or any(r.get('scope') != s or type(r.get('trusted')) is not bool for r in samples):
        raise ValueError('Missing or mismatched sample provenance')
    if any(r.get('role') != 'fit' for r in fit) or any(r.get('role') != 'validation' for r in validation):
        raise ValueError('Sample roles do not match version splits')
    if any(not isinstance(r.get('image_sha256'), str) or len(r['image_sha256']) != 64 or any(c not in '0123456789abcdef' for c in r['image_sha256'])
           or np.asarray(r.get('contrast', [])).shape != (3,) or not np.isfinite(r['contrast']).all()
           or not isinstance(r.get('layers'), (int, float)) or isinstance(r['layers'], bool) or not math.isfinite(r['layers']) or r['layers'] <= 0 for r in samples):
        raise ValueError('Invalid image checksum or layer/colour provenance')
    if {r['image_sha256'] for r in fit} & {r['image_sha256'] for r in validation}:
        raise ValueError('Fit/validation image leakage in imported profile')
    if not isinstance(version.get('metrics'), dict) or not isinstance(version.get('validation'), list) or not isinstance(version.get('warnings'), list):
        raise ValueError('Bundle must include validation metrics and warnings')
    for key in ('independent_count', 'on_path_count', 'mean_absolute_error_layers'):
        if key not in version['metrics']:
            raise ValueError('Missing validation metric: '+key)
    if any(not isinstance(r.get('image_name'), str) or not isinstance(r.get('source'), str) or np.asarray(r.get('substrate_rgb', [])).shape != (3,)
           or not np.isfinite(r['substrate_rgb']).all() or min(r['substrate_rgb']) <= 0 for r in samples):
        raise ValueError('Invalid source-image or substrate provenance')
    version['source_only'] = any(not r['trusted'] for r in fit)
    version['allowed_image_sha256'] = sorted({r['image_sha256'] for r in samples}) if version['source_only'] else []
    version['verified'] = False
    # Recompute held-out metrics rather than trusting exported claims.
    evaluations = []
    for sample in validation:
        row = dict(sample_id=sample['id'], trusted=sample['trusted'], reference_layers=sample['layers'],
                   **evaluate(sample['contrast'], version['profile'], objective))
        row['absolute_error_layers'] = None if row['layers'] is None else abs(row['layers']-sample['layers'])
        evaluations.append(row)
    independent = [r for r in evaluations if r['trusted']]
    usable = [r['absolute_error_layers'] for r in independent if r['absolute_error_layers'] is not None]
    version['validation'] = evaluations
    version['metrics'] = dict(independent_count=len(independent), on_path_count=len(usable),
                              independent_image_count=len({r['image_sha256'] for r in validation if r['trusted']}),
                              mean_absolute_error_layers=float(np.mean(usable)) if usable else None)
    version['drift'] = drift(samples, fit[0])
    version['warnings'].append('Imported experimental bundle; validation metrics recomputed from stored sample snapshots.')
    version['imported_from_id'] = version.get('id')
    version['id'] = uuid.uuid4().hex
    state(project)['versions'].append(version)
    return version


def remove_sample(project, sample_id):
    data = state(project)
    data['samples'] = [s for s in data['samples'] if s['id'] != sample_id]
    for version in data['versions']:
        if sample_id in version['fit_ids']+version['validation_ids'] and data['active'].get(version['scope']['objective']) == version['id']:
            set_active(project, version['scope']['objective'], None)
