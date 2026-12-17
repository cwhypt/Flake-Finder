"""Local map controls alongside the run-centred manual microscope workflow."""
from copy import deepcopy
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import numpy as np

from .images import write_image
from .localmap import state, scope, manual_place, preview, target_photos, descendants
from .project import Project
from .workbench import Workbench


class MapWorkbench(Workbench):
    def __init__(self, root):
        super().__init__(root)
        self.map_result = None
        self.map_tab = ttk.Frame(self.tabs, padding=6)
        self.tabs.insert(1, self.map_tab, text='Map')
        ttk.Label(self.map_tab, text='Independent regions have separate origins; inspect automatic seams.', wraplength=430).pack(anchor='w')
        self.component_choice = ttk.Combobox(self.map_tab, state='readonly', width=43)
        self.component_choice.pack(fill='x', pady=4)
        self.component_choice.bind('<<ComboboxSelected>>', lambda event: self.show_map())
        row = ttk.Frame(self.map_tab)
        row.pack(fill='x')
        ttk.Button(row, text='Show map', command=self.show_map).pack(side='left')
        ttk.Button(row, text='Locate current / retry', command=self.locate_current).pack(side='left', padx=3)
        ttk.Button(row, text='Locate exploration photos', command=self.locate_group).pack(side='left')
        self.map_status = tk.StringVar(value='New exploration photos are located automatically.')
        ttk.Label(self.map_tab, textvariable=self.map_status, wraplength=430).pack(fill='x', pady=7)
        ttk.Label(self.map_tab, text='Manual reference for CURRENT photo:').pack(anchor='w')
        self.map_reference = ttk.Combobox(self.map_tab, state='readonly', width=43)
        self.map_reference.pack(fill='x')
        self.map_reference.bind('<<ComboboxSelected>>', lambda event: self.reference_changed())
        row = ttk.Frame(self.map_tab)
        row.pack(fill='x', pady=5)
        self.map_x, self.map_y = tk.StringVar(value='0'), tk.StringVar(value='0')
        for label, value in [('Origin offset X:', self.map_x), ('Y:', self.map_y)]:
            ttk.Label(row, text=label).pack(side='left')
            ttk.Entry(row, textvariable=value, width=10).pack(side='left')
        ttk.Button(self.map_tab, text='Place using pixel offset', command=self.place_offset).pack(fill='x')
        ttk.Button(self.map_tab, text='Drag photo / choose corresponding points...', command=self.open_alignment).pack(fill='x', pady=3)
        ttk.Button(self.map_tab, text='Keep current branch as a separate map', command=self.detach_current).pack(fill='x')
        ttk.Button(self.map_tab, text='Confirm current automatic placement', command=self.confirm_placement).pack(fill='x', pady=3)
        ttk.Label(self.map_tab, text='Flakes in this map (double-click to use flake):').pack(anchor='w', pady=5)
        self.map_targets = ttk.Treeview(self.map_tab, columns=('photos',), height=6, show='tree headings', selectmode='browse')
        self.map_targets.heading('#0', text='Flake')
        self.map_targets.heading('photos', text='Confirmed detail objectives')
        self.map_targets.column('#0', width=180)
        self.map_targets.column('photos', width=220)
        self.map_targets.pack(fill='x')
        self.map_targets.bind('<<TreeviewSelect>>', self.inspect_map_target)
        self.map_targets.bind('<Double-Button-1>', lambda event: self.use_map_target())
        ttk.Button(self.map_tab, text='Use selected flake / show its photos', command=self.use_map_target).pack(fill='x', pady=3)
        ttk.Button(self.map_tab, text='Export map preview...', command=self.export_map).pack(fill='x')
        ttk.Label(self.map_tab, text='Yellow outline: selected view. Green marker: confirmed detail photo.\nOrange: none confirmed. Double-click a marker to use that flake.\nRelative image pixels only; no stage coordinates.', wraplength=430).pack(anchor='w', pady=6)
        self.refresh_map_choices()

    def attach_project(self, project):
        super().attach_project(project)
        if hasattr(self, 'map_tab'):
            self.map_result = None
            self.refresh_map_choices()

    def select(self, event=None):
        super().select(event)
        if hasattr(self, 'map_tab'):
            self.map_result = None
            self.refresh_map_choices()

    def show(self, bgr, scale=None):
        if getattr(self, 'map_result', None) is not None and bgr is not self.map_result['image'] and bgr is not self.map_result.get('coverage_image'):
            self.map_result = None
        super().show(bgr, scale)

    def refresh_map_choices(self):
        if not hasattr(self, 'map_tab'):
            return
        nodes = state(self.project)['nodes'] if self.project else {}
        components = list(dict.fromkeys(n['component_id'] for n in nodes.values()))
        previous = self.component_ids[self.component_choice.current()] if hasattr(self, 'component_ids') and 0 <= self.component_choice.current() < len(self.component_ids) else None
        self.component_ids = components
        self.component_choice['values'] = [self.project.image(key).get('sample_group', self.project.image(key).get('source_group', '')) + ' | ' + self.project.image(key)['settings']['objective'] + ' | ' + self.project.image(key)['name'] for key in components]
        component = nodes.get(self.current_id, {}).get('component_id', previous)
        if components:
            self.component_choice.current(components.index(component) if component in components else 0)
        else:
            self.component_choice.set('')
        branch = descendants(nodes, self.current_id) if self.current_id else set()
        self.map_reference_ids = [key for key in nodes if key not in branch and self.current_id and scope(self.project.image(key)) == scope(self.project.image(self.current_id))]
        self.map_reference['values'] = [self.project.image(key)['name'] for key in self.map_reference_ids]
        if self.map_reference_ids:
            parent = nodes.get(self.current_id, {}).get('reference_id')
            self.map_reference.current(self.map_reference_ids.index(parent) if parent in self.map_reference_ids else 0)
        else:
            self.map_reference.set('')
        observation = state(self.project)['observations'].get(self.current_id, {}) if self.project else {}
        self.map_status.set(observation.get('status', 'not located') + ': ' + observation.get('reason', 'Locate or manually place this exploration view.'))
        self.reference_changed()

    def reference_changed(self):
        if not self.project or self.map_reference.current() < 0:
            return
        nodes = state(self.project)['nodes']
        own = nodes.get(self.current_id)
        reference = nodes[self.map_reference_ids[self.map_reference.current()]]
        delta = np.array(own['xy_px']) - reference['xy_px'] if own and own['component_id'] == reference['component_id'] else [0, 0]
        self.map_x.set('%.2f' % delta[0])
        self.map_y.set('%.2f' % delta[1])

    def locate_current(self):
        self.locate(False)

    def locate_group(self):
        self.locate(True)

    def locate(self, whole_group):
        if self.busy or not self.project or not self.current_id:
            return
        try:
            self.persist_current()
            project = Project(self.project.path, deepcopy(self.project.data))
            records = [project.image(self.current_id)]
            if whole_group:
                records = [r for r in project.data['images'] if r.get('sample_group', r.get('source_group', '')) == self.group.get() and r['settings']['objective'] == self.explore_lens.get()]
            if not records:
                raise ValueError('No images match this sample and exploration objective')
            selected = self.current_id
            def calculate():
                reports = [self.locator.locate(project, r['id'], retry=not whole_group, exhaustive=not whole_group,
                           log=lambda line: self.events.put(('log', line))) for r in records]
                project.save()
                return project, selected, reports[-1]
            self.work(calculate, 'map_locate')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Map', str(exc))

    def show_map(self):
        if self.busy or not self.project or self.component_choice.current() < 0:
            return
        project = Project(self.project.path, deepcopy(self.project.data))
        component = self.component_ids[self.component_choice.current()]
        current = self.current_id
        self.work(lambda: preview(project, component, current), 'map_preview')

    def reference_id(self):
        if self.map_reference.current() < 0:
            raise ValueError('Choose an already placed reference of the same map scope')
        return self.map_reference_ids[self.map_reference.current()]

    def place_offset(self):
        if self.busy or not self.project or not self.current_id:
            return
        try:
            self.persist_current()
            manual_place(self.project, self.current_id, self.reference_id(), [float(self.map_x.get()), float(self.map_y.get())])
            self.project.save()
            self.refresh_map_choices()
            self.show_map()
        except (ValueError, OSError) as exc:
            messagebox.showerror('Map placement', str(exc))

    def detach_current(self):
        if self.busy or not self.project or not self.current_id:
            return
        try:
            manual_place(self.project, self.current_id)
            self.project.save()
            self.refresh_map_choices()
            self.show_map()
        except (ValueError, OSError) as exc:
            messagebox.showerror('Separate map', str(exc))

    def confirm_placement(self):
        if self.busy or not self.project or not self.current_id:
            return
        nodes = state(self.project)['nodes']
        node = nodes.get(self.current_id)
        if node is None or node['status'] not in ('automatic', 'confirmed'):
            self.map_status.set('Only an automatic position can be confirmed here; manually place unresolved images first.')
            return
        node['status'] = 'confirmed'
        self.project.save()
        self.refresh_map_choices()
        self.show_map()

    def open_alignment(self):
        if self.busy or not self.project or not self.current_id:
            return
        try:
            from .alignment import Alignment
            Alignment(self, self.current_id, self.reference_id())
        except (ValueError, OSError) as exc:
            messagebox.showerror('Alignment', str(exc))

    def inspect_map_target(self, event=None):
        if not self.map_targets.selection() or not self.project:
            return
        photos = target_photos(self.project, self.map_targets.selection()[0])
        self.map_status.set('Detail photos: ' + ('; '.join(p['objective'] + ' ' + p['status'] for p in photos) or 'none yet'))

    def use_map_target(self):
        if self.busy or not self.project or not self.map_targets.selection():
            return
        target_id = self.map_targets.selection()[0]
        self.flake_choice.current(self.run_target_ids.index(target_id))
        self.use_flake()
        self.tabs.select(self.run_tab)

    def click_candidate(self, event):
        if self.tabs.select() == str(self.map_tab) and self.map_result is not None and not self.busy:
            fx, fy = self.display_factor
            xy = np.array([self.canvas.canvasx(event.x) * fx, self.canvas.canvasy(event.y) * fy])
            if self.map_result['markers']:
                best = min(self.map_result['markers'], key=lambda m: np.linalg.norm(np.array(m['position_px']) - xy))
                if np.linalg.norm(np.array(best['position_px']) - xy) < 18 * max(fx, fy):
                    self.map_targets.selection_set(best['target_id'])
                    self.use_map_target()
                    return
            tiles = [t for t in self.map_result['tiles'] if t['rect_px'][0] <= xy[0] <= t['rect_px'][0] + t['rect_px'][2] and t['rect_px'][1] <= xy[1] <= t['rect_px'][1] + t['rect_px'][3]]
            if tiles:
                self.select_id(tiles[-1]['image_id'])
                self.tabs.select(self.run_tab)
            return
        super().click_candidate(event)

    def start_roi(self, event):
        if hasattr(self, 'map_tab') and self.tabs.select() == str(self.map_tab):
            return
        super().start_roi(event)

    def export_map(self):
        if self.busy or self.map_result is None:
            return
        path = filedialog.asksaveasfilename(defaultextension='.png', filetypes=[('Map preview', '*.png')])
        if path:
            try:
                displayed=getattr(self,'display_image',None)
                write_image(path,displayed if displayed is self.map_result.get('coverage_image') else self.map_result['image'])
            except (ValueError, OSError) as exc:
                messagebox.showerror('Export', str(exc))

    def handle_result(self, kind, result):
        if kind == 'map_locate':
            project, image_id, report = result
            self.internal_attach = True
            try:
                self.attach_project(project)
                self.select_id(image_id)
            finally:
                self.internal_attach = False
            self.log_run('Map: ' + report['status'] + '. ' + report.get('reason', 'Placement retained'))
            self.tabs.select(self.map_tab)
            self.show_map()
            return True
        if kind == 'map_preview':
            self.map_result = result
            self.show(result['image'])
            self.map_targets.delete(*self.map_targets.get_children())
            for marker in result['markers']:
                target = next(t for t in self.project.data['candidates'] if t['id'] == marker['target_id'])
                objectives = sorted({p['objective'] for p in marker['photos'] if p['status'] == 'confirmed'})
                self.map_targets.insert('', 'end', iid=target['id'], text=target['name'], values=(', '.join(objectives) or 'none confirmed',))
            self.status.set('%d views in this independent map. Relative image pixels only; inspect automatic seams.' % len(result['tiles']))
            if result.get('navigation'):
                dx, dy = result['navigation']['offset_from_view_centre_px']
                self.map_status.set('Current flake is %.1f px right / %.1f px down from selected view centre (image axes, not stage movement). %s' %
                                    (dx, dy, 'Inside this view.' if result['navigation']['inside_current_view'] else 'Outside this view.'))
            return True
        handled = super().handle_result(kind, result)
        if kind == 'capture' and 'result' in result:
            observation = result['result'].get('map_observation')
            if observation:
                self.log_run('Map: ' + observation['status'] + '. ' + observation['reason'])
                self.refresh_map_choices()
                if self.tabs.select() == str(self.map_tab):
                    self.show_map()
        return handled
