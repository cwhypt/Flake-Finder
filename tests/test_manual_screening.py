from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest

import numpy as np

from flakeid import rhombo as RH
from flakeid.manual import screening
from flakeid.manual.acquisition import capture_context, import_capture, pin_proposal
from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.project import Project
from test_manual import TEST_TMP

SUBSTRATE = np.array([150.0, 130.0, 125.0])


def synthetic_photo():
    """Substrate with three flakes on the original colour path: ~8 layers, ~4 layers, ~1 layer (outside 3-25)."""
    rng = np.random.default_rng(0)
    img = np.tile(SUBSTRATE, (1200, 1600, 1))

    def put(x, y, w, h, c):
        img[y:y + h, x:x + w] = SUBSTRATE * (1 + np.array(c))
    put(300, 300, 420, 360, [-0.54, -0.23, 0.02])
    put(1000, 700, 250, 200, [-0.30, -0.13, 0.02])
    put(900, 100, 300, 300, [-0.12, -0.05, 0.0])
    img = img + rng.normal(0, 1.5, img.shape)
    import cv2
    img = cv2.GaussianBlur(img, (0, 0), 1.2)
    return np.clip(img[..., ::-1], 0, 255).astype(np.uint8)


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(objective='10x', pixel_um=0.5)
        self.info = dict(material='graphite', oxide_nm=285)
        self.photo = synthetic_photo()

    def test_targets_are_ranked_and_in_window_only(self):
        result = screening.screen(self.photo, self.settings, self.info)
        self.assertEqual([c['layers'] for c in result['candidates']], [8, 4])
        top = result['candidates'][0]
        self.assertEqual((top['rank'], top['source']), (1, 'rhombo'))
        self.assertGreater(top['core_um2'], 30000)
        for key in ('candidate_id', 'bbox_x', 'bbox_y', 'bbox_w', 'bbox_h', 'area_px', 'contrast_norm',
                    'target_x_px', 'target_y_px'):
            self.assertIn(key, top)
        self.assertAlmostEqual(top['target_x_px'], 510, delta=40)

    def test_the_funnel_counts_what_the_original_filters_dropped_and_changes_nothing(self):
        result = screening.screen(self.photo, self.settings, self.info)
        f = result['funnel']
        self.assertEqual(f['selected'], len(result['candidates']))
        self.assertEqual(f['passed'], f['selected'])
        self.assertGreaterEqual(f['below_window'], 1)          # the ~1 layer flake
        self.assertEqual(f['terraces'], f['excluded'] + f['below_window'] + f['above_window'] + f['in_window'])
        self.assertEqual(f['in_window'], f['passed'] + f['core_too_small'])
        self.assertEqual(f['window'], [3.0, 25.0])
        wide = screening.screen(self.photo, self.settings, self.info, dict(window_layers=[1, 25], min_target_um2=100))
        self.assertGreater(wide['funnel']['selected'], f['selected'])

    def test_profile_overrides_and_restores_original_constants(self):
        before = (RH.WINDOW_LAYERS, RH.MIN_TARGET_UM2, dict(RH.TOL), {k: v.copy() for k, v in RH.PATH.items()})
        result = screening.screen(self.photo, self.settings, self.info, dict(window_layers=[1, 25], min_target_um2=100))
        self.assertEqual(sorted(c['layers'] for c in result['candidates']), [1, 4, 8])
        self.assertEqual((RH.WINDOW_LAYERS, RH.MIN_TARGET_UM2, RH.TOL), before[:3])
        for k, v in before[3].items():
            np.testing.assert_array_equal(RH.PATH[k], v)

    def test_rhombo_profile_is_scoped_and_leaves_the_constants_alone(self):
        profile = dict(path={'10x': [[0, 0, 0], [-.2, 0, 0], [-.4, 0, 0]]}, path_layers={'10x': [0, 2, 4]},
                       tol={'10x': .05}, window_layers=[2, 4], support_guard=True)
        c = np.array([[-.3, 0, 0], [-.42, 0, 0]])
        default = RH.layers_of(c)
        self.assertEqual(RH.window(), RH.WINDOW_LAYERS)
        with RH.profile(profile):
            self.assertEqual(RH.window(), (2.0, 4.0))
            self.assertEqual(RH.tol('10x'), .05)
            thin, layers = RH.layers_of(c)
            self.assertEqual(list(thin), [True, False])
            self.assertAlmostEqual(layers[0], 3, places=3)
            self.assertFalse(RH.in_window(1.5))
            self.assertTrue(RH.in_window(3))
            with RH.profile(None):                       # nested: back to the constants
                self.assertEqual(RH.window(), RH.WINDOW_LAYERS)
        thin, layers = RH.layers_of(c)
        np.testing.assert_array_equal(thin, default[0])
        self.assertEqual(RH.window(), RH.WINDOW_LAYERS)
        np.testing.assert_array_equal(RH.PATH['10x'], RH.path_of('10x'))

    def test_rhombo_profile_is_per_thread(self):
        import threading
        seen = []
        with RH.profile(dict(window_layers=[2, 4])):
            t = threading.Thread(target=lambda: seen.append(RH.window()))
            t.start(); t.join()
            self.assertEqual(RH.window(), (2.0, 4.0))
        self.assertEqual(seen, [RH.WINDOW_LAYERS])

    def test_rhombo_support_guard_keeps_interior_branch_of_a_bent_path(self):
        bent = np.array([[0, 0, 0], [-.4, -.2, 0], [-.2, -.4, .1]], np.float32)
        self.assertTrue(RH.within_support(bent[1], bent))
        self.assertFalse(RH.within_support(np.array([.1, 0, 0], np.float32), bent))

    def test_missing_sample_info_or_pixel_size_is_reported(self):
        with self.assertRaisesRegex(screening.ScreeningUnavailable, 'pixel size'):
            screening.screen(self.photo, Settings(objective='10x'), self.info)
        with self.assertRaisesRegex(screening.ScreeningUnavailable, 'material'):
            screening.screen(self.photo, self.settings, {})
        with self.assertRaisesRegex(screening.ScreeningUnavailable, 'graphite'):
            screening.screen(self.photo, self.settings, dict(material='hbn', oxide_nm=285))

    def test_profile_validation(self):
        for bad in (dict(bogus=1), dict(window_layers=[5, 3]), dict(oxide_shift_nm='x'),
                    dict(path={'10x': [[0, 0, 0], [-1, 0, 0]]}, path_layers={'10x': [0]}), dict(tol={'10x': 2})):
            with self.assertRaises(ValueError):
                screening.validate_profile(bad)


class ImportIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)
        (self.root / 'camera').mkdir()
        self.path = self.root / 'camera' / '10x shot.png'
        write_image(self.path, synthetic_photo())
        self.project = Project.create(self.root / 'project/run.json')

    def tearDown(self):
        self.temp.cleanup()

    def entry(self, pixel_um):
        ctx = capture_context(self.project, 'wafer A', '10x', '10x', None)
        ctx['settings'] = asdict(Settings(objective='10x', pixel_um=pixel_um))
        st = self.path.stat()
        return dict(path=str(self.path), signature=(st.st_size, st.st_mtime_ns), context=ctx)

    def test_explore_import_ranks_with_rhombo_when_sample_is_set(self):
        screening.set_sample_info(self.project, 'wafer A', 'Graphite', 285)
        out = import_capture(self.project, self.entry(0.5))
        rec = out['project'].image(out['image_id'])
        self.assertEqual([c['layers'] for c in rec['detection_proposals']], [8, 4])
        self.assertIn('blob_candidates', out['detection'])
        self.assertNotIn('screening_warning', rec)
        target = pin_proposal(out['project'], out['image_id'], rec['detection_proposals'][0])
        self.assertEqual(target['source'], 'rhombo_screening')
        self.assertEqual(target['screening']['layers'], 8)

    def test_falls_back_to_blobs_with_reason(self):
        screening.set_sample_info(self.project, 'wafer A', 'graphite', 285)
        out = import_capture(self.project, self.entry(None))      # no pixel size
        rec = out['project'].image(out['image_id'])
        self.assertIn('pixel size', rec['screening_warning'])
        self.assertTrue(all('source' not in c for c in rec['detection_proposals']))

    def test_no_sample_info_keeps_original_blob_behaviour(self):
        out = import_capture(self.project, self.entry(0.5))
        rec = out['project'].image(out['image_id'])
        self.assertNotIn('screening_warning', rec)
        self.assertEqual(out['detection']['analysis_mode'], 'contrast')
        self.assertEqual(out['detection']['blob_candidates'], out['detection']['candidates'])


if __name__ == '__main__':
    unittest.main()
