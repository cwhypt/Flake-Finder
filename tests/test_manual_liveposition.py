from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.liveposition import (GOAL_BGR, GENERIC_LOST, ApproachTracker, LivePositioner, centering_tolerance_px, coverage,
                                         draw_arrow, goal_arrow, guidance, lost_reason, map_items, overlap_hint, render_map,
                                         to_frame_px, view_centre)
from flakeid.manual.localmap import Locator, state
from flakeid.manual.project import Project
from test_manual import TEST_TMP, texture


class LivePositionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)
        self.project = Project.create(self.root / 'live.json')
        self.source = texture()
        locator = Locator()
        for name, x in (('a', 0), ('b', 300)):
            path = self.root / (name + '.png')
            write_image(path, self.source[:500, x:x + 600])
            record = self.project.add_image(path, Settings(objective='10x'))
            record['sample_group'] = 'A'
            locator.locate(self.project, record['id'])
        self.before = repr(self.project.data)
        self.live = LivePositioner(self.project, 'A', '10x')

    def tearDown(self):
        self.temp.cleanup()

    def test_frame_is_located_in_map_pixels_without_touching_the_project(self):
        position = self.live.locate(self.source[:500, 150:750])
        self.assertEqual(position['status'], 'located')
        np.testing.assert_allclose(position['xy_px'], [150, 0], atol=2)
        self.assertEqual(repr(self.project.data), self.before)

    def test_lower_resolution_frame_is_scaled_to_the_reference_size(self):
        frame = cv2.resize(self.source[:500, 150:750], (300, 250), interpolation=cv2.INTER_AREA)
        position = self.live.locate(frame)
        self.assertEqual(position['status'], 'located')
        np.testing.assert_allclose(position['xy_px'], [150, 0], atol=3)
        np.testing.assert_allclose(to_frame_px(position, [450, 250]), [150, 125], atol=2)

    def test_unrelated_or_featureless_frames_are_lost_not_guessed(self):
        flat = np.full((500, 600, 3), 150, np.uint8)
        other = texture(seed=99)[:500, :600]
        for frame in (flat, other):
            self.assertEqual(self.live.locate(frame)['status'], 'lost')
        self.live.refs = []
        self.assertEqual(self.live.locate(flat)['status'], 'lost')

    def test_memory_is_bounded_excluded_photos_are_skipped_and_overrides_reach_the_references(self):
        self.assertEqual(self.live.locator.cache_limit, 24)
        frame = self.source[:500, 150:750]
        ids = [r['record']['id'] for r in self.live.refs]
        self.live.exclude = set(ids)
        self.assertEqual(self.live.locate(frame)['status'], 'lost')
        self.live.exclude = {ids[0]}
        self.assertEqual(self.live.locate(frame)['reference_id'], ids[1])
        tuned = LivePositioner(self.project, 'A', '10x', overrides=dict(min_matches=9999, match_max_size=700))
        self.assertEqual(tuned.settings.min_matches, 9999)
        self.assertTrue(all(r['record']['settings']['match_max_size'] == 700 for r in tuned.refs))
        self.assertEqual(tuned.locate(frame)['status'], 'lost')
        self.assertEqual(self.project.image(ids[0])['settings']['match_max_size'], 1600)   # the project is never changed

    def test_a_featureless_or_blurred_frame_says_why_it_is_lost(self):
        blank = self.live.locate(np.full((500, 600, 3), 120, np.uint8))
        self.assertEqual(blank['status'], 'lost')
        self.assertIn('特征点太少', blank['reason'])
        blurred = self.live.locate(cv2.GaussianBlur(self.source[:500, 150:750], (0, 0), 25))
        self.assertEqual(blurred['status'], 'lost')
        self.assertIn('对焦', blurred['reason'])
        self.assertNotIn('特征点太少', self.live.locate(self.source[:500, 3000 % 400:600 + 3000 % 400]).get('reason', ''))

    def test_other_objective_photos_are_not_references(self):
        self.assertEqual(len(LivePositioner(self.project, 'A', '50x').refs), 0)
        self.assertEqual(len(LivePositioner(self.project, 'B', '10x').refs), 0)

    def test_guidance_directions_centre_and_other_map(self):
        position = self.live.locate(self.source[:500, 150:750])
        centre = view_centre(position)
        goal = lambda dx, dy: dict(component_id=position['component_id'], xy_px=[centre[0] + dx, centre[1] + dy])
        tolerance = centering_tolerance_px(600, '10x', '50x')
        self.assertAlmostEqual(tolerance, 24.0)
        result = guidance(position, goal(100, -60), tolerance, pixel_um=2.0)
        self.assertEqual(result['state'], 'move')
        self.assertIn('右', result['text'])
        self.assertIn('上', result['text'])
        self.assertIn('µm', result['text'])
        self.assertEqual(guidance(position, goal(-80, 70), tolerance)['text'].count('左'), 1)
        self.assertEqual(guidance(position, goal(5, 5), tolerance)['state'], 'centred')
        self.assertFalse(guidance(position, goal(900, 0), tolerance)['inside_view'])
        self.assertEqual(guidance(position, dict(component_id='other', xy_px=[0, 0]), tolerance)['state'], 'other_map')
        self.assertEqual(guidance(dict(status='lost', reason='x'), goal(0, 0), tolerance)['state'], 'lost')

    def test_coverage_and_overlap_hints(self):
        # Placed photos: x 0..600 and 300..900 (y 0..500).  A live view at x=150 lies inside their union.
        inside = self.live.locate(self.source[:500, 150:750])
        self.assertAlmostEqual(inside['covered'], 1.0, places=1)
        self.assertGreater(inside['best_overlap'], .7)
        hint = overlap_hint(inside, False, .12)
        self.assertEqual((hint['level'], hint['allowed']), ('covered', False))      # nothing new to photograph here
        self.assertIn('已定位', hint['text'])
        self.assertIn('重叠', hint['text'])
        refs = self.live.refs
        edge = dict(status='located', xy_px=[800., 0.], size_px=[600, 500])          # 100 px (17 %) of overlap with photo b only
        np.testing.assert_allclose(coverage(edge, refs)['best_overlap'], 100 * 500 / (600. * 500), atol=.02)
        for xy, level in (([850., 0.], 'none'), ([800., 0.], 'ok'), ([600., 0.], 'ok')):
            moved = dict(edge, xy_px=xy)
            moved.update(coverage(moved, refs))
            self.assertEqual(overlap_hint(moved, False, .12)['level'], level, xy)
        self.assertTrue(overlap_hint(None, True, .12)['allowed'])                      # first photo of an empty map
        self.assertEqual(overlap_hint(dict(status='lost'), False, .12)['level'], 'lost')
        self.assertIn('尚未确认', overlap_hint(dict(status='lost'), False, .12)['text'])
        far = dict(edge, xy_px=[5000., 0.])
        self.assertEqual(coverage(far, refs), dict(best_overlap=0.0, covered=0.0))

    def test_map_thumbnail_geometry(self):
        component = next(iter(state(self.project)['nodes'].values()))['component_id']
        rendered = render_map(map_items(self.project, component), max_side=300)
        self.assertEqual(rendered['image'].shape[:2], (int(np.ceil(500 * rendered['scale'])), 300))
        self.assertAlmostEqual(rendered['scale'], 300 / 900.)
        from flakeid.manual.liveposition import to_thumbnail
        np.testing.assert_allclose(to_thumbnail(rendered, [450, 250]), [150, 83.3], atol=.1)


def fake_guidance(dx, dy, tolerance=20.0):
    distance = float(np.hypot(dx, dy))
    return dict(state='centred' if distance <= tolerance else 'move', dx=dx, dy=dy, distance=distance,
                tolerance_px=tolerance, um=None)


class ApproachTests(unittest.TestCase):
    def run_path(self, points, step=0.5, tolerance=20.0):
        tracker, last = ApproachTracker(), None
        for index, (dx, dy) in enumerate(points):
            last = tracker.update(fake_guidance(dx, dy, tolerance), 10 + index * step, 'target')
        return last

    def test_closing_in_then_slowing_down(self):
        self.assertEqual(self.run_path([(400, 0), (300, 0), (200, 0), (110, 0)])['state'], 'closer')
        near = self.run_path([(300, 0), (200, 0), (120, 0), (50, 0)])
        self.assertEqual(near['state'], 'slow')        # 50 px away, still moving 140 px/s: the next locate would pass it
        self.assertEqual(self.run_path([(120, 0), (110, 0), (100, 0), (90, 0)])['state'], 'closer')    # slow and far: no warning
        self.assertIn('放慢', near['text'])

    def test_moving_away_is_the_wrong_way(self):
        result = self.run_path([(100, 0), (160, 0), (230, 0), (310, 0)])
        self.assertEqual(result['state'], 'farther')
        self.assertIn('反', result['text'])

    def test_passing_the_goal_is_an_overshoot(self):
        result = self.run_path([(120, 0), (50, 0), (-10, 0), (-70, 0)])
        self.assertEqual(result['state'], 'overshot')
        self.assertIn('过头', result['text'])

    def test_hovering_and_centred_say_nothing_and_history_resets(self):
        self.assertEqual(self.run_path([(100, 0), (98, 2), (101, -1), (99, 1)])['state'], '')
        self.assertEqual(self.run_path([(100, 0), (60, 0), (30, 0), (5, 0)])['state'], '')      # centred: nothing more to say
        tracker = ApproachTracker()
        for index in range(4):
            tracker.update(fake_guidance(300 - 60 * index, 0), 10 + index * .5, 'target')
        self.assertEqual(tracker.update(dict(state='lost'), 12.0, 'target')['state'], '')
        self.assertEqual(tracker.rows, [])
        tracker.update(fake_guidance(300, 0), 13, 'target')
        tracker.update(fake_guidance(240, 0), 13.5, 'return')           # a new goal starts a new history
        self.assertEqual(len(tracker.rows), 1)
        tracker.update(fake_guidance(200, 0), 20.0, 'return')            # and so does a long pause
        self.assertEqual(len(tracker.rows), 1)

    def test_same_locate_seen_twice_is_one_row(self):
        tracker = ApproachTracker()
        for _ in range(3):
            tracker.update(fake_guidance(200, 0), 10.0, 'target')
        self.assertEqual(len(tracker.rows), 1)

    def test_action_words_name_picture_directions_only(self):
        result = guidance(dict(status='located', component_id='c', xy_px=[0, 0], size_px=[600, 500]),
                          dict(component_id='c', xy_px=[400, 100]), 24.0)
        self.assertEqual(result['action'], '把视野向右上移；画面里的内容会向左下走')
        self.assertNotIn('action', guidance(dict(status='located', component_id='c', xy_px=[0, 0], size_px=[600, 500]),
                                            dict(component_id='c', xy_px=[300, 250]), 24.0))


class ArrowTests(unittest.TestCase):
    position = dict(status='located', component_id='c', xy_px=[0., 0.], size_px=[600, 500], live_size_px=[600, 500])

    def arrow(self, x, y, key='target'):
        goal = dict(component_id='c', xy_px=[x, y])
        return goal_arrow(self.position, goal, key, (500, 600, 3), guidance(self.position, goal, 24.0))

    def test_arrow_exists_only_when_the_goal_is_off_centre_on_this_map(self):
        self.assertIsNone(self.arrow(305, 252))
        self.assertTrue(self.arrow(450, 100)['inside'])
        self.assertFalse(self.arrow(1500, 250)['inside'])
        self.assertIsNone(goal_arrow(dict(self.position, status='lost'), dict(component_id='c', xy_px=[1, 1]), 'target',
                                     (500, 600, 3), dict(state='move')))

    def test_drawing_changes_a_copy_and_keeps_an_outside_arrow_in_the_frame(self):
        frame = np.zeros((500, 600, 3), np.uint8)
        out = draw_arrow(frame, self.arrow(1500, 250))
        self.assertFalse(frame.any())                                   # the live frame itself is never drawn on
        self.assertTrue(out.any())
        cyan = np.all(out == GOAL_BGR['target'], axis=2)
        ys, xs = np.nonzero(cyan)
        self.assertGreater(xs.max(), 450)                               # pointing right
        self.assertLess(abs(float(ys.mean()) - 250), 40)
        self.assertLess(xs.max(), 600 - 20)                             # stays inside the border margin
        pink = draw_arrow(frame, self.arrow(100, 400, 'return'))
        self.assertTrue(np.any(np.all(pink == GOAL_BGR['return'], axis=2)))
        self.assertIs(draw_arrow(frame, None), frame)


class LostReasonTests(unittest.TestCase):
    def test_reasons_are_told_apart(self):
        few = [dict(reason='too few distinctive features')]
        self.assertIn('特征点太少', lost_reason(few, 3, 12))
        self.assertIn('特征点太少', lost_reason([dict(reason='x')], 5, 12))          # almost no features at all
        self.assertIn('缩放或方向', lost_reason([dict(reason='rotation or scale change: use one objective')], 400, 12))
        self.assertIn('一致性检查', lost_reason([dict(reason='insufficient translation agreement', inliers=9)], 400, 12))
        self.assertIn('重叠太少', lost_reason([dict(reason='too little overlap', overlap=0.06)], 400, 12))
        self.assertEqual(lost_reason([dict(reason='matches occupy too small an area', inliers=2)], 400, 12), GENERIC_LOST)

    def test_a_blank_frame_is_reported_as_featureless(self):
        # Through the real positioner is covered in the navigation tests; here the contract of the wording only.
        self.assertIn('对焦', lost_reason([], 0, 12))


if __name__ == '__main__':
    unittest.main()
