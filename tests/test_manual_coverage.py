from pathlib import Path
import tempfile
from tkhelper import tk, require_tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.images import read_image,write_image
from flakeid.manual.localmap import manual_place,preview,coverage_overlay
from flakeid.manual.project import Project
from test_manual import TEST_TMP,texture


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder=Path(self.temp.name)
        self.project=Project.create(self.folder/'project.json')
        source=texture()
        self.ids=[]
        for name,image in [('a',source[:500,:600]),('b',source[:500,300:900])]:
            path=self.folder/(name+'.png')
            write_image(path,image)
            record=self.project.add_image(path,Settings())
            record['sample_group']='A'
            self.ids.append(record['id'])
        manual_place(self.project,self.ids[0])
        manual_place(self.project,self.ids[1],self.ids[0],[300,0])
        self.project.save()

    def tearDown(self):
        self.temp.cleanup()

    def test_counts_use_union_and_overlap_without_changing_image_or_placement(self):
        result=preview(self.project,self.ids[0],self.ids[0],max_side=1000)
        stats=result['coverage_stats']
        self.assertEqual(stats['covered_preview_px'],900*500)
        self.assertEqual(stats['overlap_preview_px'],300*500)
        self.assertEqual(stats['max_count'],2)
        original=result['image'].copy()
        coloured=coverage_overlay(result)
        np.testing.assert_array_equal(result['image'],original)
        self.assertFalse(np.array_equal(coloured,original))
        self.assertEqual(result['tiles'][0]['selected'],True)

    def test_coverage_mask_holes_are_not_reported_as_acquired(self):
        record=self.project.image(self.ids[0])
        mask=np.full((500,600),255,np.uint8)
        mask[:,:150]=0
        path=self.folder/'coverage.png'
        cv2.imencode('.png',mask)[1].tofile(str(path))
        record['mask_file']='coverage.png'
        manual_place(self.project,self.ids[0])
        manual_place(self.project,self.ids[1],self.ids[0],[300,0])
        result=preview(self.project,self.ids[0],max_side=1000)
        self.assertEqual(result['coverage_stats']['covered_preview_px'],750*500)
        self.assertEqual(int(result['coverage'][100,50]),0)
        self.assertEqual(int(result['coverage'][100,350]),2)

    def test_coverage_toggle_preserves_navigation_and_exports_current_view(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace
        target=self.project.add_region(self.ids[0],'candidate',[120,120,40,40])
        try:
            root=tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        root.withdraw()
        try:
            app=Workspace(root)
            app.attach_project(self.project)
            app.work=lambda fn,kind:app.handle_result(kind,fn())
            app.tabs.select(app.map_tab)
            result=preview(self.project,self.ids[0],self.ids[0],max_side=1000)
            app.handle_result('map_preview',result)
            app.coverage_enabled.set(True)
            app.show_coverage()
            self.assertIs(app.map_result,result)
            self.assertIs(app.display_image,result['coverage_image'])
            saved=self.folder/'map.png'
            with patch('flakeid.manual.mapworkbench.filedialog.asksaveasfilename',return_value=str(saved)):
                app.export_map()
            np.testing.assert_array_equal(read_image(saved),result['coverage_image'])
            marker=result['markers'][0]
            fx,fy=app.display_factor
            app.click_candidate(SimpleNamespace(x=marker['position_px'][0]/fx,y=marker['position_px'][1]/fy))
            self.assertEqual(app.active_target,target['id'])
        finally:
            root.destroy()


if __name__=='__main__':
    unittest.main()
