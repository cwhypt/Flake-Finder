"""Durable two-phase ingestion and live capture while an independent worker is occupied."""
from concurrent.futures import Future
from copy import deepcopy
import time
import unittest
from unittest.mock import patch

import numpy as np

from flakeid.manual.captureworker import calculate, merge_result
from flakeid.manual.project import Project
from flakeid.manual.shortlist import select, for_record
import test_manual_acquisition as fixtures
import test_manual_camera as camera_tests


class ShortlistTests(unittest.TestCase):
    def test_display_cap_preserves_detector_order_and_never_filters_pixels(self):
        image = np.full((800, 1200, 3), 140, np.uint8)
        candidates = [dict(candidate_id=i, bbox_x=30+(i % 12)*90, bbox_y=30+(i // 12)*70,
                           bbox_w=20, bbox_h=20, area_px=100+i, contrast_norm=.2) for i in range(120)]
        edge = dict(candidates[0], candidate_id=999, bbox_x=0, area_px=5000)
        selected, info = select(candidates + [edge], image)
        self.assertEqual(len(selected), 50)
        self.assertEqual(selected, candidates[:50])
        self.assertEqual(select([edge] + candidates, image)[0][0], edge)
        self.assertEqual(select(candidates, np.zeros_like(image))[0], selected)
        self.assertEqual(info['raw'], 121)
        selected, info = select(candidates[:3], image)
        self.assertEqual(len(selected), 3)
        selected, info = select(candidates, image, count=1000)
        self.assertEqual(len(selected), 100)
        record = dict(settings={'objective': '10x'}, detection_proposals=candidates)
        project = Project('unused.json', {'candidate_limit': 50})
        self.assertEqual(len(for_record(project, record, image)), 50)
        self.assertEqual(len(record['detection_proposals']), 120)  # Browsing an old project is read-only.


class MergeTests(unittest.TestCase):
    setUp = fixtures.AcquisitionTests.setUp
    tearDown = fixtures.AcquisitionTests.tearDown
    context = fixtures.AcquisitionTests.context

    def test_ingest_commits_map_before_recognition_and_analysis_preserves_ownership_edits(self):
        from flakeid.manual.acquisition import FolderInbox
        from flakeid.manual.camera import queue_snapshot
        inbox = FolderInbox(self.folder)
        frame = np.full((300, 400, 3), 150, np.uint8)
        frame[80:150, 100:190] = 100
        entry = queue_snapshot(inbox, frame, self.context(), {})
        baseline = deepcopy(self.project.data)
        original_json = self.project.path.read_bytes()
        imported = calculate(self.project.path, baseline, entry)
        self.assertEqual(self.project.path.read_bytes(), original_json)  # Child never writes live project JSON.
        record = imported['project'].image(imported['image_id'])
        self.assertTrue(record['analysis_pending'])
        self.assertIn(record['id'], imported['project'].data['local_map']['nodes'])
        self.assertEqual(imported['detection']['candidates'], [])
        self.project.data['active_capture_target'] = 'preserve-user-selection'
        merge_result(self.project, imported, baseline)
        self.assertEqual(self.project.data['active_capture_target'], 'preserve-user-selection')
        self.project.data.pop('active_capture_target')
        self.project.save()
        restored = Project.load(self.project.path)
        self.assertTrue(restored.image(record['id'])['analysis_pending'])
        self.assertEqual(restored.image(record['id'])['pending_entry']['context'], entry['context'])
        baseline = deepcopy(self.project.data)
        analyzed = calculate(self.project.path, baseline, entry, record['id'])
        live = self.project.image(record['id'])
        live['flake_association'] = dict(status='confirmed', target_id='operator-edited')
        live['detail_review'] = dict(status='retake')
        merge_result(self.project, analyzed, baseline)
        self.assertFalse(live.get('analysis_pending'))
        self.assertEqual(live['flake_association']['status'], 'confirmed')
        self.assertEqual(live['detail_review']['status'], 'retake')
        self.assertEqual(live['detection_proposals'], analyzed['detection']['candidates'])

        # Changing analysis inputs while a job runs must cause a fresh calculation.
        live['analysis_pending'] = True
        live['pending_entry'] = entry
        baseline = deepcopy(self.project.data)
        analyzed = calculate(self.project.path, baseline, entry, live['id'])
        live['exclude_rois'] = [[20, 20, 10, 10]]
        with self.assertRaises(ValueError):
            merge_result(self.project, analyzed, baseline)
        self.assertTrue(live['analysis_pending'])

    def test_concurrent_map_edit_is_preserved_and_marked_for_relocation(self):
        from flakeid.manual.acquisition import FolderInbox
        from flakeid.manual.camera import queue_snapshot
        entry = queue_snapshot(FolderInbox(self.folder), np.full((100, 120, 3), 150, np.uint8), self.context(), {})
        baseline = deepcopy(self.project.data)
        imported = calculate(self.project.path, baseline, entry)
        self.project.data['local_map'] = dict(schema_version=1, nodes={}, observations={}, operator_note='keep')
        merge_result(self.project, imported, baseline)
        self.assertEqual(self.project.data['local_map']['operator_note'], 'keep')
        self.assertIn('map_warning', self.project.image(imported['image_id']))


class HeldExecutor:
    def __init__(self, *args, **kwargs):
        self.calls = []
    def submit(self, function, *args):
        future = Future()
        self.calls.append((function, args, future))
        return future
    def shutdown(self, **kwargs):
        for _, _, future in self.calls:
            if not future.done():
                future.cancel()


class PipelineTests(unittest.TestCase):
    setUp = camera_tests.CameraJourneyTests.setUp
    tearDown = camera_tests.CameraJourneyTests.tearDown
    wait_until = camera_tests.CameraJourneyTests.wait_until

    def test_zero_wait_auto_capture_does_not_repeat_an_unchanged_view(self):
        self.app.project.data.update(simulation=False, acquisition_style='panorama')
        self.app.group.set('A')
        with patch('flakeid.manual.captureworker.ProcessPoolExecutor', HeldExecutor), \
                patch('flakeid.manual.cameraui.LiveCamera', camera_tests.FakeCamera):
            view = self.app.begin_capture()
            self.assertEqual(view.gate.seconds, 0)
            view.confirmed.set(True)
            self.wait_until(lambda: len(view.queued_views) == 1)
            finished = []
            self.root.after(500, lambda: finished.append(True))
            self.wait_until(lambda: bool(finished))
            self.assertEqual(len(view.queued_views), 1)
            self.assertEqual(len(self.app.inbox.entries), 1)
            self.app.running = False
            view.close()
            if self.app.capture_worker:
                self.app.capture_worker.close()
                self.app.capture_worker.busy = False

    def test_second_photo_and_objective_switch_while_first_import_is_blocked(self):
        self.app.project.data.update(simulation=False, acquisition_style='interleaved')
        self.app.group.set('A')
        with patch('flakeid.manual.captureworker.ProcessPoolExecutor', HeldExecutor), \
                patch('flakeid.manual.cameraui.LiveCamera', camera_tests.FakeCamera):
            view = self.app.begin_capture()
            view.auto_capture.set(False)
            view.confirmed.set(True)
            view.capture()
            self.wait_until(lambda: self.app.capture_worker is not None and self.app.capture_worker.busy)
            self.assertFalse(self.app.busy)
            self.assertFalse(view.saving)
            self.assertIsNone(view.pending_path)
            self.assertEqual(view.feedback_color, 'yellow')
            with patch('flakeid.manual.cameraui.queue_snapshot', side_effect=OSError('test disk full')):
                view.capture()  # A failed retake must not be hidden by an older successful pending photo.
                self.wait_until(lambda: not view.saving)
                finished = []
                self.root.after(150, lambda: finished.append(True))
                self.wait_until(lambda: bool(finished))
                self.assertEqual(view.feedback_color, 'red')
                self.assertIn('test disk full', view.capture_error)
            view.capture_error = None
            # Change field while import is still blocked. Tk callbacks and saving continue.
            view.camera.frame = np.roll(view.camera.frame, 60, axis=1)
            self.wait_until(lambda: view.feedback_color == 'red')
            view.capture()
            self.wait_until(lambda: len(view.queued_views) == 2)
            self.assertEqual(len(self.app.inbox.entries), 2)
            self.assertFalse(self.app.busy)
            previous_id = self.app.current_id
            view.close()
            self.app.active_target = self.target['id']
            self.app.capture_lens.set('50x')
            high = self.app.begin_capture()
            self.assertEqual(high.context['objective'], '50x')
            high.auto_capture.set(False)
            high.confirmed.set(True)
            high.capture()
            self.wait_until(lambda: not high.saving and len(self.app.inbox.entries) == 3)
            entries = list(self.app.inbox.entries.values())
            self.assertEqual([e['context']['objective'] for e in entries], ['10x', '10x', '50x'])
            self.assertEqual(entries[-1]['context']['target_id'], self.target['id'])
            function, args, future = self.app.capture_worker.executor.calls[0]
            future.set_result(function(*args))
            self.wait_until(lambda: any(r.get('analysis_pending') for r in self.app.project.data['images']))
            self.wait_until(lambda: len(self.app.capture_worker.executor.calls) >= 2)
            self.assertEqual(self.app.capture_worker.executor.calls[1][1][2]['context']['objective'], '50x')
            self.assertEqual(self.app.capture_lens.get(), '50x')
            self.assertEqual(self.app.active_target, self.target['id'])
            self.assertEqual(self.app.current_id, previous_id)
            high.close()
            # Cancel deliberately held test jobs; durable entries remain in project/inbox.
            self.app.running = False
            self.app.capture_worker.close()
            self.app.capture_worker.busy = False
