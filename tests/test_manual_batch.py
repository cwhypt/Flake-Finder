from copy import deepcopy
from pathlib import Path
import tempfile
import threading
from tkhelper import tk, require_tk
import unittest

import numpy as np

from flakeid.manual import batch
from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.project import Project,checksum
from test_manual import TEST_TMP


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder=Path(self.temp.name)
        self.project=Project.create(self.folder/'project.json')
        self.ids=[]
        for i in range(3):
            image=np.full((240,320,3),150-i*10,np.uint8)
            image[60:120,70:160]=110-i*10
            path=self.folder/('10x %d.png'%i)
            write_image(path,image)
            r=self.project.add_image(path,Settings())
            r['sample_group']='A' if i<2 else 'B'
            self.ids.append(r['id'])
        self.target=self.project.add_region(self.ids[0],'candidate',[70,60,90,60])
        self.project.save()

    def tearDown(self):
        self.temp.cleanup()

    def test_cancel_checkpoints_and_resume_only_unprocessed_photos(self):
        cancel=threading.Event()
        progress=[]
        def receive(row):
            progress.append(row)
            cancel.set()
        result=batch.analyze(self.project,self.ids,cancel,receive)
        self.assertEqual(result['run']['status'],'cancelled')
        self.assertEqual(result['run']['completed_count'],1)
        loaded=Project.load(self.project.path)
        self.assertEqual(batch.pending(loaded),self.ids[1:])
        second=batch.analyze(loaded,batch.resume_selection(loaded))
        self.assertEqual(second['run']['completed_count'],2)
        self.assertEqual(batch.pending(loaded),[])
        self.assertEqual(loaded.data['candidates'][0]['id'],self.target['id'])
        self.assertEqual(len(loaded.data['candidates']),1)
        self.assertTrue(all(checksum(loaded.asset(r['file']))==r['sha256'] for r in loaded.data['images']))

    def test_failed_photo_does_not_abort_next_and_stale_analysis_is_cleared(self):
        path=self.folder/'black.png'
        write_image(path,np.zeros((240,320,3),np.uint8))
        bad=self.project.add_image(path,Settings())
        bad['sample_group']='A'
        bad['detail_analysis']=dict(found=True,clean_um2=999)
        bad['detail_review']=dict(status='accepted')
        result=batch.analyze(self.project,[bad['id'],self.ids[0]])
        self.assertEqual(result['run']['failed_count'],1)
        self.assertEqual(result['run']['completed_count'],1)
        self.assertNotIn('detail_analysis',bad)
        self.assertNotIn('detail_review',bad)
        self.assertIn('Too few usable',bad['batch_analysis_error'])
        loaded=Project.load(self.project.path)
        self.assertEqual(batch.selection(loaded,failed_only=True),[bad['id']])

    def test_interruption_after_photo_checkpoint_is_recoverable(self):
        def fail_after_save(row):
            raise RuntimeError('simulated process interruption')
        with self.assertRaisesRegex(RuntimeError,'interruption'):
            batch.analyze(self.project,self.ids,progress=fail_after_save)
        loaded=Project.load(self.project.path)
        self.assertEqual(loaded.data['analysis_runs'][-1]['status'],'running')
        self.assertEqual(batch.pending(loaded),self.ids[1:])
        self.assertIn('detection_proposals',loaded.image(self.ids[0]))

    def test_resume_rejects_changed_calibration_or_parameters_but_allows_notes(self):
        cancel=threading.Event()
        batch.analyze(self.project,self.ids,cancel,lambda row:cancel.set())
        self.target['notes']='later note'
        self.assertEqual(batch.resume_selection(self.project),self.ids[1:])
        self.project.image(self.ids[1])['settings']['min_contrast']=.1
        with self.assertRaisesRegex(ValueError,'parameters/calibration changed'):
            batch.resume_selection(self.project)

    def test_scope_selection_and_pre_cancel_have_no_analysis_side_effects(self):
        self.assertEqual(batch.selection(self.project,'A','10x'),self.ids[:2])
        self.assertEqual(batch.selection(self.project,'A','50x'),[])
        cancel=threading.Event();cancel.set()
        result=batch.analyze(self.project,self.ids,cancel)
        self.assertEqual(result['run']['status'],'cancelled')
        self.assertEqual(batch.pending(self.project),self.ids)
        self.assertTrue(all('analysis_summary' not in r for r in self.project.data['images']))

    def test_ui_progress_events_do_not_clear_worker_busy_state_and_final_project_is_attached(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace,appearance
        from flakeid.manual.batchui import BatchWindow
        try:
            root=tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        try:
            appearance(root)
            app=Workspace(root)
            app.attach_project(self.project)
            app.select_id(self.ids[0])
            root.update()
            popup=BatchWindow(app)
            app.busy=True
            row=dict(image_id=self.ids[0],name='photo',status='complete',mode='contrast',candidate_count=1,index=1,total=3)
            app.events.put(('batch_progress',(popup,row)))
            app.poll()
            self.assertTrue(app.busy)
            self.assertIn(self.ids[0],popup.rows)
            app.busy=False
            app.work=lambda fn,kind:app.handle_result(kind,fn())
            popup.start()
            popup.window.after_cancel(popup.timer)
            popup.wait()
            self.assertEqual(popup.done['status'],'complete')
            self.assertEqual(popup.done['completed_count'],2)
            self.assertEqual(app.current_id,self.ids[0])
            self.assertIn('analysis_summary',app.project.image(self.ids[0]))
            self.assertTrue(app.paused)
            popup.close()
            self.assertFalse(app.paused)
        finally:
            for callback in root.tk.call('after','info'):
                root.after_cancel(callback)
            root.destroy()

    def test_gui_fatal_job_reattaches_checkpoint_before_later_saves(self):
        require_tk(self)
        from unittest.mock import patch
        from flakeid.manual.workspace import Workspace
        from flakeid.manual.batchui import BatchWindow
        try:
            root=tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        try:
            app=Workspace(root)
            app.attach_project(self.project)
            popup=BatchWindow(app)
            app.work=lambda fn,kind:app.handle_result(kind,fn())
            original=batch.analyze
            def interrupted(project,ids,*args,**kwargs):
                def stop(row):
                    raise RuntimeError('simulated fatal worker exit')
                return original(project,ids,progress=stop)
            with patch('flakeid.manual.batch.analyze',side_effect=interrupted):
                popup.start()
            self.assertIn('检查点',popup.status.get())
            self.assertEqual(len(app.project.data['analysis_runs'][-1]['rows']),1)
            self.assertIn('analysis_summary',app.project.image(self.ids[0]))
            app.save_project()
            loaded=Project.load(self.project.path)
            self.assertEqual(len(loaded.data['analysis_runs'][-1]['rows']),1)
            self.assertEqual(batch.pending(loaded),[self.ids[1]])
            popup.close()
        finally:
            for callback in root.tk.call('after','info'):
                root.after_cancel(callback)
            root.destroy()


if __name__=='__main__':
    unittest.main()
