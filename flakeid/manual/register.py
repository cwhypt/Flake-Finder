"""Scale-guided cross-objective search; every result requires human review."""
import math
import re

import cv2
import numpy as np

from .regions import rectangles_mask


def objective_magnification(label):
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*[xX×]\s*', label)
    if not match or float(match.group(1)) <= 0:
        raise ValueError("Use numeric objective labels such as 5x, 10x or 50x for scale search")
    return float(match.group(1))


def _prepared(image, exclude_rois, coverage, size):
    valid = ~rectangles_mask(image.shape, exclude_rois, 'Exclusion ROI')
    if coverage is not None:
        if coverage.shape != valid.shape:
            raise ValueError("Registration coverage mask dimensions do not match")
        valid &= coverage.astype(bool)
    weights = cv2.resize(valid.astype(np.float32), size, interpolation=cv2.INTER_AREA)
    gray = cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32) * valid,
                      size, interpolation=cv2.INTER_AREA) / np.maximum(weights, 1e-6)
    blurred = cv2.GaussianBlur(gray * weights, (0, 0), 8)
    blurred /= np.maximum(cv2.GaussianBlur(weights, (0, 0), 8), 1e-6)
    highpass = (gray - blurred) * (weights > 0.99)
    return highpass, (weights > 0.99).astype(np.float32)


def match_views(low, high, nominal_ratio, low_exclusions=None, high_exclusions=None,
                low_mask=None, high_mask=None):
    if not isinstance(nominal_ratio, (int, float)) or not math.isfinite(nominal_ratio) or nominal_ratio <= 1:
        raise ValueError("High/low magnification ratio must be finite and > 1")
    lh, lw = low.shape[:2]
    hh, hw = high.shape[:2]
    factor = min(1.0, 1280.0 / max(lh, lw))
    low_size = (max(2, round(lw * factor)), max(2, round(lh * factor)))
    a, am = _prepared(low, low_exclusions, low_mask, low_size)
    if am.sum() < 100:
        return dict(status='no_match', reason='Too few usable pixels in reference image', suggestions=[])
    proposals = []
    for ratio in np.linspace(nominal_ratio * 0.9, nominal_ratio * 1.1, 11):
        size = (round(hw * low_size[0] / lw / ratio), round(hh * low_size[1] / lh / ratio))
        if min(size) < 16 or size[0] > low_size[0] or size[1] > low_size[1]:
            continue
        b, bm = _prepared(high, high_exclusions, high_mask, size)
        if bm.mean() < 0.3 or bm.sum() < 100 or a[am > 0].std() < 0.1 or b[bm > 0].std() < 0.1:
            continue
        # Mask-aware template correlation and a separate low-image coverage check.
        if np.all(bm == 1):
            scores = cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)
        else:
            scores = cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED, mask=bm)
        coverage = 1.0 if np.all(am == 1) else cv2.matchTemplate(am, bm, cv2.TM_CCORR) / float(bm.sum())
        scores = np.where(np.isfinite(scores) & (coverage >= 0.99), np.clip(scores, -1, 1), -1).astype(np.float32)
        for _ in range(2):
            _, score, _, (x, y) = cv2.minMaxLoc(scores)
            if score <= -0.99:
                break
            rect = [x * lw / low_size[0], y * lh / low_size[1], size[0] * lw / low_size[0], size[1] * lh / low_size[1]]
            proposals.append(dict(rect_px=rect, ncc=float(score), ratio=float(ratio)))
            dx, dy = max(1, size[0] // 2), max(1, size[1] // 2)
            scores[max(0, y - dy):y + dy + 1, max(0, x - dx):x + dx + 1] = -1
    if not proposals:
        return dict(status='no_match', reason='Too few usable features or insufficient coverage', suggestions=[])
    # Scale variants of the same location are one proposal, not ambiguous alternatives.
    proposals.sort(key=lambda v: -v['ncc'])
    distinct = []
    for proposal in proposals:
        x, y, w, h = proposal['rect_px']
        centre = np.array([x + w / 2, y + h / 2])
        if any(np.linalg.norm((centre - np.array([p['rect_px'][0] + p['rect_px'][2] / 2,
                                                  p['rect_px'][1] + p['rect_px'][3] / 2])) / [w, h]) < 0.5 for p in distinct):
            continue
        distinct.append(proposal)
        if len(distinct) == 2:
            break
    margin = distinct[0]['ncc'] - distinct[1]['ncc'] if len(distinct) > 1 else None
    status = 'weak' if distinct[0]['ncc'] < 0.4 else ('ambiguous' if margin is not None and margin < 0.08 else 'needs_confirmation')
    return dict(status=status, reason='Exploratory NCC, not a probability; verify structures before confirming',
                margin=margin, suggestions=distinct)


def project_search(project, high_id, low_ids=None, log=print):
    """Return candidates without changing project review states or creating links."""
    from .images import read_image
    high = project.image(high_id)
    high_mag = objective_magnification(high['settings']['objective'])
    high_image = read_image(project.asset(high['file']))
    def mask(record):
        if not record.get('mask_file'):
            return None
        value = cv2.imdecode(np.fromfile(str(project.asset(record['mask_file'])), np.uint8), cv2.IMREAD_GRAYSCALE)
        if value is None:
            raise ValueError('Cannot read project coverage mask')
        return value
    high_mask = mask(high)
    proposals = []
    lows = [project.image(i) for i in low_ids] if low_ids else project.data['images']
    for low in lows:
        group = high.get('sample_group', high.get('source_group', ''))
        if group and low.get('sample_group', low.get('source_group', '')) != group:
            if low_ids:
                raise ValueError('Reference and high image must have the same sample / chip group')
            continue
        try:
            low_mag = objective_magnification(low['settings']['objective'])
        except ValueError:
            if low_ids:
                raise
            continue
        if low_mag >= high_mag:
            if low_ids:
                raise ValueError('Search reference must have lower magnification')
            continue
        log('Search: ' + high['name'] + ' in ' + low['name'])
        result = match_views(read_image(project.asset(low['file'])), high_image, high_mag / low_mag,
                             low['exclude_rois'], high['exclude_rois'], mask(low), high_mask)
        for suggestion in result['suggestions']:
            proposals.append(dict(low_id=low['id'], high_id=high_id, low_name=low['name'], **suggestion))
    proposals.sort(key=lambda v: -v['ncc'])
    if not proposals:
        return dict(status='no_match', suggestions=[], reason='No compatible lower-magnification views with usable features')
    # Near-duplicate source photographs intentionally remain multiple choices requiring review.
    margin = proposals[0]['ncc'] - proposals[1]['ncc'] if len(proposals) > 1 else None
    status = 'weak' if proposals[0]['ncc'] < 0.4 else ('ambiguous' if margin is not None and margin < 0.08 else 'needs_confirmation')
    return dict(status=status, margin=margin, suggestions=proposals[:10], reason='Choose and inspect a position; no link is confirmed automatically')
