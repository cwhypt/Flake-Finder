"""The operator's keep / review / reject decisions as labels for the original's learned "worth imaging" scorer.

``tools/fit_scorer.py`` fits ``flakeid/scorer.py``'s logistic model to labelled terraces (``labels_joined.json``: one
``{"item": {"scan", "x", "y"}, "label": {"verdict", "tags"}}`` per crop, x / y in um on the scan).  The original labelled
10x scans in a labelling page; here the labels are the decisions already made in the results library:

    keep -> useful,  review -> maybe,  reject -> bad;  undecided flakes are left out.

Each label points at the flake's low-magnification photo (the scorer reads what the 10x pipeline sees) and needs the
sample's material and oxide and that photo's calibrated um/px, so flakes without them are skipped and counted.  The
output folder holds copies of the photos, ``labels_joined.json`` and ``scans.json`` (material / oxide / um per px per
photo) for ``python tools/fit_scorer.py --labels .../labels_joined.json --images .../images --scans .../scans.json``.
The original used ~400 labelled crops; a few dozen cannot fit anything meaningful, so nothing here fits or enables a scorer.
"""
from pathlib import Path
import json
import re
import shutil

from .catalogue import records
from .project import checksum

VERDICTS = {'keep': 'useful', 'review': 'maybe', 'reject': 'bad'}


def stem_of(record):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', Path(record['name']).stem)[:60] + '_' + record['id'][:8]


def export_labels(project, output):
    """Write the label set to an empty folder; returns dict(labels, scans, skipped={reason: count}, directory)."""
    output = Path(output).resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError('Label export directory must be empty')
    labels, scans, skipped, copied = [], {}, {}, {}

    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1
    for row in records(project):
        verdict = VERDICTS.get(row['decision'])
        if verdict is None:
            continue
        source = project.image(row['source_image_id'])
        info = project.data.get('sample_info', {}).get(row['sample_group'], {})
        pixel_um = source['settings'].get('pixel_um')
        if project.data.get('simulation'):
            skip('simulated project')
            continue
        if not info.get('material') or not info.get('oxide_nm'):
            skip('sample material or oxide not set')
            continue
        if not pixel_um:
            skip('no calibrated um per pixel for the low-magnification photo')
            continue
        shown = row['screening'] or {}
        if 'target_x_px' in shown and 'target_y_px' in shown:
            x_px, y_px = shown['target_x_px'], shown['target_y_px']
        else:
            x, y, w, h = row['roi']
            x_px, y_px = x + w / 2.0, y + h / 2.0
        stem = stem_of(source)
        if stem not in scans:
            scans[stem] = dict(material=info['material'], oxide_nm=info['oxide_nm'], pixel_um=pixel_um,
                               source_photo=source['name'], sha256=source['sha256'])
            copied[stem] = project.asset(source['file'])
        labels.append(dict(item=dict(scan=stem, x=round(x_px * pixel_um, 3), y=round(y_px * pixel_um, 3),
                                     name=row['name'], target_id=row['id']),
                           label=dict(verdict=verdict, tags=[], decision=row['decision'], notes=row['notes'])))
    if not labels:
        raise ValueError('No decided flakes with a calibrated low-magnification photo to export: ' +
                         (', '.join('%s (%d)' % item for item in sorted(skipped.items())) or 'make keep / review / reject decisions first'))
    (output / 'images').mkdir(parents=True)
    for stem, source in copied.items():
        target = output / 'images' / (stem + source.suffix.lower())
        shutil.copyfile(str(source), str(target))
        if checksum(target) != scans[stem]['sha256']:
            raise ValueError('Copied photograph checksum mismatch')
        scans[stem]['file'] = target.name
    (output / 'labels_joined.json').write_text(json.dumps(labels, indent=1), encoding='utf-8')
    (output / 'scans.json').write_text(json.dumps(scans, indent=1), encoding='utf-8')
    return dict(labels=len(labels), scans=len(scans), skipped=skipped, directory=str(output))
