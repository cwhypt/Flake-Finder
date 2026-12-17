"""Is a captured photo usable as it is?  Soft (out of focus or shaken), blown out, or too dark.

The live view shows a focus reading, but nothing used to look at the photo that was actually saved.  This is the same
kind of display-only check: it never changes a photo, an analysis or a decision, it only adds a line to the capture
receipt and is stored with the photo (`record['quality']`) so a debug replay can look at it.

Softness is judged against the project's other photos of the same objective, not against a fixed number, because
the same measure reads very differently on different cameras and samples.  The measure is the ratio of the fine
detail energy at full size to that at half size (a Laplacian variance each): blur removes the fine detail first, so
the ratio falls, and unlike plain sharpness it hardly depends on how much there is to see.  With fewer than
`MIN_PEERS` other photos there is nothing to compare with and softness is not judged.
"""
import cv2
import numpy as np

MIN_PEERS = 3
SOFT_FRACTION = 0.6          # below this share of the peers' median ratio the photo is flagged
CLIPPED_WARN = 0.02          # share of pixels at or near the sensor maximum
DARK_WARN = 0.08             # mean brightness (0..1)
WIDTH = 1600


def measure(photo):
    """dict(focus_ratio, brightness, clipped) of a BGR photo; focus_ratio is None for a featureless one."""
    gray = cv2.cvtColor(photo, cv2.COLOR_BGR2GRAY) if photo.ndim == 3 else photo
    if gray.shape[1] > WIDTH:
        gray = cv2.resize(gray, (WIDTH, round(gray.shape[0] * WIDTH / gray.shape[1])), interpolation=cv2.INTER_AREA)
    fine = float(cv2.Laplacian(gray, cv2.CV_32F, ksize=3).var())
    half = cv2.resize(gray, (max(8, gray.shape[1] // 2), max(8, gray.shape[0] // 2)), interpolation=cv2.INTER_AREA)
    coarse = float(cv2.Laplacian(half, cv2.CV_32F, ksize=3).var())
    peak = photo.max(axis=2) if photo.ndim == 3 else photo
    return dict(focus_ratio=fine / coarse if coarse > 1e-3 else None, brightness=float(gray.mean()) / 255,
                clipped=float(np.mean(peak >= 250)))


def assess(measurement, peers):
    """Warnings (Chinese, ready for the receipt) for one measurement given the measurements of the other photos."""
    warnings = []
    if measurement['clipped'] >= CLIPPED_WARN:
        warnings.append('约 %d%% 的像素过曝，颜色不可靠，请降低亮度或曝光后重拍' % round(100 * measurement['clipped']))
    if measurement['brightness'] < DARK_WARN:
        warnings.append('画面很暗，颜色和对焦都难以判断，请检查照明')
    ratios = [m['focus_ratio'] for m in peers if m and m.get('focus_ratio')]
    if measurement['focus_ratio'] and len(ratios) >= MIN_PEERS:
        median = float(np.median(ratios))
        if measurement['focus_ratio'] < SOFT_FRACTION * median:
            warnings.append('比同倍率的其他照片明显发软（虚焦或抖动），建议对焦后重拍')
    return warnings


def peer_measurements(project, record):
    """Stored measurements of the other photos with the same objective."""
    objective = record['settings']['objective']
    return [r.get('quality') for r in project.data['images']
            if r['id'] != record['id'] and r['settings']['objective'] == objective and r.get('quality')]
