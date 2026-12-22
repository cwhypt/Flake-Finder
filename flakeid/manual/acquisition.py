"""File inbox and immutable capture intent for a manually operated microscope."""
from copy import deepcopy
from pathlib import Path
import time
import re
import json
import cv2

from .config import Settings
from .images import read_image
from .project import Project, checksum
from .register import objective_magnification


class FolderInbox:
    """Poll one folder; ignore old photos by default and wait for stable file size/mtime."""
    extensions = {'.jpg', '.jpeg', '.png', '.bmp', '.tif', '.tiff'}

    def __init__(self, folder, include_existing=False, stable_seconds=2.0, clock=time.monotonic):
        self.folder = Path(folder).resolve()
        if not self.folder.is_dir():
            raise ValueError('Camera output folder does not exist')
        self.stable_seconds = stable_seconds
        self.clock = clock
        self.entries = {}
        self.done = set()
        if not include_existing:
            for path, signature in self.files():
                recovered = self.read_intent(path, signature)
                if recovered:
                    self.entries[str(path)] = recovered
                else:
                    self.done.add((str(path), signature))

    def read_intent(self, path, signature):
        journal = path.with_suffix(path.suffix + '.intent.json')
        if not journal.is_file():
            return None
        data = json.loads(journal.read_text(encoding='utf-8'))
        entry = data.get('entry', {})
        if (data.get('source') != 'flakeid_capture_intent' or data.get('schema_version') != 1 or
                Path(entry.get('path', '')).resolve() != path.resolve() or
                tuple(entry.get('signature', [])) != signature or not isinstance(entry.get('context'), dict)):
            raise ValueError('Invalid saved capture intent: ' + str(journal))
        entry.update(signature=signature, since=self.clock(), attempts=0)
        return entry

    def commit_intents(self):
        """Call only AFTER saving project JSON; unfinished raw captures retain their journals."""
        for name, signature in self.done:
            path = Path(name)
            journal = path.with_suffix(path.suffix + '.intent.json')
            if journal.is_file() and self.read_intent(path, signature):
                journal.unlink()

    def files(self):
        for path in sorted(self.folder.iterdir()):
            if path.is_file() and path.suffix.lower() in self.extensions:
                try:
                    stat = path.stat()
                    yield path, (stat.st_size, stat.st_mtime_ns)
                except FileNotFoundError:
                    continue

    def poll(self, context):
        now = self.clock()
        present = set()
        ready = []
        for path, signature in self.files():
            key = str(path)
            present.add(key)
            if (key, signature) in self.done:
                continue
            entry = self.entries.get(key)
            if entry is None:
                entry = self.read_intent(path, signature) or dict(path=key, signature=signature, since=now,
                                                                context=deepcopy(context), attempts=0)
                self.entries[key] = entry
            elif entry['signature'] != signature:
                entry.update(signature=signature, since=now)
            if signature[0] > 0 and now - entry['since'] >= self.stable_seconds:
                ready.append(deepcopy(entry))
        for key in list(self.entries):
            if key not in present:
                del self.entries[key]
        return sorted(ready, key=lambda entry: entry['since'])

    def finish(self, entry):
        self.done.add((entry['path'], tuple(entry['signature'])))
        current = self.entries.get(entry['path'])
        if current and current['signature'] == entry['signature']:
            del self.entries[entry['path']]

    def retry(self, entry):
        current = self.entries.get(entry['path'])
        if current:
            current.update(since=self.clock(), attempts=current['attempts'] + 1)

    def restore(self, entries):
        for old in entries:
            path = Path(old['path']).resolve()
            if path.parent != self.folder:
                raise ValueError('Saved inbox entry is outside the camera folder')
            if not path.exists():
                continue
            entry = deepcopy(old)
            entry.update(signature=tuple(old['signature']), since=self.clock())
            self.done.discard((str(path), entry['signature']))
            self.entries[str(path)] = entry


def capture_context(project, sample_group, objective, exploration_objective, target_id=None):
    from .merges import canonical
    target_id=canonical(project,target_id)
    group = sample_group.strip()
    if not group:
        raise ValueError('Enter a sample / chip group before starting acquisition')
    mag = objective_magnification(objective)
    base = objective_magnification(exploration_objective)
    if mag < base:
        raise ValueError('Capture objective cannot be lower than the exploration objective')
    target = next((c for c in project.data['candidates'] if c['id'] == target_id), None)
    if target_id:
        if target is None:
            raise ValueError('Current flake no longer exists')
        source = project.image(target['image_id'])
        if source.get('sample_group', source.get('source_group', '')) != group:
            raise ValueError('Current flake belongs to a different sample / chip')
    if mag > base and target is None:
        raise ValueError('Select a current flake before capturing higher magnifications')
    return dict(sample_group=group, objective=objective, exploration_objective=exploration_objective,
                target_id=target_id if mag > base else None, mode='detail' if mag > base else 'explore')


def import_capture(project, entry, locator=None, save=True, defer_analysis=False):
    """Work on a project snapshot. Never infer a spatial transform from the current target."""
    path = Path(entry['path'])
    signature = tuple(entry['signature'])
    before = path.stat()
    if (before.st_size, before.st_mtime_ns) != signature:
        raise ValueError('Photo changed while waiting; retry after writing finishes')
    context = entry['context']
    settings = Settings(**context['settings']).validate()
    prefix = re.match(r'^(\d+(?:\.\d+)?)[xX×](?:\s|_)', path.name)
    if prefix and float(prefix.group(1)) != objective_magnification(settings.objective):
        raise ValueError('Filename objective disagrees with capture objective; check the lens and import this photo manually')
    photo = read_image(path)
    photo_hash = checksum(path)
    after = path.stat()
    if (after.st_size, after.st_mtime_ns) != signature:
        raise ValueError('Photo changed while reading; retry after writing finishes')
    existing = next((r for r in project.data['images'] if r['sha256'] == photo_hash), None)
    if existing:
        return dict(project=project, image_id=existing['id'], detection=None, duplicate=True)
    snapshot = Project(project.path, deepcopy(project.data))
    from .calibration import calibrated_settings
    settings = calibrated_settings(snapshot, settings, photo.shape[1], photo.shape[0])
    record = snapshot.add_image(path, settings)
    if record['sha256'] != photo_hash or checksum(snapshot.asset(record['file'])) != photo_hash:
        raise ValueError('Photo changed during import; retry')
    record.update(sample_group=context['sample_group'], capture_intent=deepcopy(context),
                  capture_source=str(path), captured_at=time.time())
    camera = context.get('camera', {})
    if camera.get('replay'):
        record.update(offline_replay=True, synthetic=bool(camera.get('synthetic')),
                      acquisition_warning='离线回放抓拍，不是本次显微镜实拍')
    if context['target_id']:
        from .merges import canonical
        record['flake_association'] = dict(target_id=canonical(snapshot,context['target_id']), status='pending',
                                          source='operator_capture_context', spatial_registration=False)
    from . import photoquality
    try:
        record['quality'] = photoquality.measure(photo)
        record['quality_warnings'] = photoquality.assess(record['quality'], photoquality.peer_measurements(snapshot, record))
    except (ValueError, cv2.error) as exc:      # a display-only check must never stop a photo being kept
        record['quality_warnings'] = []
        record['quality_error'] = str(exc)
    from . import captureconditions
    try:
        record['capture_conditions'] = captureconditions.conditions(record)
        record['condition_warnings'] = captureconditions.assess(snapshot, record)
    except (KeyError, TypeError, ValueError) as exc:    # likewise display-only
        record['condition_warnings'] = []
        record['condition_error'] = str(exc)
    from .analysis import analyze_record
    try:
        if defer_analysis:
            record['analysis_pending'] = True
            record['pending_entry'] = deepcopy(entry)
            detection = dict(overlay=photo, candidates=[], analysis_mode='pending', warnings=[])
        else:
            detection = analyze_record(snapshot, record, photo, settings)
    except Exception as exc:
        # A valid photograph belongs in the project even when it cannot be analysed
        # (e.g. the live camera sees darkness). Retrying the same pixels cannot fix focus/light.
        # Keep ownership pending and let the operator inspect, retake or reanalyse it.
        record['capture_analysis_error'] = '%s: %s' % (type(exc).__name__, exc)
        detection = dict(overlay=photo, candidates=[], analysis_mode='unavailable',
                         warnings=[record['capture_analysis_error']])
    map_observation = None
    from .livefeedback import thumbnail
    if (context['mode'] == 'explore' and not record.get('capture_analysis_error') and
            (not defer_analysis or thumbnail(photo).std() >= .008)):
        from .localmap import Locator
        old_map = deepcopy(snapshot.data.get('local_map'))
        try:
            map_observation = (locator or Locator()).locate(snapshot, record['id'])
        except (ValueError, OSError, cv2.error) as exc:
            if old_map is None:
                snapshot.data.pop('local_map', None)
            else:
                snapshot.data['local_map'] = old_map
            record['map_warning'] = str(exc)
    if save:
        snapshot.save()
    return dict(project=snapshot, image_id=record['id'], detection=detection, duplicate=False, map_observation=map_observation)


def pin_proposal(project, image_id, proposal):
    from .catalogue import observations
    roi = [int(proposal[k]) for k in ('bbox_x', 'bbox_y', 'bbox_w', 'bbox_h')]
    existing = next((c for c in project.data['candidates'] if any(o['image_id']==image_id and o['roi']==roi for o in observations(c))), None)
    if existing:
        return existing
    target = project.add_region(image_id, 'candidate', roi)
    target.update(status='operator_kept', source='contrast_proposal')
    if proposal.get('source') == 'rhombo':
        target.update(source='rhombo_screening', screening={k: proposal[k] for k in
                      ('rank', 'flake_id', 'layers', 'score', 'core_um2', 'target_x_px', 'target_y_px') if k in proposal})
    return target


def review_capture(project, image_id, accept):
    record = project.image(image_id)
    association = record.get('flake_association')
    if not association:
        raise ValueError('This photo has no captured flake association to review')
    target = next((c for c in project.data['candidates'] if c['id'] == association['target_id']), None)
    if accept:
        if target is None:
            raise ValueError('Captured target was removed; reject or assign the photo explicitly')
        source = project.image(target['image_id'])
        if source.get('sample_group', source.get('source_group', '')) != record.get('sample_group', ''):
            raise ValueError('Photo and target are from different samples')
    association.update(status='confirmed' if accept else 'rejected', reviewed_at=time.time())
    return association
