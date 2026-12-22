"""Stable capture must not imply map success, accept candidates, or retain stale frame status."""
import unittest

import cv2
import numpy as np

from flakeid.manual.livefeedback import StabilityGate, capture_delay, receipt, same_view, thumbnail


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(4)
        self.frame = rng.integers(30, 220, (360, 480, 3), dtype=np.uint8)
        self.reference = thumbnail(self.frame)

    def test_noise_is_tolerated_but_motion_brightness_and_low_texture_are_not(self):
        noisy = np.clip(self.frame.astype(np.int16) + np.random.default_rng(5).integers(-2, 3, self.frame.shape), 0, 255).astype(np.uint8)
        self.assertTrue(same_view(self.reference, thumbnail(noisy)))
        moved = cv2.warpAffine(self.frame, np.float32([[1, 0, 12], [0, 1, 0]]), (480, 360))
        self.assertFalse(same_view(self.reference, thumbnail(moved)))
        self.assertFalse(same_view(self.reference, thumbnail(self.frame + 8)))
        flat = thumbnail(np.full_like(self.frame, 140))
        self.assertFalse(same_view(flat, flat))
        dark = thumbnail(np.zeros_like(self.frame))
        self.assertFalse(same_view(dark, dark))

    def test_stability_uses_fixed_anchor_and_resets_on_cumulative_motion(self):
        gate = StabilityGate(seconds=1.2)
        self.assertFalse(gate.observe(self.reference, 0))
        self.assertFalse(gate.observe(self.reference, 1.1))
        self.assertTrue(gate.observe(self.reference, 1.3))
        moved = thumbnail(cv2.warpAffine(self.frame, np.float32([[1, 0, 10], [0, 1, 0]]), (480, 360)))
        self.assertFalse(gate.observe(moved, 1.4))
        self.assertFalse(gate.observe(moved, 2.5))
        self.assertTrue(gate.observe(moved, 2.7))
        np.testing.assert_array_equal(self.reference, thumbnail(self.frame))

    def test_default_triggers_on_two_distinct_frames_without_added_wait(self):
        gate = StabilityGate()
        self.assertEqual(gate.seconds, 0)
        self.assertFalse(gate.observe(self.reference, 0, stamp=10))
        self.assertFalse(gate.observe(self.reference, .05, stamp=10))
        self.assertTrue(gate.observe(self.reference, .067, stamp=11))
        moved = thumbnail(cv2.warpAffine(self.frame, np.float32([[1, 0, 12], [0, 1, 0]]), (480, 360)))
        self.assertFalse(gate.observe(moved, .13, stamp=12))
        self.assertTrue(gate.observe(moved, .2, stamp=13))

    def test_wait_configuration_rejects_invalid_and_accepts_zero(self):
        self.assertEqual(capture_delay('0'), 0)
        self.assertEqual(capture_delay('0.25'), .25)
        for value in ('nan', 'inf', '-1', '', 'abc', True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                capture_delay(value)

    def test_five_percent_overlap_is_not_subject_to_an_extra_margin(self):
        from flakeid.manual.liveposition import overlap_hint
        from flakeid.manual.config import Settings
        self.assertEqual(Settings().min_overlap, .05)
        position = dict(status='located', best_overlap=.05, covered=.05)
        self.assertTrue(overlap_hint(position, False, .05)['allowed'])
        position['best_overlap'] = .049
        self.assertFalse(overlap_hint(position, False, .05)['allowed'])

    def test_five_percent_strip_matches_without_accepting_tiny_clusters(self):
        from flakeid.manual.config import Settings
        from flakeid.manual.stitch import match_pair
        pts = np.array([[x, y] for x in np.linspace(10, 118, 6) for y in (200, 600, 1000, 1600)], np.float32)
        descriptors = np.eye(len(pts), dtype=np.float32)
        shape = (1920, 2560, 3)
        def match(points, shift):
            return match_pair((points + [shift, 0], descriptors), (points, descriptors), shape, shape, Settings())
        self.assertEqual(match(pts, 2432)['status'], 'matched')  # 128 / 2560 = 5%.
        self.assertEqual(match(pts, 2433)['reason'], 'too little overlap')
        cluster = pts.copy()
        cluster[:, 0] = np.linspace(10, 12, len(pts))
        self.assertEqual(match(cluster, 2432)['reason'], 'matches occupy too small an area')

    def test_green_requires_saved_analyzed_and_reliably_located_photo(self):
        for status in ('new_component', 'located', 'revisit'):
            self.assertEqual(receipt({}, dict(status=status), 'explore', [])[0], 'green')
        for status in ('unconnected', 'conflict', 'stale', 'manual', None):
            self.assertEqual(receipt({}, dict(status=status), 'explore', [])[0], 'red')
        self.assertEqual(receipt(dict(capture_analysis_error='bad light'), dict(status='located'), 'explore', [])[0], 'red')
        self.assertEqual(receipt(dict(map_warning='failed'), dict(status='located'), 'explore', [])[0], 'red')

    def test_candidates_require_operator_and_high_photos_still_require_ownership(self):
        self.assertEqual(receipt({}, dict(status='located'), 'explore', [dict()])[0], 'yellow')
        self.assertEqual(receipt({}, dict(status='conflict'), 'explore', [dict()])[0], 'red')
        color, text = receipt({}, None, 'detail', [])
        self.assertEqual(color, 'yellow')
        self.assertIn('明确确认照片归属', text)
