"""Focused live view: manual motion/focus, explicit objective, then one snapshot."""
from copy import deepcopy
import tkinter as tk
from tkinter import ttk
import time

import cv2

from .camera import DEFAULT_CAMERA, LiveCamera, queue_snapshot
from .livefeedback import COLORS, StabilityGate, receipt, same_view, thumbnail, view_metrics
from .livefocus import FocusMeter
from .livenavui import NavigationPanel
from .liveposition import draw_arrow, view_centre
from .reviewui import PhotoPane


MODES = {'2560 × 1920 · MJPEG · 30 fps': (2560, 1920, 30, 'MJPG'),
         '1600 × 1200 · MJPEG · 30 fps': (1600, 1200, 30, 'MJPG'),
         '640 × 480 · MJPEG · 30 fps': (640, 480, 30, 'MJPG'),
         '1600 × 1200 · YUY2 · 5 fps': (1600, 1200, 5, 'YUY2')}


class LivePhotoPane(PhotoPane):
    """Fit follows the viewport until the operator explicitly zooms or selects 1:1.

    Preserve camera aspect ratio: unused canvas is labelled outside the image,
    rather than resembling an edge in the camera feed. Originals never change.
    """
    def __init__(self, parent):
        super().__init__(parent)
        self.auto_fit = True
        self.offset = (0, 0)
        self.canvas.configure(background='#101018')
        self.canvas.bind('<Configure>', self.resized)

    def load(self, image, key, title, seed=None, boxes=None):
        self.image, self.key, self.seed, self.boxes = image, key, seed, boxes or []
        self.title.set(title)
        if self.auto_fit:
            self.fit()
        else:
            self.draw(self.scale)

    def resized(self, event=None):
        if self.image is not None:
            if self.auto_fit:
                self.fit()
            else:
                self.draw(self.scale)

    def fit(self):
        self.auto_fit = True
        if self.image is not None:
            h, w = self.image.shape[:2]
            self.draw(min(max(1, self.canvas.winfo_width() - 2) / w,
                          max(1, self.canvas.winfo_height() - 2) / h))
            self.canvas.xview_moveto(0)
            self.canvas.yview_moveto(0)

    def render(self, scale):
        self.auto_fit = False
        self.draw(scale)

    def draw(self, scale):
        super().render(scale)
        if self.image is None:
            return
        width, height = self.bitmap.width(), self.bitmap.height()
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        x, y = max(0, (cw - width) // 2), max(0, (ch - height) // 2)
        self.offset = (x, y)
        self.canvas.move('all', x, y)
        self.canvas.create_rectangle(x, y, x + width, y + height, outline='#85859a', tags='image_boundary')
        if x >= 32:
            self.canvas.create_text(x // 2, ch // 2, text='图像外\n区域', fill='#b0b0c0', tags='outside_image')
            self.canvas.create_text(x + width + (cw - x - width) // 2, ch // 2,
                                    text='图像外\n区域', fill='#b0b0c0', tags='outside_image')
        elif y >= 20:
            self.canvas.create_text(cw // 2, y // 2, text='图像外区域', fill='#b0b0c0', tags='outside_image')
            self.canvas.create_text(cw // 2, y + height + (ch - y - height) // 2,
                                    text='图像外区域', fill='#b0b0c0', tags='outside_image')
        self.canvas.configure(scrollregion=(0, 0, max(cw, width), max(ch, height)))

    def zoom(self, event):
        if self.image is not None:
            self.render(self.scale * (1.25 if event.delta > 0 else .8))


class CameraWindow:
    def __init__(self, app, centering=None, detail='50x'):
        """centering: None for the capture window; 'target' (centre the flake before the next objective) or 'return'
        (back to the recorded view) for the alignment-only window, which never photographs."""
        self.app, self.project = app, app.project
        self.centering, self.detail = centering, detail
        self.nav = None
        if centering:
            lens = app.explore_lens.get()
            self.context = dict(sample_group=app.group.get().strip(), objective=lens, exploration_objective=lens,
                                target_id=None, mode='explore')
        else:
            self.context = deepcopy(app.context())
        self.inbox = app.inbox
        self.camera, self.timer, self.closed = None, None, False
        self.last_stamp = None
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
        self.debug_key = None
        self.focus, self.focus_reading, self.gate_note = FocusMeter(), None, None
        self.title_base = ('实时对位 · ' if centering else '实时相机 · ') + self.context['objective']
        self.window = tk.Toplevel(app.root)
        self.window.title(self.title_base)
        self.window.geometry('1100x820')
        self.window.minsize(800, 620)
        self.window.transient(app.root)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        self.window.bind('<Escape>', lambda e: self.close())
        self.window.bind('<space>', self.space_key)
        target = next((c['name'] for c in self.project.data['candidates']
                       if c['id'] == self.context['target_id']), None)
        if centering:
            active = next((c['name'] for c in self.project.data['candidates'] if c['id'] == app.active_target), None)
            ttk.Label(self.window, text=('把 %s 移到画面中心 · %s' % (active or '目标', self.context['objective'])
                                         if centering == 'target' else '回到记录的原位 · ' + self.context['objective']),
                      font=('Microsoft YaHei UI', 17, 'bold'), padding=12).pack(fill='x')
            ttk.Label(self.window, text='只做对位，不拍照。手动移动 XY，让绿色提示出现；位置由已拍照片的重叠推算，不是载物台读数。',
                      padding=(12, 0, 12, 8)).pack(fill='x')
        else:
            ttk.Label(self.window, text='实时取景 · %s · %s' % (self.context['objective'], target or '低倍率探索'),
                      font=('Microsoft YaHei UI', 17, 'bold'), padding=12).pack(fill='x')
            ttk.Label(self.window, text=('保持当前 flake 位置，手动调 Z 对焦。' if target else
                                       '手动移动 XY 找视野，调 Z 对焦；相邻照片保留重叠。') +
                      '\n确认物镜后，画面稳定将自动抓拍。红框请停留检查，绿框可移动；黄色候选请先检查再切物镜。',
                      padding=(12, 0, 12, 8)).pack(fill='x')
        # Reserve the decision controls before giving remaining space to the live image.
        self.controls = ttk.Frame(self.window)
        self.controls.pack(side='bottom', fill='x')
        if centering or self.context['mode'] == 'explore':
            self.nav = NavigationPanel(self.window, app, self.context['objective'], goal_kind=centering or 'auto',
                                       detail=detail)
            self.nav.pack(side='right', fill='y', padx=(0, 8))
        self.border = tk.Frame(self.window, highlightthickness=5, highlightbackground=COLORS['red'])
        self.border.pack(fill='both', expand=True, padx=12)
        self.pane = LivePhotoPane(self.border)
        self.pane.pack(fill='both', expand=True)
        self.status = tk.StringVar(value='正在连接相机…可以随时取消。')
        self.status_label = ttk.Label(self.controls, textvariable=self.status, wraplength=950, padding=12)
        self.status_label.pack(fill='x')
        self.focus_text = tk.StringVar()
        ttk.Label(self.controls, textvariable=self.focus_text, padding=(12, 0, 12, 4)).pack(fill='x')
        ttk.Label(self.controls, text='快捷键：空格 = 下面的主按钮（抓拍／记录位置），Esc = 返回', foreground='#666666',
                  padding=(12, 0, 12, 4)).pack(fill='x')
        self.controls.bind('<Configure>', lambda event: self.status_label.configure(wraplength=max(200, event.width - 24)))
        self.confirmed = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.controls, text='我已手动切到 %s，并检查照明和对焦' % self.context['objective'],
                        variable=self.confirmed, command=self.pane_focus).pack(anchor='w', padx=12)
        row = ttk.Frame(self.controls)
        row.pack(anchor='w', padx=12)
        ttk.Checkbutton(row, text='调试模式（保存实时画面和日志，用于调算法）', variable=app.debug_var).pack(side='left')
        ttk.Button(row, text='打开调试文件夹', command=app.open_debug_folder).pack(side='left', padx=8)
        self.auto_capture = tk.BooleanVar(value=not centering)
        if not centering:
            ttk.Checkbutton(self.controls, text='画面稳定约 1.2 秒后自动抓拍（保留手动重拍）',
                            variable=self.auto_capture).pack(anchor='w', padx=12)
        self.overlap_gate = tk.BooleanVar(value=True)
        if self.nav is not None and not centering:
            ttk.Checkbutton(self.controls, text='自动抓拍只在与已拍区域重叠足够、且有新增面积时进行（开新区域请手动抓拍）',
                            variable=self.overlap_gate).pack(anchor='w', padx=12)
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
        self.primary = ttk.Button(footer, text=('已居中，记录位置 →' if centering == 'target' else '已回到原位 →')
                                  if centering else '手动抓拍／重拍 →', style='Accent.TButton',
                                  command=self.primary_action, state='disabled')
        self.primary.pack(side='right')
        self.window.grab_set()
        self.pane_focus()
        recorder = app.debug_recorder()
        if recorder is not None:
            self.log_open(recorder)
        self.restart()

    def log(self, kind, **data):
        return self.app.debug_event(kind, window='centering' if self.centering else 'capture', **data)

    def log_open(self, recorder):
        try:
            settings = self.app.context().get('settings')
        except (ValueError, OSError):
            settings = None
        recorder.event('window_open', window='centering' if self.centering else 'capture', centering=self.centering,
                       context=self.context, active_target=self.app.active_target, capture_settings=settings,
                       return_live=self.app.project.data.get('return_live'),
                       images=len(self.app.project.data['images']),
                       map_nodes=len(self.app.project.data.get('local_map', {}).get('nodes', {})))
        recorder.snapshot('project_window_open', self.app.project.data)

    def overlap_allows(self):
        if self.nav is None or not self.overlap_gate.get() or self.centering:
            return True, ''
        return self.nav.gate(self.gate.since)

    def pane_focus(self):
        """Keep the keyboard focus on the picture, so that Space is a shortcut and does not toggle a tick box."""
        try:
            self.pane.canvas.focus_set()
        except tk.TclError:
            pass

    def space_key(self, event=None):
        """Space = the main button (capture / record the position / back to the photo).  Hands are on the knobs.

        Ignored while a button, tick box, list or text field has the keyboard focus, which use Space themselves."""
        focused = self.window.focus_get()
        if isinstance(focused, (ttk.Button, ttk.Checkbutton, ttk.Combobox, ttk.Entry, tk.Entry, tk.Listbox, ttk.Treeview)):
            return None
        if self.closed or str(self.primary.cget('state')) != 'normal':
            return 'break'
        self.primary_action()
        return 'break'

    def with_arrow(self, frame):
        """The live frame, with an arrow toward the goal drawn on a copy for display; captures use the camera's own frame."""
        return frame if self.nav is None else draw_arrow(frame, self.nav.arrow(frame.shape))

    def update_focus(self, frame):
        self.focus_reading = self.focus.observe(frame, time.monotonic())
        self.focus_text.set(FocusMeter.text(self.focus_reading))

    def debug_view(self, frame, current):
        """Debug only: stability numbers about twice a second; keep the frame on every state change and every 2 s."""
        recorder = self.app.debug_recorder()
        if recorder is None:
            return
        state = (getattr(self, 'feedback_color', None), self.nav.guidance['state'] if self.nav is not None else None)
        if recorder.due('view', .5):
            recorder.event('view', window='centering' if self.centering else 'capture', color=state[0], nav=state[1],
                           confirmed=self.confirmed.get(), auto_capture=self.auto_capture.get(),
                           holding=self.holding(), pending=bool(self.pending_path),
                           stable_for=None if self.gate.since is None else round(time.monotonic() - self.gate.since, 2),
                           metrics=view_metrics(self.gate.anchor, current), status=self.status.get(),
                           focus=self.focus_reading, overlap=self.nav.hint if self.nav is not None else None,
                           overlap_gate=self.overlap_gate.get())
        if state != self.debug_key:
            self.debug_key = state
            recorder.frame(frame, 'state_%s_%s' % state, color=state[0], nav=state[1])
        elif recorder.due('periodic_frame', 2.0):
            recorder.frame(frame, 'periodic', color=state[0], nav=state[1])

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
        self.capture_error = None
        self.gate.reset()
        self.primary.configure(state='disabled')
        try:
            w, h, fps, fourcc = MODES[self.mode.get()]
            self.camera = LiveCamera(dict(index=int(self.index.get()), width=w, height=h, fps=fps, fourcc=fourcc))
            self.camera.start()
            self.log('camera_start', config=self.camera.config)
            self.status.set('正在连接相机…请等待第一帧；可以取消。')
            self.poll()
        except (ValueError, OSError, cv2.error) as exc:
            self.fail(exc)

    def fail(self, error):
        self.primary.configure(state='disabled')
        self.log('camera_error', error=str(error))
        self.pane.title.set('相机连接失败 · 上次画面仅供参考，不可拍照')
        self.feedback('red', str(error) + ' 可重试、更改相机设置，或返回选择备用照片来源。')
        if self.camera:
            self.camera.close()
            self.camera = None

    def poll(self):
        self.timer = None
        if self.closed:
            return
        if self.app.project is None or self.app.project.path != self.project.path or (
                not self.centering and (not self.app.running or self.app.paused)):
            self.close()
            return
        title = self.title_base + (' · 调试中' if self.app.debug_var.get() else '')
        if self.window.title() != title:
            self.window.title(title)
        try:
            sample = self.camera.latest()
            if self.centering:
                self.centering_step(sample)
                self.timer = self.window.after(100, self.poll)
                return
            self.primary.configure(state='normal' if sample is not None and self.confirmed.get()
                                   and not self.app.busy and not self.pending_path else 'disabled')
            if sample is not None:
                frame, stamp = sample
                if self.nav is not None and self.confirmed.get():
                    self.nav.feed(frame)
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
                self.debug_view(frame, current)
                self.primary.configure(text=('返回确认照片归属 →' if self.context['mode'] == 'detail' else
                                             '检查候选，准备切换物镜 →') if holding else '手动抓拍／重拍 →')
                if self.candidates and self.context['mode'] == 'explore' and not self.ignored_candidates:
                    self.skip_button.pack(anchor='w', padx=12, before=self.footer)
                else:
                    self.skip_button.pack_forget()
                if stamp != self.last_stamp:
                    if self.nav is not None:
                        boxes = boxes + self.nav.refresh(frame.shape)
                    self.pane.load(self.with_arrow(frame), 'live', '实时画面 · 方框为待检查候选，十字为视野中心 · 右键拖动',
                                   boxes=boxes, seed=(frame.shape[1] / 2, frame.shape[0] / 2))
                    self.last_stamp = stamp
                    self.update_focus(frame)
                if (self.auto_capture.get() and self.confirmed.get() and stable and not holding
                        and not self.app.busy and not self.pending_path and not self.capture_error
                        and not same_view(self.attempt_view, current)):
                    allowed, why = self.overlap_allows()
                    if allowed:
                        self.gate_note = None
                        self.capture(automatic=True)
                    else:
                        self.feedback('red', '暂不自动抓拍：' + why)
                        if why != self.gate_note:
                            self.gate_note = why
                            self.log('auto_capture_held', reason=why, hint=self.nav.hint)
            else:
                self.feedback('red', self.capture_error or '正在等待新的相机画面…可以取消或重试连接。')
        except (ValueError, OSError, cv2.error) as exc:
            self.fail(exc)
            return
        self.timer = self.window.after(100, self.poll)

    def capture(self, automatic=False):
        if self.centering or self.closed or self.pending_path or not self.confirmed.get() or self.app.busy or not self.camera:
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
            recorder = self.log('capture', path=entry['path'], automatic=automatic, context=context, metadata=metadata,
                                stable_for=self.gate.seconds if automatic else None,
                                view=view_metrics(self.gate.anchor, self.attempt_view))
            if recorder is not None:
                recorder.frame(sample[0], 'capture_%s' % ('auto' if automatic else 'manual'), path=entry['path'])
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

    def centering_step(self, sample):
        """Alignment-only live view: locate against the map, show the offset, never write a photo."""
        if sample is None:
            self.feedback('red', '正在等待新的相机画面…可以取消或重试连接。')
            self.primary.configure(state='disabled')
            return
        frame, stamp = sample
        if self.confirmed.get():
            self.nav.feed(frame)
        boxes = self.nav.refresh(frame.shape)
        state = self.nav.guidance['state']
        text = self.nav.text.get()
        if not self.confirmed.get():
            color, text = 'red', '请先确认实际物镜、照明和对焦，再开始定位。'
        else:
            color = {'centred': 'green', 'move': 'yellow'}.get(state, 'red')
            if state == 'centred':
                text += '。' + ('可以记录位置，然后手动切到 %s。' % self.detail if self.centering == 'target' else '可以继续探索。')
        self.feedback(color, text)
        if self.app.debug_recorder() is not None:
            self.debug_view(frame, thumbnail(frame))
        self.primary.configure(state='normal' if self.confirmed.get() and state == 'centred' else 'disabled')
        if stamp != self.last_stamp:
            self.pane.load(self.with_arrow(frame), 'live', '实时画面 · 青色方框 = 目标，粉色方框 = 记录的原位', boxes=boxes,
                           seed=(frame.shape[1] / 2, frame.shape[0] / 2))
            self.last_stamp = stamp
            self.update_focus(frame)

    def record_position(self):
        position = self.nav.position
        if position is None or position.get('status') != 'located' or self.nav.guidance['state'] != 'centred':
            raise ValueError('画面尚未定位或未居中')
        centre = view_centre(position)
        import time as _time
        self.app.project.data['return_live'] = dict(
            sample_group=self.context['sample_group'], objective=self.context['objective'],
            component_id=position['component_id'], xy_px=[float(centre[0]), float(centre[1])],
            target_id=self.app.active_target, offset_px=float(self.nav.guidance['distance']),
            note='relative image pixels of the photographed map; not stage coordinates', recorded=_time.strftime('%Y-%m-%dT%H:%M:%S'))
        self.app.project.save()
        self.app.log_run('已记录居中位置（图片相对坐标）：偏差约 %.0f px。' % self.nav.guidance['distance'])
        self.log('return_position_recorded', saved=self.app.project.data['return_live'], guidance=self.nav.guidance,
                 position=position)

    def primary_action(self):
        if self.centering:
            if self.centering == 'target':
                try:
                    self.record_position()
                except (ValueError, OSError) as exc:
                    self.feedback('red', '未记录：' + str(exc))
                    return
            self.close()
            return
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
        if self.nav is not None:
            self.nav.map_changed()
        self.receipt_record = self.app.project.image(imported['image_id'])
        recorder = self.log('capture_result', path=entry['path'], image_id=imported['image_id'],
                            candidates=imported['detection']['candidates'], observation=imported.get('map_observation'),
                            map_warning=self.receipt_record.get('map_warning'),
                            analysis_error=self.receipt_record.get('capture_analysis_error'))
        if recorder is not None:
            recorder.snapshot('project_after_capture', self.app.project.data)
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
            self.log('capture_failed', path=entry['path'], error=str(error))
            self.capture_error = '抓拍处理未完成：' + str(error) + '。原图保留，请检查后手动重拍。'
            self.feedback('red', self.capture_error)

    def close(self):
        if self.closed:
            return
        self.closed = True
        recorder = self.log('window_close', captured=self.captured)
        if recorder is not None:
            recorder.write_summary()
        if self.timer:
            self.window.after_cancel(self.timer)
        if self.camera:
            self.camera.close()
        if self.nav is not None:
            self.nav.close()
        self.window.grab_release()
        self.window.destroy()
        if getattr(self.app, 'camera_window', None) is self:
            self.app.camera_window = None
        if not self.centering and not self.captured and self.app.project is self.project and self.app.running:
            self.app.pause_run()
