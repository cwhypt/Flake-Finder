from pathlib import Path
import tempfile
from tkhelper import tk, require_tk
import unittest
from unittest.mock import patch
import numpy as np

from flakeid.manual.demo import create
from flakeid.manual.project import Project
from flakeid.manual.resultexport import export
from flakeid.manual import screening,colourcal
from test_manual import TEST_TMP


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder=Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_synthetic_replay_uses_actual_import_map_analysis_and_pending_review(self):
        project=create(self.folder/'demo')
        loaded=Project.load(project.path)
        self.assertTrue(loaded.data['simulation'])
        self.assertEqual(len(loaded.data['images']),4)
        self.assertEqual(len(loaded.data['candidates']),1)
        nodes=loaded.data['local_map']['nodes']
        self.assertEqual(len(nodes),3)
        self.assertEqual(len({node['component_id'] for node in nodes.values()}),1)
        high=loaded.image(loaded.data['demo_detail_image_id'])
        self.assertEqual(high['settings']['objective'],'50x')
        self.assertEqual(high['flake_association']['status'],'pending')
        self.assertFalse(high['flake_association']['spatial_registration'])
        self.assertIn('detail_analysis',high)
        self.assertIsNone(high['detail_analysis']['verdict']['layers'])
        self.assertEqual(high['detail_analysis']['calibration_status'],'synthetic_arbitrary_units')
        self.assertEqual(loaded.data['links'],[])
        with patch('flakeid.manual.screening.load_profile',side_effect=AssertionError('real profile was used')):
            self.assertEqual(screening.active_profile(loaded,high),{})
        with self.assertRaisesRegex(ValueError,'independent physical'):
            colourcal.add_sample(loaded,high['id'],[100,100,20,20],3,'fit',True,'fake independent measurement')
        output=self.folder/'report'
        export(loaded,output)
        self.assertIn('合成演示结果',(output/'index.html').read_text(encoding='utf8'))
        self.assertIn('SYNTHETIC DEMO',(output/'viewer-data.js').read_text(encoding='utf8'))

    def test_nonempty_directory_is_not_overwritten(self):
        folder=self.folder/'existing'
        folder.mkdir()
        path=folder/'keep.txt'
        path.write_text('keep',encoding='utf8')
        with self.assertRaisesRegex(ValueError,'empty'):
            create(folder)
        self.assertEqual(path.read_text(encoding='utf8'),'keep')

    def test_open_demo_in_workstation_keeps_camera_watch_and_real_import_disabled(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace
        project=create(self.folder/'demo')
        try:
            root=tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        root.withdraw()
        try:
            app=Workspace(root)
            app.handle_result('demo_create',project)
            app.update_run_state()
            self.assertIn('合成演示',app.project_caption.get())
            self.assertEqual(app.current_id,project.data['demo_start_image_id'])
            self.assertEqual(len(app.pending_ids),1)
            self.assertEqual(app.active_target,project.data['demo_target_id'])
            self.assertFalse(app.setup_open.get())
            self.assertFalse(app.sample_rhombo.get())
            with patch('tkinter.messagebox.showinfo') as notice, \
                 patch('flakeid.manual.workbench.filedialog.askdirectory',side_effect=AssertionError('camera folder requested')):
                app.begin_capture()
                app.start_run()
                app.import_photos()
                self.assertEqual(notice.call_count,3)
            self.assertFalse(app.running)
        finally:
            root.destroy()

    def test_project_dialog_and_switch_preserve_pending_camera_queue(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace
        from flakeid.manual.images import write_image
        project=Project.create(self.folder/'real.json')
        camera=self.folder/'camera'
        camera.mkdir()
        try:
            root=tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        root.withdraw()
        try:
            app=Workspace(root)
            app.attach_project(project)
            app.group.set('A')
            app.folder.set(str(camera))
            app.start_run()
            path=camera/'10x new.png'
            write_image(path,np.full((200,240,3),150,np.uint8))
            app.inbox.poll(app.context())
            self.assertEqual(len(app.inbox.entries),1)
            def cancel_dialog(**kwargs):
                self.assertTrue(app.paused)
                return ''
            with patch('flakeid.manual.desktop.filedialog.askopenfilename',side_effect=cancel_dialog):
                app.open_project()
            self.assertTrue(app.running)
            self.assertFalse(app.paused)
            loaded=Project.load(project.path)
            self.assertEqual(len(loaded.data['capture_run']['queue']),1)
            other=Project.create(self.folder/'other.json')
            app.attach_project(other)
            self.assertFalse(app.running)
            self.assertIsNone(app.inbox)
            self.assertEqual(len(Project.load(project.path).data['capture_run']['queue']),1)
        finally:
            root.destroy()


if __name__=='__main__':
    unittest.main()
