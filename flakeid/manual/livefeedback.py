"""Conservative preview stability and capture receipts, independent of Tk and stage coordinates."""
import cv2
import numpy as np


COLORS = dict(red='#c62828', green='#218739', yellow='#b87900')


def thumbnail(frame):
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    factor = min(1.0, 256.0 / max(gray.shape))
    size = max(8, round(gray.shape[1] * factor)), max(8, round(gray.shape[0] * factor))
    return cv2.GaussianBlur(cv2.resize(gray, size, interpolation=cv2.INTER_AREA), (3, 3), 0).astype(np.float32) / 255


def same_view(reference, current):
    """A display/stability gate only. Never use this as map registration or scientific validation.

    Compare against a fixed anchor, so slow cumulative motion cannot count as stable.
    Low texture or changing illumination fail closed rather than retaining stale boxes/green status.
    """
    if reference is None or reference.shape != current.shape:
        return False
    if min(float(reference.std()), float(current.std())) < .008:
        return False
    if float(np.mean(np.abs(reference - current))) > .012:
        return False
    window = cv2.createHanningWindow((current.shape[1], current.shape[0]), cv2.CV_32F)
    shift, response = cv2.phaseCorrelate(reference, current, window)
    return bool(np.isfinite(response) and response >= .6 and np.linalg.norm(shift) <= .35)


def view_metrics(reference, current):
    """The numbers behind `same_view` (for debug logs); never gates anything."""
    if reference is None or reference.shape != current.shape:
        return None
    window = cv2.createHanningWindow((current.shape[1], current.shape[0]), cv2.CV_32F)
    shift, response = cv2.phaseCorrelate(reference, current, window)
    return dict(std_anchor=float(reference.std()), std_now=float(current.std()),
                mean_abs_diff=float(np.mean(np.abs(reference - current))), phase_response=float(response),
                phase_shift=float(np.linalg.norm(shift)))


class StabilityGate:
    def __init__(self, seconds=1.2):
        self.seconds = seconds
        self.anchor = None
        self.since = None

    def reset(self):
        self.anchor, self.since = None, None

    def observe(self, current, now):
        if not same_view(self.anchor, current):
            self.anchor, self.since = current.copy(), now
            return False
        return now - self.since >= self.seconds


def receipt(record, observation, mode, candidates):
    """Colour and text of the capture receipt; the photo-quality warnings (soft, blown out, dark) are appended."""
    color, text = _receipt(record, observation, mode, candidates)
    warnings = record.get('quality_warnings') or []
    if warnings:
        text += ' ⚠ ' + '；'.join(warnings) + '。'
        if color == 'green':
            color = 'yellow'
    return color, text


def _receipt(record, observation, mode, candidates):
    """Color describes capture/workflow completion, never accepted layers/quality/ownership."""
    if record.get('capture_analysis_error'):
        return 'red', '照片已保存，但识别失败：%s。请检查照明/对焦后重拍。' % record['capture_analysis_error']
    if mode == 'detail':
        return 'yellow', '高倍率照片已保存并处理。保持当前位置，返回比较低倍参考并明确确认照片归属。'
    status = (observation or {}).get('status')
    if record.get('map_warning') or status not in ('new_component', 'located', 'revisit'):
        from .localmap import rotated_text
        reason = record.get('map_warning') or rotated_text(observation) or (observation or {}).get('reason') or '没有可靠的图片重叠定位结果'
        return 'red', '照片已保存并识别，拼接尚未成功：%s。请退回有重叠的视野后重拍。' % reason
    if candidates:
        return 'yellow', '发现 %d 个待检查候选。先保持位置、检查并保留目标，再按引导切换物镜。' % len(candidates)
    if status == 'new_component':
        return 'green', '当前地图的首张照片已保存并识别，可继续移动；下一视野请保留重叠。'
    return 'green', '照片已保存、识别并与已有地图重叠定位，可继续移动；相邻视野请保留重叠。'
