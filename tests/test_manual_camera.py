"""Camera lifecycle and immutable snapshots, without requiring physical hardware."""
from pathlib import Path
import gc
import time
import unittest
from unittest.mock import patch

import numpy as np

from flakeid.manual.acquisition import FolderInbox, import_capture, review_capture
from flakeid.manual.camera import LiveCamera, queue_snapshot, _stream
from flakeid.manual.images import read_image
import test_manual_acquisition as acquisition_tests
import test_manual_guided as guided_tests


def blocked_driver():
    time.sleep(30)


class CameraTests(unittest.TestCase):
    def test_blocked_driver_can_be_cancelled_and_closed_twice(self):
        camera = LiveCamera()
        camera.process = camera.ctx.Process(target=blocked_driver, daemon=True)
        camera.process.start()
        process = camera.process
        start = time.monotonic()
        camera.close()
        camera.close()
        self.assertLess(time.monotonic() - start, 2)
        self.assertFalse(process.is_alive())

    def test_no_frames_timeout_and_stale_frame_cannot_be_photographed(self):
        camera = LiveCamera()
        try:
            camera.started = time.monotonic() - 11
            with self.assertRaisesRegex(ValueError, '超时'):
                camera.latest()
            camera.started = time.monotonic()
            camera.metadata = dict(camera.config)
            camera.stamp.value = time.monotonic() - 2
            self.assertIsNone(camera.latest())
        finally:
            camera.close()

    def test_resolution_mismatch_is_an_error_and_driver_is_released(self):
        camera = LiveCamera()
        class Driver:
            released = False
            def isOpened(self): return True
            def set(self, *args): return True
            def get(self, prop):
                import cv2
                return cv2.VideoWriter_fourcc(*'MJPG') if prop == cv2.CAP_PROP_FOURCC else 0
            def getBackendName(self): return 'FAKE'
            def read(self): return True, np.zeros((20, 30, 3), np.uint8)
            def release(self): self.released = True
        driver = Driver()
        try:
            with patch('flakeid.manual.camera.cv2.VideoCapture', return_value=driver):
                _stream(camera.config, camera.pixels, camera.lock, camera.stamp, camera.stop, camera.messages)
            with self.assertRaisesRegex(ValueError, '分辨率'):
                # Queue feeder may need a moment; read the worker's error deterministically.
                kind, value = camera.messages.get(timeout=2)
                camera.error = value
                camera.latest()
            self.assertTrue(driver.released)
        finally:
            camera.close()


class SnapshotTests(unittest.TestCase):
    setUp = acquisition_tests.AcquisitionTests.setUp
    tearDown = acquisition_tests.AcquisitionTests.tearDown
    context = acquisition_tests.AcquisitionTests.context

    def test_dark_snapshot_is_saved_for_review_without_inventing_analysis_or_map(self):
        inbox = FolderInbox(self.folder)
        frame = np.zeros((180, 240, 3), np.uint8)
        entry = queue_snapshot(inbox, frame, self.context(), {})
        result = import_capture(self.project, entry)
        record = result['project'].image(result['image_id'])
        self.assertIn('Too few usable', record['capture_analysis_error'])
        self.assertEqual(result['detection']['candidates'], [])
        self.assertIsNone(result['map_observation'])
        np.testing.assert_array_equal(read_image(result['project'].asset(record['file'])), frame)
    # Use the acquisition fixture and exercise the real import/analysis/review route.
    def test_snapshot_preserves_pixels_and_click_context_across_retry_and_restart(self):
        inbox = FolderInbox(self.folder, clock=lambda: self.time)
        frame = np.full((180, 240, 3), 150, np.uint8)
        frame[60:110, 70:130] = 110
        context = self.context()
        entry = queue_snapshot(inbox, frame, context, dict(index=0, fourcc='MJPG'))
        np.testing.assert_array_equal(read_image(entry['path']), frame)
        context['objective'] = '50x'
        ready = inbox.poll(context)
        self.assertEqual(ready[0]['context']['objective'], '10x')
        inbox.retry(entry)
        restored = FolderInbox(self.folder, clock=lambda: self.time)
        restored.restore(list(inbox.entries.values()))
        self.time += 3
        saved = restored.poll(context)[0]
        result = import_capture(self.project, saved)
        low = result['project'].image(result['image_id'])
        self.assertEqual(low['settings']['objective'], '10x')
        self.assertEqual(low['capture_intent']['camera']['width'], 240)
        self.assertNotIn('flake_association', low)
        target = result['project'].add_region(low['id'], 'candidate', [70, 60, 60, 50])
        self.project = result['project']
        high = queue_snapshot(inbox, frame - 1, self.context(target['id'], '50x'), dict(index=0))
        imported = import_capture(self.project, high)
        record = imported['project'].image(imported['image_id'])
        self.assertEqual(record['flake_association']['status'], 'pending')
        review_capture(imported['project'], record['id'], True)
        self.assertFalse(record['flake_association']['spatial_registration'])
        self.assertNotEqual(record.get('detail_review', {}).get('status'), 'accepted')
        self.assertTrue(Path(entry['path']).exists())

    def test_two_snapshots_never_overwrite_and_failed_encoding_does_not_queue(self):
        inbox = FolderInbox(self.folder)
        frame = np.zeros((180, 240, 3), np.uint8)
        a = queue_snapshot(inbox, frame, self.context(), {})
        b = queue_snapshot(inbox, frame, self.context(), {})
        self.assertNotEqual(a['path'], b['path'])
        with patch('flakeid.manual.camera.cv2.imencode', return_value=(False, None)):
            with self.assertRaises(ValueError):
                queue_snapshot(inbox, frame, self.context(), {})
        self.assertEqual(len(inbox.entries), 2)


class FakeCamera:
    serial = 0
    unavailable = False
    def __init__(self, config):
        self.config = config
        self.metadata = dict(config, backend='TEST')
        self.closed = False
        FakeCamera.serial += 1
        self.frame = np.full((650, 900, 3), 155 + FakeCamera.serial, np.uint8)
        self.frame[220:340, 310:450] = 110
    def start(self): pass
    def close(self): self.closed = True
    def latest(self):
        if self.unavailable:
            raise ValueError('测试断线')
        return self.frame.copy(), time.monotonic()


class CameraJourneyTests(unittest.TestCase):
    def setUp(self):
        # Tk interpreters from earlier window tests must be collected on their owning thread.
        gc.collect()
        guided_tests.GuidedTests.setUp(self)

    def tearDown(self):
        self.app.paused = True
        deadline = time.monotonic() + 30
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.02)
        if self.app.camera_window is not None:
            self.app.camera_window.close()
        guided_tests.GuidedTests.tearDown(self)
        gc.collect()

    def wait_import(self):
        gc.collect()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.root.update()
            if not self.app.busy and not self.app.inbox.entries:
                return
            time.sleep(.02)
        self.fail('Snapshot did not finish importing')

    def test_live_explore_detail_reject_retake_and_return_low(self):
        self.app.project.data['simulation'] = False
        guide = self.app.start_flow()
        guide.act()
        self.assertEqual(guide.source.get(), 'live')
        cameras = []
        def shoot():
            view = self.app.camera_window
            self.assertEqual(guide.window.state(), 'withdrawn')
            cameras.append(view.camera)
            view.confirmed.set(True)
            view.capture()
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            self.root.after(50, shoot)
            guide.act()  # connect -> live -> saved low photo -> explore
            self.assertEqual(guide.stage, 'explore')
            self.wait_import()
            guide.refresh_explore()
            guide.keep()
            self.assertEqual(guide.stage, 'lens')
            self.assertEqual(self.app.capture_lens.get(), '10x')
            guide.act()  # explicit switch to 50x
            self.assertEqual(guide.stage, 'photo')
            self.assertIsNone(guide.selected_photo)
            self.root.after(50, shoot)
            guide.act()  # no photo yet -> live capture; never confirms ownership
            self.wait_import()
            guide.refresh_photos()
            record = self.app.project.image(guide.selected_photo)
            self.assertEqual(record['flake_association']['status'], 'pending')
            guide.reject()
            self.assertIsNone(guide.selected_photo)
            self.assertEqual(guide.stage, 'photo')
            self.root.after(50, shoot)
            guide.act()
            self.wait_import()
            guide.refresh_photos()
            guide.act()  # explicit ownership
            self.assertEqual(guide.stage, 'quality')
            record = self.app.project.image(guide.selected_photo)
            self.assertEqual(record['flake_association']['status'], 'confirmed')
            self.assertNotIn('detail_review', record)
            guide.retake()  # Quality review is independent of the already-confirmed ownership.
            self.assertEqual(record['detail_review']['status'], 'retake')
            self.assertEqual(record['flake_association']['status'], 'confirmed')
            guide.act()  # lens confirmation again
            self.root.after(50, shoot)
            guide.act()
            self.wait_import()
            guide.refresh_photos()
            guide.act()  # New photo needs its own ownership decision.
            self.assertEqual(guide.stage, 'quality')
            guide.act()
            self.assertEqual(guide.stage, 'return_low')
            self.assertEqual(self.app.capture_lens.get(), '50x')
            guide.act()
            self.assertEqual(guide.stage, 'explore')
            self.assertEqual(self.app.capture_lens.get(), '10x')
            self.assertIsNone(self.app.active_target)
            self.assertTrue(all(c.closed for c in cameras))
            self.assertEqual(self.root.grab_current(), guide.window)

    def test_cancel_disconnect_retry_and_close_release_camera_without_saving(self):
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        before = len(self.app.project.data['images'])
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            view = self.app.begin_capture()
            camera = view.camera
            view.capture()  # physical objective not confirmed
            self.assertFalse(view.captured)
            FakeCamera.unavailable = True
            try:
                view.poll()
                self.assertTrue(camera.closed)
                self.assertIn('断线', view.status.get())
                self.assertEqual(str(view.primary.cget('state')), 'disabled')
            finally:
                FakeCamera.unavailable = False
            view.restart()
            camera = view.camera
            view.close()
            self.assertTrue(camera.closed)
            self.assertTrue(self.app.paused)
            self.assertEqual(len(self.app.project.data['images']), before)
            self.assertFalse(self.app.inbox.entries)
            self.assertIsNone(self.app.camera_window)
            view = self.app.begin_capture()
            self.assertFalse(self.app.paused)
            view.close()

    def test_changed_capture_context_cannot_save_and_error_remains_visible(self):
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            view = self.app.begin_capture()
            view.confirmed.set(True)
            self.app.group.set('another sample')
            view.capture()
            self.assertFalse(view.captured)
            self.assertFalse(self.app.inbox.entries)
            self.assertIn('样品/倍率/目标已改变', view.status.get())
            view.poll()
            self.assertIn('样品/倍率/目标已改变', view.status.get())
            view.close()
