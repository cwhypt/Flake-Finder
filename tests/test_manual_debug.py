"""Debug mode: event log, kept frames, disk budget, and replay of the kept frames."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.debuglog import DebugRecorder
from flakeid.manual.debugreplay import main as replay_main, read_events, replay, report, summary, sweep
from flakeid.manual.images import write_image
from flakeid.manual.liveposition import LivePositioner
from flakeid.manual.localmap import Locator
from flakeid.manual.project import Project
from test_manual import TEST_TMP, texture
import test_manual_livenav as nav_tests
from test_manual_livenav import NavCamera


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_events_frames_and_numpy_values_are_written_and_survive_a_crash(self):
        recorder = DebugRecorder(self.root / 'dbg', self.root / 'p.json')
        recorder.event('locate', xy_px=np.array([1.5, 2.5]), inliers=np.int64(40), bad=float('nan'))
        name = recorder.frame(np.full((60, 80, 3), 90, np.uint8), 'periodic / odd name', color='red')
        recorder.snapshot('project', dict(a=np.arange(3)))
        recorder.flush()
        self.assertTrue((recorder.folder / name).is_file())
        rows = read_events(recorder.folder)          # read before close: the log is flushed line by line
        self.assertEqual(sorted(r['kind'] for r in rows), ['debug_start', 'frame', 'locate', 'snapshot'])
        by_kind = {r['kind']: r for r in rows}
        self.assertEqual(by_kind['locate']['xy_px'], [1.5, 2.5])
        self.assertIsNone(by_kind['locate']['bad'])
        self.assertEqual(by_kind['frame']['file'], name)
        self.assertNotIn(' ', name)
        recorder.close()
        self.assertEqual(json.loads((recorder.folder / 'summary.json').read_text())['frames'], 1)

    def test_budget_stops_frames_but_not_events(self):
        recorder = DebugRecorder(self.root / 'dbg', budget=1)
        noise = np.random.default_rng(1).integers(0, 255, (200, 200, 3), dtype=np.uint8)
        self.assertIsNotNone(recorder.frame(noise, 'first'))         # the budget is checked before a frame is added
        recorder.flush()
        self.assertIsNone(recorder.frame(noise, 'second'))
        recorder.event('after')
        self.assertEqual(read_events(recorder.folder)[-1]['kind'], 'after')
        self.assertEqual(recorder.skipped, 1)
        recorder.close()

    def test_a_busy_writer_drops_frames_instead_of_blocking(self):
        import threading
        import flakeid.manual.debuglog as module
        release = threading.Event()
        real = module.cv2.imencode
        module.cv2.imencode = lambda *args, **kwargs: (release.wait(10), real(*args, **kwargs))[1]
        recorder = DebugRecorder(self.root / 'dbg')
        try:
            image = np.zeros((20, 20, 3), np.uint8)
            names = [recorder.frame(image, 'f%d' % i) for i in range(20)]
            dropped = [n for n in names if n is None]
            self.assertTrue(dropped)           # the queue holds 8 (plus one being written); the rest are dropped, never waited for
            self.assertTrue(names[0])
        finally:
            release.set()
            module.cv2.imencode = real
        recorder.close()
        self.assertEqual(recorder.dropped, len(dropped))
        self.assertEqual(len(list((recorder.folder / 'frames').glob('*.jpg'))), 20 - len(dropped))

    def test_due_thins_out_periodic_frames(self):
        now = [0.0]
        recorder = DebugRecorder(self.root / 'dbg', clock=lambda: now[0])
        self.assertTrue(recorder.due('x', 1.0))
        self.assertFalse(recorder.due('x', 1.0))
        now[0] = 1.5
        self.assertTrue(recorder.due('x', 1.0))
        recorder.close()

    def test_replay_runs_the_locator_on_kept_frames(self):
        source = texture()
        project = Project.create(self.root / 'p.json')
        locator = Locator()
        for name, x in (('a', 0), ('b', 300)):
            path = self.root / (name + '.png')
            write_image(path, source[:500, x:x + 600])
            record = project.add_image(path, Settings(objective='10x'))
            record['sample_group'] = 'A'
            locator.locate(project, record['id'])
        project.save()
        recorder = DebugRecorder(self.root / 'dbg', project.path)
        live = LivePositioner(project, 'A', '10x')
        for frame in (source[:500, 150:750], texture(seed=5)[:500, :600]):
            found = live.locate(frame)
            self.assertIn('tried', found)
            self.assertGreater(found['total_ms'], 0)
            recorder.frame(frame, 'locate_' + found['status'], locate=found, sample_group='A', objective='10x')
        recorder.close()           # waits for the writer thread
        rows = replay(recorder.folder)
        self.assertEqual([r['replayed']['status'] for r in rows], ['located', 'lost'])
        self.assertEqual([r['logged']['status'] for r in rows], ['located', 'lost'])
        self.assertIn('Δ(', summary(rows).splitlines()[0])


class SweepTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)
        source = texture()
        project = Project.create(self.root / 'p.json')
        locator = Locator()
        records = {}
        for name, x in (('a', 0), ('b', 300), ('c', 150)):          # c is the photo taken at the capture
            path = self.root / (name + '.png')
            write_image(path, source[:500, x:x + 600])
            records[name] = project.add_image(path, Settings(objective='10x'))
            records[name]['sample_group'] = 'A'
            locator.locate(project, records[name]['id'])
        project.save()
        self.project = project
        recorder = DebugRecorder(self.root / 'dbg', project.path)
        recorder.event('window_open', context=dict(sample_group='A', objective='10x', mode='explore'))
        live = LivePositioner(project, 'A', '10x')
        live.exclude = {records['c']['id']}
        live.update_map()
        shifted = source[:500, 200:800]
        found = live.locate(shifted)
        recorder.frame(shifted, 'locate_located', locate=found, sample_group='A', objective='10x')
        recorder.frame(source[:500, 150:750], 'capture_manual', path='cap.png')
        recorder.event('capture_result', path='cap.png', image_id=records['c']['id'])
        recorder.frame(texture(seed=9)[:500, :600], 'locate_lost',
                       locate=dict(status='lost'), sample_group='A', objective='10x')
        recorder.close()
        self.session = recorder.folder

    def tearDown(self):
        self.temp.cleanup()

    def test_capture_frames_are_checked_against_where_stitching_placed_the_photo(self):
        rows = replay(self.session)
        self.assertEqual([r['replayed']['status'] for r in rows], ['located', 'located', 'lost'])
        truth = rows[1]['truth']
        self.assertIsNotNone(truth)
        np.testing.assert_allclose(rows[1]['replayed']['xy_px'], truth['xy_px'], atol=2)   # not a self-match: c is excluded

    def test_sweep_compares_settings_against_the_baseline(self):
        results = sweep(self.session, dict(min_matches=[10000], match_max_size=[800]))
        self.assertEqual([r['label'] for r in results], ['baseline', 'min_matches=10000', 'match_max_size=800'])
        base, strict, small = (r['metrics'] for r in results)
        self.assertEqual((base['located'], base['truth_found'], base['truth_frames']), (2, 1, 1))
        self.assertLessEqual(base['truth_median_px'], 2)
        self.assertEqual((strict['located'], strict['truth_found'], strict['changed_status']), (0, 0, 2))
        self.assertEqual(small['located'], 2)
        self.assertIn('min_matches=10000', report(results))
        with self.assertRaises(ValueError):
            sweep(self.session, dict(no_such_setting=[1]))

    def test_command_line_writes_a_report(self):
        out = self.root / 'report.md'
        replay_main([str(self.session), '--sweep', 'min_overlap=0.1,0.9', '--report', str(out)])
        text = out.read_text(encoding='utf-8')
        self.assertIn('| baseline |', text)
        self.assertIn('min_overlap=0.9', text)


class DebugWindowTests(unittest.TestCase):
    setUp = nav_tests.LiveNavTests.setUp
    tearDown = nav_tests.LiveNavTests.tearDown
    wait_until = nav_tests.LiveNavTests.wait_until

    def kinds(self):
        recorder = self.app._debug
        return [r['kind'] for r in read_events(recorder.folder)] if recorder else []

    def test_checkbox_records_navigation_frames_and_stops_when_unchecked(self):
        self.assertIsNone(self.app.debug_recorder())                 # off by default: nothing is written
        self.app.debug_var.set(True)
        self.assertTrue(self.app.project.data['debug_mode'])
        folder = self.app._debug.folder
        with patch('flakeid.manual.cameraui.LiveCamera', NavCamera):
            NavCamera.x = 120
            view = self.app.begin_centering('target', '50x')
            view.confirmed.set(True)
            self.wait_until(lambda: {'locate', 'guidance', 'view'} <= set(self.kinds()))
            self.wait_until(lambda: any(k == 'frame' for k in self.kinds()))
            self.assertIn('调试中', view.window.title())
            events = read_events(folder)
            located = next(e for e in events if e['kind'] == 'locate' and e['status'] == 'located')
            self.assertTrue(located['tried'])
            self.assertIn('window_open', [e['kind'] for e in events])
            self.assertTrue(any((folder / e['file']).is_file() for e in events if e['kind'] == 'frame'))
            view.close()
        self.assertIn('window_close', self.kinds())
        self.app.debug_var.set(False)
        self.assertIsNone(self.app._debug)
        self.assertFalse(self.app.project.data['debug_mode'])
        self.assertEqual(read_events(folder)[-1]['kind'], 'debug_end')

    def test_capture_is_logged_with_its_frame_and_result(self):
        self.app.debug_var.set(True)
        with patch('flakeid.manual.cameraui.LiveCamera', NavCamera):
            NavCamera.x = 100
            view = self.app.begin_capture()
            view.auto_capture.set(False)
            view.confirmed.set(True)
            self.wait_until(lambda: view.camera is not None and view.camera.latest() is not None)
            view.capture()
            self.wait_until(lambda: 'capture_result' in self.kinds())
            events = read_events(self.app._debug.folder)
            capture = next(e for e in events if e['kind'] == 'capture')
            self.assertFalse(capture['automatic'])
            self.assertTrue(any(e['kind'] == 'frame' and e['reason'] == 'capture_manual' for e in events))
            self.assertTrue(any(e['kind'] == 'snapshot' for e in events))
            view.close()


if __name__ == '__main__':
    unittest.main()
