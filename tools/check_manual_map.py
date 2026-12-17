"""Check actual independent microscope views and synthetic overlapping crops separately."""
import argparse
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flakeid.manual.config import Settings
from flakeid.manual.images import read_image, write_image
from flakeid.manual.localmap import Locator, preview, state
from flakeid.manual.project import Project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('photos', type=Path)
    parser.add_argument('-o', '--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if any(args.output.iterdir()):
        parser.error('Choose an empty output directory')
    locator = Locator()
    actual = Project.create(args.output / 'actual-views.json')
    checks = []
    for path in sorted(args.photos.rglob('10x *')):
        if not path.is_file():
            continue
        record = actual.add_image(path, Settings(objective='10x'))
        record['sample_group'] = path.parent.name
        result = locator.locate(actual, record['id'])
        checks.append(dict(name=path.name, sample_group=record['sample_group'], **result))
        print('Actual:', path.parent.name, path.name, result['status'], flush=True)
    actual.save()
    for index, component in enumerate(dict.fromkeys(n['component_id'] for n in state(actual)['nodes'].values()), 1):
        result = preview(actual, component)
        write_image(args.output / ('actual-map-%02d.png' % index), result['image'])
    (args.output / 'actual-checks.json').write_text(json.dumps(checks, indent=2), encoding='utf-8')
    # This is explicitly a synthetic registration check, not proof of real scan coverage.
    image = read_image(args.photos / 'wafer 2/10x 8 5 mono.jpg')
    crops = args.output / 'synthetic-crops'
    crops.mkdir()
    synthetic = Project.create(args.output / 'synthetic-overlap.json')
    locator = Locator()
    expected = [[0, 0], [700, 0], [700, 500], [0, 500]]
    results = []
    for index, (x, y) in enumerate(expected):
        path = crops / ('tile-%d.png' % index)
        write_image(path, image[y:y+1300, x:x+1700])
        record = synthetic.add_image(path, Settings(objective='10x'))
        record['sample_group'] = 'SYNTHETIC crops from one existing image'
        report = locator.locate(synthetic, record['id'])
        if index == 0:
            synthetic.add_region(record['id'], 'candidate', [1000, 700, 80, 100])
        results.append(dict(image_id=record['id'], expected_xy_px=[x,y], **report))
        print('Synthetic:', index, report['status'], flush=True)
    synthetic.save()
    component = next(iter(state(synthetic)['nodes'].values()))['component_id']
    write_image(args.output / 'synthetic-preview.png', preview(synthetic, component)['image'])
    (args.output / 'synthetic-checks.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
    print('Open actual-views.json or synthetic-overlap.json; synthetic crops are not a real scan validation.')


if __name__ == '__main__':
    main()
