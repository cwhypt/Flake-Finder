"""Acquisition evidence, not an automatic scientific or physical validation verdict."""
from collections import Counter
import json

from .debugreplay import read_events


def build_report(project):
    if not project or not project.data.get('offline_replay'):
        raise ValueError('验收记录仅适用于独立离线回放项目')
    rows = []
    for record in project.data['images']:
        camera = record.get('capture_intent', {}).get('camera', {})
        if not camera.get('replay'):
            continue
        observation = project.data.get('local_map', {}).get('observations', {}).get(record['id'], {})
        rows.append(dict(image_id=record['id'], objective=record['settings']['objective'],
                         clip=camera.get('clip_name'), playback_seconds=camera.get('playback_seconds'),
                         trigger=camera.get('trigger'), sha256=record['sha256'],
                         synthetic=camera.get('synthetic'), analysis_error=record.get('capture_analysis_error'),
                         placement=observation.get('status'), map_warning=record.get('map_warning'),
                         ownership=record.get('flake_association', {}).get('status', 'not_applicable'),
                         quality_review=record.get('detail_review', {}).get('status', 'not_reviewed')))
    events = []
    root = project.path.parent / (project.path.stem + '_debug')
    for session in sorted(root.glob('*')):
        if (session / 'events.jsonl').is_file():
            events.extend(read_events(session))
    return dict(schema_version=1, project=str(project.path), source=project.data['offline_replay'],
                warning=project.data['simulation_warning'], physical_validation='not_performed',
                scientific_validation='not_performed',
                counts=dict(photos=len(rows), automatic=sum(r['trigger'] == 'stable_auto' for r in rows),
                            manual=sum(r['trigger'] == 'operator' for r in rows),
                            analysis_failed=sum(bool(r['analysis_error']) for r in rows),
                            ownership_pending=sum(r['ownership'] == 'pending' for r in rows)),
                stages_seen=[e['stage'] for e in events if e['kind'] == 'stage'],
                event_counts=dict(Counter(e['kind'] for e in events)), photos=rows)


def write_report(project):
    report = build_report(project)
    folder = project.path.parent
    (folder / 'replay-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    c = report['counts']
    lines = ['# 离线采集验收记录', '', report['warning'], '',
             '实机验证：未进行。科学结论验证：未进行。以下仅记录已发生的流程，不自动判为验收通过。', '',
             '照片 %d 张；自动抓拍 %d；手动抓拍 %d；分析失败 %d；归属待确认 %d。' %
             (c['photos'], c['automatic'], c['manual'], c['analysis_failed'], c['ownership_pending']), '',
             '引导步骤：' + (' → '.join(report['stages_seen']) or '尚未记录'), '',
             '| 照片 ID | 倍率 | 片段 | 触发 | 分析 | 归属 | 质量复核 |', '|---|---|---|---|---|---|---|']
    for row in report['photos']:
        values = [row['image_id'][:12], row['objective'], row['clip'], row['trigger'],
                  row['analysis_error'] or '已运行（非科学验证）', row['ownership'], row['quality_review']]
        lines.append('| ' + ' | '.join(str(v).replace('|', '\\|').replace('\n', ' ') for v in values) + ' |')
    lines += ['', '未出现的场景、未复核的照片及未执行的取消/重试路径，仍需继续验收。', '']
    (folder / 'replay-report.md').write_text('\n'.join(lines), encoding='utf-8')
    return report
