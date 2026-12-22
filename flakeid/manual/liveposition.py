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
            return dict(timing, status='lost', reason=lost_reason(tried, len(own[0]), self.settings.min_matches))
        row, result = best
        self.last = row['record']['id']
        xy = np.array(row['xy_px']) + result['shift_px']
        found = dict(timing, status='located', component_id=row['component_id'], xy_px=xy.tolist(), size_px=[ref_w, ref_h],
                     reference_id=row['record']['id'], inliers=result['inliers'], residual_px=result['residual_px'],
                     live_size_px=[frame.shape[1], frame.shape[0]])
        found.update(coverage(found, [r for r in self.refs if r['component_id'] == row['component_id']
                                      and r['record']['id'] not in self.exclude]))
        return found


GENERIC_LOST = '画面与已拍照片重叠不足，或物镜/对焦与地图不一致'


def lost_reason(tried, live_features, min_matches):
    """Why the live view could not be placed, in the operator's terms, from what the matcher said about each photo.

    The matcher reports a reason per reference photo; the most useful one decides: too few features (blurred or bare
    substrate), a scale / rotation difference (another objective or a turned camera), a near miss, too little overlap."""
    reasons = [str(t.get('reason') or '') for t in tried]
    if live_features < min_matches or (reasons and all('too few distinctive features' in r for r in reasons)):
        return ('画面里能用来定位的特征点太少（%d 个，至少约 %d 个）：多半是没对准焦，或这里是空白基底；'
                '先对焦，或移到有边缘、杂质、flake 的地方' % (live_features, min_matches))
    if any('rotation or scale change' in r for r in reasons):
        return '尚未可靠定位：部分参考匹配出现缩放或方向差异，移动或误匹配也可能造成；先停稳重试，再核对物镜和相机方向'
    near = [t for t in tried if (t.get('inliers') or 0) >= max(3, min_matches // 2)]
    if near:
        return '匹配未通过一致性检查（最多 %d 个一致点，数量门槛 %d 个，还需满足比例和分布条件）：请停稳重试' % (
            max(t['inliers'] for t in near), min_matches)
    overlaps = [t['overlap'] for t in tried if t.get('overlap') is not None]
    if overlaps:
        return '与已拍照片的重叠太少（最多约 %d%%）：向已拍区域靠近一些' % round(100 * max(overlaps))
    return GENERIC_LOST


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


def overlap_hint(position, empty_map, min_overlap, margin=0., min_new=0.15):
    """Can a photo taken now be stitched, and does it add anything?  level: ok / low / covered / none / lost / first."""
    if empty_map:
        return dict(level='first', allowed=True, text='地图上还没有照片：这是第一张，可以拍')
    if position is None or position.get('status') != 'located':
        return dict(level='lost', allowed=False,
                    text='尚未确认当前视野的重叠位置，暂时不能判断能否拼接；停稳等待定位，开新区域可手动抓拍')
    overlap, new = position['best_overlap'], 1 - position['covered']
    info = dict(overlap=overlap, new=new)
    if overlap < min_overlap:
        return dict(info, level='none', allowed=False, text='与已拍照片重叠只有 %.0f%%，拼不上；向已拍区域移回一点' % (100 * overlap))
    if overlap < min_overlap + margin:
        return dict(info, level='low', allowed=False, text='重叠 %.0f%%，偏少，容易拼接失败；向已拍区域移回一点' % (100 * overlap))
    if new < min_new:
        return dict(info, level='covered', allowed=False,
                    text='已定位，与已有照片重叠 %.0f%%；新增面积只有 %.0f%%，这里几乎拍过了，无需重复自动抓拍' %
                    (100 * overlap, 100 * new))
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
    return dict(result, state='move', text='在画面中心的' + '、'.join(parts) + ('' if inside else '（目前在画面外）'),
                action=action_text(delta, tolerance_px))


def action_text(delta, tolerance_px):
    """What to do about it, in picture directions: the view has to travel toward the goal, so the picture content moves
    the other way.  Which knob does that depends on the stage, so no knob direction is named."""
    parts, opposite = [], []
    for value, positive, negative in ((delta[0], '右', '左'), (delta[1], '下', '上')):
        if abs(value) > tolerance_px * 0.5:
            parts.append(positive if value > 0 else negative)
            opposite.append(negative if value > 0 else positive)
    return '把视野向%s移；画面里的内容会向%s走' % (''.join(parts), ''.join(opposite)) if parts else ''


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


class ApproachTracker:
    """Is each new locate bringing the view closer to the goal?  Plain words for "wrong way", "overshot" and "slow down".

    Fed one guidance per locate result (not per screen refresh) with the time of the frame that was located.  It only
    reads the distances the positioner already gives; it never gates anything, and it forgets after a pause, a lost
    position or a new goal."""

    MAX_GAP = 3.0         # seconds between locates after which the history is dropped
    KEEP = 6

    def __init__(self):
        self.rows = []
        self.key = None

    def reset(self):
        self.rows, self.key = [], None

    def update(self, guidance, now, key=None):
        """Returns dict(state, text); state is one of '', 'closer', 'farther', 'overshot', 'slow'."""
        quiet = dict(state='', text='')
        if guidance.get('state') not in ('move', 'centred') or 'dx' not in guidance:
            self.reset()
            return quiet
        if key != self.key or (self.rows and now - self.rows[-1][0] > self.MAX_GAP):
            self.rows, self.key = [], key
        if self.rows and now <= self.rows[-1][0]:      # the same locate result seen again
            return self.read(guidance)
        self.rows = (self.rows + [(now, guidance['dx'], guidance['dy'], guidance['distance'])])[-self.KEEP:]
        return self.read(guidance)

    def read(self, guidance):
        tolerance = max(guidance.get('tolerance_px') or 0.0, 1.0)
        rows = self.rows
        if len(rows) < 3 or guidance['state'] == 'centred':
            return dict(state='', text='')
        distances = [row[3] for row in rows]
        ups = sum(b > a + 0.15 * tolerance for a, b in zip(distances, distances[1:]))
        downs = sum(b < a - 0.15 * tolerance for a, b in zip(distances, distances[1:]))
        steps = len(distances) - 1
        # Overshot: the goal used to lie on one side and now lies on the other, after the view got near it.
        before, now_ = np.array(rows[-3][1:3]), np.array(rows[-1][1:3])
        crossed = float(before @ now_) < 0 and min(distances[-3:]) <= 3 * tolerance and distances[-1] > tolerance
        if crossed:
            return dict(state='overshot', text='过头了，往回一点（目标已经在另一侧）')
        if ups >= max(2, steps - 1) and distances[-1] - distances[0] > tolerance:
            return dict(state='farther', text='越走越远：方向可能反了，试试反方向')
        speed = float(np.hypot(*(np.array(rows[-1][1:3]) - np.array(rows[-2][1:3])))) / max(rows[-1][0] - rows[-2][0], 1e-6)
        if downs >= max(2, steps - 1):
            if distances[-1] <= 3 * tolerance and speed * 0.5 > distances[-1]:
                return dict(state='slow', text='快到了，放慢，一小格一小格地转')
            return dict(state='closer', text='在靠近目标')
        return dict(state='', text='')


GOAL_BGR = dict(target=(255, 229, 0), **{'return': (129, 64, 255)})


def goal_arrow(position, goal, key, shape, guidance):
    """Where the goal lies in the live frame and whether an arrow is wanted (not when centred, lost or on another map)."""
    if (position is None or position.get('status') != 'located' or goal is None or guidance.get('state') != 'move'
            or goal['component_id'] != position['component_id']):
        return None
    x, y = to_frame_px(position, goal['xy_px'])
    height, width = shape[:2]
    return dict(key=key, point=[x, y], inside=bool(0 <= x < width and 0 <= y < height),
                um=guidance.get('um'), tolerance_px=guidance.get('tolerance_px'))


def draw_arrow(frame, arrow):
    """A copy of the live frame with an arrow from the middle toward the goal; at the border when the goal is outside.

    Display only: captures come from the camera's own frame, never from this copy."""
    if arrow is None:
        return frame
    out = frame.copy()
    height, width = out.shape[:2]
    centre = np.array([width / 2.0, height / 2.0])
    vector = np.array(arrow['point'], float) - centre
    distance = float(np.hypot(*vector))
    if distance < 1:
        return frame
    direction = vector / distance
    margin = 0.08 * min(width, height)
    if arrow['inside']:
        end = centre + direction * max(0.0, distance - 0.05 * width)
    else:
        reach = min((width / 2.0 - margin) / abs(direction[0]) if direction[0] else np.inf,
                    (height / 2.0 - margin) / abs(direction[1]) if direction[1] else np.inf)
        end = centre + direction * reach
    colour = GOAL_BGR.get(arrow['key'], (0, 255, 255))
    thickness = max(2, width // 320)
    start = centre + direction * 0.04 * width
    if float(np.hypot(*(end - start))) > 0.04 * width:
        cv2.arrowedLine(out, tuple(int(v) for v in start), tuple(int(v) for v in end), (0, 0, 0), thickness + 3,
                        cv2.LINE_AA, tipLength=0.2)
        cv2.arrowedLine(out, tuple(int(v) for v in start), tuple(int(v) for v in end), colour, thickness, cv2.LINE_AA,
                        tipLength=0.2)
        label = '%.0f um' % arrow['um'] if arrow.get('um') else '%.0f px' % (distance * 1.0)
        at = (int(min(max(end[0] + 8, 4), width - 90)), int(min(max(end[1] - 8, 16), height - 4)))
        scale = max(0.5, width / 1600.0)
        cv2.putText(out, label, at, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thickness + 2, cv2.LINE_AA)
        cv2.putText(out, label, at, cv2.FONT_HERSHEY_SIMPLEX, scale, colour, max(1, thickness - 1), cv2.LINE_AA)
    return out
