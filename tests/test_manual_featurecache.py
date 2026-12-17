from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from flakeid.manual.config import Settings
from flakeid.manual.images import write_image
from flakeid.manual.localmap import Locator
from flakeid.manual.project import Project
from test_manual import TEST_TMP,texture


class FeatureCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=TEST_TMP)
        self.folder=Path(self.temp.name)
        self.project=Project.create(self.folder/'project.json')
        self.image=texture()[:500,:600]
        path=self.folder/'10x.png'
        write_image(path,self.image)
        self.record=self.project.add_image(path,Settings())

    def tearDown(self):
        self.temp.cleanup()

    def test_reopened_locator_reuses_exact_descriptors_and_can_disable_disk(self):
        first=Locator()
        points,descriptors=first.descriptor(self.project,self.record)
        self.assertEqual(first.computed_features,1)
        self.assertEqual(first.disk_cache.stats['writes'],1)
        second=Locator()
        with patch('flakeid.manual.localmap.features',side_effect=AssertionError('recomputed')):
            other=second.descriptor(self.project,self.record)
            second.descriptor(self.project,self.record)
        np.testing.assert_array_equal(points,other[0])
        np.testing.assert_array_equal(descriptors,other[1])
        self.assertEqual(second.disk_cache.stats['hits'],1)
        self.assertEqual(second.memory_hits,1)
        third=Locator(disk_cache=False)
        third.descriptor(self.project,self.record)
        self.assertEqual(third.computed_features,1)
        self.assertEqual(third.disk_cache.stats['hits'],0)

    def test_exclusions_and_match_resolution_have_distinct_cache_keys(self):
        locator=Locator(cache_limit=1)
        locator.descriptor(self.project,self.record)
        self.record['exclude_rois']=[[20,20,100,100]]
        locator.descriptor(self.project,self.record)
        self.assertEqual(locator.computed_features,2)
        self.record['settings']['match_max_size']=800
        locator.descriptor(self.project,self.record)
        self.assertEqual(locator.computed_features,3)
        self.assertEqual(len(locator.cache),1)
        self.record['settings']['match_max_size']=1600
        locator.descriptor(self.project,self.record)
        self.assertEqual(locator.computed_features,3)
        self.assertEqual(locator.disk_cache.stats['hits'],1)

    def test_downsampled_original_pixel_coordinates_keep_full_precision(self):
        self.record['settings']['match_max_size']=128
        a=Locator().descriptor(self.project,self.record)
        b=Locator().descriptor(self.project,self.record)
        self.assertEqual(a[0].dtype,b[0].dtype)
        np.testing.assert_array_equal(a[0],b[0])
        np.testing.assert_array_equal(a[1],b[1])

    def test_corrupted_cache_and_unwritable_cache_never_lose_source_or_block_analysis(self):
        locator=Locator()
        locator.descriptor(self.project,self.record)
        path=next((self.folder/'.flakeid-cache').rglob('*.npz'))
        path.write_bytes(b'broken cache')
        other=Locator()
        other.descriptor(self.project,self.record)
        self.assertEqual(other.computed_features,1)
        self.assertEqual(other.disk_cache.stats['errors'],1)
        path.unlink()
        failing=Locator()
        with patch('flakeid.manual.featurecache.os.replace',side_effect=PermissionError('test lock')):
            failing.descriptor(self.project,self.record)
        self.assertEqual(failing.computed_features,1)
        self.assertEqual(failing.disk_cache.stats['errors'],1)
        self.assertTrue(self.project.asset(self.record['file']).is_file())
        self.assertEqual(list((self.folder/'.flakeid-cache').rglob('*.tmp')),[])
        blocked=Locator()
        with patch.object(Path,'is_file',side_effect=PermissionError('cache inaccessible')):
            blocked.descriptor(self.project,self.record)
        self.assertEqual(blocked.computed_features,1)
        self.assertGreaterEqual(blocked.disk_cache.stats['errors'],1)

    def test_mask_integrity_checked_on_load_and_changed_mask_never_reuses_descriptor_cache(self):
        mask_path=self.folder/'coverage.png'
        mask=np.full(self.image.shape[:2],255,np.uint8)
        # write_image is colour-only by convention; encode a real grayscale coverage file.
        import cv2
        cv2.imencode('.png',mask)[1].tofile(str(mask_path))
        path=self.folder/'masked.png'
        write_image(path,self.image//2)
        record=self.project.add_image(path,Settings(),mask_path)
        self.project.save()
        locator=Locator()
        locator.descriptor(self.project,record)
        mask[:250,:300]=0
        cv2.imencode('.png',mask)[1].tofile(str(self.project.asset(record['mask_file'])))
        second=Locator()
        points,_=second.descriptor(self.project,record)
        self.assertEqual(second.computed_features,1)
        self.assertFalse(np.any((points[:,0]<299)&(points[:,1]<249)))
        with self.assertRaisesRegex(ValueError,'mask checksum changed'):
            Project.load(self.project.path)

    def test_older_project_mask_checksum_upgrade_preserves_established_map(self):
        from flakeid.manual.localmap import manual_place,state
        import cv2
        mask_path=self.folder/'legacy-coverage.png'
        cv2.imencode('.png',np.full(self.image.shape[:2],255,np.uint8))[1].tofile(str(mask_path))
        path=self.folder/'legacy.png'
        write_image(path,self.image//3)
        record=self.project.add_image(path,Settings(),mask_path)
        record.pop('mask_sha256')
        manual_place(self.project,record['id'])
        self.project.save()
        loaded=Project.load(self.project.path)
        self.assertIn('mask_sha256',loaded.image(record['id']))
        self.assertIn(record['id'],state(loaded)['nodes'])
        self.assertEqual(state(loaded)['nodes'][record['id']]['xy_px'],[0.,0.])


if __name__=='__main__':
    unittest.main()
