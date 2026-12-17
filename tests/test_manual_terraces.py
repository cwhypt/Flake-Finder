import json
from pathlib import Path
import tempfile
import unittest

from tkhelper import tk, require_tk

import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.contrast import detect
from flakeid.manual.layers import LayerModel
from flakeid.manual.terraces import analyze, export
from flakeid.manual.images import write_image
from flakeid.manual.__main__ import main
from test_manual import TEST_TMP


class TerraceTests(unittest.TestCase):
    def sample(self):
        image = np.full((240, 300, 3), 180, np.uint8)
        image[60:180, 60:150] = 162
        image[60:180, 150:240] = 144
        settings = Settings(terrace_min_area_px=100, terrace_scale=1)
        detection = detect(image, settings, substrate_rois=[[10, 10, 30, 30]])
        return image, settings, detection

    def test_touching_steps_split_and_keep_global_coordinates(self):
        image, settings, detection = self.sample()
        result = analyze(image, detection, settings, [40, 40, 220, 160], target_id='stable')
        rows = result['report']['terraces']
        self.assertEqual(len(rows), 2)
        values = sorted(round(r['contrast_rgb'][1], 2) for r in rows)
        self.assertEqual(values, [-.2, -.1])
        self.assertTrue(all(r['target_id'] == 'stable' and r['x_px'] >= 60 for r in rows))
        self.assertEqual(result['labels'].shape, (160, 220))
        self.assertGreater(result['report']['unassigned_foreground_pixels'], 0)

    def test_exclusions_and_min_area_respected(self):
        image, settings, detection = self.sample()
        detection = detect(image, settings, substrate_rois=[[10, 10, 30, 30]], exclude_rois=[[60, 60, 90, 120]])
        result = analyze(image, detection, settings)
        self.assertTrue(np.all(result['labels'][60:180, 60:150] == 0))
        self.assertEqual(len(result['report']['terraces']), 1)

    def test_no_foreground_and_export_roundtrip(self):
        image = np.full((100, 150, 3), 180, np.uint8)
        settings = Settings()
        result = analyze(image, detect(image, settings), settings)
        self.assertEqual(result['report']['terraces'], [])
        with tempfile.TemporaryDirectory(dir=TEST_TMP) as temp:
            export(result, temp)
            saved = json.loads((Path(temp) / 'terraces.json').read_text())
            self.assertEqual(saved['assigned_pixels'], 0)
            self.assertTrue((Path(temp) / 'terraces.csv').exists())
            with self.assertRaises(ValueError):
                export(result, temp)

    def test_scope_and_parameter_validation(self):
        image, settings, detection = self.sample()
        with self.assertRaises(ValueError):
            analyze(image, detection, settings, [290, 200, 50, 50])
        with self.assertRaises(ValueError):
            Settings(terrace_scale=2).validate()

    def test_cli_export_contains_regions_and_records_settings(self):
        image, settings, _ = self.sample()
        with tempfile.TemporaryDirectory(dir=TEST_TMP) as temp:
            root = Path(temp)
            write_image(root / 'photo.png', image)
            settings.save(root / 'settings.json')
            rc = main(['terraces', str(root / 'photo.png'), '--settings', str(root / 'settings.json'),
                       '--roi', '40', '40', '220', '160', '--substrate', '10', '10', '30', '30', '-o', str(root / 'output')])
            self.assertEqual(rc, 0)
            report = json.loads((root / 'output/terraces.json').read_text())
            self.assertEqual(len(report['terraces']), 2)
            self.assertEqual(report['settings']['terrace_scale'], 1)
            labels = np.load(root / 'output/terrace_labels.npz')['labels']
            self.assertEqual(labels.shape, (160, 220))

    def test_desktop_saves_and_restores_target_analysis(self):
        require_tk(self)
        from flakeid.manual.desktop import Desktop
        from flakeid.manual.project import Project
        image, settings, detection = self.sample()
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory(dir=TEST_TMP) as temp:
                path = Path(temp)
                write_image(path / 'photo.png', image)
                project = Project.create(path / 'project.json')
                record = project.add_image(path / 'photo.png', settings)
                target = project.add_region(record['id'], 'candidate', [40, 40, 220, 160])
                result = analyze(image, detection, settings, target['roi'], target['id'])
                app = Desktop(root)
                app.attach_project(project)
                app.handle_result('terraces', result)
                restored = Project.load(project.path)
                self.assertEqual(len(restored.data['candidates'][0]['terrace_analysis']['terraces']), 2)
                app.attach_project(restored)
                app.terrace_target.current(1)
                app.show_saved_terraces()
                self.assertIn('SAVED RESULT', app.terrace_text.get('1.0', 'end'))
                self.assertIsNone(app.terrace_result)
        finally:
            root.destroy()


class LayerTests(unittest.TestCase):
    def model(self, **extra):
        data = dict(schema_version=1, objective='50x', source='operator_reference', max_residual=.04,
                    anchors=[dict(layers=1, contrast_rgb=[-.1, -.1, -.1]), dict(layers=2, contrast_rgb=[-.2, -.2, -.2]), dict(layers=3, contrast_rgb=[-.3, -.3, -.3])])
        data.update(extra)
        return LayerModel(data)

    def test_interpolation_and_no_claim_of_verification(self):
        result = self.model().estimate([-.2] * 3, '50x')
        self.assertEqual(result['candidate_layers'], [2])
        self.assertFalse(result['verified'])
        self.assertAlmostEqual(result['N_cont'], 2)

    def test_off_curve_and_no_extrapolation(self):
        model = self.model()
        self.assertEqual(model.estimate([-.2, .2, -.2], '50x')['status'], 'off_curve')
        self.assertIsNone(model.estimate([-.5] * 3, '50x')['N_cont'])
        self.assertEqual(model.estimate([-.09] * 3, '50x')['status'], 'outside_reference_range')
        self.assertEqual(model.estimate([-.2] * 3, '10x')['status'], 'out_of_scope')

    def test_multiple_possible_layers_are_ambiguous(self):
        result = self.model(max_residual=.15).estimate([-.15] * 3, '50x')
        self.assertEqual(result['status'], 'ambiguous')
        self.assertEqual(result['candidate_layers'], [1, 2])

    def test_unverified_reference_requires_and_enforces_image_scope(self):
        with self.assertRaises(ValueError):
            self.model(source='other_agent_unverified')
        model = self.model(source='other_agent_unverified', scope_image_hashes=['a' * 64])
        self.assertEqual(model.estimate([-.2] * 3, '50x', 'b' * 64)['status'], 'out_of_scope')
        self.assertEqual(model.estimate([-.2] * 3, '50x', 'a' * 64)['status'], 'experimental')

    def test_duplicate_levels_and_nonfinite_colours_rejected(self):
        for anchors in ([dict(layers=1, contrast_rgb=[0, 0, 0])] * 2,
                        [dict(layers=1, contrast_rgb=[float('nan'), 0, 0]), dict(layers=2, contrast_rgb=[1, 1, 1])]):
            with self.assertRaises(ValueError):
                self.model(anchors=anchors)


if __name__ == '__main__':
    unittest.main()
