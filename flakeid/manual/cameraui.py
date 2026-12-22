"""Focused live view: manual motion/focus, explicit objective, then one snapshot."""
from copy import deepcopy
import tkinter as tk
from tkinter import ttk
import time
import threading

import cv2
from PIL import Image, ImageTk

from .camera import DEFAULT_CAMERA, LiveCamera, queue_snapshot, validate_controls
from .livefeedback import COLORS, StabilityGate, capture_delay, receipt, same_view, thumbnail, view_metrics
from .config import Settings
from .livefocus import FocusMeter
from .livenavui import NavigationPanel
from .liveposition import draw_arrow, view_centre
from .reviewui import PhotoPane
from .livemotion import MotionWorker


MODES = {'2560 × 1920 · MJPEG · 30 fps': (2560, 1920, 30, 'MJPG'),
         '1600 × 1200 · MJPEG · 30 fps': (1600, 1200, 30, 'MJPG'),
         '640 × 480 · MJPEG · 30 fps': (640, 480, 30, 'MJPG'),
         '1600 × 1200 · YUY2 · 5 fps': (1600, 1200, 5, 'YUY2')}

PREVIEW_HZ = 15


class LivePhotoPane(PhotoPane):
    """Fit follows the viewport until the operator explicitly zooms or selects 1:1.

    Preserve camera aspect ratio: unused canvas is labelled outside the image,
    rather than resembling an edge in the camera feed. Originals never change.
    """
    def __init__(self, parent, motion_reset=None):
        super().__init__(parent)
        if motion_reset is not None:
            ttk.Button(self.winfo_children()[0], text='重置位移参考', command=motion_reset).pack(side='right')
        self.auto_fit = True
        self.offset = (0, 0)
        self.motion = None
        self.motion_reference_stamp = None
        self.motion_reference_notice_until = 0.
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
        if self.image is None:
            return
        h, w = self.image.shape[:2]
        self.scale = max(.02, min(scale, 8, (12000000 / (w*h)) ** .5))
        size = max(1, round(w*self.scale)), max(1, round(h*self.scale))
        self.factors = w / size[0], h / size[1]
        # Resize BGR first: Pillow must not resample/convert a full A5 frame
        # just to show a small live viewport. Capture pixels remain untouched.
        small = cv2.resize(self.image, size, interpolation=cv2.INTER_AREA if self.scale < 1 else cv2.INTER_LINEAR)
        self.bitmap = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)))
        self.canvas.delete('all')
        self.canvas.create_image(0, 0, image=self.bitmap, anchor='nw')
        fx, fy = self.factors
        for bx, by, bw, bh, color in self.boxes:
            self.canvas.create_rectangle(bx/fx, by/fy, (bx+bw)/fx, (by+bh)/fy, outline=color, width=2)
        if self.seed:
            sx, sy = self.seed[0]/fx, self.seed[1]/fy
            self.canvas.create_line(sx-10, sy, sx+10, sy, fill='yellow', width=2)
            self.canvas.create_line(sx, sy-10, sx, sy+10, fill='yellow', width=2)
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
        self.draw_motion(width, height)

    def draw_motion(self, width, height):
        result = self.motion
        if result is None or width < 230 or height < 140:
            return
        x, y = self.offset
        color = '#ffab40'
        if not result['valid']:
            text = ('快速位移跟踪丢失，正在从最后可靠帧找回原参考' if result.get('recoverable') else
                    '快速位移跟踪丢失／已过期；等地图定位、重置参考或重新拍照')
            text += '\n不是“没有移动”；旧边界已隐藏'
        else:
            dx, dy = result['shift_fraction']
            reference_stamp = result.get('reference_stamp')
            if reference_stamp is not None and reference_stamp != self.motion_reference_stamp:
                if self.motion_reference_stamp is not None:
                    self.motion_reference_notice_until = time.monotonic()+1.5
                self.motion_reference_stamp = reference_stamp
            # Below two DISPLAY pixels, a sign change used to remove the
            # right edge and introduce the left edge (or vice versa), looking
            # like a full-field jump while the specimen was stationary.
            # Snap only the drawing; measured displacement/overlap stay intact.
            drawn_dx = 0. if abs(dx*width) < 2 else dx
            drawn_dy = 0. if abs(dy*height) < 2 else dy
            # Old field boundary follows the image content. Clip individual
            # edges to the actual image; never draw in outside-image padding.
            for ex in (drawn_dx*width, (1+drawn_dx)*width):
                if 0 <= ex <= width:
                    top, bottom = max(0, drawn_dy*height), min(height, (1+drawn_dy)*height)
                    if bottom > top:
                        self.canvas.create_line(x+ex, y+top, x+ex, y+bottom, fill=color,
                                                width=2, dash=(6, 4), tags='motion_boundary')
            for ey in (drawn_dy*height, (1+drawn_dy)*height):
                if 0 <= ey <= height:
                    left, right = max(0, drawn_dx*width), min(width, (1+drawn_dx)*width)
                    if right > left:
                        self.canvas.create_line(x+left, y+ey, x+right, y+ey, fill=color,
                                                width=2, dash=(6, 4), tags='motion_boundary')
            h, w = self.image.shape[:2]
            text = '快速估计 · 相对%s\n画面内容%s %.0f、%s %.0f px · 估计重叠 %.0f%%' % (
                result['source'], '右' if dx >= 0 else '左', abs(dx)*w,
                '下' if dy >= 0 else '上', abs(dy)*h, 100*result['overlap'])
            if result['overlap'] < .05:
                text += '\n已接近／移出参考框，估计重叠低于 5%'
            if result.get('approximate'):
                text += '\n快速位移为近似估计；虚线仅指示大致位置'
            if time.monotonic() < self.motion_reference_notice_until:
                text += '\n参考已切换至%s，位移从该照片重新计算' % result['source']
            # Inset remains useful even when the whole old boundary is outside.
            left, top = min(0., -dx), min(0., -dy)
            right, bottom = max(1., 1-dx), max(1., 1-dy)
            scale = min(116/(right-left), 70/(bottom-top))
            ix, iy = x+width-132, y+height-97
            self.canvas.create_rectangle(ix-4, iy-4, ix+124, iy+88, fill='#161621', outline='#777777', tags='motion_inset')
            for bx, by, outline in ((0., 0., color), (-dx, -dy, '#eeeeee')):
                self.canvas.create_rectangle(ix+(bx-left)*scale, iy+(by-top)*scale,
                    ix+(bx+1-left)*scale, iy+(by+1-top)*scale, outline=outline, width=2, tags='motion_inset')
            self.canvas.create_text(ix, iy+75, text='橙：参考　白：当前', fill='white', anchor='nw',
                                    font=('Microsoft YaHei UI', 8), tags='motion_inset')
        box = self.canvas.create_text(x+9, y+9, text=text+'\n累计光流可能漂移；非拼接结果', anchor='nw',
                                      fill=color, font=('Microsoft YaHei UI', 9),
                                      width=max(160, width-20), tags='motion_text')
        bounds = self.canvas.bbox(box)
        if bounds:
            background = self.canvas.create_rectangle(*bounds, fill='#161621', outline='', tags='motion_text_background')
            self.canvas.tag_lower(background, box)

    def zoom(self, event):
        if self.image is not None:
            self.render(self.scale * (1.25 if event.delta > 0 else .8))


class CameraWindow:
    def __init__(self, app, centering=None, detail='50x'):
        """centering: None for the capture window; 'target' (centre the flake before the next objective) or 'return'
        (back to the recorded view) for the alignment-only window, which never photographs."""
        self.app, self.project = app, app.project
        self.replay = self.project.data.get('offline_replay')
        self.replay_clips = []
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
        self.preview_timer = None
        self.preview_suspended = False
        self.preview_sample = None
        self.preview_boxes = []
        self.last_control_stamp = None
        self.focus_due = 0.
        self.preview_stats = dict(frames=0, started=time.monotonic(), last=None, max_gap_ms=0., draw_ms=0., frame_age_ms=0.)
        self.last_stamp = None
        self.capture_error = None
        self.captured = False
        self.pending_path = None
        self.saving = False
        self.close_requested = False
        self.queued_views = {}
        self.pipeline = self.project.data.get('acquisition_style') in ('panorama', 'interleaved')
        self.attempt_view = None
        self.shot_view = None
        self.receipt_record = None
        self.observation = None
        self.candidates = []
        self.ignored_candidates = False
        self.gate = StabilityGate(self.project.data.get('auto_capture_delay_seconds', 0.))
        self.debug_key = None
        self.motion_debug_state = None
        self.focus, self.focus_reading, self.gate_note = FocusMeter(), None, None
        self.title_base = ('实时对位 · ' if centering else '实时相机 · ') + self.context['objective']
        if self.replay:
            from .replaycamera import load_manifest
            from .project import checksum
            self.replay_manifest = self.project.asset(self.replay['manifest'])
            if checksum(self.replay_manifest) != self.replay['manifest_sha256']:
                raise ValueError('回放清单已变化，请用原始素材创建新的离线项目以保留来源记录。')
            self.replay_clips = [clip for clip in load_manifest(self.replay_manifest, probe=False)['clips']
                                 if clip['objective'] == self.context['objective']]
            if not self.replay_clips:
                raise ValueError('回放没有 %s 片段，不能用其他倍率替代。' % self.context['objective'])
            self.title_base = '离线回放 · ' + ('合成测试 · ' if self.replay['synthetic'] else '录制素材 · ') + self.title_base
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
                      ('\n确认物镜后稳定自动抓拍；原图写入完成后可继续移动。后台候选可稍后选择，不必逐个检查。' if self.pipeline else
                       '\n确认物镜后，画面稳定将自动抓拍。红框请停留检查，绿框可移动；黄色候选请先检查再切物镜。'),
                      padding=(12, 0, 12, 8)).pack(fill='x')
            if self.pipeline:
                ttk.Label(self.window, text='流水采集：原图保存后变黄，可继续移动；黄框“待拼接”表示后台尚未完成，绿框才表示定位成功。',
                          padding=(12, 0, 12, 4)).pack(fill='x')
        self.scale_status = tk.StringVar()
        ttk.Label(self.window, textvariable=self.scale_status, padding=(12, 0, 12, 4)).pack(fill='x')
        # Reserve the decision controls before giving remaining space to the live image.
        self.controls = ttk.Frame(self.window)
        self.controls.pack(side='bottom', fill='x')
        if self.replay:
            self.window.minsize(800, 680)
            ttk.Label(self.window, text='离线验收：以下物镜/移动操作为练习，不连接显微镜；回放不代表实际采集或科学验证。',
                      foreground='#9c5200', padding=(12, 0, 12, 6)).pack(fill='x')
            row = ttk.Frame(self.controls, padding=(12, 4))
            row.pack(fill='x')
            self.replay_clip = tk.StringVar(value=self.replay_clips[0]['name'])
            chooser = ttk.Combobox(row, textvariable=self.replay_clip,
                                   values=[clip['name'] for clip in self.replay_clips], state='readonly', width=33)
            chooser.pack(side='left')
            chooser.bind('<<ComboboxSelected>>', self.change_replay_clip)
            self.replay_pause = ttk.Button(row, text='暂停回放', command=self.pause_replay)
            self.replay_pause.pack(side='left', padx=8)
            self.replay_position = tk.StringVar()
            ttk.Label(row, textvariable=self.replay_position).pack(side='left')
        if centering or self.context['mode'] == 'explore':
            self.nav = NavigationPanel(self.window, app, self.context['objective'], goal_kind=centering or 'auto',
                                       detail=detail)
            self.nav.pack(side='right', fill='y', padx=(0, 8))
        self.border = tk.Frame(self.window, highlightthickness=5, highlightbackground=COLORS['red'])
        self.border.pack(fill='both', expand=True, padx=12)
        self.pane = LivePhotoPane(self.border, motion_reset=self.reset_motion_reference)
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
            ttk.Checkbutton(self.controls, text='连续两帧变化低于阈值后自动抓拍（保留手动重拍）',
                            variable=self.auto_capture).pack(anchor='w', padx=12)
            row = ttk.Frame(self.controls)
            row.pack(anchor='w', padx=12)
            ttk.Label(row, text='额外等待（秒）').pack(side='left')
            self.capture_delay = tk.StringVar(value='%g' % self.gate.seconds)
            delay_entry = ttk.Entry(row, textvariable=self.capture_delay, width=7)
            delay_entry.pack(side='left', padx=6)
            delay_entry.bind('<Return>', self.apply_capture_delay)
            ttk.Button(row, text='应用', command=self.apply_capture_delay).pack(side='left')
            ttk.Label(row, text='0 = 两帧达标即拍；修改后点击应用').pack(side='left', padx=6)
        self.overlap_gate = tk.BooleanVar(value=True)
        if self.nav is not None and not centering:
            ttk.Checkbutton(self.controls, text='自动抓拍要求至少 5% 重叠、且有新增面积（开新区域请手动抓拍）',
                            variable=self.overlap_gate).pack(anchor='w', padx=12)
        self.settings_window = tk.Toplevel(self.window)
        self.settings_window.withdraw()
        self.settings_window.title('相机设置 · 曝光与颜色')
        self.settings_window.protocol('WM_DELETE_WINDOW', self.hide_settings)
        self.settings_window.bind('<Escape>', lambda e: self.hide_settings())
        self.settings = ttk.Frame(self.settings_window, padding=12)
        self.settings.pack(fill='both', expand=True)
        config = dict(DEFAULT_CAMERA, **self.project.data.get('live_camera', {}))
        self.index = tk.StringVar(value=str(config['index']))
        self.mode = tk.StringVar(value=next((label for label, values in MODES.items()
            if values == (config['width'], config['height'], config['fps'], config['fourcc'])), next(iter(MODES))))
        self.applied_connection = (self.index.get(), self.mode.get())
        connection = ttk.Frame(self.settings)
        connection.pack(fill='x')
        ttk.Label(connection, text='设备编号（A5 默认 0）').pack(side='left')
        ttk.Combobox(connection, textvariable=self.index, values=list(range(10)), width=3,
                     state='readonly').pack(side='left', padx=5)
        ttk.Combobox(connection, textvariable=self.mode, values=list(MODES), width=34,
                     state='readonly').pack(side='left')
        ttk.Label(self.settings, text='先调整显微镜照明，再调曝光。应用后重新连接，并重新确认物镜、照明和对焦。\n'
                  '曝光/增益为驱动单位，不是毫秒；范围取决于驱动。留空数值或选择“不修改”以保留设备设置。',
                  wraplength=590).pack(fill='x', pady=10)
        controls = config.get('controls', {})
        self.applied_controls = deepcopy(controls)
        self.camera_auto = {}
        self.camera_values = {}
        for auto, name, label in (('auto_exposure', 'exposure', '曝光'),
                                  ('auto_white_balance', 'white_balance', '白平衡色温 (K)')):
            row = ttk.Frame(self.settings)
            row.pack(fill='x', pady=4)
            ttk.Label(row, text=label, width=20).pack(side='left')
            mode = tk.StringVar(value=('自动' if controls[auto] else '手动') if auto in controls else '不修改')
            self.camera_auto[auto] = mode
            ttk.Combobox(row, textvariable=mode, values=('不修改', '自动', '手动'),
                         state='readonly', width=9).pack(side='left')
            value = tk.StringVar(value=str(controls.get(name, '')))
            self.camera_values[name] = value
            ttk.Entry(row, textvariable=value, width=12).pack(side='left', padx=8)
        row = ttk.Frame(self.settings)
        row.pack(fill='x', pady=4)
        ttk.Label(row, text='增益（驱动单位）', width=20).pack(side='left')
        self.camera_values['gain'] = tk.StringVar(value=str(controls.get('gain', '')))
        ttk.Entry(row, textvariable=self.camera_values['gain'], width=12).pack(side='left')
        self.control_status = tk.StringVar(value='连接后显示驱动回读；0 不代表支持该参数。')
        ttk.Label(self.settings, textvariable=self.control_status, wraplength=590).pack(fill='x', pady=10)
        row = ttk.Frame(self.settings)
        row.pack(fill='x')
        ttk.Button(row, text='返回取景', command=self.hide_settings).pack(side='left')
        ttk.Button(row, text='应用并重新连接', command=self.apply_settings,
                   style='Accent.TButton').pack(side='right')
        footer = self.footer = ttk.Frame(self.controls, padding=12)
        footer.pack(fill='x')
        ttk.Button(footer, text='取消／返回', command=self.close).pack(side='left')
        ttk.Button(footer, text='从头重播' if self.replay else '重试连接', command=self.restart).pack(side='left', padx=8)
        if not self.replay:
            ttk.Button(footer, text='相机设置…', command=self.toggle_settings).pack(side='left')
        self.skip_button = ttk.Button(self.controls, text='暂不选目标，继续取景／手动居中', command=self.skip_candidates)
        self.primary = ttk.Button(footer, text=('已居中，记录位置 →' if centering == 'target' else '已回到原位 →')
                                  if centering else '手动抓拍／重拍 →', style='Accent.TButton',
                                  command=self.primary_action, state='disabled')
        self.primary.pack(side='right')
        if self.pipeline and not centering:
            ttk.Button(footer, text='查看后台候选／切到 50× →', command=self.close).pack(side='right', padx=8)
        self.window.grab_set()
        self.pane_focus()
        recorder = app.debug_recorder()
        if recorder is not None:
            self.log_open(recorder)
        self.motion = MotionWorker()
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
        if self.pipeline and self.queued_views:
            return True, ''  # Queue the view; actual map placement is still pending, never green.
        if self.nav is None or not self.overlap_gate.get() or self.centering:
            return True, ''
        return self.nav.gate(self.gate.since)

    def apply_capture_delay(self, event=None):
        try:
            seconds = capture_delay(self.capture_delay.get())
        except ValueError as exc:
            self.status.set(str(exc))
            return 'break'
        self.gate.seconds = seconds
        self.gate.reset()
        self.app.project.data['auto_capture_delay_seconds'] = seconds
        self.app.save_capture_state()
        self.status.set('抓拍额外等待已设为 %g 秒；重新比较连续两帧。' % seconds)
        return 'break' if event is not None else None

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
        now = time.monotonic()
        if now < self.focus_due:
            return
        self.focus_due = now + .25
        self.focus_reading = self.focus.observe(frame, time.monotonic())
        self.focus_text.set(FocusMeter.text(self.focus_reading))

    def debug_view(self, frame, current):
        """Debug only: stability numbers about twice a second; keep the frame on every state change and every 2 s."""
        recorder = self.app.debug_recorder()
        self.motion.set_recorder(recorder)
        if recorder is None:
            return
        motion = self.motion.latest(time.monotonic())
        if motion is not None:
            motion_state = (motion['valid'], motion.get('reason'), motion['reference_stamp'], motion.get('recoveries'))
            if motion_state != self.motion_debug_state:
                self.motion_debug_state = motion_state
                recorder.event('fast_motion_transition', **motion)
        state = (getattr(self, 'feedback_color', None), self.nav.guidance['state'] if self.nav is not None else None)
        if recorder.due('view', .5):
            recorder.event('view', window='centering' if self.centering else 'capture', color=state[0], nav=state[1],
                           confirmed=self.confirmed.get(), auto_capture=self.auto_capture.get(),
                           holding=self.holding(), pending=bool(self.pending_path),
                           stable_for=None if self.gate.since is None else round(time.monotonic() - self.gate.since, 2),
                           metrics=view_metrics(self.gate.anchor, current), status=self.status.get(),
                           focus=self.focus_reading, overlap=self.nav.hint if self.nav is not None else None,
                           overlap_gate=self.overlap_gate.get())
        if recorder.due('preview_performance', 2.):
            stats = self.preview_stats
            elapsed = max(.001, time.monotonic()-stats['started'])
            recorder.event('preview_performance', displayed_fps=max(0, stats['frames']-1)/elapsed,
                           frames=stats['frames'], max_gap_ms=stats['max_gap_ms'],
                           draw_ms=stats['draw_ms'], decoded_frame_age_ms=stats['frame_age_ms'],
                           note='decoded frame age, not sensor-to-screen latency')
            motion = self.motion.latest(time.monotonic())
            if motion is not None:
                recorder.event('fast_motion', **motion)
        if state != self.debug_key:
            self.debug_key = state
            recorder.frame(frame, 'state_%s_%s' % state, color=state[0], nav=state[1])
        elif recorder.due('periodic_frame', 2.0):
            recorder.frame(frame, 'periodic', color=state[0], nav=state[1])

    def toggle_settings(self):
        if self.pending_path or self.saving:
            self.status.set('照片正在保存和分析，请完成后再修改相机设置。')
            return
        self.confirmed.set(False)
        self.preview_suspended = True
        self.gate.reset()
        self.window.grab_release()
        self.window.withdraw()
        self.settings_window.deiconify()
        self.settings_window.grab_set()

    def pause_replay(self):
        if self.camera:
            self.camera.toggle_pause()
            self.motion.reset()
            self.pane.motion = None
            self.gate.reset()
            self.replay_pause.configure(text='继续回放' if self.camera.paused.is_set() else '暂停回放')

    def reset_motion_reference(self):
        sample = self.preview_sample
        if sample is not None and time.monotonic()-sample[1] <= .5:
            self.motion.reset(sample[0], sample[1], '手动参考视野')
            self.pane.motion = None
            self.log('motion_reference_reset', source='operator', frame_stamp=sample[1])

    def change_replay_clip(self, event=None):
        if self.pending_path or self.app.busy:
            if self.camera:
                self.replay_clip.set(self.camera.config['clip']['name'])
            self.status.set('照片正在处理，请完成后再切换回放片段。')
            return
        self.restart()

    def hide_settings(self):
        self.preview_suspended = False
        self.motion.reset()
        self.settings_window.grab_release()
        self.settings_window.withdraw()
        self.window.deiconify()
        self.window.grab_set()
        self.pane_focus()

    def requested_controls(self):
        controls = {}
        for auto, name in (('auto_exposure', 'exposure'), ('auto_white_balance', 'white_balance')):
            mode = self.camera_auto[auto].get()
            if mode != '不修改':
                controls[auto] = mode == '自动'
            value = self.camera_values[name].get().strip()
            if mode == '手动' and value:
                controls[name] = value
        gain = self.camera_values['gain'].get().strip()
        if gain:
            controls['gain'] = gain
        return validate_controls(controls)

    def apply_settings(self):
        try:
            controls = self.requested_controls()
        except ValueError as exc:
            self.control_status.set(str(exc))
            return
        self.applied_controls = controls
        self.applied_connection = (self.index.get(), self.mode.get())
        self.confirmed.set(False)
        self.shot_view = None  # Prior overlays/readiness cannot describe newly exposed pixels.
        self.last_control_metadata = None
        self.hide_settings()
        self.restart()

    def show_control_report(self):
        metadata = self.camera.metadata
        if metadata is None or metadata is getattr(self, 'last_control_metadata', None):
            return
        self.last_control_metadata = metadata
        labels = {'accepted': '驱动接受且回读一致', 'rejected': '驱动拒绝/不支持',
                  'mismatch': '回读与请求不一致', 'unreadable': '无法回读',
                  'backend_unsupported': '当前后端不支持', 'error': '驱动错误'}
        report = metadata.get('control_report', {})
        names = dict(auto_exposure='自动曝光', exposure='曝光', gain='增益',
                     auto_white_balance='自动白平衡', white_balance='白平衡色温')
        lines = ['%s: %s（回读 %s）' % (names[name], labels[item['status']], item.get('readback', '未知'))
                 for name, item in report.items()]
        self.control_status.set('连接时回读（不保证画质；自动模式会继续变化）：\n' +
                                ('\n'.join(lines) if lines else str(metadata.get('connection_properties', {}))))
        self.log('camera_controls', report=report, connection_properties=metadata.get('connection_properties'))

    def restart(self):
        if self.pending_path or self.saving:
            self.status.set('照片正在处理，请完成后再重连或重播。')
            return
        self.confirmed.set(False)
        self.motion.reset()
        self.pane.motion = None
        if self.preview_timer is not None:
            self.window.after_cancel(self.preview_timer)
            self.preview_timer = None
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
        self.last_control_stamp = None
        self.preview_boxes = []
        self.focus_due = 0.
        self.preview_sample = None
        self.preview_stats = dict(frames=0, started=time.monotonic(), last=None, max_gap_ms=0., draw_ms=0., frame_age_ms=0.)
        self.capture_error = None
        if self.replay:
            self.shot_view = None
        self.gate.reset()
        self.primary.configure(state='disabled')
        try:
            if self.replay:
                from .replaycamera import ReplayCamera
                clip = next(c for c in self.replay_clips if c['name'] == self.replay_clip.get())
                self.camera = ReplayCamera(self.replay_manifest, clip, self.replay['synthetic'])
                self.replay_pause.configure(text='暂停回放')
            else:
                index, mode = self.applied_connection
                w, h, fps, fourcc = MODES[mode]
                self.camera = LiveCamera(dict(index=int(index), width=w, height=h, fps=fps, fourcc=fourcc,
                                              controls=self.applied_controls))
            self.last_control_metadata = None
            from .calibration import calibrated_settings
            scale = calibrated_settings(self.project, Settings(**self.context.get('settings',
                                        dict(objective=self.context['objective']))),
                                        self.camera.config['width'], self.camera.config['height']).pixel_um
            self.scale_status.set(('像素标定：%.6g µm/px · %s · %d×%d 原图' %
                                   (scale, self.context['objective'], self.camera.config['width'], self.camera.config['height']))
                                  if scale else '当前倍率／分辨率未标定：不使用 µm 尺度。')
            self.camera.start()
            self.log('camera_start', config=self.camera.config)
            self.status.set('正在加载离线回放…可以取消。' if self.replay else '正在连接相机…请等待第一帧；可以取消。')
            self.poll()
            if self.camera is not None:
                self.preview_timer = self.window.after(0, self.preview)
        except (ValueError, OSError, cv2.error) as exc:
            self.fail(exc)

    def fail(self, error):
        if self.timer is not None:
            self.window.after_cancel(self.timer)
            self.timer = None
        if self.preview_timer is not None:
            self.window.after_cancel(self.preview_timer)
            self.preview_timer = None
        self.primary.configure(state='disabled')
        self.log('camera_error', error=str(error))
        self.pane.title.set('相机连接失败 · 上次画面仅供参考，不可拍照')
        self.feedback('red', str(error) + ' 可重试、更改相机设置，或返回选择备用照片来源。')
        if self.camera:
            self.camera.close()
            self.camera = None

    def preview(self):
        """Show only the newest frame; never wait for focus, navigation or capture receipts."""
        self.preview_timer = None
        if self.closed or self.camera is None:
            return
        started = time.monotonic()
        try:
            if not self.preview_suspended:
                sample = self.camera.latest()
                self.preview_sample = sample
                if sample is not None and sample[1] != self.last_stamp:
                    frame, stamp = sample
                    self.motion.submit(frame, stamp)
                    self.pane.motion = self.motion.latest(time.monotonic())
                    self.pane.load(self.with_arrow(frame), 'live', '实时画面 · 候选待检查 · 右键拖动',
                                   boxes=self.preview_boxes, seed=(frame.shape[1]/2, frame.shape[0]/2))
                    self.last_stamp = stamp
                    stats = self.preview_stats
                    now = time.monotonic()
                    if not stats['frames']:
                        stats['started'] = now
                    stats['frames'] += 1
                    if stats['last'] is not None:
                        stats['max_gap_ms'] = max(stats['max_gap_ms'], 1000*(now-stats['last']))
                    stats.update(last=now, draw_ms=1000*(now-started), frame_age_ms=max(0., 1000*(now-stamp)))
        except (ValueError, OSError, cv2.error) as exc:
            self.fail(exc)
            return
        self.preview_timer = self.window.after(max(1, round(1000/PREVIEW_HZ-1000*(time.monotonic()-started))), self.preview)

    def poll(self):
        started = time.monotonic()
        self.timer = None
        if self.closed or self.camera is None:
            return
        if self.app.project is None or self.app.project.path != self.project.path or (
                not self.centering and (not self.app.running or self.app.paused)):
            self.close()
            return
        title = self.title_base + (' · 调试中' if self.app.debug_var.get() else '')
        if self.window.title() != title:
            self.window.title(title)
        try:
            sample = self.preview_sample
            if sample is not None and time.monotonic()-sample[1] > 1:
                sample = None
            if self.replay:
                self.replay_position.set('%.1f / %.1f 秒' % (self.camera.position.value, self.camera.config['clip']['duration']))
            else:
                self.show_control_report()
            if self.centering:
                self.centering_step(sample)
                if self.replay and sample is None:
                    self.feedback('red', '离线回放已暂停或结束，当前帧不能记录位置。可继续回放或从头重播。')
                self.timer = self.window.after(max(1, 100-int(1000*(time.monotonic()-started))), self.poll)
                return
            self.primary.configure(state='normal' if sample is not None and self.confirmed.get()
                                   and not self.app.busy and not self.pending_path and not self.saving else 'disabled')
            if sample is not None:
                frame, stamp = sample
                if self.nav is not None and self.confirmed.get():
                    self.nav.feed(frame)
                current = thumbnail(frame)
                stable = self.gate.observe(current, time.monotonic(), stamp=stamp)
                unchanged = same_view(self.shot_view, current)
                holding = self.holding()
                boxes = []
                if self.saving:
                    color, text = 'red', '正在保存原图…写入完成前请停留。'
                elif self.capture_error:
                    color, text = 'red', self.capture_error
                elif self.pipeline and self.queued_views and self.receipt_record is None and unchanged:
                    color, text = 'yellow', '原图已保存，后台待拼接/识别 %d 张；可继续移动，重叠门槛为 5%%。' % len(self.queued_views)
                elif self.pending_path:
                    color, text = ('yellow', '照片已写入，正在识别和重叠定位。') if unchanged else (
                        'red', '当前视野已变化；上一张照片已保存，仍在后台处理。当前视野尚未抓拍。')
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
                                           '当前视野尚未抓拍。确认物镜后，连续两帧变化低于阈值即可抓拍。')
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
                if stamp != self.last_control_stamp:
                    if self.nav is not None:
                        boxes = boxes + self.nav.refresh(frame.shape)
                    self.preview_boxes = boxes
                    self.last_control_stamp = stamp
                    self.update_focus(frame)
                if (self.auto_capture.get() and self.confirmed.get() and stable and not holding
                        and not self.app.busy and not self.pending_path and not self.saving and not self.capture_error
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
            if self.replay and sample is None:
                ended = self.camera.ended.is_set()
                text = ('回放结束，末帧不可再抓拍。可从头重播或选择另一片段。' if ended else
                        '回放已暂停，不提供可抓拍的新帧。点击继续回放。' if self.camera.paused.is_set() else
                        '正在加载离线回放…可以取消。')
                if self.pending_path:
                    text += ' 已保存照片仍在处理，请等待。'
                self.feedback('red', text)
                self.primary.configure(state='normal' if self.holding() and self.confirmed.get()
                                       and not self.pending_path and not self.app.busy else 'disabled')
        except (ValueError, OSError, cv2.error) as exc:
            self.fail(exc)
            return
        self.timer = self.window.after(max(1, 100-int(1000*(time.monotonic()-started))), self.poll)

    def capture(self, automatic=False):
        if self.centering or self.closed or self.pending_path or self.saving or not self.confirmed.get() or self.app.busy or not self.camera:
            return
        try:
            if self.app.project.path != self.project.path or self.app.inbox is not self.inbox:
                raise ValueError('采集项目或来源已改变，请返回重新打开相机')
            context = self.app.context()
            # New live captures use the requested 5% overlap, including old
            # projects whose saved camera profile still contains the former 12%.
            context['settings']['min_overlap'] = Settings().min_overlap
            if (not self.app.running or self.app.paused or
                    any(context.get(k) != self.context.get(k) for k in
                        ('sample_group', 'objective', 'exploration_objective', 'target_id', 'mode'))):
                raise ValueError('采集已暂停或样品/倍率/目标已改变，请返回重新确认')
            sample = self.camera.latest()
            if sample is None:
                raise ValueError('没有新鲜的相机画面，请等待或重新连接')
            from .calibration import calibrated_capture_context
            context = calibrated_capture_context(self.project, context, sample[0].shape[1], sample[0].shape[0])
            self.attempt_view = self.shot_view = thumbnail(sample[0])
            self.receipt_record, self.candidates = None, []
            self.ignored_candidates = False
            metadata = dict(self.camera.metadata, trigger='stable_auto' if automatic else 'operator',
                            stability_seconds=self.gate.seconds if automatic else None)
            context, metadata = deepcopy(context), deepcopy(metadata)
            self.saving = True
            inbox = self.inbox
            def save():
                result = dict(receiver=self, inbox=inbox, frame=sample[0], frame_stamp=sample[1])
                try:
                    result['entry'] = queue_snapshot(inbox, sample[0], context, metadata, register=False)
                except Exception as exc:
                    result['error'] = str(exc)
                self.app.events.put(('live_snapshot', result))
            threading.Thread(target=save, daemon=True).start()
            self.capture_error = None
            self.feedback('red', '正在保存原图…')
            self.primary.configure(state='disabled')
        except (ValueError, OSError, cv2.error) as exc:
            self.capture_error = '未完成：' + str(exc)
            self.auto_capture.set(False)
            self.feedback('red', self.capture_error)

    def snapshot_saved(self, result):
        self.saving = False
        if 'error' in result:
            self.capture_error = '原图保存失败：' + result['error']
            if not self.closed:
                self.feedback('red', self.capture_error)
            if self.close_requested:
                self.close()
            return
        entry = result['entry']
        inbox = result['inbox']
        inbox.entries[entry['path']] = entry
        self.captured = True
        # Anchor to the actual saved pixels/time, not the later save callback's live view.
        self.motion.reset(result['frame'], result['frame_stamp'], '上次已保存照片')
        self.pane.motion = None
        self.log('motion_reference_reset', source='saved_photo', frame_stamp=result['frame_stamp'], path=entry['path'])
        self.queued_views[entry['path']] = self.shot_view
        if not self.pipeline:
            self.pending_path = entry['path']
        context = entry['context']
        metadata = context['camera']
        automatic = metadata['trigger'] == 'stable_auto'
        if self.app.project is not None and self.app.project.path == self.project.path and self.app.inbox is inbox:
            recorder = self.log('capture', path=entry['path'], automatic=automatic, context=context, metadata=metadata,
                                stable_for=self.gate.seconds if automatic else None,
                                view=view_metrics(self.gate.anchor, self.attempt_view))
            if recorder is not None:
                recorder.frame(result['frame'], 'capture_%s' % ('auto' if automatic else 'manual'), path=entry['path'])
            if not self.replay and self.camera:
                self.app.project.data['live_camera'] = dict(self.camera.config)
            self.app.checkpoint_queue()
            self.app.log_run('已拍照：' + entry['path'] + '；等待现有采集流程导入和识别。')
        if not self.closed:
            self.feedback('yellow', '原图已保存，可继续移动；拼接/识别在后台排队。' if self.pipeline else
                          '已抓拍，后台正在识别和重叠定位。')
        if self.close_requested:
            self.close()

    def feedback(self, color, text):
        self.feedback_color = color
        self.border.configure(highlightbackground=COLORS[color], highlightcolor=COLORS[color])
        self.status.set({'red': '红框 · ', 'green': '绿框 · ', 'yellow': '黄框 · '}[color] + text)

    def holding(self):
        if self.pipeline and self.context['mode'] == 'explore':
            return False  # A shortlist is optional review, never a requirement to inspect every flake.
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
        if stamp != self.last_control_stamp:
            self.preview_boxes = boxes
            self.last_control_stamp = stamp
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
        anchor = self.queued_views.pop(entry['path'], None)
        if self.closed or (not self.pipeline and self.pending_path != entry['path']):
            return
        if self.pipeline:
            if anchor is None or self.camera is None:
                return
            sample = self.camera.latest()
            failed_latest = (not imported.get('duplicate') and anchor is self.shot_view and
                             self.app.project.image(imported['image_id']).get('capture_analysis_error'))
            if (sample is None or not same_view(anchor, thumbnail(sample[0]))) and not failed_latest:
                if self.nav:
                    self.nav.map_changed()
                return  # Old receipts must not paint boxes/green on a newer field.
            self.shot_view = anchor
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
            recorder.event('project_snapshot_deferred', reason='keep live preview responsive')
        self.observation = imported.get('map_observation')
        from .shortlist import for_record
        self.candidates = deepcopy(for_record(self.app.project, self.receipt_record))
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
        self.queued_views.pop(entry['path'], None)
        if not self.closed and self.pending_path == entry['path']:
            self.pending_path = None
            self.log('capture_failed', path=entry['path'], error=str(error))
            self.capture_error = '抓拍处理未完成：' + str(error) + '。原图保留，请检查后手动重拍。'
            self.feedback('red', self.capture_error)

    def close(self):
        if self.closed:
            return
        if self.saving:
            self.close_requested = True
            self.status.set('正在写入原图，请稍候再返回。')
            return
        self.closed = True
        self.motion.close()
        recorder = self.log('window_close', captured=self.captured)
        if recorder is not None:
            recorder.write_summary()
        if self.timer:
            self.window.after_cancel(self.timer)
        if self.preview_timer is not None:
            self.window.after_cancel(self.preview_timer)
            self.preview_timer = None
        if self.camera:
            self.camera.close()
        if self.nav is not None:
            self.nav.close()
        self.window.grab_release()
        self.window.destroy()
        try:
            self.app.finish_live_capture()
        except (ValueError, OSError) as exc:
            self.app.status.set('项目检查点未完成，原图和恢复记录仍保留：' + str(exc))
        if self.replay and self.app.project is not None and self.app.project.path == self.project.path:
            from .replayreport import write_report
            try:
                write_report(self.app.project)
            except OSError as exc:
                self.app.status.set('离线验收记录未写入：' + str(exc))
        if getattr(self.app, 'camera_window', None) is self:
            self.app.camera_window = None
        if not self.centering and not self.captured and self.app.project is self.project and self.app.running:
            self.app.pause_run()
