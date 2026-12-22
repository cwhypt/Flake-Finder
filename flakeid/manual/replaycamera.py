"""Offline acquisition source. No physical camera or real acquisition project is opened.

python -m flakeid.manual.replaycamera NEW_EMPTY_DIRECTORY [--manifest recording.json]
Use --no-gui to prepare an isolated project without opening Tk.
"""
from bisect import bisect_right
from copy import deepcopy
from pathlib import Path
import argparse
import json
import math
import shutil
import time

import cv2
import numpy as np

from .camera import LiveCamera
from .images import read_image, write_image
from .project import Project, checksum


WARNING = '离线采集验收：照片来自回放，不是本次显微镜实拍；合成场景不能验证比例尺、层数或真实识别率。'


def load_manifest(path, probe=True):
    try:
        return _load_manifest(path, probe)
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError('回放清单字段缺失或类型错误：' + str(exc)) from None


def _load_manifest(path, probe):
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if (not isinstance(data, dict) or data.get('schema_version') != 1 or
            type(data.get('synthetic')) is not bool or not isinstance(data.get('clips'), list) or not data['clips']):
        raise ValueError('回放清单需要 schema_version=1、synthetic 和非空 clips')
    names = set()
    for clip in data['clips']:
        if not isinstance(clip, dict):
            raise ValueError('片段必须是 JSON 对象')
        if (not isinstance(clip.get('name'), str) or not clip['name'] or clip['name'] in names or
                clip.get('objective') not in ('5x', '10x', '20x', '50x')):
            raise ValueError('每段回放需要唯一名称及实际倍率（最高 50x）')
        names.add(clip['name'])
        if ('video' in clip) == ('frames' in clip):
            raise ValueError('每段回放必须选择 video 或 frames 之一')
        if 'frames' in clip and (not isinstance(clip['frames'], list) or
                                 any(not isinstance(f, dict) for f in clip['frames'])):
            raise ValueError('frames 必须为帧对象列表')
        files = [clip['video']] if 'video' in clip else [f['file'] for f in clip['frames']]
        if not files:
            raise ValueError('回放不能没有帧')
        for name in files:
            if not isinstance(name, str) or not name:
                raise ValueError('回放文件名必须为非空文本')
            source = (path.parent / name).resolve()
            try:
                source.relative_to(path.parent)
            except ValueError:
                raise ValueError('回放文件必须位于清单目录中')
            if not source.is_file():
                raise ValueError('回放文件不存在：' + str(source))
        if 'video' in clip:
            if probe:
                video = cv2.VideoCapture(str(path.parent / clip['video']))
                try:
                    ok, frame = video.read()
                    fps = float(video.get(cv2.CAP_PROP_FPS))
                    count = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
                    if not ok or not math.isfinite(fps) or not 1 <= fps <= 120 or count <= 0:
                        raise ValueError('无法读取录像或其帧率/帧数；请转换为帧清单')
                    clip.update(fps=fps, duration=count / fps)
                finally:
                    video.release()
            elif (not 1 <= float(clip.get('fps', 0)) <= 120 or
                  not math.isfinite(clip.get('duration', 0)) or clip.get('duration', 0) <= 0):
                raise ValueError('录像缺少已准备的帧率或时长')
        else:
            fps = float(clip.get('fps', 10))
            duration = float(clip['duration'])
            times = [float(f['at']) for f in clip['frames']]
            if (not 1 <= fps <= 120 or not math.isfinite(duration) or not times or times[0] != 0 or
                    any(not math.isfinite(t) for t in times) or
                    any(b <= a for a, b in zip(times, times[1:])) or duration <= times[-1]):
                raise ValueError('帧时间必须从 0 严格递增，duration 大于最后一帧时间')
            if not data['synthetic'] and max(b-a for a, b in zip(times, times[1:] + [duration])) > .25:
                raise ValueError('真实录制帧间隔超过 0.25 秒；稀疏 debug 图请用 debugreplay，不能用于稳定抓拍验收')
            clip.update(fps=fps, duration=duration)
            for entry, at in zip(clip['frames'], times):
                entry['at'] = at
            if probe:
                frame = read_image(path.parent / files[0])
        h, w = frame.shape[:2] if probe else (clip.get('height'), clip.get('width'))
        if type(w) is not int or type(h) is not int or min(w, h) < 1 or w * h > 24_000_000:
            raise ValueError('回放帧过大')
        clip.update(width=w, height=h)
    return data


def synthetic_manifest(folder):
    """Small deterministic scenes with shared texture and an explicit synthetic origin."""
    from .demo import scene
    folder = Path(folder)
    folder.mkdir(parents=True)
    base = scene()
    low = base[:650, :900]
    clips = []
    def add(name, objective, frames, duration=20):
        entries = []
        for number, (at, image) in enumerate(frames):
            name_on_disk = '%02d_%03d.png' % (len(clips), number)
            write_image(folder / name_on_disk, image)
            entries.append(dict(file=name_on_disk, at=at))
        clips.append(dict(name=name, objective=objective, fps=10, duration=duration, frames=entries))
    add('合成 · 候选与停稳', '10x', [(0, low)])
    moving = [(i / 10., base[:650, i * 8:i * 8 + 900]) for i in range(30)]
    add('合成 · 移动后停稳', '10x', moving)
    add('合成 · 相邻重叠视野', '10x', [(0, base[:650, 500:1400])])
    other = np.random.default_rng(64).integers(60, 190, (33, 45, 3), dtype=np.uint8)
    other = cv2.resize(other, (900, 650), interpolation=cv2.INTER_LINEAR)
    add('合成 · 无重叠视野', '10x', [(0, other)])
    add('合成 · 失焦（稳定不代表合焦）', '10x', [(0, cv2.GaussianBlur(low, (51, 51), 15))])
    add('合成 · 黑屏', '10x', [(0, np.zeros_like(low))])
    # Same nominal scene as demo; its 5:1 scale is synthetic, never a calibration.
    detail = cv2.resize(base[385:545, 560:760], (1000, 800), interpolation=cv2.INTER_CUBIC)
    add('合成 · 原位高倍照片', '50x', [(0, detail)])
    add('合成 · 高倍手动重拍', '50x', [(0, np.clip(detail.astype(np.int16) + 2, 0, 255).astype(np.uint8))])
    path = folder / 'recording.json'
    path.write_text(json.dumps(dict(schema_version=1, synthetic=True, clips=clips), ensure_ascii=False, indent=2),
                    encoding='utf-8')
    return path


def create_project(folder, manifest=None):
    """Copy only selected sources into a NEW directory; never attach replay to a real project."""
    folder = Path(folder).resolve()
    if folder.exists() and any(folder.iterdir()):
        raise ValueError('离线验收需要独立空目录，不能混入真实项目或覆盖已有结果')
    data = load_manifest(manifest) if manifest else None
    folder.mkdir(parents=True, exist_ok=True)
    if manifest is None:
        manifest = synthetic_manifest(folder / 'sources')
        data = load_manifest(manifest)
    else:
        source_root = Path(manifest).resolve().parent
        sources = folder / 'sources'
        sources.mkdir()
        copied = {}
        for clip in data['clips']:
            entries = [clip] if 'video' in clip else clip['frames']
            key = 'video' if 'video' in clip else 'file'
            for entry in entries:
                original = (source_root / entry[key]).resolve()
                if original not in copied:
                    name = '%05d%s' % (len(copied), original.suffix)
                    shutil.copy2(str(original), str(sources / name))
                    copied[original] = name
                entry[key] = copied[original]
        manifest = sources / 'recording.json'
    Path(manifest).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    project = Project.create(folder / 'offline-replay.json')
    project.data.update(simulation=True, simulation_warning=WARNING,
                        debug_mode=True,
                        offline_replay=dict(manifest='sources/recording.json', synthetic=data['synthetic'],
                                            manifest_sha256=checksum(manifest)),
                        objective_plan=['10x', '50x'])
    project.save()
    return project


def _replay_stream(config, pixels, lock, stamp, stop, messages, paused, position, ended):
    video = None
    try:
        clip = config['clip']
        root = Path(config['manifest']).parent
        metadata = dict(backend='offline replay', replay=True, ended=False, synthetic=config['synthetic'],
                        source='offline_replay', manifest=config['manifest'], clip_name=clip['name'],
                        objective=clip['objective'], width=config['width'], height=config['height'],
                        fps=clip['fps'], duration=clip['duration'])
        view = np.frombuffer(pixels, np.uint8).reshape(config['height'], config['width'], 3)
        if 'video' in clip:
            video = cv2.VideoCapture(str(root / clip['video']))
        entries = clip.get('frames', [])
        times = [f['at'] for f in entries]
        cached_index, frame = -1, None
        playhead, previous = 0., time.monotonic()
        announced = False
        while not stop.is_set():
            now = time.monotonic()
            if paused.is_set():
                previous = now
                stop.wait(.03)
                continue
            playhead += now - previous
            previous = now
            position.value = playhead
            if playhead >= clip['duration']:
                break
            index = int(playhead * clip['fps']) if video is not None else max(0, bisect_right(times, playhead) - 1)
            if index != cached_index:
                if video is not None:
                    # Decode sequentially; skip missed frames without seeking/fabricating a hold.
                    while cached_index < index:
                        ok, frame = video.read()
                        if not ok:
                            break
                        cached_index += 1
                    if not ok:
                        break
                else:
                    frame = read_image(root / entries[index]['file'])
                    cached_index = index
            if frame is None or frame.dtype != np.uint8 or frame.shape != view.shape:
                raise ValueError('回放帧尺寸/格式变化；请将不同视频模式拆成独立片段')
            with lock:
                view[:] = frame
                stamp.value = time.monotonic()
            if not announced:
                messages.put(('ready', metadata))
                announced = True
            stop.wait(1. / clip['fps'])
        if not stop.is_set():
            ended.set()
            metadata['ended'] = True
            messages.put(('ready', metadata))
            stop.wait()  # EOF is intentional; keep ownership until the window releases it.
    except Exception as exc:
        messages.put(('error', str(exc)))
    finally:
        if video is not None:
            video.release()


class ReplayCamera(LiveCamera):
    """Same fresh-BGR interface as LiveCamera, with bounded process-isolated playback."""
    def __init__(self, manifest, clip, synthetic):
        self._initialize(dict(manifest=str(Path(manifest).resolve()), clip=deepcopy(clip),
                              width=clip['width'], height=clip['height'], fps=clip['fps'],
                              synthetic=synthetic, source='offline_replay'))
        self.paused = self.ctx.Event()
        self.ended = self.ctx.Event()
        self.position = self.ctx.RawValue('d', 0)

    def start(self):
        self.started = time.monotonic()
        self.process = self.ctx.Process(target=_replay_stream, args=(self.config, self.pixels, self.lock,
            self.stamp, self.stop, self.messages, self.paused, self.position, self.ended), daemon=True)
        self.process.start()

    def latest(self):
        if self.paused.is_set() or self.ended.is_set():
            return None
        sample = super().latest()
        if self.metadata:
            self.metadata['playback_seconds'] = self.position.value
        return None if self.metadata and self.metadata.get('ended') else sample

    def toggle_pause(self):
        if self.paused.is_set():
            self.started = time.monotonic()
            self.paused.clear()
        else:
            self.paused.set()
        with self.lock:
            self.stamp.value = 0  # A resumed stream must deliver a new frame before a snapshot.


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('directory', help='new empty directory for the isolated replay project')
    parser.add_argument('--manifest', help='video or timestamped frame manifest; default: synthetic scenarios')
    parser.add_argument('--no-gui', action='store_true')
    args = parser.parse_args(argv)
    project = create_project(args.directory, args.manifest)
    print(project.path)
    if not args.no_gui:
        import tkinter as tk
        from .workspace import Workspace, appearance
        root = tk.Tk()
        appearance(root)
        app = Workspace(root)
        app.attach_project(project)
        app.start_flow()
        root.mainloop()


if __name__ == '__main__':
    main()
