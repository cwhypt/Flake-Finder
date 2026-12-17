from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from flakeid.manual import crossscale
from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.project import Project
from test_manual import TEST_TMP, texture


class CrossScaleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)
        self.project = Project.create(self.root / 'p.json')
        self.source = texture()
        self.low = self.add('low', self.source, '10x')

    def tearDown(self):
        self.temp.cleanup()

    def add(self, name, image, objective):
        path = self.root / (name + '.png')
        write_image(path, image)
        record = self.project.add_image(path, Settings(objective=objective))
        record['sample_group'] = 'A'
        return record

    def target(self, centre):
        x, y = centre
        target = self.project.add_region(self.low['id'], 'candidate', [x - 20, y - 15, 40, 30])
        target['status'] = 'operator_kept'
        return target

    def high(self, x, y, target, name='high', blur=1.0, noise=3.0, seed=1):
        """A 50x photo of the 200 x 144 field at (x, y) of the 10x photo: five times the pixels, a little blur and noise."""
        crop = self.source[y:y + 144, x:x + 200]
        big = cv2.resize(crop, None, fx=5, fy=5, interpolation=cv2.INTER_CUBIC)
        big = cv2.GaussianBlur(big, (0, 0), blur)
        big = np.clip(big + np.random.default_rng(seed).normal(0, noise, big.shape), 0, 255).astype(np.uint8)
        record = self.add(name, big, '50x')
        record['flake_association'] = dict(target_id=target['id'], status='pending', source='operator_capture_context',
                                           spatial_registration=False)
        return record

    def test_field_is_found_and_covers_the_target_without_touching_the_project(self):
        target = self.target((550, 330))
        photo = self.high(450, 260, target)
        before = deepcopy(self.project.data)
        result = crossscale.search(self.project, photo['id'])
        self.assertEqual(self.project.data, before)
        self.assertEqual(result['verdict'], 'consistent', result)
        np.testing.assert_allclose(result['rect_px'], [450, 260, 200, 144], atol=4)
        self.assertGreater(result['ncc'], 0.5)
        self.assertTrue(result['covers_target'])
        np.testing.assert_allclose(result['target_offset_px'], [550 - 550, 330 - 332], atol=5)

    def test_a_clear_match_elsewhere_is_reported_as_not_covering_the_target(self):
        target = self.target((150, 100))
        photo = self.high(600, 400, target)
        result = crossscale.search(self.project, photo['id'])
        self.assertEqual(result['verdict'], 'elsewhere', result)
        self.assertFalse(result['covers_target'])
        self.assertIn('另一处', result['message'])

    def test_unrelated_or_unattached_photos_get_no_position(self):
        target = self.target((550, 330))
        other = self.high(450, 260, target, name='other')
        unrelated = cv2.resize(texture(seed=31)[100:244, 200:400], None, fx=5, fy=5)
        self.project.image(other['id'])['file'] = self.project.add_image(
            self._write('unrelated', unrelated), Settings(objective='50x'))['file']
        result = crossscale.search(self.project, other['id'])
        self.assertEqual(result['verdict'], 'uncertain', result)
        lone = self.add('lone', unrelated, '50x')
        self.assertEqual(crossscale.search(self.project, lone['id'])['verdict'], 'unavailable')

    def _write(self, name, image):
        path = self.root / (name + '.png')
        write_image(path, image)
        return path

    def test_using_a_suggestion_confirms_a_link_only_when_asked(self):
        target = self.target((550, 330))
        photo = self.high(450, 260, target)
        result = crossscale.search(self.project, photo['id'])
        crossscale.remember(self.project, result)
        self.assertEqual(self.project.data['links'], [])                  # a hint, not a link
        link = crossscale.use(self.project, photo['id'])
        self.assertEqual((link['status'], link['low_id'], link['candidate_id']), ('confirmed', self.low['id'], target['id']))
        self.assertEqual(crossscale.use(self.project, photo['id'])['id'], link['id'])    # asking twice adds nothing
        self.assertEqual(len(self.project.data['links']), 1)
        self.project.save()
        self.assertEqual(Project.load(self.project.path).data['links'][0]['rect_px'], link['rect_px'])
        weak = self.high(300, 200, target, name='weak')
        crossscale.remember(self.project, dict(image_id=weak['id'], verdict='elsewhere'))
        with self.assertRaises(ValueError):
            crossscale.use(self.project, weak['id'])

    def test_bias_needs_several_clear_matches(self):
        target = self.target((550, 330))
        photos = [self.high(450, 260, target, name='h%d' % k, seed=10 + k) for k in range(3)]
        self.assertIsNone(crossscale.bias(self.project, '50x'))
        for k, photo in enumerate(photos):
            crossscale.remember(self.project, dict(
                image_id=photo['id'], verdict='consistent', low_id=self.low['id'], rect_px=[450, 260, 200, 144],
                target_offset_px=[10.0 + k, -5.0]))
            if k == 1:
                self.assertIsNone(crossscale.bias(self.project, '50x'))
        found = crossscale.bias(self.project, '50x', '10x')
        self.assertEqual(found['count'], 3)
        np.testing.assert_allclose(found['field_fraction'], [-11 / 200, 5 / 144], atol=1e-9)
        self.assertLess(found['spread'], 0.01)
        self.assertIsNone(crossscale.bias(self.project, '5x'))


if __name__ == '__main__':
    unittest.main()
