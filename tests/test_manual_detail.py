from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from flakeid.manual.analysis import analyze_record
from flakeid.manual.calibration import line_scale, save_calibration, calibrated_settings
from flakeid.manual.config import Settings
from flakeid.manual.contrast import detect
from flakeid.manual.detail import analyze
from flakeid.manual.images import write_image
from flakeid.manual.project import Project
from flakeid.manual.screening import ScreeningUnavailable, set_sample_info
from test_manual import TEST_TMP


def photo():
    image = np.full((480, 640, 3), 150, np.uint8)
    image[110:370, 170:470] = [130, 110, 90]
    return image


class DetailTests(unittest.TestCase):
    def setUp(self):
        self.image = photo()
        self.settings = Settings(objective='50x', pixel_um=.25)
        self.info = dict(material='graphite', oxide_nm=285)
        self.detection = detect(self.image, self.settings, substrate_rois=[[20, 20, 80, 80]])

    def run_detail(self, settings=None, profile=None, detection=None):
        return analyze(self.image, settings or self.settings, self.info, detection or self.detection, profile)

    def test_real_objective_and_no_legacy_stage_scale_or_raw_model(self):
        with patch('flakeid.hundred._M100', side_effect=AssertionError('legacy matrix used')), \
             patch('flakeid.screen100._M100', side_effect=AssertionError('legacy matrix used')), \
             patch('flakeid.screen100.sensitivity', side_effect=AssertionError('RAW model used')):
            result = self.run_detail()
        report = result['report']
        self.assertEqual(report['objective'], '50x')
        self.assertFalse(report['model_features'])
        self.assertTrue(report['found'])
        self.assertGreater(report['regions']['terrace_um2'], 100)
        self.assertGreaterEqual(report['clean_um2'], 0)
        self.assertIsNone(report['verdict']['layers'])
        self.assertEqual(report['verdict']['tier'], 'review')
        self.assertFalse(report['verified'])
        # Legacy overlay already returns BGR; the substrate must retain its channels.
        np.testing.assert_array_equal(result['overlay'][30, 30], self.image[30, 30])

    def test_only_an_explicit_50x_colour_path_can_produce_a_verdict(self):
        report = self.run_detail()['report']
        c = [report['features'][key] for key in ('con_r', 'con_g', 'con_b')]
        profile = dict(path={'50x': [[0, 0, 0], c]}, path_layers={'50x': [0, 4]}, tol={'50x': .02})
        calibrated = self.run_detail(profile=profile)['report']
        self.assertAlmostEqual(calibrated['verdict']['layers'], 4, places=2)
        self.assertFalse(calibrated['verified'])
        other = dict(path={'100x': [[0, 0, 0], c]}, path_layers={'100x': [0, 4]})
        self.assertIsNone(self.run_detail(profile=other)['report']['verdict']['layers'])

    def test_missing_scale_does_not_silently_use_original_100x_scale(self):
        with self.assertRaisesRegex(ScreeningUnavailable, 'pixel size'):
            self.run_detail(Settings(objective='50x'))
        with self.assertRaisesRegex(ScreeningUnavailable, '50x objective'):
            self.run_detail(Settings(objective='100x', pixel_um=.25))

    def test_physical_area_changes_with_measured_scale_and_exclusions_reduce_clean_area(self):
        first = self.run_detail()['report']['regions']['terrace_um2']
        bigger = self.run_detail(Settings(objective='50x', pixel_um=.5))['report']['regions']['terrace_um2']
        self.assertGreater(bigger, 3*first)
        detection = detect(self.image, self.settings, substrate_rois=[[20, 20, 80, 80]],
                           exclude_rois=[[305, 100, 25, 280]])
        from flakeid import screen100
        f, reg, extra = screen100.features(self.image[..., ::-1].astype(np.float32), 'graphite', 285, 0,
                                           substrate=[150]*3, pixel_um=.25, model_features=False)
        # Exercise exclusion of an otherwise clean proposed mask independently of
        # the original defect detector's conservative judgement of hard edges.
        reg['score100'] = dict(clean_um2=2500, clean_d_um=50, poly=[[200, 150, 430, 150, 430, 330, 200, 330]])
        with patch('flakeid.screen100.features', return_value=(f, reg, extra)):
            result = self.run_detail(detection=detection)['report']
        self.assertLess(result['clean_um2'], 2500)
        self.assertGreater(result['clean_um2'], 0)
        mask = np.zeros(self.image.shape[:2], np.uint8)
        for p in result['regions']['score100']['poly']:
            cv2.fillPoly(mask, [np.round(np.array(p).reshape(-1, 2)).astype(np.int32)], 1)
        self.assertFalse(mask[100:380, 305:330].any())

    def test_original_default_scale_remains_available_to_original_callers(self):
        from flakeid.hundred import analyse, _M100
        rgb = self.image[..., ::-1].astype(np.float32)
        implicit = analyse(rgb, substrate=[150, 150, 150])[2]
        explicit = analyse(rgb, substrate=[150, 150, 150], pixel_um=float(np.sqrt(abs(np.linalg.det(_M100())))))[2]
        self.assertEqual(implicit, explicit)

    def test_bare_substrate_cannot_be_accepted_as_a_clean_flake(self):
        image = np.full_like(self.image, 150)
        detection = detect(image, self.settings)
        report = analyze(image, self.settings, self.info, detection)['report']
        self.assertFalse(report['found'])
        self.assertEqual(report['clean_um2'], 0)
        self.assertEqual(report['verdict']['tier'], 'review')
        self.assertIsNone(report['verdict']['layers'])


class UnifiedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder = Path(self.temp.name)
        self.project = Project.create(self.folder / 'project.json')
        self.path = self.folder / '50x test.png'
        self.image = photo()
        write_image(self.path, self.image)
        self.settings = Settings(objective='50x', pixel_um=.25)
        self.record = self.project.add_image(self.path, self.settings)
        self.record.update(sample_group='wafer A', substrate_rois=[[20, 20, 80, 80]])
        set_sample_info(self.project, 'wafer A', 'graphite', 285)

    def tearDown(self):
        self.temp.cleanup()

    def test_detail_report_survives_project_reload_and_fallback_clears_stale_report(self):
        result = analyze_record(self.project, self.record, self.image, self.settings)
        self.assertEqual(result['analysis_mode'], 'detail50')
        self.project.save()
        loaded = Project.load(self.project.path)
        self.assertEqual(loaded.image(self.record['id'])['detail_analysis']['objective'], '50x')
        result = analyze_record(self.project, self.record, self.image, Settings(objective='50x'))
        self.assertEqual(result['analysis_mode'], 'contrast')
        self.assertNotIn('detail_analysis', self.record)
        self.assertIn('pixel size', self.record['detail_warning'])
        self.assertGreater(len(result['candidates']), 0)

    def test_calibration_is_per_objective_and_resolution_and_persists(self):
        scale = line_scale([[10, 20], [210, 20]], 50)
        self.assertEqual(scale, .25)
        save_calibration(self.project, self.settings, scale, 640, 480, dict(method='test'))
        self.project.save()
        loaded = Project.load(self.project.path)
        self.assertEqual(calibrated_settings(loaded, Settings(objective='50x'), 640, 480).pixel_um, .25)
        self.assertIsNone(calibrated_settings(loaded, Settings(objective='50x', pixel_um=.25), 1280, 960).pixel_um)
        self.assertIsNone(calibrated_settings(loaded, Settings(objective='10x'), 640, 480).pixel_um)
        self.assertEqual(loaded.data['capture_profiles']['50x']['pixel_um'], .25)
        for points, length in (([[0, 0], [1, 0]], 10), ([[0, 0], [10, 0]], 0), ([[0, 0], [10, 0]], float('nan'))):
            with self.assertRaises(ValueError):
                line_scale(points, length)

    def test_zero_ranked_candidates_keeps_blobs_and_exclusions_cannot_be_ranked(self):
        c = dict(candidate_id=1, bbox_x=200, bbox_y=200, bbox_w=30, bbox_h=30)
        ranked = dict(candidates=[c], warnings=[], n_targets=1)
        self.record['exclude_rois'] = [[205, 205, 10, 10]]
        with patch('flakeid.manual.screening.screen', return_value=ranked):
            result = analyze_record(self.project, self.record, self.image, Settings(objective='10x', pixel_um=.5))
        self.assertEqual(result['analysis_mode'], 'rhombo')
        self.assertEqual(result['candidates'], [])
        self.assertGreater(len(result['blob_candidates']), 0)
        self.assertEqual(self.record['detection_proposals'], [])
        self.assertGreater(len(self.record['blob_proposals']), 0)


if __name__ == '__main__':
    unittest.main()
