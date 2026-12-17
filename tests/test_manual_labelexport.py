from pathlib import Path
import json
import tempfile
import unittest

from flakeid.manual import catalogue
from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.labelexport import export_labels
from flakeid.manual.project import Project
from flakeid.manual.screening import set_sample_info
from test_manual import TEST_TMP, texture


class LabelExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)
        self.project = Project.create(self.root / 'p.json')
        path = self.root / 'chip one.png'
        write_image(path, texture())
        self.photo = self.project.add_image(path, Settings(objective='10x', pixel_um=0.5))
        self.photo['sample_group'] = 'A'
        set_sample_info(self.project, 'A', 'graphite', 285)
        self.flakes = {}
        for name, roi in [('keep me', [100, 100, 40, 30]), ('look again', [300, 200, 40, 30]),
                          ('drop me', [500, 300, 40, 30]), ('later', [700, 400, 40, 30])]:
            target = self.project.add_region(self.photo['id'], 'candidate', roi)
            self.flakes[name] = target
        for name, decision in [('keep me', 'keep'), ('look again', 'review'), ('drop me', 'reject')]:
            catalogue.update_target(self.project, self.flakes[name]['id'], name, 'note ' + name, decision)

    def tearDown(self):
        self.temp.cleanup()

    def test_decisions_become_the_originals_label_records_in_micrometres(self):
        out = self.root / 'labels'
        result = export_labels(self.project, out)
        self.assertEqual((result['labels'], result['scans'], result['skipped']), (3, 1, {}))
        labels = json.loads((out / 'labels_joined.json').read_text(encoding='utf8'))
        by_name = {l['item']['name']: l for l in labels}
        self.assertEqual({k: v['label']['verdict'] for k, v in by_name.items()},
                         {'keep me': 'useful', 'look again': 'maybe', 'drop me': 'bad'})     # the undecided flake is left out
        keep = by_name['keep me']
        self.assertEqual((keep['item']['x'], keep['item']['y']), (60.0, 57.5))               # (100 + 20, 100 + 15) px x 0.5 um
        scans = json.loads((out / 'scans.json').read_text(encoding='utf8'))
        info = scans[keep['item']['scan']]
        self.assertEqual((info['material'], info['oxide_nm'], info['pixel_um']), ('graphite', 285.0, 0.5))
        self.assertTrue((out / 'images' / info['file']).is_file())
        with self.assertRaises(ValueError):
            export_labels(self.project, out)                                                   # not into a used folder

    def test_flakes_without_calibration_or_sample_info_are_skipped_and_counted(self):
        self.photo['settings']['pixel_um'] = None
        with self.assertRaises(ValueError) as caught:
            export_labels(self.project, self.root / 'none')
        self.assertIn('no calibrated um per pixel', str(caught.exception))
        self.photo['settings']['pixel_um'] = 0.5
        self.project.data['sample_info'].pop('A')
        with self.assertRaises(ValueError) as caught:
            export_labels(self.project, self.root / 'none2')
        self.assertIn('material or oxide', str(caught.exception))

    def test_simulated_projects_export_nothing(self):
        self.project.data['simulation'] = True
        with self.assertRaises(ValueError):
            export_labels(self.project, self.root / 'sim')


if __name__ == '__main__':
    unittest.main()
