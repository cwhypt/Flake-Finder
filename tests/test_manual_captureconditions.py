"""Camera conditions: read from the capture record, compared with the colour calibration or the other photos."""
from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest

from flakeid.manual import captureconditions as cc
from flakeid.manual.acquisition import FolderInbox, capture_context, import_capture
from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.livefeedback import receipt
from flakeid.manual.project import Project
from test_manual import TEST_TMP, texture


def camera(controls=None, readback=None, width=2560, height=1920, **extra):
    return dict(width=width, height=height, controls=controls or {}, connection_properties=readback or {}, **extra)


class ReadTests(unittest.TestCase):
    def test_requested_values_win_over_the_readback_and_unknown_stays_unknown(self):
        record = dict(capture_intent=dict(camera=camera(dict(auto_exposure=False, exposure=-6),
                                                        dict(exposure=-4, gain=10, white_balance=4600))))
        c = cc.conditions(record)
        self.assertEqual((c['exposure'], c['gain'], c['white_balance']), (-6.0, 10.0, 4600.0))
        self.assertEqual(c['source']['exposure'], 'requested')
        self.assertEqual(c['source']['gain'], 'readback')
        self.assertIs(c['auto_exposure'], False)
        self.assertIsNone(c['auto_white_balance'])           # never requested: not assumed off

    def test_imported_and_replayed_photos_have_no_conditions(self):
        self.assertIsNone(cc.conditions(dict()))
        self.assertIsNone(cc.conditions(dict(capture_intent=dict(camera=camera(replay=True)))))

    def test_differences(self):
        a = cc.conditions(dict(capture_intent=dict(camera=camera(dict(exposure=-6, auto_exposure=False)))))
        b = cc.conditions(dict(capture_intent=dict(camera=camera(dict(exposure=-5, auto_exposure=False), width=1600, height=1200))))
        text = '；'.join(cc.differences(b, a))
        self.assertIn('曝光 -6→-5', text)
        self.assertIn('分辨率', text)
        self.assertEqual(cc.differences(a, a), [])
        unknown = cc.conditions(dict(capture_intent=dict(camera=camera())))
        self.assertEqual(cc.differences(unknown, a), [])          # nothing known: nothing reported


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)
        self.folder = self.root / 'camera'
        self.folder.mkdir()
        self.time = 0
        self.project = Project.create(self.root / 'project/run.json')
        self.inbox = FolderInbox(self.folder, clock=lambda: self.time)

    def tearDown(self):
        self.temp.cleanup()

    def bring(self, name, seed, controls):
        write_image(self.folder / name, texture(seed))
        context = capture_context(self.project, 'wafer A', '10x', '10x', None)
        context['settings'] = asdict(Settings(objective='10x'))
        context['camera'] = camera(controls, trigger='manual')
        self.inbox.poll(context)
        self.time += 3
        entry = self.inbox.poll(context)[0]
        result = import_capture(self.project, entry)
        self.project = result['project']
        self.inbox.finish(entry)
        return self.project.image(result['image_id'])

    def test_automatic_modes_are_flagged_on_the_receipt(self):
        record = self.bring('a.png', 1, dict(auto_exposure=True, auto_white_balance=False))
        self.assertTrue(any('自动曝光开启' in w for w in record['condition_warnings']))
        color, text = receipt(record, dict(status='located'), 'explore', [])
        self.assertEqual(color, 'yellow')
        self.assertIn('自动曝光', text)

    def test_a_change_from_the_other_photos_is_flagged_after_two_agree(self):
        fixed = dict(auto_exposure=False, exposure=-6, auto_white_balance=False, white_balance=4600)
        for seed in (1, 2):
            self.assertEqual(self.bring('f%d.png' % seed, seed, fixed)['condition_warnings'], [])
        changed = self.bring('c.png', 3, dict(fixed, exposure=-4))
        self.assertTrue(any('曝光 -6→-4' in w for w in changed['condition_warnings']))

    def test_the_colour_calibration_records_the_conditions_it_was_built_from(self):
        fixed = dict(auto_exposure=False, exposure=-6, auto_white_balance=False, white_balance=4600)
        first = self.bring('f1.png', 1, fixed)
        data = self.project.data.setdefault('colour_calibration', dict(schema_version=1, samples=[], versions=[], active={}))
        data['versions'].append(dict(id='v', name='v1', conditions=cc.consensus([cc.conditions(first)])))
        data['active']['10x'] = 'v'
        other = self.bring('f2.png', 2, dict(fixed, white_balance=5200))
        self.assertTrue(any('颜色标定「v1」' in w and '白平衡色温' in w for w in other['condition_warnings']))

    def test_a_photo_without_a_camera_record_is_not_assessed(self):
        write_image(self.folder / 'plain.png', texture(5))
        context = capture_context(self.project, 'wafer A', '10x', '10x', None)
        context['settings'] = asdict(Settings(objective='10x'))
        self.inbox.poll(context)
        self.time += 3
        entry = self.inbox.poll(context)[0]
        result = import_capture(self.project, entry)
        self.assertEqual(result['project'].image(result['image_id'])['condition_warnings'], [])


if __name__ == '__main__':
    unittest.main()
