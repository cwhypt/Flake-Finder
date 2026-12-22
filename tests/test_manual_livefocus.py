import unittest

import cv2
import numpy as np

from flakeid.manual.livefocus import FocusMeter, frame_stats, sharpness
from test_manual import texture


class FocusTests(unittest.TestCase):
    def test_a5_clipping_hint_samples_original_pixels_without_modifying_frame(self):
        frame = np.full((1920, 2560, 3), 100, np.uint8)
        frame[:, :256] = 255
        reading = frame_stats(frame)
        self.assertAlmostEqual(reading['clipped'], .1, delta=.01)
        self.assertEqual(int(frame[0, 0, 0]), 255)
        self.assertEqual(int(frame[-1, -1, 0]), 100)

    def test_blur_lowers_sharpness_monotonically(self):
        image = texture()
        values = [sharpness(cv2.GaussianBlur(image, (0, 0), sigma) if sigma else image) for sigma in (0, 1, 2, 4)]
        self.assertEqual(values, sorted(values, reverse=True))
        self.assertGreater(values[0], 5 * values[-1])

    def test_meter_is_relative_to_recent_best_and_forgets(self):
        meter = FocusMeter(seconds=10)
        meter.update(100., 0)
        reading = meter.update(50., 5)
        self.assertAlmostEqual(reading['ratio'], .5)
        self.assertIn('偏软', FocusMeter.text(reading))
        self.assertIn('清晰', FocusMeter.text(meter.update(95., 6)))
        self.assertAlmostEqual(meter.update(40., 20)['ratio'], 1.0)    # the 100 is older than 10 s
        self.assertEqual(meter.update(0., 21)['ratio'], 0.0)
        self.assertEqual(FocusMeter(5).update(0., 0)['ratio'], 0.0)

    def test_flat_frame_does_not_crash(self):
        self.assertEqual(sharpness(np.full((100, 100, 3), 120, np.uint8)), 0.0)

    def sweep(self, sigmas, image=None, start=0.0, step=0.1):
        meter, image, now, reading = FocusMeter(), texture() if image is None else image, start, None
        for sigma in sigmas:
            reading = meter.observe(cv2.GaussianBlur(image, (0, 0), sigma) if sigma else image, now)
            now += step
        return meter, reading

    def test_turning_toward_focus_reads_sharper_and_past_it_reads_passed(self):
        coming = list(np.linspace(5, 0, 16))
        meter, reading = self.sweep(coming)
        self.assertEqual(reading['trend'], 'sharper')
        self.assertIn('在变清晰', FocusMeter.text(reading))
        self.assertFalse(reading['passed_peak'])
        now, image = 1.6, texture()
        for sigma in np.linspace(0, 5, 16):          # and on, past the sharpest point
            reading = meter.observe(cv2.GaussianBlur(image, (0, 0), sigma) if sigma else image, now)
            now += 0.1
        self.assertEqual(reading['trend'], 'softer')
        self.assertTrue(reading['passed_peak'])
        self.assertIn('往回转', FocusMeter.text(reading))

    def test_steady_focus_has_no_arrow(self):
        meter, reading = self.sweep([0] * 20)
        self.assertEqual(reading['trend'], 'steady')
        self.assertNotIn('在变', FocusMeter.text(reading))

    def test_moving_to_another_place_forgets_the_old_best(self):
        meter, _ = self.sweep([0] * 8)
        rng = np.random.RandomState(7)
        elsewhere = cv2.GaussianBlur(rng.randint(0, 255, (480, 640, 3)).astype(np.uint8), (0, 0), 6)    # another, softer place
        reading = meter.observe(elsewhere, 2.0)
        self.assertEqual(meter.resets, 1)
        self.assertEqual(reading['ratio'], 1.0)
        self.assertEqual(len(meter.history), 1)

    def test_blur_alone_is_not_a_new_place(self):
        meter, _ = self.sweep(list(np.linspace(0, 4, 12)))
        self.assertEqual(meter.resets, 0)

    def test_bare_substrate_falls_back_to_brightness_and_ignores_tiny_changes(self):
        meter, now = FocusMeter(), 0.0
        for level in [100, 101, 103, 106, 110, 114, 118, 120]:        # brightness climbs as the focus nears
            reading = meter.observe(np.full((240, 320, 3), level, np.uint8), now)
            now += 0.1
        self.assertTrue(reading['flat'])
        text = FocusMeter.text(reading)
        self.assertIn('没有纹理', text)
        self.assertIn('改看亮度', text)
        self.assertIn('最亮', text)
        meter = FocusMeter()
        for index in range(8):
            reading = meter.observe(np.full((240, 320, 3), 100 + (index % 2) * 0.2, np.uint8), index * .1)
        self.assertNotIn('改看亮度', FocusMeter.text(reading))       # a change under 0.5 % is no signal

    def test_saturation_is_flagged(self):
        frame = texture().copy()
        frame[:200] = 255
        self.assertGreater(frame_stats(frame)['clipped'], .25)
        reading = FocusMeter().observe(frame, 0.0)
        self.assertIn('过曝', FocusMeter.text(reading))
        self.assertNotIn('过曝', FocusMeter.text(FocusMeter().observe(texture(), 0.0)))

    def test_only_the_middle_of_the_frame_counts(self):
        image = texture().copy()
        edge = image.copy()
        edge[:, :60] = cv2.GaussianBlur(edge[:, :60], (0, 0), 6)
        self.assertAlmostEqual(frame_stats(image)['value'], frame_stats(edge)['value'], delta=0.05 * frame_stats(image)['value'])


if __name__ == '__main__':
    unittest.main()
