"""Camera calibration notebook: samples, empirical path and substrate diagnostics."""
from copy import deepcopy
import json
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import numpy as np

from . import colourcal as CC
from .images import read_image
from .review import invalidate
from .reviewui import PhotoPane


class ColourCalibration:
    def __init__(self, app):
        self.app, self.image_id = app, app.current_id
        app.persist_current()
        self.was_paused = app.paused
        app.paused = True
        self.window = tk.Toplevel(app.root)
        self.window.title('本机颜色路径 · 校准与诊断')
        self.window.geometry('%dx%d' % (max(1100, min(1420, app.root.winfo_screenwidth()-60)),
                                       max(720, min(920, app.root.winfo_screenheight()-100))))
        self.window.minsize(1100, 720)
        self.window.transient(app.root)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        top = ttk.Frame(self.window, padding=8)
        top.pack(fill='x')
        ttk.Label(top, text='设备/相机设置标记').pack(side='left')
        self.camera = tk.StringVar(value=app.project.data.get('camera_setup', 'local-microscope'))
        ttk.Entry(top, textvariable=self.camera, width=24).pack(side='left', padx=5)
        ttk.Button(top, text='保存标记', command=self.save_camera).pack(side='left')
        self.images = [r['id'] for r in app.project.data['images'] if r['settings']['objective'] in ('10x', '50x')]
        self.image_choice = ttk.Combobox(top, state='readonly', values=[app.project.image(i)['settings']['objective']+' | '+app.project.image(i)['name'] for i in self.images], width=45)
        self.image_choice.pack(side='right')
        self.image_choice.current(self.images.index(self.image_id))
        self.image_choice.bind('<<ComboboxSelected>>', self.image_changed)
        self.scope_label = tk.StringVar()
        ttk.Label(self.window, textvariable=self.scope_label, padding=(8, 0, 8, 6), wraplength=1250).pack(fill='x')
        self.body = ttk.Panedwindow(self.window, orient='horizontal')
        self.body.pack(fill='both', expand=True, padx=8)
        self.pane = PhotoPane(self.body, self.select_roi, lambda: 'exclude')
        self.body.add(self.pane, weight=1)
        controls = ttk.Frame(self.body)
        self.body.add(controls, weight=1)
        self.tabs = ttk.Notebook(controls)
        self.tabs.pack(fill='both', expand=True)
        self.samples_tab, self.path_tab, self.drift_tab = [ttk.Frame(self.tabs, padding=8) for _ in range(3)]
        for page, name in zip((self.samples_tab, self.path_tab, self.drift_tab), ('样本', '路径与验证', '基底漂移')):
            self.tabs.add(page, text=name)
        self._samples_page()
        self._path_page()
        self._drift_page()
        self.status = tk.StringVar(value='样本以原图为单位分离拟合/验证；颜色路径始终按实验结果保存。')
        ttk.Label(self.window, textvariable=self.status, padding=8, wraplength=1250).pack(fill='x')
        ttk.Button(self.window, text='关闭并返回', command=self.close).pack(anchor='e', padx=8, pady=(0, 8))
        self.roi = tk.StringVar()
        # Created before the sample entry is bound, so switching images is explicit.
        self.roi_entry.configure(textvariable=self.roi)
        self.original_substrates = {}
        self.job_timer = None
        self.image_changed()
        self.fit_timer = self.window.after_idle(self.pane.fit)

    def record(self):
        return self.app.project.image(self.image_id)

    def _samples_page(self):
        p = self.samples_tab
        ttk.Label(p, text='拖框选择均匀台阶内部，或填写原图 x,y,w,h。\n50× 种子点周围 10×10 像素可作起始框，请检查均匀性。', wraplength=500).pack(fill='x')
        self.roi_entry = ttk.Entry(p)
        self.roi_entry.pack(fill='x', pady=5)
        row = ttk.Frame(p)
        row.pack(fill='x')
        self.pick_kind = tk.StringVar(value='terrace')
        ttk.Radiobutton(row, text='选台阶框', variable=self.pick_kind, value='terrace').pack(side='left')
        ttk.Radiobutton(row, text='选裸基底框', variable=self.pick_kind, value='substrate').pack(side='left')
        ttk.Button(row, text='替换此照片基底框', command=self.apply_substrate).pack(side='right')
        row = ttk.Frame(p)
        row.pack(fill='x', pady=6)
        ttk.Label(row, text='层数参考').pack(side='left')
        self.layers = tk.StringVar()
        ttk.Entry(row, textvariable=self.layers, width=8).pack(side='left', padx=4)
        self.role = ttk.Combobox(row, state='readonly', values=['拟合', '独立验证'], width=12)
        self.role.current(0)
        self.role.pack(side='left', padx=8)
        self.trusted = tk.BooleanVar(value=False)
        ttk.Checkbutton(p, text='层数来自独立测量（如 AFM）；其他 agent 的识别不要勾选', variable=self.trusted).pack(anchor='w')
        ttk.Label(p, text='参考来源 / 测量记录（必填）').pack(anchor='w', pady=(5, 0))
        self.source = tk.StringVar()
        ttk.Entry(p, textvariable=self.source).pack(fill='x', pady=4)
        self.add_button = ttk.Button(p, text='提取并记录样本', style='Accent.TButton', command=self.add)
        self.add_button.pack(fill='x', pady=3)
        ttk.Button(p, text='恢复打开时的基底区域', command=self.restore_substrate).pack(fill='x', pady=3)
        self.sample_table = ttk.Treeview(p, columns=('layer', 'role', 'reference', 'distance'), show='tree headings', height=7, selectmode='browse')
        self.sample_table.heading('#0', text='当前条件下的样本')
        for key, name, width in [('layer', 'N参考', 55), ('role', '用途', 70), ('reference', '来源', 70), ('distance', '路径距离', 75)]:
            self.sample_table.heading(key, text=name)
            self.sample_table.column(key, width=width, minwidth=45)
        self.sample_table.column('#0', width=150, minwidth=70)
        self.sample_table.pack(fill='both', expand=True, pady=5)
        self.sample_table.bind('<<TreeviewSelect>>', self.inspect_sample)
        ttk.Button(p, text='删除所选样本（历史版本保留）', command=self.remove).pack(fill='x')

    def _path_page(self):
        p = self.path_tab
        self.name = tk.StringVar(value='local-colour-v1')
        ttk.Entry(p, textvariable=self.name).pack(fill='x')
        row = ttk.Frame(p)
        row.pack(fill='x', pady=5)
        ttk.Label(row, text='颜色容差').pack(side='left')
        self.tolerance = tk.StringVar(value='.06')
        ttk.Entry(row, textvariable=self.tolerance, width=8).pack(side='left', padx=5)
        self.experimental = tk.BooleanVar(value=False)
        ttk.Checkbutton(p, text='将待验证参考用于实验拟合（仅限源图片试用）', variable=self.experimental).pack(anchor='w')
        ttk.Button(p, text='生成新版本（不会自动启用）', command=self.build).pack(fill='x', pady=4)
        self.versions = ttk.Combobox(p, state='readonly')
        self.versions.pack(fill='x', pady=4)
        self.versions.bind('<<ComboboxSelected>>', lambda e: self.refresh())
        row = ttk.Frame(p)
        row.pack(fill='x')
        ttk.Button(row, text='启用所选版本', command=self.enable).pack(side='left')
        ttk.Button(row, text='停用本机版本', command=self.disable).pack(side='left', padx=5)
        ttk.Button(row, text='导出…', command=self.export).pack(side='right')
        ttk.Button(row, text='导入…', command=self.import_bundle).pack(side='right', padx=5)
        self.plot = tk.Canvas(p, width=480, height=180, background='white', highlightthickness=0)
        self.plot.pack(fill='both', expand=True, pady=7)
        self.plot.bind('<Configure>', lambda e: self.draw_plot())
        self.metrics = tk.StringVar()
        ttk.Label(p, textvariable=self.metrics, wraplength=500).pack(fill='x')
        self.validation_table = ttk.Treeview(p, columns=('ref', 'pred', 'source', 'state', 'error'), show='headings', height=4)
        for key, label in [('ref', 'N参考'), ('pred', 'N路径'), ('source', '来源'), ('state', '状态'), ('error', '|误差|')]:
            self.validation_table.heading(key, text=label)
            self.validation_table.column(key, width=85, minwidth=50)
        self.validation_table.pack(fill='x', pady=4)
        ttk.Button(p, text='查看版本警告与来源', command=self.inspect_version).pack(fill='x')

    def _drift_page(self):
        p = self.drift_tab
        ttk.Label(p, text='同一条件下，以一个已记录样本的裸基底为参照。\nR/G、B/G 相对变化超过 5% 或平均强度变化超过 15% 提示检查。\n仅做诊断，不自动调整白平衡或曝光。', wraplength=500).pack(fill='x')
        self.reference = ttk.Combobox(p, state='readonly')
        self.reference.pack(fill='x', pady=6)
        self.reference.bind('<<ComboboxSelected>>', lambda e: self.draw_drift())
        self.drift_table = ttk.Treeview(p, columns=('rg', 'bg', 'level', 'warning'), show='tree headings', height=10)
        self.drift_table.heading('#0', text='照片')
        self.drift_table.column('#0', width=140, minwidth=75)
        for key, label in [('rg', 'R/G Δ%'), ('bg', 'B/G Δ%'), ('level', '强度 Δ%'), ('warning', '检查')]:
            self.drift_table.heading(key, text=label)
            self.drift_table.column(key, width=75, minwidth=55)
        self.drift_table.pack(fill='both', expand=True)

    def samples(self):
        try:
            current = CC.scope(self.app.project, self.record())
        except ValueError:
            return []
        return [s for s in CC.state(self.app.project)['samples'] if s['scope'] == current]

    def selected_version(self):
        index = self.versions.current()
        versions = CC.state(self.app.project)['versions']
        return versions[index] if 0 <= index < len(versions) else None

    def image_changed(self, event=None):
        if self.app.busy:
            self.image_choice.current(self.images.index(self.image_id))
            return
        self.image_id = self.images[self.image_choice.current()]
        record = self.record()
        self.original_substrates.setdefault(self.image_id, deepcopy(record.get('substrate_rois', [])))
        self.substrate_roi = None
        roi = record.get('measurement_rois', [None])[-1] if record.get('measurement_rois') else None
        if roi is None and record.get('detail_seed_xy'):
            x, y = record['detail_seed_xy']
            roi = [max(0, int(x)-5), max(0, int(y)-5), 10, 10]
        self.roi.set(','.join(str(v) for v in roi) if roi else '')
        image = read_image(self.app.project.asset(record['file']))
        self.pane.load(image, self.image_id, record['settings']['objective']+' · '+record['name'])
        versions = CC.state(self.app.project)['versions']
        self.versions['values'] = [v['name']+' · '+v['scope']['objective'] for v in versions]
        active = CC.state(self.app.project)['active'].get(record['settings']['objective'])
        index = next((i for i, v in enumerate(versions) if v['id'] == active), None)
        if index is not None:
            self.versions.current(index)
        else:
            self.versions.set('')
        self.refresh()

    def select_roi(self, mode, roi):
        if self.app.busy:
            return
        if self.pick_kind.get() == 'terrace':
            self.roi.set(','.join(str(v) for v in roi))
            self.pane.boxes = [[*roi, 'lime']]
        else:
            self.substrate_roi = list(roi)
            self.pane.boxes = [[*roi, 'cyan']]
        self.pane.render(self.pane.scale)

    def apply_substrate(self):
        if self.app.busy:
            return
        if self.substrate_roi is None:
            return self.error(ValueError('先选择“选裸基底框”并在左图拖框'))
        self.record()['substrate_rois'] = [list(self.substrate_roi)]
        self.source_changed()

    def restore_substrate(self):
        if self.app.busy:
            return
        self.record()['substrate_rois'] = deepcopy(self.original_substrates[self.image_id])
        self.source_changed()

    def source_changed(self):
        invalidate(self.record())
        if self.image_id == self.app.current_id:
            self.app.substrate_rois = deepcopy(self.record()['substrate_rois'])
        self.app.project.save()
        self.status.set('此照片基底区域已更新；旧分析失效，已有校准样本保留其提取时的测量快照。')

    def add(self):
        if self.app.busy:
            return
        try:
            from .project import Project
            roi = [int(v.strip()) for v in self.roi.get().split(',')]
            layers, role, trusted, source = float(self.layers.get()), 'fit' if self.role.current() == 0 else 'validation', self.trusted.get(), self.source.get()
            project = Project(self.app.project.path, deepcopy(self.app.project.data))
            image_id = self.image_id
            def calculate():
                sample = CC.add_sample(project, image_id, roi, layers, role, trusted, source)
                project.save()
                return project, sample, self.sample_received
            self.app.work(calculate, 'colour_sample')
            self.add_button.configure(state='disabled')
            self.status.set('正在后台提取颜色样本…')
            self.job_timer = self.window.after(150, self.wait_job)
        except (ValueError, OSError, TypeError) as exc:
            self.error(exc)

    def sample_received(self, sample):
        self.status.set('已记录 %s：RGB C=%s。IQR=%s，混合台阶应缩小选区重取。' % (sample['image_name'],
            np.round(sample['contrast'], 4), np.round(sample['contrast_iqr'], 4)))
        self.refresh()

    def wait_job(self):
        if self.app.busy:
            self.job_timer = self.window.after(150, self.wait_job)
        else:
            self.job_timer = None
            self.add_button.configure(state='normal')
            if self.status.get() == '正在后台提取颜色样本…':
                self.status.set(self.app.status.get())

    def build(self):
        if self.app.busy:
            return
        try:
            version = CC.build_version(self.app.project, CC.scope(self.app.project, self.record()), self.name.get(),
                                       float(self.tolerance.get()), self.experimental.get())
            self.app.project.save()
            self.versions['values'] = [v['name']+' · '+v['scope']['objective'] for v in CC.state(self.app.project)['versions']]
            self.versions.current(len(CC.state(self.app.project)['versions'])-1)
            self.status.set('已生成实验版本，未自动启用。先检查独立验证和颜色漂移。')
            self.refresh()
            self.tabs.select(self.path_tab)
        except (ValueError, OSError) as exc:
            self.error(exc)

    def enable(self):
        if self.app.busy:
            return
        version = self.selected_version()
        if version is None:
            return
        CC.set_active(self.app.project, version['scope']['objective'], version['id'])
        self.app.project.save()
        self.status.set('已启用 %s；%s。旧分析已清除，请重新分析。' % (version['name'],
                         '含待验证参考，仅可用于源图片' if version['source_only'] else '实验路径，仍需独立验证'))
        self.refresh()

    def disable(self):
        if self.app.busy:
            return
        CC.set_active(self.app.project, self.record()['settings']['objective'], None)
        self.app.project.save()
        self.status.set('已停用当前物镜的本机版本，回到原有 profile 配置；50× 无本机路径时不输出层数。')
        self.refresh()

    def save_camera(self):
        if self.app.busy:
            return
        if not self.camera.get().strip():
            return self.error(ValueError('设备/相机设置标记不能为空'))
        if self.app.project.data.get('camera_setup', 'local-microscope') != self.camera.get().strip():
            self.app.project.data['camera_setup'] = self.camera.get().strip()
            for record in self.app.project.data['images']:
                invalidate(record)
            self.app.project.save()
        self.status.set('设备标记已保存；旧条件的样本和版本保留，条件不符的版本不会应用。')
        self.refresh()

    def remove(self):
        if self.app.busy:
            return
        if self.sample_table.selection():
            CC.remove_sample(self.app.project, self.sample_table.selection()[0])
            self.app.project.save()
            self.refresh()

    def inspect_sample(self, event=None):
        if not self.sample_table.selection():
            return
        sample = next(s for s in self.samples() if s['id'] == self.sample_table.selection()[0])
        self.status.set('来源：%s | RGB C=%s | IQR=%s | 基底RGB=%s' %
                        (sample['source'], np.round(sample['contrast'], 4), np.round(sample['contrast_iqr'], 4), np.round(sample['substrate_rgb'], 1)))

    def inspect_version(self):
        version = self.selected_version()
        if version:
            messagebox.showinfo('实验版本与来源', '\n'.join(version['warnings'])+'\n\n'+json.dumps(version['scope'], ensure_ascii=False, indent=2)
                                +'\n拟合来源：\n'+'\n'.join(s['image_name']+' / '+s['source'] for s in version['source_samples'] if s['id'] in version['fit_ids']), parent=self.window)

    def export(self):
        version = self.selected_version()
        if version:
            path = filedialog.asksaveasfilename(parent=self.window, defaultextension='.json', title='导出独立校准包（请选择新文件名）')
            if path:
                try:
                    CC.export_version(version, path)
                except (ValueError, OSError) as exc:
                    self.error(exc)

    def import_bundle(self):
        if self.app.busy:
            return
        path = filedialog.askopenfilename(parent=self.window, filetypes=[('校准包', '*.json')])
        if path:
            try:
                CC.import_version(self.app.project, path)
                self.app.project.save()
                self.versions['values'] = [v['name']+' · '+v['scope']['objective'] for v in CC.state(self.app.project)['versions']]
                self.versions.current(len(CC.state(self.app.project)['versions'])-1)
                self.status.set('校准包已导入，未启用；请检查来源和适用条件。')
                self.refresh()
            except (ValueError, OSError, KeyError, TypeError) as exc:
                self.error(exc)

    def refresh(self):
        try:
            s = CC.scope(self.app.project, self.record())
            self.scope_label.set('%s · %d×%d · graphite / %g nm · %g µm/px · %s' %
                                 (s['objective'], s['width'], s['height'], s['oxide_nm'], s['pixel_um'], s['camera_setup']))
        except ValueError as exc:
            self.scope_label.set(str(exc))
        values = [v['name']+' · '+v['scope']['objective'] for v in CC.state(self.app.project)['versions']]
        self.versions['values'] = values
        samples = self.samples()
        self.sample_table.delete(*self.sample_table.get_children())
        version = self.selected_version()
        profile = version['profile'] if version else None
        try:
            compatible = version is None or version['scope'] == CC.scope(self.app.project, self.record())
        except ValueError:
            compatible = False
        if not compatible:
            profile = None
        if version is None and profile is None and self.record()['settings']['objective'] == '10x':
            from .. import rhombo as RH
            profile = dict(path={'10x': RH.PATH['10x']}, path_layers={'10x': RH.PATH_LAYERS['10x']}, tol={'10x': RH.TOL['10x']})
        for sample in samples:
            result = CC.evaluate(sample['contrast'], profile, sample['scope']['objective']) if profile and sample['scope']['objective'] in profile['path'] else None
            self.sample_table.insert('', 'end', iid=sample['id'], text=sample['image_name'], values=(sample['layers'],
                '拟合' if sample['role']=='fit' else '验证', '独立测量' if sample['trusted'] else '待验证',
                '%.4f' % result['path_distance'] if result else '无本机路径'))
        self.reference['values'] = [s['image_name']+' / '+str(s['layers'])+'L' for s in samples]
        if samples:
            self.reference.current(0 if self.reference.current() < 0 or self.reference.current() >= len(samples) else self.reference.current())
        else:
            self.reference.set('')
        self.validation_table.delete(*self.validation_table.get_children())
        if version:
            metrics = version['metrics']
            active = CC.state(self.app.project)['active'].get(version['scope']['objective']) == version['id']
            self.metrics.set('%s%s | 独立参考 %d 条/%d 张图，路径内 %d 条；路径内 MAE=%s 层。\n%s；不声称准确度。' %
                ('已启用' if active else '未启用', '，当前条件不匹配' if not compatible else '', metrics['independent_count'],
                 metrics.get('independent_image_count', 0), metrics['on_path_count'],
                 '无数据' if metrics['mean_absolute_error_layers'] is None else '%.2f' % metrics['mean_absolute_error_layers'],
                 '待验证参考版本仅限源图片' if version['source_only'] else '实验版本，验证覆盖仍需检查'))
            for row in version['validation']:
                self.validation_table.insert('', 'end', values=(row['reference_layers'],
                    '—' if row['layers'] is None else '%.2f' % row['layers'], '独立测量' if row['trusted'] else '待验证',
                    {'on_path': '路径内', 'off_path': '偏离路径', 'outside_support': '超出支持范围'}[row['status']],
                    '—' if row['absolute_error_layers'] is None else '%.2f' % row['absolute_error_layers']))
        else:
            self.metrics.set('尚无本机版本。10× 距离可对照原相机路径，不能证明本机准确度；50× 不借用原 100× 路径。')
        self.draw_plot()
        self.draw_drift()

    def draw_plot(self):
        canvas = self.plot
        canvas.delete('all')
        version, samples = self.selected_version(), self.samples()
        if version:
            try:
                compatible = version['scope'] == CC.scope(self.app.project, self.record())
            except ValueError:
                compatible = False
            if not compatible:
                canvas.create_text(15, 15, text='所选历史版本与当前图片条件不匹配。\n不混合显示不同条件的样本。', anchor='nw')
                return
        if not samples and not version:
            canvas.create_text(15, 15, text='记录样本后，显示 N参考 与 RGB 对比度。', anchor='nw')
            return
        objective = self.record()['settings']['objective']
        profile = version['profile'] if version else None
        points = [(s['layers'], s['contrast']) for s in samples]
        if profile:
            points += list(zip(profile['path_layers'][objective], profile['path'][objective]))
        xmax = max(1, max(p[0] for p in points))
        ymin, ymax = min(0, min(min(p[1]) for p in points)), max(.05, max(max(p[1]) for p in points))
        width, height = max(300, canvas.winfo_width()), max(140, canvas.winfo_height())
        xy = lambda n, c: (40+n/xmax*(width-70), height-28-(c-ymin)/max(.05, ymax-ymin)*(height-55))
        canvas.create_line(40, 20, 40, height-28, width-15, height-28, fill='#777')
        canvas.create_text(45, 10, text='RGB C（R红 / G绿 / B蓝） · 实心拟合 / 空心验证', anchor='nw')
        canvas.create_text(width-30, height-12, text='N参考')
        for c in np.linspace(ymin, ymax, 4):
            y = xy(0, c)[1]
            canvas.create_text(35, y, text='%.2f' % c, anchor='e')
            canvas.create_line(40, y, width-15, y, fill='#eeeeee')
        for ch, color in enumerate(('#c42b36', '#218344', '#286bc6')):
            if profile:
                line = [v for n, c in zip(profile['path_layers'][objective], profile['path'][objective]) for v in xy(n, c[ch])]
                canvas.create_line(*line, fill=color, width=2)
            for sample in samples:
                x, y = xy(sample['layers'], sample['contrast'][ch])
                canvas.create_oval(x-3, y-3, x+3, y+3, outline=color, fill=color if sample['role']=='fit' else 'white')
        for n in sorted({0., *[p[0] for p in points]}):
            canvas.create_text(xy(n, 0)[0], height-15, text='%g' % n)

    def draw_drift(self):
        self.drift_table.delete(*self.drift_table.get_children())
        samples = self.samples()
        if not samples:
            return
        index = max(0, self.reference.current())
        for row in CC.drift(samples, samples[index]):
            self.drift_table.insert('', 'end', text=row['image_name'], values=(
                '%.1f' % (100*row['relative_change'][0]), '%.1f' % (100*row['relative_change'][1]),
                '%.1f' % (100*row['intensity_change']), '颜色' if row['warning'] else ('强度' if row['exposure_warning'] else '—')))

    def error(self, exc):
        messagebox.showerror('颜色校准', str(exc), parent=self.window)

    def close(self):
        if self.app.busy:
            messagebox.showinfo('正在提取', '请等待当前样本提取完成后关闭。', parent=self.window)
            return
        self.window.after_cancel(self.fit_timer)
        if self.job_timer:
            self.window.after_cancel(self.job_timer)
        self.app.latest_detection = None
        self.app.preview_result = None
        self.app.populate_proposals()
        self.app.refresh_regions()
        self.app.show(self.app.image)
        self.app.paused = self.was_paused
        self.app.update_run_state()
        self.window.grab_release()
        self.window.destroy()
