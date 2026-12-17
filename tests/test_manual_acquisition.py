from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import os
import tempfile
import unittest

from tkhelper import tk, require_tk

import cv2
import numpy as np

from flakeid.manual.acquisition import FolderInbox, capture_context, import_capture, pin_proposal, review_capture
from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.project import Project
from test_manual import TEST_TMP


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.root = Path(self.temp.name)
        self.folder = self.root / 'camera'
        self.folder.mkdir()
        self.time = 0
        self.project = Project.create(self.root / 'project/run.json')

    def tearDown(self):
        self.temp.cleanup()

    def photo(self, name='shot.png', darker=False):
        image = np.full((180, 240, 3), 150, np.uint8)
        image[60:110, 70:130] = 110 if darker else 130
        path = self.folder / name
        write_image(path, image)
        return path

    def context(self, target=None, objective='10x'):
        ctx = capture_context(self.project, 'wafer A', objective, '10x', target)
        ctx['settings'] = asdict(Settings(objective=objective))
        return ctx

    def stable(self, inbox, context):
        inbox.poll(context)
        self.time += 3
        return inbox.poll(context)[0]

    def test_old_files_ignored_but_new_versions_detected(self):
        path = self.photo()
        inbox = FolderInbox(self.folder, clock=lambda: self.time)
        self.assertEqual(inbox.poll(self.context()), [])
        old = path.stat()
        self.photo(darker=True)
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 1000000000))
        entry = self.stable(inbox, self.context())
        self.assertEqual(entry['path'], str(path.resolve()))
        inbox.finish(entry)
        self.assertEqual(inbox.poll(self.context()), [])

    def test_incomplete_file_waits_for_stability_and_context_never_changes(self):
        inbox = FolderInbox(self.folder, clock=lambda: self.time)
        path = self.folder / 'writing.jpg'
        path.write_bytes(b'partial')
        original = self.context()
        self.assertEqual(inbox.poll(original), [])
        self.time += 1
        path.write_bytes(b'partial with more bytes')
        changed = deepcopy(original)
        changed['objective'] = '50x'
        self.assertEqual(inbox.poll(changed), [])
        self.time += 3
        entry = inbox.poll(changed)[0]
        self.assertEqual(entry['context']['objective'], '10x')

    def test_deleted_files_leave_queue_and_retry_is_delayed(self):
        inbox = FolderInbox(self.folder, clock=lambda: self.time)
        path = self.photo()
        entry = self.stable(inbox, self.context())
        inbox.retry(entry)
        self.assertEqual(inbox.poll(self.context()), [])
        self.time += 3
        self.assertEqual(inbox.poll(self.context())[0]['attempts'], 1)
        path.unlink()
        inbox.poll(self.context())
        self.assertEqual(inbox.entries, {})

    def test_saved_queue_restores_original_context_even_when_existing_photos_are_ignored(self):
        inbox = FolderInbox(self.folder, clock=lambda: self.time)
        self.photo()
        inbox.poll(self.context())
        saved = deepcopy(list(inbox.entries.values()))
        restarted = FolderInbox(self.folder, clock=lambda: self.time)
        restarted.restore(saved)
        self.time += 3
        changed = self.context()
        changed['sample_group'] = 'another sample'
        ready = restarted.poll(changed)
        self.assertEqual(ready[0]['context']['sample_group'], 'wafer A')

    def test_filename_disagrees_with_selected_objective_is_not_silently_imported(self):
        inbox = FolderInbox(self.folder, clock=lambda: self.time)
        self.photo('50x unexpected.png')
        entry = self.stable(inbox, self.context())
        with self.assertRaisesRegex(ValueError, 'Filename objective'):
            import_capture(self.project, entry)

    def test_import_analyze_pin_and_detail_review_roundtrip(self):
        inbox = FolderInbox(self.folder, clock=lambda: self.time)
        self.photo()
        entry = self.stable(inbox, self.context())
        result = import_capture(self.project, entry)
        self.assertFalse(result['duplicate'])
        self.project = result['project']
        proposal = result['detection']['candidates'][0]
        target = pin_proposal(self.project, result['image_id'], proposal)
        self.assertEqual(pin_proposal(self.project, result['image_id'], proposal)['id'], target['id'])
        self.project.save()
        inbox.finish(entry)
        self.photo('detail.png', darker=True)
        detail_context = self.context(target['id'], '50x')
        detail_entry = self.stable(inbox, detail_context)
        imported = import_capture(self.project, detail_entry)
        self.project = imported['project']
        detail = self.project.image(imported['image_id'])
        self.assertEqual(detail['flake_association']['status'], 'pending')
        self.assertEqual(self.project.data['links'], [])
        review_capture(self.project, detail['id'], True)
        self.project.save()
        restored = Project.load(self.project.path)
        self.assertEqual(restored.image(detail['id'])['flake_association']['status'], 'confirmed')
        self.assertFalse(restored.image(detail['id'])['flake_association']['spatial_registration'])

    def test_detail_requires_a_target_and_sample_consistency(self):
        with self.assertRaisesRegex(ValueError, 'Select a current flake'):
            self.context(objective='50x')
        record = self.project.add_image(self.photo(), Settings())
        record['sample_group'] = 'wafer B'
        target = self.project.add_region(record['id'], 'candidate', [50, 50, 60, 60])
        with self.assertRaisesRegex(ValueError, 'different sample'):
            self.context(target['id'], '50x')

    def test_duplicate_does_not_relabel_or_reassociate_original(self):
        self.photo()
        inbox = FolderInbox(self.folder, include_existing=True, clock=lambda: self.time)
        entry = self.stable(inbox, self.context())
        first = import_capture(self.project, entry)
        second = import_capture(first['project'], entry)
        self.assertTrue(second['duplicate'])
        self.assertEqual(len(second['project'].data['images']), 1)

    def test_corrupt_and_changed_photos_do_not_modify_saved_project(self):
        inbox = FolderInbox(self.folder, clock=lambda: self.time)
        path = self.folder / 'bad.jpg'
        path.write_bytes(b'incomplete')
        entry = self.stable(inbox, self.context())
        before = self.project.path.read_bytes()
        with self.assertRaises(ValueError):
            import_capture(self.project, entry)
        self.assertEqual(self.project.path.read_bytes(), before)
        path.write_bytes(b'changed length')
        with self.assertRaisesRegex(ValueError, 'changed'):
            import_capture(self.project, entry)

    def test_ui_latest_photo_candidates_and_pending_confirmation(self):
        require_tk(self)
        from flakeid.manual.workbench import Workbench
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest('Tk display unavailable')
        root.withdraw()
        try:
            app = Workbench(root)
            app.attach_project(self.project)
            inbox = FolderInbox(self.folder, clock=lambda: self.time)
            self.photo()
            entry = self.stable(inbox, self.context())
            result = import_capture(self.project, entry)
            app.inbox = inbox
            app.handle_result('capture', dict(entry=entry, result=result))
            self.assertGreater(len(app.proposal_rows), 0)
            app.proposals.selection_set('0')
            app.keep_proposal()
            self.assertIsNotNone(app.active_target)
            target_id = app.active_target
            self.project = app.project
            self.photo('detail.png', darker=True)
            entry2 = self.stable(inbox, self.context(target_id, '50x'))
            result2 = import_capture(self.project, entry2)
            app.continue_exploring()
            app.handle_result('capture', dict(entry=entry2, result=result2))
            self.assertIsNone(app.active_target)
            self.assertEqual(len(app.pending_ids), 1)
            app.pending.selection_set(0)
            app.show_pending()
            app.review_photo(True)
            restored = Project.load(app.project.path)
            self.assertEqual(restored.image(result2['image_id'])['flake_association']['target_id'], target_id)
            self.assertEqual(restored.image(result2['image_id'])['flake_association']['status'], 'confirmed')
            app.flake_choice.current(app.run_target_ids.index(target_id))
            app.use_flake()
            self.assertEqual(len(app.flake_photo_ids), 2)
        finally:
            root.destroy()


if __name__ == '__main__':
    unittest.main()
