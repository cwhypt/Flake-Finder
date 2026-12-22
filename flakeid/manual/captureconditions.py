"""Camera conditions of a photograph, and whether they match what the colours were calibrated / the other photos taken with.

The original program says it plainly: lamp, aperture, field stop or filter changes move the colours, and with them every
flake's thickness.  A hand-held microscope with a camera whose exposure, gain and white balance are adjustable adds the
camera to that list.  Each live snapshot already carries the camera's settings (``capture_intent['camera']``: the
requested controls and what the driver read back when it connected); this module reads them and warns.  It never changes
a detection, a score or a layer number, and an imported photo (no camera record) is simply not assessed.
"""
from collections import Counter

NUMERIC = ('exposure', 'gain', 'white_balance')
AUTO = ('auto_exposure', 'auto_white_balance')
NAMES = dict(exposure='曝光', gain='增益', white_balance='白平衡色温', auto_exposure='自动曝光',
             auto_white_balance='自动白平衡', resolution='分辨率')


def conditions(record):
    """The camera conditions of a live photograph (None for an imported, replayed or unrecorded one).

    Values are what was requested when set, else what the driver read back on connecting (``source``: where each came
    from); an automatic mode that was never requested is unknown (None), not assumed off."""
    camera = (record.get('capture_intent') or {}).get('camera') or {}
    if not camera or camera.get('replay') or camera.get('synthetic'):
        return None
    requested = camera.get('controls') or {}
    readback = camera.get('connection_properties') or {}
    result = dict(resolution='%sx%s' % (camera.get('width'), camera.get('height')), source={})
    for name in AUTO:
        result[name] = bool(requested[name]) if name in requested else None
        result['source'][name] = 'requested' if name in requested else 'unknown'
    for name in NUMERIC:
        if name in requested:
            result[name], result['source'][name] = float(requested[name]), 'requested'
        elif isinstance(readback.get(name), (int, float)):
            result[name], result['source'][name] = float(readback[name]), 'readback'
        else:
            result[name], result['source'][name] = None, 'unknown'
    return result


def key(cond):
    return tuple(cond.get(n) for n in AUTO + NUMERIC) + (cond['resolution'],)


def consensus(items):
    """The conditions a set of photographs share (dict), or dict(mixed=True, values=...) when they differ; None if none known."""
    items = [c for c in items if c]
    if not items:
        return None
    if len({key(c) for c in items}) == 1:
        return dict(items[0], mixed=False, photos=len(items))
    common = Counter(key(c) for c in items).most_common(1)[0][0]
    return dict(next(c for c in items if key(c) == common), mixed=True, photos=len(items))


def differences(cond, reference, tolerance=1e-6):
    """Human-readable differences between two conditions; unknown values are never reported as different."""
    out = []
    if cond['resolution'] != reference['resolution']:
        out.append('%s %s→%s' % (NAMES['resolution'], reference['resolution'], cond['resolution']))
    for name in AUTO:
        a, b = cond.get(name), reference.get(name)
        if a is not None and b is not None and a != b:
            out.append('%s %s→%s' % (NAMES[name], '开' if b else '关', '开' if a else '关'))
    for name in NUMERIC:
        a, b = cond.get(name), reference.get(name)
        if a is not None and b is not None and abs(a - b) > tolerance * max(1.0, abs(b)):
            out.append('%s %g→%g' % (NAMES[name], b, a))
    return out


def calibration_reference(project, objective):
    """(label, conditions) of the active colour calibration for the objective, if it recorded them."""
    data = project.data.get('colour_calibration', {})
    active = data.get('active', {}).get(objective)
    version = next((v for v in data.get('versions', []) if v['id'] == active), None) if active else None
    if version and version.get('conditions') and not version['conditions'].get('mixed'):
        return '颜色标定「%s」' % version['name'], version['conditions']
    return None


def peer_reference(project, record, minimum=2):
    """(label, conditions) most photos of this objective were taken with, when at least ``minimum`` others have them."""
    objective = record['settings']['objective']
    peers = [conditions(r) for r in project.data['images']
             if r['id'] != record['id'] and r['settings']['objective'] == objective]
    peers = [c for c in peers if c]
    if len(peers) < minimum:
        return None
    return '本项目其他 %s 照片' % objective, consensus(peers)


def assess(project, record):
    """Warnings (list of short Chinese sentences) for a freshly saved photograph; [] when nothing is known or all fits."""
    cond = conditions(record)
    if cond is None:
        return []
    warnings = []
    automatic = [NAMES[n] for n in AUTO if cond[n]]
    if automatic:
        warnings.append('%s开启：颜色和亮度会随画面内容变化，层数读数不可靠' % '、'.join(automatic))
    reference = calibration_reference(project, record['settings']['objective']) or peer_reference(project, record)
    if reference:
        label, ref = reference
        diff = differences(cond, ref)
        if diff:
            warnings.append('拍照条件与%s不同（%s）' % (label, '，'.join(diff)))
    return warnings
