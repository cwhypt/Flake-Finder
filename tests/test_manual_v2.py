"""Ground-truth and workflow regression checks for regions, projects and cross-objective search."""
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from tkhelper import tk, require_tk

import cv2
import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.contrast import detect, measure_regions, export
from flakeid.manual.images import write_image
from flakeid.manual.project import Project
from flakeid.manual.register import match_views, objective_magnification, project_search
from flakeid.manual.stitch import features
from test_manual import TEST_TMP, texture


class BackgroundTests(unittest.TestCase):
    def test_threshold_does_not_change_background_or_noise(self):
        rng = np.random.default_rng(4)
        image = np.clip(150 + rng.normal(0, 2, (280, 340, 3)), 0, 255).astype(np.uint8)
        image[80:150, 100:170] -= 20
        low = detect(image, Settings(min_contrast=.02))
        high = detect(image, Settings(min_contrast=.14))
        np.testing.assert_allclose(low['contrast'], high['contrast'], equal_nan=True)
        np.testing.assert_allclose(low['noise_rgb'], high['noise_rgb'])
        self.assertGreaterEqual(high['threshold'], low['threshold'])
        self.assertTrue(np.all((high['candidate_mask'] > 0) <= (low['candidate_mask'] > 0)))

    def test_noise_estimate_ignores_slow_illumination_and_offset_regions(self):
        rng = np.random.default_rng(9)
        yy, xx = np.mgrid[:300, :400]
        base = 145 + xx * .02 + yy * .01
        image = np.clip(base[..., None] + rng.normal(0, 2, (300, 400, 3)), 0, 255).astype(np.uint8)
        image[100:150, 150:200] -= 20
        result = detect(image, Settings())
        np.testing.assert_allclose(result['noise_rgb'], [2 / 150] * 3, atol=.004)

    def test_multiple_substrate_regions_fit_a_plane(self):
        yy, xx = np.mgrid[:240, :320]
        base = (130 + xx * .08 + yy * .06)
        image = np.repeat(base[..., None], 3, axis=2)
        image[90:140, 140:190] *= .9
        image = np.uint8(image)
        result = detect(image, Settings(), substrate_rois=[[20, 20, 30, 30], [250, 20, 30, 30], [20, 180, 30, 30]])
        self.assertEqual(result['background_method'], 'manual_plane')
        np.testing.assert_allclose(np.median(result['contrast'][100:130, 150:180], axis=(0, 1)), [-.1] * 3, atol=.01)

    def test_exclusion_removes_an_artifact_from_detection_and_noise(self):
        image = np.full((180, 220, 3), 150, np.uint8)
        image[50:120, 60:100] = 100
        result = detect(image, Settings(), exclude_rois=[[55, 45, 50, 80]])
        self.assertEqual(result['candidates'], [])
        self.assertTrue(np.isnan(result['contrast'][50:120, 60:100]).all())

    def test_substrate_excluded_from_analysis_is_reported(self):
        image = np.full((120, 150, 3), 150, np.uint8)
        with self.assertRaisesRegex(ValueError, 'usable pixels'):
            detect(image, Settings(), substrate_rois=[[20, 20, 30, 30]], exclude_rois=[[20, 20, 30, 30]])

    def test_manual_measurements_report_valid_pixels_and_signed_channels(self):
        image = np.full((150, 180, 3), 150, np.uint8)
        image[60:90, 70:110] = [150, 135, 165]
        result = detect(image, Settings(), substrate_rois=[[10, 10, 30, 30]])
        values = measure_regions(result, [[75, 65, 20, 20]])[0]
        self.assertEqual(values['valid_pixels'], 400)
        np.testing.assert_allclose(values['contrast_rgb'], [.1, -.1, 0], atol=1e-5)
        self.assertNotIn('layers', values)

    def test_sift_exclusion_masks_block_features(self):
        image = texture()
        points, descriptors = features(image, Settings(), [[0, 0, image.shape[1], image.shape[0]]])
        self.assertEqual(len(points), 0)
        self.assertTrue(descriptors is None or len(descriptors) == 0)


class RegistrationTests(unittest.TestCase):
    def test_known_scale_and_position(self):
        low = texture()
        high = cv2.resize(low[250:450, 350:650], (1500, 1000), interpolation=cv2.INTER_CUBIC)
        report = match_views(low, high, 5)
        self.assertEqual(report['status'], 'needs_confirmation', report)
        self.assertGreater(report['suggestions'][0]['ncc'], .9)
        np.testing.assert_allclose(report['suggestions'][0]['rect_px'], [350, 250, 300, 200], atol=2)

    def test_textureless_views_are_not_forced_to_a_position(self):
        low = np.full((300, 400, 3), 150, np.uint8)
        high = np.full((300, 400, 3), 120, np.uint8)
        self.assertEqual(match_views(low, high, 5)['status'], 'no_match')

    def test_repeated_structure_reports_ambiguity(self):
        patch = texture()[:180, :240]
        low = np.full((500, 900, 3), 150, np.uint8)
        low[70:250, 30:270] = patch
        low[70:250, 530:770] = patch
        high = cv2.resize(patch, (1200, 900), interpolation=cv2.INTER_CUBIC)
        report = match_views(low, high, 5)
        self.assertEqual(report['status'], 'ambiguous', report)

    def test_full_exclusions_produce_no_match(self):
        low = texture()
        self.assertEqual(match_views(low, low, 5, low_exclusions=[[0, 0, 1000, 720]])['status'], 'no_match')

    def test_numeric_objective_labels_and_ratio_validation(self):
        self.assertEqual(objective_magnification(' 50x '), 50)
        self.assertEqual(objective_magnification('6.3X'), 6.3)
        for label in ('camera', '0x', 'nanx'):
            with self.assertRaises(ValueError):
                objective_magnification(label)
        with self.assertRaises(ValueError):
            match_views(texture(), texture(), float('nan'))


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)
        self.low_path = self.root / '10x sample.png'
        self.high_path = self.root / '50x sample.png'
        low = texture()
        write_image(self.low_path, low)
        write_image(self.high_path, cv2.resize(low[250:450, 350:650], (1500, 1000), interpolation=cv2.INTER_CUBIC))
        self.project = Project.create(self.root / 'portable/project.json')
        self.low = self.project.add_image(self.low_path, Settings(objective='10x'))
        self.high = self.project.add_image(self.high_path, Settings(objective='50x'))
        self.project.save()

    def tearDown(self):
        self.temp.cleanup()

    def test_portable_project_keeps_ids_regions_and_assets_after_source_removal(self):
        p = self.project
        p.add_region(self.low['id'], 'substrate', [10, 10, 30, 30])
        p.add_region(self.low['id'], 'exclude', [100, 20, 50, 30])
        p.add_region(self.high['id'], 'measurement', [400, 300, 30, 30])
        target = p.add_region(self.low['id'], 'candidate', [400, 300, 30, 30])
        link = p.add_link(self.low['id'], self.high['id'], [350, 250, 300, 200], .95, 'search')
        p.review_link(link['id'], 'confirmed', target['id'])
        p.save()
        moved = self.root / 'moved'
        shutil.copytree(p.path.parent, moved)
        self.low_path.unlink()
        self.high_path.unlink()
        restored = Project.load(moved / 'project.json')
        self.assertEqual(restored.data, p.data)
        self.assertTrue(restored.asset(restored.image(self.low['id'])['file']).is_file())

    def test_identical_import_does_not_duplicate_or_change_settings(self):
        again = self.project.add_image(self.low_path, Settings(objective='10x', min_contrast=.1))
        self.assertEqual(again['id'], self.low['id'])
        self.assertEqual(again['settings']['min_contrast'], .06)
        with self.assertRaisesRegex(ValueError, 'different objective'):
            self.project.add_image(self.low_path, Settings(objective='50x'))

    def test_missing_or_changed_assets_are_detected(self):
        asset = self.project.asset(self.low['file'])
        write_image(asset, np.full((720, 1000, 3), 140, np.uint8))
        with self.assertRaisesRegex(ValueError, 'checksum'):
            Project.load(self.project.path)
        asset.unlink()
        with self.assertRaisesRegex(ValueError, 'missing'):
            Project.load(self.project.path)

    def test_failed_save_preserves_previous_json(self):
        before = self.project.path.read_bytes()
        self.low['settings']['min_contrast'] = float('nan')
        with self.assertRaises(ValueError):
            self.project.save()
        self.assertEqual(self.project.path.read_bytes(), before)

    def test_save_survives_a_transient_windows_rename_lock(self):
        from unittest.mock import patch
        import os
        replace = os.replace
        calls = []
        def locked_once(source, destination):
            calls.append(source)
            if len(calls) == 1:
                raise PermissionError('temporary scanner lock')
            return replace(source, destination)
        with patch('flakeid.manual.project.os.replace', side_effect=locked_once):
            self.project.save()
        self.assertEqual(Project.load(self.project.path).data, self.project.data)

    def test_search_does_not_confirm_or_mutate_links(self):
        report = project_search(self.project, self.high['id'], [self.low['id']], log=lambda _: None)
        self.assertEqual(report['status'], 'needs_confirmation')
        self.assertEqual(self.project.data['links'], [])
        self.assertEqual(report['suggestions'][0]['low_id'], self.low['id'])

    def test_confirming_a_new_position_preserves_old_decision_as_rejected(self):
        first = self.project.add_link(self.low['id'], self.high['id'], [350, 250, 300, 200], .95, 'search')
        second = self.project.add_link(self.low['id'], self.high['id'], [352, 251, 300, 200], .93, 'search')
        self.project.review_link(first['id'], 'confirmed')
        self.project.review_link(second['id'], 'confirmed')
        self.assertEqual(first['status'], 'rejected')
        self.assertEqual(second['status'], 'confirmed')
        self.project.save()

    def test_candidate_outside_field_cannot_be_associated(self):
        c = self.project.add_region(self.low['id'], 'candidate', [20, 20, 40, 40])
        link = self.project.add_link(self.low['id'], self.high['id'], [350, 250, 300, 200])
        with self.assertRaisesRegex(ValueError, 'intersect'):
            self.project.review_link(link['id'], 'confirmed', c['id'])

    def test_outside_asset_path_cannot_escape_project(self):
        with self.assertRaisesRegex(ValueError, 'inside the project'):
            self.project.asset('../outside.png')

    def test_search_respects_sample_groups(self):
        self.low['sample_group'] = 'wafer A'
        self.high['sample_group'] = 'wafer B'
        report = project_search(self.project, self.high['id'], log=lambda _: None)
        self.assertEqual(report['status'], 'no_match')
        with self.assertRaisesRegex(ValueError, 'sample / chip group'):
            project_search(self.project, self.high['id'], [self.low['id']], log=lambda _: None)

    def test_outside_and_nonfinite_link_rectangles_are_rejected(self):
        for rect in ([990, 700, 50, 50], [0, 0, float('nan'), 10], [0, 0, 0, 10]):
            with self.assertRaises(ValueError):
                self.project.add_link(self.low['id'], self.high['id'], rect)

    def test_desktop_manual_position_and_target_survive_reopen(self):
        require_tk(self)
        from types import SimpleNamespace
        from flakeid.manual.desktop import Desktop
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk display unavailable')
        root.withdraw()
        try:
            app = Desktop(root)
            app.attach_project(self.project)
            root.update_idletasks()
            target = self.project.add_region(self.low['id'], 'candidate', [400, 300, 30, 30])
            self.project.save()
            app.select_id(self.high['id'])
            app.low_choice.current(app.low_ids.index(self.low['id']) + 1)
            app.manual_position()
            self.assertEqual(app.current_id, self.low['id'])
            fx, fy = app.display_factor
            app.start_roi(SimpleNamespace(x=350 / fx, y=250 / fy))
            app.end_roi(SimpleNamespace(x=650 / fx, y=450 / fy))
            self.assertEqual(self.project.data['links'][-1]['status'], 'manual')
            app.link_list.selection_set(len(app.link_rows) - 1)
            app.target_choice.current(app.target_ids.index(target['id']))
            app.review('confirmed')
            app.region_list.selection_set(0)
            app.redraw_region()
            fx, fy = app.display_factor
            app.start_roi(SimpleNamespace(x=410 / fx, y=310 / fy))
            app.end_roi(SimpleNamespace(x=440 / fx, y=340 / fy))
            self.assertEqual(self.project.data['candidates'][0]['id'], target['id'])
            self.assertEqual(self.project.data['links'][-1]['status'], 'suggested')
            app.link_list.selection_set(0)
            app.target_choice.current(app.target_ids.index(target['id']))
            app.review('confirmed')
            restored = Project.load(self.project.path)
            self.assertEqual(restored.data['links'][-1]['candidate_id'], target['id'])
            self.assertEqual(restored.data['links'][-1]['status'], 'confirmed')
            self.assertEqual(restored.data['candidates'][0]['id'], target['id'])
            app.group.set('corrected sample')
            app.save_project()
            self.assertEqual(Project.load(self.project.path).data['links'][-1]['status'], 'rejected')
        finally:
            root.destroy()


if __name__ == '__main__':
    unittest.main()
