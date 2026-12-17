"""Image-line calibration without stage coordinates or an assumed objective ratio."""
import tkinter as tk
from tkinter import messagebox, ttk
import cv2
from PIL import Image, ImageTk

from .calibration import line_scale, save_calibration


class Calibration:
    def __init__(self, app):
        self.app = app
        self.points = []
        self.was_paused = app.paused
        app.paused = True
        self.window = tk.Toplevel(app.root)
        self.window.title('物镜像素标定 · ' + app.get_settings().objective)
        self.window.transient(app.root)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        ttk.Label(self.window, text='使用测微尺或已知长度标尺的照片。点击线段两端，填写真实长度。\n若已知 µm/px，可直接填写后保存；不会按物镜倍率推算。', padding=10).pack(fill='x')
        h, w = app.image.shape[:2]
        self.scale = min(850/w, 560/h, 1)
        self.canvas = tk.Canvas(self.window, width=round(w*self.scale), height=round(h*self.scale), highlightthickness=0)
        self.canvas.pack(padx=10)
        self.photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(app.image, cv2.COLOR_BGR2RGB)).resize((round(w*self.scale), round(h*self.scale))))
        self.canvas.create_image(0, 0, image=self.photo, anchor='nw')
        self.canvas.bind('<Button-1>', self.click)
        row = ttk.Frame(self.window, padding=10)
        row.pack(fill='x')
        ttk.Label(row, text='已知线段长度 / µm').pack(side='left')
        self.length = tk.StringVar()
        ttk.Entry(row, textvariable=self.length, width=10).pack(side='left', padx=5)
        ttk.Button(row, text='计算 µm/px', command=self.calculate).pack(side='left')
        ttk.Label(row, text='µm/px').pack(side='left', padx=(12, 0))
        self.value = tk.StringVar(value=app.entries['pixel_um'].get())
        ttk.Entry(row, textvariable=self.value, width=12).pack(side='left', padx=5)
        ttk.Button(row, text='保存标定', command=self.apply, style='Accent.TButton').pack(side='right')
        self.length.trace_add('write', lambda *args: self.value.set('') if self.points else None)

    def click(self, event):
        if len(self.points) == 2:
            self.points = []
        self.points.append((event.x/self.scale, event.y/self.scale))
        self.value.set('')
        self.canvas.delete('measure')
        for x, y in self.points:
            self.canvas.create_oval(x*self.scale-4, y*self.scale-4, x*self.scale+4, y*self.scale+4, fill='cyan', tags='measure')
        if len(self.points) == 2:
            self.canvas.create_line(*(v*self.scale for p in self.points for v in p), fill='cyan', width=2, tags='measure')

    def calculate(self):
        try:
            self.value.set('%.9g' % line_scale(self.points, float(self.length.get())))
        except (ValueError, TypeError) as exc:
            messagebox.showerror('像素标定', str(exc), parent=self.window)

    def apply(self):
        try:
            settings = self.app.get_settings()
            value = float(self.value.get())
            source = dict(method='manual_um_per_pixel', image_id=self.app.current_id)
            if len(self.points) == 2:
                measured = line_scale(self.points, float(self.length.get()))
                if abs(value-measured) > max(1e-9, measured*1e-6):
                    raise ValueError('Line or length changed; calculate the scale again')
                source.update(method='known_length_line', points=self.points, length_um=float(self.length.get()))
            h, w = self.app.image.shape[:2]
            save_calibration(self.app.project, settings, value, w, h, source)
            self.app.entries['pixel_um'].set(str(value))
            self.app.persist_current()
            self.app.latest_detection = None
            self.app.preview_result = None
            self.app.populate_proposals()
            self.app.project.save()
            self.app.status.set('已保存 %s 标定：%.6g µm/px，分辨率 %d×%d。重新分析即可使用。' % (settings.objective, value, w, h))
            self.close()
        except (ValueError, OSError) as exc:
            messagebox.showerror('像素标定', str(exc), parent=self.window)

    def close(self):
        self.app.paused = self.was_paused
        self.window.grab_release()
        self.window.destroy()
        self.app.update_run_state()
