from copy import deepcopy
from pathlib import Path
import tempfile
from tkhelper import tk, require_tk
from types import SimpleNamespace
import unittest

import cv2
import numpy as np

from flakeid.manual.analysis import analyze_record
from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.project import Project
from flakeid.manual.review import associate, review_quality, set_seed
from flakeid.manual.screening import set_sample_info
from test_manual import TEST_TMP


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder = Path(self.temp.name)
        self.project = Project.create(self.folder/'project.json')
        self.image = np.full((480, 640, 3), 150, np.uint8)
        self.image[80:200, 70:200] = [130, 110, 90]
        self.image[260:420, 400:580] = [110, 90, 65]
        self.settings = Settings(objective='50x', pixel_um=.25)
        path = self.folder/'50x detail.png'
        write_image(path, self.image)
        self.record = self.project.add_image(path, self.settings)
        self.record.update(sample_group='wafer A', substrate_rois=[[20, 20, 30, 30]])
        lowpath = self.folder/'10x explore.png'
        write_image(lowpath, np.full((480, 640, 3), 120, np.uint8))
        low = self.project.add_image(lowpath, Settings(objective='10x'))
        low['sample_group'] = 'wafer A'
        self.target = self.project.add_region(low['id'], 'candidate', [60, 50, 40, 40])
        set_sample_info(self.project, 'wafer A', 'graphite', 285)
        self.project.save()

    def tearDown(self):
        self.temp.cleanup()

    def analyze(self):
        return analyze_record(self.project, self.record, self.image, self.settings)

    def test_manual_seed_uses_requested_connected_terrace_not_nearest_other_flake(self):
        set_seed(self.project, self.record['id'], [120, 140])
        report = self.analyze()['detail']['report']
        self.assertTrue(report['found'])
        self.assertEqual(report['selection']['method'], 'manual_seed')
        self.assertEqual((report['regions']['seed']['x'], report['regions']['seed']['y']), (120, 140))
        mask = np.zeros(self.image.shape[:2], np.uint8)
        for p in report['regions']['terrace']:
            cv2.fillPoly(mask, [np.round(np.array(p).reshape(-1, 2)).astype(np.int32)], 1)
        self.assertEqual(mask[140, 120], 1)
        self.assertEqual(mask[330, 480], 0)
        set_seed(self.project, self.record['id'], [480, 330])
        other = self.analyze()['detail']['report']
        self.assertTrue(other['found'])
        self.assertEqual(other['regions']['seed']['x'], 480)
        self.assertNotEqual(report['features']['con_r'], other['features']['con_r'])

    def test_substrate_and_excluded_seeds_are_not_silently_relocated(self):
        set_seed(self.project, self.record['id'], [300, 220])
        report = self.analyze()['detail']['report']
        self.assertFalse(report['found'])
        self.assertEqual((report['regions']['seed']['x'], report['regions']['seed']['y']), (300, 220))
        with self.assertRaisesRegex(ValueError, 'No reliable terrace'):
            review_quality(self.project, self.record['id'], 'accepted')
        self.record['exclude_rois'] = [[100, 120, 50, 50]]
        with self.assertRaisesRegex(ValueError, 'excluded'):
            set_seed(self.project, self.record['id'], [120, 140])
        for point in ([-1, 3], [640, 10], [float('nan'), 3]):
            with self.assertRaises(ValueError):
                set_seed(self.project, self.record['id'], point)

    def test_quality_is_bound_to_analysis_and_independent_of_photo_ownership(self):
        set_seed(self.project, self.record['id'], [120, 140])
        self.analyze()
        reviewed = review_quality(self.project, self.record['id'], 'accepted', 'interior checked')
        self.assertEqual(len(reviewed['analysis_sha256']), 64)
        self.assertNotIn('flake_association', self.record)
        self.assertFalse(self.record['detail_analysis']['verified'])
        associate(self.project, self.record['id'], self.target['id'])
        self.assertEqual(self.record['flake_association']['status'], 'confirmed')
        self.assertFalse(self.record['flake_association']['spatial_registration'])
        self.assertEqual(self.project.data['links'], [])
        self.assertEqual(self.record['detail_review']['status'], 'accepted')
        self.project.save()
        loaded = Project.load(self.project.path).image(self.record['id'])
        self.assertEqual(loaded['detail_review']['analysis_sha256'], reviewed['analysis_sha256'])
        self.assertEqual(loaded['detail_seed_xy'], [120, 140])
        set_seed(self.project, self.record['id'], None)
        self.assertNotIn('detail_analysis', self.record)
        self.assertNotIn('detail_review', self.record)
        self.assertEqual(self.record['flake_association']['status'], 'confirmed')
        self.assertEqual(self.project.data['candidates'][0]['id'], self.target['id'])

    def test_association_reassignment_has_history_and_cross_sample_is_rejected(self):
        associate(self.project, self.record['id'], self.target['id'])
        lowid = self.target['image_id']
        other = self.project.add_region(lowid, 'candidate', [120, 50, 40, 40])
        associate(self.project, self.record['id'], other['id'])
        self.assertEqual(self.record['association_history'][0]['target_id'], self.target['id'])
        self.project.image(lowid)['sample_group'] = 'wafer B'
        before = deepcopy(self.record['flake_association'])
        with self.assertRaisesRegex(ValueError, 'different samples'):
            associate(self.project, self.record['id'], self.target['id'])
        self.assertEqual(self.record['flake_association'], before)

    def test_comparison_window_coordinates_exclusions_analysis_and_reviews(self):
        require_tk(self)
        from flakeid.manual.reviewui import DetailReview
        from flakeid.manual.workspace import Workspace
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk display unavailable')
        root.withdraw()
        try:
            app = Workspace(root)
            app.attach_project(self.project)
            app.select_id(self.record['id'])
            root.deiconify()
            root.update()
            popup = DetailReview(app)
            self.assertTrue(app.paused)
            popup.target.current(0)
            popup.refresh()
            popup.window.geometry('1000x650')
            root.update()
            popup.fit()
            self.assertLessEqual(popup.analyze_button.winfo_rootx()+popup.analyze_button.winfo_width(), popup.window.winfo_rootx()+popup.window.winfo_width())
            self.assertTrue(all(button.winfo_ismapped() for button in popup.quality_buttons),
                            ([(b.winfo_ismapped(), b.winfo_x(), b.winfo_width(), b.master.winfo_y(), b.master.winfo_height()) for b in popup.quality_buttons],
                             [(w.winfo_class(), w.winfo_y(), w.winfo_height(), w.winfo_reqheight()) for w in popup.window.winfo_children()]))
            pane = popup.right
            popup.mode.set('seed')
            fx, fy = pane.factors
            pane.press(SimpleNamespace(x=120/fx, y=140/fy))
            np.testing.assert_allclose(self.record['detail_seed_xy'], [120, 140], atol=max(fx, fy))
            popup.edit('seed', [120, 140])
            # Zoom/pan mapping uses independent original-pixel factors.
            pane.render(2)
            pane.canvas.xview_moveto(.2)
            pane.canvas.yview_moveto(.1)
            event = SimpleNamespace(x=40, y=30)
            expected = [pane.canvas.canvasx(40)*pane.factors[0], pane.canvas.canvasy(30)*pane.factors[1]]
            self.assertEqual(list(pane.point(event)), expected)
            popup.edit('exclude', [10, 400, 30, 20])
            self.assertIn([10, 400, 30, 20], self.record['exclude_rois'])
            popup.undo_exclusion()
            self.assertNotIn([10, 400, 30, 20], self.record['exclude_rois'])
            app.work = lambda fn, kind: app.handle_result(kind, fn())
            popup.analyze()
            popup.window.after_cancel(popup.timer)
            popup.wait_result()
            self.assertTrue(popup.record()['detail_analysis']['found'])
            popup.quality('accepted')
            popup.ownership(True)
            self.assertEqual(popup.record()['detail_review']['status'], 'accepted')
            self.assertEqual(popup.record()['flake_association']['status'], 'confirmed')
            self.assertEqual(app.project.data['links'], [])
            popup.close()
            self.assertFalse(app.paused)
        finally:
            for callback in root.tk.call('after', 'info'):
                root.after_cancel(callback)
            root.destroy()


if __name__ == '__main__':
    unittest.main()
