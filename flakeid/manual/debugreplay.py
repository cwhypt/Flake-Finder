"""Re-run the live locator on frames kept by debug mode, to tune the algorithm away from the microscope.

    python -m flakeid.manual.debugreplay <project>_debug/<session> [project.json]

The map used is the project as it is now (the photos placed so far), so frames taken early in a session can be
located against a larger map than the live view had; compare status, not exact inliers.
"""
from pathlib import Path
import json
import sys

from .images import read_image
from .liveposition import LivePositioner
from .project import Project


def read_events(session):
    rows = []
    for line in (Path(session) / 'events.jsonl').read_text(encoding='utf-8').splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass            # a half-written last line after a crash
    return rows


def replay(session, project_path=None, positioner=None):
    """Rows of dict(file, logged, replayed) for every kept frame that has a logged locate result."""
    session = Path(session)
    events = read_events(session)
    meta = json.loads((session / 'meta.json').read_text(encoding='utf-8'))
    project = Project.load(project_path or meta['project'])
    rows, positioners = [], {}
    for event in events:
        if event['kind'] != 'frame' or 'locate' not in event:
            continue
        key = (event['sample_group'], event['objective'])
        if positioner is None and key not in positioners:
            positioners[key] = LivePositioner(project, *key)
        found = (positioner or positioners[key]).locate(read_image(session / event['file']))
        rows.append(dict(file=event['file'], logged=event['locate'], replayed=found))
    return rows


def summary(rows):
    lines = []
    for row in rows:
        old, new = row['logged'], row['replayed']
        shift = ''
        if old.get('status') == new['status'] == 'located':
            shift = '  Δ(%.1f, %.1f) px' % (new['xy_px'][0] - old['xy_px'][0], new['xy_px'][1] - old['xy_px'][1])
        lines.append('%-34s logged %-8s replay %-8s inliers %s -> %s%s' % (
            row['file'], old.get('status'), new['status'], old.get('inliers'), new.get('inliers'), shift))
    return '\n'.join(lines)


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    print(summary(replay(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)))
