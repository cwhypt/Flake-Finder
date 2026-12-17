"""Portable projects: copied assets, stable manual targets and explicit reviewed links."""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import hashlib
import json
import re
import math
import os
import shutil
import time
import uuid

import cv2
import numpy as np

from .config import Settings
from .images import read_image
from .regions import rectangles_mask


def new_id():
    return uuid.uuid4().hex


def checksum(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


class Project:
    def __init__(self, path, data):
        self.path = Path(path).resolve()
        self.data = data

    @classmethod
    def create(cls, path):
        path = Path(path)
        if path.exists():
            raise ValueError("Project already exists; open it or choose a new filename")
        project = cls(path, dict(schema_version=1, images=[], candidates=[], links=[]))
        project.path.parent.mkdir(parents=True, exist_ok=True)
        project.save()
        return project

    @classmethod
    def load(cls, path):
        project = cls(path, json.loads(Path(path).read_text(encoding='utf-8')))
        project.validate(verify_assets=True)
        return project

    def asset(self, filename):
        path = (self.path.parent / filename).resolve()
        try:
            path.relative_to(self.path.parent)
        except ValueError:
            raise ValueError("Project assets must stay inside the project directory") from None
        return path

    def image(self, image_id):
        for record in self.data['images']:
            if record['id'] == image_id:
                return record
        raise ValueError("Unknown project image: " + str(image_id))

    def validate(self, verify_assets=False):
        d = self.data
        if not isinstance(d, dict) or d.get('schema_version') != 1:
            raise ValueError("Unsupported project format")
        if any(not isinstance(d.get(key), list) for key in ('images', 'candidates', 'links')):
            raise ValueError("Project images, candidates and links must be lists")
        ids = set()
        for record in d['images']:
            if not isinstance(record, dict) or not isinstance(record.get('id'), str) or record['id'] in ids:
                raise ValueError("Invalid or duplicate image ID")
            ids.add(record['id'])
            if not isinstance(record.get('file'), str) or not record['file']:
                raise ValueError('Project image has no asset filename')
            Settings(**record['settings']).validate()
            if not isinstance(record.get('sample_group', record.get('source_group', '')), str):
                raise ValueError('Sample / chip group must be text')
            if type(record.get('width')) is not int or type(record.get('height')) is not int or min(record['width'], record['height']) < 1:
                raise ValueError("Invalid project image dimensions")
            for key in ('file', 'mask_file'):
                if record.get(key) and not self.asset(record[key]).is_file():
                    raise ValueError("Project asset is missing: " + record[key])
            if verify_assets and checksum(self.asset(record['file'])) != record.get('sha256'):
                raise ValueError('Project image checksum changed: ' + record.get('name', record['file']))
            if verify_assets and record.get('mask_file'):
                mask_hash=checksum(self.asset(record['mask_file']))
                if record.get('mask_sha256') and record['mask_sha256']!=mask_hash:
                    raise ValueError('Project coverage mask checksum changed: '+record['name'])
                if not record.get('mask_sha256'):
                    from .localmap import fingerprint
                    node=d.get('local_map',{}).get('nodes',{}).get(record['id'])
                    legacy=fingerprint(record)
                    record['mask_sha256']=mask_hash
                    if node and node.get('fingerprint')==legacy:
                        node['fingerprint']=fingerprint(record)
                record['mask_sha256']=mask_hash
            for key in ('substrate_rois', 'exclude_rois', 'measurement_rois'):
                rectangles_mask((record['height'], record['width']), record.get(key, []))
        candidates = set()
        if d.get('layer_reference'):
            from .layers import LayerModel
            LayerModel(d['layer_reference'])
        for candidate in d['candidates']:
            if candidate['id'] in candidates or candidate['image_id'] not in ids:
                raise ValueError("Invalid candidate identity or image")
            candidates.add(candidate['id'])
            image = self.image(candidate['image_id'])
            rectangles_mask((image['height'], image['width']), [candidate['roi']])
        link_ids = set()
        for link in d['links']:
            if link['id'] in link_ids:
                raise ValueError("Duplicate link ID")
            link_ids.add(link['id'])
            self._validate_link(link)
            if link.get('candidate_id') and link['candidate_id'] not in candidates:
                raise ValueError("Unknown candidate in link")
        if 'local_map' in d:
            from .localmap import reconcile, validate as validate_map
            reconcile(self)
            validate_map(self)
        return self

    def save(self):
        self.validate()
        payload = json.dumps(self.data, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        temp = self.path.with_name(self.path.name + '.' + new_id() + '.tmp')
        try:
            temp.write_text(payload, encoding='utf-8')
            for attempt in range(4):
                try:
                    os.replace(str(temp), str(self.path))
                    break
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        finally:
            if temp.exists():
                temp.unlink()

    def add_image(self, path, settings, mask_path=None):
        settings.validate()
        path = Path(path)
        image = read_image(path)
        sha = checksum(path)
        for existing in self.data['images']:
            if existing['sha256'] == sha:
                if existing['settings']['objective'] != settings.objective:
                    raise ValueError("Same photo already has a different objective; edit its settings explicitly")
                return existing
        if mask_path is None:
            companion = path.with_name(path.stem + '_mask.png')
            if companion.exists():
                mask_path = companion
        if mask_path:
            mask = cv2.imdecode(np.fromfile(str(mask_path), np.uint8), cv2.IMREAD_GRAYSCALE)
            if mask is None or mask.shape != image.shape[:2]:
                raise ValueError("Invalid coverage mask")
        image_id = new_id()
        assets = self.path.parent / (self.path.stem + '_assets')
        assets.mkdir(parents=True, exist_ok=True)
        copied = assets / (image_id + path.suffix.lower())
        shutil.copyfile(str(path), str(copied))
        copied_mask = None
        if mask_path:
            copied_mask = assets / (image_id + '_mask.png')
            shutil.copyfile(str(mask_path), str(copied_mask))
        record = dict(id=image_id, file=copied.relative_to(self.path.parent).as_posix(),
                      mask_file=copied_mask.relative_to(self.path.parent).as_posix() if copied_mask else None,
                      name=path.name, sha256=sha, width=image.shape[1], height=image.shape[0], settings=asdict(settings),
                      substrate_rois=[], exclude_rois=[], measurement_rois=[])
        if copied_mask:
            record['mask_sha256']=checksum(copied_mask)
        self.data['images'].append(record)
        return record

    def add_region(self, image_id, kind, rectangle):
        record = self.image(image_id)
        rectangles_mask((record['height'], record['width']), [rectangle])
        if kind in ('substrate', 'exclude', 'measurement'):
            record.setdefault(kind + '_rois', []).append(list(rectangle))
            return rectangle
        if kind == 'candidate':
            used=[int(match.group(1)) for c in self.data['candidates']
                  for match in [re.fullmatch(r'Flake (\d+)',c['name'])] if match]
            number=max(used+[0])+1
            candidate = dict(id=new_id(), image_id=image_id, roi=list(rectangle),
                             name='Flake %d' % number, status='manual_target')
            self.data['candidates'].append(candidate)
            return candidate
        raise ValueError("Unknown region kind")

    def _validate_link(self, link):
        low, high = self.image(link['low_id']), self.image(link['high_id'])
        if low['id'] == high['id']:
            raise ValueError("A link needs two different images")
        group = high.get('sample_group', high.get('source_group', ''))
        if link.get('status') != 'rejected' and group and low.get('sample_group', low.get('source_group', '')) != group:
            raise ValueError('Linked images must have the same sample / chip group')
        rect = link.get('rect_px')
        if not isinstance(rect, list) or len(rect) != 4 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in rect):
            raise ValueError("Link rectangle must contain finite X Y W H")
        x, y, w, h = rect
        if min(x, y) < 0 or min(w, h) < 1 or x + w > low['width'] + 1 or y + h > low['height'] + 1:
            raise ValueError("Linked field must be inside the low-magnification image")
        if link.get('status') not in ('suggested', 'confirmed', 'rejected', 'manual'):
            raise ValueError("Invalid link review state")
        if link.get('ncc') is not None and (not isinstance(link['ncc'], (float, int)) or not math.isfinite(link['ncc'])):
            raise ValueError("Invalid matching score")
        return low, high

    def add_link(self, low_id, high_id, rect, ncc=None, source='manual'):
        link = dict(id=new_id(), low_id=low_id, high_id=high_id, rect_px=list(rect), ncc=ncc,
                    status='manual' if source == 'manual' else 'suggested', source=source, candidate_id=None)
        self._validate_link(link)
        if source == 'manual':
            for old in self.data['links']:
                if old['high_id'] == high_id and old['status'] in ('confirmed', 'manual'):
                    old.update(status='rejected', review_reason='replaced_by_user')
        self.data['links'].append(link)
        return link

    def review_link(self, link_id, status, candidate_id=None):
        if status not in ('confirmed', 'rejected'):
            raise ValueError("Choose confirmed or rejected")
        link = next((v for v in self.data['links'] if v['id'] == link_id), None)
        if link is None:
            raise ValueError("Unknown link")
        self._validate_link(dict(link, status=status))
        if candidate_id:
            candidate = next((v for v in self.data['candidates'] if v['id'] == candidate_id), None)
            from .catalogue import observations
            views=observations(candidate) if candidate else []
            observation=next((o for o in views if o['image_id']==link['low_id']),None)
            if observation is None:
                observation=next((o for o in views if o['image_id']==link['high_id']),None)
            if candidate is None or observation is None:
                raise ValueError("The candidate must belong to one of the linked images")
            if observation['image_id'] == link['low_id']:
                x, y, w, h = observation['roi']
                lx, ly, lw, lh = link['rect_px']
                if min(x + w, lx + lw) <= max(x, lx) or min(y + h, ly + lh) <= max(y, ly):
                    raise ValueError("The candidate does not intersect the linked field")
        if status == 'confirmed':
            for previous in self.data['links']:
                if previous['high_id'] == link['high_id'] and previous['id'] != link_id and previous['status'] in ('confirmed', 'manual'):
                    previous.update(status='rejected', review_reason='replaced_by_user')
        link.update(status=status, candidate_id=candidate_id)
        return link

    def analysis_regions(self, image_id):
        r = self.image(image_id)
        return deepcopy(dict(substrate_rois=r['substrate_rois'], exclude_rois=r['exclude_rois']))
