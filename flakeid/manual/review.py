"""Explicit human selection and review, without inventing a spatial transform."""
from copy import deepcopy
import hashlib
import json
import math
import time


def invalidate(record):
    for key in ('detail_analysis', 'detail_warning', 'detail_review', 'colour_diagnostics', 'original_analysis', 'screening_summary',
                'screening_warning', 'detection_proposals', 'blob_proposals', 'analysis_summary'):
        record.pop(key, None)


def set_seed(project, image_id, point):
    record = project.image(image_id)
    if record['settings']['objective'].lower() != '50x':
        raise ValueError('Manual terrace selection requires a 50x photo')
    if point is not None:
        if len(point) != 2 or not all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) for v in point):
            raise ValueError('Seed must contain finite original-image X/Y pixels')
        if not (0 <= point[0] < record['width'] and 0 <= point[1] < record['height']):
            raise ValueError('Choose a point inside the photograph')
        for x, y, w, h in record.get('exclude_rois', []):
            if x <= point[0] < x+w and y <= point[1] < y+h:
                raise ValueError('Seed is in an excluded region')
    invalidate(record)
    if point is None:
        record.pop('detail_seed_xy', None)
    else:
        record['detail_seed_xy'] = [float(v) for v in point]
    return record


def review_quality(project, image_id, status, note=''):
    record = project.image(image_id)
    if record['settings']['objective'].lower() != '50x' or status not in ('accepted', 'rejected', 'retake'):
        raise ValueError('Choose a 50x photo and a valid quality review status')
    report = record.get('detail_analysis')
    if status == 'accepted' and (not report or not report.get('found')):
        raise ValueError('No reliable terrace selected; choose a terrace and analyze before accepting')
    digest = hashlib.sha256(json.dumps(report, sort_keys=True, ensure_ascii=False, allow_nan=False).encode('utf8')).hexdigest() if report else None
    review = dict(status=status, note=str(note), reviewed_at=time.time(), analysis_sha256=digest,
                  selection=deepcopy(record.get('detail_seed_xy')))
    record['detail_review'] = review
    return review


def associate(project, image_id, target_id, accept=True):
    from .acquisition import review_capture
    record = project.image(image_id)
    target = next((c for c in project.data['candidates'] if c['id'] == target_id), None)
    if target is None or target['image_id'] == image_id:
        raise ValueError('Choose a separate exploration target')
    source = project.image(target['image_id'])
    group = lambda r: r.get('sample_group', r.get('source_group', ''))
    if group(source) != group(record):
        raise ValueError('Photo and target are from different samples')
    if record['settings']['objective'].lower() != '50x':
        raise ValueError('Choose a 50x detail photo')
    old = record.get('flake_association')
    if old and old['target_id'] != target_id:
        record.setdefault('association_history', []).append(deepcopy(old))
    if not old or old['target_id'] != target_id:
        record['flake_association'] = dict(target_id=target_id, status='pending', source='operator_comparison',
                                          spatial_registration=False)
    # Rejecting or confirming ownership does not touch image links or map nodes.
    return review_capture(project, image_id, accept)
