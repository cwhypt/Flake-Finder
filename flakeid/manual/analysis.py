"""One analysis route for folder captures and imported/project photographs."""
from copy import deepcopy
import numpy as np

from .contrast import detect, measure_regions
from . import screening


def analyze_record(project, record, photo, settings, mask=None):
    from .calibration import calibrated_settings
    from dataclasses import asdict
    original_scale = settings.pixel_um
    settings = calibrated_settings(project, settings, photo.shape[1], photo.shape[0])
    record['settings'] = asdict(settings)
    result = detect(photo, settings, mask, substrate_rois=record.get('substrate_rois', []),
                    exclude_rois=record.get('exclude_rois', []))
    result['measurements'] = measure_regions(result, record.get('measurement_rois', []))
    result['blob_candidates'] = deepcopy(result['candidates'])
    result['blob_overlay'] = result['overlay'].copy()
    group = record.get('sample_group', record.get('source_group', ''))
    info = screening.sample_info_for(project, group)
    record.pop('screening_warning', None)
    record.pop('screening_summary', None)
    record.pop('detail_analysis', None)
    record.pop('detail_warning', None)
    result['analysis_mode'] = 'contrast'
    if original_scale and settings.pixel_um is None:
        result['warnings'].append('Resolution does not match objective calibration; physical scale disabled.')
    if settings.objective.lower() == '50x':
        from .detail import analyze
        try:
            detail = analyze(photo, settings, info, result, screening.active_profile(project))
            record['detail_analysis'] = detail['report']
            result['detail'] = detail
            result['analysis_mode'] = 'detail50'
            result['overlay'] = detail['overlay']
        except Exception as exc:
            record['detail_warning'] = str(exc)
            result['warnings'].append('50x detail unavailable: ' + str(exc))
    elif info and info.get('screening', 'rhombo') != 'off':
        # Fill exclusions/invalid coverage before entering the original pipeline,
        # then conservatively omit targets whose bounding boxes meet invalid pixels.
        prepared = photo.copy()
        sub = result['substrate_mask'] & result['valid']
        if sub.any():
            prepared[~result['valid']] = np.median(photo[sub], axis=0)
        try:
            ranked = screening.screen(prepared, settings, info, screening.active_profile(project), name=record['name'])
            candidates = []
            for c in ranked['candidates']:
                x, y, w, h = [int(c[k]) for k in ('bbox_x', 'bbox_y', 'bbox_w', 'bbox_h')]
                if x >= 0 and y >= 0 and x+w <= photo.shape[1] and y+h <= photo.shape[0] and result['valid'][y:y+h, x:x+w].all():
                    candidates.append(c)
            result['candidates'] = candidates
            result['overlay'] = screening.annotate(photo, candidates)
            result['warnings'].extend(ranked['warnings'])
            result['analysis_mode'] = 'rhombo'
            record['screening_summary'] = {k: v for k, v in ranked.items() if k != 'candidates'}
            record['screening_summary']['visible_targets'] = len(candidates)
        except Exception as exc:
            record['screening_warning'] = str(exc)
            result['warnings'].append('Rhombo screening unavailable: ' + str(exc))
    record['detection_proposals'] = deepcopy(result['candidates'])
    record['blob_proposals'] = deepcopy(result['blob_candidates'])
    record['analysis_summary'] = dict(candidate_count=len(result['candidates']), mode=result['analysis_mode'],
                                    threshold=result['threshold'], background_method=result['background_method'],
                                    noise_floor=result['noise_floor'])
    return result
