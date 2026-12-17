"""Focused live view: manual motion/focus, explicit objective, then one snapshot."""
from copy import deepcopy
import tkinter as tk
from tkinter import ttk

import cv2

from .camera import DEFAULT_CAMERA, LiveCamera, queue_snapshot
from .reviewui import PhotoPane


MODES = {'2560 × 1920 · MJPEG · 30 fps': (2560, 1920, 30, 'MJPG'),
         '1600 × 1200 · MJPEG · 30 fps': (1600, 1200, 30, 'MJPG'),
         '640 × 480 · MJPEG · 30 fps': (640, 480, 30, 'MJPG'),
         '1600 × 1200 · YUY2 · 5 fps': (1600, 1200, 5, 'YUY2')}


class CameraWindow:
    def __init__(self, app):
        self.app, self.project = app, app.project
        self.context = deepcopy(app.context())
        self.inbox = app.inbox
        self.camera, self.timer, self.closed = None, None, False
        self.last_stamp = None
        self.capture_error = None
        self.captured = False
        self.window = tk.Toplevel(app.root)
        self.window.title('实时相机 · ' + self.context['objective'])
        self.window.geometry('1100x820')
        self.window.minsize(800, 620)
        self.window.transient(app.root)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        self.window.bind('<Escape>', lambda e: self.close())
        target = next((c['name'] for c in self.project.data['candidates']
                       if c['id'] == self.context['target_id']), None)
        ttk.Label(self.window, text='实时取景 · %s · %s' % (self.context['objective'], target or '低倍率探索'),
                  font=('Microsoft YaHei UI', 17, 'bold'), padding=12).pack(fill='x')
        ttk.Label(self.window, text=('保持当前 flake 位置，手动调 Z 对焦。' if target else
                                   '手动移动 XY 找视野，调 Z 对焦；相邻照片保留重叠。') +
                  '\n软件不移动 XYZ，也不检测或转动物镜。画面仅供预览，点击拍照才保存原尺寸照片。',
                  padding=(12, 0, 12, 8)).pack(fill='x')
        self.pane = PhotoPane(self.window)
        self.pane.pack(fill='both', expand=True, padx=12)
        self.status = tk.StringVar(value='正在连接相机…可以随时取消。')
        ttk.Label(self.window, textvariable=self.status, wraplength=950, padding=12).pack(fill='x')
        self.confirmed = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.window, text='我已手动切到 %s，并检查照明和对焦' % self.context['objective'],
                        variable=self.confirmed).pack(anchor='w', padx=12)
        self.settings = ttk.Frame(self.window, padding=12)
        config = dict(DEFAULT_CAMERA, **self.project.data.get('live_camera', {}))
        self.index = tk.StringVar(value=str(config['index']))
        self.mode = tk.StringVar(value=next((label for label, values in MODES.items()
            if values == (config['width'], config['height'], config['fps'], config['fourcc'])), next(iter(MODES))))
        ttk.Label(self.settings, text='设备编号（本机 Moticam A5 默认 0）').pack(side='left')
        ttk.Combobox(self.settings, textvariable=self.index, values=list(range(10)), width=3,
                     state='readonly').pack(side='left', padx=5)
        ttk.Combobox(self.settings, textvariable=self.mode, values=list(MODES), width=34,
                     state='readonly').pack(side='left')
        ttk.Button(self.settings, text='应用并重新连接', command=self.restart).pack(side='left', padx=5)
        footer = ttk.Frame(self.window, padding=12)
        footer.pack(fill='x')
        ttk.Button(footer, text='取消／返回', command=self.close).pack(side='left')
        ttk.Button(footer, text='重试连接', command=self.restart).pack(side='left', padx=8)
        ttk.Button(footer, text='相机设置…', command=self.toggle_settings).pack(side='left')
        self.primary = ttk.Button(footer, text='拍照并识别 →', style='Accent.TButton',
                                  command=self.capture, state='disabled')
        self.primary.pack(side='right')
        self.window.grab_set()
        self.restart()

    def toggle_settings(self):
        if self.settings.winfo_manager():
            self.settings.pack_forget()
        else:
            self.settings.pack(fill='x', before=self.window.winfo_children()[-1])

    def restart(self):
        if self.timer:
            self.window.after_cancel(self.timer)
            self.timer = None
        if self.camera:
            self.camera.close()
            self.camera = None
        self.pane.image = None
        self.pane.key = None
        self.pane.canvas.delete('all')
        self.last_stamp = None
        self.capture_error = None
        self.primary.configure(state='disabled')
        try:
            w, h, fps, fourcc = MODES[self.mode.get()]
            self.camera = LiveCamera(dict(index=int(self.index.get()), width=w, height=h, fps=fps, fourcc=fourcc))
            self.camera.start()
            self.status.set('正在连接相机…请等待第一帧；可以取消。')
            self.poll()
        except (ValueError, OSError, cv2.error) as exc:
            self.fail(exc)

    def fail(self, error):
        self.primary.configure(state='disabled')
        self.pane.title.set('相机连接失败 · 上次画面仅供参考，不可拍照')
        self.status.set(str(error) + ' 可重试、更改相机设置，或返回选择备用照片来源。')
        if self.camera:
            self.camera.close()
            self.camera = None

    def poll(self):
        self.timer = None
        if self.closed:
            return
        if self.app.project is not self.project or not self.app.running or self.app.paused:
            self.close()
            return
        try:
            sample = self.camera.latest()
            self.primary.configure(state='normal' if sample is not None and self.confirmed.get()
                                   and not self.app.busy and not self.captured else 'disabled')
            if sample is not None:
                frame, stamp = sample
                if stamp != self.last_stamp:
                    first = self.pane.image is None
                    self.pane.load(frame, 'live', '实时画面 · 滚轮缩放 / 右键拖动 / 1:1 对焦')
                    if first:
                        self.pane.fit()
                    self.last_stamp = stamp
                c = self.camera.config
                self.status.set(self.capture_error or
                                '%d × %d · %s · 请求 %s fps。拍照后等待识别；高倍率照片仍需确认归属。' %
                                (c['width'], c['height'], c['fourcc'], c['fps']))
            else:
                self.status.set(self.capture_error or '正在等待新的相机画面…可以取消或重试连接。')
        except (ValueError, OSError, cv2.error) as exc:
            self.fail(exc)
            return
        self.timer = self.window.after(100, self.poll)

    def capture(self):
        if self.closed or self.captured or not self.confirmed.get() or self.app.busy or not self.camera:
            return
        try:
            if self.app.project is not self.project or self.app.inbox is not self.inbox:
                raise ValueError('采集项目或来源已改变，请返回重新打开相机')
            if not self.app.running or self.app.paused or self.app.context() != self.context:
                raise ValueError('采集已暂停或样品/倍率/目标已改变，请返回重新确认')
            sample = self.camera.latest()
            if sample is None:
                raise ValueError('没有新鲜的相机画面，请等待或重新连接')
            entry = queue_snapshot(self.inbox, sample[0], self.context, self.camera.metadata)
            self.captured = True
            self.project.data['live_camera'] = dict(self.camera.config)
            self.app.checkpoint_queue()
            self.app.log_run('已拍照：' + entry['path'] + '；等待现有采集流程导入和识别。')
            self.close()
        except (ValueError, OSError, cv2.error) as exc:
            self.capture_error = '未完成：' + str(exc)
            self.status.set(self.capture_error)
            if self.captured:
                self.primary.configure(state='disabled')

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.timer:
            self.window.after_cancel(self.timer)
        if self.camera:
            self.camera.close()
        self.window.grab_release()
        self.window.destroy()
        if getattr(self.app, 'camera_window', None) is self:
            self.app.camera_window = None
        if not self.captured and self.app.project is self.project and self.app.running:
            self.app.pause_run()
