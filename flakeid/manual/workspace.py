"""Task-oriented presentation of the manual workstation's existing project tools."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from .mapworkbench import MapWorkbench


def appearance(root):
    """Reuse the original application's bundled violet Sun Valley theme and icon."""
    scope = Path(__file__).resolve().parents[1] / 'scope'
    try:
        root.tk.call('source', str(scope / 'theme_sv' / 'sv.tcl'))
        ttk.Style(root).theme_use('sun-valley-light')
        root.tk.call('configure_colors')
    except tk.TclError:
        pass
    try:
        root._manual_icon = tk.PhotoImage(master=root, file=str(scope / 'assets' / 'logo_64.png'))
        root.iconphoto(True, root._manual_icon)
    except tk.TclError:
        pass
    root.option_add('*Font', ('Microsoft YaHei UI', 10))


class Workspace(MapWorkbench):
    """Keep algorithms and saved project format; expose daily tasks before expert tools."""

    def __init__(self, root):
        super().__init__(root)
        self.ui_ready = False
        root.title('Flake Finder · 手动显微镜')
        root.geometry('1360x900')
        root.minsize(1100, 740)
        self.advanced = tk.BooleanVar(value=False)
        self.full_workbench = tk.BooleanVar(value=False)
        self.guide = None
        self.setup_open = tk.BooleanVar(value=True)
        self.map_tools_open = tk.BooleanVar(value=False)
        # Existing widgets remain the source of selections and callback state.
        # Tk permits geometry management inside a descendant of a widget's parent.
        panel_children = list(self.panel.winfo_children())
        group_row = next(w for w in panel_children if any(
            isinstance(c, ttk.Entry) for c in w.winfo_children()))
        infer = next(w for w in panel_children if isinstance(w, ttk.Checkbutton))
        for child in panel_children:
            child.pack_forget()
        self.panel.configure(width=400)
        self.panel.pack_propagate(False)
        self._sidebar_scroll()
        self.expert_tabs = [key for key in self.tabs.tabs()
                            if key not in (str(self.run_tab), str(self.map_tab))]
        self.expert_names = dict(zip(self.expert_tabs, ['识别参数', '区域编辑', '跨倍率配准', '台阶分析']))
        for key in self.expert_tabs:
            self.tabs.hide(key)
        self.tabs.tab(self.run_tab, text='采集')
        self.tabs.tab(self.map_tab, text='地图')
        self._header()
        self._run_page()
        self._map_page()
        self._library(group_row, infer)
        self._viewer()
        self._parameter_labels()
        self.ui_ready = True
        self.tabs.select(self.run_tab)
        self.status.set('新建或打开项目；也可以导入现有照片试用。')
        self.tabs.bind('<<NotebookTabChanged>>', self.page_changed, add='+')
        root.bind('<Control-o>', lambda event: self.open_project())
        root.bind('<Control-s>', lambda event: self.save_project())
        root.bind('<Control-i>', lambda event: self.import_photos())
        root.bind('<Control-0>', lambda event: self.fit_view())
        self.update_run_state()
        self.toggle_workbench()

    def _sidebar_scroll(self):
        self.sidebar_canvas = tk.Canvas(self.panel, highlightthickness=0, borderwidth=0)
        scroll = ttk.Scrollbar(self.panel, orient='vertical', command=self.sidebar_canvas.yview)
        scroll.pack(side='right', fill='y')
        self.sidebar_canvas.pack(side='left', fill='both', expand=True)
        self.sidebar_canvas.configure(yscrollcommand=scroll.set)
        self.sidebar_window = self.sidebar_canvas.create_window(0, 0, anchor='nw', window=self.tabs)
        self.tabs.lift(self.sidebar_canvas)
        self.sidebar_canvas.bind('<Configure>', self.resize_sidebar)
        self.root.bind('<MouseWheel>', self.scroll_sidebar, add='+')

    def resize_sidebar(self, event=None):
        if not hasattr(self, 'sidebar_window'):
            return
        selected = self.tabs.select()
        requested = self.root.nametowidget(selected).winfo_reqheight() + 60 if selected else 800
        height = max(self.sidebar_canvas.winfo_height(), requested)
        self.sidebar_canvas.itemconfigure(self.sidebar_window,
                                         width=self.sidebar_canvas.winfo_width(), height=height)
        self.sidebar_canvas.configure(scrollregion=(0, 0, self.sidebar_canvas.winfo_width(), height))

    def scroll_sidebar(self, event):
        widget = event.widget
        if widget.winfo_class() == 'TCombobox':
            return
        while widget is not None:
            if widget == self.panel:
                self.sidebar_canvas.yview_scroll(-1 if event.delta > 0 else 1, 'units')
                return 'break'
            widget = getattr(widget, 'master', None)

    def _header(self):
        header = ttk.Frame(self.root, padding=(14, 8))
        header.pack(side='top', fill='x', before=self.panel)
        ttk.Label(header, text='Flake Finder', font=('Segoe UI', 16, 'bold')).pack(side='left', padx=(0, 18))
        self.flow_button = ttk.Button(header, text='开始／继续流程 →', style='Accent.TButton', command=self.start_flow)
        self.flow_button.pack(side='left', padx=4)
        self.header_tools = []
        for title, action in [('新建项目', self.new_project), ('打开项目', self.open_project),
                              ('导入照片', self.import_photos), ('保存', self.save_project)]:
            button = ttk.Button(header, text=title, command=action)
            button.pack(side='left', padx=3)
            if title != '打开项目':
                self.header_tools.append(button)
        button = ttk.Button(header,text='Flake 结果库',command=self.open_catalogue)
        button.pack(side='left',padx=8)
        self.header_tools.append(button)
        ttk.Checkbutton(header, text='完整工作台', variable=self.full_workbench,
                        command=self.toggle_workbench).pack(side='right')
        self.expert_toggle = ttk.Checkbutton(header, text='高级工具', variable=self.advanced,
                                           command=self.toggle_advanced)
        self.expert_toggle.pack(side='right')
        self.header_tools.append(self.expert_toggle)
        self.project_caption = tk.StringVar(value='尚未打开项目')
        ttk.Label(header, textvariable=self.project_caption).pack(side='right', padx=12)

    def toggle_workbench(self):
        if self.full_workbench.get():
            self.panel.pack(side='left', fill='y', before=self.canvas.master)
            for widget in self.header_tools:
                widget.pack(side='right' if widget is self.expert_toggle else 'left', padx=3)
            for widget in self.view_buttons:
                widget.pack(side='right', padx=2)
        else:
            self.panel.pack_forget()
            for widget in self.header_tools:
                widget.pack_forget()
            for widget in self.view_buttons:
                if widget.cget('text') in ('原图', '识别候选'):
                    widget.pack_forget()

    def start_flow(self):
        if self.busy:
            return
        if self.guide is not None and not self.guide.closed:
            self.guide.window.deiconify()
            self.guide.window.lift()
            return self.guide
        if self.project is None:
            self.new_project()
        if self.project is not None:
            from .guided import GuidedSession
            self.guide = GuidedSession(self)
            return self.guide

    def _section(self, parent, title):
        box = ttk.LabelFrame(parent, text=title, padding=8)
        box.pack(fill='x', pady=(0, 8))
        return box

    def _run_page(self):
        for child in self.run_tab.winfo_children():
            child.pack_forget()
        self.phase = tk.StringVar()
        self.next_step = tk.StringVar()
        ttk.Label(self.run_tab, textvariable=self.phase,
                  font=('Microsoft YaHei UI', 14, 'bold')).pack(fill='x', pady=(4, 5))
        ttk.Label(self.run_tab, textvariable=self.next_step, wraplength=355,
                  justify='left').pack(fill='x', pady=(0, 8))
        self.setup_toggle = ttk.Button(self.run_tab, text='采集设置 ▾', command=self.toggle_setup)
        self.setup_toggle.pack(fill='x', pady=(0, 5))
        self.setup_box = ttk.Frame(self.run_tab, padding=(6, 0, 6, 5))
        self.setup_box.pack(fill='x', after=self.setup_toggle)
        row = ttk.Frame(self.setup_box)
        row.pack(fill='x', pady=2)
        ttk.Label(row, text='样品名称', width=10).pack(side='left')
        ttk.Entry(row, textvariable=self.group).pack(side='left', fill='x', expand=True)
        row = ttk.Frame(self.setup_box)
        row.pack(fill='x', pady=2)
        ttk.Label(row, text='探索倍率', width=10).pack(side='left')
        self.explore_lens = ttk.Combobox(row, values=['5x', '10x'], width=6, state='readonly')
        self.explore_lens.set('10x')
        self.explore_lens.pack(side='left')
        self.explore_lens.bind('<<ComboboxSelected>>', self.exploration_changed, add='+')
        self.explore_lens.bind('<MouseWheel>', lambda event: 'break')
        row = ttk.Frame(self.setup_box)
        row.pack(fill='x', pady=2)
        ttk.Label(row, text='材料 / 氧化层', width=10).pack(side='left')
        self.sample_material = ttk.Combobox(row, values=['graphite', 'hbn', 'tmd'], width=8)
        self.sample_material.set('graphite')
        self.sample_material.pack(side='left')
        self.sample_oxide = ttk.Entry(row, width=5)
        self.sample_oxide.insert(0, '285')
        self.sample_oxide.pack(side='left', padx=(4, 0))
        ttk.Label(row, text='nm').pack(side='left')
        ttk.Button(row, text='应用', width=5, command=self.apply_sample_info).pack(side='right')
        self.sample_rhombo = tk.BooleanVar(value=True)
        ttk.Checkbutton(self.setup_box, text='用 rhombo 评分排序候选（需物镜像素尺寸 µm/px）',
                        variable=self.sample_rhombo).pack(anchor='w')
        self.sample_label = tk.StringVar()
        ttk.Label(self.setup_box, textvariable=self.sample_label, wraplength=345).pack(fill='x')
        row=ttk.Frame(self.setup_box)
        row.pack(fill='x',pady=4)
        ttk.Label(row,text='计划拍摄倍率').pack(side='left')
        self.planned_objectives=ttk.Entry(row,width=16)
        self.planned_objectives.insert(0,'10x,50x')
        self.planned_objectives.pack(side='left',padx=5)
        ttk.Button(row,text='保存',command=self.save_objective_plan).pack(side='right')
        ttk.Button(self.setup_box, text='备用：监听相机存图文件夹…', command=self.begin_folder_capture).pack(fill='x', pady=3)
        ttk.Label(self.setup_box, textvariable=self.folder, wraplength=345).pack(fill='x')
        ttk.Checkbutton(self.setup_box, text='启动时也导入文件夹中已有照片',
                        variable=self.include_old).pack(anchor='w')
        row = ttk.Frame(self.setup_box)
        row.pack(fill='x', pady=(6, 0))
        ttk.Checkbutton(row, text='调试模式（尽量多存实时画面与日志，用于调算法）',
                        variable=self.debug_var).pack(side='left')
        ttk.Button(row, text='打开', width=5, command=self.open_debug_folder).pack(side='right')
        row = ttk.Frame(self.run_tab)
        row.pack(fill='x', pady=(0, 6))
        self.begin_button = ttk.Button(row, text='开始采集', style='Accent.TButton', command=self.begin_capture)
        self.begin_button.pack(side='left', fill='x', expand=True)
        self.pause_button = ttk.Button(row, text='暂停', command=self.pause_run)
        self.pause_button.pack(side='left', padx=4)
        self.stop_button = ttk.Button(row, text='结束', command=self.stop_run)
        self.stop_button.pack(side='left')
        self.progress.pack(in_=self.run_tab, fill='x', pady=(0, 5))
        lens_row = ttk.Frame(self.run_tab)
        lens_row.pack(fill='x', pady=(0, 8))
        ttk.Label(lens_row, text='实际拍摄倍率').pack(side='left')
        self.capture_lens = ttk.Combobox(lens_row, values=['5x', '10x', '20x', '50x'], width=8, state='readonly')
        self.capture_lens.set('10x')
        self.capture_lens.pack(side='right')
        self.capture_lens.bind('<<ComboboxSelected>>', lambda event: self.update_run_state())
        self.capture_lens.bind('<MouseWheel>', lambda event: 'break')
        self.calibration_button = ttk.Button(self.run_tab, text='标定当前照片的物镜 / µm·px⁻¹…', command=self.open_calibration)
        self.calibration_button.pack(fill='x', pady=(0, 6))
        self.colour_button = ttk.Button(self.run_tab, text='颜色校准与诊断…', command=self.open_colour_calibration)
        self.colour_button.pack(fill='x', pady=(0, 6))
        self.analysis_label = tk.StringVar(value='识别模式：普通对比度候选')
        ttk.Label(self.run_tab, textvariable=self.analysis_label, wraplength=335).pack(fill='x', pady=(0, 4))
        self.blobs_only = tk.BooleanVar(value=False)
        self.blobs_button = ttk.Checkbutton(self.run_tab, text='查看普通候选（保留 rhombo 排序结果）',
                                            variable=self.blobs_only, command=self.switch_candidates)
        self.blobs_button.pack(anchor='w', pady=(0, 6))
        candidates = self._section(self.run_tab, '1  找到感兴趣的 flake')
        self.candidate_section = candidates
        self.proposals.pack(in_=candidates, fill='x')
        self.proposals.lift(candidates)
        self.proposals.configure(height=3)
        self.proposals.heading('#0', text='候选')
        self.proposals.heading('area', text='面积 / px')
        self.proposals.heading('contrast', text='对比度')
        self.proposals.heading('layers', text='层数参考')
        self.proposals.heading('core', text='核心 µm²')
        self.candidate_hint = tk.StringVar(value='点击“识别候选”分析当前照片。')
        ttk.Label(candidates, textvariable=self.candidate_hint, wraplength=315).pack(fill='x', pady=3)
        self.proposals.column('#0', width=75, minwidth=55)
        self.proposals.column('area', width=60, minwidth=45)
        self.proposals.column('contrast', width=55, minwidth=45)
        self.proposals.column('layers', width=65, minwidth=60)
        self.proposals.column('core', width=65, minwidth=45)
        self.proposals.bind('<Double-Button-1>', self.inspect_proposal)
        self.proposals.bind('<<TreeviewSelect>>', lambda event: self.update_run_state(), add='+')
        self.keep_button = ttk.Button(candidates, text='保留候选 → 拍摄这个 flake',
                                      style='Accent.TButton', command=self.keep_proposal)
        self.keep_button.pack(fill='x', pady=(5, 0))
        details = self._section(self.run_tab, '2  切换物镜，拍摄同一个 flake')
        self.detail_section = details
        row = ttk.Frame(details)
        row.pack(fill='x')
        self.flake_choice = ttk.Combobox(row, state='readonly', width=20)
        self.flake_choice.pack(side='left', fill='x', expand=True)
        self.use_button = ttk.Button(row, text='选用', command=self.use_flake)
        self.use_button.pack(side='right', padx=(4, 0))
        ttk.Label(details, textvariable=self.flake_label, wraplength=335).pack(fill='x', pady=4)
        self.objective_status=tk.StringVar()
        ttk.Label(details,textvariable=self.objective_status,wraplength=330).pack(fill='x',pady=3)
        self.next_objective_button=ttk.Button(details,text='我已切换到下一倍率',command=self.advance_objective)
        self.next_objective_button.pack(fill='x',pady=(0,4))
        photo_tabs = self.pending.master
        photo_tabs.pack(in_=details, fill='x')
        photo_tabs.lift(details)
        photo_tabs.tab(self.pending, text='待确认照片')
        photo_tabs.tab(self.flake_photos, text='当前 flake 照片')
        self.pending.configure(height=3, width=30)
        self.flake_photos.configure(height=3, width=30)
        row = ttk.Frame(details)
        row.pack(fill='x', pady=(4, 0))
        self.accept_button = ttk.Button(row, text='属于此 flake', command=lambda: self.review_photo(True))
        self.accept_button.pack(side='left', fill='x', expand=True)
        self.reject_button = ttk.Button(row, text='不属于', command=lambda: self.review_photo(False))
        self.reject_button.pack(side='left', padx=(4, 0))
        self.detail_report_section = self._section(self.run_tab, '50× 详细分析')
        self.detail_label = tk.StringVar(value='50× 照片可运行详细分析，结果与照片归属分别保存。')
        self.detail_info = ttk.Label(self.detail_report_section, textvariable=self.detail_label, wraplength=315)
        self.detail_info.pack(fill='x', pady=5)
        self.detail_button = ttk.Button(self.detail_report_section, text='并排复核 / 选择 50× 台阶…', command=self.show_detail)
        self.detail_button.pack(fill='x')
        self.return_button = ttk.Button(self.run_tab, text='3  拍完了，继续探索 →', command=self.continue_exploring)
        self.return_button.pack(fill='x')
        ttk.Button(self.run_tab, text='查看运行记录', command=self.show_log).pack(anchor='e', pady=(6, 0))

    def _map_page(self):
        self.map_children = list(self.map_tab.winfo_children())
        for child in self.map_children:
            child.pack_forget()
        ttk.Label(self.map_tab, text='探索过哪里，flake 在哪里',
                  font=('Microsoft YaHei UI', 13, 'bold')).pack(anchor='w', pady=7)
        ttk.Label(self.map_tab, text='新探索照片会自动尝试拼接。无法连接的区域单独保存。',
                  wraplength=355).pack(fill='x', pady=(0, 10))
        self.component_choice.pack(fill='x')
        self.component_choice.configure(width=30)
        self.coverage_enabled=tk.BooleanVar(value=False)
        ttk.Checkbutton(self.map_tab,text='显示覆盖次数（采图重叠，不代表质量）',variable=self.coverage_enabled,
                        command=self.show_coverage).pack(anchor='w',pady=5)
        self.coverage_summary=tk.StringVar()
        ttk.Label(self.map_tab,textvariable=self.coverage_summary,wraplength=350).pack(fill='x')
        row = ttk.Frame(self.map_tab)
        row.pack(fill='x', pady=6)
        ttk.Button(row, text='查看地图', command=self.show_map).pack(side='left')
        ttk.Button(row, text='整理已导入的探索照片', command=self.locate_group).pack(side='right')
        ttk.Label(self.map_tab, textvariable=self.map_status, wraplength=355).pack(fill='x', pady=5)
        self.map_targets.pack(fill='both', expand=True, pady=6)
        self.map_targets.column('#0', width=130, minwidth=80)
        self.map_targets.column('photos', width=180, minwidth=100)
        self.map_targets.heading('#0', text='Flake')
        self.map_targets.heading('photos', text='已确认的照片倍率')
        ttk.Button(self.map_tab, text='拍摄选中的 flake →', command=self.use_map_target).pack(fill='x', pady=4)
        ttk.Button(self.map_tab, text='导出地图图片…', command=self.export_map).pack(fill='x')
        self.map_tools_toggle = ttk.Button(self.map_tab, text='修正拼接位置 ▸', command=self.toggle_map_tools)
        self.map_tools_toggle.pack(fill='x', pady=10)
        self.map_tools = ttk.Frame(self.map_tab)
        self.map_reference.pack(in_=self.map_tools, fill='x')
        self.map_reference.lift(self.map_tools)
        self.map_reference.configure(width=30)
        ttk.Button(self.map_tools, text='拖动图片 / 选择对应点…', command=self.open_alignment).pack(fill='x', pady=4)
        ttk.Button(self.map_tools, text='重新定位当前照片', command=self.locate_current).pack(fill='x')
        ttk.Button(self.map_tools, text='确认自动位置', command=self.confirm_placement).pack(fill='x', pady=4)
        ttk.Button(self.map_tools, text='将当前分支独立成图', command=self.detach_current).pack(fill='x')
        offset_row = next(w for w in self.map_children if any(
            isinstance(c, ttk.Entry) for c in w.winfo_children()))
        offset_row.pack(in_=self.map_tools, fill='x', pady=4)
        offset_row.lift(self.map_tools)
        for child in offset_row.winfo_children():
            if isinstance(child, ttk.Label):
                child.configure(text='偏移 X / px:' if child.cget('text') == 'Origin offset X:' else 'Y:')
        ttk.Button(self.map_tools, text='按像素偏移放置', command=self.place_offset).pack(fill='x')

    def _library(self, group_row, infer):
        self.library_tab = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(self.library_tab, text='照片')
        ttk.Label(self.library_tab, text='项目照片', font=('Microsoft YaHei UI', 13, 'bold')).pack(anchor='w')
        ttk.Label(self.library_tab, text='点击照片查看；导入时默认从文件名读取倍率。', wraplength=350).pack(fill='x', pady=7)
        ttk.Button(self.library_tab, text='导入照片…  Ctrl+I', command=self.import_photos).pack(fill='x', pady=5)
        self.files.pack(in_=self.library_tab, fill='both', expand=True)
        self.files.lift(self.tabs)
        self.files.configure(width=30)
        group_row.pack(in_=self.library_tab, fill='x', pady=8)
        group_row.lift(self.tabs)
        for child in group_row.winfo_children():
            if isinstance(child, ttk.Label):
                child.configure(text='样品分组')
        infer.configure(text='从文件名前缀读取倍率（如 50x …）')
        infer.pack(in_=self.library_tab, anchor='w')
        infer.lift(self.tabs)
        ttk.Button(self.library_tab, text='分析当前照片', command=self.analyze_photo).pack(fill='x', pady=8)
        ttk.Button(self.library_tab,text='批量分析已有照片…',command=self.open_batch).pack(fill='x',pady=(0,8))

    def _viewer(self):
        view = self.canvas.master
        self.canvas.grid_configure(row=1)
        for child in view.winfo_children():
            if isinstance(child, ttk.Scrollbar):
                child.grid_configure(row=2 if str(child.cget('orient')) == 'horizontal' else 1)
        view.rowconfigure(0, weight=0)
        view.rowconfigure(1, weight=1)
        toolbar = ttk.Frame(view, padding=(10, 5))
        toolbar.grid(row=0, column=0, columnspan=2, sticky='ew')
        self.image_caption = tk.StringVar(value='图像预览')
        ttk.Label(toolbar, textvariable=self.image_caption).pack(side='left')
        self.view_buttons = []
        for text, action in [('适应窗口', self.fit_view), ('1:1', self.actual_size),
                             ('原图', lambda: self.show(self.image)), ('识别候选', self.analyze_photo)]:
            button = ttk.Button(toolbar, text=text, command=action)
            button.pack(side='right', padx=2)
            self.view_buttons.append(button)
        self.canvas.configure(background='#202027')
        self.canvas.bind('<ButtonPress-2>', lambda e: self.canvas.scan_mark(e.x, e.y))
        self.canvas.bind('<B2-Motion>', lambda e: self.canvas.scan_dragto(e.x, e.y, gain=1))
        self.canvas.bind('<ButtonPress-3>', lambda e: self.canvas.scan_mark(e.x, e.y))
        self.canvas.bind('<B3-Motion>', lambda e: self.canvas.scan_dragto(e.x, e.y, gain=1))
        self.welcome = ttk.Frame(self.canvas, padding=32)
        self.welcome.place(relx=.5, rely=.5, anchor='center')
        ttk.Label(self.welcome, text='开始一次手动探索', font=('Microsoft YaHei UI', 20, 'bold')).pack(pady=(0, 14))
        ttk.Label(self.welcome, text='移动、对焦、拍照由你完成。\n这里帮你整理照片、寻找 flake 和记录探索地图。',
                  justify='center').pack(pady=(0, 18))
        ttk.Button(self.welcome, text='开始采集，逐步设置 →', style='Accent.TButton', command=self.start_flow).pack(fill='x', pady=4)
        ttk.Button(self.welcome, text='打开已有项目', command=self.open_project).pack(fill='x', pady=4)
        ttk.Button(self.welcome,text='无需相机，打开合成演示…',command=self.create_demo).pack(fill='x',pady=(12,4))
        ttk.Button(self.welcome, text='离线录像／合成采集验收…', command=self.create_replay).pack(fill='x', pady=4)
        ttk.Label(view, text='滚轮缩放 · 右键或中键拖动画面 · 双击候选查看 · Ctrl+0 适应窗口',
                  padding=5).grid(row=3, column=0, columnspan=2, sticky='w')

    def _parameter_labels(self):
        names = dict(objective='照片倍率', pixel_um='像素尺寸 / µm（可留空）', min_contrast='最小 RGB 对比度',
                     min_area_px='最小候选面积 / px', background_sigma_px='背景平滑范围 / px',
                     noise_sigma='噪声排除倍数', smooth_sigma_px='图像平滑 / px', border_px='忽略边缘宽度 / px')
        analyze = self.root.nametowidget(self.expert_tabs[0])
        for row in analyze.winfo_children():
            for child in row.winfo_children():
                if isinstance(child, ttk.Label) and child.cget('text') in names:
                    child.configure(text=names[child.cget('text')], width=25)
        labels = {
            'Load settings': '加载识别参数…', 'Save settings': '保存识别参数…',
            'Stitch all selected photos...': '将列表中全部照片拼接并导出…',
            'Preview candidates on current photo': '识别当前照片中的候选',
            'Export current analysis...': '导出当前分析结果…',
            'Show original': '查看原图', 'Show contrast heatmap': '查看对比度热图',
            'Fit image': '适应窗口', 'Clear substrate ROI': '清除基底参考区域',
        }
        for child in analyze.winfo_children():
            if isinstance(child, ttk.Button):
                child.configure(text=labels.get(child.cget('text'), child.cget('text')))
            elif isinstance(child, ttk.Label):
                if str(child.cget('text')).startswith('pixel_um:'):
                    child.configure(text='未标定时，像素尺寸可留空。\n对比度越低，越容易检出弱对比目标，也更容易误检。\n背景平滑范围通常应大于 flake 的尺寸。', wraplength=330)
                elif str(child.cget('text')).startswith('Drag on ORIGINAL'):
                    child.configure(text='需要指定基底时：切换到“区域编辑”，在原图中框选裸基底。\n不同区域无法可靠连接时会分别成图。\n候选和台阶提议需要人工检查。', wraplength=330)

    def toggle_advanced(self):
        for key in self.expert_tabs:
            if self.advanced.get():
                self.tabs.add(key, text=self.expert_names[key])
            else:
                self.tabs.hide(key)
        for key in (self.run_tab, self.map_tab, self.library_tab):
            if self.advanced.get():
                self.tabs.hide(key)
            else:
                self.tabs.add(key)
        self.tabs.select(self.expert_tabs[0] if self.advanced.get() else self.run_tab)
        self.sidebar_canvas.yview_moveto(0)
        self.root.after_idle(self.resize_sidebar)

    def toggle_setup(self):
        self.setup_open.set(not self.setup_open.get())
        if self.setup_open.get():
            self.setup_box.pack(fill='x', after=self.setup_toggle)
        else:
            self.setup_box.pack_forget()
        self.setup_toggle.configure(text='采集设置 ' + ('▾' if self.setup_open.get() else '▸'))
        self.root.after_idle(self.resize_sidebar)

    def toggle_map_tools(self):
        self.map_tools_open.set(not self.map_tools_open.get())
        if self.map_tools_open.get():
            self.map_tools.pack(fill='x', after=self.map_tools_toggle)
        else:
            self.map_tools.pack_forget()
        self.root.after_idle(self.resize_sidebar)

    def exploration_changed(self, event=None):
        if not self.active_target:
            self.capture_lens.set(self.explore_lens.get())
        self.update_run_state()

    def begin_capture(self):
        """Primary acquisition entry: open a focused live view using the existing inbox pipeline."""
        if self.busy:
            return
        if self.project is None:
            self.new_project()
        if self.project is None:
            return
        if not self.group.get().strip():
            if not self.setup_open.get():
                self.toggle_setup()
            self.next_step.set('请先填写样品名称，用来区分不同芯片。')
            return
        if self.project.data.get('simulation') and not self.project.data.get('offline_replay'):
            from tkinter import messagebox
            messagebox.showinfo('合成演示', '演示使用预生成照片，不连接真实相机。请在引导中练习拍照后的复核流程。')
            return
        if self.camera_window is not None and not self.camera_window.closed:
            self.camera_window.window.lift()
            return self.camera_window
        from tkinter import messagebox
        from .acquisition import FolderInbox
        from .cameraui import CameraWindow
        try:
            self.context()  # Validate sample and target before opening the driver.
            folder = (self.project.path.parent / (self.project.path.stem + '_captures')).resolve()
            if self.inbox is not None and self.inbox.folder != folder and self.inbox.entries:
                raise ValueError('原照片来源还有待处理队列，请先恢复该来源完成处理，再切换实时相机。')
            if self.inbox is None or self.inbox.folder != folder:
                folder.mkdir(parents=True, exist_ok=True)
                self.inbox = FolderInbox(folder, include_existing=False)
                saved = self.project.data.get('capture_run', {})
                if saved.get('folder') == str(folder):
                    self.inbox.restore(saved.get('queue', []))
            self.folder.set(str(folder))
            self.acquisition_source = 'live'
            if not self.start_run():
                return
            if self.inbox.entries and self.project.data.get('acquisition_style') not in ('panorama', 'interleaved'):
                self.status.set('正在恢复已保存照片的处理队列，请完成后再打开实时相机。')
                return
            self.camera_window = CameraWindow(self)
            return self.camera_window
        except (ValueError, OSError) as exc:
            messagebox.showerror('实时相机', str(exc))

    def begin_centering(self, kind='target', detail='50x'):
        """Alignment-only live view at the exploration objective; it never photographs or queues anything."""
        from tkinter import messagebox
        from .cameraui import CameraWindow
        if self.busy or self.project is None or (self.project.data.get('simulation') and not self.project.data.get('offline_replay')):
            return
        if self.camera_window is not None and not self.camera_window.closed:
            self.camera_window.window.lift()
            return self.camera_window
        try:
            if not self.group.get().strip():
                raise ValueError('请先填写样品名称')
            if kind == 'target' and not self.active_target:
                raise ValueError('请先选择要看的 flake')
            self.camera_window = CameraWindow(self, centering=kind, detail=detail)
            return self.camera_window
        except (ValueError, OSError) as exc:
            messagebox.showerror('实时对位', str(exc))

    def begin_folder_capture(self):
        """Secondary entry for cameras controlled by external software."""
        if self.busy:
            return
        if self.project and self.project.data.get('simulation'):
            from tkinter import messagebox
            messagebox.showinfo('合成演示','当前已有待确认的模拟 50× 照片，可选用 DEMO Flake 1 后复核。真实采图请新建或打开真实项目。')
            return
        if self.project is None:
            self.new_project()
        if self.project is None:
            return
        if not self.group.get().strip():
            if not self.setup_open.get():
                self.toggle_setup()
            self.next_step.set('请先填写样品名称，用来区分不同芯片。')
            return
        if self.acquisition_source != 'folder':
            if self.inbox is not None and self.inbox.entries:
                from tkinter import messagebox
                messagebox.showinfo('备用来源', '请先处理完已拍照片，再切换文件夹来源。')
                return
            self.stop_run()
            self.folder.set('')
            self.inbox = None
        if not self.folder.get().strip():
            self.choose_folder()
        if not self.folder.get().strip():
            return
        self.start_run()
        if self.running and not self.paused and self.setup_open.get():
            self.toggle_setup()

    def import_photos(self):
        if self.busy:
            return
        if self.project and self.project.data.get('simulation'):
            from tkinter import messagebox
            messagebox.showinfo('合成演示','演示与真实照片分开保存。导入真实照片前，请新建或打开真实项目。')
            return
        if self.project is None:
            self.new_project()
        if self.project is not None:
            self.tabs.select(self.library_tab)
            self.open()

    def analyze_photo(self):
        if self.image is None or self.busy:
            return
        self.tabs.select(self.run_tab)
        self.preview()

    def open_calibration(self):
        if self.busy or not self.project or self.image is None:
            return
        from .calibrationui import Calibration
        Calibration(self)

    def open_colour_calibration(self):
        if self.busy or not self.project or not self.current_id:
            return
        if self.project.image(self.current_id)['settings']['objective'] not in ('10x', '50x'):
            return
        from .colourui import ColourCalibration
        ColourCalibration(self)

    def open_catalogue(self):
        if self.busy or not self.project:
            return
        from .catalogueui import CatalogueWindow
        return CatalogueWindow(self)

    def open_batch(self):
        if self.busy or not self.project:
            return
        from .batchui import BatchWindow
        BatchWindow(self)

    def create_demo(self):
        if self.busy:
            return
        from tkinter import filedialog,messagebox
        from .demo import create
        self.demo_previous_pause=self.paused
        try:
            if self.running:
                self.paused=True
                self.checkpoint_queue()
            folder=filedialog.askdirectory(title='选择空目录生成独立的合成演示项目')
            if not folder:
                self.paused=self.demo_previous_pause
                return
            self.persist_current()
            self.demo_job=True
            self.work(lambda:create(folder,log=lambda message:self.events.put(('log',message))),'demo_create')
        except (ValueError,OSError) as exc:
            self.demo_job=False
            self.paused=self.demo_previous_pause
            messagebox.showerror('合成演示',str(exc))

    def create_replay(self):
        if self.busy or self.camera_window is not None:
            return
        existing = getattr(self, 'replay_setup', None)
        if existing is not None and not existing.closed:
            existing.window.lift()
            return existing
        from .replayui import ReplaySetup
        self.replay_setup = ReplaySetup(self)
        return self.replay_setup

    def show_coverage(self):
        if self.busy or self.map_result is None or 'coverage' not in self.map_result:
            return
        if self.coverage_enabled.get():
            from .localmap import coverage_overlay
            if 'coverage_image' not in self.map_result:
                self.map_result['coverage_image']=coverage_overlay(self.map_result)
            self.show(self.map_result['coverage_image'])
        else:
            self.show(self.map_result['image'])
        stats=self.map_result['coverage_stats']
        overlap=100*stats['overlap_preview_px']/max(1,stats['covered_preview_px'])
        self.coverage_summary.set('预览中 %.1f%% 已拍区域有重复覆盖，最多 %d 张重叠。\n绿：1 次；黄：2 次；红：≥3 次。空白不是精确扫描边界。' % (overlap,stats['max_count']))

    def save_objective_plan(self):
        if self.busy or not self.project:
            return
        from .objectives import set_plan
        from tkinter import messagebox
        try:
            labels=[label.strip().lower() for label in self.planned_objectives.get().split(',') if label.strip()]
            set_plan(self.project,labels)
            self.project.save()
            self.update_run_state()
        except (ValueError,OSError) as exc:
            messagebox.showerror('计划倍率',str(exc))

    def advance_objective(self):
        if self.busy or not self.project or not self.active_target:
            return
        from .objectives import next_objective
        objective=next_objective(self.project,self.active_target,self.explore_lens.get())
        if objective:
            self.capture_lens.set(objective)
            self.checkpoint_queue()
            self.update_run_state()

    def switch_candidates(self):
        if self.busy or not self.project or not self.current_id:
            return
        record = self.project.image(self.current_id)
        # Display selection never overwrites the persisted ranking or its source IDs.
        self.populate_proposals(record.get('blob_proposals', []) if self.blobs_only.get()
                                else record.get('detection_proposals', []))
        detection = self.latest_detection
        if detection is not None:
            self.show(detection.get('blob_overlay', self.image) if self.blobs_only.get() else detection['overlay'])

    def show_detail(self):
        if self.busy or not self.project or not self.current_id:
            return
        if self.project.image(self.current_id)['settings']['objective'].lower() != '50x':
            return
        from .reviewui import DetailReview
        return DetailReview(self)

    def fit_view(self):
        if hasattr(self, 'display_image') and self.image is not None and not self.busy:
            self.show(self.display_image)

    def actual_size(self):
        if hasattr(self, 'display_image') and self.image is not None and not self.busy:
            self.show(self.display_image, 1)

    def show(self, bgr, scale=None):
        super().show(bgr, scale)
        if bgr is not None and hasattr(self, 'welcome'):
            self.welcome.place_forget()
            label = '探索地图' if self.map_result is not None else (
                self.project.image(self.current_id)['name'] if self.project and self.current_id
                else Path(getattr(self, 'current_path', '')).name)
            self.image_caption.set(label + '  ·  %.0f%%' % (100 / self.display_factor[0]))

    def attach_project(self, project):
        guide = getattr(self, 'guide', None)
        if guide is not None and guide.project_path != project.path:
            guide.close()
        super().attach_project(project)
        if getattr(self, 'ui_ready', False):
            self.planned_objectives.delete(0,'end')
            self.planned_objectives.insert(0,','.join(project.data.get('objective_plan',['10x','50x'])))
            if self.image is None:
                self.welcome.place(relx=.5, rely=.5, anchor='center')
            self.update_run_state()

    def select(self, event=None):
        super().select(event)
        if getattr(self, 'ui_ready', False) and self.image is not None:
            self.blobs_only.set(False)
            self.status.set('滚轮缩放，右键拖动；点击“识别候选”寻找 flake。区域标注位于高级工具。')
            self.update_run_state()

    def populate_proposals(self, rows=None):
        super().populate_proposals(rows)
        if not hasattr(self, 'candidate_hint'):
            return
        for index, proposal in enumerate(self.proposal_rows):
            if proposal.get('source') != 'rhombo':
                self.proposals.item(str(index), text='候选 %s' % proposal['candidate_id'])
        analyzed = self.latest_detection is not None or self.preview_result is not None or (
            self.project and self.current_id and 'detection_proposals' in self.project.image(self.current_id))
        self.candidate_hint.set('找到 %d 个候选，点击查看后保留。' % len(self.proposal_rows)
                                if self.proposal_rows else ('未找到候选，可到高级工具调整识别参数。' if analyzed
                                                         else '点击图像上方“识别候选”开始分析。'))

    def refresh_map_choices(self):
        super().refresh_map_choices()
        if not getattr(self, 'ui_ready', False):
            return
        if self.map_result is None:
            self.coverage_summary.set('')
        observation = self.project.data.get('local_map', {}).get('observations', {}).get(self.current_id, {}) if self.project else {}
        descriptions = {
            'new_component': '这是一个新区域的起点。继续拍摄有重叠的相邻视野即可扩展地图。',
            'unconnected': '尚未找到可靠重叠，已保留为独立区域。可补拍过渡视野或手动修正。',
            'conflict': '多张参考图的位置存在冲突，请检查拼接后手动修正。',
            'located': '已找到重叠视野并加入地图，请检查拼接接缝。',
            'revisit': '这张照片与已探索视野基本重合，已记录为回访。',
            'manual': '已使用人工指定的位置。',
            'stale': '图片分组或排除区域已更改，请重新定位。',
            'already_placed': '已保留之前确定的位置。',
        }
        from .localmap import rotated_text
        self.map_status.set(rotated_text(observation) or descriptions.get(observation.get('status'), '新探索照片会自动定位；已有照片可点击“整理”。'))

    def handle_result(self, kind, result):
        if kind == 'replay_create':
            self.replay_job = False
            self.attach_project(result)
            self.group.set('离线测试')
            self.status.set(result.data['simulation_warning'])
            self.start_flow()
            return True
        if kind == 'error':
            if getattr(self, 'replay_job', False):
                self.replay_job = False
                self.paused = self.replay_previous_pause
            guide = getattr(self, 'guide', None)
            if guide is not None and getattr(guide, 'export_pending', False):
                guide.export_pending = False
                guide.notice.set('导出未完成：' + str(result) + '。可选择另一个空目录重试。')
        if kind == 'guided_export':
            self.status.set('报告已导出：' + str(result['directory']) + '/index.html')
            guide = getattr(self, 'guide', None)
            if guide is not None and not guide.closed:
                guide.export_pending = False
                guide.exported = result['directory']
                guide.go('done')
            return True
        handled = super().handle_result(kind, result)
        if kind == 'demo_create' and handled:
            self.start_flow()
        if getattr(self, 'ui_ready', False):
            if kind == 'map_preview':
                self.show_coverage()
                self.status.set('当前区域共 %d 个视野。黄色边框为选中视野；双击 flake 标记可选用。' % len(result['tiles']))
                for item in self.map_targets.get_children():
                    if self.map_targets.item(item, 'values') == ('none confirmed',):
                        self.map_targets.item(item, values=('暂无',))
            elif kind == 'preview':
                self.status.set('找到 %d 个候选。点击候选查看，保留后在当前位置切换物镜拍照。' % len(result['candidates']))
                self.blobs_only.set(False)
            self.update_run_state()
        return handled

    def start_roi(self, event):
        # Browsing or panning never creates an analysis region implicitly.
        if hasattr(self, 'library_tab') and self.tabs.select() != str(self.regions_tab):
            return
        super().start_roi(event)

    def update_run_state(self):
        super().update_run_state()
        if not getattr(self, 'ui_ready', False):
            return
        target = next((c for c in self.project.data['candidates'] if c['id'] == self.active_target), None) if self.project else None
        if not self.project:
            phase, hint = '欢迎使用', '先新建或打开项目。没有新照片也可以导入现有照片试用。'
        elif self.busy:
            phase, hint = '正在处理照片…', '处理完成后即可继续选择候选和检查照片。'
        elif self.running and self.paused:
            phase, hint = '采集已暂停', '点击“实时取景／拍照”重新打开相机；备用文件夹来源可在采集设置中恢复。'
            if self.pause_reason:
                hint = '暂停原因：' + self.pause_reason + '\n修正后点击“继续采集”。'
        elif target:
            phase, hint = '拍摄 ' + target['name'], '手动切换物镜并同步下方倍率，对焦拍照；检查新照片后确认归属。'
        elif self.running:
            phase, hint = '正在探索 · ' + self.capture_lens.get(), '手动移动、对焦并保存照片。新照片会自动识别；选中候选后点击“保留”。'
        else:
            phase, hint = '准备探索', '打开实时相机，手动移动、对焦并拍照。已有照片与外部相机文件夹保留为备用入口。'
        self.phase.set(phase)
        if self.project and self.project.data.get('simulation'):
            hint='合成演示，比例尺不可用于真实显微镜。\n已有 DEMO Flake 1 与待确认的 50× 照片：在下方选择照片，进入并排复核。也可直接查看地图和结果库。'
            if self.project.data.get('offline_replay'):
                hint = '离线采集验收：用回放练习同一采集流程；照片和结论不属于本次实机采集。'
        self.next_step.set(hint)
        self.flake_label.set('当前：' + (target['name'] if target else '尚未选定 flake'))
        self.project_caption.set(('合成演示 · ' if self.project and self.project.data.get('simulation') else '')+
                                 (self.project.path.stem + ' · 自动保存' if self.project else '尚未打开项目'))
        self.begin_button.configure(text='实时取景／拍照…')
        if self.project and self.project.data.get('simulation'):
            self.begin_button.configure(text='演示操作提示')
            if self.project.data.get('offline_replay'):
                self.project_caption.set('离线回放验收 · ' + self.project.path.stem)
                self.begin_button.configure(text='打开离线取景／抓拍…')
        enabled = lambda widget, value: widget.configure(state='normal' if value else 'disabled')
        enabled(self.begin_button, not self.busy)
        enabled(self.pause_button, self.running and not self.paused)
        enabled(self.stop_button, self.running)
        enabled(self.keep_button, not self.busy and self.project is not None and bool(self.proposals.selection()))
        enabled(self.use_button, not self.busy and bool(self.run_target_ids))
        enabled(self.return_button, not self.busy and target is not None)
        from .objectives import checklist,next_objective
        progress=checklist(self.project,self.active_target) if self.project and self.active_target else []
        words={'captured':'已拍','pending':'待确认','retake':'需重拍','missing':'未拍'}
        self.objective_status.set(' · '.join(r['objective']+' '+words[r['state']] for r in progress))
        objective=next_objective(self.project,self.active_target,self.explore_lens.get()) if progress else None
        incomplete=any(r['state'] in ('missing','retake') for r in progress)
        self.next_objective_button.configure(text='我已切换到 %s → 同步拍摄倍率' % objective if objective else
                                             '计划含低于探索倍率的照片，请检查倍率设置' if incomplete else '各倍率已拍或待确认，可继续探索')
        enabled(self.next_objective_button,not self.busy and objective is not None)
        association = self.project.image(self.current_id).get('flake_association', {}) if self.project and self.current_id else {}
        record = self.project.image(self.current_id) if self.project and self.current_id else {}
        summary = record.get('analysis_summary', {})
        mode = summary.get('mode', 'contrast')
        self.proposals.configure(displaycolumns=('area', 'contrast', 'layers', 'core') if mode == 'rhombo' and not self.blobs_only.get()
                                 else ('area', 'contrast'))
        warning = record.get('capture_analysis_error') or record.get('batch_analysis_error') or record.get('detail_warning') or record.get('screening_warning')
        self.analysis_label.set('识别模式：' + {'rhombo': 'rhombo 排序', 'detail50': '50× 详细分析', 'contrast': '普通对比度候选'}.get(mode, mode)
                                + ('\n回退原因：' + warning if warning else ''))
        if record.get('analysis_pending'):
            self.analysis_label.set('原图已保存 · 后台待识别，可继续采图或检查其他照片')
        diagnostics = record.get('colour_diagnostics')
        if diagnostics:
            drift = diagnostics['substrate']
            self.analysis_label.set(self.analysis_label.get()+'\n实验颜色版本：'+diagnostics['name']+
                (' · 基底颜色/强度变化，请检查' if drift['warning'] or drift['exposure_warning'] else ''))
        report = record.get('detail_analysis')
        self.detail_label.set('50×：clean area %.1f µm² · %s · 实验结果，需复核' % (report['clean_um2'], report['verdict']['tier'])
                              if report else '50× 照片可运行详细分析；缺少标定时仍保留普通候选。')
        if record.get('settings', {}).get('objective', '').lower() == '50x':
            self.detail_info.pack(fill='x', pady=5)
            self.detail_button.pack(fill='x')
        else:
            self.detail_info.pack_forget()
            self.detail_button.pack_forget()
        enabled(self.detail_button, record.get('settings', {}).get('objective', '').lower() == '50x' and not self.busy)
        enabled(self.calibration_button, self.project is not None and self.image is not None and not self.busy)
        enabled(self.colour_button, self.project is not None and self.current_id is not None and not self.busy
                and record.get('settings', {}).get('objective') in ('10x', '50x'))
        enabled(self.blobs_button, mode == 'rhombo' and not self.busy)
        reviewable = bool(self.pending.curselection()) or association.get('status') == 'pending'
        enabled(self.accept_button, not self.busy and reviewable)
        enabled(self.reject_button, not self.busy and reviewable)
        # Empty sessions should offer a starting point, rather than empty tables.
        for section, visible in ((self.candidate_section, self.image is not None),
                                 (self.detail_section, bool(self.run_target_ids or self.pending_ids)),
                                 (self.detail_report_section, record.get('settings', {}).get('objective', '').lower() == '50x')):
            if visible and not section.winfo_manager():
                section.pack(fill='x', pady=(0, 8), before=self.return_button)
            elif not visible and section.winfo_manager():
                section.pack_forget()
        for button in self.view_buttons:
            enabled(button, self.image is not None and not self.busy)
        self.root.after_idle(self.resize_sidebar)

    def page_changed(self, event=None):
        if not self.ui_ready:
            return
        selected = self.tabs.select()
        if self.advanced.get() and selected not in self.expert_tabs:
            # Actions such as selecting a map flake return to the daily workspace.
            self.advanced.set(False)
            self.toggle_advanced()
            self.tabs.select(selected)
        elif not self.advanced.get() and selected in self.expert_tabs:
            self.advanced.set(True)
            self.toggle_advanced()
            self.tabs.select(selected)
        self.sidebar_canvas.yview_moveto(0)
        self.root.after_idle(self.resize_sidebar)
        if self.tabs.select() == str(self.map_tab) and self.map_result is None and not self.busy:
            self.show_map()
        elif self.tabs.select() == str(self.run_tab) and self.map_result is not None:
            self.show(self.image)

    def show_log(self):
        popup = tk.Toplevel(self.root)
        popup.title('运行记录')
        popup.geometry('760x420')
        text = tk.Text(popup, wrap='word', padx=12, pady=12)
        text.pack(fill='both', expand=True)
        text.insert('end', self.run_log.get('1.0', 'end'))
        text.configure(state='disabled')
        ttk.Button(popup, text='关闭', command=popup.destroy).pack(pady=8)
