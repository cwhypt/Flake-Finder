"""Where the live view is on the photographed map, read-only and in relative image pixels.

The live picture is matched against photos that are already placed on the local map (the same SIFT translation match as
the stitching).  Nothing here writes to the project and nothing is a stage coordinate: it only tells the operator which
way the target lies and how far the live view has moved from a remembered view.  Frames of another objective do not match
(scale differs) and are reported as lost, never forced into a position.
"""
from collections import OrderedDict
from copy import deepcopy
from dataclasses import asdict
import re
import time

import cv2
import numpy as np

from .config import Settings
from .images import read_image
from .localmap import Locator, state
from .stitch import features, match_pair


def magnification(label):
    found = re.match(r'^\s*(\d+(?:\.\d+)?)\s*[x×]\s*$', str(label), re.I)
    return float(found.group(1)) if found else None


def centering_tolerance_px(frame_width, explore, detail, fraction=0.2):
    """How far the flake may be from the middle of the explore view and still sit well inside the detail view.

    The detail view covers explore/detail of the explore width (10x -> 50x: a fifth); the centre may miss by `fraction`
    of that field, but never by less than 1 % of the explore width.
    """
    low, high = magnification(explore), magnification(detail)
    ratio = low / high if low and high and high > low else 0.2
    return max(0.01 * frame_width, fraction * ratio * frame_width)


def map_references(project, sample_group, objective):
    """Placed photos of this sample and objective, oldest first, copied so a worker thread can use them."""
    nodes = state(project)['nodes']
    rows = []
    for image_id, node in nodes.items():
        record = project.image(image_id)
        if record.get('sample_group', record.get('source_group', '')) != sample_group or record['settings']['objective'] != objective:
            continue
        rows.append(dict(record=deepcopy(record), xy_px=[float(v) for v in node['xy_px']],
                         component_id=node['component_id']))
    return rows


class LivePositioner:
    """Locate frames against a snapshot of the map; `locate` may run in a worker thread, `update_map` on the Tk thread."""

    def __init__(self, project, sample_group, objective, max_pairs=5, settings=None, overrides=None, cache_limit=24):
        """overrides: Settings fields to change for both the live frame and the reference photos (parameter sweeps);
        cache_limit: reference descriptors kept in memory (about 3 MB each at 6000 features)."""
        self.project = project                      # only read: asset paths and the project folder
        self.sample_group, self.objective = sample_group, objective
        self.max_pairs = max_pairs
        self.settings = settings or Settings(objective=objective)
        self.overrides = dict(overrides or {})
        if self.overrides:
            self.settings = Settings(**dict(asdict(self.settings), **self.overrides))
        self.locator = Locator(disk_cache=True, cache_limit=cache_limit)
        self.exclude = set()                        # image ids never used as references (replaying that photo's own frame)
        self.memo = None                            # dict -> live-frame features cached by `key` (offline replay only)
        self.refs = []
        self.last = None
        self.update_map()

    def update_map(self):
        self.refs = map_references(self.project, self.sample_group, self.objective)
        for row in self.refs:
            row['record']['settings'].update({k: v for k, v in self.overrides.items() if k in row['record']['settings']})
        if self.last and self.last not in {r['record']['id'] for r in self.refs}:
            self.last = None

    def candidates(self):
        """The photo that matched last, the photos next to it, then the latest ones: a few pairs, not the whole map."""
        order, seen = [], set()

        def add(row):
            if row['record']['id'] not in seen:
                seen.add(row['record']['id'])
                order.append(row)
        by_id = {r['record']['id']: r for r in self.refs if r['record']['id'] not in self.exclude}
        if self.last in by_id:
            home = by_id[self.last]
            add(home)
            for row in by_id.values():
                if row['component_id'] == home['component_id'] and abs(row['xy_px'][0] - home['xy_px'][0]) < row['record']['width'] \
                        and abs(row['xy_px'][1] - home['xy_px'][1]) < row['record']['height']:
                    add(row)
        for row in reversed(self.refs):
            if row['record']['id'] not in self.exclude:
                add(row)
        return order[:self.max_pairs]

    def locate(self, frame, key=None):
        rows = self.candidates()
        if not rows:
            return dict(status='lost', reason='地图上还没有同倍率的照片')
        ref_h, ref_w = rows[0]['record']['height'], rows[0]['record']['width']
        picture = frame if frame.shape[:2] == (ref_h, ref_w) else cv2.resize(frame, (ref_w, ref_h), interpolation=cv2.INTER_AREA)
        started = time.perf_counter()
        memo_key = (key, self.settings.match_max_size, picture.shape) if self.memo is not None and key is not None else None
        own = self.memo.get(memo_key) if memo_key else None
        if own is None:
            own = features(picture, self.settings)
            if memo_key:
                self.memo[memo_key] = own
        features_ms = (time.perf_counter() - started) * 1000
        best, tried = None, []
        for row in rows:
            record = row['record']
            if (record['height'], record['width']) != (ref_h, ref_w):
                continue
            result = match_pair(self.locator.descriptor(self.project, record), own,
                                (record['height'], record['width'], 3), picture.shape, self.settings)
            tried.append(dict(ref=record['id'], status=result['status'], reason=result.get('reason'),
                              inliers=result.get('inliers'), residual_px=result.get('residual_px'),
                              shift_px=result.get('shift_px'), overlap=result.get('overlap')))
            if result['status'] == 'matched' and (best is None or result['inliers'] > best[1]['inliers']):
                best = (row, result)
        timing = dict(tried=tried, live_features=len(own[0]), features_ms=features_ms,
                      total_ms=(time.perf_counter() - started) * 1000)
        if best is None:
            return dict(timing, status='lost', reason='画面与已拍照片重叠不足，或物镜/对焦与地图不一致')
        row, result = best
        self.last = row['record']['id']
        xy = np.array(row['xy_px']) + result['shift_px']
        found = dict(timing, status='located', component_id=row['component_id'], xy_px=xy.tolist(), size_px=[ref_w, ref_h],
                     reference_id=row['record']['id'], inliers=result['inliers'], residual_px=result['residual_px'],
                     live_size_px=[frame.shape[1], frame.shape[0]])
        found.update(coverage(found, [r for r in self.refs if r['component_id'] == row['component_id']
                                      and r['record']['id'] not in self.exclude]))
        return found


def coverage(position, refs, cell=8):
    """How much of the live view the placed photos already cover.

    best_overlap: largest overlap with a single photo as a fraction of the view (what stitching needs);
    covered: fraction covered by all photos together (1 - covered is new ground).
    """
    x0, y0 = position['xy_px']
    w, h = position['size_px']
    grid = np.zeros((max(1, int(round(h / cell))), max(1, int(round(w / cell)))), bool)
    best = 0.0
    for row in refs:
        rx, ry = row['xy_px']
        rw, rh = row['record']['width'], row['record']['height']
        left, right = max(x0, rx), min(x0 + w, rx + rw)
        top, bottom = max(y0, ry), min(y0 + h, ry + rh)
        if right <= left or bottom <= top:
            continue
        best = max(best, (right - left) * (bottom - top) / float(w * h))
        grid[int((top - y0) / cell):int(np.ceil((bottom - y0) / cell)),
             int((left - x0) / cell):int(np.ceil((right - x0) / cell))] = True
    return dict(best_overlap=float(best), covered=float(grid.mean()))


def overlap_hint(position, empty_map, min_overlap, margin=0.08, min_new=0.15):
    """Can a photo taken now be stitched, and does it add anything?  level: ok / low / covered / none / lost / first."""
    if empty_map:
        return dict(level='first', allowed=True, text='地图上还没有照片：这是第一张，可以拍')
    if position is None or position.get('status') != 'located':
        return dict(level='lost', allowed=False,
                    text='当前画面与已拍区域对不上，现在拍很可能拼不上。回到有重叠的视野；要开新区域请手动抓拍')
    overlap, new = position['best_overlap'], 1 - position['covered']
    info = dict(overlap=overlap, new=new)
    if overlap < min_overlap:
        return dict(info, level='none', allowed=False, text='与已拍照片重叠只有 %.0f%%，拼不上；向已拍区域移回一点' % (100 * overlap))
    if overlap < min_overlap + margin:
        return dict(info, level='low', allowed=False, text='重叠 %.0f%%，偏少，容易拼接失败；向已拍区域移回一点' % (100 * overlap))
    if new < min_new:
        return dict(info, level='covered', allowed=False, text='新增面积只有 %.0f%%，这里几乎拍过了；移到新的区域' % (100 * new))
    return dict(info, level='ok', allowed=True, text='可以拍：与已拍重叠 %.0f%%，新增 %.0f%%' % (100 * overlap, 100 * new))


def view_centre(position):
    return np.array(position['xy_px']) + np.array(position['size_px']) / 2


def to_frame_px(position, point_xy):
    """A map point in the live frame's own pixels (can be outside the frame)."""
    scale = position['live_size_px'][0] / position['size_px'][0]
    return ((np.asarray(point_xy, float) - position['xy_px']) * scale).tolist()


def length(pixels, pixel_um):
    return '%.0f px' % pixels + (' ≈ %.0f µm' % (pixels * pixel_um) if pixel_um else '')


def guidance(position, goal, tolerance_px, pixel_um=None):
    """Where `goal` (component pixels, same map) lies relative to the middle of the live view.

    Image +X is right and +Y down on screen; these are directions in the picture, not stage travel directions.
    """
    if position is None or position.get('status') != 'located':
        return dict(state='lost', text=(position or {}).get('reason', '正在定位…'))
    if goal is None or goal['component_id'] != position['component_id']:
        return dict(state='other_map', text='目标不在当前画面所在的地图区域，请先退回已拍过的视野')
    delta = np.array(goal['xy_px']) - view_centre(position)
    distance = float(np.hypot(*delta))
    inside = bool(abs(delta[0]) <= position['size_px'][0] / 2 and abs(delta[1]) <= position['size_px'][1] / 2)
    result = dict(dx=float(delta[0]), dy=float(delta[1]), distance=distance, inside_view=inside, tolerance_px=tolerance_px,
                  um=distance * pixel_um if pixel_um else None)
    if distance <= tolerance_px:
        return dict(result, state='centred', text='已居中（偏差约 %s）' % length(distance, pixel_um))
    parts = []
    for value, positive, negative in ((delta[0], '右', '左'), (delta[1], '下', '上')):
        if abs(value) > tolerance_px * 0.5:
            parts.append('%s %s' % (positive if value > 0 else negative, length(abs(value), pixel_um)))
    return dict(result, state='move', text='在画面中心的' + '、'.join(parts) + ('' if inside else '（目前在画面外）'))


_SMALL = OrderedDict()          # file -> photo reduced to <= 320 px: rebuilding the mini-map after each capture stays cheap
_SMALL_LIMIT = 300


def small_photo(path, side=320):
    key = str(path)
    if key in _SMALL:
        _SMALL.move_to_end(key)
        return _SMALL[key]
    image = read_image(path)
    factor = min(1.0, side / float(max(image.shape[:2])))
    if factor < 1:
        image = cv2.resize(image, (max(1, round(image.shape[1] * factor)), max(1, round(image.shape[0] * factor))),
                           interpolation=cv2.INTER_AREA)
    _SMALL[key] = image
    while len(_SMALL) > _SMALL_LIMIT:
        _SMALL.popitem(last=False)
    return image


def render_map(items, max_side=320):
    """Thumbnail of the placed photos; items are dicts with `file`, `xy_px` and `size_px` (copied from the project)."""
    if not items:
        return None
    low = np.min([i['xy_px'] for i in items], axis=0)
    high = np.max([np.array(i['xy_px']) + i['size_px'] for i in items], axis=0)
    factor = min(1.0, max_side / float(max(high - low)))
    size = np.maximum(1, np.ceil((high - low) * factor).astype(int))
    canvas = np.full((int(size[1]), int(size[0]), 3), 30, np.uint8)
    for item in items:
        image = small_photo(item['file'])
        x, y = np.clip(np.rint((np.array(item['xy_px']) - low) * factor).astype(int), 0, size - 1)
        w, h = np.minimum(np.maximum(1, np.rint(np.array(item['size_px']) * factor).astype(int)), size - [x, y])
        canvas[y:y + h, x:x + w] = cv2.resize(image, (int(w), int(h)), interpolation=cv2.INTER_AREA)
    return dict(image=canvas, origin_px=low.tolist(), scale=float(factor))


def map_items(project, component_id):
    nodes = state(project)['nodes']
    rows = []
    for key, node in nodes.items():
        if node['component_id'] == component_id:
            record = project.image(key)
            rows.append(dict(file=str(project.asset(record['file'])), xy_px=[float(v) for v in node['xy_px']],
                             size_px=[record['width'], record['height']], image_id=key))
    return rows


def to_thumbnail(rendered, point_xy):
    return ((np.asarray(point_xy, float) - rendered['origin_px']) * rendered['scale']).tolist()
