"""One decision at a time, shared by real acquisition and the synthetic tutorial."""
from copy import deepcopy
import threading
import tkinter as tk
from tkinter import filedialog, ttk

import cv2

from . import crossscale
from .acquisition import review_capture
from .images import read_image
from .objectives import checklist


class GuidedSession:
    def __init__(self, app):
        self.app = app
        self.project_path = app.project.path
        self.replay = bool(app.project.data.get('offline_replay'))
        self.demo = bool(app.project.data.get('simulation')) and not self.replay
        self.closed, self.timer = False, None
        self.stage, self.signature = None, None
        self.selected_photo = None
        self.cross, self.cross_shown = {}, {}         # image id -> position check (None while it runs) / the one shown
        # where the low-magnification view was when the flake was picked; kept in the project, so closing this window
        # (or the program) mid-capture still returns there
        saved = app.project.data.get('return_view') if app.active_target else None
        self.return_view = dict(saved) if isinstance(saved, dict) and 'image_id' in saved else None
        self.exported = None
        self.window = tk.Toplevel(app.root)
        self.window.title('Flake Finder · ' + ('离线回放验收' if self.replay else '演示引导' if self.demo else '逐步采集'))
        self.window.geometry('960x740')
        self.window.minsize(760, 640)
        self.window.transient(app.root)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        self.window.bind('<Escape>', lambda e: self.close())
        self.title = tk.StringVar()
        self.hint = tk.StringVar()
        self.notice = tk.StringVar()
        ttk.Label(self.window, textvariable=self.title, padding=(20, 12),
                  font=('Microsoft YaHei UI', 17, 'bold')).pack(fill='x')
        ttk.Label(self.window, textvariable=self.hint, wraplength=700,
                  padding=(20, 0, 20, 10), justify='left').pack(fill='x')
        self.body = ttk.Frame(self.window, padding=(20, 0))
        self.body.pack(fill='both', expand=True)
        ttk.Label(self.window, textvariable=self.notice, wraplength=700,
                  padding=(20, 8)).pack(fill='x')
        footer = ttk.Frame(self.window, padding=(20, 0, 20, 14))
        footer.pack(fill='x')
        self.secondary = ttk.Frame(footer)
        self.secondary.pack(fill='x', pady=(0, 8))
        action_row = ttk.Frame(footer)
        action_row.pack(fill='x')
        self.watch_button = ttk.Button(action_row, text='暂停接收照片', command=self.toggle_watch)
        # A visible focus ring and a single primary action in every step.
        self.spotlight = tk.Frame(action_row, highlightthickness=3, highlightbackground='#b88a00', bd=0)
        self.spotlight.pack(side='right')
        self.primary = ttk.Button(self.spotlight, style='Accent.TButton', command=self.act)
        self.primary.pack(padx=3, pady=3)
        self.window.bind('<Return>', self.enter)
        self.window.grab_set()
        self.go('intro' if self.demo else 'lens' if app.active_target else 'explore' if app.running else 'setup')
        self.timer = self.window.after(250, self.poll)

    def enter(self, event):
        # Return in an entry edits/commits that control, never confirms ownership.
        if event.widget.winfo_class() not in ('Entry', 'TEntry', 'Text', 'TCombobox', 'Listbox'):
            if event.widget is self.primary or event.widget is self.window:
                self.act()
                return 'break'

    def button(self, text, action):
        ttk.Button(self.secondary, text=text, command=action).pack(side='left', padx=(0, 8))

    def go(self, stage):
        if self.closed:
            return
        self.stage, self.signature = stage, None
        self.app.debug_event('stage', stage=stage, active_target=self.app.active_target)
        self.notice.set('演示：黄色边框是当前该按的按钮。图片已预先生成；真实使用时由你移动、对焦和拍照。'
                        if self.demo else '黄色边框是当前操作；可关闭此窗口，之后从“继续流程”回来。')
        if self.replay:
            self.notice.set('离线验收：按相同顺序练习物镜确认、抓拍和复核；不连接显微镜，不验证真实画质或层数。')
        for widget in self.body.winfo_children() + self.secondary.winfo_children():
            widget.destroy()
        titles = dict(intro='演示 1 · 从低倍率开始', setup='1 · 设置这次采集', connect='1 · 选择照片来源',
                      explore='2 · 探索并选择 flake', targets='2 · 50× 目标清单（每 cm²）', lens='3 · 原位切换物镜',
                      photo='4 · 检查新照片的归属', quality='5 · 保留照片或重拍',
                      return_low='6 · 返回低倍率继续探索', map='7 · 查看探索地图',
                      results='8 · 保存与导出结果', done='本轮流程完成')
        self.title.set(titles[stage])
        handlers = dict(intro=self.intro, setup=self.setup, connect=self.connect, explore=self.explore,
                        targets=self.targets, lens=self.lens, photo=self.photo, quality=self.quality,
                        return_low=self.return_low, map=self.map_page,
                        results=self.results, done=self.done)
        handlers[stage]()
        self.primary.focus_set()
        if getattr(self, 'fit_pending', None):
            self.window.after_cancel(self.fit_pending)
        self.fit_pending = self.window.after_idle(self.fit_preview)

    def fit_preview(self):
        self.fit_pending = None
        self.window.update_idletasks()
        for name in ('preview_pane', 'reference_pane'):
            pane = getattr(self, name, None)
            if pane is not None and pane.winfo_exists():
                pane.fit()

    def action(self, label, fn, enabled=True):
        self.on_action = fn
        self.primary.configure(text=label, state='normal' if enabled else 'disabled')

    def act(self):
        if self.closed or self.app.busy or str(self.primary.cget('state')) == 'disabled':
            return
        try:
            self.on_action()
        except (ValueError, OSError) as exc:
            self.notice.set('尚未完成：' + str(exc))

    def preview(self):
        from .reviewui import PhotoPane
        self.preview_pane = PhotoPane(self.body)
        self.preview_pane.pack(fill='both', expand=True, pady=5)

    def picture(self, record, roi=None):
        image = read_image(self.app.project.asset(record['file']))
        if roi:
            x, y, w, h = roi
            cv2.rectangle(image, (int(x), int(y)), (int(x+w), int(y+h)), (0, 230, 255), 3)
        self.set_picture(image, record['id'], record['name'])

    def set_picture(self, image, key=None, title='局部地图 · 相对图片位置'):
        self.preview_pane.load(image, key or id(image), title)

    def intro(self):
        self.hint.set('将练习：10× 找 flake → 原位 50× → 确认照片 → 返回 10× → 看地图 → 导出。\n'
                      '不会连接相机，也不会把模拟比例尺、层数或坐标当成实测数据。每一步都由你点击确认。')
        self.preview()
        self.picture(self.app.project.image(self.app.project.data['demo_start_image_id']))
        self.action('开始练习 →', lambda: self.go('explore'))

    def setup(self):
        app = self.app
        self.hint.set('默认使用 graphite / 285 nm、10× 探索和原位 50×。先确认样品，再打开实时相机。\n'
                      '像素尺寸和颜色校准可稍后在完整工作台设置；缺少标定时不会给出可靠层数。')
        self.sample = tk.StringVar(value=app.group.get().strip() or '样品 1')
        self.material = tk.StringVar(value=app.sample_material.get() or 'graphite')
        self.oxide = tk.StringVar(value=app.sample_oxide.get() or '285')
        self.low = tk.StringVar(value=app.explore_lens.get() or '10x')
        for label, variable, choices in [('样品名称', self.sample, None),
                                          ('材料', self.material, ['graphite', 'hbn', 'tmd']),
                                          ('氧化层 / nm', self.oxide, None),
                                          ('探索倍率', self.low, ['5x', '10x'])]:
            row = ttk.Frame(self.body, padding=(0, 7))
            row.pack(fill='x')
            ttk.Label(row, text=label, width=16).pack(side='left')
            control = ttk.Combobox(row, textvariable=variable, values=choices, state='readonly') if choices else ttk.Entry(row, textvariable=variable)
            control.pack(side='left', fill='x', expand=True)
        from . import chipnotes
        saved = chipnotes.get(app.project, self.sample.get()) or chipnotes.previous(app.project, self.sample.get())
        self.chip_notes = {}
        ttk.Label(self.body, text='样品备注（选填，同原版的 Chip notes；会随结果导出为 <样品>_notes.json）').pack(anchor='w', pady=(10, 0))
        for key, label in [('batch', '晶体 / 批次'), ('exfoliation', '剥离（胶带、温度、方法、日期）'), ('notes', '其他备注')]:
            row = ttk.Frame(self.body, padding=(0, 4))
            row.pack(fill='x')
            ttk.Label(row, text=label, width=16).pack(side='left')
            self.chip_notes[key] = tk.StringVar(value=saved.get(key, ''))
            ttk.Entry(row, textvariable=self.chip_notes[key]).pack(side='left', fill='x', expand=True)
        self.action('使用这些设置 →', self.save_setup)
        row = ttk.Frame(self.body, padding=(0, 5))
        row.pack(fill='x')
        ttk.Label(row, text='每张低倍显示上限', width=20).pack(side='left')
        self.candidate_limit = tk.StringVar(value=str(app.project.data.get('candidate_limit', 50)))
        ttk.Spinbox(row, from_=30, to=100, increment=10, textvariable=self.candidate_limit, width=6).pack(side='left')
        ttk.Label(row, text='默认 50，只需检查感兴趣的一部分').pack(side='left', padx=8)
        from . import targetlist
        row = ttk.Frame(self.body, padding=(0, 5))
        row.pack(fill='x')
        ttk.Label(row, text='每 cm² 的 50× 目标数', width=20).pack(side='left')
        self.target_density = tk.StringVar(value='%g' % targetlist.density(app.project))
        ttk.Spinbox(row, from_=targetlist.DENSITY_MIN, to=targetlist.DENSITY_MAX, increment=10,
                    textvariable=self.target_density, width=6).pack(side='left')
        ttk.Label(row, text='30–100，默认 50；低倍扫完后按覆盖面积给出 50× 目标清单（原版 targets per cm²）').pack(side='left', padx=8)

    def save_setup(self):
        from .screening import set_sample_info
        from .objectives import set_plan
        app = self.app
        if not self.sample.get().strip():
            raise ValueError('请填写样品名称')
        limit = int(self.candidate_limit.get())
        if not 30 <= limit <= 100:
            raise ValueError('每张低倍候选上限应为 30–100')
        app.project.data['candidate_limit'] = limit
        from . import targetlist
        targetlist.set_density(app.project, self.target_density.get())
        set_sample_info(app.project, self.sample.get().strip(), self.material.get(), float(self.oxide.get()),
                        'rhombo' if app.sample_rhombo.get() else 'off')
        from . import chipnotes
        chipnotes.save(app.project, self.sample.get().strip(), {k: v.get() for k, v in self.chip_notes.items()})
        app.group.set(self.sample.get().strip())
        app.sample_material.set(self.material.get())
        app.sample_oxide.delete(0, 'end')
        app.sample_oxide.insert(0, self.oxide.get())
        app.explore_lens.set(self.low.get())
        app.capture_lens.set(self.low.get())
        if app.active_target:
            app.continue_exploring()
        plan = list(app.project.data.get('objective_plan') or [self.low.get(), '50x'])
        if self.low.get() not in plan:
            plan.append(self.low.get())
        set_plan(app.project, plan)
        app.planned_objectives.delete(0, 'end')
        app.planned_objectives.insert(0, ','.join(app.project.data['objective_plan']))
        app.project.save()
        self.go('connect')

    def connect(self):
        self.hint.set('请手动切到 %s；打开实时画面后，手动移动 XY、调 Z 对焦并点击拍照。\n'
                      '关闭 Motic 等占用相机的程序。已有照片和外部相机存图文件夹作为备用来源。' % self.app.explore_lens.get())
        self.source = tk.StringVar(value='live')
        if self.replay:
            self.hint.set('当前是独立离线项目。打开回放取景、练习物镜确认，然后等待稳定抓拍或手动重拍。\n'
                          '每个倍率只使用该倍率的片段；不混入真实相机或照片来源。')
            ttk.Label(self.body, text='离线录像／合成帧 → 同一抓拍和识别流程', padding=20).pack(fill='x')
            self.button('边拼边扫 50× →', lambda: self.start_scan('interleaved'))
            self.action('先扫低倍全景（离线） →', lambda: self.start_scan('panorama'))
            return
        ttk.Radiobutton(self.body, text='实时相机预览与拍照（默认 · Moticam A5）', variable=self.source,
                        value='live').pack(anchor='w', pady=15)
        ttk.Radiobutton(self.body, text='备用：接收外部相机存图文件夹', variable=self.source,
                        value='camera').pack(anchor='w', pady=15)
        ttk.Radiobutton(self.body, text='备用：导入已有照片', variable=self.source,
                        value='files').pack(anchor='w', pady=15)
        self.button('边拼边扫 50× →', lambda: self.start_scan('interleaved'))
        self.action('先扫 %s 全景 →' % self.app.explore_lens.get(), lambda: self.start_scan('panorama'))

    def start_scan(self, style):
        self.app.project.data['acquisition_style'] = style
        self.app.project.save()
        self.connect_source()

    def connect_source(self):
        if self.source.get() == 'live':
            result = self.external(self.app.begin_capture)
            if result is not None and result.captured:
                self.go('explore')
        elif self.source.get() == 'files':
            self.external(self.app.import_photos)
            if self.app.busy or self.app.project.data['images']:
                self.go('explore')
        else:
            self.external(self.app.begin_folder_capture)
            if self.app.running and not self.app.paused:
                self.go('explore')

    def explore(self):
        self.hint.set('低倍抓拍原图保存后即可继续移动，后台排队拼接和识别；重叠门槛为 5%。\n'
                      '复核列表默认显示算法原顺序中的前 50 个候选，只检查你感兴趣的部分。选定后回到对应视野，居中再拍 50×。')
        self.preview()
        self.photo_choice = ttk.Combobox(self.body, state='readonly')
        self.photo_choice.pack(fill='x', pady=4)
        self.photo_choice.bind('<<ComboboxSelected>>', lambda e: self.select_overview())
        self.choices = tk.Listbox(self.body, height=4, exportselection=False)
        self.choices.pack(fill='x', pady=5)
        self.choices.bind('<<ListboxSelect>>', lambda e: self.choose_candidate())
        if not self.demo:
            self.button('备用：导入已有照片…', lambda: self.external(self.app.import_photos))
            if not self.can_live():
                self.button('继续接收文件夹照片…', self.watch)
            self.button('结束本轮 →', lambda: self.go('map'))
            self.button('50× 目标清单（每 cm²）…', lambda: self.go('targets'))
            self.button('先扫低倍全景', lambda: self.scan_more('panorama'))
            self.button('边拼边扫 50×', lambda: self.scan_more('interleaved'))
        self.refresh_explore()

    def scan_more(self, style):
        self.app.project.data['acquisition_style'] = style
        self.app.project.save()
        self.watch()

    def watch(self):
        self.external(self.app.begin_capture if self.can_live() else self.app.begin_folder_capture)
        if self.app.running and not self.app.paused:
            self.notice.set('照片保存后将自动识别；请等待处理完成，再检查候选或确认高倍率照片归属。')

    def can_live(self):
        return not self.demo and self.app.acquisition_source == 'live'

    def refresh_explore(self):
        app = self.app
        records = [r for r in app.project.data['images'] if r['settings']['objective'] in ('5x', '10x')
                   and r.get('sample_group', r.get('source_group', '')) == app.group.get().strip()]
        if self.demo:
            record = app.project.image(app.project.data['demo_start_image_id'])
        else:
            record = next((r for r in records if r['id'] == app.current_id), records[-1] if records else None)
        signature = (record['id'], repr(record.get('detection_proposals', [])), record.get('analysis_pending'),
                     record.get('capture_analysis_error'), len(app.project.data['candidates'])) if record else None
        pipeline = app.project.data.get('acquisition_style') in ('panorama', 'interleaved')
        if signature == self.signature and signature is not None:
            return
        self.signature = signature
        self.overview_rows = records
        self.photo_choice['values'] = [r['name'] for r in records]
        if record and record['id'] in [r['id'] for r in records]:
            self.photo_choice.current([r['id'] for r in records].index(record['id']))
        self.choices.delete(0, 'end')
        self.candidate_options = []
        self.overview_id = record['id'] if record else None
        if record:
            self.overview_id = record['id']
            for target in app.project.data['candidates']:
                if target['image_id'] == record['id']:
                    self.candidate_options.append(('target', target))
                    self.choices.insert('end', target['name']+' · 已保存')
            from .shortlist import for_record
            for proposal in for_record(app.project, record):
                self.candidate_options.append(('proposal', proposal))
                self.choices.insert('end', '候选 %s · 面积 %s px' % (proposal.get('flake_id', proposal.get('candidate_id', '?')), proposal['area_px']))
            self.picture(record)
        if self.candidate_options:
            self.choices.selection_set(0)
            self.choose_candidate()
            self.action('保留选中 flake，原位拍高倍率 →', self.keep)
            if pipeline:
                self.notice.set('本照片列表显示 %d 个候选，保持算法原顺序；只需检查一部分，旧照片目标需先返回并居中。' %
                                sum(kind == 'proposal' for kind, _ in self.candidate_options))
        else:
            if record and record.get('analysis_pending'):
                self.notice.set('原图已保存，拼接和识别在后台进行；可以继续低倍采集，也可切换已完成照片检查目标。')
                self.action('继续低倍取景／抓拍 →', self.watch, self.can_live())
                return
            retake = bool(record and record.get('capture_analysis_error') and self.can_live())
            self.action('检查照明／对焦，重新取景拍照 →' if retake else
                        '识别这张照片中的候选 →' if record else '打开实时相机，拍摄探索照片 →',
                        self.analyze if record and not retake else self.watch, bool(record) or self.can_live())
            if not record:
                self.notice.set('还没有低倍率照片。请打开实时相机，手动移动、对焦后拍照；已有照片可从备用入口导入。')
            else:
                self.notice.set('照片已保存，分析未完成：'+record['capture_analysis_error']+'。请检查照明和对焦后重拍。'
                                if record.get('capture_analysis_error') else
                                '没有可用候选：可重新识别或换视野；识别参数可在完整工作台调整。')

    def targets(self):
        from . import targetlist
        app = self.app
        self.hint.set('低倍率扫完后，按覆盖面积 × 每 cm² 目标数（原版 targets per cm²）从原版 rhombo 筛选里取目标：'
                      '同一个 flake 出现在几张重叠照片里只列一次，默认最大干净区优先（原版顺序），不补足、不另加筛选。\n'
                      '选一个目标：回到它所在的视野并居中，再手动切 50× 拍照；拍完回到这张清单。')
        self.preview()
        row = ttk.Frame(self.body)
        row.pack(fill='x', pady=2)
        ttk.Label(row, text='每 cm²').pack(side='left')
        self.list_density = tk.StringVar(value='%g' % targetlist.density(app.project))
        ttk.Spinbox(row, from_=targetlist.DENSITY_MIN, to=targetlist.DENSITY_MAX, increment=10,
                    textvariable=self.list_density, width=5, command=self.change_targets).pack(side='left', padx=(4, 12))
        ttk.Label(row, text='顺序').pack(side='left')
        names = {'clean': '最大干净区优先（原版）', 'path': '就近（同一张地图内）'}
        self.order_names = names
        self.list_order = tk.StringVar(value=names[targetlist.order(app.project)])
        box = ttk.Combobox(row, textvariable=self.list_order, values=list(names.values()), state='readonly', width=24)
        box.pack(side='left', padx=4)
        box.bind('<<ComboboxSelected>>', lambda e: self.change_targets())
        self.list_summary = tk.StringVar()
        ttk.Label(self.body, textvariable=self.list_summary, wraplength=700, justify='left').pack(fill='x', pady=2)
        self.target_box = tk.Listbox(self.body, height=6, exportselection=False)
        self.target_box.pack(fill='x', pady=4)
        self.target_box.bind('<<ListboxSelect>>', lambda e: self.choose_target())
        self.button('← 回到探索', lambda: self.go('explore'))
        self.button('结束本轮 →', lambda: self.go('map'))
        self.target_items = []
        self.refresh_targets(force=True)

    def change_targets(self):
        from . import targetlist
        try:
            targetlist.set_density(self.app.project, self.list_density.get())
        except ValueError as exc:
            self.notice.set(str(exc))
            return
        reverse = {v: k for k, v in self.order_names.items()}
        targetlist.set_order(self.app.project, reverse.get(self.list_order.get(), 'clean'))
        self.app.project.save()
        self.refresh_targets(force=True)

    def refresh_targets(self, force=False):
        from . import targetlist
        app = self.app
        project = app.project
        signature = (len(project.data['images']), len(project.data['candidates']),
                     len(project.data.get('local_map', {}).get('nodes', {})), targetlist.density(project), targetlist.order(project),
                     sum(len(r.get('detection_proposals') or ()) for r in project.data['images']),
                     sum(1 for r in project.data['images'] if r.get('analysis_pending')))
        if not force and signature == getattr(self, 'targets_signature', None):
            return
        self.targets_signature = signature
        result = targetlist.plan(project, group=app.group.get().strip() or None)
        self.target_result = result
        self.list_summary.set(targetlist.summary(result))
        previous = self.target_items[self.target_box.curselection()[0]] if self.target_items and self.target_box.curselection() else None
        self.target_box.delete(0, 'end')
        self.target_items = result['items']
        for number, item in enumerate(self.target_items, 1):
            state = '已有 50× 照片' if item['photographed'] else '已保留，待拍 50×' if item['target'] else '待选'
            layers = '~%s L · ' % item['layers'] if item['layers'] not in (None, '') else ''
            self.target_box.insert('end', '%d · %s · %s干净区 %.0f µm² · %s' % (number, state, layers, item['core_um2'], item['photo']))
        if self.target_items:
            first = next((i for i, item in enumerate(self.target_items) if not item['photographed']), 0)
            if previous:
                first = next((i for i, item in enumerate(self.target_items)
                              if item['image_id'] == previous['image_id'] and item['flake_id'] == previous['flake_id']), first)
            self.target_box.selection_set(first)
            self.target_box.see(first)
            self.choose_target()
            self.action('保留选中目标，回到视野并拍 50× →', self.keep_listed)
        else:
            self.action('回到探索 →', lambda: self.go('explore'))

    def choose_target(self):
        selected = self.target_box.curselection()
        if not selected or not self.target_items:
            return
        item = self.target_items[selected[0]]
        p = item['proposal']
        self.picture(self.app.project.image(item['image_id']), [p['bbox_x'], p['bbox_y'], p['bbox_w'], p['bbox_h']])

    def keep_listed(self):
        selected = self.target_box.curselection()
        if not selected or not self.target_items:
            return
        app = self.app
        item = self.target_items[selected[0]]
        self.overview_id = item['image_id']
        if app.current_id != item['image_id']:
            app.select_id(item['image_id'])
        self.return_view = dict(image_id=item['image_id'], scale=1/app.display_factor[0],
                                x=app.canvas.xview()[0], y=app.canvas.yview()[0])
        app.project.data['return_view'] = dict(self.return_view)
        app.project.data['target_list_mode'] = True
        target = next((c for c in app.project.data['candidates'] if c['id'] == item['target']), None)
        self.keep_candidate('target' if target else 'proposal', target or item['proposal'])

    def select_overview(self):
        if self.app.busy or self.photo_choice.current() < 0:
            return
        self.app.select_id(self.overview_rows[self.photo_choice.current()]['id'])
        self.signature = None
        self.refresh_explore()

    def choose_candidate(self):
        selected = self.choices.curselection()
        if not selected:
            return
        kind, value = self.candidate_options[selected[0]]
        roi = value['roi'] if kind == 'target' else [value[k] for k in ('bbox_x', 'bbox_y', 'bbox_w', 'bbox_h')]
        self.picture(self.app.project.image(self.overview_id), roi)

    def analyze(self):
        self.app.select_id(self.overview_id)
        self.app.analyze_photo()

    def keep(self):
        selected = self.choices.curselection()
        if not selected:
            return
        app = self.app
        if app.current_id != self.overview_id:
            app.select_id(self.overview_id)
        self.return_view = dict(image_id=self.overview_id, scale=1/app.display_factor[0],
                                x=app.canvas.xview()[0], y=app.canvas.yview()[0])
        app.project.data['return_view'] = dict(self.return_view)
        kind, value = self.candidate_options[selected[0]]
        app.project.data.pop('target_list_mode', None)
        self.keep_candidate(kind, value)

    def keep_candidate(self, kind, value):
        from .acquisition import pin_proposal
        app = self.app
        target = value if kind == 'target' else pin_proposal(app.project, self.overview_id, value)
        app.active_target = target['id']
        app.project.data['active_capture_target'] = target['id']
        app.project.save()
        app.refresh_run_lists()
        app.update_run_state()
        self.go('lens')

    def lens(self):
        rows = checklist(self.app.project, self.app.active_target)
        pending = next((r for r in rows if r['state'] == 'pending'), None)
        missing = next((r for r in rows if r['state'] in ('missing', 'retake')), None)
        self.objective = (pending or missing or {}).get('objective', '50x')
        if not pending and not missing:
            self.go('return_low')
            return
        self.hint.set('保持载物台在当前 flake，检查目标已居中。手动切换到 %s，先按下面按钮确认，再对焦、拍照。\n'
                      '软件不能检测或转动物镜；确认前请不要保存新倍率的照片。' % self.objective)
        ttk.Label(self.body, text=self.objective, font=('Segoe UI', 64, 'bold'), anchor='center').pack(fill='both', expand=True)
        if self.can_live() and self.app.project.data.get('local_map', {}).get('nodes'):
            self.button('实时居中到目标，并记录位置…', lambda: self.align('target'))
        self.action('我已切换到 %s →' % self.objective, self.confirm_lens)

    def align(self, kind):
        """Optional live helper: centre the flake at low magnification (or come back to the recorded view)."""
        self.external(lambda: self.app.begin_centering(kind, self.objective))
        if kind == 'target' and self.app.project.data.get('return_live'):
            self.notice.set('已记录居中位置（图片相对坐标）。现在手动切到 %s，不要移动载物台。' % self.objective)

    def confirm_lens(self):
        self.app.capture_lens.set(self.objective)
        self.app.checkpoint_queue()
        self.app.update_run_state()
        self.go('photo')

    def photo(self):
        from .reviewui import PhotoPane
        self.hint.set(('打开实时相机，手动对焦并拍摄 %s 照片。' if self.can_live() else '在相机软件保存 %s 照片，等待出现在下方。') % self.objective +
                      '检查它是否属于刚才的 flake。\n'
                      '确认归属只表示同一 flake，不会确认图片配准或分析质量。')
        panes = ttk.Panedwindow(self.body, orient='horizontal')
        panes.pack(fill='both', expand=True, pady=5)
        reference = self.reference_pane = PhotoPane(panes)
        self.preview_pane = PhotoPane(panes)
        panes.add(reference, weight=1)
        panes.add(self.preview_pane, weight=1)
        target = next(c for c in self.app.project.data['candidates'] if c['id'] == self.app.active_target)
        source = self.app.project.image(target['image_id'])
        image = read_image(self.app.project.asset(source['file']))
        self.reference_args = (image, source['id'], '低倍率参考 · '+target['name'], [*target['roi'], 'yellow'])
        reference.load(image, source['id'], self.reference_args[2], boxes=[self.reference_args[3]])
        self.choices = tk.Listbox(self.body, height=3, exportselection=False)
        self.choices.pack(fill='x')
        self.choices.bind('<<ListboxSelect>>', lambda e: self.choose_photo())
        self.button('不属于此 flake', self.reject)
        if not self.demo:
            self.button('实时取景／重拍…' if self.can_live() else '继续接收照片…', self.watch)
        self.refresh_photos()

    def refresh_photos(self):
        rows = [r for r in self.app.project.data['images'] if
                r.get('flake_association', {}).get('target_id') == self.app.active_target and
                r.get('flake_association', {}).get('status') == 'pending' and
                r['settings']['objective'] == self.objective]
        signature = tuple(r['id'] for r in rows)
        if signature == self.signature:
            return
        self.signature, self.photo_rows = signature, rows
        self.choices.delete(0, 'end')
        for record in rows:
            self.choices.insert('end', record['name'])
        if rows:
            self.choices.selection_set(0)
            self.choose_photo()
        else:
            self.selected_photo = None
            self.preview_pane.canvas.delete('all')
            self.preview_pane.image = None
        if not rows and self.can_live():
            self.action('打开实时相机，拍摄 %s →' % self.objective, self.watch)
        else:
            self.action('是同一个 flake，确认照片归属 →', self.confirm_photo, bool(rows))
        if not rows:
            self.notice.set('等待 %s 新照片。请手动确认实际物镜、对焦后拍照；没有照片时不会自动进入下一步。' % self.objective)

    def choose_photo(self):
        selected = self.choices.curselection()
        if selected:
            record = self.photo_rows[selected[0]]
            self.selected_photo = record['id']
            self.picture(record)
            self.cross_shown.pop(record['id'], None)
            self.check_position(record['id'])

    def check_position(self, image_id):
        """Find where the new photo lies on the low-magnification photo (background; a hint, never a confirmation)."""
        if image_id in self.cross:
            return
        self.cross[image_id] = None
        project, results = self.app.project, self.cross     # the worker holds no Tk objects (they must die in the main thread)

        def work():
            try:
                result = crossscale.search(project, image_id)
            except Exception as exc:                   # a hint must never break capture
                result = dict(image_id=image_id, verdict='unavailable', message='位置核对没有完成：%s' % exc)
            results[image_id] = result
        threading.Thread(target=work, daemon=True).start()

    def show_position(self):
        image_id = self.selected_photo
        result = self.cross.get(image_id) if image_id else None
        if result is None or self.cross_shown.get(image_id) is result or self.app.busy:
            return
        self.cross_shown[image_id] = result
        if result['verdict'] != 'unavailable':
            crossscale.remember(self.app.project, result)
            self.app.project.save()
        self.app.debug_event('cross_scale', **{k: v for k, v in result.items() if k != 'message'})
        pane = getattr(self, 'reference_pane', None)
        if self.stage == 'photo' and pane is not None and pane.winfo_exists() and result.get('rect_px'):
            image, key, title, box = self.reference_args
            pane.load(image, key, title, boxes=[box, [*result['rect_px'], 'cyan']])
        if self.stage == 'photo':
            self.notice.set(result['message'])

    def confirm_photo(self):
        if not self.selected_photo:
            return
        review_capture(self.app.project, self.selected_photo, True)
        self.app.project.save()
        self.app.refresh_run_lists()
        self.go('quality')

    def reject(self):
        if not self.selected_photo or self.app.busy:
            return
        review_capture(self.app.project, self.selected_photo, False)
        self.app.project.save()
        self.app.refresh_run_lists()
        self.signature = None
        self.refresh_photos()

    def quality(self):
        record = self.app.project.image(self.selected_photo)
        self.hint.set('检查是否清晰、对焦正确且覆盖目标。默认保留照片，分析结论仍待复核。\n'
                      '需要选台阶或接受分析时，可打开并排复核；不会因为按“下一步”就接受层数或质量评分。')
        self.preview()
        self.picture(record)
        if record['settings']['objective'] == '50x':
            self.button('并排复核／选择台阶…', self.detail)
            self.button('照片需重拍', self.retake)
        cross = record.get('cross_scale') or {}
        if cross.get('verdict') == 'consistent':
            linked = any(v['high_id'] == record['id'] and v['status'] in ('confirmed', 'manual')
                         for v in self.app.project.data['links'])
            self.notice.set(cross['message'] if not linked else '这张照片的视野位置已记录（地图上的紫色框）。')
            if not linked:
                self.button('记录视野位置（空间配准）', self.use_position)
        self.action('保留照片，继续倍率清单 →', lambda: self.go('lens'))

    def use_position(self):
        crossscale.use(self.app.project, self.selected_photo)
        self.app.project.save()
        self.app.debug_event('cross_scale_used', image_id=self.selected_photo)
        self.notice.set('已记录这张照片的视野位置；它显示在局部地图上（紫色框）。这不代表图像质量或层数已确认。')

    def detail(self):
        from .reviewui import DetailReview
        self.app.select_id(self.selected_photo)
        self.external(lambda: DetailReview(self.app))
        record = self.app.project.image(self.selected_photo)
        self.notice.set('已返回：分析质量 %s；照片归属 %s。' % (
            record.get('detail_review', {}).get('status', '未复核'),
            record.get('flake_association', {}).get('status', '未确认')))

    def retake(self):
        from .review import review_quality
        review_quality(self.app.project, self.selected_photo, 'retake', '逐步采集：用户要求重拍')
        self.app.project.save()
        self.go('lens')

    def return_low(self):
        self.hint.set('当前 flake 的倍率照片已拍。手动切回 %s，再继续移动到相邻视野。\n'
                      '接下来会返回低倍率照片；相邻照片应留有重叠，供图片定位使用。' % self.app.explore_lens.get())
        if self.can_live() and self.app.project.data.get('return_live'):
            self.button('实时对准原位…', lambda: self.align('return'))
        self.action('我已切回 %s，继续探索 →' % self.app.explore_lens.get(), self.restore_low)

    def restore_low(self):
        app = self.app
        target = next((c for c in app.project.data['candidates'] if c['id'] == app.active_target), None)
        image_id = self.return_view['image_id'] if self.return_view else (target['image_id'] if target else None)
        app.continue_exploring()
        app.project.data.pop('return_view', None)
        app.project.save()
        if image_id:
            app.select_id(image_id)
            if self.return_view:
                app.show(app.image, self.return_view['scale'])
                app.canvas.xview_moveto(self.return_view['x'])
                app.canvas.yview_moveto(self.return_view['y'])
        if self.demo:
            self.go('map')
        elif app.project.data.get('target_list_mode'):
            self.go('targets')
        else:
            self.go('explore')

    def map_page(self):
        if self.app.running and not self.app.paused:
            self.app.pause_run()
        self.hint.set('有重叠的低倍率照片会组成局部地图；无法连接的照片单独保留。\n'
                      '这是图片之间的相对位置，不是载物台坐标。检查拼接是否合理，再进入结果。')
        self.preview()
        self.app.refresh_map_choices()
        if self.app.component_choice.current() >= 0:
            self.app.show_map()
        self.action('已查看地图，进入结果 →', lambda: self.go('results'))

    def results(self):
        from .catalogue import records
        rows = records(self.app.project)
        self.hint.set('照片和 flake 已保存在项目。可导出独立目录，离线打开 index.html 查看原图和结果。\n'
                      '没有接受分析的照片保持待复核；报告不会补造层数或载物台坐标。')
        ttk.Label(self.body, text='已保存 %d 个 flake · %d 张照片' % (len(rows), len(self.app.project.data['images'])),
                  font=('Microsoft YaHei UI', 16), anchor='center').pack(fill='both', expand=True)
        self.button('本次暂不导出，完成', lambda: self.go('done'))
        self.action('选择空目录，导出报告…', self.export)

    def export(self):
        from .project import Project
        from .resultexport import export
        folder = filedialog.askdirectory(parent=self.window, title='选择独立的空目录保存报告')
        if not folder:
            return
        self.app.persist_current()
        snapshot = Project(self.app.project.path, deepcopy(self.app.project.data))
        self.export_pending = True
        self.notice.set('正在导出…请等待完成；关闭引导不会取消已经开始的导出。')
        self.app.work(lambda: export(snapshot, folder), 'guided_export')

    def done(self):
        self.hint.set(('演示练习完成。真实采集也从同一个“开始／继续流程”进入；按顺序设置、探索、原位拍高倍率和返回探索。\n'
                       '演示不会验证真实相机比例尺或层数准确度。' if self.demo else '本轮已完成。下次从“开始／继续流程”进入；项目和已确认的照片会保留。') +
                      ('\n报告：'+str(self.exported)+'/index.html' if self.exported else '\n本次未导出报告，项目已保留。'))
        self.action('完成，关闭引导', self.close)

    def external(self, action):
        if self.app.busy:
            return
        self.window.grab_release()
        self.window.withdraw()
        try:
            result = action()
            if result is not None and hasattr(result, 'window'):
                if not getattr(result, 'closed', False):
                    self.window.wait_window(result.window)
            return result
        finally:
            if not self.closed:
                self.window.deiconify()
                self.window.grab_set()
                self.primary.focus_set()

    def poll(self):
        if self.closed:
            return
        if self.app.project is None or self.app.project.path != self.project_path:
            self.close()
            return
        if self.app.running and not self.demo:
            self.watch_button.pack(side='left')
            self.watch_button.configure(text='继续采集' if self.app.paused else '暂停采集',
                                        state='disabled' if self.app.busy else 'normal')
        else:
            self.watch_button.pack_forget()
        if not self.app.busy:
            if self.stage == 'explore':
                self.refresh_explore()
            elif self.stage == 'targets':
                self.refresh_targets()
            elif self.stage == 'photo':
                self.refresh_photos()
                self.show_position()
            elif self.stage == 'map' and self.app.map_result is not None:
                if self.signature != id(self.app.map_result):
                    self.signature = id(self.app.map_result)
                    self.set_picture(self.app.map_result['image'])
        self.primary.state(['disabled'] if self.app.busy else ['!disabled']
                           if getattr(self, 'on_action', None) and self.stage not in ('explore', 'photo') else [])
        # Waiting steps retain their own prerequisites after a worker completes.
        if not self.app.busy and self.stage == 'explore':
            self.primary.configure(state='normal' if getattr(self, 'overview_id', None) or self.can_live() else 'disabled')
        if not self.app.busy and self.stage == 'photo':
            self.primary.configure(state='normal' if self.selected_photo or self.can_live() else 'disabled')
        self.timer = self.window.after(250, self.poll)

    def toggle_watch(self):
        if self.app.busy:
            return
        if self.app.paused:
            self.watch()
        else:
            self.app.pause_run()

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.app.running and not self.demo:
            self.app.pause_run()
        if self.timer:
            self.window.after_cancel(self.timer)
        if getattr(self, 'fit_pending', None):
            self.window.after_cancel(self.fit_pending)
        self.window.grab_release()
        self.window.destroy()
        if self.replay and self.app.project is not None and self.app.project.path == self.project_path:
            from .replayreport import write_report
            try:
                write_report(self.app.project)
            except OSError as exc:
                self.app.status.set('离线验收记录未写入：' + str(exc))
        if getattr(self.app, 'guide', None) is self:
            self.app.guide = None
