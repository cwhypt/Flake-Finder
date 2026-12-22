"""One analysis route for folder captures and imported/project photographs."""
from copy import deepcopy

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
    record.pop('capture_analysis_error', None)
    record.pop('batch_analysis_error',None)
    result['measurements'] = measure_regions(result, record.get('measurement_rois', []))
    result['blob_candidates'] = deepcopy(result['candidates'])
    result['blob_overlay'] = result['overlay'].copy()
    group = record.get('sample_group', record.get('source_group', ''))
    info = screening.sample_info_for(project, group)
    record.pop('screening_warning', None)
    record.pop('screening_summary', None)
    record.pop('detail_analysis', None)
    record.pop('detail_warning', None)
    record.pop('detail_review', None)
    record.pop('colour_diagnostics', None)
    record.pop('original_analysis', None)
    result['analysis_mode'] = 'contrast'
    if original_scale and settings.pixel_um is None:
        result['warnings'].append('Resolution does not match objective calibration; physical scale disabled.')
    if settings.objective.lower() == '50x':
        from .detail import analyze
        try:
            detail = analyze(photo, settings, info, result, screening.active_profile(project, record), record.get('detail_seed_xy'))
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
        prepared = screening.prepare_input(photo, result)
        try:
            ranked = screening.screen(prepared, settings, info, screening.active_profile(project, record), name=record['name'])
            candidates = []
            for c in ranked['candidates']:
                x, y, w, h = [int(c[k]) for k in ('bbox_x', 'bbox_y', 'bbox_w', 'bbox_h')]
                if x >= 0 and y >= 0 and x+w <= photo.shape[1] and y+h <= photo.shape[0] and result['valid'][y:y+h, x:x+w].all():
                    candidates.append(c)
            result['candidates'] = candidates
            result['overlay'] = screening.annotate(photo, candidates)
            result['warnings'].extend(ranked['warnings'])
            result['analysis_mode'] = 'rhombo'
            record['screening_summary'] = {k: v for k, v in ranked.items() if k not in ('candidates', 'original_tables')}
            if 'original_tables' in ranked:
                record['original_analysis'] = ranked['original_tables']
            record['screening_summary']['visible_targets'] = len(candidates)
        except Exception as exc:
            record['screening_warning'] = str(exc)
            result['warnings'].append('Rhombo screening unavailable: ' + str(exc))
    if result['analysis_mode'] != 'contrast':
        from .colourcal import diagnose_record
        diagnostics = diagnose_record(project, record, photo, result)
        if diagnostics:
            record['colour_diagnostics'] = diagnostics
            result['warnings'].extend(diagnostics['warnings'])
            if diagnostics['substrate']['warning'] or diagnostics['substrate']['exposure_warning']:
                result['warnings'].append('Substrate colour/intensity differs from the calibration reference; check white balance and exposure.')
            if record.get('detail_analysis'):
                record['detail_analysis']['colour_diagnostics'] = deepcopy(diagnostics)
                record['detail_analysis']['warnings'].extend(diagnostics['warnings'])
                if diagnostics['substrate']['warning'] or diagnostics['substrate']['exposure_warning']:
                    record['detail_analysis']['warnings'].append('Substrate colour/intensity differs from calibration; check white balance and exposure.')
    # Review limits must not alter the detector's complete output or ranking.
    record.pop('candidate_shortlist', None)
    record['detection_proposals'] = deepcopy(result['candidates'])
    record['blob_proposals'] = deepcopy(result['blob_candidates'])
    record['analysis_summary'] = dict(candidate_count=len(result['candidates']), mode=result['analysis_mode'],
                                    threshold=result['threshold'], background_method=result['background_method'],
                                    noise_floor=result['noise_floor'])
    if project.data.get('simulation'):
        warning=project.data.get('simulation_warning','Synthetic demo; not real microscope measurements.')
        result['warnings'].append(warning)
        if record.get('detail_analysis'):
            record['detail_analysis']['warnings'].append(warning)
            record['detail_analysis']['calibration_status']='synthetic_arbitrary_units'
    return result
