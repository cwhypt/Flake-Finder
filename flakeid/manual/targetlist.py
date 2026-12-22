"""The 50x target list of a finished 10x exploration: the original's "targets per cm2" rule on the stitched map.

The original scan program takes, per piece, ``targets_per_cm2 x area`` flakes (at least ``targets_min_piece``) from the
rhombohedral selection, largest clean core first (``flakeid.live.write_targets``, ``flakeid.scope.scan.targets_for_area``)
and images every one of them at 100x.  Here the 10x photographs are taken by hand, so the "piece" is the area the
stitched 10x photographs cover, and the same flake can appear in several overlapping photographs.

Nothing here scores, filters or re-ranks flakes: the proposals are the original screening's rows (``source='rhombo'``,
``core_um2``) and keep its ordering criterion (largest clean core first).  What this module adds is only bookkeeping that
a stitched map needs: one entry per flake (a flake seen in two photographs is listed once, from the photograph where its
clean core is larger), the covered area, and which entries already have a saved target.  Fewer qualifying flakes than the
count simply gives a shorter list: nothing is invented to reach a minimum.
"""
import math
from types import SimpleNamespace

import numpy as np

DENSITY_MIN, DENSITY_MAX, DENSITY_DEFAULT = 30, 100, 50
ORDERS = ('clean', 'path')
EXPLORATION = ('5x', '10x')
SAME_FLAKE_PAD_PX = 10          # a flake whose centre lies in another proposal's box (padded) is the same flake
MAX_GRID = 2000                 # cells along the longer side when the covered area is rasterised


def density(project):
    """Targets per cm2 asked for (30-100), the project's own value."""
    try:
        value = float(project.data.get('targets_per_cm2', DENSITY_DEFAULT))
    except (TypeError, ValueError):
        return float(DENSITY_DEFAULT)
    return min(DENSITY_MAX, max(DENSITY_MIN, value))


def set_density(project, value):
    value = float(value)
    if not math.isfinite(value) or not DENSITY_MIN <= value <= DENSITY_MAX:
        raise ValueError('每 cm² 目标数应为 %d–%d' % (DENSITY_MIN, DENSITY_MAX))
    project.data['targets_per_cm2'] = value
    return value


def order(project):
    value = project.data.get('target_order', 'clean')
    return value if value in ORDERS else 'clean'


def set_order(project, value):
    if value not in ORDERS:
        raise ValueError('unknown order: %s' % value)
    project.data['target_order'] = value


def exploration_records(project, group=None):
    rows = []
    for record in project.data['images']:
        if record['settings']['objective'] not in EXPLORATION:
            continue
        if group is not None and record.get('sample_group', record.get('source_group', '')) != group:
            continue
        rows.append(record)
    return rows


def _nodes(project):
    return project.data.get('local_map', {}).get('nodes', {})


def _place(project, record):
    """(component id, x, y) of the photograph in its local map; a photograph that is not placed is its own component."""
    node = _nodes(project).get(record['id'])
    if node:
        return node['component_id'], float(node['xy_px'][0]), float(node['xy_px'][1])
    return 'photo:' + record['id'], 0.0, 0.0


def covered_area_cm2(project, records):
    """Area covered by the photographs (their rectangles in the local map, overlaps counted once), in cm2; None when a
    photograph has no calibrated pixel size.  Invalid-coverage masks are not subtracted (a few % at most)."""
    groups = {}
    for record in records:
        px = record['settings'].get('pixel_um')
        if not px:
            return None
        component, x, y = _place(project, record)
        groups.setdefault(component, []).append((x * px, y * px, record['width'] * px, record['height'] * px))
    total_um2 = 0.0
    for rects in groups.values():
        rects = np.array(rects, float)
        low = rects[:, :2].min(axis=0)
        high = (rects[:, :2] + rects[:, 2:]).max(axis=0)
        cell = max((high - low).max() / MAX_GRID, 1e-6)
        grid = np.zeros((int(math.ceil((high[1] - low[1]) / cell)) + 1, int(math.ceil((high[0] - low[0]) / cell)) + 1), bool)
        for x, y, w, h in rects:
            x0, y0 = int(round((x - low[0]) / cell)), int(round((y - low[1]) / cell))
            x1, y1 = int(round((x + w - low[0]) / cell)), int(round((y + h - low[1]) / cell))
            grid[y0:y1, x0:x1] = True
        total_um2 += float(grid.sum()) * cell * cell
    return total_um2 / 1e8


def count_for_area(density_per_cm2, area_cm2):
    """The original's rule (flakeid.scope.scan.targets_for_area): density x area, at least targets_min_piece."""
    from ..scope.scan import targets_for_area
    settings = SimpleNamespace(targets_per_cm2=density_per_cm2, targets_min_piece=10, targets_max_piece=0)
    return targets_for_area(settings, area_cm2 * 100.0)


def _entries(project, records):
    entries = []
    for number, record in enumerate(records):
        component, ox, oy = _place(project, record)
        for proposal in record.get('detection_proposals', []):
            if proposal.get('source') != 'rhombo' or 'core_um2' not in proposal:
                continue
            x, y = ox + proposal['bbox_x'], oy + proposal['bbox_y']
            entries.append(dict(image_id=record['id'], photo=record['name'], photo_number=number, component=component,
                                box=(x, y, proposal['bbox_w'], proposal['bbox_h']),
                                centre=(x + proposal['bbox_w'] / 2.0, y + proposal['bbox_h'] / 2.0),
                                core_um2=float(proposal['core_um2']), rank=int(proposal.get('rank', 0)),
                                layers=proposal.get('layers'), score=proposal.get('score'),
                                flake_id=proposal.get('flake_id'), proposal=proposal))
    return entries


def _inside(point, box, pad=SAME_FLAKE_PAD_PX):
    x, y, w, h = box
    return x - pad <= point[0] <= x + w + pad and y - pad <= point[1] <= y + h + pad


def _same(a, b):
    return a['component'] == b['component'] and (_inside(a['centre'], b['box']) or _inside(b['centre'], a['box']))


def _saved(project, entry):
    """The saved target at this entry's flake, if any (same photograph and box, or the same place on the map)."""
    from .catalogue import observations, position
    for target in project.data['candidates']:
        for observation in observations(target):
            if observation['image_id'] == entry['image_id']:
                x, y, w, h = observation['roi']
                bx, by, bw = entry['proposal']['bbox_x'], entry['proposal']['bbox_y'], entry['proposal']['bbox_w']
                if abs(x - bx) <= SAME_FLAKE_PAD_PX and abs(y - by) <= SAME_FLAKE_PAD_PX and abs(w - bw) <= 2 * SAME_FLAKE_PAD_PX:
                    return target
        place = position(project, target)
        if place and place['component_id'] == entry['component'] and _inside((place['x_px'], place['y_px']), entry['box'], 0):
            return target
    return None


def _path_order(entries):
    """Nearest neighbour from the largest core, inside each local map: the same targets, a shorter walk by hand."""
    remaining = list(entries)
    result = []
    while remaining:
        current = max(remaining, key=lambda e: e['core_um2'])
        component = [e for e in remaining if e['component'] == current['component']]
        while component:
            result.append(current)
            component.remove(current)
            remaining.remove(current)
            if component:
                current = min(component, key=lambda e: math.hypot(e['centre'][0] - current['centre'][0],
                                                                  e['centre'][1] - current['centre'][1]))
    return result


def funnel_totals(records):
    """Sum of the per-photo screening funnels (``screening.screen``'s ``funnel``) of the photos that were screened."""
    total, photos, max_layers = {}, 0, None
    flags = {}
    for record in records:
        f = (record.get('screening_summary') or {}).get('funnel')
        if not f:
            continue
        photos += 1
        for key in ('terraces', 'excluded', 'below_window', 'above_window', 'in_window', 'core_too_small', 'passed', 'selected'):
            total[key] = total.get(key, 0) + int(f.get(key, 0))
        for flag, n in (f.get('excluded_flags') or {}).items():
            flags[flag] = flags.get(flag, 0) + int(n)
        if f.get('max_layers') is not None and (max_layers is None or f['max_layers'] > max_layers):
            max_layers = f['max_layers']
        total['window'], total['min_core_um2'] = f.get('window'), f.get('min_core_um2')
        total['best_core'] = max(total.get('best_core', 0.0), float(f.get('best_core_in_window_um2', 0.0)))
    if not photos:
        return None
    return dict(total, photos=photos, excluded_flags=flags, max_layers=max_layers)


def empty_reason(records):
    """Why no flake qualifies, in the original filters' own terms (counts only; nothing is relaxed or padded)."""
    f = funnel_totals(records)
    if not f:
        return '没有 rhombo 筛选的候选：需要材料 / 氧化层、已标定的 10× µm/px 并完成识别。'
    low, high = f['window']
    text = ('已筛选 %d 张 10× 照片，没有合格的 flake（不放宽阈值、不补足）。共 %d 个均匀区：被质量标记排除 %d，'
            '层数不在 %g–%g 层内 %d（其中少于 %g 层 %d），窗口内但干净核心小于 %g µm² 的 %d；最厚的估计层数 %s。'
            % (f['photos'], f['terraces'], f['excluded'], low, high, f['below_window'] + f['above_window'], low,
               f['below_window'], f['min_core_um2'], f['core_too_small'],
               '—' if f['max_layers'] is None else '%g' % f['max_layers']))
    if f['in_window']:
        text += ' 窗口内最大的干净核心 %.0f µm²。' % f['best_core']
    return text + ' 如需放宽，改 rhombo 配置的 window_layers / min_target_um2（见快速上手）。'


def plan(project, group=None, density_per_cm2=None, ordering=None):
    """The target list: dict(available, reason, area_cm2, density, wanted, qualifying, items, ...).

    ``items`` are in imaging order (``clean``: the original's, largest clean core first; ``path``: the same targets
    walked nearest-first inside each map).  Each item: image_id, photo, proposal, layers, core_um2, target (saved
    target id or None), photographed (a confirmed higher-magnification photo exists)."""
    from .localmap import target_photos, reconcile
    reconcile(project)
    density_per_cm2 = density(project) if density_per_cm2 is None else float(density_per_cm2)
    ordering = order(project) if ordering is None else ordering
    records = [r for r in exploration_records(project, group) if r.get('detection_proposals') is not None]
    base = dict(available=False, reason='', area_cm2=None, density=density_per_cm2, wanted=0, qualifying=0, unique=0,
                duplicates=0, items=[], photos=len(records), order=ordering)
    entries = _entries(project, records)
    if not records:
        return dict(base, reason='还没有低倍率照片。')
    if not entries:
        return dict(base, reason=empty_reason(records))
    area = covered_area_cm2(project, records)
    if area is None:
        return dict(base, reason='低倍率照片没有标定的 µm/px，无法计算面积；先标定物镜。', qualifying=len(entries))
    chosen = []
    for entry in sorted(entries, key=lambda e: (-e['core_um2'], e['rank'], e['photo_number'])):
        if not any(_same(entry, other) for other in chosen):
            chosen.append(entry)
    wanted = count_for_area(density_per_cm2, area)
    selected = chosen[:wanted]
    if ordering == 'path':
        selected = _path_order(selected)
    items = []
    for entry in selected:
        target = _saved(project, entry)
        photographed = bool(target) and any(p['status'] == 'confirmed' for p in target_photos(project, target['id']))
        items.append(dict(image_id=entry['image_id'], photo=entry['photo'], proposal=entry['proposal'],
                          layers=entry['layers'], core_um2=entry['core_um2'], score=entry['score'],
                          flake_id=entry['flake_id'], component=entry['component'], position=entry['centre'],
                          target=target['id'] if target else None, photographed=photographed))
    return dict(base, available=True, area_cm2=area, wanted=wanted, qualifying=len(chosen), unique=len(chosen),
                duplicates=len(entries) - len(chosen), items=items)


def summary(result):
    """One line for the window."""
    if not result['available']:
        return result['reason']
    done = sum(1 for i in result['items'] if i['photographed'])
    kept = sum(1 for i in result['items'] if i['target'])
    text = '面积 %.2f cm² × %g/cm² → %d 个目标' % (result['area_cm2'], result['density'], result['wanted'])
    if result['qualifying'] < result['wanted']:
        text += '（合格的 flake 只有 %d 个，不补足）' % result['qualifying']
    text += '；已保留 %d，已有确认的 50× 照片 %d' % (kept, done)
    if result['duplicates']:
        text += '；%d 个重叠视野里的重复已合并' % result['duplicates']
    return text
