"""Decisions in the guided UI must invoke the real, explicit project operations."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.project import Project
from test_manual import TEST_TMP
from tkhelper import tk, require_tk


class GuidedTests(unittest.TestCase):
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
        project = Project.create(self.folder/'session.json')
        for name, objective in [('low', '10x'), ('high', '50x')]:
            path = self.folder/(name+'.png')
            image = np.full((650, 900, 3), 150 if objective == '10x' else 145, np.uint8)
            image[220:340, 310:450] = 110
            write_image(path, image)
            record = project.add_image(path, Settings(objective=objective))
            record['sample_group'] = 'A'
            if objective == '10x':
                self.low = record
            else:
                self.high = record
        self.target = project.add_region(self.low['id'], 'candidate', [310, 220, 140, 120])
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

    def enter_photo(self):
        guide = self.app.start_flow()
        guide.act()  # intro -> explore
        guide.act()  # explicitly select target
        self.assertEqual(guide.stage, 'lens')
        guide.act()  # explicitly confirm physical objective
        self.assertEqual(guide.stage, 'photo')
        return guide

    def test_default_hides_tool_wall_and_opt_in_restores_it(self):
        self.assertFalse(self.app.panel.winfo_manager())
        self.assertFalse(self.app.view_buttons[-1].winfo_manager())
        self.app.full_workbench.set(True)
        self.app.toggle_workbench()
        self.assertTrue(self.app.panel.winfo_manager())
        self.assertTrue(all(b.winfo_manager() for b in self.app.view_buttons))

    def test_same_guide_is_reused_and_focus_marks_only_current_primary(self):
        guide = self.app.start_flow()
        self.assertIs(self.app.start_flow(), guide)
        self.assertEqual(self.root.grab_current(), guide.window)
        self.assertEqual(guide.stage, 'intro')
        self.assertEqual(len(guide.spotlight.winfo_children()), 1)
        guide.close()
        self.assertIsNone(self.app.guide)
        self.assertIsNone(self.root.grab_current())

    def test_demo_requires_explicit_target_lens_and_ownership_and_does_not_accept_quality(self):
        guide = self.enter_photo()
        self.assertEqual(self.app.capture_lens.get(), '50x')
        self.assertEqual(self.high['flake_association']['status'], 'pending')
        self.assertNotIn('detail_review', self.high)
        guide.act()
        self.assertEqual(guide.stage, 'quality')
        self.assertEqual(self.high['flake_association']['status'], 'confirmed')
        self.assertFalse(self.high['flake_association']['spatial_registration'])
        guide.act()
        self.assertEqual(guide.stage, 'return_low')
        self.assertEqual(self.app.capture_lens.get(), '50x')
        guide.act()
        self.assertEqual(guide.stage, 'map')
        self.assertEqual(self.app.current_id, self.low['id'])
        self.assertEqual(self.app.capture_lens.get(), '10x')
        self.assertIsNone(self.app.active_target)
        self.assertNotIn('detail_review', self.high)
        guide.act()
        self.assertEqual(guide.stage, 'results')
        guide.go('done')
        self.assertIn('未导出', guide.hint.get())

    def test_returning_to_low_magnification_restores_the_view_the_target_was_picked_in(self):
        self.app.show(self.app.image, 1.5)
        self.app.canvas.update_idletasks()
        self.app.canvas.xview_moveto(0.25)
        self.app.canvas.yview_moveto(0.125)
        before = (self.app.display_factor[0], self.app.canvas.xview()[0], self.app.canvas.yview()[0])
        guide = self.enter_photo()
        guide.act()   # photo -> quality
        guide.act()   # quality -> return_low
        self.assertEqual(guide.stage, 'return_low')
        self.app.show(self.app.image, 0.5)            # the user wandered elsewhere meanwhile
        self.app.canvas.xview_moveto(0.0)
        guide.act()
        self.assertEqual(self.app.current_id, self.low['id'])
        after = (self.app.display_factor[0], self.app.canvas.xview()[0], self.app.canvas.yview()[0])
        self.assertAlmostEqual(before[0], after[0], places=3)
        self.assertAlmostEqual(before[1], after[1], places=2)
        self.assertAlmostEqual(before[2], after[2], places=2)

    def test_closing_the_window_mid_capture_keeps_the_view_to_return_to(self):
        self.app.show(self.app.image, 1.5)
        self.app.canvas.update_idletasks()
        self.app.canvas.xview_moveto(0.25)
        before = (self.app.display_factor[0], self.app.canvas.xview()[0])
        guide = self.app.start_flow()
        guide.act()
        guide.act()                                   # target picked: the view is remembered in the project
        self.assertIn('return_view', self.app.project.data)
        guide.close()
        self.app.show(self.app.image, 0.5)
        guide = self.app.start_flow()                 # a new window, same capture in progress
        self.assertEqual(guide.return_view['image_id'], self.low['id'])
        guide.go('lens')                              # (a real capture reopens here; the tutorial starts at its intro)
        guide.act()                                   # confirm the objective
        self.assertEqual(guide.stage, 'photo')
        guide.act()
        guide.act()
        self.assertEqual(guide.stage, 'return_low')
        guide.act()
        after = (self.app.display_factor[0], self.app.canvas.xview()[0])
        self.assertAlmostEqual(before[0], after[0], places=3)
        self.assertAlmostEqual(before[1], after[1], places=2)
        self.assertNotIn('return_view', self.app.project.data)

    def test_rejection_waits_for_a_new_photo_without_advancing(self):
        guide = self.enter_photo()
        guide.reject()
        self.assertEqual(self.high['flake_association']['status'], 'rejected')
        self.assertEqual(guide.stage, 'photo')
        self.assertEqual(str(guide.primary.cget('state')), 'disabled')
        guide.act()
        self.assertEqual(guide.stage, 'photo')

    def test_other_target_and_other_objective_cannot_be_confirmed(self):
        self.high['flake_association']['target_id'] = 'some-other-target'
        guide = self.enter_photo()
        self.assertIsNone(guide.selected_photo)
        self.assertEqual(str(guide.primary.cget('state')), 'disabled')
        guide.act()
        self.assertEqual(self.high['flake_association']['status'], 'pending')

    def test_retake_preserves_ownership_and_demands_another_photo(self):
        guide = self.enter_photo()
        guide.act()
        guide.retake()
        self.assertEqual(guide.stage, 'lens')
        self.assertEqual(self.high['detail_review']['status'], 'retake')
        self.assertEqual(self.high['flake_association']['status'], 'confirmed')
        guide.act()
        self.assertEqual(guide.stage, 'photo')
        self.assertIsNone(guide.selected_photo)

    def test_export_cancel_and_failure_do_not_claim_completion(self):
        guide = self.app.start_flow()
        guide.go('results')
        with patch('flakeid.manual.guided.filedialog.askdirectory', return_value=''):
            guide.act()
        self.assertEqual(guide.stage, 'results')
        def run(fn, kind):
            try:
                result = fn()
            except ValueError:
                return
            self.app.handle_result(kind, result)
        self.app.work = run
        with patch('flakeid.manual.guided.filedialog.askdirectory', return_value=str(self.folder)):
            guide.act()  # nonempty directory rejected by real exporter
        self.assertEqual(guide.stage, 'results')
        self.assertIsNone(guide.exported)
        output = self.folder/'report'
        output.mkdir()
        with patch('flakeid.manual.guided.filedialog.askdirectory', return_value=str(output)):
            guide.act()
        self.assertEqual(guide.stage, 'done')
        self.assertTrue((output/'index.html').exists())
        self.assertEqual(guide.exported, str(output.resolve()))

    def test_busy_prevents_confirmation_and_project_switch_closes_dialog(self):
        guide = self.enter_photo()
        self.app.busy = True
        guide.act()
        self.assertEqual(self.high['flake_association']['status'], 'pending')
        self.app.busy = False
        self.app.attach_project(Project.create(self.folder/'other.json'))
        self.assertTrue(guide.closed)
        self.assertIsNone(self.app.guide)

    def test_invalid_setup_keeps_step_and_does_not_start_watch(self):
        self.app.project.data['simulation'] = False
        guide = self.app.start_flow()
        self.assertEqual(guide.stage, 'setup')
        guide.sample.set('')
        guide.act()
        self.assertEqual(guide.stage, 'setup')
        self.assertIn('样品名称', guide.notice.get())
        self.assertFalse(self.app.running)

    def test_real_setup_defaults_preserve_custom_plan_and_cancelled_source_stays_put(self):
        self.app.project.data.update(simulation=False, objective_plan=['10x', '20x', '50x'])
        guide = self.app.start_flow()
        guide.act()
        self.assertEqual(guide.stage, 'connect')
        self.assertEqual(guide.source.get(), 'live')
        self.assertEqual(self.app.project.data['objective_plan'], ['10x', '20x', '50x'])
        with patch.object(self.app, 'begin_capture', return_value=None):
            guide.act()
        self.assertEqual(guide.stage, 'connect')
        self.assertFalse(self.app.running)

    def test_setup_suggests_the_previous_chips_notes_and_saves_the_new_ones(self):
        from flakeid.manual import chipnotes
        self.app.project.data.update(simulation=False)
        chipnotes.save(self.app.project, 'older chip', dict(batch='B7', exfoliation='tape'))
        guide = self.app.start_flow()
        self.assertEqual(guide.stage, 'setup')
        self.assertEqual((guide.chip_notes['batch'].get(), guide.chip_notes['exfoliation'].get()), ('B7', 'tape'))
        guide.chip_notes['notes'].set('cracked corner')
        guide.act()
        self.assertEqual(chipnotes.get(self.app.project, guide.sample.get())['notes'], 'cracked corner')
        self.assertEqual(chipnotes.get(self.app.project, 'older chip')['batch'], 'B7')

    def test_secondary_window_replaces_guide_and_returns_its_grab(self):
        from types import SimpleNamespace
        guide = self.app.start_flow()
        def task():
            self.assertEqual(guide.window.state(), 'withdrawn')
            popup = tk.Toplevel(self.root)
            popup.grab_set()
            popup.after(10, popup.destroy)
            return SimpleNamespace(window=popup)
        guide.external(task)
        self.assertEqual(guide.window.state(), 'normal')
        self.assertEqual(self.root.grab_current(), guide.window)

    def test_closing_live_guide_pauses_discovery_without_dropping_target(self):
        self.app.project.data['simulation'] = False
        self.app.active_target = self.target['id']
        self.app.running = True
        guide = self.app.start_flow()
        guide.close()
        self.assertTrue(self.app.paused)
        self.assertTrue(self.app.running)
        self.assertEqual(self.app.active_target, self.target['id'])

    def test_small_guide_keeps_primary_visible_and_restores_low_view(self):
        self.root.deiconify()
        self.root.update()
        self.app.show(self.app.image, 2)
        self.app.canvas.xview_moveto(.2)
        self.app.canvas.yview_moveto(.15)
        scale = self.app.display_factor[0]
        x, y = self.app.canvas.xview()[0], self.app.canvas.yview()[0]
        guide = self.enter_photo()
        guide.window.geometry('760x640')
        self.root.update()
        self.assertTrue(guide.primary.winfo_ismapped())
        bottom = guide.primary.winfo_rooty()+guide.primary.winfo_height()
        self.assertLessEqual(bottom, guide.window.winfo_rooty()+guide.window.winfo_height())
        guide.act()
        guide.act()
        guide.act()
        self.assertEqual(self.app.current_id, self.low['id'])
        self.assertAlmostEqual(self.app.display_factor[0], scale)
        self.assertAlmostEqual(self.app.canvas.xview()[0], x, places=2)
        self.assertAlmostEqual(self.app.canvas.yview()[0], y, places=2)


if __name__ == '__main__':
    unittest.main()
