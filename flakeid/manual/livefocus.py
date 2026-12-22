"""A manual-focus aid: image sharpness relative to the best value seen lately in this view.  Display only; never gates anything.

Turning the fine-focus knob by hand needs more than one number:

* the best value is kept per view: when the sample moves to another place the old readings are dropped, because
  sharpness only compares like with like (a blank patch always looks "soft" next to a textured one);
* the trend (getting sharper / softer) and "you went past the sharpest point" say which way to turn;
* sharpness is measured in the middle of the frame, where the flake is (edges and vignetting are left out);
* on a featureless frame (bare substrate) sharpness says nothing.  The original scan's autofocus found that more light
  reaches the camera in focus (py-2026-11-24a: the brightest height is the first guess), so the brightness trend is
  shown instead, with the same safeguard: a brightness change under 0.5 % is not used.  An automatic exposure hides it;
  keep the exposure fixed;
* a nearly saturated or very dark frame is flagged, since neither shows focus or colour reliably.
"""
import cv2
import numpy as np

CENTRE = 0.7              # fraction of the frame (each way, centred) that sharpness is measured on
FLAT_STD = 0.012          # grey spread (0..1) under which a frame has no structure to focus on
BRIGHTNESS_MIN_SPAN = 0.005   # as the original autofocus: a brightness change below 0.5 % is not a signal
SAME_VIEW_NCC = 0.55      # correlation of coarse thumbnails above which two frames show the same place (blur keeps it)
TREND = 0.06              # relative change over the last second and a half that counts as getting sharper / softer
CLIPPED_WARN = 0.02


def _gray_small(frame, width):
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    if gray.shape[1] > width:
        gray = cv2.resize(gray, (width, max(1, round(gray.shape[0] * width / gray.shape[1]))), interpolation=cv2.INTER_AREA)
    return gray


def _crop_centre(image, fraction):
    if fraction >= 1:
        return image
    h, w = image.shape[:2]
    dy, dx = int(h * (1 - fraction) / 2), int(w * (1 - fraction) / 2)
    return image[dy:h - dy, dx:w - dx]


def sharpness(frame, width=640, centre=1.0):
    """Variance of the Laplacian of a downscaled grey image (larger = sharper; only comparable at the same view)."""
    gray = _gray_small(_crop_centre(frame, centre), width)
    return float(cv2.Laplacian(gray, cv2.CV_32F, ksize=3).var())


def frame_stats(frame):
    """Numbers about one live frame: sharpness (middle of the frame), brightness and spread (0..1), saturated fraction."""
    small = _gray_small(frame, 320)
    grey = small.astype(np.float32) / 255
    # Display-only warning: sample original pixels instead of doing a full
    # 5 MP NumPy channel reduction on Tk's thread every frame (~200 ms on A5 PC).
    step = max(1, frame.shape[1] // 320)
    sampled = frame[::step, ::step]
    peak = sampled.max(axis=2) if frame.ndim == 3 else sampled
    return dict(value=sharpness(frame, centre=CENTRE), brightness=float(grey.mean()), spread=float(grey.std()),
                clipped=float(np.mean(peak >= 250)))


def view_signature(frame, side=48):
    """A coarse, mean-free thumbnail for telling views apart; focusing blurs fine detail but not this."""
    gray = _gray_small(frame, 320)
    small = cv2.GaussianBlur(cv2.resize(gray, (side, side), interpolation=cv2.INTER_AREA), (5, 5), 0).astype(np.float32)
    small -= small.mean()
    norm = float(np.linalg.norm(small))
    return small / norm if norm > 1e-6 else None


def same_place(reference, current):
    """False when the sample has moved to another place (or the frame is blank).  Only `view_signature` values."""
    if reference is None or current is None:
        return False
    return float((reference * current).sum()) >= SAME_VIEW_NCC


class FocusMeter:
    def __init__(self, seconds=20.0):
        self.seconds = seconds
        self.history = []          # (time, sharpness, brightness) of the current view
        self.anchor = None
        self.resets = 0

    # --- one frame ------------------------------------------------------------------------------------------------
    def observe(self, frame, now):
        """Everything from a live frame: the sharpness reading, trend, flat / clipped / dark flags and view resets."""
        stats = frame_stats(frame)
        signature = view_signature(frame)
        if self.anchor is not None and not same_place(self.anchor, signature) and self.history:
            self.history, self.resets = [], self.resets + 1
        if self.anchor is None or not self.history:
            self.anchor = signature
        reading = self.update(stats['value'], now, brightness=stats['brightness'])
        reading.update(flat=stats['spread'] < FLAT_STD, clipped=stats['clipped'], spread=stats['spread'])
        return reading

    # --- readings -------------------------------------------------------------------------------------------------
    def update(self, value, now, brightness=None):
        self.history = [row for row in self.history if now - row[0] <= self.seconds] + [(now, value, brightness)]
        best_row = max(self.history, key=lambda row: row[1])
        best = best_row[1]
        reading = dict(value=value, best=best, ratio=value / best if best > 0 else 0.0)
        reading.update(self.trend(now))
        reading['passed_peak'] = bool(now - best_row[0] >= 0.8 and reading['ratio'] <= 0.85 and
                                      reading['trend'] == 'softer' and best_row[1] > 0)
        known = [row[2] for row in self.history if row[2] is not None]
        if brightness is not None and known:
            top, low = max(known), min(known)
            reading.update(brightness=brightness, brightness_ratio=brightness / top if top > 0 else 0.0,
                           brightness_span=(top - low) / top if top > 0 else 0.0)
        return reading

    def trend(self, now, window=1.5):
        recent = [row for row in self.history if now - row[0] <= window]
        if len(recent) < 4:
            return dict(trend='unknown', change=0.0)
        half = len(recent) // 2
        old = float(np.mean([row[1] for row in recent[:half]]))
        new = float(np.mean([row[1] for row in recent[-half:]]))
        change = (new - old) / old if old > 0 else 0.0
        return dict(trend='sharper' if change > TREND else 'softer' if change < -TREND else 'steady', change=change)

    # --- words ----------------------------------------------------------------------------------------------------
    @staticmethod
    def text(reading):
        ratio = reading['ratio']
        word = '清晰' if ratio >= .9 else '稍软' if ratio >= .7 else '偏软，可能没对准焦'
        parts = ['清晰度 %d%%（相对本视野最近 20 秒最高）· %s' % (round(100 * ratio), word)]
        if reading.get('flat'):
            parts = ['画面几乎没有纹理（像是空白基底），清晰度读数不可靠；找一处边缘、灰尘或 flake 边缘来对焦']
            if reading.get('brightness_span', 0) >= BRIGHTNESS_MIN_SPAN:
                top = reading['brightness_ratio']
                parts.append('改看亮度：%d%%（合焦时进光最多，亮度最高；相机自动曝光时无效）%s' % (
                    round(100 * top), '' if top < .995 else ' · 已是最近最亮'))
        elif reading.get('passed_peak'):
            parts.append('↺ 过了最清晰点，往回转一点')
        elif reading.get('trend') == 'sharper':
            parts.append('↑ 在变清晰，继续这个方向')
        elif reading.get('trend') == 'softer':
            parts.append('↓ 在变糊，试试反方向')
        if reading.get('clipped', 0) >= CLIPPED_WARN:
            parts.append('注意：约 %d%% 的像素过曝，颜色和焦点都不可靠，请降低亮度或曝光' % round(100 * reading['clipped']))
        return ' · '.join(parts)
