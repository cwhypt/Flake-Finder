"""Reproduce conservative terrace proposals and an in-sample, unverified colour-reference experiment."""
import argparse
from dataclasses import asdict
from pathlib import Path
import json
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flakeid.manual.config import Settings
from flakeid.manual.contrast import detect
from flakeid.manual.images import read_image
from flakeid.manual.layers import LayerModel
from flakeid.manual.project import Project
from flakeid.manual.terraces import analyze, export


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('-o', '--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if any(args.output.iterdir()):
        parser.error('Choose an empty output directory')
    project = Project.load(args.project)
    results = []
    for record in project.data['images']:
        targets = [t for t in project.data['candidates'] if t['image_id'] == record['id'] and t.get('reference_rows')]
        if not targets:
            continue
        image = read_image(project.asset(record['file']))
        settings = Settings(**record['settings'])
        detection = detect(image, settings, **project.analysis_regions(record['id']))
        for target in targets:
            start = time.perf_counter()
            result = analyze(image, detection, settings, target['roi'], target['id'])
            report = result['report']
            report.update(image_name=record['name'], image_id=record['id'], image_sha256=record['sha256'],
                          settings=asdict(settings), substrate_rois=record['substrate_rois'], exclude_rois=record['exclude_rois'],
                          background_method=detection['background_method'], effective_threshold=detection['threshold'],
                          reference_name=target['name'], seconds=time.perf_counter() - start)
            export(result, args.output / target['id'][:12])
            target['terrace_analysis'] = report
            results.append(report)
            print(target['name'], len(report['terraces']), 'proposals', flush=True)
    # Only high-purity references, and only within these exact review images.
    # The chosen per-target largest interior is visible in the exported overlay for manual inspection.
    anchors = []
    hashes = set()
    for level, stem, flake in [(1, '50x 8 5 mono', '2'), (2, '50x 2 9', '11'), (3, '50x 2 9', '9')]:
        target = next((t for t in project.data['candidates'] if any(r['image'] == stem and r['flake_id'] == flake for r in t.get('reference_rows', []))), None)
        if target is None or not target.get('terrace_analysis', {}).get('terraces'):
            continue
        row = max(target['terrace_analysis']['terraces'], key=lambda r: r['area_px'])
        hashes.add(project.image(target['image_id'])['sha256'])
        anchors.append(dict(layers=level, contrast_rgb=row['contrast_rgb'], reference_target_id=target['id'],
                            reference_terrace_id=row['terrace_id']))
    model = None
    if len(anchors) >= 2:
        data = dict(schema_version=1, objective='50x', source='other_agent_unverified', max_residual=.04,
                    scope_image_hashes=sorted(hashes), anchors=anchors,
                    notes='In-sample colour consistency demonstration only, not validation. No extrapolation. No 4L anchor because its reference is mixed.')
        model = LayerModel(data)
        (args.output / 'experimental-layer-reference.json').write_text(json.dumps(data, indent=2), encoding='utf-8')
        for report in results:
            for row in report['terraces']:
                row['experimental_reference_check'] = model.estimate(row['contrast_rgb'], '50x', report['image_sha256'])
    (args.output / 'summary.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
    project.save()
    print('Saved terrace boundaries in project. Experimental model is available separately and is not enabled automatically.', flush=True)


if __name__ == '__main__':
    main()
