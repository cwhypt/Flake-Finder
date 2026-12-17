"""Disposable SIFT arrays cached by algorithm, source content and mask/exclusions."""
import hashlib
import json
import os
from pathlib import Path
import uuid
from zipfile import BadZipFile

import cv2
import numpy as np


class FeatureCache:
    def __init__(self, enabled=True):
        self.enabled=enabled
        self.stats=dict(hits=0,misses=0,errors=0,writes=0)

    def path(self,project,key):
        directory=project.path.parent/'.flakeid-cache'/'manual-sift-v2'
        version=dict(opencv=cv2.__version__,key=key)
        digest=hashlib.sha256(json.dumps(version,sort_keys=True).encode('utf8')).hexdigest()
        return directory/(digest+'.npz')

    def read(self,project,key,width,height):
        if not self.enabled:
            return None
        path=self.path(project,key)
        try:
            if not path.is_file():
                self.stats['misses']+=1
                return None
            with np.load(str(path),allow_pickle=False) as arrays:
                points=arrays['points']
                descriptors=arrays['descriptors']
                if points.dtype not in (np.dtype('float32'),np.dtype('float64')) or descriptors.dtype!=np.float32 or points.ndim!=2 or points.shape[1]!=2 or descriptors.shape!=(len(points),128):
                    raise ValueError('Invalid feature shapes/dtypes')
                if len(points)>12000 or not np.isfinite(points).all() or not np.isfinite(descriptors).all():
                    raise ValueError('Invalid cached feature values')
                if len(points) and (points.min()<0 or np.any(points[:,0]>=width) or np.any(points[:,1]>=height)):
                    raise ValueError('Cached features outside image bounds')
                self.stats['hits']+=1
                return points,descriptors if len(points) else None
        except (OSError,ValueError,KeyError,EOFError,BadZipFile):
            self.stats['errors']+=1
            return None

    def write(self,project,key,features):
        if not self.enabled:
            return
        path=self.path(project,key)
        temporary=path.with_name(path.stem+'.'+uuid.uuid4().hex+'.tmp')
        try:
            path.parent.mkdir(parents=True,exist_ok=True)
            points,descriptors=features
            with temporary.open('wb') as stream:
                np.savez_compressed(stream,points=np.asarray(points),
                                    descriptors=np.asarray(descriptors,np.float32) if descriptors is not None else np.empty((0,128),np.float32))
            os.replace(str(temporary),str(path))
            self.stats['writes']+=1
        except (OSError,ValueError):
            self.stats['errors']+=1
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
