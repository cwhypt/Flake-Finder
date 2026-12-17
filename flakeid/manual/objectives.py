"""Per-flake capture checklist; it never pretends to move the physical objective."""
from .catalogue import observations
from .register import objective_magnification


SUPPORTED=('5x','10x','20x','50x')


def set_plan(project,labels):
    if not isinstance(labels,list) or not labels or len(set(labels))!=len(labels) or any(label not in SUPPORTED for label in labels):
        raise ValueError('Choose distinct objectives from 5x, 10x, 20x and 50x')
    project.data['objective_plan']=sorted(labels,key=objective_magnification)
    return project.data['objective_plan']


def checklist(project,target_id):
    from .localmap import target_photos
    target=next((c for c in project.data['candidates'] if c['id']==target_id),None)
    if target is None:
        return []
    overviews=[project.image(o['image_id']) for o in observations(target)]
    photos=target_photos(project,target_id)
    rows=[]
    for objective in project.data.get('objective_plan',['10x','50x']):
        source=[r for r in overviews if r['settings']['objective']==objective]
        good_source=[r for r in source if r.get('detail_review',{}).get('status') not in ('retake','rejected')]
        details=[project.image(p['image_id']) for p in photos if p['objective']==objective and p['status']=='confirmed']
        good=[r for r in details if r.get('detail_review',{}).get('status') not in ('retake','rejected')]
        pending=[p for p in photos if p['objective']==objective and p['status']=='pending']
        if good_source or good:
            state='captured'
        elif pending:
            state='pending'
        elif details or source:
            state='retake'
        else:
            state='missing'
        rows.append(dict(objective=objective,state=state,confirmed_image_ids=[r['id'] for r in good_source+good],
                         pending_image_ids=[r['image_id'] for r in pending],
                         meaning='Photo coverage/ownership only; does not verify layers or stage position'))
    return rows


def next_objective(project,target_id,exploration='10x'):
    return next((r['objective'] for r in checklist(project,target_id) if r['state'] in ('missing','retake')
                 and objective_magnification(r['objective'])>=objective_magnification(exploration)),None)
