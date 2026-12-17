"""A manual-focus aid: image sharpness relative to the best value seen lately.  Display only; never gates anything."""
import cv2


def sharpness(frame, width=640):
    """Variance of the Laplacian of a downscaled grey image (larger = sharper; only comparable at the same view)."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    if gray.shape[1] > width:
        gray = cv2.resize(gray, (width, round(gray.shape[0] * width / gray.shape[1])), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(gray, cv2.CV_32F, ksize=3).var())


class FocusMeter:
    def __init__(self, seconds=20.0):
        self.seconds = seconds
        self.history = []

    def update(self, value, now):
        self.history = [(t, v) for t, v in self.history if now - t <= self.seconds] + [(now, value)]
        best = max(v for _, v in self.history)
        return dict(value=value, best=best, ratio=value / best if best > 0 else 0.0)

    @staticmethod
    def text(reading):
        ratio = reading['ratio']
        word = '清晰' if ratio >= .9 else '稍软' if ratio >= .7 else '偏软，可能没对准焦'
        return '清晰度 %d%%（相对最近 20 秒最高）· %s' % (round(100 * ratio), word)
