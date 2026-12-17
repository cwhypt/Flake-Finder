"""Replay two supplied target-microscope photos through the folder-inbox workflow without camera hardware."""
import argparse
from dataclasses import asdict
from pathlib import Path
import json
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flakeid.manual.acquisition import FolderInbox, capture_context, import_capture
from flakeid.manual.config import Settings
from flakeid.manual.images import read_image
from flakeid.manual.project import Project
from flakeid.manual.register import match_views


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('photos', type=Path, help='Directory containing wafer 2/10x 8 5 mono.jpg and 50x equivalent')
    parser.add_argument('-o', '--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if any(args.output.iterdir()):
        parser.error('Choose an empty output directory')
    folder = args.output / 'camera'
    folder.mkdir()
    project = Project.create(args.output / 'replay.json')
    now = [0.0]
    inbox = FolderInbox(folder, clock=lambda: now[0])
    imported = []
    target = None
    for objective, name in [('10x', '10x 8 5 mono.jpg'), ('50x', '50x 8 5 mono.jpg')]:
        shutil.copyfile(str(args.photos / 'wafer 2' / name), str(folder / name))
        context = capture_context(project, 'wafer 2 replay', objective, '10x', target['id'] if target else None)
        context['settings'] = asdict(Settings(objective=objective))
        inbox.poll(context)
        now[0] += 3
        entry = inbox.poll(context)[0]
        result = import_capture(project, entry)
        project = result['project']
        inbox.finish(entry)
        record = project.image(result['image_id'])
        imported.append(dict(name=name, image_id=record['id'], candidates=len(record['detection_proposals']), association=record.get('flake_association')))
        if objective == '10x':
            high = read_image(args.photos / 'wafer 2/50x 8 5 mono.jpg')
            proposal = match_views(read_image(project.asset(record['file'])), high, 5)['suggestions'][0]
            x, y, w, h = proposal['rect_px']
            ratio_x, ratio_y = w / high.shape[1], h / high.shape[0]
            target = project.add_region(record['id'], 'candidate', [round(x + 1228 * ratio_x), round(y + 690 * ratio_y), max(1, round(64 * ratio_x)), max(1, round(62 * ratio_y))])
            target.update(name='Replay: reference mono flake 2', status='agent_reference',
                          source='Existing reference box projected by exploratory image match; not validated layers')
            project.save()
    project.data['capture_run'] = dict(folder=str(folder.resolve()), exploration_objective='10x', queue=[])
    project.save()
    (args.output / 'replay-check.json').write_text(json.dumps(imported, indent=2), encoding='utf-8')
    print('Replay complete: one exploration photo, one detail photo with pending flake association. Open', project.path)


if __name__ == '__main__':
    main()
