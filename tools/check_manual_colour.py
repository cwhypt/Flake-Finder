"""Replay colour extraction on the existing unverified 1/2/3-layer references.

This builds a source-image-only experimental 50x profile, never an accuracy claim.
Physical scale is a required provisional input for exercising the colour pipeline.
"""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flakeid.manual import colourcal as CC
from flakeid.manual.config import Settings
from flakeid.manual.project import Project
from flakeid.manual.screening import set_sample_info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('photos', type=Path)
    parser.add_argument('-o', '--output', type=Path, required=True)
    parser.add_argument('--pixel-um', type=float, required=True)
    args = parser.parse_args()
    settings = Settings(objective='50x', pixel_um=args.pixel_um).validate()
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('Output directory must be empty')
    args.output.mkdir(parents=True, exist_ok=True)
    project = Project.create(args.output/'project.json')
    project.data['camera_setup'] = 'target-microscope-provisional-colour-replay'
    records = {}
    for filename in ('50x 8 5 mono.jpg', '50x 2 9.bmp'):
        matches = list(args.photos.rglob(filename))
        if len(matches) != 1:
            parser.error('Need a unique photo: '+filename)
        path = matches[0]
        r = project.add_image(path, settings)
        r['sample_group'] = path.parent.name
        set_sample_info(project, r['sample_group'], 'graphite', 285)
        r['substrate_rois'] = [[1500,700,60,60]] if 'mono' in filename else [[1800,500,60,60]]
        records[filename] = r
    anchors = [('50x 8 5 mono.jpg', [1244,714,15,15], 1),
               ('50x 2 9.bmp', [576,320,15,15], 2),
               ('50x 2 9.bmp', [1078,774,15,15], 3)]
    for filename, roi, layers in anchors:
        s = CC.add_sample(project, records[filename]['id'], roi, layers, 'fit', False,
                          'User-provided other-agent reference; small interior demo ROI, unverified layer truth')
        print(filename, layers, s['contrast'], flush=True)
    scope = CC.scope(project, records['50x 2 9.bmp'])
    version = CC.build_version(project, scope, 'target-50x-unverified-demo', include_unverified=True)
    project.data['calibration_demo_warning'] = 'Pixel size is provisional; all layer labels are unverified other-agent references; no held-out accuracy validation.'
    project.save()
    CC.export_version(version, args.output/'experimental-calibration.json')
    report = dict(warning=project.data['calibration_demo_warning'], samples=CC.state(project)['samples'],
                  version=version, active=CC.state(project)['active'])
    (args.output/'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf8')
    print('Experimental source-only version generated but not activated. No held-out validation.', flush=True)


if __name__ == '__main__':
    main()
