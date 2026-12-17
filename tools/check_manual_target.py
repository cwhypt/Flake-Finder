"""Build a portable review project and run v2 checks on the supplied target-microscope photographs.

python tools/check_manual_target.py "testing images/target-microscope/RHO G 11.12" -o results/manual-v2-demo
No reference layer is treated as ground truth and no suggested link is auto-confirmed.
"""
import argparse
from dataclasses import asdict
from pathlib import Path
import csv
import json
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flakeid.manual.config import Settings
from flakeid.manual.contrast import detect, measure_regions
from flakeid.manual.images import read_image, write_image
from flakeid.manual.project import Project
from flakeid.manual.register import project_search


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('photos', type=Path)
    parser.add_argument('-o', '--output', type=Path, required=True)
    args = parser.parse_args()
    if not args.photos.is_dir():
        parser.error('Photo directory does not exist')
    args.output.mkdir(parents=True, exist_ok=True)
    if any(args.output.iterdir()):
        parser.error('Choose an empty output directory')
    photos = sorted(p for p in args.photos.rglob('*') if p.suffix.lower() in ('.jpg', '.jpeg', '.bmp', '.png'))
    project = Project.create(args.output / 'target-microscope.json')
    names = {}
    for path in photos:
        objective = path.name.split()[0]
        if objective not in ('10x', '50x'):
            continue
        record = project.add_image(path, Settings(objective=objective))
        record['source_group'] = path.parent.relative_to(args.photos).as_posix()
        names[path.stem] = record
    reference_path = Path(__file__).resolve().parents[1] / 'docs/data/target-microscope-agent-reference.csv'
    with reference_path.open(encoding='utf-8') as stream:
        references = list(csv.DictReader(stream))
    unique = {}
    for row in references:
        unique.setdefault((row['image'], row['flake_id']), []).append(row)
    for (name, original_id), rows in unique.items():
        if name not in names:
            continue
        record = names[name]
        rect = [int(rows[0][key]) for key in ('bbox_x', 'bbox_y', 'bbox_w', 'bbox_h')]
        target = project.add_region(record['id'], 'candidate', rect)
        target.update(name=name + ' / reference ' + original_id, status='agent_reference', reference_rows=rows)
    mono = names.get('50x 8 5 mono')
    if mono:
        # Demonstration regions chosen visually for this image; user can edit/remove them.
        mono.update(substrate_rois=[[1500, 700, 80, 80], [1500, 1050, 80, 80], [1100, 700, 60, 60]],
                    exclude_rois=[[1950, 250, 120, 1150], [750, 1420, 1100, 100]],
                    measurement_rois=[[1300, 900, 30, 30], [1245, 715, 15, 15]],
                    region_provenance='Visually selected demonstration regions; inspect before interpreting contrast')
    project.save()
    metrics = []
    for name in sorted({row['image'] for row in references}):
        if name not in names:
            continue
        record = names[name]
        image = read_image(project.asset(record['file']))
        for variant, settings, regions in [
            ('auto80', Settings(objective='50x'), {}),
            ('auto250_low', Settings(objective='50x', background_sigma_px=250, min_contrast=.035), {}),
        ] + ([('manual_regions', Settings(**record['settings']), project.analysis_regions(record['id']))] if record['substrate_rois'] else []):
            start = time.perf_counter()
            result = detect(image, settings, **regions)
            elapsed = time.perf_counter() - start
            write_image(args.output / (name + '_' + variant + '.jpg'), result['overlay'])
            coverage = []
            for (stem, flake_id), rows in unique.items():
                if stem != name:
                    continue
                x, y, w, h = [int(rows[0][key]) for key in ('bbox_x', 'bbox_y', 'bbox_w', 'bbox_h')]
                coverage.append(dict(reference_id=flake_id, bbox_candidate_coverage=float((result['candidate_mask'][y:y + h, x:x + w] > 0).mean())))
            measures = measure_regions(result, record.get('measurement_rois', []))
            metrics.append(dict(image=name, variant=variant, seconds=elapsed, settings=asdict(settings), regions=regions,
                                noise_rgb=result['noise_rgb'], noise_floor=result['noise_floor'], threshold=result['threshold'],
                                candidate_count=len(result['candidates']), reference_boxes=coverage, measurements=measures))
            print('Contrast:', name, variant, '%.2fs' % elapsed, 'threshold %.4f' % result['threshold'], flush=True)
    (args.output / 'contrast-checks.json').write_text(json.dumps(metrics, indent=2), encoding='utf-8')
    registrations = []
    for high in project.data['images']:
        if high['settings']['objective'] != '50x':
            continue
        low_ids = [r['id'] for r in project.data['images'] if r['settings']['objective'] == '10x' and r['source_group'] == high['source_group']]
        report = project_search(project, high['id'], low_ids, log=lambda line: print(line, flush=True))
        high['search_status'] = report['status']
        for suggestion in report['suggestions']:
            project.add_link(suggestion['low_id'], high['id'], suggestion['rect_px'], suggestion['ncc'], 'search')
        registrations.append(dict(high_name=high['name'], **report))
        print('Registration:', high['name'], report['status'], flush=True)
    project.save()
    (args.output / 'registration-checks.json').write_text(json.dumps(registrations, indent=2), encoding='utf-8')
    print('Open project:', project.path, flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
