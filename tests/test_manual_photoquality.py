from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from flakeid.manual import photoquality
from flakeid.manual.acquisition import FolderInbox, capture_context, import_capture
from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.livefeedback import receipt
from flakeid.manual.project import Project
from test_manual import TEST_TMP, texture


class MeasureTests(unittest.TestCase):
    def test_blur_lowers_the_ratio_whatever_the_content(self):
        for seed in (1, 2, 3):
            image = texture(seed)
            sharp = photoquality.measure(image)['focus_ratio']
            soft = photoquality.measure(cv2.GaussianBlur(image, (0, 0), 2.5))['focus_ratio']
            self.assertLess(soft, 0.5 * sharp)

    def test_featureless_photo_has_no_ratio_and_extremes_are_flagged(self):
        flat = photoquality.measure(np.full((200, 300, 3), 120, np.uint8))
        self.assertIsNone(flat['focus_ratio'])
        self.assertEqual(photoquality.assess(flat, []), [])
        white = photoquality.measure(np.full((200, 300, 3), 255, np.uint8))
        self.assertIn('过曝', photoquality.assess(white, [])[0])
        dark = photoquality.measure(np.full((200, 300, 3), 8, np.uint8))
        self.assertTrue(any('很暗' in w for w in photoquality.assess(dark, [])))

    def test_softness_needs_enough_peers_and_a_clear_gap(self):
        sharp = [photoquality.measure(texture(seed)) for seed in (1, 2, 3, 4)]
        soft = photoquality.measure(cv2.GaussianBlur(texture(5), (0, 0), 2.5))
        self.assertEqual(photoquality.assess(soft, sharp[:2]), [])                   # too few photos to compare with
        self.assertTrue(any('发软' in w for w in photoquality.assess(soft, sharp[:3])))
        self.assertEqual(photoquality.assess(photoquality.measure(texture(6)), sharp), [])       # a sharp one passes
        self.assertEqual(photoquality.assess(sharp[0], [soft] * 3 + [sharp[1]]), [])             # soft peers do not condemn a sharp photo


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)
        self.folder = self.root / 'camera'
        self.folder.mkdir()
        self.time = 0
        self.project = Project.create(self.root / 'project/run.json')
        self.inbox = FolderInbox(self.folder, clock=lambda: self.time)

    def tearDown(self):
        self.temp.cleanup()

    def bring(self, name, image):
        write_image(self.folder / name, image)
        context = capture_context(self.project, 'wafer A', '10x', '10x', None)
        context['settings'] = asdict(Settings(objective='10x'))
        self.inbox.poll(context)
        self.time += 3
        entry = self.inbox.poll(context)[0]
        result = import_capture(self.project, entry)
        self.project = result['project']
        self.inbox.finish(entry)
        return self.project.image(result['image_id'])

    def test_a_soft_photo_gets_a_warning_on_its_receipt_after_enough_sharp_ones(self):
        for seed in (1, 2, 3):
            record = self.bring('sharp%d.png' % seed, texture(seed))
            self.assertEqual(record['quality_warnings'], [])
            self.assertIn('focus_ratio', record['quality'])
        soft = self.bring('soft.png', cv2.GaussianBlur(texture(9), (0, 0), 2.5))
        self.assertTrue(any('发软' in w for w in soft['quality_warnings']))
        color, text = receipt(soft, dict(status='located'), 'explore', [])
        self.assertEqual(color, 'yellow')                       # a finished capture is no longer plain green
        self.assertIn('发软', text)
        color, text = receipt(dict(self.project.image(self.project.data['images'][0]['id'])), dict(status='located'), 'explore', [])
        self.assertNotIn('⚠', text)


if __name__ == '__main__':
    unittest.main()
