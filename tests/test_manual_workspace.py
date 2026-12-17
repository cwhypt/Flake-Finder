"""Workflow regressions for the public manual microscope entry point."""
from pathlib import Path
import tempfile
from tkhelper import tk, require_tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.project import Project
from test_manual import TEST_TMP


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace, appearance
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk display unavailable')
        appearance(self.root)
        self.root.withdraw()
        self.app = Workspace(self.root)
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder = Path(self.temp.name)

    def tearDown(self):
        for callback in self.root.tk.call('after', 'info'):
            self.root.after_cancel(callback)
        self.root.destroy()
        self.temp.cleanup()

    def project(self):
        project = Project.create(self.folder / 'session.json')
        photo = np.full((180, 240, 3), 150, np.uint8)
        photo[60:110, 70:130] = 110
        path = self.folder / '10x photo.png'
        write_image(path, photo)
        record = project.add_image(path, Settings())
        record['sample_group'] = 'wafer A'
        project.save()
        self.app.attach_project(project)
        return project, record

    def test_daily_and_expert_modes_keep_the_selected_task_and_regions(self):
        app = self.app
        self.assertEqual([app.tabs.tab(t, 'text') for t in app.tabs.tabs()
                          if app.tabs.tab(t, 'state') == 'normal'], ['采集', '地图', '照片'])
        app.advanced.set(True)
        app.toggle_advanced()
        self.assertEqual(sum(app.tabs.tab(t, 'state') == 'normal' for t in app.tabs.tabs()), 4)
        app.tabs.select(app.regions_tab)
        app.page_changed()
        self.assertEqual(app.tabs.select(), str(app.regions_tab))
        app.advanced.set(False)
        app.toggle_advanced()
        self.assertEqual(app.tabs.select(), str(app.run_tab))
        app.advanced.set(True)
        app.toggle_advanced()
        app.tabs.select(app.library_tab)
        app.page_changed()
        self.assertFalse(app.advanced.get())
        self.assertEqual(app.tabs.select(), str(app.library_tab))

    def test_browsing_does_not_draw_substrate_regions(self):
        self.project()
        app = self.app
        app.tabs.select(app.library_tab)
        app.start_roi(SimpleNamespace(x=10, y=10))
        self.assertFalse(hasattr(app, 'drag_start'))
        app.tabs.select(app.regions_tab)
        app.page_changed()
        app.start_roi(SimpleNamespace(x=10, y=10))
        self.assertTrue(hasattr(app, 'drag_start'))

    def test_start_guides_missing_sample_and_cancelled_folder_without_watching(self):
        app = self.app
        app.attach_project(Project.create(self.folder / 'empty.json'))
        app.begin_capture()
        self.assertIn('样品名称', app.next_step.get())
        self.assertFalse(app.running)
        app.group.set('wafer A')
        with patch('flakeid.manual.workbench.filedialog.askdirectory', return_value=''):
            app.begin_folder_capture()
        self.assertFalse(app.running)
        app.folder.set(str(self.folder))
        app.acquisition_source = 'folder'
        app.begin_folder_capture()
        self.assertTrue(app.running)
        self.assertFalse(app.setup_open.get())
        app.pause_run()
        self.assertEqual(app.begin_button.cget('text'), '实时取景／拍照…')
        app.begin_folder_capture()
        self.assertFalse(app.paused)

    def test_flake_selection_detail_review_and_return_to_exploration(self):
        project, record = self.project()
        app = self.app
        target = project.add_region(record['id'], 'candidate', [70, 60, 60, 50])
        project.save()
        app.refresh_run_lists()
        app.flake_choice.current(0)
        app.use_flake()
        app.capture_lens.set('50x')
        self.assertEqual(app.context()['target_id'], target['id'])
        photo = np.full((180, 240, 3), 100, np.uint8)
        path = self.folder / '50x detail.png'
        write_image(path, photo)
        detail = project.add_image(path, Settings(objective='50x'))
        detail['sample_group'] = 'wafer A'
        detail['flake_association'] = dict(target_id=target['id'], status='pending', spatial_registration=False)
        project.save()
        app.attach_project(project)
        app.pending.selection_set(0)
        app.show_pending()
        app.review_photo(True)
        self.assertEqual(project.image(detail['id'])['flake_association']['status'], 'confirmed')
        self.assertFalse(project.image(detail['id'])['flake_association']['spatial_registration'])
        app.continue_exploring()
        self.assertIsNone(app.active_target)
        self.assertEqual(app.capture_lens.get(), '10x')
        self.assertEqual(Project.load(project.path).data['candidates'][0]['id'], target['id'])

    def test_browsing_flake_photos_never_changes_target_or_association(self):
        project, record = self.project()
        app = self.app
        target = project.add_region(record['id'], 'candidate', [70, 60, 60, 50])
        path = self.folder / '50x browse.png'
        write_image(path, np.full((180, 240, 3), 100, np.uint8))
        detail = project.add_image(path, Settings(objective='50x'))
        detail['sample_group'] = 'wafer A'
        detail['flake_association'] = dict(target_id=target['id'], status='pending', spatial_registration=False)
        project.save()
        app.attach_project(project)
        app.refresh_run_lists()
        app.flake_choice.current(0)
        app.use_flake()
        chosen = app.active_target
        self.assertEqual(chosen, target['id'])
        self.assertGreaterEqual(app.flake_photos.size(), 2)       # overview + the pending 50x photo
        before = repr(Project.load(project.path).data)
        for index in range(app.flake_photos.size()):
            app.flake_photos.selection_clear(0, 'end')
            app.flake_photos.selection_set(index)
            app.show_flake_photo()
        self.assertEqual(app.active_target, chosen)
        self.assertEqual(repr(Project.load(project.path).data), before)
        self.assertEqual(project.image(detail['id'])['flake_association']['status'], 'pending')

    def test_small_window_has_scroll_access_to_controls_and_visible_image_tools(self):
        self.project()
        app = self.app
        app.full_workbench.set(True)
        app.toggle_workbench()
        self.root.geometry('1100x740')
        self.root.deiconify()
        self.root.update()
        app.resize_sidebar()
        region = [float(v) for v in app.sidebar_canvas.cget('scrollregion').split()]
        self.assertGreaterEqual(region[3], app.run_tab.winfo_reqheight())
        self.assertTrue(app.proposals.winfo_ismapped())
        self.assertTrue(app.files.winfo_manager())
        self.assertTrue(all(button.winfo_ismapped() for button in app.view_buttons))
        app.tabs.select(app.library_tab)
        self.root.update()
        self.assertTrue(app.files.winfo_ismapped())
        app.tabs.select(app.run_tab)
        self.root.update()
        self.assertFalse(app.files.winfo_ismapped())

    def test_reanalysis_keeps_zero_rhombo_result_and_blob_toggle_is_only_a_view(self):
        from flakeid.manual.screening import set_sample_info
        project, record = self.project()
        app = self.app
        set_sample_info(project, 'wafer A', 'graphite', 285)
        app.entries['pixel_um'].set('.5')
        app.work = lambda fn, kind: app.handle_result(kind, fn())
        with patch('flakeid.manual.screening.screen', return_value=dict(candidates=[], warnings=[], n_targets=0)):
            app.analyze_photo()
        saved = Project.load(project.path).image(record['id'])
        self.assertEqual(saved['analysis_summary']['mode'], 'rhombo')
        self.assertEqual(app.proposal_rows, [])
        app.blobs_only.set(True)
        app.switch_candidates()
        self.assertGreater(len(app.proposal_rows), 0)
        app.proposals.selection_set('0')
        app.keep_proposal()
        self.assertEqual(Project.load(project.path).image(record['id'])['detection_proposals'], [])
        app.blobs_only.set(False)
        app.switch_candidates()
        self.assertEqual(app.proposal_rows, [])

    def test_calibration_dialog_saves_real_objective_and_restores_pause(self):
        from flakeid.manual.calibrationui import Calibration
        self.project()
        app = self.app
        self.assertNotIn('100x', app.capture_lens.cget('values'))
        dialog = Calibration(app)
        self.assertTrue(app.paused)
        dialog.points = [(10, 20), (110, 20)]
        dialog.length.set('50')
        dialog.calculate()
        dialog.apply()
        self.assertFalse(app.paused)
        self.assertEqual(app.get_settings().pixel_um, .5)
        stored = Project.load(app.project.path).data['objective_calibrations']['10x']
        self.assertEqual(stored['source']['method'], 'known_length_line')
        self.assertEqual((stored['width'], stored['height']), (240, 180))
        self.assertEqual(stored['pixel_um'], .5)


if __name__ == '__main__':
    unittest.main()
