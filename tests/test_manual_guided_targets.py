"""The guided per-cm2 50x target list: choose a listed flake, photograph it, come back to the list."""
from pathlib import Path
import tempfile
import unittest

import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.project import Project
from test_manual import TEST_TMP
from tkhelper import tk, require_tk


def proposal(rank, core, x, y):
    return dict(candidate_id=rank, source='rhombo', rank=rank, flake_id=rank, terrace_id=rank, score=.5, layers=4,
                core_um2=core, bbox_x=x, bbox_y=y, bbox_w=60, bbox_h=50, area_px=3000, contrast_r=.1, contrast_g=.1, contrast_b=.1, contrast_norm=.17, target_x_px=x + 30,
                target_y_px=y + 25)


class GuidedTargetListTests(unittest.TestCase):
    def setUp(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk display unavailable')
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        folder = Path(self.temp.name)
        self.root.withdraw()
        self.app = Workspace(self.root)
        project = Project.create(folder / 'session.json')
        path = folder / 'low.png'
        write_image(path, np.full((650, 900, 3), 150, np.uint8))
        record = project.add_image(path, Settings(objective='10x', pixel_um=1.0))
        record['sample_group'] = 'A'
        record['detection_proposals'] = [proposal(1, 900, 100, 100), proposal(2, 700, 400, 300), proposal(3, 500, 650, 100)]
        project.save()
        self.record = record
        self.app.attach_project(project)
        self.app.group.set('A')
        self.app.select_id(record['id'])

    def tearDown(self):
        if self.app.guide:
            self.app.guide.close()
        self.root.destroy()
        self.temp.cleanup()

    def test_listed_flake_is_kept_and_the_list_returns_after_the_photo(self):
        guide = self.app.start_flow()
        guide.go('targets')
        self.assertEqual(guide.target_box.size(), 3)
        self.assertIn('干净区 900', guide.target_box.get(0))
        self.assertIn('个目标', guide.list_summary.get())
        guide.target_box.selection_clear(0, 'end')
        guide.target_box.selection_set(1)
        guide.choose_target()
        guide.act()
        self.assertEqual(guide.stage, 'lens')
        self.assertTrue(self.app.project.data.get('target_list_mode'))
        target = next(c for c in self.app.project.data['candidates'] if c['id'] == self.app.active_target)
        self.assertEqual(target['roi'], [400, 300, 60, 50])
        self.assertEqual(target['screening']['core_um2'], 700)
        guide.go('return_low')
        guide.restore_low()
        self.assertEqual(guide.stage, 'targets')
        self.assertIn('已保留', guide.target_box.get(1))

    def test_changing_the_density_is_saved(self):
        guide = self.app.start_flow()
        guide.go('targets')
        guide.list_density.set('80')
        guide.change_targets()
        self.assertEqual(self.app.project.data['targets_per_cm2'], 80)
        guide.list_density.set('500')
        guide.change_targets()
        self.assertEqual(self.app.project.data['targets_per_cm2'], 80)

    def test_exploring_pick_leaves_list_mode(self):
        self.app.project.data['target_list_mode'] = True
        guide = self.app.start_flow()
        guide.go('explore')
        guide.refresh_explore()
        guide.choices.selection_clear(0, 'end')
        guide.choices.selection_set(0)
        guide.keep()
        self.assertNotIn('target_list_mode', self.app.project.data)


if __name__ == '__main__':
    unittest.main()
