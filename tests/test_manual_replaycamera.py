"""Offline acquisition uses the real camera UI/pipeline, without opening a USB device."""
import gc
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from flakeid.manual.images import write_image
from flakeid.manual.replaycamera import (ReplayCamera, create_project, load_manifest, synthetic_manifest)
from flakeid.manual.replayreport import write_report
from flakeid.manual.livefeedback import StabilityGate, thumbnail
from test_manual import TEST_TMP
import test_manual_camera as camera_tests


class ReplaySourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder = Path(self.temp.name)
        self.image = np.full((48, 64, 3), 120, np.uint8)
        write_image(self.folder / 'a.png', self.image)
        self.manifest = self.folder / 'recording.json'
        self.data = dict(schema_version=1, synthetic=True, clips=[dict(name='test', objective='10x',
                         fps=10, duration=2, frames=[dict(at=0, file='a.png')])])
        self.save()

    def tearDown(self):
        self.temp.cleanup()

    def save(self):
        self.manifest.write_text(json.dumps(self.data), encoding='utf-8')

    def wait_sample(self, camera):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            sample = camera.latest()
            if sample is not None:
                return sample
            time.sleep(.02)
        self.fail('No replay frame')

    def camera(self):
        data = load_manifest(self.manifest)
        return ReplayCamera(self.manifest, data['clips'][0], data['synthetic'])

    def test_process_playback_pause_resume_eof_and_release(self):
        camera = self.camera()
        try:
            camera.start()
            sample = self.wait_sample(camera)
            np.testing.assert_array_equal(sample[0], self.image)
            self.assertTrue(camera.metadata['replay'])
            camera.toggle_pause()
            self.assertIsNone(camera.latest())
            position = camera.position.value
            time.sleep(.2)
            self.assertAlmostEqual(camera.position.value, position, delta=.12)
            camera.toggle_pause()
            resumed = self.wait_sample(camera)
            self.assertGreater(resumed[1], sample[1])
            self.assertTrue(camera.ended.wait(5))
            self.assertIsNone(camera.latest())
            process = camera.process
        finally:
            camera.close()
            camera.close()
        self.assertFalse(process.is_alive())

    def test_recorded_video_uses_file_backend_and_terminates(self):
        path = self.folder / 'clip.avi'
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 10, (64, 48))
        self.assertTrue(writer.isOpened())
        try:
            for _ in range(20):
                writer.write(self.image)
        finally:
            writer.release()
        self.data.update(synthetic=False)
        self.data['clips'] = [dict(name='video', objective='50x', video=path.name)]
        self.save()
        camera = self.camera()
        try:
            camera.start()
            frame, stamp = self.wait_sample(camera)
            self.assertEqual(frame.shape, self.image.shape)
            self.assertFalse(camera.metadata['synthetic'])
            self.assertLess(np.abs(frame.astype(float) - self.image).mean(), 3)
            self.assertTrue(camera.ended.wait(5))
            self.assertIsNone(camera.latest())
        finally:
            camera.close()

    def test_sparse_debug_frames_and_wrong_objective_cannot_be_claimed_continuous(self):
        self.data['synthetic'] = False
        self.save()
        with self.assertRaisesRegex(ValueError, '稀疏 debug'):
            load_manifest(self.manifest)
        self.data['synthetic'] = True
        self.data['clips'][0]['objective'] = '100x'
        self.save()
        with self.assertRaisesRegex(ValueError, '最高 50x'):
            load_manifest(self.manifest)

    def test_bad_timeline_and_directory_escape_are_rejected(self):
        clip = self.data['clips'][0]
        for times in ([.1], [0, 0], [0, -.1], [0, float('nan')]):
            clip['frames'] = [dict(at=t, file='a.png') for t in times]
            self.save()
            with self.subTest(times=times), self.assertRaises(ValueError):
                load_manifest(self.manifest)
        clip['frames'] = [dict(at=0, file='../outside.png')]
        self.save()
        with self.assertRaisesRegex(ValueError, '清单目录'):
            load_manifest(self.manifest)
        for data in ([], {'schema_version': 1, 'synthetic': True, 'clips': ['bad']},
                     dict(schema_version=1, synthetic=True, clips=[dict(name='x', objective='10x', frames=[{}])])):
            self.data = data
            self.save()
            with self.assertRaises(ValueError):
                load_manifest(self.manifest)

    def test_dimension_change_is_reported_as_a_source_error(self):
        write_image(self.folder / 'bad.png', self.image[:24])
        self.data['clips'][0]['frames'].append(dict(at=.4, file='bad.png'))
        self.save()
        camera = self.camera()
        try:
            camera.start()
            self.wait_sample(camera)
            deadline = time.monotonic() + 5
            with self.assertRaises(ValueError):
                while time.monotonic() < deadline:
                    camera.latest()
                    time.sleep(.02)
        finally:
            camera.close()

    def test_source_is_copied_to_new_project_and_never_overwrites_existing_project(self):
        target = self.folder / 'isolated'
        project = create_project(target, self.manifest)
        self.assertTrue(project.data['simulation'])
        self.assertTrue(project.data['offline_replay']['synthetic'])
        (self.folder / 'a.png').unlink()
        self.assertEqual(len(load_manifest(project.asset('sources/recording.json'))['clips']), 1)
        saved = project.path.read_bytes()
        with self.assertRaisesRegex(ValueError, '独立空目录'):
            create_project(target, self.manifest)
        self.assertEqual(project.path.read_bytes(), saved)
        report = write_report(project)
        self.assertEqual(report['physical_validation'], 'not_performed')
        self.assertEqual(report['scientific_validation'], 'not_performed')
        self.assertTrue((target / 'replay-report.md').is_file())


class ReplayJourneyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = tempfile.TemporaryDirectory(dir=TEST_TMP)
        cls.manifest = synthetic_manifest(Path(cls.sources.name) / 'scenes')

    @classmethod
    def tearDownClass(cls):
        cls.sources.cleanup()

    def setUp(self):
        camera_tests.CameraJourneyTests.setUp(self)
        project = create_project(self.folder / 'replay', self.manifest)
        self.app.attach_project(project)
        self.app.group.set('离线测试')
        # This is a guard against accidentally using the physical camera entry.
        self.driver_guard = patch('flakeid.manual.cameraui.LiveCamera', side_effect=AssertionError('USB camera opened'))
        self.driver_guard.start()

    def tearDown(self):
        self.app.paused = True
        deadline = time.monotonic() + 20
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.02)
        if self.app.camera_window:
            self.app.camera_window.close()
        if self.app.guide:
            self.app.guide.close()
        self.app.debug_var.set(False)  # Flush/join the writer before Windows removes the test directory.
        self.driver_guard.stop()
        self.root.destroy()
        self.temp.cleanup()
        gc.collect()

    wait_until = camera_tests.CameraJourneyTests.wait_until
    wait_import = camera_tests.CameraJourneyTests.wait_import

    def open_clip(self, number=0):
        view = self.app.begin_capture()
        if number:
            view.replay_clip.set(view.replay_clips[number]['name'])
            view.change_replay_clip()
        view.gate.seconds = .15
        self.wait_until(lambda: view.camera.latest() is not None)
        return view

    def test_black_stays_uncaptured_until_explicit_manual_snapshot(self):
        view = self.open_clip(5)
        view.confirmed.set(True)
        self.wait_until(lambda: view.gate.since is not None)
        self.wait_until(lambda: view.camera.position.value > .7)
        self.assertFalse(view.captured)
        view.capture()
        self.wait_until(lambda: view.receipt_record is not None)
        record = view.receipt_record
        self.assertIn('capture_analysis_error', record)
        self.assertTrue(record['synthetic'])
        self.assertTrue(record['offline_replay'])
        self.assertEqual(view.feedback_color, 'red')
        self.assertNotIn(record['id'], self.app.project.data.get('local_map', {}).get('nodes', {}))
        view.close()

    def test_motion_then_stability_and_overlap_gate_for_disjoint_scene(self):
        view = self.open_clip(1)
        view.gate.seconds = 1.2  # Use the real interval; decoder cadence must not become a fake motion hold.
        view.confirmed.set(True)
        self.wait_until(lambda: view.camera.position.value > 1)
        self.assertFalse(view.captured)
        self.wait_until(lambda: view.receipt_record is not None)
        self.wait_until(lambda: bool(view.nav.positioner.refs))
        self.assertIs(view.nav.positioner.project, self.app.project)
        count = len(self.app.project.data['images'])
        view.skip_candidates()
        view.replay_clip.set(view.replay_clips[2]['name'])
        view.change_replay_clip()
        self.wait_until(lambda: view.camera.latest() is not None)
        view.confirmed.set(True)
        self.wait_until(lambda: len(self.app.project.data['images']) == count + 1 and not view.pending_path)
        observation = self.app.project.data['local_map']['observations'][view.receipt_record['id']]
        self.assertIn(observation['status'], ('located', 'revisit'))
        view.skip_candidates()
        count += 1
        view.replay_clip.set(view.replay_clips[3]['name'])
        view.change_replay_clip()
        self.wait_until(lambda: view.camera.latest() is not None)
        view.confirmed.set(True)
        self.wait_until(lambda: view.camera.position.value > 3)
        self.assertIsNotNone(view.gate_note, (view.status.get(), view.gate.anchor.std(), view.holding(),
                                              view.auto_capture.get(), view.overlap_allows()))
        self.assertFalse(view.overlap_allows()[0])
        self.assertEqual(len(self.app.project.data['images']), count)
        self.assertEqual(view.feedback_color, 'red')
        self.assertFalse(view.pane.boxes)
        view.close()

    def test_synthetic_blur_is_stable_without_claiming_focus_or_calibration(self):
        data = load_manifest(self.manifest)
        clip = data['clips'][4]
        from flakeid.manual.images import read_image
        image = read_image(self.manifest.parent / clip['frames'][0]['file'])
        gate = StabilityGate()
        current = thumbnail(image)
        self.assertFalse(gate.observe(current, 0))
        self.assertTrue(gate.observe(current, 2))  # Stable blurred pixels are possible.
        self.assertNotIn('calibration_by_objective', self.app.project.data)

    def test_setup_cancel_missing_objective_and_changed_manifest_never_open_usb(self):
        with patch('flakeid.manual.replayui.filedialog.askdirectory', return_value=''):
            setup = self.app.create_replay()
            self.assertIs(self.app.create_replay(), setup)
            setup.start()
            self.assertFalse(self.app.busy)
            setup.close()
        self.app.explore_lens.set('5x')
        self.app.capture_lens.set('5x')
        with patch('tkinter.messagebox.showerror') as error:
            self.assertIsNone(self.app.begin_capture())
            self.assertIn('5x', error.call_args[0][1])
        self.app.explore_lens.set('10x')
        self.app.capture_lens.set('10x')
        path = self.app.project.asset('sources/recording.json')
        path.write_text(path.read_text(encoding='utf-8') + '\n', encoding='utf-8')
        with patch('tkinter.messagebox.showerror') as error:
            self.assertIsNone(self.app.begin_capture())
            self.assertIn('清单已变化', error.call_args[0][1])

    def test_guided_replay_auto_capture_reject_retake_confirm_and_return_low(self):
        guide = self.app.start_flow()
        self.assertFalse(guide.demo)
        self.assertTrue(guide.replay)
        guide.act()  # setup -> connect
        self.assertEqual(guide.stage, 'connect')
        failures = []
        def shoot(retake=False):
            view = self.app.camera_window
            try:
                self.assertEqual(guide.window.state(), 'withdrawn')
                self.assertFalse(view.confirmed.get())
                if retake:
                    view.replay_clip.set(view.replay_clips[1]['name'])
                    view.change_replay_clip()
                view.gate.seconds = .1
                self.wait_until(lambda: view.camera.latest() is not None)
                self.assertFalse(view.captured)
                view.confirmed.set(True)
                self.wait_until(lambda: view.receipt_record is not None)
                self.assertEqual(view.receipt_record['capture_intent']['camera']['trigger'], 'stable_auto')
            except Exception as exc:
                failures.append(exc)
            finally:
                view.close()
        self.root.after(30, shoot)
        guide.act()  # choose replay source -> same camera window -> imported low photo
        if failures:
            raise failures[0]
        self.assertEqual(guide.stage, 'explore')
        guide.refresh_explore()
        self.assertTrue(guide.candidate_options)
        # Choose the large synthetic target, rather than a tiny texture speck.
        number = max(range(len(guide.candidate_options)),
                     key=lambda i: guide.candidate_options[i][1].get('area_px', 0))
        guide.choices.selection_clear(0, 'end')
        guide.choices.selection_set(number)
        low_id = guide.overview_id
        guide.keep()
        self.assertEqual(guide.stage, 'lens')
        guide.act()  # explicit switch to 50x
        self.assertEqual(guide.stage, 'photo')
        self.root.after(30, shoot)
        guide.act()
        if failures:
            raise failures[0]
        guide.refresh_photos()
        first = self.app.project.image(guide.selected_photo)
        self.assertEqual(first['flake_association']['status'], 'pending')
        self.assertFalse(first['flake_association']['spatial_registration'])
        guide.reject()
        self.assertIsNone(guide.selected_photo)
        self.root.after(30, lambda: shoot(True))
        guide.act()
        if failures:
            raise failures[0]
        guide.refresh_photos()
        record = self.app.project.image(guide.selected_photo)
        self.assertNotEqual(record['id'], first['id'])
        self.assertNotIn('detail_review', record)
        guide.act()  # explicit ownership confirmation
        self.assertEqual(guide.stage, 'quality')
        guide.act()  # keep photo, not the scientific conclusion
        self.assertEqual(guide.stage, 'return_low')
        guide.act()
        self.assertEqual(guide.stage, 'explore')
        self.assertIsNone(self.app.active_target)
        self.assertEqual(self.app.current_id, low_id)
        self.assertEqual(self.app.capture_lens.get(), '10x')
        self.assertNotIn('detail_review', self.app.project.image(record['id']))
        guide.close()
        report = json.loads((self.app.project.path.parent / 'replay-report.json').read_text(encoding='utf-8'))
        self.assertEqual(report['counts']['photos'], 3)
        self.assertEqual(report['counts']['automatic'], 3)
        self.assertEqual(report['scientific_validation'], 'not_performed')
        self.assertIn('return_low', report['stages_seen'])

    def test_cancel_retry_and_pause_do_not_save_or_use_stale_frames(self):
        view = self.open_clip()
        first = view.camera
        view.pause_replay()
        view.confirmed.set(True)
        view.capture()
        self.assertFalse(view.captured)
        view.capture_error = None
        view.pause_replay()
        view.restart()
        self.assertIsNone(first.process)
        self.assertFalse(view.confirmed.get())
        self.wait_until(lambda: view.camera.latest() is not None)
        self.assertFalse(self.app.project.data['images'])
        view.close()
        self.assertTrue(self.app.paused)
