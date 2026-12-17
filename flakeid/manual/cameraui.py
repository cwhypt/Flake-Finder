"""Focused live view: manual motion/focus, explicit objective, then one snapshot."""
from copy import deepcopy
import tkinter as tk
from tkinter import ttk
import time

import cv2

from .camera import DEFAULT_CAMERA, LiveCamera, queue_snapshot
from .livefeedback import COLORS, StabilityGate, receipt, same_view, thumbnail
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
        self.view_size = None
        self.capture_error = None
        self.captured = False
        self.pending_path = None
        self.attempt_view = None
        self.shot_view = None
        self.receipt_record = None
        self.observation = None
        self.candidates = []
        self.ignored_candidates = False
        self.gate = StabilityGate()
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
                  '\n确认物镜后，画面稳定将自动抓拍。红框请停留检查，绿框可移动；黄色候选请先检查再切物镜。',
                  padding=(12, 0, 12, 8)).pack(fill='x')
        # Reserve the decision controls before giving remaining space to the live image.
        self.controls = ttk.Frame(self.window)
        self.controls.pack(side='bottom', fill='x')
        self.border = tk.Frame(self.window, highlightthickness=5, highlightbackground=COLORS['red'])
        self.border.pack(fill='both', expand=True, padx=12)
        self.pane = PhotoPane(self.border)
        self.pane.pack(fill='both', expand=True)
        self.status = tk.StringVar(value='正在连接相机…可以随时取消。')
        self.status_label = ttk.Label(self.controls, textvariable=self.status, wraplength=950, padding=12)
        self.status_label.pack(fill='x')
        self.controls.bind('<Configure>', lambda event: self.status_label.configure(wraplength=max(200, event.width - 24)))
        self.confirmed = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.controls, text='我已手动切到 %s，并检查照明和对焦' % self.context['objective'],
                        variable=self.confirmed).pack(anchor='w', padx=12)
        self.auto_capture = tk.BooleanVar(value=True)
        ttk.Checkbutton(self.controls, text='画面稳定约 1.2 秒后自动抓拍（保留手动重拍）',
                        variable=self.auto_capture).pack(anchor='w', padx=12)
        self.settings = ttk.Frame(self.controls, padding=12)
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
        footer = self.footer = ttk.Frame(self.controls, padding=12)
        footer.pack(fill='x')
        ttk.Button(footer, text='取消／返回', command=self.close).pack(side='left')
        ttk.Button(footer, text='重试连接', command=self.restart).pack(side='left', padx=8)
        ttk.Button(footer, text='相机设置…', command=self.toggle_settings).pack(side='left')
        self.skip_button = ttk.Button(self.controls, text='暂不选目标，继续取景／手动居中', command=self.skip_candidates)
        self.primary = ttk.Button(footer, text='手动抓拍／重拍 →', style='Accent.TButton',
                                  command=self.primary_action, state='disabled')
        self.primary.pack(side='right')
        self.window.grab_set()
        self.restart()

    def toggle_settings(self):
        if self.settings.winfo_manager():
            self.settings.pack_forget()
        else:
            self.settings.pack(fill='x', before=self.footer)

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
        self.view_size = None
        self.capture_error = None
        self.gate.reset()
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
        self.feedback('red', str(error) + ' 可重试、更改相机设置，或返回选择备用照片来源。')
        if self.camera:
            self.camera.close()
            self.camera = None

    def poll(self):
        self.timer = None
        if self.closed:
            return
        if self.app.project is None or self.app.project.path != self.project.path or not self.app.running or self.app.paused:
            self.close()
            return
        try:
            sample = self.camera.latest()
            self.primary.configure(state='normal' if sample is not None and self.confirmed.get()
                                   and not self.app.busy and not self.pending_path else 'disabled')
            if sample is not None:
                frame, stamp = sample
                current = thumbnail(frame)
                stable = self.gate.observe(current, time.monotonic())
                unchanged = same_view(self.shot_view, current)
                holding = self.holding()
                boxes = []
                if self.pending_path:
                    color, text = 'red', '照片已写入，正在识别和重叠定位。请暂时不要移动。'
                elif self.capture_error:
                    color, text = 'red', self.capture_error
                elif self.receipt_record is not None and self.receipt_record.get('capture_analysis_error'):
                    color, text = receipt(self.receipt_record, self.observation, self.context['mode'], [])
                elif self.receipt_record is not None and unchanged:
                    color, text = receipt(self.receipt_record, self.observation, self.context['mode'],
                                          [] if self.ignored_candidates else self.candidates)
                    if self.candidates and not self.ignored_candidates:
                        boxes = [[p['bbox_x'], p['bbox_y'], p['bbox_w'], p['bbox_h'], '#ffd600']
                                 for p in self.candidates]
                else:
                    color, text = 'red', ('视野已变化，当前画面尚未完成抓拍和识别。保持稳定，等待自动抓拍。'
                                           if self.attempt_view is not None else
                                           '当前视野尚未抓拍。确认实际物镜后，保持稳定约 1.2 秒。')
                    if holding:
                        text = '视野已变化，旧候选标记已隐藏。请先返回已拍视野检查目标，或明确跳过本视野候选。'
                if not self.confirmed.get():
                    color, text = 'red', '请先确认实际物镜、照明和对焦，自动抓拍尚未启动。'
                elif not self.pending_path and self.receipt_record is None and not self.capture_error and current.std() < .008:
                    color, text = 'red', '画面过暗或纹理不足，无法可靠判断稳定。请检查照明/对焦，或使用手动抓拍。'
                self.feedback(color, text)
                self.primary.configure(text=('返回确认照片归属 →' if self.context['mode'] == 'detail' else
                                             '检查候选，准备切换物镜 →') if holding else '手动抓拍／重拍 →')
                if self.candidates and self.context['mode'] == 'explore' and not self.ignored_candidates:
                    self.skip_button.pack(anchor='w', padx=12, before=self.footer)
                else:
                    self.skip_button.pack_forget()
                if stamp != self.last_stamp:
                    first = self.pane.image is None
                    size = self.pane.canvas.winfo_width(), self.pane.canvas.winfo_height()
                    fitted = self.view_size is not None and abs(self.pane.scale - min(
                        max(200, self.view_size[0]) / frame.shape[1],
                        max(200, self.view_size[1]) / frame.shape[0], 1)) < .001
                    self.pane.load(frame, 'live', '实时画面 · 方框为待检查候选，十字为视野中心 · 右键拖动',
                                   boxes=boxes, seed=(frame.shape[1] / 2, frame.shape[0] / 2))
                    if first or fitted and size != self.view_size:
                        self.pane.fit()
                    self.view_size = size
                    self.last_stamp = stamp
                if (self.auto_capture.get() and self.confirmed.get() and stable and not holding
                        and not self.app.busy and not self.pending_path and not self.capture_error
                        and not same_view(self.attempt_view, current)):
                    self.capture(automatic=True)
            else:
                self.feedback('red', self.capture_error or '正在等待新的相机画面…可以取消或重试连接。')
        except (ValueError, OSError, cv2.error) as exc:
            self.fail(exc)
            return
        self.timer = self.window.after(100, self.poll)

    def capture(self, automatic=False):
        if self.closed or self.pending_path or not self.confirmed.get() or self.app.busy or not self.camera:
            return
        try:
            if self.app.project.path != self.project.path or self.app.inbox is not self.inbox:
                raise ValueError('采集项目或来源已改变，请返回重新打开相机')
            context = self.app.context()
            if (not self.app.running or self.app.paused or
                    any(context.get(k) != self.context.get(k) for k in
                        ('sample_group', 'objective', 'exploration_objective', 'target_id', 'mode'))):
                raise ValueError('采集已暂停或样品/倍率/目标已改变，请返回重新确认')
            sample = self.camera.latest()
            if sample is None:
                raise ValueError('没有新鲜的相机画面，请等待或重新连接')
            self.attempt_view = self.shot_view = thumbnail(sample[0])
            self.receipt_record, self.candidates = None, []
            self.ignored_candidates = False
            metadata = dict(self.camera.metadata, trigger='stable_auto' if automatic else 'operator',
                            stability_seconds=self.gate.seconds if automatic else None)
            entry = queue_snapshot(self.inbox, sample[0], context, metadata)
            self.pending_path = entry['path']
            self.captured = True
            self.app.project.data['live_camera'] = dict(self.camera.config)
            self.app.checkpoint_queue()
            self.app.log_run('已拍照：' + entry['path'] + '；等待现有采集流程导入和识别。')
            self.capture_error = None
            self.feedback('red', '已抓拍，正在识别和重叠定位。请暂时不要移动。')
            self.primary.configure(state='disabled')
        except (ValueError, OSError, cv2.error) as exc:
            self.capture_error = '未完成：' + str(exc)
            self.auto_capture.set(False)
            self.feedback('red', self.capture_error)

    def feedback(self, color, text):
        self.feedback_color = color
        self.border.configure(highlightbackground=COLORS[color], highlightcolor=COLORS[color])
        self.status.set({'red': '红框 · ', 'green': '绿框 · ', 'yellow': '黄框 · '}[color] + text)

    def holding(self):
        return self.receipt_record is not None and (self.context['mode'] == 'detail' or
                                                    bool(self.candidates) and not self.ignored_candidates)

    def primary_action(self):
        if self.holding():
            self.close()
        else:
            self.capture()

    def skip_candidates(self):
        if self.context['mode'] == 'explore' and not self.pending_path:
            self.ignored_candidates = True
            self.gate.reset()
            self.skip_button.pack_forget()

    def capture_finished(self, imported, entry):
        if self.closed or self.pending_path != entry['path']:
            return
        self.pending_path = None
        self.project = self.app.project
        if imported.get('duplicate'):
            self.capture_error = '相同照片已存在，原照片的倍率和归属保持不变。请检查当前视野后手动重拍。'
            self.feedback('red', self.capture_error)
            return
        self.receipt_record = self.app.project.image(imported['image_id'])
        self.observation = imported.get('map_observation')
        self.candidates = deepcopy(imported['detection']['candidates'])
        if self.receipt_record.get('capture_analysis_error'):
            color, text = receipt(self.receipt_record, self.observation, self.context['mode'], [])
            self.feedback(color, text)
            return
        try:
            sample = self.camera.latest() if self.camera else None
            if sample is None or not same_view(self.shot_view, thumbnail(sample[0])):
                self.feedback('red', '刚才的照片已处理；当前画面已变化或缺少稳定纹理，尚未确认完成采集。')
                return
        except (ValueError, OSError, cv2.error) as exc:
            self.fail(exc)
            return
        color, text = receipt(self.receipt_record, self.observation, self.context['mode'], self.candidates)
        self.feedback(color, text)

    def capture_failed(self, entry, error):
        if not self.closed and self.pending_path == entry['path']:
            self.pending_path = None
            self.capture_error = '抓拍处理未完成：' + str(error) + '。原图保留，请检查后手动重拍。'
            self.feedback('red', self.capture_error)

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
