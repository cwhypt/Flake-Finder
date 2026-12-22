"""Known image motion, loss recovery, bounded worker and display-only geometry."""
import threading
import time
import unittest
from unittest.mock import patch, Mock

import cv2
import numpy as np

from flakeid.manual.livemotion import MotionEstimate, MotionWorker, small_gray
from test_manual import texture
from tkhelper import tk, require_tk


class MotionTests(unittest.TestCase):
    def setUp(self):
        self.scene = small_gray(texture())

    def shifted(self, x, y):
        return cv2.warpAffine(self.scene, np.float32([[1, 0, x], [0, 1, y]]), self.scene.shape[::-1],
                              borderMode=cv2.BORDER_REFLECT)

    def test_signed_translation_and_return_to_reference(self):
        estimator = MotionEstimate()
        estimator.reset(self.scene, 0)
        for i in range(1, 13):
            result = estimator.observe(self.shifted(-2*i, i), i/15.)
            self.assertTrue(result['valid'])
        dx, dy = result['shift_fraction']
        self.assertAlmostEqual(dx*self.scene.shape[1], -24, delta=1)
        self.assertAlmostEqual(dy*self.scene.shape[0], 12, delta=1)
        self.assertLess(result['overlap'], 1)
        for i in range(11, -1, -1):
            result = estimator.observe(self.shifted(-2*i, i), (24-i)/15.)
        self.assertTrue(result['valid'])
        np.testing.assert_allclose(result['shift_fraction'], [0, 0], atol=.005)

    def test_transient_loss_and_gap_recover_only_by_matching_original_reference(self):
        estimator = MotionEstimate()
        self.assertTrue(estimator.reset(self.scene, 0)['valid'])
        self.assertFalse(estimator.observe(np.zeros_like(self.scene), .1)['valid'])
        recovered = estimator.observe(self.shifted(36, -18), .2)
        self.assertTrue(recovered['valid'])
        self.assertEqual(recovered['recoveries'], 1)
        self.assertEqual(recovered['reference_stamp'], 0)
        np.testing.assert_allclose(np.array(recovered['shift_fraction'])*self.scene.shape[::-1], [36, -18], atol=1)
        self.assertTrue(estimator.reset(self.scene, .3, '手动参考视野')['valid'])
        self.assertTrue(estimator.observe(self.shifted(2, 1), .4)['valid'])
        recovered = estimator.observe(self.shifted(26, -8), 1.)
        self.assertTrue(recovered['valid'])
        self.assertEqual(recovered['method'], 'reference_relock')
        self.assertEqual(recovered['reference_stamp'], .3)
        np.testing.assert_allclose(np.array(recovered['shift_fraction'])*self.scene.shape[::-1], [26, -8], atol=1)

    def test_failed_frames_do_not_extend_recovery_window_or_accumulate_a_wrong_shift(self):
        estimator = MotionEstimate()
        estimator.reset(self.scene, 0)
        expected = estimator.observe(self.shifted(22, 0), .1)
        for stamp in (.2, .3, .4, .5):
            result = estimator.observe(np.zeros_like(self.scene), stamp)
            self.assertFalse(result['valid'])
            self.assertEqual(result['accepted_stamp'], .1)
            np.testing.assert_array_equal(result['shift_fraction'], expected['shift_fraction'])
        result = estimator.observe(self.shifted(70, 0), .7)
        self.assertTrue(result['valid'])
        self.assertEqual(result['method'], 'reference_relock')
        np.testing.assert_allclose(np.array(result['shift_fraction'])*self.scene.shape[::-1], [70, 0], atol=1)
        self.assertFalse(estimator.observe(np.zeros_like(self.scene), 1.4)['valid'])
        self.assertEqual(estimator.accepted_stamp, .7)
        self.assertFalse(estimator.observe(self.scene, 21)['valid'])
        self.assertFalse(estimator.result(0)['recoverable'])

    def test_row_dependent_motion_uses_explicitly_approximate_display_hint(self):
        estimator = MotionEstimate()
        estimator.reset(self.scene, 0)
        h, w = self.scene.shape
        transform = np.float32([[1, .024, -40], [0, 1, 3]])
        moved = cv2.warpAffine(self.scene, transform, (w, h))
        result = estimator.observe(moved, .1)
        self.assertTrue(result['valid'], result)
        self.assertTrue(result['approximate'])
        self.assertEqual(result['method'], 'phase_patches_approx')
        expected = transform[:, :2] @ np.array([w/2, h/2]) + transform[:, 2] - [w/2, h/2]
        np.testing.assert_allclose(np.array(result['shift_fraction'])*[w, h], expected, atol=1)

    def test_delayed_save_completion_aligns_saved_pixels_without_false_zero_or_timeout(self):
        estimator = MotionEstimate()
        estimator.reset(self.scene, 0, '上次已保存照片')
        result = estimator.observe(self.shifted(50, 12), .8)
        self.assertTrue(result['valid'])
        self.assertEqual(result['method'], 'reference_relock')
        self.assertEqual(result['reference_stamp'], 0)
        np.testing.assert_allclose(np.array(result['shift_fraction'])*self.scene.shape[::-1], [50, 12], atol=1)

    def test_reference_relock_reports_actual_correction_instead_of_a_stale_step(self):
        estimator = MotionEstimate()
        estimator.reset(self.scene, 0)
        self.assertTrue(estimator.observe(self.shifted(12, 0), .1)['valid'])
        recovered = estimator.observe(self.shifted(55, 6), .8)
        self.assertTrue(recovered['valid'])
        np.testing.assert_allclose(np.array(recovered['step_shift_fraction'])*self.scene.shape[::-1], [43, 6], atol=1)

    def test_jump_diagnostics_keep_exact_inputs_and_bound_picture_rate(self):
        worker = MotionWorker()
        recorder = Mock()
        recorder.frame.side_effect = ['before.jpg', 'after.jpg', 'reverse-before.jpg', 'reverse-after.jpg']
        try:
            result = dict(valid=True, shift_fraction=[.3, 0], stamp=.1, reference_stamp=0, method='phase_patches')
            worker.record_step(recorder, self.scene, 0, np.zeros(2), np.zeros(2), self.shifted(90, 0), result)
            self.assertEqual(recorder.frame.call_count, 2)
            event = recorder.event.call_args
            self.assertEqual(event.args[0], 'fast_motion_jump_pair')
            self.assertEqual(event.kwargs['before_stamp'], 0)
            self.assertEqual(event.kwargs['after_stamp'], .1)
            np.testing.assert_array_equal(recorder.frame.call_args_list[0].args[0][..., 0], self.scene)
            result.update(stamp=.2, shift_fraction=[.6, 0])
            worker.record_step(recorder, self.scene, .1, np.array([.3, 0]), np.array([.3, 0]), self.scene, result)
            self.assertEqual(recorder.frame.call_count, 2)  # metadata only while throttled
            result.update(stamp=1.2, shift_fraction=[.5, 0])
            worker.record_step(recorder, self.scene, 1.1, np.array([.6, 0]), np.array([.1, 0]), self.scene, result)
            self.assertEqual(recorder.frame.call_count, 4)
            self.assertTrue(recorder.event.call_args.kwargs['reversal'])
            self.assertEqual(sum(c.args[0] == 'fast_motion_step' for c in recorder.event.call_args_list), 3)
        finally:
            worker.close()
            worker.thread.join(2)

    def test_failure_diagnostics_do_not_reuse_previous_success_ncc(self):
        estimator = MotionEstimate()
        estimator.reset(self.scene, 0)
        good = estimator.observe(self.shifted(4, 0), .1)
        self.assertTrue(good['valid'])
        self.assertIsNotNone(good['photometric_ncc'])
        bad = estimator.observe(np.zeros_like(self.scene), .2)
        self.assertFalse(bad['valid'])
        self.assertIsNone(bad['photometric_ncc'])
        self.assertAlmostEqual(bad['visible_frame_gap_seconds'], .1)
        self.assertAlmostEqual(bad['frame_gap_seconds'], .1)

    def test_failed_pair_diagnostics_are_bounded_and_keep_true_input_timestamps(self):
        estimator = MotionEstimate()
        estimator.reset(self.scene, 0)
        gray = np.zeros_like(self.scene)
        result = estimator.observe(gray, .1)
        recorder = Mock()
        recorder.frame.side_effect = ['before.jpg', 'after.jpg']
        worker = MotionWorker()
        try:
            worker.record_failure(recorder, estimator, gray, result)
            worker.record_failure(recorder, estimator, gray, result)
            self.assertEqual(recorder.frame.call_count, 2)
            recorder.event.assert_called_once()
            self.assertEqual(recorder.event.call_args.kwargs['before_stamp'], 0)
            self.assertEqual(recorder.event.call_args.kwargs['after_stamp'], .1)
            self.assertEqual(recorder.frame.call_args_list[0].args[0].shape[:2], self.scene.shape)
            np.testing.assert_array_equal(recorder.frame.call_args_list[0].args[0][..., 0], self.scene)
            recorder.reset_mock()
            recorder.frame.side_effect = ['reference.jpg', 'current.jpg']
            worker.last_debug_failure = None
            estimator.reset(self.scene, 0)
            self.assertTrue(estimator.observe(self.shifted(25, 0), .1)['valid'])
            failed = estimator.observe(gray, .8)
            self.assertEqual(failed['method'], 'reference_relock')
            worker.record_failure(recorder, estimator, gray, failed)
            self.assertEqual(recorder.event.call_args.kwargs['before_stamp'], 0)
            np.testing.assert_array_equal(recorder.frame.call_args_list[0].args[0][..., 0], self.scene)
        finally:
            worker.close()
            worker.thread.join(2)

    def test_rotation_is_not_forced_into_translation(self):
        estimator = MotionEstimate()
        estimator.reset(self.scene, 0)
        h, w = self.scene.shape
        rotated = cv2.warpAffine(self.scene, cv2.getRotationMatrix2D((w/2, h/2), 6, 1), (w, h))
        result = estimator.observe(rotated, .1)
        self.assertFalse(result['valid'])
        self.assertIsNotNone(result['reason'])
        np.testing.assert_array_equal(result['shift_fraction'], [0, 0])

    def test_fast_large_steps_and_reversal_keep_correct_displacement(self):
        for x, y in ((75, 0), (-95, 20), (110, -55), (0, 80)):
            with self.subTest(shift=(x, y)):
                estimator = MotionEstimate()
                estimator.reset(self.scene, 0)
                result = estimator.observe(self.shifted(x, y), 1/15.)
                self.assertTrue(result['valid'], result)
                self.assertIn(result['method'], ('phase_lk', 'phase_patches'))
                np.testing.assert_allclose(np.array(result['shift_fraction'])*self.scene.shape[::-1], [x, y], atol=1)
                result = estimator.observe(self.scene, 2/15.)
                self.assertTrue(result['valid'], result)
                np.testing.assert_allclose(result['shift_fraction'], [0, 0], atol=.005)

    def test_low_texture_size_change_expiry_and_duplicate_stamp(self):
        estimator = MotionEstimate()
        self.assertFalse(estimator.reset(np.full((360, 480), 130, np.uint8), 0)['valid'])
        estimator.reset(self.scene, 0)
        result = estimator.observe(self.shifted(10, 0), 0)
        self.assertEqual(result['steps'], 0)
        self.assertFalse(estimator.observe(self.scene[:200], .1)['valid'])
        estimator.reset(self.scene, 0)
        estimator.steps = 300
        self.assertFalse(estimator.observe(self.scene, .1)['valid'])

    def test_unrelated_scene_and_illumination_jump_fail_closed(self):
        estimator = MotionEstimate()
        estimator.reset(self.scene, 0)
        other = small_gray(texture(seed=93))
        self.assertFalse(estimator.observe(other, .1)['valid'])
        estimator.reset(self.scene, 0)
        self.assertFalse(estimator.observe(np.clip(self.scene.astype(float)+70, 0, 255).astype(np.uint8), .1)['valid'])

    def illuminated(self, scene):
        h, w = scene.shape
        yy, xx = np.mgrid[:h, :w]
        lighting = 65*np.cos(2*np.pi*xx/w)*np.cos(np.pi*yy/h)
        return np.clip(120+(scene.astype(float)-150)*.6+lighting, 0, 255).astype(np.uint8)

    def test_texture_rescue_handles_fixed_shading_and_shear_with_known_displacement(self):
        h, w = self.scene.shape
        for shift, shear, stamp in ((-105, .03, .1), (82, -.006, .8)):
            with self.subTest(shift=shift, gap=stamp):
                transform = np.float32([[1, shear, shift], [0, 1, 0]])
                moved = cv2.warpAffine(self.scene, transform, (w, h), borderMode=cv2.BORDER_REFLECT)
                before, after = self.illuminated(self.scene), self.illuminated(moved)
                estimator = MotionEstimate()
                estimator.reset(before, 0)
                result = estimator.observe(after, stamp)
                self.assertTrue(result['valid'], result)
                self.assertTrue(result['approximate'])
                self.assertGreaterEqual(result['texture_ncc'], .8)
                self.assertGreaterEqual(result['validation_patches'], 8)
                self.assertEqual(result['reference_stamp'], 0)
                expected = transform[:, :2] @ np.array([w/2, h/2]) + transform[:, 2] - [w/2, h/2]
                np.testing.assert_allclose(np.array(result['shift_fraction'])*[w, h], expected, atol=1)

    def test_texture_rescue_rejects_unrelated_rotation_scale_and_brightness_jumps(self):
        h, w = self.scene.shape
        shaded = self.illuminated(self.scene)
        changed = [self.illuminated(small_gray(texture(seed=93))),
                   np.clip(shaded.astype(float)+70, 0, 255).astype(np.uint8)]
        for angle, scale in ((6, 1), (0, 1.08)):
            matrix = cv2.getRotationMatrix2D((w/2, h/2), angle, scale)
            changed.append(self.illuminated(cv2.warpAffine(self.scene, matrix, (w, h))))
        # Shared illumination cannot turn different specimen texture into a match.
        for after in changed:
            estimator = MotionEstimate()
            estimator.reset(shaded, 0)
            result = estimator.observe(after, .1)
            self.assertFalse(result['valid'], result)
            np.testing.assert_array_equal(result['shift_fraction'], [0, 0])
            self.assertEqual(estimator.accepted_stamp, 0)

    def test_texture_rescue_rejects_ambiguous_repeated_pattern(self):
        h, w = self.scene.shape
        repeated = np.full((h, w), 150, np.uint8)
        for y in range(12, h, 12):
            for x in range(12, w, 12):
                cv2.circle(repeated, (x, y), 2, 65, -1)
        estimator = MotionEstimate()
        estimator.reset(self.illuminated(repeated), 0)
        moved = cv2.warpAffine(repeated, np.float32([[1, 0, 62], [0, 1, 0]]), (w, h),
                               borderMode=cv2.BORDER_REFLECT)
        # Exercise the rescue verifier directly: repeated peaks must fail its
        # uniqueness gate regardless of the phase seed's selected period.
        estimator.stamp = .1
        failed = estimator.reject('inconsistent_flow')
        result = estimator.align_texture(self.illuminated(moved), .1, failed)
        self.assertFalse(result['valid'], result)
        np.testing.assert_array_equal(result['shift_fraction'], [0, 0])

    def test_worker_does_not_block_producer_and_reset_discards_inflight_result(self):
        entered, release = threading.Event(), threading.Event()
        original = MotionEstimate.observe
        def blocked(estimator, *args):
            entered.set()
            release.wait(5)
            return original(estimator, *args)
        worker = MotionWorker()
        try:
            with patch.object(MotionEstimate, 'observe', blocked):
                now = time.monotonic()
                worker.submit(self.scene, now)
                self.assertTrue(entered.wait(2))
                for i in range(40):
                    worker.submit(self.scene, now+i*.001)
                self.assertEqual(worker.pending[1], now+.039)  # one latest slot
                worker.reset(self.scene, now+.04)
                self.assertIsNone(worker.latest(time.monotonic()))
                release.set()
                worker.submit(self.shifted(2, 0), now+.1)
                deadline = time.monotonic()+3
                result = None
                while time.monotonic() < deadline:
                    result = worker.latest(now+.2)
                    if result is not None:
                        break
                    time.sleep(.01)
                self.assertIsNotNone(result)
                self.assertEqual(result['reference_stamp'], now+.04)
                self.assertIsNone(worker.latest(now+2))
        finally:
            release.set()
            worker.close()
            worker.thread.join(2)
            self.assertFalse(worker.thread.is_alive())


class MotionPaneTests(unittest.TestCase):
    def test_stationary_sign_noise_keeps_both_edges_and_capture_reference_change_is_explicit(self):
        require_tk(self)
        from flakeid.manual.cameraui import LivePhotoPane
        root = tk.Tk()
        try:
            root.geometry('850x550')
            pane = LivePhotoPane(root)
            pane.pack(fill='both', expand=True)
            root.update()
            frame = np.full((480, 640, 3), 140, np.uint8)
            reference = dict(valid=True, shift_fraction=[.0002, -.0001], overlap=.9997,
                             source='上次已保存照片', reference_stamp=1)
            pane.motion = reference
            pane.load(frame, 'live', 'test')
            before = [pane.canvas.coords(i) for i in pane.canvas.find_withtag('motion_boundary')]
            self.assertEqual(len(before), 4)
            reference.update(shift_fraction=[-.0002, .0001])
            pane.load(frame, 'live', 'test')
            after = [pane.canvas.coords(i) for i in pane.canvas.find_withtag('motion_boundary')]
            self.assertEqual(before, after)  # no whole-field left/right flicker
            self.assertEqual(reference['shift_fraction'], [-.0002, .0001])
            self.assertEqual(reference['overlap'], .9997)  # geometry alone is snapped
            reference.update(reference_stamp=2, shift_fraction=[0, 0])
            pane.load(frame, 'live', 'test')
            texts = [pane.canvas.itemcget(i, 'text') for i in pane.canvas.find_withtag('motion_text')]
            self.assertIn('参考已切换', texts[0])
            reference.update(shift_fraction=[-.25, 0])
            pane.load(frame, 'live', 'test')
            x, y = pane.offset
            width = pane.bitmap.width()
            vertical = [pane.canvas.coords(i) for i in pane.canvas.find_withtag('motion_boundary')
                        if pane.canvas.coords(i)[0] == pane.canvas.coords(i)[2]]
            self.assertEqual(len(vertical), 1)
            self.assertAlmostEqual(vertical[0][0], x+.75*width)
        finally:
            root.destroy()

    def test_overlay_clips_to_image_keeps_inset_and_does_not_modify_original(self):
        require_tk(self)
        from flakeid.manual.cameraui import LivePhotoPane
        root = tk.Tk()
        try:
            root.geometry('850x550')
            pane = LivePhotoPane(root)
            pane.pack(fill='both', expand=True)
            root.update()
            frame = np.full((480, 640, 3), 140, np.uint8)
            pane.motion = dict(valid=True, shift_fraction=[.4, -.3], overlap=.42, source='测试参考')
            pane.load(frame, 'live', 'test')
            self.assertTrue(pane.canvas.find_withtag('motion_boundary'))
            self.assertTrue(pane.canvas.find_withtag('motion_inset'))
            x, y = pane.offset
            w, h = pane.bitmap.width(), pane.bitmap.height()
            for item in pane.canvas.find_withtag('motion_boundary'):
                coords = pane.canvas.coords(item)
                self.assertTrue(all(x <= v <= x+w for v in coords[::2]))
                self.assertTrue(all(y <= v <= y+h for v in coords[1::2]))
            self.assertEqual(frame.min(), 140)
            self.assertEqual(frame.max(), 140)
            pane.motion.update(shift_fraction=[1.2, .1], overlap=0)
            pane.load(frame, 'live', 'test')
            self.assertTrue(pane.canvas.find_withtag('motion_inset'))
            self.assertFalse(pane.canvas.find_withtag('motion_boundary'))
            pane.motion['valid'] = False
            pane.load(frame, 'live', 'test')
            self.assertFalse(pane.canvas.find_withtag('motion_boundary'))
            self.assertFalse(pane.canvas.find_withtag('motion_inset'))
            texts = [pane.canvas.itemcget(i, 'text') for i in pane.canvas.find_withtag('motion_text')]
            self.assertIn('跟踪丢失', texts[0])
        finally:
            root.destroy()
