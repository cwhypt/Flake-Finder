from copy import deepcopy
import json
from pathlib import Path
import tempfile
from tkhelper import tk, require_tk
import unittest

import cv2
import numpy as np

from flakeid import rhombo as RH
from flakeid.manual import colourcal as CC, screening
from flakeid.manual.analysis import analyze_record
from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.project import Project
from test_manual import TEST_TMP


class ColourTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder = Path(self.temp.name)
        self.project = Project.create(self.folder/'project.json')
        self.settings = Settings(objective='50x', pixel_um=.25)
        self.rgb = np.tile(np.array([150, 130, 120], np.uint8), (480, 640, 1))
        self.rgb[100:200, 80:200] = [120, 117, 117]
        self.rgb[280:400, 400:540] = [90, 105, 114]
        self.record = self.add_photo('fit.png', self.rgb)
        screening.set_sample_info(self.project, 'wafer A', 'graphite', 285)
        self.project.save()

    def tearDown(self):
        self.temp.cleanup()

    def add_photo(self, name, rgb, settings=None):
        path = self.folder/name
        write_image(path, rgb[..., ::-1].copy())
        record = self.project.add_image(path, settings or self.settings)
        record.update(sample_group='wafer A', substrate_rois=[[20, 20, 40, 40]])
        return record

    def fit(self, trusted=True):
        a = CC.add_sample(self.project, self.record['id'], [100, 120, 20, 20], 2, 'fit', trusted, 'Synthetic known-colour fixture')
        b = CC.add_sample(self.project, self.record['id'], [430, 310, 20, 20], 4, 'fit', trusted, 'Synthetic known-colour fixture')
        return a, b

    def test_50x_extraction_matches_legacy_mode3_colour_and_is_not_contaminated_by_overlay(self):
        sample = CC.add_sample(self.project, self.record['id'], [100, 120, 10, 10], 2, 'fit', False, 'Other-agent estimate, unverified')
        expected = np.array([120, 117, 117])/np.array([150, 130, 120])-1
        np.testing.assert_allclose(sample['contrast'], expected, atol=.001)
        self.assertFalse(sample['trusted'])
        self.assertEqual(sample['scope']['objective'], '50x')
        np.testing.assert_allclose(sample['contrast_iqr'], 0, atol=.001)
        self.record['exclude_rois'] = [[400, 280, 80, 80]]
        with self.assertRaisesRegex(ValueError, 'excluded'):
            CC.add_sample(self.project, self.record['id'], [430, 310, 10, 10], 4, 'fit', True, 'Known fixture')

    def test_fit_validation_are_separated_by_original_image_content(self):
        self.fit()
        with self.assertRaisesRegex(ValueError, 'other split'):
            CC.add_sample(self.project, self.record['id'], [120, 140, 10, 10], 2, 'validation', True, 'Same image is not independent')
        other = self.rgb.copy()
        other[100:200, 80:200] = [105, 111, 114]
        record = self.add_photo('validation.png', other)
        CC.add_sample(self.project, record['id'], [100, 120, 10, 10], 3, 'validation', True, 'Synthetic held-out image')
        version = CC.build_version(self.project, CC.scope(self.project, self.record), 'fixture')
        self.assertEqual(version['metrics']['independent_count'], 1)
        self.assertEqual(version['metrics']['independent_image_count'], 1)
        self.assertLess(version['metrics']['mean_absolute_error_layers'], .15)
        self.assertFalse(version['verified'])
        self.assertEqual(CC.state(self.project)['active'], {})

    def test_unverified_references_require_explicit_fit_and_remain_source_scoped(self):
        self.fit(False)
        s = CC.scope(self.project, self.record)
        with self.assertRaisesRegex(ValueError, 'two distinct'):
            CC.build_version(self.project, s, 'default rejects unverified')
        version = CC.build_version(self.project, s, 'experimental', include_unverified=True)
        self.assertTrue(version['source_only'])
        CC.set_active(self.project, '50x', version['id'])
        profile = screening.active_profile(self.project, self.record)
        self.assertIn('50x', profile['path'])
        self.assertNotIn('100x', profile['path'])
        other = self.rgb.copy()
        other[10, 10, 0] -= 1
        record = self.add_photo('unseen.png', other)
        with self.assertRaisesRegex(ValueError, 'restricted'):
            screening.active_profile(self.project, record)
        result = analyze_record(self.project, record, other[..., ::-1].copy(), self.settings)
        self.assertEqual(result['analysis_mode'], 'contrast')
        self.assertIn('restricted', record['detail_warning'])

    def test_labelled_anchors_never_narrow_the_screening_layer_window(self):
        self.fit()
        scope = CC.scope(self.project, self.record)
        version = CC.build_version(self.project, scope, 'two anchors')
        self.assertNotIn('window_layers', version['profile'])
        self.assertEqual(version['anchor_layers'], [2, 4])
        CC.set_active(self.project, '50x', version['id'])
        self.assertNotIn('window_layers', CC.resolve(self.project, self.record, {}))
        base = dict(window_layers=[3, 25])
        self.assertEqual(CC.resolve(self.project, self.record, base)['window_layers'], [3, 25])
        # a version saved by the older code carries the span of its anchors: it is ignored too
        version['profile']['window_layers'] = [2, 4]
        self.assertEqual(CC.resolve(self.project, self.record, base)['window_layers'], [3, 25])
        self.assertNotIn('window_layers', CC.resolve(self.project, self.record, {}))

    def test_scope_mismatch_does_not_silently_fall_back_to_a_different_camera_path(self):
        self.fit()
        version = CC.build_version(self.project, CC.scope(self.project, self.record), 'camera A')
        CC.set_active(self.project, '50x', version['id'])
        self.record['settings']['pixel_um'] = .5
        with self.assertRaisesRegex(ValueError, 'does not match'):
            screening.active_profile(self.project, self.record)
        self.record['settings']['pixel_um'] = .25
        self.project.data['camera_setup'] = 'different camera optics'
        with self.assertRaisesRegex(ValueError, 'does not match'):
            screening.active_profile(self.project, self.record)

    def test_endpoint_guard_does_not_extrapolate_and_restores_original_function(self):
        profile = dict(path={'10x': [[0,0,0], [-.2,0,0], [-.4,0,0]]}, path_layers={'10x': [0,2,4]},
                       tol={'10x': .06}, support_guard=True)
        result = CC.evaluate([-.42,0,0], profile, '10x')
        self.assertEqual(result['status'], 'outside_support')
        self.assertIsNone(result['layers'])
        original = RH.layers_of
        with screening.applied(profile):
            thin, layers = RH.layers_of(np.array([[-.3,0,0],[-.42,0,0]]))
            self.assertTrue(thin[0])
            self.assertFalse(thin[1])
            self.assertTrue(np.isnan(layers[1]))
        self.assertIs(RH.layers_of, original)
        # A turning colour path must not reject an interior branch as endpoint extrapolation.
        bent = np.array([[0,0,0],[-.4,-.2,0],[-.2,-.4,.1]], np.float32)
        self.assertTrue(CC.within_support(bent[1], bent))

    def test_drift_distinguishes_channel_ratios_from_exposure_and_never_changes_samples(self):
        a, b = self.fit()
        old = deepcopy(a)
        colour, bright = deepcopy(a), deepcopy(b)
        colour['substrate_rgb'][0] *= 1.2
        bright['substrate_rgb'] = (np.array(bright['substrate_rgb'])*1.2).tolist()
        rows = CC.drift([colour, bright], a)
        self.assertTrue(rows[0]['warning'])
        self.assertFalse(rows[1]['warning'])
        self.assertTrue(rows[1]['exposure_warning'])
        self.assertEqual(a, old)

    def test_enabled_version_feeds_50x_analysis_and_records_drift_without_adjusting_colours(self):
        self.fit()
        version = CC.build_version(self.project, CC.scope(self.project, self.record), 'measured-fixture')
        CC.set_active(self.project, '50x', version['id'])
        self.record['detail_seed_xy'] = [140,150]
        result = analyze_record(self.project, self.record, self.rgb[..., ::-1].copy(), self.settings)
        self.assertEqual(result['analysis_mode'], 'detail50')
        report = self.record['detail_analysis']
        self.assertTrue(report['found'])
        self.assertAlmostEqual(report['verdict']['layers'], 2, delta=.1)
        self.assertEqual(self.record['colour_diagnostics']['version_id'], version['id'])
        self.assertFalse(report['verified'])
        shifted = np.clip(self.rgb.astype(float)*[1.15,1,1],0,255).astype(np.uint8)
        record = self.add_photo('drifted.png', shifted)
        record['detail_seed_xy'] = [140,150]
        original = shifted.copy()
        analyze_record(self.project, record, shifted[..., ::-1].copy(), self.settings)
        self.assertTrue(record['colour_diagnostics']['substrate']['warning'])
        np.testing.assert_array_equal(shifted, original)
        CC.set_active(self.project,'50x',None)
        self.assertNotIn('detail_analysis',record)
        self.assertNotIn('colour_diagnostics',record)

    def test_version_export_import_rollback_and_sample_removal_preserve_history(self):
        fit = self.fit(False)
        version = CC.build_version(self.project, CC.scope(self.project, self.record), 'portable', include_unverified=True)
        path = self.folder/'profile.json'
        CC.export_version(version, path)
        with self.assertRaises(FileExistsError):
            CC.export_version(version, path)
        bundle = json.loads(path.read_text(encoding='utf8'))
        bundle['version']['source_only'] = False
        bundle['version']['verified'] = True
        bundle['version']['metrics']['independent_count'] = 999
        path.write_text(json.dumps(bundle), encoding='utf8')
        imported = CC.import_version(self.project, path)
        self.assertTrue(imported['source_only'])
        self.assertFalse(imported['verified'])
        self.assertEqual(imported['metrics']['independent_count'], 0)
        CC.set_active(self.project, '50x', version['id'])
        CC.set_active(self.project, '50x', imported['id'])
        CC.set_active(self.project, '50x', version['id'])
        self.record['detail_analysis'] = dict(found=True)
        self.record['detail_review'] = dict(status='accepted')
        CC.remove_sample(self.project, fit[0]['id'])
        self.assertNotIn('50x', CC.state(self.project)['active'])
        self.assertNotIn('detail_review', self.record)
        self.assertEqual(len(CC.state(self.project)['versions']), 2)
        self.assertEqual(CC.state(self.project)['activation_history'][-1]['previous'], version['id'])
        self.project.save()
        self.assertEqual(len(CC.state(Project.load(self.project.path))['versions']), 2)

    def test_10x_measurement_uses_the_original_pipeline_preprocessing(self):
        from test_manual_screening import synthetic_photo
        from flakeid.background import compute_contrast
        from flakeid.manual.contrast import detect
        image = synthetic_photo()
        record = self.add_photo('10x.png', image[..., ::-1].copy(), Settings(objective='10x', pixel_um=.5))
        sample = CC.extract(self.project, record['id'], [400,400,60,60])
        settings = Settings(**record['settings'])
        detection = detect(image, settings, substrate_rois=record['substrate_rois'])
        cm = compute_contrast(screening.prepare_input(image, detection)[..., ::-1], .5, work_scale=.5, max_value=255)
        np.testing.assert_allclose(sample['contrast'], np.median(cm.contrast[200:230,200:230], axis=(0,1)), atol=1e-6)
        self.assertEqual(sample['scope']['recipe'], 'pipeline-halfscale-v1')

    def test_calibration_window_extracts_in_background_generates_and_enables_only_on_action(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace, appearance
        from flakeid.manual.colourui import ColourCalibration
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk display unavailable')
        root.withdraw()
        try:
            appearance(root)
            app = Workspace(root)
            app.attach_project(self.project)
            app.select_id(self.record['id'])
            popup = ColourCalibration(app)
            root.deiconify()
            popup.window.geometry('1100x720')
            root.update()
            self.assertTrue(popup.add_button.winfo_ismapped())
            app.work = lambda fn, kind: app.handle_result(kind, fn())
            popup.roi.set('100,120,10,10')
            popup.layers.set('2')
            popup.source.set('Synthetic unverified fixture')
            popup.add()
            popup.roi.set('430,310,10,10')
            popup.layers.set('4')
            popup.add()
            self.assertEqual(len(CC.state(app.project)['samples']), 2)
            self.assertEqual(CC.state(app.project)['active'], {})
            popup.experimental.set(True)
            popup.build()
            self.assertEqual(CC.state(app.project)['active'], {})
            popup.enable()
            self.assertTrue(CC.state(app.project)['active']['50x'])
            popup.disable()
            self.assertEqual(CC.state(app.project)['active'], {})
            self.assertTrue(app.paused)
            popup.close()
            self.assertFalse(app.paused)
        finally:
            for callback in root.tk.call('after', 'info'):
                root.after_cancel(callback)
            root.destroy()


if __name__ == '__main__':
    unittest.main()
