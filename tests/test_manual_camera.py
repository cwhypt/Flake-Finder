"""Camera lifecycle and immutable snapshots, without requiring physical hardware."""
from pathlib import Path
import gc
import time
import threading
import unittest
from unittest.mock import patch

import numpy as np
import cv2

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

    def test_raw_photo_and_intent_recover_without_a_full_project_checkpoint(self):
        inbox = FolderInbox(self.folder)
        context = self.context()
        entry = queue_snapshot(inbox, np.full((100, 120, 3), 150, np.uint8), context, {})
        recovered = FolderInbox(self.folder)
        self.assertEqual(recovered.entries[entry['path']]['context']['objective'], context['objective'])
        self.assertEqual(recovered.entries[entry['path']]['context']['target_id'], context['target_id'])
        recovered.finish(entry)
        journal = Path(entry['path'] + '.intent.json')
        self.assertTrue(journal.is_file())  # Finishing in memory is not a durable project commit.
        self.project.save()
        recovered.commit_intents()
        self.assertFalse(journal.exists())
        self.assertTrue(Path(entry['path']).exists())
        self.assertFalse(FolderInbox(self.folder).entries)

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
        metadata = dict(index=0, fourcc='MJPG', controls={'gain': 2},
                        control_report={'gain': dict(status='rejected', readback=0)})
        entry = queue_snapshot(inbox, frame, context, metadata)
        metadata['control_report']['gain']['status'] = 'accepted'
        self.assertEqual(entry['context']['camera']['control_report']['gain']['status'], 'rejected')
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
        while (self.app.busy or self.app.capture_worker and self.app.capture_worker.busy) and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.02)
        if self.app.camera_window is not None:
            self.app.camera_window.close()
        if self.app.capture_worker:
            self.app.capture_worker.close()
        guided_tests.GuidedTests.tearDown(self)
        gc.collect()

    def wait_import(self):
        gc.collect()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            self.root.update()
            if (not self.app.busy and not self.app.inbox.entries and
                    not any(r.get('analysis_pending') for r in self.app.project.data['images'])):
                return
            time.sleep(.02)
        self.fail('Snapshot did not finish importing')

    def wait_until(self, condition, seconds=15):
        gc.collect()
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.root.update()
            if condition():
                return
            time.sleep(.02)
        self.fail('Live preview did not reach the expected state')

    def test_real_live_start_installs_marker_scale_and_freezes_it_in_snapshot(self):
        class FullSizeCamera(FakeCamera):
            def __init__(self, config):
                super().__init__(config)
                self.frame = np.full((1920, 2560, 3), 140, np.uint8)
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        with patch('flakeid.manual.cameraui.LiveCamera', FullSizeCamera):
            view = self.app.begin_capture()
            view.auto_capture.set(False)
            self.assertEqual(self.app.project.data['objective_calibrations']['20x']['pixel_um'], .305)
            self.assertIn('0.607', view.scale_status.get())
            self.assertIn('2560×1920', view.scale_status.get())
            view.confirmed.set(True)
            view.capture()
            self.wait_until(lambda: view.pending_path is not None)
            captured_path = view.pending_path
            self.wait_import()
            record = next(r for r in self.app.project.data['images'] if r.get('capture_source') == captured_path)
            self.assertEqual(record['settings']['pixel_um'], .607)
            self.assertTrue(record['capture_intent']['pixel_calibration']['applied'])
            self.assertEqual(record['capture_intent']['pixel_calibration']['source']['layer'], 12)
            view.close()

    def test_stable_auto_capture_holds_candidates_and_movement_clears_old_feedback(self):
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        count = len(self.app.project.data['images'])
        targets = len(self.app.project.data['candidates'])
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            view = self.app.begin_capture()
            view.gate.seconds = .03
            self.assertTrue(view.auto_capture.get())
            self.assertFalse(view.captured)  # Objective confirmation is still required.
            view.confirmed.set(True)
            self.wait_until(lambda: view.receipt_record is not None and bool(view.pane.boxes))
            self.assertFalse(view.closed)
            self.assertEqual(view.feedback_color, 'yellow')
            self.assertEqual(view.receipt_record['capture_intent']['camera']['trigger'], 'stable_auto')
            self.root.deiconify()
            view.window.geometry('800x620')
            self.root.update()
            view.toggle_settings()
            self.root.update()
            self.assertEqual(view.window.state(), 'withdrawn')
            self.assertEqual(self.root.grab_current(), view.settings_window)
            self.assertFalse(view.confirmed.get())
            view.hide_settings()
            self.wait_until(lambda: view.footer.winfo_height() >= view.footer.winfo_reqheight())
            self.assertEqual(self.root.grab_current(), view.window)
            view.confirmed.set(True)
            self.assertGreaterEqual(view.footer.winfo_height(), view.footer.winfo_reqheight())
            self.assertLessEqual(view.primary.winfo_rooty() + view.primary.winfo_height(),
                                 view.window.winfo_rooty() + view.window.winfo_height())
            self.assertEqual(len(self.app.project.data['images']), count + 1)
            self.assertEqual(len(self.app.project.data['candidates']), targets)  # No automatic target selection.
            self.assertIn('切换物镜', view.primary.cget('text'))
            self.wait_until(lambda: view.gate.since is not None)
            view.skip_candidates()
            self.wait_until(lambda: view.feedback_color == 'green')
            self.assertEqual(len(self.app.project.data['images']), count + 1)
            view.auto_capture.set(False)
            view.camera.frame = cv2.warpAffine(view.camera.frame, np.float32([[1, 0, 70], [0, 1, 0]]), (900, 650),
                                               borderMode=cv2.BORDER_REPLICATE)
            self.wait_until(lambda: view.feedback_color == 'red' and not view.pane.boxes)
            self.assertEqual(len(self.app.project.data['images']), count + 1)
            view.auto_capture.set(True)
            self.wait_until(lambda: view.gate_note is not None)
            self.assertEqual(len(self.app.project.data['images']), count + 1)
            view.capture()  # Insufficient matching texture holds automatic capture; a manual attempt is still allowed.
            self.wait_until(lambda: len(self.app.project.data['images']) == count + 2 and view.receipt_record is not None)
            self.assertEqual(view.feedback_color, 'red')  # One rectangle lacks enough features to stitch reliably.
            self.assertIn('拼接', view.status.get())
            view.close()

    def test_manual_retake_of_same_pixels_cannot_turn_duplicate_into_green(self):
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            view = self.app.begin_capture()
            view.auto_capture.set(False)
            view.confirmed.set(True)
            view.capture()
            self.wait_until(lambda: view.receipt_record is not None)
            self.assertEqual(view.receipt_record['capture_intent']['camera']['trigger'], 'operator')
            count = len(self.app.project.data['images'])
            view.capture()
            self.wait_until(lambda: not view.pending_path and not view.saving and not self.app.busy)
            self.assertEqual(len(self.app.project.data['images']), count)
            self.assertEqual(view.feedback_color, 'red')
            self.assertIn('相同照片', view.status.get())
            view.close()

    def test_camera_settings_cancel_validate_apply_retry_and_return(self):
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            view = self.app.begin_capture()
            original = view.camera
            view.confirmed.set(True)
            view.toggle_settings()
            view.camera_auto['auto_exposure'].set('手动')
            view.camera_values['exposure'].set('nan')
            view.index.set('1')
            view.apply_settings()
            self.assertIs(view.camera, original)
            self.assertEqual(self.root.grab_current(), view.settings_window)
            self.assertIn('有限数值', view.control_status.get())
            view.hide_settings()  # Cancelled drafts must not affect retry.
            view.restart()
            self.assertEqual(view.camera.config['controls'], {})
            self.assertEqual(view.camera.config['index'], 0)
            view.toggle_settings()
            view.camera_values['exposure'].set('-6')
            view.camera_values['gain'].set('2')
            view.apply_settings()
            self.assertTrue(original.closed)
            self.assertEqual(view.camera.config['controls'],
                             dict(auto_exposure=False, exposure=-6., gain=2.))
            self.assertEqual(view.camera.config['index'], 1)
            self.assertFalse(view.confirmed.get())
            self.assertEqual(view.window.state(), 'normal')
            self.assertEqual(self.root.grab_current(), view.window)
            self.assertFalse(self.app.inbox.entries)
            view.camera.metadata = dict(view.camera.metadata,
                                        control_report={'gain': dict(status='rejected', readback=0)})
            view.show_control_report()
            self.assertIn('驱动拒绝', view.control_status.get())
            view.close()
            self.assertFalse(view.settings_window.winfo_exists())

    def test_capture_delay_input_roundtrip_and_old_profile_uses_five_percent(self):
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            view = self.app.begin_capture()
            view.auto_capture.set(False)
            self.assertEqual(view.gate.seconds, 0)
            view.capture_delay.set('0.4')
            view.apply_capture_delay()
            self.assertEqual(view.gate.seconds, .4)
            self.assertEqual(self.app.project.data['auto_capture_delay_seconds'], .4)
            view.capture_delay.set('nan')
            view.apply_capture_delay()
            self.assertEqual(view.gate.seconds, .4)
            view.close()
            view = self.app.begin_capture()
            view.auto_capture.set(False)
            self.assertEqual(view.gate.seconds, .4)
            view.capture_delay.set('0')
            view.apply_capture_delay()
            self.assertEqual(view.gate.seconds, 0)
            old_context = self.app.context()
            old_context['settings']['min_overlap'] = .12
            with patch.object(self.app, 'context', return_value=old_context):
                view.confirmed.set(True)
                view.capture()
                self.wait_until(lambda: not view.saving)
            entry = next(iter(self.app.inbox.entries.values()))
            self.assertEqual(entry['context']['settings']['min_overlap'], .05)
            view.close()

    def test_low_texture_does_not_auto_capture_but_manual_dark_photo_is_preserved(self):
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            view = self.app.begin_capture()
            view.camera.frame[:] = 0
            view.confirmed.set(True)
            view.gate.seconds = .01
            self.wait_until(lambda: view.gate.since is not None)
            self.assertFalse(view.captured)
            view.capture()
            self.wait_until(lambda: view.receipt_record is not None)
            self.assertIn('capture_analysis_error', view.receipt_record)
            self.assertEqual(view.feedback_color, 'red')
            view.close()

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
            view.close()  # The user may return while the preserved queue finishes importing.
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            self.root.after(50, shoot)
            guide.act()  # connect -> live -> saved low photo -> explore
            self.assertEqual(guide.stage, 'explore')
            self.wait_import()
            self.app.select_id(self.app.project.data['images'][-1]['id'])  # Background completion preserves prior browsing.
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
                self.wait_until(lambda: camera.closed)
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

    def test_preview_continues_without_control_poll_and_does_not_repaint_same_frame(self):
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            view = self.app.begin_capture()
            view.auto_capture.set(False)
            view.window.after_cancel(view.timer)
            view.timer = None  # Focus/navigation/control polling is deliberately stopped.
            self.wait_until(lambda: view.preview_stats['frames'] >= 4)
            self.assertIsNotNone(view.pane.image)
            count = view.preview_stats['frames']
            stamp = view.last_stamp
            view.camera.latest = lambda: (view.camera.frame.copy(), stamp)
            finished = []
            self.root.after(150, lambda: finished.append(True))
            self.wait_until(lambda: bool(finished))
            self.assertEqual(view.preview_stats['frames'], count)
            self.assertFalse(view.captured)
            view.close()
            self.assertIsNone(view.preview_timer)

    def test_slow_optical_flow_preprocessing_cannot_hold_live_preview(self):
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        entered, release = threading.Event(), threading.Event()
        from flakeid.manual.livemotion import small_gray
        def slow_resize(frame):
            entered.set()
            release.wait(10)
            return small_gray(frame)
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera), \
                patch('flakeid.manual.livemotion.small_gray', side_effect=slow_resize):
            view = self.app.begin_capture()
            view.auto_capture.set(False)
            try:
                self.wait_until(entered.is_set)
                frames = view.preview_stats['frames']
                self.wait_until(lambda: view.preview_stats['frames'] >= frames+3)
                self.assertIsNone(view.motion.latest(time.monotonic()))
                self.assertFalse(view.captured)
            finally:
                release.set()
                view.close()
                view.motion.thread.join(2)
                self.assertFalse(view.motion.thread.is_alive())

    def test_slow_photo_write_does_not_stop_preview_or_serialize_project_on_tk(self):
        from flakeid.manual.cameraui import PREVIEW_HZ
        self.assertEqual(PREVIEW_HZ, 15)
        self.app.project.data['simulation'] = False
        self.app.group.set('A')
        entered, release = threading.Event(), threading.Event()
        def slow_save(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise OSError('test writer timeout')
            return queue_snapshot(*args, **kwargs)
        with patch('flakeid.manual.cameraui.LiveCamera', FakeCamera):
            view = self.app.begin_capture()
            view.auto_capture.set(False)
            view.confirmed.set(True)
            with patch('flakeid.manual.cameraui.queue_snapshot', side_effect=slow_save), \
                    patch.object(self.app.project, 'save', wraps=self.app.project.save) as project_save:
                try:
                    view.capture()
                    self.wait_until(entered.is_set)
                    frames = view.preview_stats['frames']
                    self.wait_until(lambda: view.preview_stats['frames'] >= frames+3)
                    self.assertTrue(view.saving)
                    project_save.assert_not_called()
                    release.set()
                    self.wait_until(lambda: not view.saving)
                    self.assertEqual(view.feedback_color, 'yellow')
                    project_save.assert_not_called()
                    self.assertTrue(self.app.capture_state_dirty)
                finally:
                    release.set()
                    self.wait_until(lambda: not view.saving)
                    view.close()
                self.assertGreaterEqual(project_save.call_count, 1)
