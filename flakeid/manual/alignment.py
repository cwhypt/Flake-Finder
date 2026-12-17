"""Explicit manual translation using a translucent overlay or paired landmarks."""
import tkinter as tk
from tkinter import messagebox, ttk

import cv2
import numpy as np
from PIL import Image, ImageTk

from .images import read_image
from .localmap import manual_place


class Alignment:
    def __init__(self, app, image_id, reference_id):
        self.app, self.image_id, self.reference_id = app, image_id, reference_id
        self.project = app.project
        self.own = read_image(self.project.asset(self.project.image(image_id)['file']))
        self.ref = read_image(self.project.asset(self.project.image(reference_id)['file']))
        self.scale = min(1.0, 470 / max(self.own.shape[:2] + self.ref.shape[:2]))
        self.offset = np.array([float(app.map_x.get()), float(app.map_y.get())])
        if not np.isfinite(self.offset).all() or np.max(np.abs(self.offset)) > 1e8:
            raise ValueError('Manual offsets must be finite and inside the map coordinate limit')
        self.points, self.pending, self.drag_start = [], None, None
        self.window = tk.Toplevel(app.root)
        self.window.title('Align same-objective views - translation only')
        self.window.transient(app.root)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        self.was_paused = app.paused
        app.paused = True
        self.mode = tk.StringVar(value='drag')
        ttk.Radiobutton(self.window, text='Drag translucent current photo over reference', variable=self.mode, value='drag', command=self.draw).pack(anchor='w')
        ttk.Radiobutton(self.window, text='Point pairs: current (left), then reference (right)', variable=self.mode, value='points', command=self.draw).pack(anchor='w')
        self.canvas = tk.Canvas(self.window, width=1000, height=600, background='#222')
        self.canvas.pack()
        self.canvas.bind('<ButtonPress-1>', self.press)
        self.canvas.bind('<B1-Motion>', self.move)
        self.canvas.bind('<ButtonRelease-1>', lambda event: setattr(self, 'drag_start', None))
        self.caption = tk.StringVar()
        ttk.Label(self.window, textvariable=self.caption).pack(fill='x')
        row = ttk.Frame(self.window)
        row.pack(fill='x')
        ttk.Button(row, text='Clear point pairs', command=self.clear).pack(side='left')
        ttk.Button(row, text='Apply manual translation', command=self.apply).pack(side='right')
        self.draw()

    def clear(self):
        self.points, self.pending = [], None
        self.draw()

    def draw(self):
        own = cv2.resize(self.own, None, fx=self.scale, fy=self.scale)
        ref = cv2.resize(self.ref, None, fx=self.scale, fy=self.scale)
        image = np.full((600, 1000, 3), 35, np.uint8)
        if self.mode.get() == 'points':
            image[30:30 + own.shape[0], 10:10 + own.shape[1]] = own
            image[30:30 + ref.shape[0], 510:510 + ref.shape[1]] = ref
            for text, x in [('CURRENT', 10), ('REFERENCE', 510)]:
                cv2.putText(image, text, (x, 22), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 1)
            for i, pair in enumerate(self.points):
                for side, point in enumerate(pair):
                    p = np.rint(np.array(point) * self.scale + [10 + side * 500, 30]).astype(int)
                    cv2.circle(image, tuple(p), 5, (0, 255, 255), 2)
                    cv2.putText(image, str(i + 1), tuple(p + [6, 0]), cv2.FONT_HERSHEY_SIMPLEX, .5, (0, 255, 255), 1)
            if self.pending is not None:
                p = np.rint(np.array(self.pending) * self.scale + [10, 30]).astype(int)
                cv2.circle(image, tuple(p), 6, (0, 255, 0), 2)
        else:
            anchor = np.array([230, 60])
            for tile, xy, alpha in [(ref, anchor, 1), (own, anchor + np.rint(self.offset * self.scale).astype(int), .55)]:
                x, y = xy
                left, top, right, bottom = max(0, x), max(0, y), min(1000, x + tile.shape[1]), min(600, y + tile.shape[0])
                if left < right and top < bottom:
                    roi = image[top:bottom, left:right]
                    patch = tile[top-y:bottom-y, left-x:right-x]
                    image[top:bottom, left:right] = cv2.addWeighted(roi, 1-alpha, patch, alpha, 0)
                cv2.rectangle(image, (int(x), int(y)), (int(x+tile.shape[1]-1), int(y+tile.shape[0]-1)), (0, 255, 255), 1)
        self.photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB)))
        self.canvas.delete('all')
        self.canvas.create_image(0, 0, image=self.photo, anchor='nw')
        self.caption.set('X %.1f Y %.1f original px | %d pairs | %s' % (self.offset[0], self.offset[1], len(self.points), 'click reference point next' if self.pending is not None else 'inspect before applying'))

    def press(self, event):
        if self.mode.get() == 'drag':
            self.drag_start = (event.x, event.y, self.offset.copy())
            return
        x, y = event.x, event.y
        if self.pending is None and 10 <= x < 10+self.own.shape[1]*self.scale and 30 <= y < 30+self.own.shape[0]*self.scale:
            self.pending = [(x-10)/self.scale, (y-30)/self.scale]
        elif self.pending is not None and 510 <= x < 510+self.ref.shape[1]*self.scale and 30 <= y < 30+self.ref.shape[0]*self.scale:
            self.points.append([self.pending, [(x-510)/self.scale, (y-30)/self.scale]])
            self.pending = None
            self.offset = np.median([np.array(pair[1])-pair[0] for pair in self.points], axis=0)
        self.draw()

    def move(self, event):
        if self.drag_start is not None and self.mode.get() == 'drag':
            x, y, offset = self.drag_start
            self.offset = offset + np.array([event.x-x, event.y-y])/self.scale
            self.draw()

    def apply(self):
        try:
            if self.app.busy or self.app.project is not self.project:
                raise ValueError('Project changed or processing is active; reopen alignment')
            if self.mode.get() == 'points' and (not self.points or self.pending is not None):
                raise ValueError('Complete at least one matching point pair')
            self.app.persist_current()
            manual_place(self.project, self.image_id, self.reference_id, self.offset.tolist(), self.points if self.mode.get() == 'points' else None)
            self.project.save()
            self.app.map_x.set('%.2f' % self.offset[0])
            self.app.map_y.set('%.2f' % self.offset[1])
            self.close()
            self.app.refresh_map_choices()
            self.app.show_map()
        except (ValueError, OSError) as exc:
            messagebox.showerror('Alignment', str(exc), parent=self.window)

    def close(self):
        self.app.paused = self.was_paused
        self.window.grab_release()
        self.window.destroy()
