"""Stable capture must not imply map success, accept candidates, or retain stale frame status."""
import unittest

import cv2
import numpy as np

from flakeid.manual.livefeedback import StabilityGate, receipt, same_view, thumbnail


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
        gate = StabilityGate()
        self.assertFalse(gate.observe(self.reference, 0))
        self.assertFalse(gate.observe(self.reference, 1.1))
        self.assertTrue(gate.observe(self.reference, 1.3))
        moved = thumbnail(cv2.warpAffine(self.frame, np.float32([[1, 0, 10], [0, 1, 0]]), (480, 360)))
        self.assertFalse(gate.observe(moved, 1.4))
        self.assertFalse(gate.observe(moved, 2.5))
        self.assertTrue(gate.observe(moved, 2.7))
        np.testing.assert_array_equal(self.reference, thumbnail(self.frame))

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
