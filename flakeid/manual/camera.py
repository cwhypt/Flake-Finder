"""Bounded, latest-frame camera access; the driver never runs on the Tk thread.

Frames are BGR uint8, matching manual.images and OpenCV throughout the manual app.
Only explicit snapshots enter FolderInbox / import_capture; preview has no project effects.
"""
from copy import deepcopy
import multiprocessing as mp
import math
import json
import queue
import sys
import time
import uuid

import cv2
import numpy as np


DEFAULT_CAMERA = dict(index=0, width=2560, height=1920, fps=30, fourcc='MJPG')

# OpenCV DirectShow uses 0 / 1 for manual / automatic exposure. Numeric
# exposure and gain units/ranges are driver-specific; never present them as ms.
CONTROL_PROPERTIES = dict(auto_exposure=cv2.CAP_PROP_AUTO_EXPOSURE,
                          exposure=cv2.CAP_PROP_EXPOSURE, gain=cv2.CAP_PROP_GAIN,
                          auto_white_balance=cv2.CAP_PROP_AUTO_WB,
                          white_balance=cv2.CAP_PROP_WB_TEMPERATURE)


def validate_controls(controls):
    if not isinstance(controls, dict) or set(controls) - set(CONTROL_PROPERTIES):
        raise ValueError('未知相机参数')
    result = {}
    for name, value in controls.items():
        if name.startswith('auto_'):
            if type(value) is not bool:
                raise ValueError('自动模式必须为布尔值')
        else:
            if isinstance(value, bool):
                raise ValueError('相机参数必须为有限数值')
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise ValueError('相机参数必须为有限数值')
            if not math.isfinite(value):
                raise ValueError('相机参数必须为有限数值')
            if name == 'exposure' and controls.get('auto_exposure') is not False:
                raise ValueError('设置曝光前请选择手动曝光')
            if name == 'white_balance' and controls.get('auto_white_balance') is not False:
                raise ValueError('设置色温前请选择手动白平衡')
        result[name] = value
    return result


def apply_controls(camera, controls, directshow):
    """Record driver acknowledgement separately from readback; neither proves image quality."""
    controls = validate_controls(controls)
    report = {}
    # Disable automation before writing its corresponding manual value.
    for name, prop in CONTROL_PROPERTIES.items():
        if name not in controls:
            continue
        requested = controls[name]
        value = float(requested)
        if name == 'auto_exposure':
            if not directshow:
                report[name] = dict(requested=requested, status='backend_unsupported')
                continue
            value = float(requested)
        try:
            accepted = bool(camera.set(prop, value))
            actual = float(camera.get(prop))
            readable = math.isfinite(actual)
            status = ('rejected' if not accepted else 'unreadable' if not readable else
                      'accepted' if math.isclose(actual, value, rel_tol=1e-4, abs_tol=1e-4) else 'mismatch')
            report[name] = dict(requested=requested, driver_value=value,
                                readback=actual if readable else None, status=status)
        except (cv2.error, ValueError, TypeError) as exc:
            report[name] = dict(requested=requested, status='error', error=str(exc))
    return report


def _stream(config, pixels, lock, stamp, stop, messages):
    camera = None
    try:
        backend = cv2.CAP_DSHOW if sys.platform == 'win32' else cv2.CAP_ANY
        camera = cv2.VideoCapture(config['index'], backend)
        if not camera.isOpened():
            raise ValueError('无法打开相机。请关闭 Motic / Windows 相机等占用程序，检查 USB 连接后重试。')
        camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*config['fourcc']))
        camera.set(cv2.CAP_PROP_FRAME_WIDTH, config['width'])
        camera.set(cv2.CAP_PROP_FRAME_HEIGHT, config['height'])
        camera.set(cv2.CAP_PROP_FPS, config['fps'])
        # DirectShow renegotiates the format after size/fps changes; apply FOURCC last too.
        camera.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*config['fourcc']))
        control_report = apply_controls(camera, config.get('controls', {}), sys.platform == 'win32')
        actual = dict(config, backend=camera.getBackendName(),
                      control_report=control_report,
                      reported_fps=camera.get(cv2.CAP_PROP_FPS),
                      reported_fourcc=int(camera.get(cv2.CAP_PROP_FOURCC)),
                      connection_properties=dict(exposure=camera.get(cv2.CAP_PROP_EXPOSURE),
                          auto_exposure=camera.get(cv2.CAP_PROP_AUTO_EXPOSURE),
                          gain=camera.get(cv2.CAP_PROP_GAIN),
                          white_balance=camera.get(cv2.CAP_PROP_WB_TEMPERATURE),
                          auto_white_balance=camera.get(cv2.CAP_PROP_AUTO_WB)))
        if actual['reported_fourcc'] != cv2.VideoWriter_fourcc(*config['fourcc']):
            raise ValueError('相机未接受所选视频格式，请更改相机设置后重试。')
        view = np.frombuffer(pixels, np.uint8).reshape(config['height'], config['width'], 3)
        announced = False
        while not stop.is_set():
            ok, frame = camera.read()
            if not ok or frame is None:
                raise ValueError('相机未返回画面，可能已断开或被其他程序占用。请检查后重试。')
            if frame.dtype != np.uint8 or frame.shape != view.shape:
                raise ValueError('相机实际分辨率与所选设置不同；请在相机设置中选择支持的分辨率后重试。')
            with lock:
                view[:] = frame
                stamp.value = time.monotonic()
            if not announced:
                messages.put(('ready', actual))
                announced = True
    except Exception as exc:
        messages.put(('error', str(exc)))
    finally:
        if camera is not None:
            camera.release()


class LiveCamera:
    """One owner, one latest frame; cancellation also handles a blocked driver read/open."""
    def __init__(self, config=None):
        self.config = dict(DEFAULT_CAMERA, **(config or {}))
        if 'controls' in self.config:
            self.config['controls'] = validate_controls(self.config['controls'])
        c = self.config
        if (type(c['index']) is not int or not 0 <= c['index'] <= 9 or
                (c['width'], c['height'], c['fps'], c['fourcc']) not in
                ((2560, 1920, 30, 'MJPG'), (1600, 1200, 30, 'MJPG'),
                 (640, 480, 30, 'MJPG'), (1600, 1200, 5, 'YUY2'))):
            raise ValueError('请选择受支持的相机编号和视频模式')
        self._initialize(self.config)

    def _initialize(self, config):
        """Shared latest-frame transport, also used by the isolated offline source."""
        self.config = deepcopy(config)
        c = self.config
        self.ctx = mp.get_context('spawn')
        self.pixels = self.ctx.RawArray('B', c['width'] * c['height'] * 3)
        self.lock = self.ctx.Lock()
        self.stamp = self.ctx.RawValue('d', 0)
        self.stop = self.ctx.Event()
        self.messages = self.ctx.Queue()
        self.process = None
        self.metadata = None
        self.error = None
        self.started = None

    def start(self):
        self.started = time.monotonic()
        self.process = self.ctx.Process(target=_stream, args=(self.config, self.pixels, self.lock,
                                                            self.stamp, self.stop, self.messages), daemon=True)
        self.process.start()

    def latest(self):
        while True:
            try:
                kind, value = self.messages.get_nowait()
            except queue.Empty:
                break
            if kind == 'ready':
                self.metadata = value
            else:
                self.error = value
        if self.error:
            raise ValueError(self.error)
        now = time.monotonic()
        if self.started is not None and now - (self.stamp.value or self.started) > 10:
            raise ValueError('等待相机画面超时。请检查连接、相机权限和其他占用程序，然后重试。')
        if self.process is not None and not self.process.is_alive():
            raise ValueError('相机进程已退出，请重试连接。')
        if not self.metadata or not self.lock.acquire(timeout=0.02):
            return None
        try:
            if now - self.stamp.value > 1:
                return None  # Never photograph an old frame after a disconnect.
            c = self.config
            frame = np.frombuffer(self.pixels, np.uint8).reshape(c['height'], c['width'], 3).copy()
            return frame, self.stamp.value
        finally:
            self.lock.release()

    def close(self):
        self.stop.set()
        if self.process is not None:
            self.process.join(timeout=0.3)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(timeout=1)
            self.process = None
        self.messages.close()


def queue_snapshot(inbox, frame, context, metadata, register=True):
    """Save an unannotated frame and freeze intent now, before asynchronous analysis."""
    if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError('相机照片必须是 8-bit BGR 彩色图像')
    intent = deepcopy(context)
    intent['camera'] = deepcopy(metadata)
    intent['camera'].update(width=frame.shape[1], height=frame.shape[0],
                            encoding='PNG from decoded video; no display overlays', captured_at=time.time())
    ok, encoded = cv2.imencode('.png', frame)
    if not ok:
        raise ValueError('相机照片编码失败，请重拍')
    path = inbox.folder / ('%s_%s.png' % (context['objective'], uuid.uuid4().hex))
    temporary = path.with_suffix('.png.part')
    with temporary.open('xb') as output:
        output.write(encoded.tobytes())
    stat = temporary.stat()
    entry = dict(path=str(path), signature=(stat.st_size, stat.st_mtime_ns),
                 since=inbox.clock() - inbox.stable_seconds, context=intent, attempts=0)
    journal = path.with_suffix('.png.intent.json')
    journal_temp = journal.with_suffix('.json.part')
    journal_temp.write_text(json.dumps(dict(schema_version=1, source='flakeid_capture_intent', entry=entry),
                                       ensure_ascii=False, allow_nan=False), encoding='utf-8')
    journal_temp.rename(journal)
    temporary.rename(path)  # Publish only after both pixels and frozen intent are on disk.
    if register:
        inbox.entries[str(path)] = entry
    return deepcopy(entry)
