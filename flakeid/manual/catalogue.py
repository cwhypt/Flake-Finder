"""Flake-centred result records with explicit source and review states."""
from copy import deepcopy
import math


def clean_json(value):
    if isinstance(value, dict):
        return {str(k): clean_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_json(v) for v in value]
    if hasattr(value, 'item'):
        value = value.item()
    return None if isinstance(value, float) and not math.isfinite(value) else value


def observations(target):
    return [dict(image_id=target['image_id'], roi=deepcopy(target['roi']), original_target_id=target['id'])] + deepcopy(target.get('merged_observations', []))


def position(project, target):
    nodes = project.data.get('local_map', {}).get('nodes', {})
    for observation in observations(target):
        image_id = observation['image_id']
        x, y, w, h = observation['roi']
        if image_id in nodes:
            node = nodes[image_id]
            return dict(component_id=node['component_id'], x_px=node['xy_px'][0]+x+w/2,
                        y_px=node['xy_px'][1]+y+h/2, image_id=image_id,
                        scope_objective=project.image(image_id)['settings']['objective'],
                        axes='relative image pixels; not stage coordinates', placement=node['status'])
    for observation in observations(target):
        high=project.image(observation['image_id'])
        x,y,w,h=observation['roi']
        link=next((r for r in project.data['links'] if r['high_id']==high['id'] and r['status'] in ('confirmed','manual')
                   and r['low_id'] in nodes),None)
        if link:
            node=nodes[link['low_id']]
            lx,ly,lw,lh=link['rect_px']
            return dict(component_id=node['component_id'],
                        x_px=node['xy_px'][0]+lx+(x+w/2)/high['width']*lw,
                        y_px=node['xy_px'][1]+ly+(y+h/2)/high['height']*lh,
                        image_id=link['low_id'],spatial_link_id=link['id'],
                        scope_objective=project.image(link['low_id'])['settings']['objective'],
                        axes='relative image pixels; not stage coordinates',placement=node['status'])
    return None


def preferred_photo(photos):
    """Index of the photograph shown first for a flake: a confirmed one, else the overview, else the first."""
    for wanted in ('confirmed', 'overview'):
        for index, photo in enumerate(photos):
            if photo['ownership'] == wanted:
                return index
    return 0


def browse(rows, state, key):
    """Keyboard browsing of the results, the original result viewer's keys (docs/scan_guide.md): the arrow keys go to the
    next / previous flake, L swaps the low-magnification view (the overview) and the high-magnification photograph of
    the flake, 1-9 pick the flake's nth photograph.  state is {'flake': index into rows, 'photo': index into that flake's
    photos}; returns the new state or None when the key does nothing.  The same rules as the exported viewer's
    navigate() (resultexport.NAVIGATION_JS), which the tests run on the same cases."""
    if not rows:
        return None
    flake, photos = state['flake'], rows[state['flake']]['photos']
    if key in ('ArrowRight', 'ArrowDown'):
        return dict(flake=flake + 1, photo=preferred_photo(rows[flake + 1]['photos'])) if flake + 1 < len(rows) else None
    if key in ('ArrowLeft', 'ArrowUp'):
        return dict(flake=flake - 1, photo=preferred_photo(rows[flake - 1]['photos'])) if flake > 0 else None
    if key in ('l', 'L'):
        low = next((i for i, p in enumerate(photos) if p['ownership'] == 'overview'), -1)
        high = next((i for i, p in enumerate(photos) if p['ownership'] not in ('overview', 'rejected')), -1)
        if low < 0 or high < 0:
            return None
        return dict(flake=flake, photo=low if state['photo'] == high else high)
    if len(key) == 1 and key in '123456789':
        return dict(flake=flake, photo=int(key) - 1) if int(key) <= len(photos) else None
    return None


def records(project):
    from .localmap import target_photos
    from .objectives import checklist
    result = []
    for target in project.data['candidates']:
        source = project.image(target['image_id'])
        group = source.get('sample_group', source.get('source_group', ''))
        photo_rows = []
        seen = set()
        for observation in observations(target):
            record = project.image(observation['image_id'])
            if record['id'] in seen:
                continue
            seen.add(record['id'])
            photo_rows.append(dict(image_id=record['id'], name=record['name'], objective=record['settings']['objective'],
                                   ownership='overview', quality=record.get('detail_review', {}).get('status', 'unreviewed')))
        for photo in target_photos(project, target['id']):
            record = project.image(photo['image_id'])
            if record['id'] in seen:
                continue
            seen.add(record['id'])
            photo_rows.append(dict(image_id=record['id'], name=record['name'], objective=record['settings']['objective'],
                                   ownership=photo['status'], quality=record.get('detail_review', {}).get('status', 'unreviewed')))
        # Never promote a pending/rejected association's quality to this flake.
        def eligible(photo):
            if photo['ownership']=='confirmed':
                return True
            if photo['ownership']!='overview' or photo['objective']!='50x':
                return False
            seed=project.image(photo['image_id']).get('detail_analysis',{}).get('regions',{}).get('seed',{})
            return any(o['image_id']==photo['image_id'] and o['roi'][0]<=seed.get('x',-1)<o['roi'][0]+o['roi'][2]
                       and o['roi'][1]<=seed.get('y',-1)<o['roi'][1]+o['roi'][3] for o in observations(target))
        usable = [(project.image(p['image_id']), p) for p in photo_rows if eligible(p)
                  and project.image(p['image_id']).get('detail_analysis', {}).get('found')
                  and p['quality'] not in ('retake', 'rejected')]
        usable.sort(key=lambda item: (item[1]['quality'] == 'accepted', item[0]['detail_analysis']['clean_um2']), reverse=True)
        best = usable[0][0] if usable else None
        report = best.get('detail_analysis') if best else None
        current_proposal = next((p for p in source.get('detection_proposals', [])
                                 if p.get('source') == 'rhombo' and [p[k] for k in ('bbox_x','bbox_y','bbox_w','bbox_h')] == target['roi']), None)
        low_layers = current_proposal.get('layers') if current_proposal else None
        layers = report['verdict']['layers'] if report else low_layers
        layer_source = '50x_experimental_path' if report and layers is not None else ('exploration_experimental_path' if low_layers is not None and not report else None)
        statuses = {p['quality'] for p in photo_rows if eligible(p)}
        quality = ('accepted' if best and best.get('detail_review', {}).get('status') == 'accepted' else
                   'review' if report else 'retake' if 'retake' in statuses else 'rejected' if 'rejected' in statuses else 'unreviewed')
        screening = deepcopy(current_proposal) if current_proposal else None
        result.append(dict(id=target['id'], name=target['name'], sample_group=group, source_image_id=source['id'],
                           simulation=bool(project.data.get('simulation')),
                           roi=deepcopy(target['roi']), observations=observations(target),
                           notes=target.get('notes', ''), decision=target.get('decision', 'undecided'),
                           photos=photo_rows, objectives=sorted({p['objective'] for p in photo_rows if p['ownership'] in ('overview','confirmed')}),
                           pending_count=sum(p['ownership']=='pending' for p in photo_rows), quality=quality,
                           layers=layers, layer_source=layer_source, layers_verified=False,
                           clean_um2=report['clean_um2'] if report else None,
                           score=report['verdict']['score'] if report else (screening['score'] if screening else None),
                           tier=report['verdict']['tier'] if report else None,
                           detail_image_id=best['id'] if best else None, screening=screening,
                           checklist=checklist(project,target['id']),position=position(project,target)))
    return result


def update_target(project, target_id, name, notes, decision):
    target = next((c for c in project.data['candidates'] if c['id']==target_id), None)
    if target is None or not isinstance(name, str) or not name.strip():
        raise ValueError('Choose a flake and provide a nonempty name')
    if decision not in ('undecided','keep','review','reject'):
        raise ValueError('Invalid flake decision')
    target.update(name=name.strip(), notes=str(notes), decision=decision)
    return target


def select(rows, text='', decision='all', quality='all', order='clean'):
    text = text.casefold().strip()
    result = [r for r in rows if (not text or text in ' '.join([r['name'],r['sample_group'],r['notes']]).casefold())
              and (decision=='all' or r['decision']==decision) and (quality=='all' or r['quality']==quality)]
    if order in ('clean','score','layers'):
        key = {'clean':'clean_um2','score':'score','layers':'layers'}[order]
        result.sort(key=lambda r: (r[key] is None, -(r[key] or 0), r['name'].casefold()))
    else:
        result.sort(key=lambda r:r['name'].casefold())
    return result
