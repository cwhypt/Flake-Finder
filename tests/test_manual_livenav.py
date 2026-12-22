"""Live navigation: centre a flake at low magnification, remember the view, find the way back, mini-map."""
import gc
import time
import unittest
from unittest.mock import patch

import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.localmap import Locator
from flakeid.manual.project import Project
import test_manual_guided as guided_tests
from test_manual import texture


class NavCamera:
    """Serves crops of one large textured 'chip'; `x` plays the part of the hand on the XY stage."""
    x = 0
    source = None
    def __init__(self, config):
        self.config = config
        self.metadata = dict(config, backend='TEST')
        self.closed = False
    def start(self): pass
    def close(self): self.closed = True
    def latest(self):
        return NavCamera.source[:500, NavCamera.x:NavCamera.x + 600].copy(), time.monotonic()


class LiveNavTests(unittest.TestCase):
    def setUp(self):
        gc.collect()
        guided_tests.GuidedTests.setUp(self)
        NavCamera.source, NavCamera.x = texture(), 0
        project = Project.create(self.folder / 'nav.json')
        locator = Locator()
        for name, x in (('a', 0), ('b', 300)):
            path = self.folder / (name + '.png')
            write_image(path, NavCamera.source[:500, x:x + 600])
            record = project.add_image(path, Settings(objective='10x'))
            record['sample_group'] = 'A'
            locator.locate(project, record['id'])
            if name == 'a':
                first = record
        self.target = project.add_region(first['id'], 'candidate', [250, 200, 100, 100])
        project.data['simulation'] = False
        project.save()
        self.app.attach_project(project)
        self.app.group.set('A')
        self.app.active_target = self.target['id']

    def tearDown(self):
        if self.app.camera_window is not None:
            self.app.camera_window.close()
        deadline = time.monotonic() + 20
        while self.app.capture_worker and self.app.capture_worker.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.02)
        if self.app.capture_worker:
            self.app.capture_worker.close()
        self.app.debug_var.set(False)
        guided_tests.GuidedTests.tearDown(self)
        gc.collect()

    def wait_until(self, condition, seconds=30):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.root.update()
            if condition():
                return
            time.sleep(.02)
        self.fail('navigation did not reach the expected state')

    def test_centre_on_target_record_position_and_find_the_way_back(self):
        count = len(self.app.project.data['images'])
        with patch('flakeid.manual.cameraui.LiveCamera', NavCamera):
            NavCamera.x = 120                      # flake is 120 px left of the middle of the live view
            view = self.app.begin_centering('target', '50x')
            self.assertIsNotNone(view)
            self.wait_until(lambda: view.camera is not None)
            view.confirmed.set(True)
            self.wait_until(lambda: view.nav.guidance['state'] == 'move')
            self.wait_until(lambda: any(box[4] == '#00e5ff' for box in view.pane.boxes))
            self.assertIn('左', view.nav.text.get())
            self.assertIn('把视野向左移', view.nav.text.get())
            arrow = view.nav.arrow((500, 600, 3))
            self.assertIsNotNone(arrow)                                   # an arrow toward the flake is drawn on the live view
            self.assertTrue(arrow['inside'])
            self.assertEqual(view.feedback_color, 'yellow')
            self.assertEqual(str(view.primary.cget('state')), 'disabled')
            self.assertTrue(any(box[4] == '#00e5ff' for box in view.pane.boxes))
            NavCamera.x = 6                        # within the 50x tolerance
            self.wait_until(lambda: view.nav.guidance['state'] == 'centred')
            self.wait_until(lambda: str(view.primary.cget('state')) == 'normal')
            self.assertEqual(view.feedback_color, 'green')
            self.assertIsNone(view.nav.arrow((500, 600, 3)))               # centred: no arrow
            self.wait_until(lambda: view.nav.bitmap is not None)       # mini-map was drawn
            view.primary_action()
            self.assertTrue(view.closed)
            saved = self.app.project.data['return_live']
            np.testing.assert_allclose(saved['xy_px'], [306, 250], atol=3)
            self.assertEqual(saved['target_id'], self.target['id'])
            self.assertEqual(len(self.app.project.data['images']), count)   # alignment never photographs
            self.assertFalse(self.app.paused)

            NavCamera.x = 200                      # after the 50x photo: where is the recorded view?
            back = self.app.begin_centering('return', '50x')
            back.confirmed.set(True)
            self.wait_until(lambda: back.nav.guidance['state'] == 'move')
            self.assertIn('左', back.nav.text.get())
            self.assertIn('原位', back.nav.text.get())
            NavCamera.x = 8
            self.wait_until(lambda: str(back.primary.cget('state')) == 'normal')
            back.primary_action()
            self.assertTrue(back.closed)
            self.assertEqual(len(self.app.project.data['images']), count)

    def test_space_is_the_main_button_unless_a_widget_that_uses_space_has_the_focus(self):
        from tkinter import ttk
        count = len(self.app.project.data['images'])
        with patch('flakeid.manual.cameraui.LiveCamera', NavCamera):
            NavCamera.x = 120
            view = self.app.begin_centering('target', '50x')
            self.wait_until(lambda: view.camera is not None)
            self.assertTrue(view.window.bind('<space>'))                   # the shortcut is installed
            view.confirmed.set(True)
            self.wait_until(lambda: view.nav.guidance['state'] == 'move')
            self.assertEqual(view.space_key(), 'break')                    # not centred: the button is disabled, nothing happens
            self.assertFalse(view.closed)
            NavCamera.x = 6
            self.wait_until(lambda: str(view.primary.cget('state')) == 'normal')
            box = ttk.Checkbutton(view.window)
            with patch.object(view.window, 'focus_get', return_value=box):
                self.assertIsNone(view.space_key())                        # the tick box keeps its own Space
            self.assertFalse(view.closed)
            self.assertEqual(view.space_key(), 'break')
            self.assertTrue(view.closed)
            self.assertIn('return_live', self.app.project.data)             # it recorded the position, like the button
            self.assertEqual(len(self.app.project.data['images']), count)

    def test_lost_view_never_allows_recording(self):
        with patch('flakeid.manual.cameraui.LiveCamera', NavCamera):
            NavCamera.source = texture(seed=77)    # a different chip: nothing overlaps the map
            view = self.app.begin_centering('target', '50x')
            view.confirmed.set(True)
            self.wait_until(lambda: view.nav.position is not None)
            self.assertEqual(view.nav.guidance['state'], 'lost')
            self.assertEqual(view.feedback_color, 'red')
            self.assertEqual(str(view.primary.cget('state')), 'disabled')
            view.primary.invoke()
            self.assertNotIn('return_live', self.app.project.data)
            view.close()

    def test_capture_window_shows_map_and_goal_and_picking_a_new_flake_forgets_the_view(self):
        self.app.project.data['return_live'] = dict(sample_group='A', objective='10x', component_id='x', xy_px=[0, 0])
        with patch('flakeid.manual.cameraui.LiveCamera', NavCamera):
            NavCamera.x = 120
            view = self.app.begin_capture()
            self.assertIsNotNone(view.nav)
            view.auto_capture.set(False)
            view.confirmed.set(True)
            self.wait_until(lambda: view.nav.position is not None and view.nav.bitmap is not None)
            self.assertEqual(view.nav.position['status'], 'located')
            self.assertIn('目标', view.nav.text.get())          # stale record of another map is ignored
            view.close()
        self.app.continue_exploring()
        self.assertNotIn('return_live', self.app.project.data)

    def test_auto_capture_waits_for_overlap_and_new_ground_and_shows_focus(self):
        count = len(self.app.project.data['images'])
        with patch('flakeid.manual.cameraui.LiveCamera', NavCamera):
            NavCamera.x = 100                       # entirely inside ground that is already photographed
            view = self.app.begin_capture()
            view.gate.seconds = .05
            view.confirmed.set(True)
            self.assertTrue(view.overlap_gate.get())
            self.wait_until(lambda: '拍过' in view.status.get())
            self.wait_until(lambda: view.nav.hint is not None)
            self.assertIn('暂不自动抓拍', view.status.get())
            self.assertIn('清晰度', view.focus_text.get())
            self.assertEqual(view.nav.hint['level'], 'covered')
            self.assertEqual(len(self.app.project.data['images']), count)
            NavCamera.x = 400                       # 17 % new ground, 83 % overlap: worth a photo
            self.wait_until(lambda: len(self.app.project.data['images']) == count + 1)
            self.assertTrue(view.captured)
            view.close()

    def test_unlocatable_view_is_not_captured_automatically_but_manual_capture_still_works(self):
        count = len(self.app.project.data['images'])
        with patch('flakeid.manual.cameraui.LiveCamera', NavCamera):
            NavCamera.source = texture(seed=77)     # nothing overlaps the map
            view = self.app.begin_capture()
            view.gate.seconds = .05
            view.confirmed.set(True)
            self.wait_until(lambda: '尚未确认' in view.status.get())
            self.assertIn('暂不自动抓拍', view.status.get())
            self.assertEqual(len(self.app.project.data['images']), count)
            view.overlap_gate.set(False)            # the operator may still start a new, unconnected area
            self.wait_until(lambda: len(self.app.project.data['images']) == count + 1)
            view.close()

    def test_still_view_is_not_matched_again_and_a_slow_computer_backs_off(self):
        with patch('flakeid.manual.cameraui.LiveCamera', NavCamera):
            NavCamera.x = 120
            view = self.app.begin_centering('target', '50x')
            view.confirmed.set(True)
            self.wait_until(lambda: view.nav.position is not None)
            first = view.nav.result_stamp
            self.wait_until(lambda: view.nav.reused >= 3)            # the stage is not moving: keep the old result
            self.assertEqual(view.nav.result_stamp, first)
            self.assertEqual(view.nav.guidance['state'], 'move')
            fed = view.nav.position['fed_at']
            self.wait_until(lambda: view.nav.position['fed_at'] > fed)  # but the result stays "fresh" for the capture gate
            nav = view.nav
            base = nav.interval
            for _ in range(12):
                nav.adapt(4000.)
            self.assertGreater(nav.interval, base)
            self.assertLessEqual(nav.interval, 4.0)
            self.assertEqual(nav.positioner.max_pairs, 2)
            for _ in range(40):
                nav.adapt(100.)
            self.assertEqual(nav.positioner.max_pairs, 5)
            self.assertEqual(nav.interval, nav.base_interval)
            self.assertIn('定位耗时', nav.perf.get())
            view.close()

    def test_moving_view_is_matched_again(self):
        with patch('flakeid.manual.cameraui.LiveCamera', NavCamera):
            NavCamera.x = 120
            view = self.app.begin_centering('target', '50x')
            view.confirmed.set(True)
            self.wait_until(lambda: view.nav.position is not None and view.nav.guidance['state'] == 'move')
            NavCamera.x = 6
            self.wait_until(lambda: view.nav.guidance['state'] == 'centred')   # a moved view cannot reuse the old result
            view.close()


if __name__ == '__main__':
    unittest.main()
