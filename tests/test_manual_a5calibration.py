"""Measured A5 scales, resolution boundaries and recoverable capture provenance."""
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from flakeid.manual.calibration import (calibrated_capture_context, calibrated_settings,
                                       install_a5_calibrations, save_calibration)
from flakeid.manual.config import Settings
from flakeid.manual.project import Project
from test_manual import TEST_TMP


class A5CalibrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder = Path(self.temp.name)
        self.project = Project.create(self.folder / 'project.json')

    def tearDown(self):
        self.temp.cleanup()

    def test_measured_scales_persist_and_only_apply_at_original_resolution(self):
        install_a5_calibrations(self.project)
        self.project.save()
        loaded = Project.load(self.project.path)
        for objective, value in [('10x', .607), ('20x', .305), ('50x', .1214)]:
            with self.subTest(objective=objective):
                self.assertEqual(calibrated_settings(loaded, Settings(objective=objective), 2560, 1920).pixel_um, value)
                self.assertIsNone(calibrated_settings(loaded, Settings(objective=objective, pixel_um=value), 1280, 960).pixel_um)
                self.assertIsNone(calibrated_settings(loaded, Settings(objective=objective), 1920, 2560).pixel_um)
        self.assertIsNone(calibrated_settings(loaded, Settings(objective='5x'), 2560, 1920).pixel_um)

    def test_operator_calibration_wins_and_install_does_not_rewrite_photos(self):
        settings = Settings(objective='20x')
        save_calibration(self.project, settings, .31, 1280, 960, dict(method='operator'))
        self.project.data['images'].append(dict(settings=asdict(Settings()), screening_warning='old result'))
        old_images = deepcopy(self.project.data['images'])
        install_a5_calibrations(self.project)
        install_a5_calibrations(self.project)
        self.assertEqual(self.project.data['images'], old_images)
        self.assertEqual(calibrated_settings(self.project, settings, 1280, 960).pixel_um, .31)
        self.assertIsNone(calibrated_settings(self.project, settings, 2560, 1920).pixel_um)
        self.assertEqual(self.project.data['objective_calibrations']['20x']['source'], dict(method='operator'))

    def test_no_real_calibrations_seeded_into_demo_or_replay(self):
        for flag in ('simulation', 'offline_replay'):
            with self.subTest(flag=flag):
                self.project.data[flag] = True
                install_a5_calibrations(self.project)
                self.assertNotIn('objective_calibrations', self.project.data)
                self.project.data.pop(flag)

    def test_capture_journal_recovers_scale_and_source_without_checkpoint(self):
        from flakeid.manual.acquisition import FolderInbox, import_capture
        from flakeid.manual.camera import queue_snapshot
        install_a5_calibrations(self.project)
        context = dict(settings=asdict(Settings()), objective='10x', exploration_objective='10x',
                       sample_group='A', target_id=None, mode='explore')
        frozen = calibrated_capture_context(self.project, context, 2560, 1920)
        self.assertIsNone(context['settings']['pixel_um'])
        self.assertEqual(frozen['settings']['pixel_um'], .607)
        self.assertTrue(frozen['pixel_calibration']['applied'])
        self.assertEqual(frozen['pixel_calibration']['source']['pitch_um'], 40)
        inbox_folder = self.folder / 'camera'
        inbox_folder.mkdir()
        entry = queue_snapshot(FolderInbox(inbox_folder), np.full((1920, 2560, 3), 120, np.uint8), frozen, {})
        recovered = FolderInbox(inbox_folder).entries[entry['path']]
        self.assertEqual(recovered['context']['pixel_calibration'], frozen['pixel_calibration'])
        result = import_capture(self.project, recovered, defer_analysis=True)
        record = result['project'].image(result['image_id'])
        self.assertEqual(record['settings']['pixel_um'], .607)
        self.assertEqual(record['capture_intent']['pixel_calibration'], frozen['pixel_calibration'])
        # Both the copied original and the independent intent journal are still available.
        self.assertTrue(result['project'].asset(record['file']).is_file())
        journal = json.loads(Path(entry['path'] + '.intent.json').read_text(encoding='utf-8'))
        self.assertEqual(journal['entry']['context'], recovered['context'])

    def test_mismatched_capture_records_disabled_calibration(self):
        install_a5_calibrations(self.project)
        frozen = calibrated_capture_context(self.project, dict(settings=asdict(Settings(pixel_um=.607))), 1280, 960)
        self.assertIsNone(frozen['settings']['pixel_um'])
        self.assertFalse(frozen['pixel_calibration']['applied'])


if __name__ == '__main__':
    unittest.main()
