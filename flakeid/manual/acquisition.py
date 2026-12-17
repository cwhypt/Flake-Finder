"""File inbox and immutable capture intent for a manually operated microscope."""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import time
import re
import cv2

from .config import Settings
from .contrast import detect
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
                self.done.add((str(path), signature))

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
                entry = dict(path=key, signature=signature, since=now, context=deepcopy(context), attempts=0)
                self.entries[key] = entry
            elif entry['signature'] != signature:
                entry.update(signature=signature, since=now)
            if signature[0] > 0 and now - entry['since'] >= self.stable_seconds:
                ready.append(deepcopy(entry))
        for key in list(self.entries):
            if key not in present:
                del self.entries[key]
        return ready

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


def _rank_with_screening(snapshot, record, detection, photo, settings, sample_group):
    """Exploration photos of a sample with material/oxide set: the original rhombohedral screening ranks the targets.
    Falls back to the contrast blobs (kept as detection['blob_candidates']) with a recorded reason."""
    from . import screening
    info = screening.sample_info_for(snapshot, sample_group)
    if not info or info.get('screening', 'rhombo') == 'off':
        return
    try:
        result = screening.screen(photo, settings, info, screening.active_profile(snapshot), name=record['name'])
    except screening.ScreeningUnavailable as exc:
        record['screening_warning'] = str(exc)
        return
    except Exception as exc:   # an analysis failure must not lose the capture; the blobs stay usable
        record['screening_warning'] = 'Rhombohedral screening failed (%s: %s); showing contrast blobs' % (type(exc).__name__, exc)
        return
    record.pop('screening_warning', None)
    record['screening_summary'] = {k: v for k, v in result.items() if k != 'candidates'}
    detection['blob_candidates'] = detection['candidates']
    detection['candidates'] = result['candidates']
    detection['overlay'] = screening.annotate(detection['overlay'], result['candidates'])
    detection['warnings'] = list(detection.get('warnings', [])) + result['warnings']


def import_capture(project, entry, locator=None):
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
    record = snapshot.add_image(path, settings)
    if record['sha256'] != photo_hash or checksum(snapshot.asset(record['file'])) != photo_hash:
        raise ValueError('Photo changed during import; retry')
    record.update(sample_group=context['sample_group'], capture_intent=deepcopy(context),
                  capture_source=str(path), captured_at=time.time())
    if context['target_id']:
        record['flake_association'] = dict(target_id=context['target_id'], status='pending',
                                          source='operator_capture_context', spatial_registration=False)
    detection = detect(photo, settings)
    if context['mode'] == 'explore':
        _rank_with_screening(snapshot, record, detection, photo, settings, context['sample_group'])
    record['detection_proposals'] = deepcopy(detection['candidates'])
    record['analysis_summary'] = dict(candidate_count=len(detection['candidates']), threshold=detection['threshold'],
                                      background_method=detection['background_method'], noise_floor=detection['noise_floor'])
    map_observation = None
    if context['mode'] == 'explore':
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
    snapshot.save()
    return dict(project=snapshot, image_id=record['id'], detection=detection, duplicate=False, map_observation=map_observation)


def pin_proposal(project, image_id, proposal):
    roi = [int(proposal[k]) for k in ('bbox_x', 'bbox_y', 'bbox_w', 'bbox_h')]
    existing = next((c for c in project.data['candidates'] if c['image_id'] == image_id and c['roi'] == roi), None)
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
