"""Human-confirmed target identity merges, independent of image placement."""
from copy import deepcopy
import hashlib
import json
import math
import time
import uuid

from .catalogue import observations


def canonical(project, target_id):
    seen=set()
    aliases=project.data.get('target_aliases',{})
    while target_id in aliases:
        if target_id in seen:
            raise ValueError('Target alias cycle')
        seen.add(target_id)
        target_id=aliases[target_id]
    return target_id


def suggestions(project, min_overlap=.35):
    from .localmap import reconcile, scope
    reconcile(project)
    nodes=project.data.get('local_map',{}).get('nodes',{})
    targets=project.data['candidates']
    result=[]
    for i,a in enumerate(targets):
        for b in targets[i+1:]:
            best=None
            for oa in observations(a):
                for ob in observations(b):
                    if oa['image_id']==ob['image_id']:
                        continue
                    na,nb=nodes.get(oa['image_id']),nodes.get(ob['image_id'])
                    if not na or not nb or na['component_id']!=nb['component_id']:
                        continue
                    if scope(project.image(oa['image_id']))!=scope(project.image(ob['image_id'])):
                        continue
                    ax,ay,aw,ah=oa['roi']; bx,by,bw,bh=ob['roi']
                    ax+=na['xy_px'][0]; ay+=na['xy_px'][1]
                    bx+=nb['xy_px'][0]; by+=nb['xy_px'][1]
                    intersection=max(0,min(ax+aw,bx+bw)-max(ax,bx))*max(0,min(ay+ah,by+bh)-max(ay,by))
                    overlap=intersection/max(1,min(aw*ah,bw*bh))
                    distance=math.hypot(ax+aw/2-bx-bw/2,ay+ah/2-by-bh/2)
                    if overlap>=min_overlap and (best is None or overlap>best['overlap_fraction']):
                        best=dict(a=a['id'],b=b['id'],overlap_fraction=overlap,distance_px=distance,
                                  component_id=na['component_id'],reason='Overlapping target rectangles in the same local-map component; inspect morphology before merging')
            if best:
                result.append(best)
    return sorted(result,key=lambda r:-r['overlap_fraction'])


def merge_state(project):
    return deepcopy(dict(candidates=project.data['candidates'],links=project.data['links'],
                         associations={r['id']:r.get('flake_association') for r in project.data['images']},
                         aliases=project.data.get('target_aliases',{}),active=project.data.get('active_capture_target')))


def signature(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False).encode('utf8')).hexdigest()


def merge(project, primary_id, duplicate_id):
    primary_id,duplicate_id=canonical(project,primary_id),canonical(project,duplicate_id)
    if primary_id==duplicate_id:
        raise ValueError('Choose two different targets')
    primary=next((c for c in project.data['candidates'] if c['id']==primary_id),None)
    duplicate=next((c for c in project.data['candidates'] if c['id']==duplicate_id),None)
    if not primary or not duplicate:
        raise ValueError('Target no longer exists')
    group=lambda c:project.image(c['image_id']).get('sample_group',project.image(c['image_id']).get('source_group',''))
    if group(primary)!=group(duplicate):
        raise ValueError('Targets belong to different samples')
    project.validate()
    before=merge_state(project)
    primary.setdefault('merged_observations',[]).extend(observations(duplicate))
    primary.setdefault('merged_target_snapshots',[]).append(deepcopy(duplicate))
    project.data['candidates']=[c for c in project.data['candidates'] if c['id']!=duplicate_id]
    project.data.setdefault('target_aliases',{})[duplicate_id]=primary_id
    for record in project.data['images']:
        association=record.get('flake_association')
        if association and association['target_id']==duplicate_id:
            association['target_id']=primary_id
    for link in project.data['links']:
        if link.get('candidate_id')==duplicate_id:
            link['candidate_id']=primary_id
            # Spatial link stays tied to its original observation; canonical
            # target may live on a different overview photo.
            link['original_candidate_id']=duplicate_id
    if project.data.get('active_capture_target')==duplicate_id:
        project.data['active_capture_target']=primary_id
    operation=dict(id=uuid.uuid4().hex,primary_id=primary_id,duplicate_id=duplicate_id,at=time.time(),
                   before=before,after_signature=signature(merge_state(project)),undone=False)
    project.data.setdefault('target_merges',[]).append(operation)
    project.validate()
    return operation


def undo(project):
    operation=next((r for r in reversed(project.data.get('target_merges',[])) if not r['undone']),None)
    if operation is None:
        raise ValueError('No merge available to undo')
    if signature(merge_state(project))!=operation['after_signature']:
        raise ValueError('Target/association/link state changed after this merge; undo would overwrite newer edits')
    before=operation['before']
    project.data['candidates']=deepcopy(before['candidates'])
    project.data['links']=deepcopy(before['links'])
    project.data['target_aliases']=deepcopy(before['aliases'])
    for record in project.data['images']:
        association=before['associations'].get(record['id'])
        if association is None:
            record.pop('flake_association',None)
        else:
            record['flake_association']=deepcopy(association)
    if before['active'] is None:
        project.data.pop('active_capture_target',None)
    else:
        project.data['active_capture_target']=before['active']
    operation['undone']=True
    operation['undone_at']=time.time()
    project.validate()
    return operation
