"""Where a high-magnification photo lies on the low-magnification photo of the same flake.

The original scan knew this from stage coordinates plus the per-objective offsets (``flakeid.scope.objoffsets``) and
boxed the 100x field on the 10x picture.  Here there are no stage coordinates, so the position comes from the pictures:
``register.match_views`` (scale-guided template correlation, high-pass filtered) searches the high photo in the low one.
On the data set's 10x / 50x pairs (wafer 2) it found the 50x field both times, with a normalised correlation of 0.53 and
0.71 against 0.07 and 0.09 for the runner-up, and an independent SIFT fit gave the same field and the nominal 5.0x scale.

This module only *suggests*: nothing here confirms photo ownership or a spatial link.  ``use`` turns a suggestion into a
confirmed link when the operator asks (the same record ``register``/``desktop`` create).  The check is also a sanity
test for the operator: the target should lie inside the field the new photo covers.
"""
from copy import deepcopy
import time

import numpy as np

from .catalogue import observations
from .project import Project
from .register import objective_magnification, project_search

MIN_NCC = 0.4                      # register.match_views calls anything below this 'weak'
COVER_MARGIN = 0.05                # the target may sit this fraction of the field outside it (rect and ROI centres are approximate)


def reference(project, image_id):
    """(target, low record, target centre on the low photo) for a captured high photo, or (None, None, reason)."""
    record = project.image(image_id)
    association = record.get('flake_association') or {}
    target = next((c for c in project.data['candidates'] if c['id'] == association.get('target_id')), None)
    if target is None:
        return None, None, 'this photo is not attached to a flake'
    try:
        high_mag = objective_magnification(record['settings']['objective'])
    except ValueError as exc:
        return None, None, str(exc)
    group = record.get('sample_group', record.get('source_group', ''))
    for observation in observations(target):
        low = project.image(observation['image_id'])
        if low.get('sample_group', low.get('source_group', '')) != group:
            continue
        try:
            low_mag = objective_magnification(low['settings']['objective'])
        except ValueError:
            continue
        if low_mag < high_mag:
            x, y, w, h = observation['roi']
            return target, low, [x + w / 2.0, y + h / 2.0]
    return None, None, 'the flake has no lower-magnification photo of the same sample'


def search(project, image_id):
    """Suggestion for a captured high photo; reads files but never changes the project (safe in a worker thread).

    verdict: 'consistent' (a clear match whose field covers the target), 'elsewhere' (a clear match that does not cover
    the target: another flake, or a large centring error), 'uncertain' (weak, ambiguous or no match), 'unavailable'."""
    snapshot = Project(project.path, deepcopy(project.data))
    target, low, centre = reference(snapshot, image_id)
    out = dict(image_id=image_id, verdict='unavailable', searched_at=time.time())
    if target is None:
        return dict(out, message='无法核对位置：' + centre, reason=centre)
    out.update(low_id=low['id'], target_id=target['id'], target_centre_px=[float(v) for v in centre])
    report = project_search(snapshot, image_id, [low['id']], log=lambda message: None)
    out.update(status=report['status'], margin=report.get('margin'))
    best = report['suggestions'][0] if report['suggestions'] else None
    if best is None or best['ncc'] < MIN_NCC or report['status'] in ('weak', 'ambiguous', 'no_match'):
        text = {'weak': '没找到可靠位置', 'ambiguous': '有两个相近的候选位置，无法判断'}.get(report['status'], '没找到位置')
        if best is not None:
            out.update(rect_px=[float(v) for v in best['rect_px']], ncc=float(best['ncc']))
        return dict(out, verdict='uncertain', message='位置核对：%s（可能是画面过糊、过暗或该处特征太少）。不影响归属确认。' % text)
    x, y, w, h = best['rect_px']
    field_centre = np.array([x + w / 2.0, y + h / 2.0])
    offset = np.array(centre) - field_centre
    covers = bool(abs(offset[0]) <= w * (0.5 + COVER_MARGIN) and abs(offset[1]) <= h * (0.5 + COVER_MARGIN))
    out.update(rect_px=[float(x), float(y), float(w), float(h)], ncc=float(best['ncc']), ratio=float(best['ratio']),
               field_centre_px=field_centre.tolist(), target_offset_px=offset.tolist(), covers_target=covers)
    if covers:
        return dict(out, verdict='consistent',
                    message='位置核对：照片在低倍率图上的视野（青框）盖住了目标，匹配度 %.2f。' % best['ncc'])
    return dict(out, verdict='elsewhere',
                message='位置核对：照片对应低倍率图上的另一处（青框），没有盖住目标（相差约 %d px）。'
                        '请确认拍的是同一个 flake；若不是，选“不属于此 flake”。' % round(float(np.hypot(*offset))))


def remember(project, result):
    """Keep the suggestion on the photo's record (a hint; not a confirmation, not part of the analysis)."""
    record = project.image(result['image_id'])
    record['cross_scale'] = {k: v for k, v in result.items() if k != 'image_id'}
    return record['cross_scale']


def use(project, image_id, result=None):
    """Confirm the suggested field as this photo's spatial link on the low photo (explicit operator action)."""
    result = result or project.image(image_id).get('cross_scale')
    if not result or result.get('verdict') != 'consistent':
        raise ValueError('There is no consistent position to confirm for this photo')
    existing = next((v for v in project.data['links'] if v['high_id'] == image_id and v['status'] in ('confirmed', 'manual')), None)
    if existing:
        return existing
    link = project.add_link(result['low_id'], image_id, result['rect_px'], result['ncc'], source='search')
    return project.review_link(link['id'], 'confirmed', result['target_id'])


def bias(project, detail, explore=None, minimum=3):
    """Median of (field centre - target centre) over this project's clear matches, in fractions of the field size.

    A consistent non-zero value means that centring the target in the low view lands the high field next to it, e.g.
    the objectives are not centred on one another (the original's objective offsets).  Information only: nothing
    applies it.  None until `minimum` clear matches exist."""
    rows = []
    for record in project.data['images']:
        cross = record.get('cross_scale')
        if not cross or record['settings']['objective'] != detail or cross.get('verdict') != 'consistent':
            continue
        if explore and project.image(cross['low_id'])['settings']['objective'] != explore:
            continue
        x, y, w, h = cross['rect_px']
        rows.append(-np.array(cross['target_offset_px']) / [w, h])
    if len(rows) < minimum:
        return None
    middle = np.median(rows, axis=0)
    return dict(count=len(rows), field_fraction=middle.tolist(),
                spread=float(np.max(np.linalg.norm(np.array(rows) - middle, axis=1))))
