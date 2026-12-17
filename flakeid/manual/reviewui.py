"""Low/high objective comparison with explicit terrace selection and separate reviews."""
from copy import deepcopy
import tkinter as tk
from tkinter import messagebox, ttk

import cv2
from PIL import Image, ImageTk

from .images import read_image
from .review import associate, invalidate, review_quality, set_seed
from .register import objective_magnification


class PhotoPane(ttk.Frame):
    def __init__(self, parent, action=None, tool=None):
        super().__init__(parent)
        self.action, self.tool = action, tool
        self.image, self.key, self.scale = None, None, 1.0
        self.seed, self.boxes, self.drag = None, [], None
        row = ttk.Frame(self)
        row.pack(fill='x')
        self.title = tk.StringVar()
        ttk.Label(row, textvariable=self.title).pack(side='left')
        ttk.Button(row, text='适应', command=self.fit).pack(side='right')
        ttk.Button(row, text='1:1', command=lambda: self.render(1)).pack(side='right')
        view = ttk.Frame(self)
        view.pack(fill='both', expand=True)
        view.rowconfigure(0, weight=1)
        view.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(view, background='#202027', highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky='nsew')
        xbar = ttk.Scrollbar(view, orient='horizontal', command=self.canvas.xview)
        ybar = ttk.Scrollbar(view, orient='vertical', command=self.canvas.yview)
        xbar.grid(row=1, column=0, sticky='ew')
        ybar.grid(row=0, column=1, sticky='ns')
        self.canvas.configure(xscrollcommand=xbar.set, yscrollcommand=ybar.set)
        self.canvas.bind('<MouseWheel>', self.zoom)
        for button in (2, 3):
            self.canvas.bind('<ButtonPress-%d>' % button, lambda e: self.canvas.scan_mark(e.x, e.y))
            self.canvas.bind('<B%d-Motion>' % button, lambda e: self.canvas.scan_dragto(e.x, e.y, gain=1))
        self.canvas.bind('<ButtonPress-1>', self.press)
        self.canvas.bind('<B1-Motion>', self.motion)
        self.canvas.bind('<ButtonRelease-1>', self.release)

    def load(self, image, key, title, seed=None, boxes=None):
        same = self.key == key and self.image is not None
        self.image, self.key, self.seed, self.boxes = image, key, seed, boxes or []
        self.title.set(title)
        if same:
            self.render(self.scale)
        else:
            self.fit()

    def fit(self):
        if self.image is not None:
            h, w = self.image.shape[:2]
            self.render(min(max(200, self.canvas.winfo_width())/w, max(200, self.canvas.winfo_height())/h, 1))
            self.canvas.xview_moveto(0)
            self.canvas.yview_moveto(0)

    def render(self, scale):
        if self.image is None:
            return
        h, w = self.image.shape[:2]
        self.scale = max(.02, min(scale, 8, (12000000/(w*h))**.5))
        size = max(1, round(w*self.scale)), max(1, round(h*self.scale))
        self.factors = w/size[0], h/size[1]
        self.bitmap = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(self.image, cv2.COLOR_BGR2RGB)).resize(size))
        self.canvas.delete('all')
        self.canvas.create_image(0, 0, image=self.bitmap, anchor='nw')
        self.canvas.configure(scrollregion=(0, 0, *size))
        fx, fy = self.factors
        for x, y, bw, bh, color in self.boxes:
            self.canvas.create_rectangle(x/fx, y/fy, (x+bw)/fx, (y+bh)/fy, outline=color, width=2)
        if self.seed:
            x, y = self.seed[0]/fx, self.seed[1]/fy
            self.canvas.create_line(x-10, y, x+10, y, fill='yellow', width=2)
            self.canvas.create_line(x, y-10, x, y+10, fill='yellow', width=2)

    def zoom(self, event):
        if self.image is None:
            return
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        old = self.scale
        self.render(old*(1.25 if event.delta > 0 else .8))
        ratio = self.scale/old
        w, h = self.image.shape[1]/self.factors[0], self.image.shape[0]/self.factors[1]
        self.canvas.xview_moveto(max(0, x*ratio-event.x)/w)
        self.canvas.yview_moveto(max(0, y*ratio-event.y)/h)

    def point(self, event):
        if self.image is None:
            return None
        x = self.canvas.canvasx(event.x)*self.factors[0]
        y = self.canvas.canvasy(event.y)*self.factors[1]
        return (x, y) if 0 <= x < self.image.shape[1] and 0 <= y < self.image.shape[0] else None

    def press(self, event):
        self.drag = None
        point = self.point(event)
        if point is None or not self.action:
            return
        mode = self.tool()
        if mode == 'seed':
            self.action('seed', point)
        elif mode == 'exclude':
            self.drag = point

    def motion(self, event):
        point = self.point(event)
        if self.drag and point:
            fx, fy = self.factors
            self.canvas.delete('draft')
            self.canvas.create_rectangle(self.drag[0]/fx, self.drag[1]/fy, point[0]/fx, point[1]/fy,
                                         outline='red', tags='draft')

    def release(self, event):
        point, start = self.point(event), self.drag
        self.drag = None
        self.canvas.delete('draft')
        if start and point and self.action:
            x0, x1 = sorted((round(start[0]), round(point[0])))
            y0, y1 = sorted((round(start[1]), round(point[1])))
            if x1-x0 >= 2 and y1-y0 >= 2:
                self.action('exclude', [x0, y0, x1-x0, y1-y0])


class DetailReview:
    def __init__(self, app):
        self.app, self.image_id = app, app.current_id
        self.was_paused, self.timer = app.paused, None
        app.persist_current()
        app.paused = True
        self.window = tk.Toplevel(app.root)
        self.window.title('Flake 检查 · 低倍率参考 / 50× 详细分析')
        self.window.geometry('%dx%d' % (max(1000, min(1380, app.root.winfo_screenwidth()-80)),
                                       max(650, min(850, app.root.winfo_screenheight()-100))))
        self.window.minsize(1000, 650)
        self.window.transient(app.root)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        bar = ttk.Frame(self.window, padding=8)
        bar.pack(fill='x')
        ttk.Label(bar, text='参考 flake').pack(side='left')
        self.target = ttk.Combobox(bar, state='readonly', width=45)
        self.target.pack(side='left', padx=6)
        self.target.bind('<<ComboboxSelected>>', lambda e: self.refresh())
        ttk.Button(bar, text='确认照片属于此 flake', command=lambda: self.ownership(True)).pack(side='left')
        ttk.Button(bar, text='拒绝归属', command=lambda: self.ownership(False)).pack(side='left', padx=6)
        ttk.Label(bar, text='归属确认与空间配准分别保存').pack(side='right')
        tools = ttk.Frame(self.window, padding=(8, 0, 8, 6))
        tools.pack(fill='x')
        self.mode = tk.StringVar(value='browse')
        for text, mode in [('浏览', 'browse'), ('点击台阶内部选点', 'seed'), ('拖框排除标尺/文字', 'exclude')]:
            ttk.Radiobutton(tools, text=text, variable=self.mode, value=mode).pack(side='left', padx=4)
        self.overlay = tk.BooleanVar(value=True)
        ttk.Checkbutton(tools, text='显示分析轮廓', variable=self.overlay, command=self.refresh).pack(side='right', padx=8)
        tools = ttk.Frame(self.window, padding=(8, 0, 8, 6))
        tools.pack(fill='x')
        ttk.Button(tools, text='恢复自动选区', command=self.automatic).pack(side='left', padx=5)
        ttk.Button(tools, text='撤销本次最后一个排除框', command=self.undo_exclusion).pack(side='left')
        ttk.Button(tools, text='参数与提示', command=self.show_warnings).pack(side='left', padx=6)
        self.analyze_button = ttk.Button(tools, text='重新分析 50×', style='Accent.TButton', command=self.analyze)
        self.analyze_button.pack(side='right')
        panes = ttk.Panedwindow(self.window, orient='horizontal')
        panes.pack(fill='both', expand=True, padx=8)
        self.left = PhotoPane(panes)
        self.right = PhotoPane(panes, self.edit, self.mode.get)
        panes.add(self.left, weight=1)
        panes.add(self.right, weight=1)
        self.summary = tk.StringVar()
        summary_label = ttk.Label(self.window, textvariable=self.summary, wraplength=1250, padding=8)
        summary_label.pack(fill='x')
        self.window.bind('<Configure>', lambda e: summary_label.configure(wraplength=max(400, e.width-24))
                         if e.widget == self.window else None)
        bottom = ttk.Frame(self.window, padding=8)
        bottom.pack(fill='x')
        ttk.Label(bottom, text='质量备注').pack(side='left')
        self.note = tk.StringVar(value=self.record().get('detail_review', {}).get('note', ''))
        ttk.Entry(bottom, textvariable=self.note, width=35).pack(side='left', fill='x', expand=True, padx=6)
        self.quality_buttons = []
        for label, status in [('接受当前分析', 'accepted'), ('标记需重拍', 'retake'), ('拒绝质量', 'rejected')]:
            button = ttk.Button(bottom, text=label, command=lambda s=status: self.quality(s))
            button.pack(side='left', padx=3)
            self.quality_buttons.append(button)
        ttk.Button(bottom, text='完成复核', command=self.close).pack(side='right', padx=8)
        self.exclusion_history = []
        self.target_ids = self.targets()
        self.target['values'] = [c['name']+' | '+app.project.image(c['image_id'])['name'] for c in self.target_ids]
        saved = self.record().get('flake_association', {}).get('target_id', app.active_target)
        index = next((i for i, c in enumerate(self.target_ids) if c['id'] == saved), None)
        if index is not None:
            self.target.current(index)
        self.high_image = read_image(app.project.asset(self.record()['file']))
        self.refresh()
        self.fit_timer = self.window.after_idle(self.fit)

    def record(self):
        return self.app.project.image(self.image_id)

    def targets(self):
        group = self.record().get('sample_group', self.record().get('source_group', ''))
        return [c for c in self.app.project.data['candidates']
                if self.app.project.image(c['image_id']).get('sample_group', self.app.project.image(c['image_id']).get('source_group', '')) == group
                and objective_magnification(self.app.project.image(c['image_id'])['settings']['objective']) < 50]

    def selected_target(self):
        index = self.target.current()
        return self.target_ids[index] if 0 <= index < len(self.target_ids) else None

    def fit(self):
        self.left.fit()
        self.right.fit()

    def refresh(self):
        from ..hundred import overlay
        record, target = self.record(), self.selected_target()
        if target:
            low = self.app.project.image(target['image_id'])
            image = read_image(self.app.project.asset(low['file'])) if self.left.key != low['id'] else self.left.image
            self.left.load(image, low['id'], low['settings']['objective']+' · '+target['name'], boxes=[[*target['roi'], 'yellow']])
        else:
            self.left.canvas.delete('all')
            self.left.image, self.left.key = None, None
            self.left.title.set('先选择低倍率参考 flake；单张 50× 也可独立选区分析')
        report = record.get('detail_analysis')
        image = overlay(self.high_image[..., ::-1], report['regions']) if self.overlay.get() and report else self.high_image
        boxes = [[*roi, 'red'] for roi in record.get('exclude_rois', [])]
        self.right.load(image, self.image_id, '50× · '+record['name'], seed=record.get('detail_seed_xy'), boxes=boxes)
        association = record.get('flake_association', {})
        review = record.get('detail_review', {})
        states = dict(pending='待确认', confirmed='已确认', accepted='已接受', rejected='已拒绝', retake='需重拍')
        text = '照片归属：%s | 质量复核：%s。滚轮缩放，右键拖动；左右图独立操作。' % (
            states.get(association.get('status'), '未确认'), states.get(review.get('status'), '未复核'))
        if report:
            text += '\n自动/人工台阶：%s | 找到有效台阶：%s | clean area %.1f µm² | 层数参考 %s（实验结果）' % (
                '人工选点' if report.get('selection', {}).get('method') == 'manual_seed' else '自动',
                '是' if report['found'] else '否', report['clean_um2'],
                '未标定' if report['verdict']['layers'] is None else '%.1f' % report['verdict']['layers'])
        else:
            text += '\n' + record.get('detail_warning', '选点或修改排除区域后，请重新分析；需实测 50× 像素尺寸及样品信息。')
        self.summary.set(text)
        self.quality_buttons[0].configure(state='normal' if report and report.get('found') and not self.app.busy else 'disabled')

    def edit(self, mode, value):
        if self.app.busy:
            return
        try:
            if mode == 'seed':
                set_seed(self.app.project, self.image_id, value)
            elif mode == 'exclude':
                self.app.project.add_region(self.image_id, 'exclude', value)
                self.exclusion_history.append(list(value))
                invalidate(self.record())
                self.app.exclude_rois = deepcopy(self.record()['exclude_rois'])
            self.changed()
        except (ValueError, OSError) as exc:
            messagebox.showerror('50× 选区', str(exc), parent=self.window)

    def changed(self):
        self.app.project.save()
        self.app.latest_detection = None
        self.app.preview_result = None
        self.app.populate_proposals()
        self.app.refresh_regions()
        self.app.show(self.app.image)
        self.app.update_run_state()
        self.refresh()

    def automatic(self):
        if not self.app.busy:
            set_seed(self.app.project, self.image_id, None)
            self.changed()

    def undo_exclusion(self):
        if self.app.busy or not self.exclusion_history:
            return
        roi = self.exclusion_history.pop()
        regions = self.record()['exclude_rois']
        index = next((i for i in range(len(regions)-1, -1, -1) if regions[i] == roi), None)
        if index is not None:
            regions.pop(index)
        invalidate(self.record())
        self.app.exclude_rois = deepcopy(regions)
        self.changed()

    def analyze(self):
        if self.app.busy:
            return
        self.app.preview()
        self.analyze_button.configure(state='disabled')
        self.summary.set('正在使用原版高倍率分析引擎处理所选台阶…')
        self.timer = self.window.after(150, self.wait_result)

    def wait_result(self):
        if self.app.busy:
            self.timer = self.window.after(150, self.wait_result)
            return
        self.timer = None
        self.analyze_button.configure(state='normal')
        self.refresh()

    def ownership(self, accept):
        if self.app.busy:
            return
        try:
            target = self.selected_target()
            if target is None:
                raise ValueError('请先选择低倍率参考 flake')
            associate(self.app.project, self.image_id, target['id'], accept)
            self.app.project.save()
            self.app.refresh_run_lists()
            self.refresh()
        except (ValueError, OSError) as exc:
            messagebox.showerror('照片归属', str(exc), parent=self.window)

    def show_warnings(self):
        report = self.record().get('detail_analysis')
        if not report:
            text = self.record().get('detail_warning', '尚无详细分析结果。请设置样品与像素标定后重新分析。')
        else:
            text = '真实物镜：50×\n像素尺寸：%g µm/px\n背景方法：%s\n选区：%s\n独立验证：否\n\n%s' % (
                report['pixel_um'], report.get('background_method', ''), report.get('selection', {}).get('method', 'automatic'),
                '\n'.join(report.get('warnings', [])))
        messagebox.showinfo('50× 分析参数与提示', text, parent=self.window)

    def quality(self, status):
        if self.app.busy:
            return
        try:
            review_quality(self.app.project, self.image_id, status, self.note.get())
            self.app.project.save()
            self.refresh()
        except (ValueError, OSError) as exc:
            messagebox.showerror('质量复核', str(exc), parent=self.window)

    def close(self):
        if self.app.busy:
            messagebox.showinfo('正在分析', '请等待当前分析完成后关闭。', parent=self.window)
            return
        if self.timer:
            self.window.after_cancel(self.timer)
        self.window.after_cancel(self.fit_timer)
        self.app.paused = self.was_paused
        self.window.grab_release()
        self.window.destroy()
        self.app.update_run_state()
