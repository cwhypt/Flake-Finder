"""The per-cm2 50x target list: the original's count rule on the stitched 10x map, one entry per flake."""
from pathlib import Path
import tempfile
import unittest

from flakeid.manual import targetlist
from flakeid.manual.project import Project
from test_manual import TEST_TMP


def proposal(rank, core, x, y, w=60, h=50, layers=4):
    return dict(candidate_id=rank, source='rhombo', rank=rank, flake_id=rank, terrace_id=rank, score=.5, layers=layers,
                core_um2=core, bbox_x=x, bbox_y=y, bbox_w=w, bbox_h=h, area_px=w * h, target_x_px=x + w / 2,
                target_y_px=y + h / 2)


class TargetListTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.project = Project.create(Path(self.temp.name) / 'p.json')

    def tearDown(self):
        self.temp.cleanup()

    def photo(self, name, proposals, xy=None, component='C1', px=1.0, size=(1000, 800), objective='10x'):
        record = dict(id=name, name=name, file=name + '.png', width=size[0], height=size[1],
                      settings=dict(objective=objective, pixel_um=px), sample_group='A', detection_proposals=proposals)
        self.project.data['images'].append(record)
        if xy is not None:
            nodes = self.project.data.setdefault('local_map', dict(schema_version=1, nodes={}, observations={}))['nodes']
            nodes[name] = dict(component_id=component, xy_px=list(xy), status='placed')
        return record

    def plan(self, **kw):
        from unittest.mock import patch
        with patch('flakeid.manual.localmap.reconcile', lambda project: set()):
            return targetlist.plan(self.project, **kw)

    def test_density_is_limited_to_30_to_100(self):
        self.assertEqual(targetlist.density(self.project), 50)
        targetlist.set_density(self.project, 80)
        self.assertEqual(targetlist.density(self.project), 80)
        for bad in (29, 101, 'x', float('nan')):
            with self.assertRaises(ValueError):
                targetlist.set_density(self.project, bad)

    def test_count_is_the_originals_rule(self):
        self.assertEqual(targetlist.count_for_area(50, 1.0), 50)
        self.assertEqual(targetlist.count_for_area(30, 0.1), 10)      # at least targets_min_piece
        self.assertEqual(targetlist.count_for_area(100, 7.4), 740)

    def test_area_counts_overlap_once(self):
        a = self.photo('a', [], xy=(0, 0))
        b = self.photo('b', [], xy=(900, 0))                          # 100 px overlap of 1000 wide photos at 1 um/px
        area = targetlist.covered_area_cm2(self.project, [a, b])
        self.assertAlmostEqual(area, (1900 * 800) / 1e8, places=5)

    def test_area_needs_calibrated_pixels(self):
        a = self.photo('a', [], xy=(0, 0), px=None)
        self.assertIsNone(targetlist.covered_area_cm2(self.project, [a]))
        result = self.plan()
        self.assertFalse(result['available'])

    def test_unplaced_photos_each_count_whole(self):
        a, b = self.photo('a', []), self.photo('b', [])
        self.assertAlmostEqual(targetlist.covered_area_cm2(self.project, [a, b]), 2 * 1000 * 800 / 1e8, places=6)

    def test_largest_clean_core_first_and_count_from_area(self):
        # 1000 x 800 um photo at 1 um/px = 0.008 cm2 -> the minimum of 10 applies; 12 qualify
        self.photo('a', [proposal(i + 1, 1000 - 10 * i, 20 + 70 * i, 100) for i in range(12)], xy=(0, 0))
        result = self.plan()
        self.assertTrue(result['available'])
        self.assertEqual(result['wanted'], 10)
        self.assertEqual(len(result['items']), 10)
        cores = [i['core_um2'] for i in result['items']]
        self.assertEqual(cores, sorted(cores, reverse=True))

    def test_fewer_qualifying_than_wanted_is_not_filled(self):
        self.photo('a', [proposal(1, 500, 100, 100), proposal(2, 400, 400, 100)], xy=(0, 0))
        result = self.plan()
        self.assertEqual(len(result['items']), 2)
        self.assertIn('不补足', targetlist.summary(result))

    def test_a_flake_in_two_overlapping_photos_is_listed_once_from_the_larger_core(self):
        # the same flake: photo b is shifted by 900 px, so b's x=100 is a's x=1000-... use a's x=950
        self.photo('a', [proposal(1, 500, 920, 100, w=70, h=60), proposal(2, 800, 100, 300)], xy=(0, 0))
        self.photo('b', [proposal(1, 650, 25, 105, w=70, h=60)], xy=(900, 0))
        result = self.plan()
        self.assertEqual(len(result['items']), 2)
        self.assertEqual(result['duplicates'], 1)
        kept = [i for i in result['items'] if i['photo'] == 'b']
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]['core_um2'], 650)

    def test_other_maps_are_never_merged(self):
        self.photo('a', [proposal(1, 500, 100, 100)], xy=(0, 0), component='C1')
        self.photo('b', [proposal(1, 400, 100, 100)], xy=(0, 0), component='C2')
        self.assertEqual(len(self.plan()['items']), 2)

    def test_only_the_original_screening_rows_count(self):
        blob = dict(candidate_id=1, source='contrast', bbox_x=1, bbox_y=1, bbox_w=5, bbox_h=5, area_px=25)
        self.photo('a', [blob], xy=(0, 0))
        result = self.plan()
        self.assertFalse(result['available'])
        self.assertIn('rhombo', result['reason'])

    def test_fifty_times_images_are_not_exploration_photos(self):
        self.photo('hi', [proposal(1, 500, 100, 100)], xy=(0, 0), objective='50x')
        self.assertFalse(self.plan()['available'])

    def test_path_order_keeps_the_same_targets(self):
        self.photo('a', [proposal(i + 1, 900 - 10 * i, 20 + 80 * (i % 6), 60 + 300 * (i // 6)) for i in range(12)], xy=(0, 0))
        clean = self.plan(ordering='clean')
        path = self.plan(ordering='path')
        key = lambda r: sorted(i['proposal']['rank'] for i in r['items'])
        self.assertEqual(key(clean), key(path))
        self.assertEqual(path['items'][0]['core_um2'], max(i['core_um2'] for i in path['items']))

    def test_saved_targets_and_photographed_state_are_shown(self):
        self.photo('a', [proposal(1, 500, 100, 100), proposal(2, 400, 400, 100)], xy=(0, 0))
        record = self.project.data['images'][0]
        record.update(sample_group='A')
        self.project.data['candidates'] = []
        # pin_proposal needs the project's add_region; give it a minimal one
        target = dict(id='t1', name='t1', image_id='a', roi=[100, 100, 60, 50], status='operator_kept')
        self.project.data['candidates'].append(target)
        result = self.plan()
        by_rank = {i['proposal']['rank']: i for i in result['items']}
        self.assertEqual(by_rank[1]['target'], 't1')
        self.assertIsNone(by_rank[2]['target'])
        self.assertFalse(by_rank[1]['photographed'])


if __name__ == '__main__':
    unittest.main()

    def test_an_empty_list_explains_where_the_original_filters_lost_the_terraces(self):
        funnel = dict(terraces=12, excluded=2, excluded_flags=dict(thick_or_bulk=2), below_window=7, above_window=0,
                      in_window=3, core_too_small=3, passed=0, selected=0, window=[3.0, 25.0], min_core_um2=300.0,
                      max_layers=4.1, best_core_in_window_um2=120.0)
        record = self.photo('a', [], xy=(0, 0))
        record['screening_summary'] = dict(funnel=funnel)
        result = self.plan()
        self.assertFalse(result['available'])
        for part in ('已筛选 1 张', '共 12 个均匀区', '排除 2', '少于 3 层 7', '300', '120'):
            self.assertIn(part, result['reason'])
        self.assertIn('不放宽', result['reason'])

    def test_funnel_totals_add_up_over_photos(self):
        one = dict(terraces=5, excluded=1, excluded_flags=dict(low_contrast=1), below_window=2, above_window=0, in_window=2,
                   core_too_small=2, passed=0, selected=0, window=[3.0, 25.0], min_core_um2=300.0, max_layers=3.5,
                   best_core_in_window_um2=80.0)
        records = [dict(screening_summary=dict(funnel=one)), dict(screening_summary=dict(funnel=dict(one, terraces=4, max_layers=6.0))),
                   dict(screening_summary={})]
        total = targetlist.funnel_totals(records)
        self.assertEqual((total['photos'], total['terraces'], total['excluded_flags']['low_contrast'], total['max_layers']),
                         (2, 9, 2, 6.0))
