"""Replay target-microscope 50x photos through the manual high-magnification adapter.

No physical calibration is inferred. --pixel-um is required to exercise the engine;
use only a measured value for quantitative work. Smoke-test reports are marked provisional.
"""
import argparse
from dataclasses import asdict
import html
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from flakeid.manual.analysis import analyze_record
from flakeid.manual.config import Settings
from flakeid.manual.images import read_image, write_image
from flakeid.manual.project import Project
from flakeid.manual.screening import set_sample_info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('photos', type=Path)
    parser.add_argument('-o', '--output', type=Path, required=True)
    parser.add_argument('--pixel-um', type=float, required=True)
    parser.add_argument('--seeds', type=Path, help='JSON mapping 50x photo filenames to original-pixel [x,y] seed points')
    args = parser.parse_args()
    settings = Settings(objective='50x', pixel_um=args.pixel_um).validate()
    paths = sorted(p for p in args.photos.rglob('*') if p.is_file() and p.name.lower().startswith('50x ')
                   and p.suffix.lower() in ('.jpg', '.jpeg', '.bmp', '.png', '.tif', '.tiff'))
    if not paths:
        parser.error('No 50x photographs found')
    seeds = json.loads(args.seeds.read_text(encoding='utf8')) if args.seeds else {}
    if not isinstance(seeds, dict) or set(seeds)-{p.name for p in paths}:
        parser.error('Seed file must map known 50x photo filenames to [x,y] points')
    if any(sum(p.name == name for p in paths) > 1 for name in seeds):
        parser.error('Seeded filenames must be unique in the input directory')
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('Output directory must be empty')
    args.output.mkdir(parents=True, exist_ok=True)
    project = Project.create(args.output/'project.json')
    reports, cards = [], []
    for index, path in enumerate(paths):
        record = project.add_image(path, settings)
        record['sample_group'] = path.parent.name
        set_sample_info(project, record['sample_group'], 'graphite', 285)
        if path.name in seeds:
            from flakeid.manual.review import set_seed
            set_seed(project, record['id'], seeds[path.name])
        result = analyze_record(project, record, read_image(path), settings)
        detail = record.get('detail_analysis')
        if detail:
            detail['calibration_status'] = 'provisional_cli_smoke_test_not_measured'
            detail['warnings'].append('CLI replay scale was supplied for a smoke test; physical areas are not validated.')
        report = dict(name=path.name, status=result['analysis_mode'],
                      warning=record.get('detail_warning'), detail=detail)
        reports.append(report)
        write_image(args.output/('%02d-overlay.jpg' % index), result['overlay'])
        if 'detail' in result:
            write_image(args.output/('%02d-enhanced.jpg' % index), result['detail']['enhanced'])
        cards.append('<h2>%s</h2><p>%s</p><img width="900" src="%02d-overlay.jpg">' %
                     (html.escape(path.name), html.escape(str(report['status'])), index))
        print('%s: %s%s' % (path.name, result['analysis_mode'], ' / '+record['detail_warning'] if record.get('detail_warning') else ''), flush=True)
    project.save()
    (args.output/'summary.json').write_text(json.dumps(reports, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    (args.output/'index.html').write_text('<meta charset="utf-8"><title>50x replay</title><h1>50x processed RGB replay</h1><p>Provisional scale: smoke test only. Not calibrated layer or area measurements.</p>' + ''.join(cards), encoding='utf-8')


if __name__ == '__main__':
    main()
