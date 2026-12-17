"""Resumable per-photo analysis using the same acquisition analysis entry point."""
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import time
import uuid

import cv2
import numpy as np

from .analysis import analyze_record
from .config import Settings
from .images import read_image
from .project import checksum
from .review import invalidate


def selection(project, group=None, objective=None, failed_only=False):
    return [r['id'] for r in project.data['images']
            if (group is None or r.get('sample_group',r.get('source_group',''))==group)
            and (objective is None or r['settings']['objective']==objective)
            and (not failed_only or r.get('batch_analysis_error') or r.get('detail_warning') or r.get('screening_warning'))]


def recipe(project,image_id):
    from .calibration import calibrated_settings
    from .screening import active_profile,sample_info_for
    record=project.image(image_id)
    settings=calibrated_settings(project,Settings(**record['settings']),record['width'],record['height'])
    copy=deepcopy(record)
    copy['settings']=asdict(settings)
    try:
        profile=active_profile(project,copy)
    except ValueError as exc:
        profile=dict(unavailable=str(exc))
    value=dict(algorithm='manual-batch-v1',opencv=cv2.__version__,sha256=record['sha256'],
               mask=record.get('mask_sha256'),settings=asdict(settings),
               sample=sample_info_for(project,record.get('sample_group',record.get('source_group',''))),
               profile=profile,substrate_rois=record.get('substrate_rois',[]),
               exclude_rois=record.get('exclude_rois',[]),measurement_rois=record.get('measurement_rois',[]),
               seed=record.get('detail_seed_xy'))
    return hashlib.sha256(json.dumps(value,sort_keys=True,allow_nan=False).encode('utf8')).hexdigest()


def analyze(project,image_ids,cancel=None,progress=lambda row:None):
    ids=list(image_ids)
    if not ids or len(set(ids))!=len(ids):
        raise ValueError('Choose distinct project photo IDs for batch analysis')
    for key in ids:
        project.image(key)
    run=dict(id=uuid.uuid4().hex,started_at=time.time(),requested_ids=ids,rows=[],status='running',
             recipes={key:recipe(project,key) for key in ids})
    project.data.setdefault('analysis_runs',[]).append(run)
    project.save()
    for image_id in ids:
        if cancel is not None and cancel.is_set():
            break
        record=project.image(image_id)
        started=time.perf_counter()
        try:
            path=project.asset(record['file'])
            if checksum(path)!=record['sha256']:
                raise ValueError('Source photograph checksum changed')
            image=read_image(path)
            mask=None
            if record.get('mask_file'):
                mask_path=project.asset(record['mask_file'])
                if record.get('mask_sha256') and checksum(mask_path)!=record['mask_sha256']:
                    raise ValueError('Coverage mask checksum changed')
                mask=cv2.imdecode(np.fromfile(str(mask_path),np.uint8),cv2.IMREAD_GRAYSCALE)
                if mask is None:
                    raise ValueError('Cannot read coverage mask')
            detection=analyze_record(project,record,image,Settings(**record['settings']),mask)
            record.pop('batch_analysis_error',None)
            row=dict(image_id=image_id,name=record['name'],status='complete',mode=detection['analysis_mode'],
                     candidate_count=len(detection['candidates']),warnings=detection['warnings'],
                     fallback=record.get('detail_warning') or record.get('screening_warning'))
            del detection
        except Exception as exc:
            # A failed or changed input must not keep advertising a stale score.
            invalidate(record)
            record['batch_analysis_error']='%s: %s' % (type(exc).__name__,exc)
            row=dict(image_id=image_id,name=record['name'],status='failed',error=record['batch_analysis_error'])
        row['seconds']=time.perf_counter()-started
        row['index']=len(run['rows'])+1
        row['total']=len(ids)
        run['rows'].append(row)
        project.save()  # checkpoint each finished photo, including failures
        progress(deepcopy(row))
    run['status']='cancelled' if len(run['rows'])<len(ids) else 'complete'
    run['finished_at']=time.time()
    run['completed_count']=sum(r['status']=='complete' for r in run['rows'])
    run['failed_count']=sum(r['status']=='failed' for r in run['rows'])
    run['fallback_count']=sum(bool(r.get('fallback')) for r in run['rows'])
    run['unprocessed_ids']=ids[len(run['rows']):]
    project.save()
    return dict(project=project,run=deepcopy(run))


def pending(project):
    """Latest cancelled/interrupted batch; already completed images are not repeated."""
    runs=project.data.get('analysis_runs',[])
    if runs and runs[-1]['status'] in ('running','cancelled'):
        run=runs[-1]
        done={row['image_id'] for row in run['rows']}
        return [key for key in run['requested_ids'] if key not in done and any(r['id']==key for r in project.data['images'])]
    return []


def resume_selection(project):
    ids=pending(project)
    if not ids:
        return []
    run=project.data['analysis_runs'][-1]
    if any(run.get('recipes',{}).get(key)!=recipe(project,key) for key in ids):
        raise ValueError('Analysis parameters/calibration changed since the saved run; start a new batch for the desired scope instead of mixing recipes')
    return ids
