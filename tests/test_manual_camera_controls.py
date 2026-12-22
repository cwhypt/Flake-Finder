"""Driver controls are tested with simulated acknowledgements, never camera hardware."""
import unittest

import cv2

from flakeid.manual.camera import apply_controls, validate_controls, LiveCamera


class Driver:
    def __init__(self):
        self.calls = []
        self.values = {}

    def set(self, prop, value):
        self.calls.append((prop, value))
        self.values[prop] = value
        return prop != cv2.CAP_PROP_GAIN

    def get(self, prop):
        return 4000 if prop == cv2.CAP_PROP_WB_TEMPERATURE else self.values[prop]


class ControlTests(unittest.TestCase):
    def test_manual_modes_precede_values_and_readback_is_not_assumed(self):
        driver = Driver()
        report = apply_controls(driver, dict(exposure=-6, auto_exposure=False,
            gain=2, white_balance=4500, auto_white_balance=False), True)
        self.assertEqual(driver.calls[0], (cv2.CAP_PROP_AUTO_EXPOSURE, 0))
        self.assertLess(driver.calls.index((cv2.CAP_PROP_AUTO_WB, 0)),
                        driver.calls.index((cv2.CAP_PROP_WB_TEMPERATURE, 4500)))
        self.assertEqual(report['exposure']['status'], 'accepted')
        self.assertEqual(report['gain']['status'], 'rejected')
        self.assertEqual(report['white_balance']['status'], 'mismatch')
        self.assertEqual(report['white_balance']['readback'], 4000)

    def test_defaults_do_not_change_hardware_and_auto_encoding_is_backend_specific(self):
        driver = Driver()
        self.assertEqual(apply_controls(driver, {}, True), {})
        self.assertEqual(driver.calls, [])
        self.assertEqual(apply_controls(driver, {'auto_exposure': True}, False)
                         ['auto_exposure']['status'], 'backend_unsupported')
        self.assertEqual(driver.calls, [])
        apply_controls(driver, {'auto_exposure': True}, True)
        self.assertEqual(driver.calls, [(cv2.CAP_PROP_AUTO_EXPOSURE, 1)])

    def test_invalid_controls_are_rejected_before_spawning_driver(self):
        for controls in ({'exposure': -5}, {'auto_exposure': True, 'exposure': -5},
                         {'white_balance': 4500}, {'gain': 'nan'}, {'gain': 'inf'},
                         {'gain': True}, {'gain': 'abc'}, {'auto_white_balance': 1},
                         {'unknown': 1}):
            with self.subTest(controls=controls):
                with self.assertRaises(ValueError):
                    LiveCamera({'controls': controls})
        self.assertEqual(validate_controls({'gain': '2.5'}), {'gain': 2.5})

    def test_unreadable_or_throwing_driver_does_not_break_feed(self):
        driver = Driver()
        driver.get = lambda prop: float('nan')
        self.assertEqual(apply_controls(driver, {'gain': 1}, True)['gain']['status'], 'rejected')
        def fail(prop, value):
            raise cv2.error('unsupported')
        driver.set = fail
        self.assertEqual(apply_controls(driver, {'gain': 1}, True)['gain']['status'], 'error')
