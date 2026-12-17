"""The guided capture step checks where the new photo lies on the low-magnification photo (a hint, never a confirmation)."""
from pathlib import Path
import tempfile
import time
import unittest

import cv2
import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.localmap import Locator, preview
from flakeid.manual.project import Project
from test_manual import TEST_TMP, texture
from tkhelper import tk, require_tk


class GuidedPositionTests(unittest.TestCase):
    def setUp(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk display unavailable')
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder = Path(self.temp.name)
        self.root.withdraw()
        self.app = Workspace(self.root)
        project = Project.create(self.folder / 'session.json')
        source = texture()
        crop = cv2.resize(source[260:404, 450:650], None, fx=5, fy=5, interpolation=cv2.INTER_CUBIC)
        crop = cv2.GaussianBlur(crop, (0, 0), 1.0)
        records = {}
        for name, objective, image in [('low', '10x', source), ('high', '50x', crop)]:
            path = self.folder / (name + '.png')
            write_image(path, image)
            records[name] = project.add_image(path, Settings(objective=objective))
            records[name]['sample_group'] = 'A'
        self.low, self.high = records['low'], records['high']
        Locator().locate(project, self.low['id'])
        self.target = project.add_region(self.low['id'], 'candidate', [530, 315, 40, 30])
        self.high['flake_association'] = dict(target_id=self.target['id'], status='pending', spatial_registration=False)
        project.data.update(simulation=True, demo_start_image_id=self.low['id'],
                            demo_detail_image_id=self.high['id'], demo_target_id=self.target['id'])
        project.save()
        self.app.attach_project(project)
        self.app.select_id(self.low['id'])

    def tearDown(self):
        if self.app.guide:
            self.app.guide.close()
        self.root.destroy()
        self.temp.cleanup()

    def wait_for(self, condition, seconds=20):
        end = time.time() + seconds
        while time.time() < end:
            self.root.update()
            if condition():
                return
            time.sleep(0.05)
        self.fail('timed out')

    def buttons(self, guide):
        return [w.cget('text') for w in guide.secondary.winfo_children() if hasattr(w, 'cget')]

    def test_the_field_is_boxed_on_the_reference_and_recorded_only_on_request(self):
        guide = self.app.start_flow()
        guide.act()
        guide.act()
        guide.act()
        self.assertEqual(guide.stage, 'photo')
        self.wait_for(lambda: '青框' in guide.notice.get())
        self.assertEqual(len(guide.reference_pane.boxes), 2)
        self.assertEqual(guide.reference_pane.boxes[1][4], 'cyan')
        np.testing.assert_allclose(guide.reference_pane.boxes[1][:4], [450, 260, 200, 144], atol=5)
        stored = self.app.project.image(self.high['id'])['cross_scale']
        self.assertEqual(stored['verdict'], 'consistent')
        self.assertEqual(self.app.project.data['links'], [])
        self.assertEqual(self.high['flake_association']['status'], 'pending')   # looking never confirms anything
        guide.act()                                                              # explicit ownership decision
        self.assertEqual(guide.stage, 'quality')
        self.assertIn('记录视野位置（空间配准）', self.buttons(guide))
        guide.use_position()
        link, = self.app.project.data['links']
        self.assertEqual((link['status'], link['high_id']), ('confirmed', self.high['id']))
        fields = preview(self.app.project, self.app.project.data['local_map']['nodes'][self.low['id']]['component_id'])['fields']
        self.assertEqual([f['objective'] for f in fields], ['50x'])


if __name__ == '__main__':
    unittest.main()
