from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from tkhelper import tk, require_tk

import cv2
import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.localmap import Locator, manual_place, state, preview, validate, reconcile
from flakeid.manual.project import Project
from test_manual import TEST_TMP, texture


class LocalMapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)
        self.project = Project.create(self.root / 'map.json')
        self.source = texture()
        self.locator = Locator()

    def tearDown(self):
        self.temp.cleanup()

    def add(self, name, image, group='A', objective='10x'):
        path = self.root / (name + '.png')
        write_image(path, image)
        record = self.project.add_image(path, Settings(objective=objective))
        record['sample_group'] = group
        return record

    def tiles(self):
        a = self.add('a', self.source[:500, :600])
        b = self.add('b', self.source[:500, 300:900])
        c = self.add('c', self.source[:500, 150:750])
        return a, b, c

    def test_incremental_known_positions_and_reopen(self):
        a, b, c = self.tiles()
        self.assertEqual(self.locator.locate(self.project, a['id'])['status'], 'new_component')
        self.assertEqual(self.locator.locate(self.project, b['id'])['status'], 'located')
        self.assertEqual(self.locator.locate(self.project, c['id'])['status'], 'located')
        nodes = state(self.project)['nodes']
        np.testing.assert_allclose(nodes[b['id']]['xy_px'], [300, 0], atol=1)
        np.testing.assert_allclose(nodes[c['id']]['xy_px'], [150, 0], atol=1)
        self.project.save()
        restored = Project.load(self.project.path)
        self.assertEqual(state(restored), state(self.project))

    def strip(self, count, stride=30, size=(40, 30)):
        """count tiny placed photos along x (each overlapping its neighbours) and one new, unplaced photo."""
        w, h = size
        refs = []
        for k in range(count):
            image = np.full((h, w, 3), 100 + k, np.uint8)
            record = self.add('ref%d_%d' % (k, self.runs), image)
            refs.append(record)
            manual_place(self.project, record['id'], refs[-2]['id'] if k else None, [stride, 0] if k else None)
        return refs, self.add('new%d' % self.runs, np.full((h, w, 3), 7, np.uint8))

    def run_locate(self, true_x, exhaustive=False, count=14):
        import flakeid.manual.localmap as LM
        self.runs = getattr(self, 'runs', 0) + 1
        self.project = Project.create(self.root / ('strip%d.json' % self.runs))
        refs, new = self.strip(count)
        nodes = state(self.project)['nodes']
        calls = []

        def fake_pair(ref_desc, own_desc, ref_shape, own_shape, settings):
            ref_id = ref_desc[1]
            calls.append(ref_id)
            dx = true_x - nodes[ref_id]['xy_px'][0]
            if abs(dx) < 40:
                return dict(status='matched', shift_px=[dx, 0.0], inliers=50, residual_px=.1)
            return dict(status='rejected', reason='no overlap')
        locator = Locator(disk_cache=False)
        locator.descriptor = lambda project, record: (None, record['id'])
        original = LM.match_pair
        LM.match_pair = fake_pair
        try:
            report = locator.locate(self.project, new['id'], exhaustive=exhaustive)
        finally:
            LM.match_pair = original
        return report, calls, refs, new

    def test_staged_search_tries_recent_references_and_their_neighbours_only(self):
        report, calls, refs, new = self.run_locate(true_x=13 * 30 + 30)
        self.assertEqual(report['status'], 'located')
        self.assertEqual(report['search'], 'recent+neighbours')
        self.assertEqual(report['references_total'], 14)
        self.assertLessEqual(report['references_checked'], Locator.search_recent + 2)
        self.assertEqual(len(calls), len(set(calls)))
        self.assertEqual(report['matches'][0]['reference_id'], refs[-1]['id'])
        np.testing.assert_allclose(state(self.project)['nodes'][new['id']]['xy_px'], [13 * 30 + 30, 0])

    def test_staged_search_places_like_the_exhaustive_one_and_neighbours_follow_matches(self):
        # overlaps the older references 2-3 only: found through the fallback, neighbours of the matches added
        report, calls, refs, new = self.run_locate(true_x=75)
        self.assertEqual(report['search'], 'all')                  # nothing among the recent ones matched
        self.assertEqual(report['references_checked'], 14)
        exact, _, _, _ = self.run_locate(true_x=75, exhaustive=True)
        self.assertEqual(exact['search'], 'all')
        self.assertEqual(exact['node']['xy_px'], report['node']['xy_px'])

    def test_unmatched_photo_checks_every_reference_and_small_maps_are_exhaustive(self):
        report, calls, refs, new = self.run_locate(true_x=5000)
        self.assertEqual((report['status'], report['references_checked'], report['search']), ('unconnected', 14, 'all'))
        report, calls, refs, new = self.run_locate(true_x=100, count=Locator.search_recent)
        self.assertEqual((report['search'], report['references_checked']), ('all', Locator.search_recent))

    def test_photo_overlapping_two_independent_regions_is_reported_as_a_conflict_not_silently_joined_to_one(self):
        import flakeid.manual.localmap as LM
        self.project = Project.create(self.root / 'two_regions.json')
        refs = []
        for region in range(2):                                    # two strips, each a map of its own (10 photos, x = 0..270)
            for k in range(10):
                record = self.add('r%d_%d' % (region, k), np.full((30, 40, 3), 100 + 10 * region + k, np.uint8))
                manual_place(self.project, record['id'], refs[-1]['id'] if k else None, [30, 0] if k else None)
                refs.append(record)
        new = self.add('bridge', np.full((30, 40, 3), 7, np.uint8))
        nodes = state(self.project)['nodes']
        self.assertEqual(len({n['component_id'] for n in nodes.values()}), 2)
        calls = []

        def fake_pair(ref_desc, own_desc, ref_shape, own_shape, settings):
            calls.append(ref_desc[1])
            dx = 300 - nodes[ref_desc[1]]['xy_px'][0]
            return dict(status='matched', shift_px=[dx, 0.0], inliers=50, residual_px=.1) if abs(dx) < 40 else dict(status='rejected', reason='no overlap')
        locator = Locator(disk_cache=False)
        locator.descriptor = lambda project, record: (None, record['id'])
        original, LM.match_pair = LM.match_pair, fake_pair
        try:
            report = locator.locate(self.project, new['id'])
        finally:
            LM.match_pair = original
        self.assertEqual(report['search'], 'recent+neighbours')
        self.assertEqual(report['status'], 'conflict')             # it touches both maps: the operator decides
        self.assertEqual({m['reference_id'] for m in report['matches']}, {refs[9]['id'], refs[19]['id']})
        self.assertLess(report['references_checked'], 20)          # not the whole map
        self.assertEqual(len(calls), len(set(calls)))

    def test_a_turned_copy_of_mapped_ground_is_reported_but_never_joined(self):
        from flakeid.manual.localmap import rotated_text
        for angle in (3.0, -20.0, 90.0):
            self.project = Project.create(self.root / ('turned%d.json' % angle))       # one chip re-mounted per project
            a = self.add('a', self.source[:600, :700])
            self.locator.locate(self.project, a['id'])
            turned = cv2.warpAffine(self.source[:600, :700], cv2.getRotationMatrix2D((350, 300), angle, 1.0), (700, 600),
                                    borderValue=(150, 150, 150))
            record = self.add('turned%d' % angle, turned)
            observation = self.locator.locate(self.project, record['id'])
            self.assertEqual(observation['status'], 'unconnected')
            found = observation['rotated_view']
            self.assertAlmostEqual(abs(found['rotation_deg']), abs(angle), delta=1.0)
            self.assertEqual((found['reference_id'], found['component_id']), (a['id'], a['id']))
            self.assertIn('%.1f' % abs(angle), rotated_text(observation))
            self.assertIn('separate region', observation['reason'])
            self.assertEqual(state(self.project)['nodes'][record['id']]['component_id'], record['id'])   # never joined

    def test_unrelated_photo_is_not_called_a_turned_copy(self):
        from flakeid.manual.localmap import rotated_text
        a = self.add('a', self.source[:600, :700])
        self.locator.locate(self.project, a['id'])
        other = self.add('other', texture(seed=33)[:600, :700])
        observation = self.locator.locate(self.project, other['id'])
        self.assertNotIn('rotated_view', observation)
        self.assertIsNone(rotated_text(observation))

    def test_near_duplicate_is_reported_as_revisit(self):
        a = self.add('a', self.source[:500, :600])
        b = self.add('b', (self.source[:500, :600].astype(float) * .85).astype(np.uint8))
        self.locator.locate(self.project, a['id'])
        result = self.locator.locate(self.project, b['id'])
        self.assertEqual(result['status'], 'revisit')
        self.assertEqual(state(self.project)['nodes'][b['id']]['component_id'], a['id'])

    def test_untextured_image_stays_in_an_independent_component(self):
        a = self.add('a', np.full((250, 300, 3), 150, np.uint8))
        b = self.add('b', np.full((250, 300, 3), 130, np.uint8))
        self.locator.locate(self.project, a['id'])
        result = self.locator.locate(self.project, b['id'])
        self.assertEqual(result['status'], 'unconnected')
        self.assertEqual(state(self.project)['nodes'][b['id']]['component_id'], b['id'])

    def test_sample_and_objective_and_resolution_never_mix(self):
        a, b, c = self.tiles()
        b['sample_group'] = 'B'
        c['settings']['objective'] = '50x'
        for record in (a, b, c):
            self.assertEqual(self.locator.locate(self.project, record['id'])['status'], 'new_component')
        d = self.add('d', self.source[:400, :500])
        self.assertEqual(self.locator.locate(self.project, d['id'])['status'], 'new_component')

    def test_reference_disagreement_is_not_forced_into_a_component(self):
        a, b, c = self.tiles()
        self.locator.locate(self.project, a['id'])
        self.locator.locate(self.project, b['id'])
        manual_place(self.project, b['id'], a['id'], [600, 0])
        report = self.locator.locate(self.project, c['id'])
        self.assertEqual(report['status'], 'conflict')
        self.assertGreater(report['disagreement_px'], 200)
        self.assertEqual(state(self.project)['nodes'][c['id']]['component_id'], c['id'])

    def test_matching_two_independent_components_requires_operator_review(self):
        a, b, c = self.tiles()
        manual_place(self.project, a['id'])
        manual_place(self.project, b['id'])
        self.assertEqual(self.locator.locate(self.project, c['id'])['status'], 'conflict')

    def test_manual_move_translates_dependent_branch_and_preserves_other_views(self):
        a, b, c = self.tiles()
        d = self.add('d', self.source[50:550, 200:800])
        manual_place(self.project, a['id'])
        manual_place(self.project, b['id'], a['id'], [300, 0])
        manual_place(self.project, c['id'], b['id'], [-150, 0])
        manual_place(self.project, d['id'])
        manual_place(self.project, b['id'], d['id'], [100, -50])
        nodes = state(self.project)['nodes']
        np.testing.assert_allclose(nodes[c['id']]['xy_px'], [-50, -50])
        self.assertEqual(nodes[c['id']]['component_id'], d['id'])
        np.testing.assert_array_equal(nodes[a['id']]['xy_px'], [0, 0])
        validate(self.project)

    def test_cycle_and_cross_scope_manual_placements_fail_without_mutating(self):
        a, b, c = self.tiles()
        manual_place(self.project, a['id'])
        manual_place(self.project, b['id'], a['id'], [300, 0])
        before = deepcopy(state(self.project))
        with self.assertRaisesRegex(ValueError, 'outside the moved branch'):
            manual_place(self.project, a['id'], b['id'], [0, 0])
        self.assertEqual(before, state(self.project))
        c['sample_group'] = 'different'
        with self.assertRaisesRegex(ValueError, 'same sample'):
            manual_place(self.project, c['id'], a['id'], [0, 0])

    def test_corresponding_points_use_original_pixel_coordinates(self):
        a, b, _ = self.tiles()
        manual_place(self.project, a['id'])
        node = manual_place(self.project, b['id'], a['id'], correspondences=[[[50, 70], [350, 70]], [[120, 130], [420, 130]]])
        np.testing.assert_allclose(node['xy_px'], [300, 0])
        with self.assertRaisesRegex(ValueError, 'disagree'):
            manual_place(self.project, b['id'], a['id'], correspondences=[[[50, 70], [350, 70]], [[120, 130], [450, 130]]])

    def test_scope_or_exclusion_edits_invalidate_the_dependent_branch(self):
        a, b, c = self.tiles()
        manual_place(self.project, a['id'])
        manual_place(self.project, b['id'], a['id'], [300, 0])
        manual_place(self.project, c['id'], b['id'], [-150, 0])
        b['exclude_rois'] = [[10, 10, 30, 30]]
        self.project.save()
        nodes = state(self.project)['nodes']
        self.assertEqual(set(nodes), {a['id']})
        self.assertEqual(state(self.project)['observations'][c['id']]['status'], 'stale')

    def test_preview_negative_positions_target_markers_and_photo_progress(self):
        a, b, _ = self.tiles()
        manual_place(self.project, a['id'])
        manual_place(self.project, b['id'], a['id'], [-300, 0])
        target = self.project.add_region(a['id'], 'candidate', [100, 100, 40, 40])
        self.project.data['active_capture_target'] = target['id']
        detail = self.add('detail', self.source[20:520, 100:700], objective='50x')
        detail['flake_association'] = dict(target_id=target['id'], status='confirmed')
        result = preview(self.project, a['id'], a['id'], max_side=450)
        self.assertLessEqual(max(result['image'].shape[:2]), 450)
        self.assertEqual(len(result['tiles']), 2)
        self.assertEqual(result['markers'][0]['photos'][0]['objective'], '50x')
        np.testing.assert_allclose(result['markers'][0]['position_px'], [210, 60])
        np.testing.assert_allclose(result['navigation']['offset_from_view_centre_px'], [-180, -130])
        self.assertTrue(result['navigation']['inside_current_view'])

    def test_retry_does_not_silently_move_an_anchor_with_dependents(self):
        a, b, _ = self.tiles()
        manual_place(self.project, a['id'])
        manual_place(self.project, b['id'], a['id'], [300, 0])
        with self.assertRaisesRegex(ValueError, 'depend'):
            self.locator.locate(self.project, a['id'], retry=True)

    def test_preview_of_missing_component_and_bad_coordinates_are_rejected(self):
        a, _, _ = self.tiles()
        manual_place(self.project, a['id'])
        with self.assertRaises(ValueError):
            preview(self.project, 'missing')
        state(self.project)['nodes'][a['id']]['xy_px'] = [float('nan'), 0]
        with self.assertRaisesRegex(ValueError, 'finite'):
            self.project.save()

    def test_confirmed_cross_objective_link_projects_a_high_target_onto_map(self):
        a, _, _ = self.tiles()
        manual_place(self.project, a['id'])
        high = self.add('high', self.source[:500, :600].copy() // 2, objective='50x')
        target = self.project.add_region(high['id'], 'candidate', [100, 100, 100, 100])
        link = self.project.add_link(a['id'], high['id'], [200, 100, 120, 100], .9, 'search')
        self.assertEqual(preview(self.project, a['id'])['markers'], [])
        self.project.review_link(link['id'], 'confirmed', target['id'])
        result = preview(self.project, a['id'])
        self.assertEqual(result['markers'][0]['target_id'], target['id'])
        np.testing.assert_allclose(result['markers'][0]['position_px'], [230, 130])
        self.assertEqual(result['markers'][0]['photos'][0]['objective'], '50x')

    def test_map_window_corresponding_points_and_target_navigation(self):
        require_tk(self)
        from types import SimpleNamespace
        from flakeid.manual.mapworkbench import MapWorkbench
        from flakeid.manual.alignment import Alignment
        a, b, _ = self.tiles()
        manual_place(self.project, a['id'])
        target = self.project.add_region(a['id'], 'candidate', [350, 120, 40, 40])
        self.project.save()
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        root.withdraw()
        try:
            app = MapWorkbench(root)
            app.attach_project(self.project)
            app.select_id(b['id'])
            app.map_reference.current(app.map_reference_ids.index(a['id']))
            popup = Alignment(app, b['id'], a['id'])
            popup.mode.set('points')
            popup.draw()
            popup.press(SimpleNamespace(x=10 + 50 * popup.scale, y=30 + 70 * popup.scale))
            popup.press(SimpleNamespace(x=510 + 350 * popup.scale, y=30 + 70 * popup.scale))
            self.assertEqual(len(popup.points), 1)
            # Deliver preview synchronously so this test does not depend on wall-clock GUI timing.
            app.work = lambda fn, kind: app.handle_result(kind, fn())
            popup.apply()
            self.assertFalse(app.paused)
            nodes = state(Project.load(self.project.path))['nodes']
            np.testing.assert_allclose(nodes[b['id']]['xy_px'], [300, 0])
            self.assertEqual(len(app.map_result['tiles']), 2)
            app.map_targets.selection_set(target['id'])
            app.use_map_target()
            self.assertEqual(app.active_target, target['id'])
            self.assertEqual(app.current_id, a['id'])
            self.assertEqual(app.tabs.select(), str(app.run_tab))
        finally:
            root.destroy()


if __name__ == '__main__':
    unittest.main()
