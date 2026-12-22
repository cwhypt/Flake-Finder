"""Navigation panel for the live view: where the view is on the photographed map and how far the goal is.

Locating runs in a worker thread (about two frames a second) and only reads the project; the Tk thread polls the result.
Positions are relative image pixels of the map, never stage coordinates.
"""
import threading
import time
import tkinter as tk
from tkinter import ttk

import cv2
from PIL import Image, ImageTk

from .catalogue import position as target_position
from .liveposition import (ApproachTracker, LivePositioner, centering_tolerance_px, goal_arrow, guidance, map_items,
                           overlap_hint, render_map, to_frame_px, to_thumbnail)
from .livefeedback import COLORS, same_view, thumbnail

TARGET_COLOR, RETURN_COLOR = '#00e5ff', '#ff4081'
HINT_COLORS = dict(ok='#218739', first='#218739', low='#b87900', covered='#b87900', none='#c62828', lost='#c62828')
MAP_SIDE = 300


class NavigationPanel(ttk.Frame):
    """goal_kind: 'target' (centre the flake), 'return' (back to the recorded view) or 'auto' (return if recorded, else target)."""

    def __init__(self, parent, app, objective, goal_kind='auto', detail='50x', interval=0.4):
        super().__init__(parent, padding=6)
        self.app, self.objective, self.goal_kind, self.detail, self.base_interval = app, objective, goal_kind, detail, interval
        self.interval = interval          # adapts to how long a locate takes on this computer
        self.avg_ms = None
        self.anchor, self.anchor_time, self.reused = None, 0.0, 0
        self.signature_checked = 0.0
        self.project = app.project
        self.group = app.group.get().strip()
        self.positioner = LivePositioner(self.project, self.group, objective)
        self.lock = threading.Lock()
        self.busy = self.render_busy = False
        self.dirty = True
        self.closed = False
        self.fed = 0.0
        self.position = None          # latest locate() result
        self.result_stamp = self.drawn_stamp = 0
        self.rendered = None          # dict(component_id, signature, image, origin_px, scale)
        self.wanted = None            # (component_id, signature) of the render job in flight
        self.guidance = dict(state='lost', text='正在定位…')
        self.tracker = ApproachTracker()
        self.trend = dict(state='', text='')
        self.hint = None              # overlap_hint of the latest result (capture window only)
        self.last_status = None
        self.bitmap = None
        self.title = tk.StringVar(value='位置（相对图片坐标，不是载物台坐标）')
        ttk.Label(self, textvariable=self.title, wraplength=300).pack(anchor='w')
        self.text = tk.StringVar(value='正在定位…')
        ttk.Label(self, textvariable=self.text, wraplength=300, font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w', pady=4)
        self.cover = tk.StringVar()
        self.cover_label = ttk.Label(self, textvariable=self.cover, wraplength=300)
        if goal_kind == 'auto':
            self.cover_label.pack(anchor='w')
        self.canvas = tk.Canvas(self, width=MAP_SIDE, height=MAP_SIDE * 3 // 4, background='#202027', highlightthickness=0)
        self.canvas.pack(pady=4)
        self.perf = tk.StringVar()
        ttk.Label(self, textvariable=self.perf, wraplength=300, foreground='#888888').pack(anchor='w')
        ttk.Label(self, wraplength=300, foreground='#666666',
                  text='绿框 = 当前画面；青色 = 要看的 flake；粉色 = 记录的原位。\n图上 +X 向右、+Y 向下，不是载物台方向。').pack(anchor='w')

    # --- goals -------------------------------------------------------------------------------------------------
    def goals(self):
        data = self.app.project.data
        found = {}
        saved = data.get('return_live')
        if saved and saved.get('sample_group') == self.group and saved.get('objective') == self.objective:
            found['return'] = dict(component_id=saved['component_id'], xy_px=list(saved['xy_px']), label='原位')
        target = next((c for c in data['candidates'] if c['id'] == self.app.active_target), None)
        if target:
            place = target_position(self.app.project, target)
            if place and place['scope_objective'] == self.objective:
                found['target'] = dict(component_id=place['component_id'], xy_px=[place['x_px'], place['y_px']], label='目标')
        return found

    def primary_key(self, found):
        order = {'target': ['target'], 'return': ['return'], 'auto': ['return', 'target']}[self.goal_kind]
        return next((k for k in order if k in found), None)

    def primary(self, found):
        key = self.primary_key(found)
        return found[key] if key else None

    def arrow(self, frame_shape):
        """The arrow to draw on a copy of the live frame (None when centred, lost or the goal is on another map)."""
        found = self.goals()
        key = self.primary_key(found)
        with self.lock:
            position = self.position
        return goal_arrow(position, found.get(key), key, frame_shape, self.guidance) if key else None

    def reference_pixel_um(self):
        rows = self.positioner.refs
        return rows[0]['record']['settings'].get('pixel_um') if rows else None

    def tolerance(self, width):
        if self.goal_kind == 'return' or (self.goal_kind == 'auto' and 'return' in self.goals()):
            return 0.04 * width
        return centering_tolerance_px(width, self.objective, self.detail)

    # --- worker --------------------------------------------------------------------------------------------------
    def feed(self, frame):
        now = time.monotonic()
        if self.project is not self.app.project:
            self.map_changed()
        if self.closed or self.busy or now - self.fed < self.interval:
            return
        current = thumbnail(frame)
        if (not self.dirty and self.position is not None and self.anchor is not None and now - self.anchor_time < 5.0
                and same_view(self.anchor, current)):
            # Nothing moved since the frame that was located: keep its result instead of repeating the SIFT match.
            with self.lock:
                self.position = dict(self.position, fed_at=now)
            self.fed, self.reused = now, self.reused + 1
            return
        if self.dirty:
            # Imports replace the project with an immutable worker snapshot. Keep
            # the locator on that new snapshot once its previous job has ended.
            self.project = self.app.project
            self.positioner.project = self.project
            self.positioner.update_map()
            with self.lock:
                self.position = None
            self.dirty = False
        self.anchor, self.anchor_time = current, now
        self.fed, self.busy = now, True
        # The debug recorder is looked up here, on the Tk thread (it reads a Tk variable).
        threading.Thread(target=self.work, args=(frame.copy(), self.app.debug_recorder(), now), daemon=True).start()

    def work(self, frame, recorder=None, fed_at=0.0):
        try:
            result = self.positioner.locate(frame)
        except Exception as exc:    # a failed match must never break the live view
            result = dict(status='lost', reason='定位出错：%s' % exc)
        result['fed_at'] = fed_at
        self.adapt(result.get('total_ms'))
        if recorder is not None:
            self.record(recorder, frame, result)
        with self.lock:
            self.position, self.result_stamp, self.busy = result, self.result_stamp + 1, False

    def adapt(self, milliseconds):
        """Slow computer: locate less often and against fewer reference photos instead of starving the live view."""
        if milliseconds is None:
            return
        self.avg_ms = milliseconds if self.avg_ms is None else 0.7 * self.avg_ms + 0.3 * milliseconds
        self.interval = max(self.base_interval, min(4.0, 1.5 * self.avg_ms / 1000.0))
        self.positioner.max_pairs = 5 if self.avg_ms < 1500 else 3 if self.avg_ms < 3000 else 2

    def record(self, recorder, frame, result):
        """Every locate result goes to the log; the frame is kept when the status changes and about once a second."""
        try:
            previous = self.last_status
            self.last_status = result['status']
            recorder.event('locate', objective=self.objective, refs=len(self.positioner.refs), interval=self.interval,
                           avg_ms=self.avg_ms, max_pairs=self.positioner.max_pairs, reused=self.reused, **result)
            if previous != result['status'] or recorder.due('locate_frame', 1.0):
                brief = {k: result.get(k) for k in ('status', 'reason', 'component_id', 'xy_px', 'size_px',
                                                    'reference_id', 'inliers', 'residual_px')}
                recorder.frame(frame, 'locate_' + result['status'], locate=brief, sample_group=self.group,
                               objective=self.objective)
        except Exception as exc:    # debugging must never disturb the live view
            self.last_status = None
            try:
                recorder.event('debug_error', error=repr(exc))
            except Exception:
                pass

    def gate(self, since):
        """May an automatic photo be taken?  Needs a locate result from a frame taken after the view settled
        (monotonic time `since`) that shows enough overlap and new ground.  An empty map always allows the first photo."""
        if self.dirty or self.project is not self.app.project:
            return False, '地图已更新，正在重新与已拍区域对位…'
        if not self.positioner.refs:
            return True, ''
        with self.lock:
            position = self.position
        if position is None or position.get('fed_at', 0.0) < since:
            return False, '画面已稳定，正在与已拍区域对位…'
        hint = overlap_hint(position, False, self.positioner.settings.min_overlap)
        return hint['allowed'], hint['text']

    def map_changed(self):
        self.dirty = True
        self.rendered = None
        self.anchor = None
        self.tracker.reset()
        with self.lock:
            self.position = None

    def render_job(self, component_id):
        items = map_items(self.app.project, component_id)
        signature = tuple(sorted((i['image_id'], tuple(i['xy_px'])) for i in items))
        if self.rendered and self.rendered['component_id'] == component_id and self.rendered['signature'] == signature:
            return
        if self.render_busy or not items:
            return
        self.render_busy = True

        def run():
            try:
                done = render_map(items, MAP_SIDE)
                if done:
                    done.update(component_id=component_id, signature=signature)
                with self.lock:
                    self.rendered = done
            except (OSError, ValueError, cv2.error):
                pass
            finally:
                self.render_busy = False
        threading.Thread(target=run, daemon=True).start()

    # --- Tk thread -----------------------------------------------------------------------------------------------
    def refresh(self, frame_shape=None):
        """Update text and mini-map; returns boxes [x, y, w, h, colour] for goals that lie inside the live frame."""
        found = self.goals()
        goal = self.primary(found)
        with self.lock:
            position, stamp, rendered = self.position, self.result_stamp, self.rendered
        located = position is not None and position.get('status') == 'located'
        width = position['size_px'][0] if located else 600
        self.guidance = guidance(position, goal, self.tolerance(width), self.reference_pixel_um())
        if located and goal is not None:
            when = position.get('fed_at') or time.monotonic()
            self.trend = self.tracker.update(self.guidance, when, goal['label'])
        else:
            self.trend = self.tracker.update(dict(state='lost'), 0.0)
        if located and self.guidance['state'] not in ('lost', 'other_map'):
            if goal is None:
                text = '画面已定位在地图上（%d 个匹配点）；还没有要对准的目标或原位。' % position['inliers']
            else:
                text = '%s：%s' % (goal['label'], self.guidance['text'])
                if self.guidance.get('action'):
                    text += '\n' + self.guidance['action']
                if self.trend['text']:
                    text += '\n' + self.trend['text']
        else:
            text = self.guidance['text']
        self.text.set(text)
        if self.avg_ms is not None:
            self.perf.set('定位耗时约 %d ms，每 %.1f 秒一次（随电脑速度自动调整）' % (self.avg_ms, self.interval))
        self.hint = None
        if self.goal_kind == 'auto':
            if position is None and self.positioner.refs:
                self.cover.set('正在定位…')
            else:
                self.hint = overlap_hint(position, not self.positioner.refs, self.positioner.settings.min_overlap)
                self.cover.set(self.hint['text'])
            self.cover_label.configure(foreground=HINT_COLORS.get(self.hint['level'], '#666666') if self.hint else '#666666')
        recorder = self.app.debug_recorder()
        if recorder is not None and recorder.due('guidance', 0.5):
            recorder.event('guidance', goal_kind=self.goal_kind, goals=found, goal=goal and goal['label'],
                           state=self.guidance['state'], text=text, trend=self.trend['state'], dx=self.guidance.get('dx'),
                           dy=self.guidance.get('dy'), distance=self.guidance.get('distance'),
                           tolerance_px=self.guidance.get('tolerance_px'),
                           located=located, view_xy_px=position.get('xy_px') if located else None)
        component = position['component_id'] if located else (goal['component_id'] if goal else None)
        if component is None and self.positioner.refs:
            component = self.positioner.refs[-1]['component_id']
        if component is not None and (rendered is None or rendered['component_id'] != component or self.dirty_signature(rendered)):
            self.render_job(component)
        if rendered is not None and (stamp != self.drawn_stamp or self.bitmap is None):
            self.draw(rendered, position if located else None, found)
            self.drawn_stamp = stamp
        boxes = []
        if located and frame_shape is not None:
            height, width_px = frame_shape[:2]
            half = 0.03 * width_px
            for key, item in found.items():
                if item['component_id'] != position['component_id']:
                    continue
                x, y = to_frame_px(position, item['xy_px'])
                if 0 <= x < width_px and 0 <= y < height:
                    boxes.append([x - half, y - half, 2 * half, 2 * half, TARGET_COLOR if key == 'target' else RETURN_COLOR])
        return boxes

    def dirty_signature(self, rendered):
        now = time.monotonic()
        if now - self.signature_checked < 1.0:     # looking every refresh would walk the whole map ten times a second
            return False
        self.signature_checked = now
        items = map_items(self.app.project, rendered['component_id'])
        return rendered['signature'] != tuple(sorted((i['image_id'], tuple(i['xy_px'])) for i in items))

    def draw(self, rendered, position, found):
        image = Image.fromarray(cv2.cvtColor(rendered['image'], cv2.COLOR_BGR2RGB))
        self.bitmap = ImageTk.PhotoImage(image)
        self.canvas.configure(width=image.width, height=image.height)
        self.canvas.delete('all')
        self.canvas.create_image(0, 0, image=self.bitmap, anchor='nw')
        if position is not None and position['component_id'] == rendered['component_id']:
            x0, y0 = to_thumbnail(rendered, position['xy_px'])
            x1, y1 = to_thumbnail(rendered, [position['xy_px'][0] + position['size_px'][0],
                                             position['xy_px'][1] + position['size_px'][1]])
            colour = HINT_COLORS.get(self.hint['level'], COLORS['green']) if self.hint else COLORS['green']
            self.canvas.create_rectangle(x0, y0, x1, y1, outline=colour, width=2)
        for key, item in found.items():
            if item['component_id'] != rendered['component_id']:
                continue
            x, y = to_thumbnail(rendered, item['xy_px'])
            color = TARGET_COLOR if key == 'target' else RETURN_COLOR
            self.canvas.create_oval(x - 5, y - 5, x + 5, y + 5, outline=color, width=2)
            self.canvas.create_line(x - 9, y, x + 9, y, fill=color)
            self.canvas.create_line(x, y - 9, x, y + 9, fill=color)

    def close(self):
        self.closed = True
