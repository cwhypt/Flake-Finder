"""A synthetic project replay through the actual import/analyse/map pipeline."""
from dataclasses import asdict
from pathlib import Path

import cv2
import numpy as np

from .acquisition import capture_context,import_capture
from .config import Settings
from .images import write_image
from .localmap import Locator
from .project import Project
from .screening import set_sample_info


def scene():
    rng=np.random.default_rng(27)
    yy,xx=np.mgrid[:1100,:1500]
    illumination=1+.025*np.sin(xx/500)+.015*np.cos(yy/400)
    image=np.tile(np.array([140.,150.,160.]),(1100,1500,1))*illumination[...,None]
    image=np.clip(image+rng.normal(0,1,image.shape),0,255).astype(np.uint8)
    # Distinct scene texture permits overlap matching without coordinate metadata.
    for _ in range(180):
        x,y=rng.integers([25,25],[1470,1070])
        radius=int(rng.integers(2,8))
        cv2.circle(image,(int(x),int(y)),radius,(105,110,120),-1)
    cv2.fillPoly(image,[np.array([[595,405],[700,400],[725,490],[635,525],[580,475]])],(105,115,125))
    cv2.fillPoly(image,[np.array([[1050,670],[1140,660],[1175,740],[1080,780],[1030,730]])],(85,100,115))
    cv2.line(image,(615,435),(690,470),(80,90,100),2)
    return image


def create(directory,log=lambda message:None):
    directory=Path(directory).resolve()
    if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
        raise ValueError('Demo directory must be empty')
    directory.mkdir(parents=True,exist_ok=True)
    inputs=directory/'synthetic_inputs'
    inputs.mkdir()
    project=Project.create(directory/'demo.json')
    project.data.update(simulation=True,objective_plan=['10x','50x'],
                        simulation_warning='Synthetic geometry and arbitrary units only; do not use these calibrations for a real microscope.',
                        camera_setup='SYNTHETIC-DEMO-ONLY')
    set_sample_info(project,'DEMO','graphite',285,screening='off')
    locator=Locator()
    base=scene()
    first_id=None
    def ingest(image,name,objective,target=None):
        nonlocal project
        path=inputs/name
        write_image(path,image)
        settings=Settings(objective=objective,pixel_um=1. if objective=='10x' else .2)
        context=capture_context(project,'DEMO',objective,'10x',target)
        context['settings']=asdict(settings)
        stat=path.stat()
        result=import_capture(project,dict(path=str(path),signature=(stat.st_size,stat.st_mtime_ns),context=context),locator)
        project=result['project']
        record=project.image(result['image_id'])
        record['synthetic']=True
        if record.get('detail_analysis'):
            record['detail_analysis']['warnings'].append(project.data['simulation_warning'])
            record['detail_analysis']['calibration_status']='synthetic_arbitrary_units'
        log('演示收图：'+name)
        return record['id']
    for number,(x,y) in enumerate(((0,0),(400,0),(400,300)),1):
        key=ingest(base[y:y+650,x:x+900],'10x demo-%d.png'%number,'10x')
        if first_id is None:
            first_id=key
    target=project.add_region(first_id,'candidate',[575,395,155,140])
    target.update(name='DEMO Flake 1',notes='Synthetic tutorial target; not a real sample or layer reference.')
    # A nominal 5:1 objective ratio is part of this generated scene, never a
    # substitute for the user's real microscope calibration.
    detail=cv2.resize(base[385:545,560:760],(1000,800),interpolation=cv2.INTER_CUBIC)
    high_id=ingest(detail,'50x demo-detail.png','50x',target['id'])
    project.data['demo_start_image_id']=first_id
    project.data['demo_detail_image_id']=high_id
    project.data['demo_target_id']=target['id']
    project.data['active_capture_target']=target['id']
    project.data['demo_steps']=['查看 10× 并识别候选','选用 DEMO Flake 1','选择待确认的 50× 照片并并排复核',
                                '确认照片归属和质量','查看地图与覆盖次数','打开 Flake 结果库并导出']
    project.save()
    return project
