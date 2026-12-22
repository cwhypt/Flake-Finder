"""Serial process worker; only Tk merges results and writes the live project JSON."""
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
import multiprocessing as mp
import threading
import time

_locator = None


def calculate(path, data, entry, image_id=None):
    started = time.perf_counter()
    import cv2
    from .acquisition import import_capture
    from .project import Project
    cv2.setNumThreads(1)  # Leave CPU capacity for preview, image saving and navigation.
    project = Project(path, deepcopy(data))
    if image_id is None:
        global _locator
        if _locator is None:
            from .localmap import Locator
            _locator = Locator(cache_limit=24)
        result = import_capture(project, entry, _locator, save=False, defer_analysis=True)
    else:
        from .analysis import analyze_record
        from .config import Settings
        from .images import read_image
        record = project.image(image_id)
        photo = read_image(project.asset(record['file']))
        try:
            detection = analyze_record(project, record, photo, Settings(**record['settings']))
        except Exception as exc:
            record['capture_analysis_error'] = '%s: %s' % (type(exc).__name__, exc)
            detection = dict(overlay=photo, candidates=[], analysis_mode='unavailable', warnings=[str(exc)])
        record.pop('analysis_pending', None)
        record.pop('pending_entry', None)
        result = dict(project=project, image_id=image_id, detection=detection, duplicate=False,
                      analysis_only=True, map_observation=project.data.get('local_map', {}).get('observations', {}).get(image_id))
    detection = result.get('detection')
    if not result.get('duplicate'):
        result['project'].image(result['image_id']).setdefault('capture_timings', {})[
            'recognition_seconds' if image_id else 'import_and_map_seconds'] = time.perf_counter() - started
    if detection is not None:
        # Full contrast arrays/heatmaps are unnecessary for the acquisition receipt.
        result['detection'] = {key: detection[key] for key in
                               ('candidates', 'overlay', 'analysis_mode', 'warnings') if key in detection}
    return result


def merge_result(project, imported, baseline):
    """Preserve browsing, edits, targets and queue state changed while analysis ran."""
    if imported['duplicate']:
        imported['project'] = project
        return
    record = imported['project'].image(imported['image_id'])
    if imported.get('analysis_only'):
        current = project.image(record['id'])
        old = next(r for r in baseline['images'] if r['id'] == record['id'])
        # Merge only fields the analysis changed. Preserve an ownership/review edit
        # made while it ran, and discard analysis if its inputs changed.
        inputs = ('settings', 'exclude_rois', 'substrate_rois', 'detail_seed_xy')
        if any(current.get(k) != old.get(k) for k in inputs):
            raise ValueError('Analysis inputs changed; reschedule this photo')
        if any(project.data.get(k) != baseline.get(k) for k in
               ('objective_calibrations', 'colour_calibration', 'sample_info')):
            raise ValueError('Analysis calibration changed; reschedule this photo')
        for key in set(old) | set(record):
            if old.get(key) != record.get(key) and current.get(key) == old.get(key):
                if key in record:
                    current[key] = record[key]
                else:
                    current.pop(key, None)
        imported['project'] = project
        imported['map_observation'] = project.data.get('local_map', {}).get('observations', {}).get(record['id'])
        return
    if any(r['sha256'] == record['sha256'] for r in project.data['images']):
        existing = next(r for r in project.data['images'] if r['sha256'] == record['sha256'])
        imported.update(project=project, duplicate=True, image_id=existing['id'], detection=None)
        return
    project.data['images'].append(record)
    if (project.data.get('local_map') == baseline.get('local_map') and
            project.data.get('objective_calibrations') == baseline.get('objective_calibrations')):
        if 'local_map' in imported['project'].data:
            project.data['local_map'] = imported['project'].data['local_map']
    else:
        record['map_warning'] = '分析期间地图已修改；本照片已保存，请重新定位。'
        imported['map_observation'] = None
    imported['project'] = project


class CaptureWorker:
    def __init__(self, events):
        self.events = events
        self.executor = ProcessPoolExecutor(max_workers=1, mp_context=mp.get_context('spawn'))
        self.busy = False

    def submit(self, project, entry, inbox, image_id=None):
        self.busy = True
        baseline = deepcopy(project.data)
        path = project.path
        frozen = deepcopy(entry)
        future = self.executor.submit(calculate, path, baseline, frozen, image_id)
        def finish():
            try:
                result = dict(result=future.result(), entry=frozen)
            except Exception as exc:
                result = dict(error=str(exc), entry=frozen)
            result.update(project_path=path, inbox=inbox, baseline=baseline, analysis_id=image_id)
            self.events.put(('capture_background', result))
        threading.Thread(target=finish, daemon=True).start()

    def close(self):
        self.executor.shutdown(wait=False)
