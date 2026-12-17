from copy import deepcopy
import csv
import json
from pathlib import Path
import tempfile
from tkhelper import tk, require_tk
import unittest

import numpy as np

from flakeid.manual import catalogue,merges
from flakeid.manual.acquisition import capture_context,import_capture,pin_proposal
from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.localmap import manual_place,preview
from flakeid.manual.project import Project,checksum
from flakeid.manual.resultexport import export
from test_manual import TEST_TMP


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder=Path(self.temp.name)
        self.project=Project.create(self.folder/'project.json')
        self.a=self.image('10x a.png',150)
        self.b=self.image('10x b.png',140)
        self.target=self.project.add_region(self.a['id'],'candidate',[100,100,80,60])
        self.other=self.project.add_region(self.b['id'],'candidate',[50,100,80,60])
        self.detail=self.image('50x d.png',120,'50x')
        self.detail['flake_association']=dict(target_id=self.target['id'],status='pending',spatial_registration=False)
        self.detail['detail_analysis']=dict(found=True,clean_um2=100,verified=False,
            verdict=dict(layers=3,score=.5,tier='review'),regions=dict(terrace=[[50,50,200,50,200,200,50,200]],
            debris=[],steps=[],seed=dict(x=100,y=100),score100=dict(poly=[[60,60,190,60,190,190,60,190]])))
        self.project.save()

    def image(self,name,value,objective='10x'):
        path=self.folder/name
        image=np.full((320,400,3),value,np.uint8)
        image[100:160,100:180]=value-30
        write_image(path,image)
        r=self.project.add_image(path,Settings(objective=objective,pixel_um=.5 if objective=='10x' else .25))
        r['sample_group']='wafer A'
        return r

    def tearDown(self):
        self.temp.cleanup()

    def test_pending_and_rejected_photos_do_not_supply_best_score(self):
        row=catalogue.records(self.project)[0]
        self.assertIsNone(row['clean_um2'])
        self.assertIsNone(row['layers'])
        self.assertEqual(row['pending_count'],1)
        self.detail['flake_association']['status']='confirmed'
        self.detail['detail_review']=dict(status='accepted')
        row=catalogue.records(self.project)[0]
        self.assertEqual(row['clean_um2'],100)
        self.assertEqual(row['quality'],'accepted')
        self.assertFalse(row['layers_verified'])
        self.detail['detail_review']['status']='retake'
        row=catalogue.records(self.project)[0]
        self.assertIsNone(row['clean_um2'])
        self.assertEqual(row['quality'],'retake')
        self.detail['flake_association']['status']='rejected'
        self.assertIsNone(catalogue.records(self.project)[0]['score'])

    def test_target_names_notes_sort_and_unknown_fields(self):
        catalogue.update_target(self.project,self.target['id'],'<flake & 1>','notes </script>','keep')
        rows=catalogue.select(catalogue.records(self.project),'notes',decision='keep')
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['id'],self.target['id'])
        self.assertIsNone(rows[0]['position'])
        with self.assertRaises(ValueError):
            catalogue.update_target(self.project,self.target['id'],'','', 'keep')

    def test_export_preserves_originals_relative_assets_blank_missing_values_and_html_escaping(self):
        catalogue.update_target(self.project,self.target['id'],'<flake & 1>','notes </script>','keep')
        self.detail['flake_association']['status']='confirmed'
        output=self.folder/'export'
        result=export(self.project,output,[self.target['id']])
        self.assertEqual((result['targets'],result['images']),(1,2))
        document=(output/'index.html').read_text(encoding='utf8')
        self.assertIn('&lt;flake &amp; 1&gt;',document)
        self.assertIn('&lt;/script&gt;',document)
        self.assertTrue((output/'vendor'/'openseadragon.min.js').is_file())
        self.assertTrue((output/'vendor'/'OPENSEADRAGON_LICENSE.txt').is_file())
        self.assertIn('OpenSeadragon', (output/'viewer.html').read_text(encoding='utf8'))
        self.assertIn('viewer.html?image=',document)
        payload=json.loads((output/'catalogue.json').read_text(encoding='utf8'))
        for image in payload['images']:
            self.assertEqual(checksum(output/image['file']),image['sha256'])
            self.assertFalse(Path(image['file']).is_absolute())
        with (output/'flakes.csv').open(encoding='utf-8-sig',newline='') as stream:
            rows=list(csv.DictReader(stream))
        from flakeid.pipeline import FlakeSummary
        self.assertEqual(list(rows[0]),list(FlakeSummary.__dataclass_fields__))
        self.assertEqual(rows[0]['stage_x_um'],'')
        self.assertEqual(rows[0]['area_um2'],'')
        self.assertEqual(rows[0]['best_thickness_nm'],'')
        self.assertEqual(json.loads((output/'export-state.json').read_text(encoding='utf8'))['status'],'complete')
        manifest=json.loads((output/'manifest.json').read_text(encoding='utf8'))
        self.assertTrue(all(checksum(output/r['path'])==r['sha256'] for r in manifest['files']))
        with self.assertRaisesRegex(ValueError,'empty'):
            export(self.project,output)
        with self.assertRaisesRegex(ValueError,'project/assets'):
            export(self.project,self.project.path.parent)

    def test_chip_notes_are_exported_like_the_originals_notes_file(self):
        from flakeid.manual import chipnotes
        export(self.project,self.folder/'without',[self.target['id']])
        self.assertFalse(list((self.folder/'without').glob('*_notes.json')))
        chipnotes.save(self.project,'wafer A',dict(batch='HOPG 12',exfoliation='blue tape, 60 C',notes=' cracked corner '))
        self.detail['flake_association']['status']='confirmed'
        output=self.folder/'with_notes'
        export(self.project,output,[self.target['id']])
        written=json.loads((output/'wafer A_notes.json').read_text(encoding='utf8'))
        self.assertEqual((written['batch'],written['exfoliation'],written['notes'],written['chip']),
                         ('HOPG 12','blue tape, 60 C','cracked corner','wafer A'))
        manifest=json.loads((output/'manifest.json').read_text(encoding='utf8'))
        self.assertIn('wafer A_notes.json',[f['path'] for f in manifest['files']])

    def test_exported_viewer_has_the_original_keys_and_valid_scripts(self):
        import re, shutil, subprocess
        self.detail['flake_association']['status']='confirmed'
        output=self.folder/'keys'
        export(self.project,output,[self.target['id']])
        page=(output/'viewer.html').read_text(encoding='utf8')
        self.assertIn('function navigate',page)
        self.assertNotIn('NAVIGATION_PLACEHOLDER',page)
        data=(output/'viewer-data.js').read_text(encoding='utf8')
        self.assertIn('FLAKE_REPORT_FLAKES',data)
        if shutil.which('node'):
            scripts=[m for m in re.findall(r'<script>(.*?)</script>',page,re.S)]+[data]
            for number,text in enumerate(scripts):
                path=self.folder/('check%d.js'%number)
                path.write_text(text,encoding='utf8')
                result=subprocess.run(['node','--check',str(path)],capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)

    def test_run_folder_layout_follows_the_original_and_never_marks_the_designer_unasked(self):
        from flakeid.manual.resultexport import export_run
        self.detail['flake_association']['status']='confirmed'
        run=self.folder/'graphite_run_1'
        result=export_run(self.project,run,'chip A',[self.target['id']])
        chip=run/'chip_A'
        self.assertTrue((chip/'index.html').is_file())
        for name in ('flakes.csv','terraces.csv','manual_flakes.csv','photos.csv','table-mapping.json'):
            self.assertTrue((chip/'data'/name).is_file(),name)
            self.assertFalse((chip/name).exists(),name)
        self.assertIn('data/manual_flakes.csv',(chip/'index.html').read_text(encoding='utf8'))
        for name in ('afm_scans','afm_pgm','flakes_updated'):
            self.assertTrue((run/name).is_dir())
        self.assertFalse((run/'copy_done.json').exists())
        pictures=sorted(p.name for p in (chip/'100x').iterdir())
        self.assertEqual(pictures,['chip_A_F001_50x_001.tif'])
        self.assertEqual((result['chip'],result['pictures_100x'],result['designer_marker']),('chip_A',1,False))
        manifest=json.loads((chip/'manifest.json').read_text(encoding='utf8'))
        self.assertTrue(all(checksum(chip/r['path'])==r['sha256'] for r in manifest['files']))
        with self.assertRaisesRegex(ValueError,'empty'):
            export_run(self.project,run,'chip A')
        with open(chip/'designer_import.csv',newline='',encoding='utf-8-sig') as handle:
            rows=list(csv.DictReader(handle))
        self.assertEqual([(r['flake'],r['picture'],r['objective']) for r in rows],[('chip_A-f0001','100x/chip_A_F001_50x_001.tif','50x')])
        self.assertTrue((chip/rows[0]['picture']).is_file())
        self.assertIn('Import flake',(chip/'designer_import.txt').read_text(encoding='utf-8'))
        with open(chip/'data'/'retake.csv',newline='',encoding='utf-8-sig') as handle:
            retake=list(csv.DictReader(handle))
        self.assertTrue(all(r['retake_reason'] for r in retake))
        self.assertNotIn(('50x','captured'),[(r['objective'],r['retake_reason']) for r in retake])
        self.assertFalse((run/'kept').exists(),'nothing is kept unless the operator marked it')
        from flakeid.manual.catalogue import update_target
        update_target(self.project,self.target['id'],self.target.get('name','F'),'', 'keep')
        kept_run=self.folder/'kept_run_1'
        self.assertEqual(export_run(self.project,kept_run,'chip A',[self.target['id']])['kept_flakes'],1)
        from flakeid.scope import remeasure
        self.assertEqual(remeasure.kept_flakes(kept_run),{('chip_A',1)})
        self.assertEqual(remeasure.parse_flake_list(['chip_A-f0001']),{('chip_A',1)})
        marked=self.folder/'marked_run_1'
        export_run(self.project,marked,'chip A',[self.target['id']],mark_for_designer=True)
        self.assertTrue(json.loads((marked/'copy_done.json').read_text())['updated']==['chip_A'])

    def test_map_overlap_is_suggestion_only_and_merge_keeps_all_sources_and_aliases(self):
        manual_place(self.project,self.a['id'])
        manual_place(self.project,self.b['id'],self.a['id'],[50,0])
        suggestions=merges.suggestions(self.project)
        self.assertEqual(len(suggestions),1)
        self.assertEqual(len(self.project.data['candidates']),2)
        self.detail['flake_association']['target_id']=self.other['id']
        self.project.data['active_capture_target']=self.other['id']
        nodes=deepcopy(self.project.data['local_map']['nodes'])
        before=merges.merge_state(self.project)
        merges.merge(self.project,self.target['id'],self.other['id'])
        self.assertEqual(len(self.project.data['candidates']),1)
        self.assertEqual(self.detail['flake_association']['target_id'],self.target['id'])
        self.assertEqual(self.detail['flake_association']['status'],'pending')
        self.assertFalse(self.detail['flake_association']['spatial_registration'])
        self.assertEqual(self.project.data['local_map']['nodes'],nodes)
        self.assertEqual(len(catalogue.records(self.project)[0]['observations']),2)
        proposal=dict(bbox_x=50,bbox_y=100,bbox_w=80,bbox_h=60)
        self.assertEqual(pin_proposal(self.project,self.b['id'],proposal)['id'],self.target['id'])
        self.assertEqual(capture_context(self.project,'wafer A','50x','10x',self.other['id'])['target_id'],self.target['id'])
        self.project.save()
        reloaded=Project.load(self.project.path)
        merges.undo(reloaded)
        self.assertEqual(merges.merge_state(reloaded),before)
        self.assertTrue(reloaded.data['target_merges'][0]['undone'])

    def test_independent_maps_not_compared_and_undo_never_overwrites_new_edits(self):
        manual_place(self.project,self.a['id'])
        manual_place(self.project,self.b['id'])
        self.assertEqual(merges.suggestions(self.project),[])
        merges.merge(self.project,self.target['id'],self.other['id'])
        catalogue.update_target(self.project,self.target['id'],'new name','later edit','keep')
        with self.assertRaisesRegex(ValueError,'newer edits'):
            merges.undo(self.project)
        self.assertEqual(self.project.data['candidates'][0]['name'],'new name')

    def test_merge_preserves_confirmed_spatial_links_and_observations_in_separate_maps(self):
        manual_place(self.project,self.a['id'])
        manual_place(self.project,self.b['id'])
        link=self.project.add_link(self.b['id'],self.detail['id'],[40,90,100,80],source='search')
        self.project.review_link(link['id'],'confirmed',self.other['id'])
        before=deepcopy(link)
        merges.merge(self.project,self.target['id'],self.other['id'])
        self.assertEqual(link['candidate_id'],self.target['id'])
        self.assertEqual(link['rect_px'],before['rect_px'])
        self.assertEqual(link['status'],'confirmed')
        self.project.review_link(link['id'],'confirmed',self.target['id'])
        result=preview(self.project,self.b['id'])
        self.assertEqual(result['markers'][0]['target_id'],self.target['id'])
        self.assertEqual(result['markers'][0]['reference_image_id'],self.b['id'])

    def test_merge_window_does_not_merge_until_clicked_and_undo_restores_targets(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace,appearance
        from flakeid.manual.mergeui import DuplicateWindow
        manual_place(self.project,self.a['id'])
        manual_place(self.project,self.b['id'],self.a['id'],[50,0])
        try:
            root=tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        try:
            appearance(root)
            app=Workspace(root)
            app.attach_project(self.project)
            root.update()
            popup=DuplicateWindow(app)
            root.update()
            self.assertEqual(len(app.project.data['candidates']),2)
            self.assertEqual(len(popup.rows),1)
            popup.merge()
            self.assertEqual(len(app.project.data['candidates']),1)
            popup.undo()
            self.assertEqual(len(app.project.data['candidates']),2)
            popup.close()
        finally:
            for callback in root.tk.call('after','info'):
                root.after_cancel(callback)
            root.destroy()

    def test_old_capture_context_resolves_alias_after_merge_without_rewriting_discovery_context(self):
        context=capture_context(self.project,'wafer A','50x','10x',self.other['id'])
        context['settings']=dict(objective='50x')
        path=self.folder/'50x new.png'
        write_image(path,np.full((320,400,3),100,np.uint8))
        st=path.stat()
        entry=dict(path=str(path),signature=(st.st_size,st.st_mtime_ns),context=context)
        merges.merge(self.project,self.target['id'],self.other['id'])
        imported=import_capture(self.project,entry)
        record=imported['project'].image(imported['image_id'])
        self.assertEqual(record['capture_intent']['target_id'],self.other['id'])
        self.assertEqual(record['flake_association']['target_id'],self.target['id'])

    def test_objective_checklist_tracks_pending_retake_and_does_not_claim_motor_control(self):
        from flakeid.manual.objectives import set_plan,checklist,next_objective
        set_plan(self.project,['50x','10x','20x'])
        self.assertEqual(self.project.data['objective_plan'],['10x','20x','50x'])
        rows=checklist(self.project,self.target['id'])
        self.assertEqual([r['state'] for r in rows],['captured','missing','pending'])
        self.assertEqual(next_objective(self.project,self.target['id']),'20x')
        self.detail['flake_association']['status']='confirmed'
        self.detail['detail_review']=dict(status='retake')
        self.assertEqual(checklist(self.project,self.target['id'])[-1]['state'],'retake')
        self.detail['detail_review']['status']='accepted'
        self.assertEqual(checklist(self.project,self.target['id'])[-1]['state'],'captured')
        for labels in ([],['100x'],['10x','10x']):
            with self.assertRaises(ValueError):
                set_plan(self.project,labels)

    def test_original_tables_use_original_header_and_remap_stable_target_id(self):
        proposal=dict(source='rhombo',rank=1,flake_id=9,terrace_id=7,score=.8,layers=4,core_um2=100,
                      bbox_x=100,bbox_y=100,bbox_w=80,bbox_h=60)
        self.a['detection_proposals']=[proposal]
        self.a['original_analysis']=dict(flakes=[dict(flake_id=9,best_terrace_id=7,score=.8,terrace_ids='7',n_terraces=1)],
                                        terraces=[dict(terrace_id=7,flake_id=9,layers=4,area_um2=100)])
        output=self.folder/'tables'
        export(self.project,output,[self.target['id']])
        with (output/'terraces.csv').open(encoding='utf-8-sig',newline='') as stream:
            rows=list(csv.DictReader(stream))
        self.assertEqual(rows[0]['flake_id'],'1')
        self.assertEqual(rows[0]['layers'],'4')
        mapping=json.loads((output/'table-mapping.json').read_text(encoding='utf8'))
        self.assertEqual(next(r for r in mapping if r['table']=='flakes')['original_id'],9)
        self.assertTrue((output/'original_tables'/(self.a['id']+'_terraces.csv')).is_file())

    def test_export_includes_relative_map_and_coverage_with_only_selected_target_markers(self):
        manual_place(self.project,self.a['id'])
        manual_place(self.project,self.b['id'],self.a['id'],[50,0])
        folder=self.folder/'mapped-report'
        export(self.project,folder,[self.target['id']])
        data=json.loads((folder/'catalogue.json').read_text(encoding='utf8'))
        self.assertTrue((folder/data['targets'][0]['map_image']).is_file())
        self.assertTrue((folder/data['targets'][0]['coverage_image']).is_file())
        metadata=json.loads((folder/'maps'/(self.a['id']+'.json')).read_text(encoding='utf8'))
        self.assertEqual([m['target_id'] for m in metadata['markers']],[self.target['id']])
        self.assertGreater(metadata['coverage_stats']['overlap_preview_px'],0)

    def test_high_objective_target_position_requires_confirmed_spatial_link(self):
        manual_place(self.project,self.a['id'])
        high_target=self.project.add_region(self.detail['id'],'candidate',[100,100,40,40])
        link=self.project.add_link(self.a['id'],self.detail['id'],[150,100,80,64],source='search')
        self.assertIsNone(catalogue.position(self.project,high_target))
        self.project.review_link(link['id'],'confirmed',high_target['id'])
        position=catalogue.position(self.project,high_target)
        self.assertAlmostEqual(position['x_px'],174)
        self.assertAlmostEqual(position['y_px'],124)
        self.assertEqual(position['spatial_link_id'],link['id'])

    def test_catalogue_window_preserves_target_identity_and_review_navigation(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace,appearance
        from flakeid.manual.catalogueui import CatalogueWindow
        from unittest.mock import patch
        try:
            root=tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        try:
            appearance(root)
            app=Workspace(root)
            app.attach_project(self.project)
            root.update()
            popup=CatalogueWindow(app)
            root.update()
            popup.tree.selection_set(self.target['id'])
            popup.inspect()
            popup.name.set('chosen flake')
            popup.note.set('manual shortlist')
            popup.decision.set('保留')
            popup.save()
            self.assertEqual(self.target['name'],'chosen flake')
            self.assertEqual(self.target['id'],catalogue.select(catalogue.records(app.project),'manual shortlist')[0]['id'])
            app.work=lambda fn,kind:app.handle_result(kind,fn())
            with patch('flakeid.manual.catalogueui.filedialog.askdirectory',return_value=str(self.folder/'ui-export')):
                popup.export()
            popup.window.after_cancel(popup.timer)
            popup.wait_export()
            self.assertIn('已导出',popup.status.get())
            popup.use()
            self.assertEqual(app.active_target,self.target['id'])
            self.assertFalse(app.paused)
        finally:
            for callback in root.tk.call('after','info'):
                root.after_cancel(callback)
            root.destroy()

    def test_catalogue_window_keys_follow_the_original_viewer(self):
        require_tk(self)
        from types import SimpleNamespace
        from flakeid.manual.workspace import Workspace,appearance
        from flakeid.manual.catalogueui import CatalogueWindow
        self.detail['flake_association']['status']='confirmed'
        try:
            root=tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        try:
            appearance(root)
            app=Workspace(root)
            app.attach_project(self.project)
            root.update()
            popup=CatalogueWindow(app)
            root.update()
            popup.tree.selection_set(self.target['id'])
            popup.inspect()
            press=lambda keysym,state=0:popup.key(SimpleNamespace(keysym=keysym,state=state))
            photos=popup.selected()['photos']
            high=next(p['image_id'] for p in photos if p['ownership']=='confirmed')
            low=next(p['image_id'] for p in photos if p['ownership']=='overview')
            self.assertEqual(press('l'),'break')
            self.assertEqual(popup.photo_table.selection(),(high,))
            self.assertEqual(press('L'),'break')
            self.assertEqual(popup.photo_table.selection(),(low,))
            self.assertIsNone(press('l',0x4),'Ctrl+L is not the viewer key')
            self.assertEqual(press('2'),'break')
            self.assertEqual(popup.photo_table.selection(),(photos[1]['image_id'],))
            rows=popup.rows
            here=next(i for i,r in enumerate(rows) if r['id']==self.target['id'])
            if here+1<len(rows):
                self.assertEqual(press('Right'),'break')
                self.assertEqual(popup.tree.selection(),(rows[here+1]['id'],))
                self.assertEqual(popup.photo_table.selection(),(rows[here+1]['photos'][catalogue.preferred_photo(rows[here+1]['photos'])]['image_id'],))
                self.assertEqual(press('Left'),'break')
                self.assertEqual(popup.tree.selection(),(self.target['id'],))
            else:
                self.assertIsNone(press('Right'),'last flake: nothing after it')
        finally:
            for callback in root.tk.call('after','info'):
                root.after_cancel(callback)
            root.destroy()

    def test_catalogue_window_opened_during_a_background_job_fills_in_afterwards(self):
        require_tk(self)
        from flakeid.manual.workspace import Workspace,appearance
        from flakeid.manual.catalogueui import CatalogueWindow
        try:
            root=tk.Tk()
        except tk.TclError:
            self.skipTest('Tk unavailable')
        try:
            appearance(root)
            app=Workspace(root)
            app.attach_project(self.project)
            root.update()
            app.busy=True
            popup=CatalogueWindow(app)
            self.assertEqual(popup.tree.get_children(),())
            app.busy=False
            for _ in range(20):
                root.update()
                if popup.tree.get_children():
                    break
                popup.window.after(50)
                root.after(50)
                root.update()
            popup.window.update()
            import time
            deadline=time.time()+3
            while not popup.tree.get_children() and time.time()<deadline:
                root.update()
                time.sleep(0.05)
            self.assertTrue(popup.tree.get_children(),'the list is filled once the job is over')
        finally:
            for callback in root.tk.call('after','info'):
                root.after_cancel(callback)
            root.destroy()


if __name__=='__main__':
    unittest.main()
