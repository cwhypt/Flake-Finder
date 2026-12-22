"""Fast image-relative motion hint. Never used for capture readiness or map placement."""
import threading
import time

import cv2
import numpy as np


def small_gray(frame):
    h, w = frame.shape[:2]
    scale = min(1., 480. / max(h, w))
    small = cv2.resize(frame, (max(1, round(w*scale)), max(1, round(h*scale))), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)


class MotionEstimate:
    """Sparse LK, forward/backward consistency, robust translation; fail closed on lost tracking."""
    def __init__(self):
        self.previous = None
        self.points = None
        self.displacement = np.zeros(2, np.float64)
        self.reference_stamp = None
        self.stamp = None
        self.shape = None
        self.source = '打开取景时视野'
        self.lost = False
        self.steps = 0
        self.hard_lost = False
        self.accepted_stamp = None
        self.reason = None
        self.method = 'reference'
        self.frame_gap = 0.
        self.phase_response = None
        self.photometric_ncc = None
        self.inlier_ratio = None
        self.step_shift = [0., 0.]
        self.recoveries = 0
        self.visible_gap = 0.
        self.patch_count = 0
        self.approximate = False
        self.validation_transform = None
        self.keyframe = None
        self.texture_ncc = None
        self.validation_patches = 0
        self.fallback_reason = None

    def reset(self, gray, stamp, source='上次已保存照片'):
        self.__init__()
        self.previous = gray
        self.keyframe = gray
        self.shape = gray.shape
        self.reference_stamp = self.stamp = self.accepted_stamp = stamp
        self.source = source
        self.points = self.corners(gray)
        self.lost = self.points is None or len(self.points) < 12
        self.hard_lost = self.lost
        self.reason = 'reference_low_texture' if self.lost else None
        return self.result(0)

    @staticmethod
    def corners(gray):
        return cv2.goodFeaturesToTrack(gray, maxCorners=120, qualityLevel=.015, minDistance=9, blockSize=7)

    def result(self, count):
        dx, dy = self.displacement / np.array(self.shape[::-1])
        overlap = max(0., 1.-abs(dx)) * max(0., 1.-abs(dy))
        return dict(valid=not self.lost, shift_fraction=[float(dx), float(dy)], overlap=float(overlap),
                    source=self.source, points=count, stamp=self.stamp,
                    reference_stamp=self.reference_stamp, steps=self.steps, reason=self.reason,
                    method=self.method, frame_gap_seconds=self.frame_gap, phase_response=self.phase_response,
                    photometric_ncc=self.photometric_ncc, inlier_ratio=self.inlier_ratio,
                    step_shift_fraction=self.step_shift, accepted_stamp=self.accepted_stamp,
                    recoverable=not self.hard_lost, recoveries=self.recoveries,
                    visible_frame_gap_seconds=self.visible_gap, patch_count=self.patch_count,
                    approximate=self.approximate,
                    texture_ncc=self.texture_ncc, validation_patches=self.validation_patches,
                    fallback_reason=self.fallback_reason,
                    note='累计光流估计，可能漂移；非拼接或载物台坐标')

    def reject(self, reason, count=0):
        self.lost = True
        self.reason = reason
        return self.result(count)

    def coarse_shift(self, gray):
        # Fourier phase correlation gives LK a starting displacement, instead
        # of assuming every point stayed close to its previous location.
        h, w = self.shape
        size = (max(1, w//2), max(1, h//2))
        a = cv2.resize(self.previous, size, interpolation=cv2.INTER_AREA).astype(np.float32)
        b = cv2.resize(gray, size, interpolation=cv2.INTER_AREA).astype(np.float32)
        window = cv2.createHanningWindow(size, cv2.CV_32F)
        shift, response = cv2.phaseCorrelate(a, b, window)
        self.phase_response = float(response) if np.isfinite(response) else None
        if not np.isfinite(shift).all() or not np.isfinite(response) or response < .15:
            return np.zeros(2, np.float32), False
        return np.array(shift, np.float32)*[w/size[0], h/size[1]], True

    def verify_phase(self, gray, predicted):
        """Confirm coarse motion in independent textured patches across the overlap.

        Coarse LK pyramid levels can erase the sparse wafer features and pull
        a correct phase seed back to zero. Small local template searches avoid
        that ambiguity without accepting a global phase peak on its own.
        """
        h, w = self.shape
        dx, dy = predicted
        half, radius = 28, 7
        x0, x1 = max(0., -dx)+half+radius, min(w, w-dx)-half-radius
        y0, y1 = max(0., -dy)+half+radius, min(h, h-dy)-half-radius
        if x1-x0 < .15*w or y1-y0 < .15*h:
            return None
        shifts, locations = [], []
        eligible = 0
        for y in np.linspace(y0, y1, 3):
            for x in np.linspace(x0, x1, 3):
                px, py = round(x), round(y)
                qx, qy = round(x+dx), round(y+dy)
                patch = self.previous[py-half:py+half, px-half:px+half]
                search = gray[qy-half-radius:qy+half+radius, qx-half-radius:qx+half+radius]
                if patch.shape != (2*half, 2*half) or search.shape != (2*(half+radius), 2*(half+radius)):
                    continue
                if patch.std() < 5 or search.std() < 5:
                    continue
                eligible += 1
                scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
                _, score, _, (bx, by) = cv2.minMaxLoc(scores)
                if score < .8 or bx in (0, 2*radius) or by in (0, 2*radius):
                    continue
                # Reject repetitive patches with an equally good distant peak.
                others = scores.copy()
                others[max(0, by-1):by+2, max(0, bx-1):bx+2] = -1
                if score-float(others.max()) < .025:
                    continue
                def subpixel(a, b, c):
                    denominator = a-2*b+c
                    return float(np.clip(.5*(a-c)/denominator, -.75, .75)) if abs(denominator) > 1e-6 else 0.
                sx = subpixel(scores[by, bx-1], scores[by, bx], scores[by, bx+1])
                sy = subpixel(scores[by-1, bx], scores[by, bx], scores[by+1, bx])
                shifts.append([qx-px+bx-radius+sx, qy-py+by-radius+sy])
                locations.append([px, py])
        self.patch_count = len(shifts)
        if len(shifts) < 4 or len(shifts) < .4*eligible:
            return None
        shifts, locations = np.array(shifts), np.array(locations)
        median = np.median(shifts, axis=0)
        keep = np.linalg.norm(shifts-median, axis=1) < .8
        if keep.sum() >= 4 and keep.mean() >= .8 and np.all(np.ptp(locations[keep], axis=0) >= .25*np.array([w, h])):
            self.inlier_ratio = float(keep.mean())
            return np.median(shifts[keep], axis=0), int(keep.sum())
        # Fast stage movement produces row-dependent displacement on this
        # camera. Validate a small image shear instead of insisting that all
        # patches moved by exactly one translation. This is a display hint only.
        affine, mask = cv2.estimateAffine2D(locations.astype(np.float32), (locations+shifts).astype(np.float32),
                                           method=cv2.RANSAC, ransacReprojThreshold=.8, maxIters=200)
        if affine is None or mask is None:
            return None
        keep = mask.ravel().astype(bool)
        if keep.sum() < 4 or keep.mean() < .75 or np.any(np.ptp(locations[keep], axis=0) < .25*np.array([w, h])):
            return None
        linear = affine[:, :2]
        if (np.max(np.abs(np.diag(linear)-1)) > .015 or
                max(abs(linear[0, 1]), abs(linear[1, 0])) > .04 or
                abs(linear[0, 1]+linear[1, 0]) < abs(linear[0, 1]-linear[1, 0])*.5):
            return None  # A real rotation/scale change must not masquerade as translation.
        centre = np.array([w/2., h/2.])
        shift = linear @ centre + affine[:, 2] - centre
        self.validation_transform = affine.astype(np.float32)
        self.inlier_ratio = float(keep.mean())
        self.approximate = True
        return shift, int(keep.sum())

    def observe(self, gray, stamp):
        if self.previous is None:
            return self.reset(gray, stamp, '打开取景时视野')
        if stamp == self.stamp:
            return self.result(0)
        self.photometric_ncc = self.phase_response = self.inlier_ratio = None
        self.frame_gap = stamp-self.accepted_stamp
        self.visible_gap = stamp-self.stamp
        self.patch_count = 0
        self.validation_transform = None
        self.approximate = False
        self.texture_ncc = None
        self.validation_patches = 0
        self.fallback_reason = None
        if gray.shape != self.shape:
            self.hard_lost = True
            return self.reject('frame_size_changed')
        if stamp < self.stamp:
            self.hard_lost = True
            self.stamp = stamp
            return self.reject('timestamp_reversed')
        self.stamp = stamp
        if stamp-self.reference_stamp > 20 or self.steps >= 300:
            self.hard_lost = True
            return self.reject('reference_expired')
        if self.hard_lost:
            return self.result(0)
        if self.visible_gap > .5 or self.frame_gap > .5:
            return self.recover_reference(gray, stamp)
        # A transient bad frame does not replace the last reliable image. We
        # may recover relative to that SAME image/reference for at most 0.5 s.
        return self.align(gray, stamp)

    def recover_reference(self, gray, stamp):
        """After a gap, re-lock directly to the original pixels; never chain across missing motion."""
        probe = MotionEstimate()
        probe.reset(self.keyframe, self.reference_stamp, self.source)
        result = probe.align(gray, stamp, verified_only=True)
        self.phase_response = probe.phase_response
        self.photometric_ncc = probe.photometric_ncc
        self.patch_count = probe.patch_count
        self.texture_ncc = probe.texture_ncc
        self.validation_patches = probe.validation_patches
        self.fallback_reason = probe.fallback_reason
        self.inlier_ratio = probe.inlier_ratio
        self.method = 'reference_relock'
        if not result['valid']:
            return self.reject('reference_unmatched', result['points'])
        # probe displacement is absolute from the original reference, not an
        # incremental delta from the last screen position before the gap.
        self.previous, self.points = gray, probe.points
        self.step_shift = ((probe.displacement-self.displacement)/np.array(self.shape[::-1])).tolist()
        self.displacement = probe.displacement
        self.approximate = probe.approximate
        self.accepted_stamp = stamp
        self.steps += 1
        self.recoveries += 1
        self.lost, self.reason = False, None
        return self.result(result['points'])

    def align(self, gray, stamp, verified_only=False):
        result = self.align_translation(gray, stamp, verified_only)
        if result['valid']:
            return result
        # Only a separately verified match may rescue a rejected raw-image
        # match. In particular, do not accumulate the rejected LK displacement.
        return self.align_texture(gray, stamp, result)

    @staticmethod
    def texture_image(gray):
        # Suppress sampling noise and camera-fixed illumination/vignetting.
        # Keep flake-scale texture, rather than letting the wafer edge or a
        # broad brightness gradient dominate the photometric check.
        pixels = gray.astype(np.float32)
        return (cv2.GaussianBlur(pixels, (0, 0), .8) -
                cv2.GaussianBlur(pixels, (0, 0), 8))

    @staticmethod
    def correlation(a, b):
        a, b = a.astype(np.float32), b.astype(np.float32)
        a, b = a-a.mean(), b-b.mean()
        norm = float(np.linalg.norm(a)*np.linalg.norm(b))
        return float(np.sum(a*b)/norm) if norm > 1e-6 else 0.

    def align_texture(self, gray, stamp, failed):
        """Rescue motion using distributed band-pass patches and held-out pixels.

        This deliberately approximate display path does not change the
        registration or capture algorithms. Fit and validation use different
        grids; a phase peak or the wafer boundary alone cannot qualify.
        """
        self.fallback_reason = failed['reason']
        predicted, seeded = self.coarse_shift(gray)
        if not seeded:
            return self.result(failed['points'])
        h, w = self.shape
        dx, dy = predicted
        half, radius = 20, 10
        x0, x1 = max(0., -dx)+half+radius, min(w, w-dx)-half-radius
        y0, y1 = max(0., -dy)+half+radius, min(h, h-dy)-half-radius
        if x1-x0 < .25*w or y1-y0 < .25*h:
            return self.result(failed['points'])
        a, b = self.texture_image(self.previous), self.texture_image(gray)
        locations, shifts = [], []
        eligible = 0
        for y in np.linspace(y0, y1, 5):
            for x in np.linspace(x0, x1, 5):
                px, py = round(x), round(y)
                qx, qy = round(x+dx), round(y+dy)
                patch = a[py-half:py+half, px-half:px+half]
                search = b[qy-half-radius:qy+half+radius, qx-half-radius:qx+half+radius]
                if patch.std() < 3 or search.std() < 3:
                    continue
                eligible += 1
                scores = cv2.matchTemplate(search, patch, cv2.TM_CCOEFF_NORMED)
                _, score, _, (bx, by) = cv2.minMaxLoc(scores)
                if score < .8 or bx in (0, 2*radius) or by in (0, 2*radius):
                    continue
                others = scores.copy()
                others[max(0, by-1):by+2, max(0, bx-1):bx+2] = -1
                if score-float(others.max()) < .025:
                    continue
                def subpixel(v0, v1, v2):
                    denominator = v0-2*v1+v2
                    return float(np.clip(.5*(v0-v2)/denominator, -.75, .75)) if abs(denominator) > 1e-6 else 0.
                sx = subpixel(scores[by, bx-1], scores[by, bx], scores[by, bx+1])
                sy = subpixel(scores[by-1, bx], scores[by, bx], scores[by+1, bx])
                locations.append([px, py])
                shifts.append([qx-px+bx-radius+sx, qy-py+by-radius+sy])
        if len(shifts) < 8 or len(shifts) < .6*eligible:
            return self.result(failed['points'])
        locations, shifts = np.float32(locations), np.float32(shifts)
        affine, mask = cv2.estimateAffine2D(locations, locations+shifts, method=cv2.RANSAC,
                                           ransacReprojThreshold=1.5, maxIters=200)
        if affine is None or mask is None:
            return self.result(failed['points'])
        keep = mask.ravel().astype(bool)
        if keep.sum() < 8 or keep.mean() < .75 or np.any(np.ptp(locations[keep], axis=0) < .25*np.array([w, h])):
            return self.result(failed['points'])
        linear = affine[:, :2]
        if (np.max(np.abs(np.diag(linear)-1)) > .015 or
                max(abs(linear[0, 1]), abs(linear[1, 0])) > .04 or
                abs(linear[0, 1]+linear[1, 0]) < abs(linear[0, 1]-linear[1, 0])*.5):
            return self.result(failed['points'])
        warped = cv2.warpAffine(a, affine, (w, h))
        # Independent grid: no search or re-fitting here. Most held-out,
        # textured windows must agree with the already frozen transform.
        checked, agreed = [], []
        for y in np.linspace(y0, y1, 6)[1:-1]:
            for x in np.linspace(x0, x1, 6)[1:-1]:
                qx, qy = np.round(affine @ np.array([x, y, 1.])).astype(int)
                if qx-half < 0 or qy-half < 0 or qx+half > w or qy+half > h:
                    continue
                p, q = warped[qy-half:qy+half, qx-half:qx+half], b[qy-half:qy+half, qx-half:qx+half]
                if p.std() < 3 or q.std() < 3:
                    continue
                checked.append([x, y])
                if self.correlation(p, q) >= .8:
                    agreed.append([x, y])
        if (len(agreed) < 8 or len(agreed) < 2*len(checked)/3. or
                np.any(np.ptp(agreed, axis=0) < .25*np.array([w, h]))):
            return self.result(failed['points'])
        overlap = cv2.warpAffine(np.ones(self.shape, np.uint8), affine, (w, h)).astype(bool)
        # Exclude filter/warp boundary effects, not genuine interior mismatches.
        overlap[:24] = overlap[-24:] = False
        overlap[:, :24] = overlap[:, -24:] = False
        overlap = cv2.erode(overlap.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
        if not overlap.any():
            return self.result(failed['points'])
        texture_ncc = self.correlation(warped[overlap], b[overlap])
        raw = cv2.warpAffine(self.previous, affine, (w, h))[overlap].astype(np.float32)
        current = gray[overlap].astype(np.float32)
        # A uniform exposure jump must still fail even though high-pass
        # filtering removes it. Signed mean separates it from shifted shading.
        if texture_ncc < .8 or abs(float(np.mean(current-raw))) > 25:
            return self.result(failed['points'])
        centre = np.array([w/2., h/2.])
        median = linear @ centre + affine[:, 2] - centre
        points = self.corners(gray)
        if points is None or len(points) < 12:
            return self.result(failed['points'])
        self.method = 'phase_texture_approx'
        self.approximate = True
        self.validation_transform = affine.astype(np.float32)
        self.texture_ncc = texture_ncc
        self.photometric_ncc = self.correlation(raw, current)
        self.inlier_ratio = float(keep.mean())
        self.patch_count = len(shifts)
        self.validation_patches = len(agreed)
        return self.commit_translation(gray, stamp, median, int(keep.sum()), points)

    def align_translation(self, gray, stamp, verified_only=False):
        predicted, seeded = self.coarse_shift(gray)
        self.method = 'phase_lk' if seeded else 'lk'
        verified = self.verify_phase(gray, predicted) if seeded else None
        if verified is not None:
            median, count = verified
            self.method = 'phase_patches_approx' if self.approximate else 'phase_patches'
            return self.accept_translation(gray, stamp, median, count)
        if verified_only:
            return self.reject('reference_unmatched')
        old_points = self.points
        initial = old_points + np.float32(predicted).reshape(1, 1, 2)
        h, w = self.shape
        visible = ((initial[:, 0, 0] >= 4) & (initial[:, 0, 0] < w-4) &
                   (initial[:, 0, 1] >= 4) & (initial[:, 0, 1] < h-4))
        old_points, initial = old_points[visible], initial[visible]
        if len(old_points) < 12:
            return self.reject('too_few_visible_points', len(old_points))
        new, ok, _ = cv2.calcOpticalFlowPyrLK(self.previous, gray, old_points, initial.copy(),
            winSize=(25, 25), maxLevel=0 if seeded else 3, flags=cv2.OPTFLOW_USE_INITIAL_FLOW,
            criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, .03))
        if new is None or ok is None:
            return self.reject('forward_flow_failed')
        safe = np.isfinite(new).all(axis=(1, 2)) & ok.ravel().astype(bool)
        a, b = old_points.reshape(-1, 2), new.reshape(-1, 2)
        safe &= (b[:, 0] >= 4) & (b[:, 0] < w-4) & (b[:, 1] >= 4) & (b[:, 1] < h-4)
        old_points, new_points = old_points[safe], new[safe]
        if len(new_points) < 12:
            return self.reject('too_few_forward_points', len(new_points))
        back, back_ok, _ = cv2.calcOpticalFlowPyrLK(gray, self.previous, new_points, old_points.copy(),
            winSize=(25, 25), maxLevel=0 if seeded else 3, flags=cv2.OPTFLOW_USE_INITIAL_FLOW,
            criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, .03))
        if back is None or back_ok is None:
            return self.reject('backward_flow_failed')
        a, b = old_points.reshape(-1, 2), new_points.reshape(-1, 2)
        keep = back_ok.ravel().astype(bool) & (np.linalg.norm(back.reshape(-1, 2)-a, axis=1) < .8)
        delta = b-a
        median = np.median(delta[keep], axis=0) if keep.any() else np.zeros(2)
        keep &= np.linalg.norm(delta-median, axis=1) < 1.2
        count = int(keep.sum())
        self.inlier_ratio = count/float(len(a))
        if count < 12 or self.inlier_ratio < .55:
            return self.reject('inconsistent_flow', count)
        if seeded and np.linalg.norm(median-predicted) > 5:
            return self.reject('coarse_fine_disagree', count)
        extent = np.ptp(a[keep], axis=0)
        if np.any(extent < np.array(self.shape[::-1])*.12):
            return self.reject('points_clustered', count)
        affine, _ = cv2.estimateAffinePartial2D(a[keep], b[keep], method=cv2.RANSAC,
                                               ransacReprojThreshold=1.2, maxIters=200)
        if affine is None or np.max(np.abs(affine[:, :2]-np.eye(2))) > .015:
            return self.reject('rotation_or_scale', count)
        return self.accept_translation(gray, stamp, median, count)

    def accept_translation(self, gray, stamp, median, count):
        transform = self.validation_transform
        if transform is None:
            transform = np.float32([[1, 0, median[0]], [0, 1, median[1]]])
        aligned = cv2.warpAffine(self.previous, transform, self.shape[::-1])
        mask = cv2.warpAffine(np.ones(self.shape, np.uint8), transform, self.shape[::-1]).astype(bool)
        if not mask.any():
            return self.reject('no_overlap', count)
        # Check agreement only in real overlapping pixels; border padding is
        # not evidence. NCC guards against unrelated, repetitive texture.
        before, after = aligned[mask].astype(np.float32), gray[mask].astype(np.float32)
        before0, after0 = before-before.mean(), after-after.mean()
        norm = float(np.linalg.norm(before0)*np.linalg.norm(after0))
        ncc = float(np.sum(before0*after0)/norm) if norm > 1e-6 else 0.
        self.photometric_ncc = ncc
        if np.mean(np.abs(before-after)) > 25 or ncc < (.85 if self.approximate else .8):
            return self.reject('appearance_changed', count)
        points = self.corners(gray)
        if points is None or len(points) < 12:
            return self.reject('too_few_new_points', count)
        return self.commit_translation(gray, stamp, median, count, points)

    def commit_translation(self, gray, stamp, median, count, points):
        self.displacement += median
        self.step_shift = (median/np.array(self.shape[::-1])).tolist()
        self.previous, self.points = gray, points
        self.accepted_stamp = stamp
        self.steps += 1
        if self.lost:
            self.recoveries += 1
        self.lost, self.reason = False, None
        return self.result(count)


class MotionWorker:
    """One pending frame, one reset, one result; resize and optical flow stay off Tk.

    Producers pass immutable frame references, never a shared camera buffer.
    """
    def __init__(self):
        self.lock = threading.Condition()
        self.pending = self.reference = self.output = None
        self.generation = 0
        self.closed = False
        self.recorder = None
        self.last_debug_failure = None
        self.last_debug_jump = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def submit(self, gray, stamp):
        with self.lock:
            if not self.closed:
                self.pending = (gray, stamp)
                self.lock.notify()

    def reset(self, gray=None, stamp=None, source='上次已保存照片'):
        with self.lock:
            self.generation += 1
            self.output = self.pending = None
            self.reference = (gray, stamp, source)
            self.lock.notify()

    def latest(self, now):
        with self.lock:
            result = self.output
        if result is not None and 0 <= now-result['stamp'] <= .5:
            return result
        return None

    def set_recorder(self, recorder):
        with self.lock:
            self.recorder = recorder

    def record_failure(self, recorder, estimator, gray, result):
        key = (result['reference_stamp'], result['reason'])
        if recorder is None or result['valid'] or key == self.last_debug_failure:
            return
        self.last_debug_failure = key
        reference_relock = result['method'] == 'reference_relock'
        reference = estimator.keyframe if reference_relock else estimator.previous
        before_stamp = estimator.reference_stamp if reference_relock else estimator.accepted_stamp
        before = recorder.frame(cv2.cvtColor(reference, cv2.COLOR_GRAY2BGR), 'motion_pair_before',
                                frame_stamp=before_stamp, reference_stamp=result['reference_stamp'])
        after = recorder.frame(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR), 'motion_pair_after',
                               frame_stamp=result['stamp'], reference_stamp=result['reference_stamp'])
        recorder.event('fast_motion_failed_pair', before=before, after=after, reason=result['reason'],
                       method=result['method'], before_stamp=before_stamp,
                       after_stamp=result['stamp'], reference_stamp=result['reference_stamp'])

    def record_step(self, recorder, before, before_stamp, before_shift, previous_step, gray, result):
        """Record every estimate, plus bounded exact inputs for conspicuous jumps.

        A jump is diagnostic, not proof of a mismatch: fast real motion or an
        intentional reversal can produce it. Never reject legitimate motion
        just to make the overlay look smooth.
        """
        if recorder is None:
            return
        recorder.event('fast_motion_step', **result)
        if not result['valid'] or before is None or before_stamp is None or result['stamp'] <= before_stamp:
            return
        delta = np.array(result['shift_fraction'])-before_shift
        reversal = (np.linalg.norm(delta) > .03 and np.linalg.norm(previous_step) > .03 and
                    float(np.dot(delta, previous_step)) < -.5*np.linalg.norm(delta)*np.linalg.norm(previous_step))
        if np.max(np.abs(delta)) < .2 and not reversal:
            return
        if self.last_debug_jump is not None and result['stamp']-self.last_debug_jump < 1.:
            return
        self.last_debug_jump = result['stamp']
        before_path = recorder.frame(cv2.cvtColor(before, cv2.COLOR_GRAY2BGR), 'motion_jump_before',
                                     frame_stamp=before_stamp, reference_stamp=result['reference_stamp'])
        after_path = recorder.frame(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR), 'motion_jump_after',
                                    frame_stamp=result['stamp'], reference_stamp=result['reference_stamp'])
        recorder.event('fast_motion_jump_pair', before=before_path, after=after_path,
                       before_stamp=before_stamp, after_stamp=result['stamp'],
                       before_shift_fraction=before_shift.tolist(), shift_fraction=result['shift_fraction'],
                       delta_fraction=delta.tolist(), reversal=bool(reversal), method=result['method'],
                       reference_stamp=result['reference_stamp'])

    def run(self):
        estimator = MotionEstimate()
        while True:
            with self.lock:
                self.lock.wait_for(lambda: self.closed or self.pending is not None or self.reference is not None)
                if self.closed:
                    return
                reference, job, generation = self.reference, self.pending, self.generation
                recorder = self.recorder
                self.reference = self.pending = None
            try:
                if reference is not None:
                    estimator = MotionEstimate()
                    if reference[0] is not None:
                        image, stamp, source = reference
                        estimator.reset(small_gray(image) if image.ndim == 3 else image, stamp, source)
                if job is not None and (estimator.stamp is None or job[1] >= estimator.stamp):
                    started = time.perf_counter()
                    image, stamp = job
                    gray = small_gray(image) if image.ndim == 3 else image
                    before, before_stamp = estimator.previous, estimator.accepted_stamp
                    before_shift = (estimator.displacement/np.array(estimator.shape[::-1])
                                    if estimator.shape is not None else np.zeros(2))
                    previous_step = np.array(estimator.step_shift)
                    result = estimator.observe(gray, stamp)
                    result['compute_ms'] = 1000*(time.perf_counter()-started)
                    with self.lock:
                        publish = generation == self.generation and not self.closed
                        if publish:
                            self.output = result
                    if publish:
                        self.record_failure(recorder, estimator, gray, result)
                        if result['method'] == 'reference_relock':
                            # The successful match used original pixels, not
                            # the most recent incremental frame.
                            before, before_stamp = estimator.keyframe, estimator.reference_stamp
                        self.record_step(recorder, before, before_stamp, before_shift, previous_step, gray, result)
            except (cv2.error, ValueError, TypeError):
                estimator.lost = True
                with self.lock:
                    if generation == self.generation:
                        self.output = None

    def close(self):
        with self.lock:
            self.closed = True
            self.pending = self.reference = self.output = None
            self.lock.notify()
