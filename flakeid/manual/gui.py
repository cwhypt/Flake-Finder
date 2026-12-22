"""Small desktop front end; all expensive image work runs outside the UI thread."""
from dataclasses import fields
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
import numpy as np
from PIL import Image, ImageTk

from .config import Settings
from .contrast import detect, export
from .images import read_image
from .stitch import stitch


class Window:
    def __init__(self, root):
        self.root = root
        root.bind('<Destroy>', self.cancel_callbacks, add='+')
        root.title("Flake Finder - Manual microscope")
        root.geometry("1180x800")
        self.settings = Settings()
        self.paths = []
        self.image = None
        self.mask = None
        self.roi = None
        self.preview_result = None
        self.events = queue.Queue()
        self.busy = False
        controls = ttk.Frame(root, padding=8)
        self.panel = controls
        controls.pack(side="left", fill="y")
        ttk.Label(controls, text="One objective per image group (8-bit RGB)").pack(anchor="w")
        ttk.Button(controls, text="Choose photos / open a map", command=self.open).pack(fill="x")
        self.files = tk.Listbox(controls, height=6, exportselection=False, width=40)
        self.files.pack(fill="x")
        self.files.bind("<<ListboxSelect>>", self.select)
        self.tabs = ttk.Notebook(controls)
        self.tabs.pack(fill="both", expand=True, pady=6)
        controls = ttk.Frame(self.tabs, padding=4)
        self.tabs.add(controls, text="Analyze")
        self.entries = {}
        for name in ("objective", "pixel_um", "min_contrast", "min_area_px", "background_sigma_px",
                     "noise_sigma", "smooth_sigma_px", "border_px"):
            row = ttk.Frame(controls)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=name, width=23).pack(side="left")
            value = tk.StringVar(value="" if getattr(self.settings, name) is None else str(getattr(self.settings, name)))
            ttk.Entry(row, textvariable=value, width=12).pack(side="right")
            self.entries[name] = value
        ttk.Label(controls, text="pixel_um: leave blank until calibrated\ncontrast: RGB norm of I / background - 1\nbackground_sigma_px: larger than flake size",
                  justify="left").pack(anchor="w", pady=8)
        ttk.Button(controls, text="Load settings", command=self.load_settings).pack(fill="x")
        ttk.Button(controls, text="Save settings", command=self.save_settings).pack(fill="x")
        ttk.Separator(controls).pack(fill="x", pady=8)
        ttk.Button(controls, text="Stitch all selected photos...", command=self.stitch).pack(fill="x")
        ttk.Button(controls, text="Preview candidates on current photo", command=self.preview).pack(fill="x")
        ttk.Button(controls, text="Export current analysis...", command=self.export).pack(fill="x")
        ttk.Button(controls, text="Show original", command=lambda: self.show(self.image)).pack(fill="x")
        ttk.Button(controls, text="Show contrast heatmap", command=self.show_heatmap).pack(fill="x")
        ttk.Button(controls, text="Fit image", command=lambda: self.show(self.display_image) if hasattr(self, 'display_image') else None).pack(fill="x")
        ttk.Button(controls, text="Clear substrate ROI", command=self.clear_roi).pack(fill="x")
        ttk.Label(controls, text="Drag on ORIGINAL to mark bare substrate.\nNo ROI: estimate a smooth background.\nSeparate maps indicate unconnected photos.\nInspect every seam; matches may be wrong.\nCandidates are not thickness measurements.",
                  justify="left").pack(anchor="w", pady=8)
        view = ttk.Frame(root)
        view.pack(side="top", fill="both", expand=True)
        view.rowconfigure(0, weight=1)
        view.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(view, background="#242424", highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        horizontal = ttk.Scrollbar(view, orient="horizontal", command=self.canvas.xview)
        vertical = ttk.Scrollbar(view, orient="vertical", command=self.canvas.yview)
        horizontal.grid(row=1, column=0, sticky="ew")
        vertical.grid(row=0, column=1, sticky="ns")
        self.canvas.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        self.canvas.bind("<MouseWheel>", self.zoom)
        self.canvas.bind("<Button-4>", lambda event: self.zoom(event, 1.25))
        self.canvas.bind("<Button-5>", lambda event: self.zoom(event, 0.8))
        self.canvas.bind("<ButtonPress-1>", self.start_roi)
        self.canvas.bind("<B1-Motion>", self.move_roi)
        self.canvas.bind("<ButtonRelease-1>", self.end_roi)
        self.status = tk.StringVar(value="Choose overlapping 5x OR 10x photos. Keep camera orientation and exposure fixed.")
        ttk.Label(root, textvariable=self.status, wraplength=750).pack(side="bottom", fill="x")
        self.original_visible = False
        root.after(100, self.poll)

    def cancel_callbacks(self, event):
        if event.widget is not self.root:
            return
        try:
            for callback in self.root.tk.call('after', 'info'):
                self.root.after_cancel(callback)
        except tk.TclError:
            pass

    def get_settings(self):
        data = {f.name: getattr(self.settings, f.name) for f in fields(Settings)}
        ints = {"min_area_px", "border_px"}
        for key, value in self.entries.items():
            raw = value.get().strip()
            data[key] = raw if key == "objective" else (None if key == "pixel_um" and not raw else (int(raw) if key in ints else float(raw)))
        return Settings(**data).validate()

    def load_settings(self):
        path = filedialog.askopenfilename(filetypes=[("Settings", "*.json")])
        if not path:
            return
        try:
            self.settings = Settings.load(path)
            for key, value in self.entries.items():
                v = getattr(self.settings, key)
                value.set("" if v is None else str(v))
        except (ValueError, OSError) as exc:
            messagebox.showerror("Settings", str(exc))

    def save_settings(self):
        try:
            settings = self.get_settings()
            path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("Settings", "*.json")])
            if path:
                settings.save(path)
                self.settings = settings
        except (ValueError, OSError) as exc:
            messagebox.showerror("Settings", str(exc))

    def open(self):
        if self.busy:
            return
        paths = filedialog.askopenfilenames(filetypes=[("Photographs", "*.jpg *.jpeg *.png *.bmp *.tif *.tiff")])
        if paths:
            self.paths = list(paths)
            self.files.delete(0, "end")
            for p in paths:
                self.files.insert("end", Path(p).name)
            self.files.selection_set(0)
            self.select()

    def select(self, event=None):
        if self.busy or not self.files.curselection():
            return
        try:
            self.current_path = self.paths[self.files.curselection()[0]]
            self.image = read_image(self.current_path)
            companion = Path(self.current_path).with_name(Path(self.current_path).stem + "_mask.png")
            self.mask_path = companion if companion.exists() else None
            self.mask = cv2.imdecode(np.fromfile(str(companion), np.uint8), cv2.IMREAD_GRAYSCALE) if self.mask_path else None
            if self.mask_path and self.mask is None:
                raise ValueError("Cannot read companion coverage mask")
            self.roi = None
            self.preview_result = None
            self.show(self.image)
            self.status.set("Original: " + Path(self.current_path).name + ". Drag a rectangle for an optional bare-substrate reference.")
        except (ValueError, OSError) as exc:
            messagebox.showerror("Image", str(exc))

    def show(self, bgr, scale=None):
        if bgr is None:
            return
        self.original_visible = bgr is self.image
        self.display_image = bgr
        h, w = bgr.shape[:2]
        if scale is None:
            scale = min(max(self.canvas.winfo_width(), 300) / w, max(self.canvas.winfo_height(), 300) / h, 1)
        # Limit the preview bitmap independently from full-resolution image export.
        scale = max(0.01, min(scale, 8.0, (12000000 / (w * h)) ** 0.5))
        size = (max(1, round(w * scale)), max(1, round(h * scale)))
        self.display_factor = (w / size[0], h / size[1])
        self.display_size = size
        self.photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)).resize(size))
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")
        self.canvas.configure(scrollregion=(0, 0, *size))

    def zoom(self, event, factor=None):
        if not hasattr(self, 'display_image') or self.busy:
            return
        factor = factor or (1.25 if event.delta > 0 else 0.8)
        old_x, old_y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        old_size = self.display_size
        self.show(self.display_image, factor / self.display_factor[0])
        sx, sy = self.display_size[0] / old_size[0], self.display_size[1] / old_size[1]
        self.canvas.xview_moveto(max(0, old_x * sx - event.x) / self.display_size[0])
        self.canvas.yview_moveto(max(0, old_y * sy - event.y) / self.display_size[1])

    def show_heatmap(self):
        if self.preview_result is not None:
            self.show(self.preview_result['heatmap'])

    def start_roi(self, event):
        if not self.original_visible or self.busy:
            return
        self.drag_start = (self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))
        self.canvas.delete("roi")

    def move_roi(self, event):
        if not self.original_visible or self.busy or not hasattr(self, 'drag_start'):
            return
        self.canvas.delete("roi")
        self.canvas.create_rectangle(*self.drag_start, self.canvas.canvasx(event.x), self.canvas.canvasy(event.y), outline="cyan", tags="roi")

    def end_roi(self, event):
        if not self.original_visible or self.busy or not hasattr(self, 'drag_start'):
            return
        x0, x1 = sorted((self.drag_start[0], self.canvas.canvasx(event.x)))
        y0, y1 = sorted((self.drag_start[1], self.canvas.canvasy(event.y)))
        fx, fy = self.display_factor
        h, w = self.image.shape[:2]
        x0, x1 = np.clip(np.rint(np.array([x0, x1]) * fx), 0, w).astype(int)
        y0, y1 = np.clip(np.rint(np.array([y0, y1]) * fy), 0, h).astype(int)
        self.roi = [int(x0), int(y0), int(x1 - x0), int(y1 - y0)]
        self.status.set("Bare-substrate ROI: %s; preview again to use it." % self.roi)
        del self.drag_start

    def clear_roi(self):
        self.roi = None
        self.canvas.delete("roi")
        self.status.set("ROI cleared; next preview will estimate a smooth substrate background.")

    def work(self, function, kind):
        if self.busy:
            return
        self.busy = True
        self.status.set("Working: " + kind)
        def worker():
            try:
                self.events.put((kind, function()))
            except Exception as exc:
                self.events.put(("error", str(exc)))
        threading.Thread(target=worker, daemon=True).start()

    def preview(self):
        if self.image is None or self.busy:
            return
        try:
            settings = self.get_settings()
            image, mask, roi = self.image, self.mask, self.roi
            self.work(lambda: detect(image, settings, mask, roi), "preview")
        except ValueError as exc:
            messagebox.showerror("Settings", str(exc))

    def stitch(self):
        if not self.paths or self.busy:
            return
        try:
            settings = self.get_settings()
            output = filedialog.askdirectory(title="Select an EMPTY output folder")
            if output:
                paths = list(self.paths)
                self.work(lambda: (stitch(paths, settings, output, log=lambda s: self.events.put(("log", s))), output), "stitch")
        except ValueError as exc:
            messagebox.showerror("Settings", str(exc))

    def export(self):
        if self.image is None or self.busy:
            return
        try:
            settings = self.get_settings()
            output = filedialog.askdirectory(title="Select an EMPTY analysis output folder")
            if output:
                path, mask, roi = self.current_path, self.mask_path, self.roi
                self.work(lambda: (export(path, settings, output, mask, roi), output), "export")
        except ValueError as exc:
            messagebox.showerror("Settings", str(exc))

    def poll(self):
        try:
            while True:
                kind, result = self.events.get_nowait()
                if kind == "log":
                    self.status.set(result)
                    continue
                if kind == 'batch_progress':
                    self.handle_result(kind,result)
                    continue
                if kind in ('capture_background', 'live_snapshot'):
                    self.handle_result(kind, result)
                    continue
                self.busy = False
                try:
                    if self.handle_result(kind, result):
                        continue
                except (ValueError, OSError) as exc:
                    self.status.set('Could not save / display result: ' + str(exc))
                    messagebox.showerror('Manual microscope', str(exc))
                    continue
                if kind == "error":
                    self.status.set(result)
                    messagebox.showerror("Manual microscope", result)
                elif kind == "preview":
                    self.preview_result = result
                    self.show(result['overlay'])
                    self.status.set("%d candidates; effective RGB contrast threshold %.4f; noise RGB %s. No thickness calibration." %
                                    (len(result['candidates']), result['threshold'], np.round(result['noise_rgb'], 4)))
                elif kind == "stitch":
                    report, output = result
                    self.status.set("%d map(s) saved in %s. Open map_XX.png to inspect. Separate maps = disconnected; check stitch.json for conflicts." % (len(report['maps']), output))
                else:
                    self.status.set("Analysis saved in " + result[1])
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def handle_result(self, kind, result):
        return False


def run():
    from .workspace import Workspace, appearance
    root = tk.Tk()
    appearance(root)
    Workspace(root)
    root.mainloop()
