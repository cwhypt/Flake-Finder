import unittest

import cv2
import numpy as np

from flakeid.manual.livefocus import FocusMeter, sharpness
from test_manual import texture


class FocusTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
