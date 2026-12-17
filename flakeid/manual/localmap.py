"""Incremental translation maps, independent components and reviewable revisit evidence."""
from copy import deepcopy
from collections import OrderedDict
import hashlib
import json
import math

import cv2
import numpy as np

from .config import Settings
from .images import read_image
from .stitch import features, match_pair


def scope(record):
    return (record.get('sample_group', record.get('source_group', '')), record['settings']['objective'],
            record['width'], record['height'], record['settings'].get('pixel_um'))


def fingerprint(record):
    values = dict(scope=scope(record), sha256=record['sha256'], exclude=record.get('exclude_rois', []),
                  mask_file=record.get('mask_file'))
    if record.get('mask_sha256'):
        values['mask_sha256']=record['mask_sha256']
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode('utf-8')).hexdigest()


def state(project):
    return project.data.setdefault('local_map', dict(schema_version=1, nodes={}, observations={}))


def validate(project):
    data = project.data.get('local_map')
    if data is None:
        return
    if not isinstance(data, dict) or data.get('schema_version') != 1 or not isinstance(data.get('nodes'), dict) or not isinstance(data.get('observations'), dict):
        raise ValueError('Invalid local map format')
    nodes = data['nodes']
    for image_id, node in nodes.items():
        project.image(image_id)
        xy = node.get('xy_px')
        if not isinstance(xy, list) or len(xy) != 2 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 1e8 for v in xy):
            raise ValueError('Local map positions must be finite relative pixels')
        if node.get('status') not in ('anchor', 'automatic', 'manual', 'confirmed'):
            raise ValueError('Unknown local map placement state')
        seen = {image_id}
        current = node
        while current.get('reference_id'):
            parent = current['reference_id']
            if parent not in nodes or parent in seen:
                raise ValueError('Local map references contain a cycle or missing image')
            seen.add(parent)
            if nodes[parent]['component_id'] != node['component_id']:
                raise ValueError('Local map parent belongs to another component')
            if scope(project.image(parent)) != scope(project.image(image_id)):
                raise ValueError('Map reference has a different sample, objective, image size or pixel calibration')
            current = nodes[parent]
        if node['component_id'] not in nodes or current is not nodes[node['component_id']]:
            raise ValueError('Map component must be anchored at its reference root')


def descendants(nodes, image_id):
    result = {image_id}
    while True:
        expanded = result | {key for key, node in nodes.items() if node.get('reference_id') in result}
        if expanded == result:
            return result
        result = expanded


def reconcile(project):
    """Changed image settings invalidate a branch without assigning it a false position."""
    data = state(project)
    invalid = set()
    for image_id, node in data['nodes'].items():
        record = project.image(image_id)
        if node.get('fingerprint') != fingerprint(record):
            invalid |= descendants(data['nodes'], image_id)
    for image_id in invalid:
        data['nodes'].pop(image_id, None)
        data['observations'][image_id] = dict(status='stale', reason='Map scope or exclusion regions changed; locate again', matches=[])
    return invalid


def manual_place(project, image_id, reference_id=None, shift_px=None, correspondences=None):
    """Shift is origin(image)-origin(reference); corresponding points are (image_xy, reference_xy)."""
    reconcile(project)
    record = project.image(image_id)
    nodes = state(project)['nodes']
    branch = descendants(nodes, image_id)
    if reference_id:
        reference = project.image(reference_id)
        if reference_id not in nodes or reference_id in branch:
            raise ValueError('Reference must be a placed image outside the moved branch')
        if scope(record) != scope(reference):
            raise ValueError('Use a reference with the same sample, objective, resolution and pixel calibration')
        if correspondences is not None:
            points = np.asarray(correspondences, float)
            if points.ndim != 3 or points.shape[1:] != (2, 2) or len(points) < 1 or not np.isfinite(points).all():
                raise ValueError('Choose at least one pair of corresponding image/reference points')
            for own, ref in points:
                if not (0 <= own[0] < record['width'] and 0 <= own[1] < record['height'] and 0 <= ref[0] < reference['width'] and 0 <= ref[1] < reference['height']):
                    raise ValueError('Corresponding points must lie inside their images')
            offsets = points[:, 1] - points[:, 0]
            shift_px = np.median(offsets, axis=0).tolist()
            if np.max(np.linalg.norm(offsets - shift_px, axis=1)) > 5:
                raise ValueError('Point pairs disagree with a translation; verify them or camera orientation')
        offset = np.asarray(shift_px, float)
        if offset.shape != (2,) or not np.isfinite(offset).all():
            raise ValueError('Specify finite relative X Y offsets')
        position = np.asarray(nodes[reference_id]['xy_px']) + offset
        component = nodes[reference_id]['component_id']
    else:
        position, component = np.zeros(2), image_id
    if np.max(np.abs(position)) > 1e8:
        raise ValueError('Offset exceeds the map coordinate limit')
    previous = np.asarray(nodes.get(image_id, {}).get('xy_px', [0, 0]))
    delta = position - previous
    for child in branch - {image_id}:
        node = nodes[child]
        moved = np.asarray(node['xy_px']) + delta
        if np.max(np.abs(moved)) > 1e8:
            raise ValueError('Moved branch exceeds map coordinate limit')
    nodes[image_id] = dict(component_id=component, xy_px=position.tolist(), reference_id=reference_id,
                           status='manual' if reference_id else 'anchor', fingerprint=fingerprint(record))
    for child in branch - {image_id}:
        nodes[child].update(component_id=component, xy_px=(np.asarray(nodes[child]['xy_px']) + delta).tolist())
    state(project)['observations'][image_id] = dict(status='manual', reason='Placed by operator; no stage coordinates', matches=[],
                                                   correspondences=deepcopy(correspondences))
    validate(project)
    return nodes[image_id]


ROTATED_MIN_INLIERS = 25                 # a turned copy is only reported with this many consistent matches ...
ROTATED_MIN_RATIO = 0.5                  # ... making up at least this share of the mutual matches
ROTATED_SCALE = (0.9, 1.1)               # one objective: the scale stays near 1


def rotated_view(rejected, nodes, settings):
    """The best rotated-copy relation among the rejected pairs of a photo that could not be placed, or None.

    stitch.match_pair rejects a pair whose fit is a rotation (or scale change) instead of a translation.  A chip that was
    taken off and put back is turned by some angle: many matches then agree on one similarity transform.  This is only
    reported (translation-only maps cannot hold it); it is never used to place or join anything."""
    best = None
    for entry in rejected:
        found = entry.get('similarity')
        if not found or entry['reference_id'] not in nodes:
            continue
        if (found['inliers'] < max(ROTATED_MIN_INLIERS, 2 * settings.min_matches) or found['inlier_ratio'] < ROTATED_MIN_RATIO
                or not ROTATED_SCALE[0] <= found['scale'] <= ROTATED_SCALE[1]):
            continue
        if best is None or found['inliers'] > best['inliers']:
            best = dict(found, reference_id=entry['reference_id'], component_id=nodes[entry['reference_id']]['component_id'])
    return best


def rotated_text(observation):
    """Operator wording for a photo that looks like a turned copy of mapped ground (or None)."""
    found = (observation or {}).get('rotated_view')
    if not found:
        return None
    return ('这张照片像是已有区域旋转了约 %.1f° 后的同一处（芯片取下后重新放置？）。地图只支持平移，所以不会并入，已作为独立区域保留；'
            '不同区域的位置不可比较。' % abs(found['rotation_deg']))


class Locator:
    # A new photo is matched against the most recently placed `search_recent` references first (the operator moves a
    # little between photos), then against the placed neighbours of every reference that matched (their rectangles can
    # overlap the proposed position), until no new match appears.  Only when that finds nothing, or when the map has at
    # most `search_recent` references, or exhaustive=True, is every reference tried (the cost of one pair is ~0.2 s, so
    # trying all of them grows with the map).  A bridge to a far, independent component that the staged search does not
    # reach needs locate(..., exhaustive=True) (the retry of a photo in the UI).
    search_recent = 8
    search_other_regions = 2                                  # latest photos tried in each region that no match reached

    def __init__(self,disk_cache=True,cache_limit=128):
        from .featurecache import FeatureCache
        if type(cache_limit) is not int or cache_limit<1:
            raise ValueError('cache_limit must be a positive integer')
        self.cache = OrderedDict()
        self.cache_limit=cache_limit
        self.disk_cache=FeatureCache(disk_cache)
        self.memory_hits=0
        self.computed_features=0

    def descriptor(self, project, record):
        settings = Settings(**record['settings'])
        from .project import checksum
        mask_hash=checksum(project.asset(record['mask_file'])) if record.get('mask_file') else None
        key = (fingerprint(record), settings.match_max_size,mask_hash)
        if key in self.cache:
            self.memory_hits+=1
            self.cache.move_to_end(key)
            return self.cache[key]
        if key not in self.cache:
            cached=self.disk_cache.read(project,key,record['width'],record['height'])
            if cached is not None:
                self.cache[key]=cached
                if len(self.cache)>self.cache_limit:
                    self.cache.popitem(last=False)
                return cached
            image = read_image(project.asset(record['file']))
            points, descriptors = features(image, settings, record.get('exclude_rois'))
            self.computed_features+=1
            if record.get('mask_file') and len(points):
                mask = cv2.imdecode(np.fromfile(str(project.asset(record['mask_file'])), np.uint8), cv2.IMREAD_GRAYSCALE)
                if mask is None or mask.shape != image.shape[:2]:
                    raise ValueError('Invalid map image coverage mask')
                xy = np.rint(points).astype(int)
                xy[:, 0] = np.clip(xy[:, 0], 0, image.shape[1] - 1)
                xy[:, 1] = np.clip(xy[:, 1], 0, image.shape[0] - 1)
                keep = mask[xy[:, 1], xy[:, 0]] > 0
                points, descriptors = points[keep], descriptors[keep]
            self.cache[key] = (points, descriptors)
            self.disk_cache.write(project,key,self.cache[key])
            if len(self.cache) > self.cache_limit:
                self.cache.popitem(last=False)
        return self.cache[key]

    def locate(self, project, image_id, log=lambda message: None, retry=False, exhaustive=False):
        reconcile(project)
        record = project.image(image_id)
        data = state(project)
        nodes = data['nodes']
        if image_id in nodes and retry:
            if len(descendants(nodes, image_id)) > 1:
                raise ValueError('Other views depend on this placement; use manual positioning to move the branch')
            nodes.pop(image_id)
        if image_id in nodes:
            return dict(status='already_placed', node=deepcopy(nodes[image_id]), matches=[])
        references = [project.image(key) for key in nodes if scope(project.image(key)) == scope(record)]
        if not references:
            node = manual_place(project, image_id)
            observation = dict(status='new_component', reason='First image of this map scope', matches=[], node=deepcopy(node))
            data['observations'][image_id] = observation
            return observation
        own = self.descriptor(project, record)
        before=dict(memory_hits=self.memory_hits,computed=self.computed_features,**self.disk_cache.stats)
        settings = Settings(**record['settings'])
        matches, rejected = [], []
        checked = set()

        def try_references(batch):
            for ref in batch:
                if ref['id'] in checked:
                    continue
                checked.add(ref['id'])
                log('Locate against ' + ref['name'])
                result = match_pair(self.descriptor(project, ref), own,
                                    (ref['height'], ref['width'], 3), (record['height'], record['width'], 3), settings)
                entry = dict(reference_id=ref['id'], **result)
                if result['status'] == 'matched':
                    entry.update(component_id=nodes[ref['id']]['component_id'],
                                 proposed_xy=(np.array(nodes[ref['id']]['xy_px']) + result['shift_px']).tolist())
                    matches.append(entry)
                else:
                    rejected.append(entry)

        def neighbours_of(match):
            x, y = match['proposed_xy']
            return [r for r in references if r['id'] not in checked
                    and nodes[r['id']]['component_id'] == match['component_id']
                    and abs(nodes[r['id']]['xy_px'][0] - x) < max(r['width'], record['width'])
                    and abs(nodes[r['id']]['xy_px'][1] - y) < max(r['height'], record['height'])]

        if exhaustive or len(references) <= self.search_recent:
            search = 'all'
            try_references(references)
        else:
            search = 'recent+neighbours'
            try_references(references[-self.search_recent:])

            def expand(seen=0):                              # neighbours of every match, also of the new ones
                while seen < len(matches):
                    found = matches[seen]
                    seen += 1
                    try_references(neighbours_of(found))
            expand()
            # Independent regions on the map: the new photo may be the one that joins them, so the latest photos of every
            # region that no match reached are tried too (a few per region, not the whole region)
            per_region = {}
            for ref in references:
                per_region.setdefault(nodes[ref['id']]['component_id'], []).append(ref)
            if len(per_region) > 1:
                reached = {m['component_id'] for m in matches}
                for component, members in per_region.items():
                    if component not in reached:
                        try_references(members[-self.search_other_regions:])
                expand()
            if not matches:
                search = 'all'                               # nothing near: the photo may be elsewhere on the map
                try_references(references)
        matches.sort(key=lambda v: (-v['inliers'], v['residual_px']))
        observation = dict(status='unconnected', reason='No reliable overlapping view; keep as an independent region', matches=matches, rejected=rejected)
        after=dict(memory_hits=self.memory_hits,computed=self.computed_features,**self.disk_cache.stats)
        observation['feature_cache']={key:after[key]-before[key] for key in after}
        observation['references_checked']=len(checked)
        observation['references_total']=len(references)
        observation['search']=search
        if not matches:
            rotated = rotated_view(rejected, nodes, settings)
            if rotated:
                observation['rotated_view'] = rotated
                observation['reason'] += ('; it looks like the same area turned by %.1f degrees (chip taken off and put back?).'
                                          ' The map is translation-only, so it stays a separate region' % rotated['rotation_deg'])
        if matches:
            components = {m['component_id'] for m in matches}
            spread = float(np.max(np.linalg.norm(np.array([m['proposed_xy'] for m in matches]) - matches[0]['proposed_xy'], axis=1)))
            if len(components) > 1 or spread > max(5.0, settings.match_error_px * 2):
                observation.update(status='conflict', reason='Reference placements disagree or span independent maps; operator review required', disagreement_px=spread)
            else:
                best = matches[0]
                nodes[image_id] = dict(component_id=best['component_id'], xy_px=best['proposed_xy'], reference_id=best['reference_id'],
                                       status='automatic', fingerprint=fingerprint(record))
                distance = np.linalg.norm(np.array(best['shift_px']) / [record['width'], record['height']])
                observation.update(status='revisit' if distance < 0.08 else 'located',
                                   reason='Image-only translation; inspect overlap before trusting this placement',
                                   node=deepcopy(nodes[image_id]))
        data['observations'][image_id] = observation
        if image_id not in nodes:
            # A separate component can be inspected or manually joined later. Never invent an offset.
            nodes[image_id] = dict(component_id=image_id, xy_px=[0.0, 0.0], reference_id=None,
                                   status='anchor', fingerprint=fingerprint(record))
        validate(project)
        return observation


def target_photos(project, target_id):
    photos = {r['id']: dict(image_id=r['id'], name=r['name'], objective=r['settings']['objective'], status=r['flake_association']['status'])
              for r in project.data['images'] if r.get('flake_association', {}).get('target_id') == target_id}
    for link in project.data['links']:
        if link.get('candidate_id') == target_id and link['status'] in ('confirmed', 'manual'):
            record = project.image(link['high_id'])
            photos.setdefault(record['id'], dict(image_id=record['id'], name=record['name'], objective=record['settings']['objective'], status='confirmed'))
    return list(photos.values())


def preview(project, component_id, selected_id=None, max_side=1500):
    reconcile(project)
    nodes = state(project)['nodes']
    records = [project.image(key) for key, node in nodes.items() if node['component_id'] == component_id]
    if not records:
        raise ValueError('No images in this local map')
    low = np.min([nodes[r['id']]['xy_px'] for r in records], axis=0)
    high = np.max([np.array(nodes[r['id']]['xy_px']) + [r['width'], r['height']] for r in records], axis=0)
    factor = min(1.0, max_side / max(high - low))
    size = np.maximum(1, np.ceil((high - low) * factor).astype(int))
    canvas = np.full((int(size[1]), int(size[0]), 3), 30, np.uint8)
    weight = np.zeros(canvas.shape[:2], np.float32)
    coverage=np.zeros(canvas.shape[:2],np.uint32)
    tiles = []
    for record in records:
        node = nodes[record['id']]
        image = read_image(project.asset(record['file']))
        xy = np.rint((np.array(node['xy_px']) - low) * factor).astype(int)
        xy = np.clip(xy, 0, size - 1)
        wh = np.maximum(1, np.rint([record['width'] * factor, record['height'] * factor]).astype(int))
        wh = np.minimum(wh, size - xy)
        tile = cv2.resize(image, tuple(wh), interpolation=cv2.INTER_AREA)
        yy, xx = np.ogrid[:wh[1], :wh[0]]
        scores = np.minimum(np.minimum(xx + 1, wh[0] - xx), np.minimum(yy + 1, wh[1] - yy)).astype(np.float32)
        if record.get('mask_file'):
            mask = cv2.imdecode(np.fromfile(str(project.asset(record['mask_file'])), np.uint8), cv2.IMREAD_GRAYSCALE)
            if mask is None or mask.shape != image.shape[:2]:
                raise ValueError('Invalid map coverage mask')
            scores *= cv2.resize(mask, tuple(wh), interpolation=cv2.INTER_NEAREST) > 0
        x, y = xy
        coverage[y:y+wh[1],x:x+wh[0]]+=(scores>0).astype(np.uint32)
        roi = weight[y:y + wh[1], x:x + wh[0]]
        take = scores > roi
        canvas[y:y + wh[1], x:x + wh[0]][take] = tile[take]
        roi[take] = scores[take]
        tiles.append(dict(image_id=record['id'], rect_px=[int(x), int(y), int(wh[0]), int(wh[1])], status=node['status'],
                          selected=record['id']==selected_id))
    for tile in tiles:
        x, y, w, h = tile['rect_px']
        colour = (0, 255, 255) if tile['image_id'] == selected_id else (180, 140, 70)
        cv2.rectangle(canvas, (x, y), (x + w - 1, y + h - 1), colour, 2 if tile['image_id'] == selected_id else 1)
    fields = []                                    # where confirmed higher-magnification photos lie on these photos
    placed = {r['id'] for r in records}
    for link in project.data['links']:
        if link['status'] not in ('confirmed', 'manual') or link['low_id'] not in placed:
            continue
        lx, ly, lw, lh = link['rect_px']
        x, y = (np.array(nodes[link['low_id']]['xy_px']) + [lx, ly] - low) * factor
        field = [int(round(x)), int(round(y)), max(2, int(round(lw * factor))), max(2, int(round(lh * factor)))]
        fields.append(dict(image_id=link['high_id'], link_id=link['id'], rect_px=field,
                           objective=project.image(link['high_id'])['settings']['objective']))
        cv2.rectangle(canvas, (field[0], field[1]), (field[0] + field[2], field[1] + field[3]), (200, 60, 255), 1)
    markers = []
    for target in project.data['candidates']:
        from .catalogue import observations
        observed=next((o for o in observations(target) if o['image_id'] in {r['id'] for r in records}),None)
        x, y, w, h = observed['roi'] if observed else target['roi']
        source_id = observed['image_id'] if observed else target['image_id']
        local_centre = np.array([x + w / 2, y + h / 2])
        if source_id not in {r['id'] for r in records}:
            link = next((link for link in project.data['links'] if link['high_id'] == source_id and link['status'] in ('confirmed', 'manual') and link['low_id'] in {r['id'] for r in records}), None)
            if link is None:
                continue
            high_record = project.image(source_id)
            lx, ly, lw, lh = link['rect_px']
            local_centre = np.array([lx, ly]) + local_centre / [high_record['width'], high_record['height']] * [lw, lh]
            source_id = link['low_id']
        centre = (np.array(nodes[source_id]['xy_px']) + local_centre - low) * factor
        photos = target_photos(project, target['id'])
        confirmed = [p for p in photos if p['status'] == 'confirmed']
        colour = (60, 220, 60) if confirmed else (0, 180, 255)
        cv2.circle(canvas, tuple(np.rint(centre).astype(int)), 5, colour, -1)
        cv2.putText(canvas, target['name'][:35], tuple(np.rint(centre + [7, -5]).astype(int)), cv2.FONT_HERSHEY_SIMPLEX, .4, colour, 1)
        markers.append(dict(target_id=target['id'], position_px=centre.tolist(), photos=photos, reference_image_id=source_id))
    navigation = None
    active = project.data.get('active_capture_target')
    marker = next((m for m in markers if m['target_id'] == active), None)
    if marker and selected_id in nodes and nodes[selected_id]['component_id'] == component_id:
        selected = project.image(selected_id)
        target_position = np.array(marker['position_px']) / factor + low
        centre = np.array(nodes[selected_id]['xy_px']) + [selected['width']/2, selected['height']/2]
        delta = target_position - centre
        navigation = dict(target_id=active, offset_from_view_centre_px=delta.tolist(),
                          inside_current_view=bool(abs(delta[0]) <= selected['width']/2 and abs(delta[1]) <= selected['height']/2),
                          axes='Image +X is right, +Y is down; not stage travel directions')
    return dict(image=canvas, tiles=tiles, fields=fields, markers=markers, origin_px=low.tolist(), scale=factor, navigation=navigation,
                coverage=coverage,coverage_stats=dict(covered_preview_px=int((coverage>0).sum()),
                    overlap_preview_px=int((coverage>1).sum()),max_count=int(coverage.max()),
                    preview_scale=factor,interpretation='Acquired-image coverage at preview resolution, not focus/analysis quality'),
                component_id=component_id, coordinate_system='relative image pixels; no stage coordinates')


def coverage_overlay(result):
    """Colour acquisition count while preserving marker geometry at preview resolution."""
    counts=result['coverage']
    image=result['image'].copy()
    colors=np.zeros_like(image)
    colors[counts==1]=(110,170,70)
    colors[counts==2]=(20,210,240)
    colors[counts>=3]=(80,90,240)
    selected=counts>0
    image[selected]=np.uint8(.62*image[selected]+.38*colors[selected])
    for tile in result['tiles']:
        x,y,w,h=tile['rect_px']
        cv2.rectangle(image,(x,y),(x+w-1,y+h-1),(0,255,255) if tile.get('selected') else (170,150,90),2 if tile.get('selected') else 1)
    for field in result.get('fields', []):
        x,y,w,h=field['rect_px']
        cv2.rectangle(image,(x,y),(x+w,y+h),(200,60,255),1)
    for marker in result['markers']:
        cv2.circle(image,tuple(np.rint(marker['position_px']).astype(int)),6,(255,255,255),2)
    return image
