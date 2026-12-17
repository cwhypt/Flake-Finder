"""Re-run the live locator on frames kept by debug mode, and compare parameter settings, away from the microscope.

    python -m flakeid.manual.debugreplay SESSION [--project project.json] [--sweep NAME=V1,V2,...]... [--report out.md]

Each --sweep changes one Settings field at a time (min_matches, match_error_px, min_overlap, match_max_size, ...) against
the unchanged baseline and prints a comparison table.  Two kinds of reference are used:
  * the live result logged at the time (status, inliers, position), and
  * for frames kept at a capture: where the stitched map finally placed that photo.  That photo is left out of the
    references while replaying its own frame, so the error is a real measure of how well the live locator agrees with
    the stitching, not a self-match.
The map is the project as it is now, so early frames may be located against more photos than the live view had.
"""
from pathlib import Path
import argparse
import json
import sys

import numpy as np

from .config import Settings
from .images import read_image
from .liveposition import LivePositioner
from .localmap import state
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


def frame_jobs(session, project):
    """Kept frames that can be located: dict(file, reason, group, objective, logged, exclude, truth)."""
    events = read_events(session)
    captured = {e['path']: e['image_id'] for e in events if e['kind'] == 'capture_result' and e.get('image_id')}
    nodes = state(project)['nodes']
    context, jobs = None, []
    for event in events:
        if event['kind'] == 'window_open':
            context = event.get('context') or {}
        if event['kind'] != 'frame':
            continue
        group = event.get('sample_group') or (context or {}).get('sample_group')
        objective = event.get('objective') or (context or {}).get('objective')
        if not group or not objective or (context or {}).get('mode') == 'detail' and 'objective' not in event:
            continue
        image_id = captured.get(event.get('path'))
        truth = None
        if image_id in nodes:
            truth = dict(component_id=nodes[image_id]['component_id'], xy_px=nodes[image_id]['xy_px'])
        jobs.append(dict(file=event['file'], reason=event.get('reason'), group=group, objective=objective,
                         logged=event.get('locate'), exclude={image_id} if image_id else set(), truth=truth))
    return jobs


def replay(session, project_path=None, overrides=None, project=None, memo=None):
    """Rows of dict(file, reason, logged, replayed, truth) for every kept frame that can be located."""
    session = Path(session)
    if project is None:
        meta = json.loads((session / 'meta.json').read_text(encoding='utf-8'))
        project = Project.load(project_path or meta['project'])
    memo = {} if memo is None else memo
    positioners, rows = {}, []
    for job in frame_jobs(session, project):
        key = (job['group'], job['objective'])
        if key not in positioners:
            positioners[key] = LivePositioner(project, *key, overrides=overrides)
            positioners[key].memo = memo
        positioner = positioners[key]
        positioner.exclude = job['exclude']
        positioner.last = None if job['exclude'] else positioner.last
        found = positioner.locate(read_image(session / job['file']), key=job['file'])
        rows.append(dict(file=job['file'], reason=job['reason'], logged=job['logged'], replayed=found, truth=job['truth']))
    return rows


def metrics(rows, baseline=None):
    located = [r for r in rows if r['replayed']['status'] == 'located']
    out = dict(frames=len(rows), located=len(located))
    out['located_rate'] = len(located) / float(len(rows)) if rows else 0.0
    logged = [r for r in rows if r['logged']]
    out['agree_logged'] = sum(r['logged']['status'] == r['replayed']['status'] for r in logged)
    out['logged'] = len(logged)
    out['mean_inliers'] = float(np.mean([r['replayed']['inliers'] for r in located])) if located else None
    times = [r['replayed']['total_ms'] for r in rows if 'total_ms' in r['replayed']]
    out['mean_ms'] = float(np.mean(times)) if times else None
    out['max_ms'] = float(np.max(times)) if times else None
    truth = [r for r in rows if r['truth']]
    errors = [float(np.hypot(*(np.array(r['replayed']['xy_px']) - r['truth']['xy_px']))) for r in truth
              if r['replayed']['status'] == 'located' and r['replayed']['component_id'] == r['truth']['component_id']]
    out['truth_frames'] = len(truth)
    out['truth_found'] = len(errors)
    out['truth_median_px'] = float(np.median(errors)) if errors else None
    out['truth_max_px'] = float(np.max(errors)) if errors else None
    if baseline is not None:
        shifts = [float(np.hypot(*(np.array(a['replayed']['xy_px']) - b['replayed']['xy_px'])))
                  for a, b in zip(rows, baseline)
                  if a['replayed']['status'] == b['replayed']['status'] == 'located'
                  and a['replayed']['component_id'] == b['replayed']['component_id']]
        out['changed_status'] = sum(a['replayed']['status'] != b['replayed']['status'] for a, b in zip(rows, baseline))
        out['max_shift_vs_baseline_px'] = float(np.max(shifts)) if shifts else None
    return out


def sweep(session, sweeps, project_path=None):
    """Baseline plus one run per value of each swept field.  sweeps: {field: [values]}."""
    session = Path(session)
    meta = json.loads((session / 'meta.json').read_text(encoding='utf-8'))
    project = Project.load(project_path or meta['project'])
    memo = {}
    known = set(Settings().__dataclass_fields__)
    results = []
    plan = [('baseline', {})] + [('%s=%s' % (name, value), {name: value}) for name, values in sweeps.items() for value in values]
    baseline = None
    for label, overrides in plan:
        unknown = set(overrides) - known
        if unknown:
            raise ValueError('unknown setting: ' + ', '.join(sorted(unknown)))
        rows = replay(session, project=project, overrides=overrides, memo=memo)
        if baseline is None:
            baseline = rows
        results.append(dict(label=label, overrides=overrides, rows=rows, metrics=metrics(rows, baseline)))
    return results


def fmt(value, spec='%.1f'):
    return '-' if value is None else spec % value


def report(results):
    lines = ['| setting | located | agree with log | truth found | median err px | max err px | mean ms | changed vs baseline |',
             '|---|---|---|---|---|---|---|---|']
    for item in results:
        m = item['metrics']
        lines.append('| %s | %d/%d | %d/%d | %d/%d | %s | %s | %s | %s |' % (
            item['label'], m['located'], m['frames'], m['agree_logged'], m['logged'], m['truth_found'], m['truth_frames'],
            fmt(m['truth_median_px']), fmt(m['truth_max_px']), fmt(m['mean_ms'], '%.0f'),
            '-' if 'changed_status' not in m else '%d status, max %s px' % (m['changed_status'], fmt(m['max_shift_vs_baseline_px']))))
    return '\n'.join(lines)


def summary(rows):
    lines = []
    for row in rows:
        old, new = row['logged'] or {}, row['replayed']
        shift = ''
        if old.get('status') == new['status'] == 'located':
            shift = '  Δ(%.1f, %.1f) px' % (new['xy_px'][0] - old['xy_px'][0], new['xy_px'][1] - old['xy_px'][1])
        lines.append('%-34s logged %-8s replay %-8s inliers %s -> %s%s' % (
            row['file'], old.get('status'), new['status'], old.get('inliers'), new.get('inliers'), shift))
    return '\n'.join(lines)


def parse_values(text):
    values = []
    for part in text.split(','):
        for cast in (int, float):
            try:
                values.append(cast(part))
                break
            except ValueError:
                continue
        else:
            raise ValueError('not a number: ' + part)
    return values


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('session')
    parser.add_argument('--project', default=None)
    parser.add_argument('--sweep', action='append', default=[], metavar='NAME=V1,V2')
    parser.add_argument('--report', default=None, help='also write the table to this Markdown file')
    args = parser.parse_args(argv)
    sweeps = {}
    for item in args.sweep:
        name, _, values = item.partition('=')
        sweeps[name] = parse_values(values)
    results = sweep(args.session, sweeps, args.project)
    text = report(results)
    print(text)
    if args.report:
        Path(args.report).write_text(text + '\n', encoding='utf-8')
    return results


if __name__ == '__main__':
    main(sys.argv[1:])
