from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.liveposition import (LivePositioner, centering_tolerance_px, coverage, guidance, map_items,
                                         overlap_hint, render_map, to_frame_px, view_centre)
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
        refs = self.live.refs
        edge = dict(status='located', xy_px=[800., 0.], size_px=[600, 500])          # 100 px (17 %) of overlap with photo b only
        np.testing.assert_allclose(coverage(edge, refs)['best_overlap'], 100 * 500 / (600. * 500), atol=.02)
        for xy, level in (([850., 0.], 'none'), ([800., 0.], 'low'), ([600., 0.], 'ok')):
            moved = dict(edge, xy_px=xy)
            moved.update(coverage(moved, refs))
            self.assertEqual(overlap_hint(moved, False, .12)['level'], level, xy)
        self.assertTrue(overlap_hint(None, True, .12)['allowed'])                      # first photo of an empty map
        self.assertEqual(overlap_hint(dict(status='lost'), False, .12)['level'], 'lost')
        far = dict(edge, xy_px=[5000., 0.])
        self.assertEqual(coverage(far, refs), dict(best_overlap=0.0, covered=0.0))

    def test_map_thumbnail_geometry(self):
        component = next(iter(state(self.project)['nodes'].values()))['component_id']
        rendered = render_map(map_items(self.project, component), max_side=300)
        self.assertEqual(rendered['image'].shape[:2], (int(np.ceil(500 * rendered['scale'])), 300))
        self.assertAlmostEqual(rendered['scale'], 300 / 900.)
        from flakeid.manual.liveposition import to_thumbnail
        np.testing.assert_allclose(to_thumbnail(rendered, [450, 250]), [150, 83.3], atol=.1)


if __name__ == '__main__':
    unittest.main()
