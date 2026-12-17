"""Synthetic ground-truth checks; real microscope data is still required for validation."""
import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.contrast import detect, export
from flakeid.manual.images import read_image, write_image
from flakeid.manual.stitch import features, match_pair, render, solve_positions, stitch
from flakeid.manual.__main__ import main


TEST_TMP = Path(__file__).resolve().parents[1] / 'results' / 'manual-test-tmp'
TEST_TMP.mkdir(parents=True, exist_ok=True)


def texture(seed=7):
    rng = np.random.default_rng(seed)
    image = np.full((720, 1000, 3), 150, np.uint8)
    for _ in range(600):
        point = tuple(map(int, rng.integers([0, 0], [1000, 720])))
        colour = tuple(map(int, rng.integers(30, 225, size=3)))
        cv2.circle(image, point, int(rng.integers(2, 13)), colour, -1)
    return image


class StitchTests(unittest.TestCase):
    def setUp(self):
        self.s = Settings()

    def test_unordered_tiles_recover_known_positions_and_preserve_inputs(self):
        source = texture()
        coords = [(240, 200), (0, 0), (240, 0), (0, 200)]
        with tempfile.TemporaryDirectory(dir=TEST_TMP) as tmp:
            root = Path(tmp)
            paths = []
            before = []
            for i, (x, y) in enumerate(coords):
                path = root / ("图像_%d.png" % i)
                write_image(path, source[y:y + 500, x:x + 650])
                paths.append(path)
                before.append(path.read_bytes())
            report = stitch(paths, self.s, root / "map", log=lambda _: None)
            self.assertEqual(len(report['maps']), 1)
            m = report['maps'][0]
            self.assertEqual(m['status'], 'inspect_required')
            np.testing.assert_allclose(m['positions_px'], coords, atol=1)
            image = read_image(root / 'map/map_01.png')
            np.testing.assert_array_equal(image, source[:700, :890])
            self.assertEqual(before, [p.read_bytes() for p in paths])
            persisted = json.loads((root / 'map/stitch.json').read_text())
            self.assertEqual(persisted['objective'], '10x')

    def test_low_texture_photos_stay_separate(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP) as tmp:
            root = Path(tmp)
            paths = [root / 'a.png', root / 'b.png']
            for p in paths:
                write_image(p, np.full((120, 180, 3), 120, np.uint8))
            r = stitch(paths, self.s, root / 'map', log=lambda _: None)
            self.assertEqual(len(r['maps']), 2)
            self.assertTrue(all(m['status'] == 'unconnected' for m in r['maps']))
            self.assertEqual(r['pairs'][0]['status'], 'rejected')

    def test_exposure_change_still_matches(self):
        a = texture()[:500, :650]
        b = (texture()[:500, 240:890].astype(float) * 0.8).astype(np.uint8)
        r = match_pair(features(a, self.s), features(b, self.s), a.shape, b.shape, self.s)
        self.assertEqual(r['status'], 'matched', r)
        np.testing.assert_allclose(r['shift_px'], [240, 0], atol=1)

    def test_rotation_is_rejected(self):
        a = texture()[:600, :600]
        M = cv2.getRotationMatrix2D((300, 300), 5, 1)
        b = cv2.warpAffine(a, M, (600, 600))
        r = match_pair(features(a, self.s), features(b, self.s), a.shape, b.shape, self.s)
        self.assertEqual(r['status'], 'rejected')
        self.assertIn('rotation', r['reason'])

    def test_inconsistent_loop_is_flagged(self):
        edges = [dict(a=0, b=1, shift_px=[100, 0]), dict(a=1, b=2, shift_px=[100, 0]),
                 dict(a=0, b=2, shift_px=[240, 0])]
        group = solve_positions(3, edges, 3)[0]
        self.assertTrue(group['needs_review'])

    def test_canvas_memory_limit(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP) as tmp:
            path = Path(tmp) / 'a.png'
            write_image(path, np.full((100, 100, 3), 100, np.uint8))
            with self.assertRaisesRegex(ValueError, 'max_canvas_pixels'):
                render([path, path], np.array([[0, 0], [10000, 0]]), 20000)

    def test_result_folder_is_not_overwritten(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP) as tmp:
            p = Path(tmp) / 'keep.txt'
            p.write_text('keep')
            with self.assertRaisesRegex(ValueError, 'empty output'):
                stitch([p], self.s, tmp, log=lambda _: None)
            self.assertEqual(p.read_text(), 'keep')


class ContrastTests(unittest.TestCase):
    def test_signed_rgb_contrast_and_area_calibration(self):
        image = np.full((180, 220, 3), 150, np.uint8)
        image[60:100, 80:130] = [150, 135, 165]  # BGR: RGB contrast (+.1, -.1, 0)
        result = detect(image, Settings(pixel_um=0.5), substrate_roi=[10, 10, 30, 30])
        self.assertEqual(len(result['candidates']), 1)
        c = result['candidates'][0]
        np.testing.assert_allclose([c['contrast_r'], c['contrast_g'], c['contrast_b']], [.1, -.1, 0], atol=1e-5)
        self.assertAlmostEqual(c['area_um2'], c['area_px'] * 0.25)

    def test_threshold_and_min_area_tuning_change_candidates(self):
        image = np.full((180, 220, 3), 150, np.uint8)
        image[60:100, 80:130] = 140
        self.assertEqual(len(detect(image, Settings(min_contrast=.06), substrate_roi=[10, 10, 30, 30])['candidates']), 1)
        self.assertEqual(len(detect(image, Settings(min_contrast=.2), substrate_roi=[10, 10, 30, 30])['candidates']), 0)
        self.assertEqual(len(detect(image, Settings(min_area_px=4000), substrate_roi=[10, 10, 30, 30])['candidates']), 0)

    def test_mask_holes_do_not_become_candidates(self):
        image = np.full((200, 240, 3), 150, np.uint8)
        image[:50, :80] = 0
        mask = np.ones(image.shape[:2], np.uint8)
        mask[:50, :80] = 0
        result = detect(image, Settings(background_sigma_px=20), mask)
        self.assertEqual(len(result['candidates']), 0)
        self.assertTrue(np.isnan(result['contrast'][:45, :75]).all())

    def test_smooth_illumination_does_not_become_candidates(self):
        y, x = np.mgrid[:200, :240]
        gray = np.uint8(140 + 15 * np.sin(x / 240 * np.pi))
        image = np.repeat(gray[..., None], 3, axis=2)
        result = detect(image, Settings(background_sigma_px=20))
        self.assertEqual(len(result['candidates']), 0)

    def test_bad_roi_and_mask_report_errors(self):
        image = np.full((100, 100, 3), 150, np.uint8)
        with self.assertRaisesRegex(ValueError, 'ROI'):
            detect(image, Settings(), substrate_roi=[90, 90, 20, 20])
        with self.assertRaisesRegex(ValueError, 'dimensions'):
            detect(image, Settings(), mask=np.ones((10, 10)))

    def test_export_is_reproducible_and_uncalibrated(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP) as tmp:
            root = Path(tmp)
            path = root / 'image.png'
            write_image(path, np.full((100, 100, 3), 150, np.uint8))
            r = export(path, Settings(), root / 'analysis')
            self.assertIsNone(r['settings']['pixel_um'])
            self.assertNotIn('thickness_nm', r)
            self.assertTrue((root / 'analysis/candidates.csv').exists())
            self.assertTrue((root / 'analysis/contrast_rgb.npz').exists())


class SettingsTests(unittest.TestCase):
    def test_validation(self):
        for kwargs in [dict(pixel_um=-1), dict(min_contrast=float('nan')), dict(min_area_px=True),
                       dict(min_overlap=2), dict(min_area_px=3.1), dict(min_inlier_ratio=float('nan'))]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Settings(**kwargs).validate()

    def test_save_load_and_unknown_settings(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP) as tmp:
            path = Path(tmp) / '5x.json'
            settings = Settings(objective='5x', pixel_um=1.3)
            settings.save(path)
            self.assertEqual(Settings.load(path), settings)
            path.write_text('{"min_constrast": 0.1}')
            with self.assertRaisesRegex(ValueError, 'unknown settings'):
                Settings.load(path)

    def test_cli_end_to_end_mask_discovery_and_validation(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP) as tmp:
            root = Path(tmp)
            config = root / '5x.json'
            self.assertEqual(main(['init', str(config), '--objective', '5x']), 0)
            self.assertEqual(main(['init', str(config)]), 1)
            image = np.full((100, 120, 3), 150, np.uint8)
            write_image(root / 'photo.png', image)
            self.assertEqual(main(['stitch', str(root / '*.png'), '--settings', str(config), '-o', str(root / 'maps')]), 0)
            self.assertEqual(main(['detect', str(root / 'maps/map_01.png'), '--settings', str(config), '-o', str(root / 'detected')]), 0)
            report = json.loads((root / 'detected/analysis.json').read_text())
            self.assertTrue(report['mask'].endswith('map_01_mask.png'))

    def test_raw_images_need_explicit_conversion(self):
        with tempfile.TemporaryDirectory(dir=TEST_TMP) as tmp:
            path = Path(tmp) / 'raw.png'
            write_image(path, np.full((100, 100, 3), 3000, np.uint16))
            with self.assertRaisesRegex(ValueError, '8-bit RGB'):
                read_image(path)


if __name__ == '__main__':
    unittest.main()
