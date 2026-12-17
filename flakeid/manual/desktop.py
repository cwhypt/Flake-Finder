"""Project and annotation workflow on top of the image-preview window."""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import re
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
import numpy as np

from .config import Settings
from .contrast import detect, export, measure_regions
from .gui import Window
from .images import read_image
from .project import Project
from .register import objective_magnification, project_search
from .stitch import stitch
from .layers import LayerModel
from .project import checksum
from .terraces import analyze as analyze_terraces, export as export_terraces
from .terraces import overlay_report


class Desktop(Window):
    def __init__(self, root):
        super().__init__(root)
        root.title('Flake Finder - Manual microscope projects')
        root.geometry('1320x920')
        self.project = None
        self.current_id = None
        self.states = {}
        self.substrate_rois, self.exclude_rois, self.measurement_rois = [], [], []
        self.region_rows = []
        self.link_rows = []
        self.manual_high_id = None
        self.edit_region = None
        self.project_title = tk.StringVar(value='Session only - create a project to save photos and regions')
        bar = ttk.Frame(self.panel)
        bar.pack(fill='x', before=self.panel.winfo_children()[0])
        ttk.Button(bar, text='New project', command=self.new_project).pack(side='left')
        ttk.Button(bar, text='Open project', command=self.open_project).pack(side='left')
        ttk.Button(bar, text='Save', command=self.save_project).pack(side='left')
        ttk.Label(bar, textvariable=self.project_title, wraplength=300).pack(side='bottom', fill='x')
        self.infer_objective = tk.BooleanVar(value=True)
        ttk.Checkbutton(self.panel, text='Read objective prefix from filename (e.g. 50x ...)', variable=self.infer_objective).pack(before=self.files, anchor='w')
        group_row = ttk.Frame(self.panel)
        group_row.pack(fill='x', before=self.tabs)
        ttk.Label(group_row, text='Sample / chip group:').pack(side='left')
        self.group = tk.StringVar(value='')
        ttk.Entry(group_row, textvariable=self.group, width=21).pack(side='right')
        self.regions_tab = ttk.Frame(self.tabs, padding=5)
        self.tabs.add(self.regions_tab, text='Regions')
        ttk.Label(self.regions_tab, text='Show original, then drag a rectangle.').pack(anchor='w')
        self.mode = tk.StringVar(value='substrate')
        for label, value in [('Bare substrate (cyan)', 'substrate'), ('Exclude from analysis / matches (red)', 'exclude'),
                             ('Measure local contrast (green)', 'measurement'), ('Pin stable flake target (yellow)', 'candidate'),
                             ('Position high-mag field manually (magenta)', 'link')]:
            ttk.Radiobutton(self.regions_tab, text=label, variable=self.mode, value=value).pack(anchor='w')
        self.region_list = tk.Listbox(self.regions_tab, height=9, width=39, exportselection=False)
        self.region_list.pack(fill='x', pady=6)
        self.region_list.bind('<<ListboxSelect>>', self.inspect_region)
        ttk.Button(self.regions_tab, text='Remove selected region / target', command=self.remove_region).pack(fill='x')
        ttk.Button(self.regions_tab, text='Redraw selected region (keep target ID)', command=self.redraw_region).pack(fill='x')
        ttk.Button(self.regions_tab, text='Preview and measure', command=self.preview).pack(fill='x')
        self.measure_text = tk.Text(self.regions_tab, width=38, height=12, wrap='word', state='disabled')
        self.measure_text.pack(fill='both', expand=True, pady=6)
        ttk.Label(self.regions_tab, text='Measurement boxes should be inside one terrace.\nBoxes are manual samples, not automatic terrace masks.\nThree spread-out substrate regions enable a plane.', justify='left').pack(anchor='w')
        links = ttk.Frame(self.tabs, padding=5)
        self.tabs.add(links, text='Links')
        ttk.Label(links, text='Select a high-mag photo, then search lower views.').pack(anchor='w')
        self.match_state = tk.StringVar(value='Search status: not searched')
        ttk.Label(links, textvariable=self.match_state, wraplength=360).pack(anchor='w')
        self.low_choice = ttk.Combobox(links, state='readonly', width=38)
        self.low_choice.pack(fill='x', pady=4)
        ttk.Button(links, text='Search position in lower views', command=self.search).pack(fill='x')
        self.link_list = tk.Listbox(links, width=39, height=10, exportselection=False)
        self.link_list.pack(fill='x', pady=5)
        self.link_list.bind('<<ListboxSelect>>', self.inspect_link)
        ttk.Label(links, text='Optional flake association:').pack(anchor='w')
        self.target_choice = ttk.Combobox(links, state='readonly', width=38)
        self.target_choice.pack(fill='x')
        ttk.Button(links, text='Confirm selected position', command=lambda: self.review('confirmed')).pack(fill='x')
        ttk.Button(links, text='Reject selected position', command=lambda: self.review('rejected')).pack(fill='x')
        ttk.Button(links, text='Draw corrected field in chosen low view', command=self.manual_position).pack(fill='x')
        ttk.Label(links, text='Choose a specific low view for manual positioning.\nMatches always require inspection.\nNCC is not a probability; duplicates may be ambiguous.', justify='left').pack(anchor='w', pady=6)
        self.refresh_choices()
        self.terrace_result = None
        self.layer_model = None
        terrace_tab = ttk.Frame(self.tabs, padding=5)
        self.tabs.add(terrace_tab, text='Terraces')
        ttk.Label(terrace_tab, text='Select a pinned target or analyze the current photo.').pack(anchor='w')
        self.terrace_target = ttk.Combobox(terrace_tab, state='readonly', width=38)
        self.terrace_target.pack(fill='x')
        self.terrace_target_ids = [None]
        self.refresh_terrace_targets()
        self.terrace_entries = {}
        for name in ('terrace_min_area_px', 'terrace_colour_tolerance', 'terrace_gradient_max', 'terrace_scale', 'terrace_edge_px'):
            row = ttk.Frame(terrace_tab)
            row.pack(fill='x', pady=3)
            ttk.Label(row, text=name, width=27).pack(side='left')
            value = tk.StringVar(value=str(getattr(self.settings, name)))
            ttk.Entry(row, textvariable=value, width=9).pack(side='right')
            self.terrace_entries[name] = value
        ttk.Button(terrace_tab, text='Segment selected target / photo', command=self.segment_terraces).pack(fill='x', pady=4)
        ttk.Button(terrace_tab, text='Show saved analysis for selected target', command=self.show_saved_terraces).pack(fill='x')
        ttk.Button(terrace_tab, text='Export last terrace result...', command=self.export_terraces).pack(fill='x')
        ttk.Button(terrace_tab, text='Load experimental layer reference...', command=self.load_layer_model).pack(fill='x')
        ttk.Button(terrace_tab, text='Disable layer reference', command=self.clear_layer_model).pack(fill='x')
        self.layer_label = tk.StringVar(value='Layer inference disabled')
        ttk.Label(terrace_tab, textvariable=self.layer_label, wraplength=370).pack(anchor='w', pady=5)
        self.terrace_text = tk.Text(terrace_tab, width=40, height=15, wrap='word', state='disabled')
        self.terrace_text.pack(fill='both', expand=True)
        root.protocol('WM_DELETE_WINDOW', self.close)

    def get_settings(self):
        settings = super().get_settings()
        if hasattr(self, 'terrace_entries'):
            for name, entry in self.terrace_entries.items():
                value = entry.get().strip()
                setattr(settings, name, int(value) if name in ('terrace_min_area_px', 'terrace_edge_px') else float(value))
        return settings.validate()

    def set_settings(self, settings):
        self.settings = settings
        for key, value in self.entries.items():
            v = getattr(settings, key)
            value.set('' if v is None else str(v))
        for key, value in getattr(self, 'terrace_entries', {}).items():
            value.set(str(getattr(settings, key)))

    def load_settings(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(filetypes=[('Settings', '*.json')])
        if path:
            try:
                self.set_settings(Settings.load(path))
            except (ValueError, OSError) as exc:
                messagebox.showerror('Settings', str(exc))

    def local_state(self, path):
        return self.states.setdefault(str(path), dict(settings=asdict(self.settings), substrate_rois=[], exclude_rois=[], measurement_rois=[]))

    def persist_current(self):
        if self.image is None or not hasattr(self, 'current_path'):
            return
        settings = self.get_settings()
        self.settings = settings
        state = self.project.image(self.current_id) if self.project and self.current_id else self.local_state(self.current_path)
        if state.get('settings') != asdict(settings) or state.get('sample_group', state.get('source_group', '')) != self.group.get().strip() or any(state.get(key, []) != value for key, value in (
                ('substrate_rois', self.substrate_rois), ('exclude_rois', self.exclude_rois))):
            for key in ('detail_analysis', 'detail_warning', 'detail_review', 'colour_diagnostics', 'original_analysis', 'screening_summary', 'screening_warning',
                        'detection_proposals', 'blob_proposals', 'analysis_summary'):
                state.pop(key, None)
        old_group = state.get('sample_group', state.get('source_group', ''))
        if self.project and old_group != self.group.get().strip():
            for link in self.project.data['links']:
                if self.current_id in (link['low_id'], link['high_id']):
                    link.update(status='rejected', review_reason='sample_group_changed')
        state.update(settings=asdict(settings), sample_group=self.group.get().strip(), substrate_rois=deepcopy(self.substrate_rois),
                     exclude_rois=deepcopy(self.exclude_rois), measurement_rois=deepcopy(self.measurement_rois))
        if self.project:
            self.project.save()

    def new_project(self):
        if self.busy:
            return
        try:
            self.persist_current()
            path = filedialog.asksaveasfilename(title='New project (photos are copied next to it)', defaultextension='.json')
            if not path:
                return
            project = Project.create(path)
            for photo in (self.paths if self.project is None else []):
                state = self.local_state(photo)
                mask_path = None
                record = project.add_image(photo, Settings(**state['settings']), mask_path)
                record['sample_group'] = state.get('sample_group', '')
                for key in ('substrate_rois', 'exclude_rois', 'measurement_rois'):
                    record[key] = deepcopy(state.get(key, []))
            project.save()
            self.attach_project(project)
        except (ValueError, OSError, TypeError) as exc:
            messagebox.showerror('Project', str(exc))

    def open_project(self):
        if self.busy:
            return
        try:
            self.persist_current()
            path = filedialog.askopenfilename(title='Open manual-microscope project', filetypes=[('Project', '*.json')])
            if path:
                self.attach_project(Project.load(path))
        except (ValueError, OSError, TypeError, KeyError) as exc:
            messagebox.showerror('Project', str(exc))

    def attach_project(self, project):
        self.project = project
        self.layer_model = LayerModel(project.data['layer_reference']) if project.data.get('layer_reference') else None
        if hasattr(self, 'layer_label'):
            self.layer_label.set('Experimental reference: ' + self.layer_model.data['objective'] + ' / ' + self.layer_model.data['source'] if self.layer_model else 'Layer inference disabled')
        self.current_id = None
        self.image = None
        self.manual_high_id = None
        self.project_title.set(project.path.name + ' (autosaved)')
        self.paths = [str(project.asset(r['file'])) for r in project.data['images']]
        self.files.delete(0, 'end')
        for r in project.data['images']:
            self.files.insert('end', r.get('sample_group', r.get('source_group', '')) + ' | ' + r['settings']['objective'] + ' | ' + r['name'])
        if self.paths:
            self.files.selection_set(0)
            self.select()
        else:
            self.canvas.delete('all')
            self.refresh_choices()
        self.status.set('Project ready. Import photos; substrate / exclusion / target regions are saved automatically.')

    def save_project(self):
        if self.busy:
            return
        if not self.project:
            self.new_project()
            return
        try:
            self.persist_current()
            self.project.save()
            self.status.set('Saved ' + str(self.project.path))
        except (ValueError, OSError) as exc:
            messagebox.showerror('Project', str(exc))

    def open(self):
        if self.busy:
            return
        try:
            self.persist_current()
            paths = filedialog.askopenfilenames(filetypes=[('Photographs', '*.jpg *.jpeg *.png *.bmp *.tif *.tiff')])
            if not paths:
                return
            settings = self.get_settings()
            self.settings = settings
            infer = self.infer_objective.get()
            group = self.group.get().strip()
            if self.project:
                project = Project(self.project.path, deepcopy(self.project.data))
                def import_photos():
                    ids = []
                    for photo in paths:
                        values = asdict(settings)
                        prefix = re.match(r'^(\d+(?:\.\d+)?)[xX×](?:\s|_)', Path(photo).name)
                        if infer and prefix:
                            values['objective'] = prefix.group(1) + 'x'
                            if values['objective'] != settings.objective:
                                values['pixel_um'] = None
                        record = project.add_image(photo, Settings(**values))
                        from .calibration import calibrated_settings
                        record['settings'] = asdict(calibrated_settings(project, Settings(**values), record['width'], record['height']))
                        if 'sample_group' not in record:
                            record['sample_group'] = group
                        ids.append(record['id'])
                    project.save()
                    return project, ids
                self.work(import_photos, 'import')
            else:
                self.paths = list(paths)
                self.current_id = None
                self.image = None
                self.files.delete(0, 'end')
                for p in paths:
                    state = self.local_state(p)
                    state.setdefault('sample_group', group)
                    prefix = re.match(r'^(\d+(?:\.\d+)?)[xX×](?:\s|_)', Path(p).name)
                    if infer and prefix:
                        state['settings']['objective'] = prefix.group(1) + 'x'
                        if state['settings']['objective'] != settings.objective:
                            state['settings']['pixel_um'] = None
                    self.files.insert('end', state['settings']['objective'] + ' | ' + Path(p).name)
                self.files.selection_set(0)
                self.select()
        except (ValueError, OSError) as exc:
            messagebox.showerror('Photos', str(exc))

    def select(self, event=None):
        if self.busy or not self.files.curselection():
            return
        try:
            self.persist_current()
            index = self.files.curselection()[0]
            self.current_path = self.paths[index]
            self.current_id = self.project.data['images'][index]['id'] if self.project else None
            state = self.project.image(self.current_id) if self.project else self.local_state(self.current_path)
            self.set_settings(Settings(**state['settings']))
            self.group.set(state.get('sample_group', state.get('source_group', '')))
            self.image = read_image(self.current_path)
            if self.project:
                self.mask_path = self.project.asset(state['mask_file']) if state.get('mask_file') else None
            else:
                companion = Path(self.current_path).with_name(Path(self.current_path).stem + '_mask.png')
                self.mask_path = companion if companion.exists() else None
            self.mask = cv2.imdecode(np.fromfile(str(self.mask_path), np.uint8), cv2.IMREAD_GRAYSCALE) if self.mask_path else None
            if self.mask_path and self.mask is None:
                raise ValueError('Cannot read coverage mask')
            self.substrate_rois = deepcopy(state.get('substrate_rois', []))
            self.exclude_rois = deepcopy(state.get('exclude_rois', []))
            self.measurement_rois = deepcopy(state.get('measurement_rois', []))
            self.preview_result = None
            self.terrace_result = None
            self.edit_region = None
            self.measure_text.configure(state='normal')
            self.measure_text.delete('1.0', 'end')
            self.measure_text.insert('end', 'Preview this photo to calculate current measurements.')
            self.measure_text.configure(state='disabled')
            self.refresh_regions()
            self.refresh_choices()
            self.show(self.image)
            self.status.set('Original: ' + state.get('name', Path(self.current_path).name) + '. Draw regions in the Regions tab.')
            if hasattr(self, 'terrace_text'):
                saved = state.get('terrace_analysis')
                self.terrace_text.configure(state='normal')
                self.terrace_text.delete('1.0', 'end')
                self.terrace_text.insert('end', 'Saved analysis is available in project JSON; recalculate to inspect current settings.' if saved else 'Choose a target and segment to inspect terrace proposals.')
                self.terrace_text.configure(state='disabled')
        except (ValueError, OSError, TypeError) as exc:
            messagebox.showerror('Image', str(exc))

    def select_id(self, image_id):
        index = next(i for i, r in enumerate(self.project.data['images']) if r['id'] == image_id)
        self.files.selection_clear(0, 'end')
        self.files.selection_set(index)
        self.files.see(index)
        self.select()

    def show(self, bgr, scale=None):
        super().show(bgr, scale)
        on_grid = self.original_visible or (self.preview_result is not None and
                  (bgr is self.preview_result['overlay'] or bgr is self.preview_result['heatmap']))
        if bgr is None or not on_grid or not hasattr(self, 'substrate_rois'):
            return
        fx, fy = self.display_factor
        for key, colour in [('substrate_rois', 'cyan'), ('exclude_rois', 'red'), ('measurement_rois', 'lime')]:
            for x, y, w, h in getattr(self, key):
                self.canvas.create_rectangle(x / fx, y / fy, (x + w) / fx, (y + h) / fy, outline=colour, width=2)
        if self.project and self.current_id:
            for candidate in self.project.data['candidates']:
                if candidate['image_id'] == self.current_id:
                    x, y, w, h = candidate['roi']
                    self.canvas.create_rectangle(x / fx, y / fy, (x + w) / fx, (y + h) / fy, outline='yellow', width=2)
                    self.canvas.create_text(x / fx, y / fy, text=candidate['name'], fill='yellow', anchor='sw')

    def end_roi(self, event):
        if not self.original_visible or self.busy or not hasattr(self, 'drag_start'):
            return
        super().end_roi(event)
        rect = self.roi
        if min(rect[2:]) < 1:
            self.status.set('Empty region ignored.')
            return
        try:
            mode = self.mode.get()
            if self.edit_region is not None:
                kind, index = self.edit_region
                if kind == 'candidate':
                    candidate = next(c for c in self.project.data['candidates'] if c['id'] == index)
                    candidate.update(roi=rect, roi_source='user_adjusted')
                    if candidate.get('terrace_analysis'):
                        candidate['terrace_analysis']['stale_reason'] = 'Target boundary was redrawn; recalculate'
                    for link in self.project.data['links']:
                        if link.get('candidate_id') == index and link['status'] in ('confirmed', 'manual'):
                            link.update(status='suggested', review_reason='target_edited')
                else:
                    getattr(self, kind + '_rois')[index] = rect
                self.edit_region = None
                self.persist_current()
            elif mode == 'link':
                if not self.project or not self.manual_high_id or self.current_id == self.manual_high_id:
                    raise ValueError('Use Links > Draw corrected field to choose the high and low images first')
                self.project.add_link(self.current_id, self.manual_high_id, rect)
                self.project.save()
                self.manual_high_id = None
            elif mode == 'candidate':
                if not self.project:
                    raise ValueError('Create a project first to pin stable flake IDs')
                self.persist_current()
                self.project.add_region(self.current_id, 'candidate', rect)
                self.project.save()
            else:
                getattr(self, mode + '_rois').append(rect)
                self.persist_current()
            self.preview_result = None
            self.refresh_regions()
            self.refresh_choices()
            self.show(self.image, 1 / self.display_factor[0])
            self.status.set('Region saved. Preview again to recalculate.' if self.project else 'Region stored in this session. Create a project to save it.')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Region', str(exc))

    def redraw_region(self):
        if self.busy or not self.region_list.curselection():
            return
        self.edit_region = self.region_rows[self.region_list.curselection()[0]]
        self.show(self.image)
        self.status.set('Drag a replacement rectangle. Existing target ID will be kept; associated positions need review again.')

    def inspect_region(self, event=None):
        if self.busy or not self.region_list.curselection():
            return
        kind, index = self.region_rows[self.region_list.curselection()[0]]
        if kind != 'candidate' or not self.project:
            return
        candidate = next(c for c in self.project.data['candidates'] if c['id'] == index)
        text = '%s\nStable ID: %s\nStatus: %s\n' % (candidate['name'], candidate['id'], candidate['status'])
        if candidate.get('reference_rows'):
            text += '\nReference from another agent; layers are unverified:\n'
            for row in candidate['reference_rows']:
                text += '%sL: %s%%; N_cont=%s\n' % (row['layer'], row['share_of_layer_pct'], row['N_cont'])
        text += '\nTarget boxes may include substrate. Choose an interior measurement region for contrast; no layers are inferred from this box.'
        self.measure_text.configure(state='normal')
        self.measure_text.delete('1.0', 'end')
        self.measure_text.insert('end', text)
        self.measure_text.configure(state='disabled')

    def clear_roi(self):
        if self.busy:
            return
        self.substrate_rois = []
        self.persist_current()
        self.preview_result = None
        self.refresh_regions()
        self.show(self.image)
        self.status.set('Substrate regions cleared; next preview estimates a smooth background.')

    def refresh_regions(self):
        if not hasattr(self, 'region_list'):
            return
        self.region_list.delete(0, 'end')
        self.region_rows = []
        for kind in ('substrate', 'exclude', 'measurement'):
            for index, rect in enumerate(getattr(self, kind + '_rois')):
                self.region_rows.append((kind, index))
                self.region_list.insert('end', '%s %s' % (kind, rect))
        if self.project and self.current_id:
            for candidate in self.project.data['candidates']:
                if candidate['image_id'] == self.current_id:
                    self.region_rows.append(('candidate', candidate['id']))
                    self.region_list.insert('end', candidate['name'] + ' ' + str(candidate['roi']))

    def remove_region(self):
        if self.busy or not self.region_list.curselection():
            return
        try:
            kind, index = self.region_rows[self.region_list.curselection()[0]]
            if kind == 'candidate':
                self.project.data['candidates'] = [c for c in self.project.data['candidates'] if c['id'] != index]
                for record in self.project.data['images']:
                    association = record.get('flake_association')
                    if association and association.get('target_id') == index:
                        association.update(status='rejected', review_reason='target_removed')
                for link in self.project.data['links']:
                    if link.get('candidate_id') == index:
                        link['candidate_id'] = None
            else:
                getattr(self, kind + '_rois').pop(index)
            self.persist_current()
            self.preview_result = None
            self.refresh_regions()
            self.refresh_choices()
            self.show(self.image)
        except (ValueError, OSError) as exc:
            messagebox.showerror('Region', str(exc))

    def preview(self):
        if self.image is None or self.busy:
            return
        try:
            self.persist_current()
            settings = self.get_settings()
            image, mask = self.image, self.mask
            rois, exclusions, measures = deepcopy(self.substrate_rois), deepcopy(self.exclude_rois), deepcopy(self.measurement_rois)
            def calculate():
                result = detect(image, settings, mask, substrate_rois=rois, exclude_rois=exclusions)
                result['measurements'] = measure_regions(result, measures)
                return result
            self.work(calculate, 'preview')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Settings', str(exc))

    def export(self):
        if self.image is None or self.busy:
            return
        try:
            self.persist_current()
            settings = self.get_settings()
            output = filedialog.askdirectory(title='Choose an EMPTY analysis output folder')
            if output:
                path, mask = self.current_path, self.mask_path
                rois = dict(substrate_rois=deepcopy(self.substrate_rois), exclude_rois=deepcopy(self.exclude_rois), measurement_rois=deepcopy(self.measurement_rois))
                self.work(lambda: (export(path, settings, output, mask, **rois), output), 'export')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Export', str(exc))

    def stitch(self):
        if self.image is None or self.busy:
            return
        try:
            self.persist_current()
            settings = self.get_settings()
            states = self.project.data['images'] if self.project else [self.local_state(p) for p in self.paths]
            sample = self.group.get().strip()
            group = [(p, r) for p, r in zip(self.paths, states) if r['settings']['objective'] == settings.objective
                     and r.get('sample_group', r.get('source_group', '')) == sample]
            output = filedialog.askdirectory(title='Choose an EMPTY folder for %s maps (%d photos)' % (settings.objective, len(group)))
            if output:
                self.work(lambda: (stitch([p for p, r in group], settings, output, log=lambda s: self.events.put(('log', s)),
                                         exclusions=[r.get('exclude_rois', []) for p, r in group]), output), 'stitch')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Stitch', str(exc))

    def refresh_choices(self):
        self.low_ids = []
        self.target_ids = [None]
        names = ['All lower-magnification views']
        targets = ['No flake association']
        self.link_rows = []
        self.link_list.delete(0, 'end')
        search_state = self.project.image(self.current_id).get('search_status', 'not searched') if self.project and self.current_id else 'not searched'
        self.match_state.set('Search status: ' + search_state)
        if self.project:
            for r in self.project.data['images']:
                self.low_ids.append(r['id'])
                names.append(r.get('sample_group', r.get('source_group', '')) + ' | ' + r['settings']['objective'] + ' | ' + r['name'])
            for c in self.project.data['candidates']:
                self.target_ids.append(c['id'])
                targets.append(c['name'] + ' | ' + self.project.image(c['image_id'])['name'])
            for link in self.project.data['links']:
                if self.current_id in (link['high_id'], link['low_id']):
                    self.link_rows.append(link)
                    score = 'manual' if link['ncc'] is None else '%.3f' % link['ncc']
                    self.link_list.insert('end', '%s | %s | %s' % (link['status'], score, self.project.image(link['low_id'])['name']))
        self.low_choice['values'] = names
        self.low_choice.current(0)
        self.target_choice['values'] = targets
        self.target_choice.current(0)
        self.refresh_terrace_targets()

    def refresh_terrace_targets(self):
        if not hasattr(self, 'terrace_target'):
            return
        self.terrace_target_ids = [None]
        names = ['Whole current photo']
        if self.project and self.current_id:
            for target in self.project.data['candidates']:
                if target['image_id'] == self.current_id:
                    names.append(target['name'])
                    self.terrace_target_ids.append(target['id'])
        self.terrace_target['values'] = names
        self.terrace_target.current(0)

    def load_layer_model(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(title='Experimental layer reference', filetypes=[('JSON', '*.json')])
        if not path:
            return
        try:
            self.layer_model = LayerModel.load(path)
            self.layer_label.set('Experimental reference: ' + self.layer_model.data['objective'] + ' / ' + self.layer_model.data['source'])
            if self.project:
                self.project.data['layer_reference'] = deepcopy(self.layer_model.data)
                self.project.save()
        except (ValueError, OSError) as exc:
            messagebox.showerror('Layer reference', str(exc))

    def clear_layer_model(self):
        if self.busy:
            return
        self.layer_model = None
        self.layer_label.set('Layer inference disabled')
        if self.project:
            self.project.data.pop('layer_reference', None)
            self.project.save()

    def segment_terraces(self):
        if self.busy or self.image is None:
            return
        try:
            self.persist_current()
            settings = self.get_settings()
            selected = self.terrace_target_ids[max(0, self.terrace_target.current())]
            target = next((c for c in self.project.data['candidates'] if c['id'] == selected), None) if self.project else None
            roi = deepcopy(target['roi']) if target else None
            image, mask, image_id = self.image, self.mask, self.current_id
            rois, exclusions = deepcopy(self.substrate_rois), deepcopy(self.exclude_rois)
            model = self.layer_model
            image_hash = self.project.image(image_id)['sha256'] if self.project else checksum(self.current_path)
            def calculate():
                detection = detect(image, settings, mask, substrate_rois=rois, exclude_rois=exclusions)
                result = analyze_terraces(image, detection, settings, roi, selected, model, image_hash)
                result['report'].update(settings=asdict(settings), substrate_rois=rois, exclude_rois=exclusions,
                                        image_sha256=image_hash, background_method=detection['background_method'],
                                        effective_threshold=detection['threshold'], image_id=image_id)
                return result
            self.work(calculate, 'terraces')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Terraces', str(exc))

    def export_terraces(self):
        if self.busy or self.terrace_result is None:
            return
        path = filedialog.askdirectory(title='Choose an EMPTY terrace output folder')
        if path:
            result = self.terrace_result
            self.work(lambda: (export_terraces(result, path), path), 'terrace_export')

    def show_saved_terraces(self):
        if self.busy or not self.project or not self.current_id:
            return
        selected = self.terrace_target_ids[max(0, self.terrace_target.current())]
        state = next((c for c in self.project.data['candidates'] if c['id'] == selected), None) if selected else self.project.image(self.current_id)
        report = state.get('terrace_analysis') if state else None
        if report is None:
            self.status.set('No saved terrace analysis for this scope; segment it first.')
            return
        self.show(overlay_report(self.image, report))
        self.display_terrace_summary(report, saved=True)
        self.status.set('Showing saved boundaries and their recorded settings. Recalculate after changing regions/settings; export requires recalculation.')

    def display_terrace_summary(self, report, saved=False):
        text = ('SAVED RESULT - may differ from current settings\n' if saved else '')
        text += '%d proposals; %d assigned / %d foreground pixels\nUnassigned edges: %d\n' % (len(report['terraces']), report['assigned_pixels'], report['foreground_pixels'], report['unassigned_foreground_pixels'])
        for terrace in report['terraces']:
            text += '\nT%d: %d px; %.1f%% of foreground\nRGB C=%s\n' % (terrace['terrace_id'], terrace['area_px'], terrace['share_of_foreground_pct'], np.round(terrace['contrast_rgb'], 4))
            prediction = terrace.get('layers')
            if prediction:
                text += 'Layers: %s; N=%s; candidates=%s\n' % (prediction['status'], '%.2f' % prediction['N_cont'] if prediction.get('N_cont') is not None else '?', prediction.get('candidate_layers', []))
            text += 'Flags: ' + ', '.join(terrace['flags']) + '\n'
        self.terrace_text.configure(state='normal')
        self.terrace_text.delete('1.0', 'end')
        self.terrace_text.insert('end', text)
        self.terrace_text.configure(state='disabled')

    def search(self):
        if self.busy:
            return
        if not self.project or not self.current_id:
            messagebox.showinfo('Project', 'Create / open a project and select a high-magnification image first.')
            return
        try:
            self.persist_current()
            high_id = self.current_id
            choice = self.low_choice.current()
            low_ids = [self.low_ids[choice - 1]] if choice > 0 else None
            project = self.project
            self.work(lambda: (high_id, project_search(project, high_id, low_ids, log=lambda s: self.events.put(('log', s)))), 'search')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Search', str(exc))

    def inspect_link(self, event=None):
        if self.busy or not self.link_list.curselection():
            return
        try:
            link = self.link_rows[self.link_list.curselection()[0]]
            low = read_image(self.project.asset(self.project.image(link['low_id'])['file']))
            high = read_image(self.project.asset(self.project.image(link['high_id'])['file']))
            x, y, w, h = link['rect_px']
            crop = low[round(y):round(y + h), round(x):round(x + w)].copy()
            cv2.rectangle(low, (round(x), round(y)), (round(x + w), round(y + h)), (0, 255, 0), 6)
            cards = []
            for name, im in [('LOW VIEW', low), ('LOW CROP', crop), ('HIGH PHOTO', high)]:
                card = np.full((350, 420, 3), 35, np.uint8)
                scale = min(410 / im.shape[1], 310 / im.shape[0])
                tile = cv2.resize(im, (max(1, round(im.shape[1] * scale)), max(1, round(im.shape[0] * scale))))
                card[35:35 + tile.shape[0], :tile.shape[1]] = tile
                cv2.putText(card, name, (10, 23), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 1)
                cards.append(card)
            self.show(np.concatenate(cards, axis=1))
            self.status.set('Inspect field structure before confirming. Status: ' + link['status'])
        except (ValueError, OSError, cv2.error) as exc:
            messagebox.showerror('Link', str(exc))

    def review(self, status):
        if self.busy or not self.project or not self.link_list.curselection():
            return
        try:
            link = self.link_rows[self.link_list.curselection()[0]]
            candidate_id = self.target_ids[max(0, self.target_choice.current())] if status == 'confirmed' else None
            self.project.review_link(link['id'], status, candidate_id)
            self.project.save()
            self.refresh_choices()
            self.status.set('Position ' + status + ' and saved.')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Link', str(exc))

    def manual_position(self):
        if self.busy or not self.project or not self.current_id:
            return
        choice = self.low_choice.current()
        if choice <= 0:
            messagebox.showinfo('Manual position', 'Choose a specific low-magnification reference in the dropdown first.')
            return
        low_id = self.low_ids[choice - 1]
        try:
            high = self.project.image(self.current_id)
            low = self.project.image(low_id)
            if objective_magnification(low['settings']['objective']) >= objective_magnification(high['settings']['objective']):
                raise ValueError('Choose a lower-magnification reference')
            high_group = high.get('sample_group', high.get('source_group', ''))
            low_group = low.get('sample_group', low.get('source_group', ''))
            if high_group and high_group != low_group:
                raise ValueError('Choose a reference from the same sample / chip group')
            self.manual_high_id = self.current_id
            self.select_id(low_id)
            self.mode.set('link')
            self.tabs.select(self.regions_tab)
            self.status.set('Drag the high-magnification field location on this low view. It will be saved as a manual position.')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Manual position', str(exc))

    def handle_result(self, kind, result):
        if kind == 'terraces':
            self.terrace_result = result
            report = result['report']
            self.show(result['overlay'])
            self.display_terrace_summary(report)
            if self.project:
                target_id = report.get('target_id')
                if target_id:
                    target = next(c for c in self.project.data['candidates'] if c['id'] == target_id)
                    target['terrace_analysis'] = deepcopy(report)
                else:
                    self.project.image(self.current_id)['terrace_analysis'] = deepcopy(report)
                self.project.save()
            self.status.set('Terrace proposals saved; inspect boundaries and unassigned pixels. Layer estimates, when enabled, remain experimental.')
            return True
        if kind == 'terrace_export':
            self.status.set('Terrace report, label mask and overlay saved in ' + result[1])
            return True
        if kind == 'import':
            project, ids = result
            selected = ids[-1] if ids else None
            self.attach_project(project)
            if selected:
                self.select_id(selected)
            return True
        if kind == 'search':
            high_id, report = result
            for suggestion in report['suggestions']:
                existing = next((v for v in self.project.data['links'] if v['high_id'] == high_id and v['low_id'] == suggestion['low_id']
                                 and np.max(np.abs(np.array(v['rect_px']) - suggestion['rect_px'])) < 2), None)
                if existing is None:
                    self.project.add_link(suggestion['low_id'], high_id, suggestion['rect_px'], suggestion['ncc'], source='search')
            self.project.image(high_id)['search_status'] = report['status']
            self.project.save()
            self.refresh_choices()
            if self.link_rows:
                self.link_list.selection_set(0)
                self.inspect_link()
            self.status.set('Search: %s. %s' % (report['status'], report['reason']))
            return True
        if kind == 'preview':
            self.preview_result = result
            self.show(result['overlay'])
            text = 'Background: %s\nNoise floor: %.4f; effective threshold: %.4f\n' % (result['background_method'], result['noise_floor'], result['threshold'])
            for index, measurement in enumerate(result['measurements'], 1):
                text += '\nRegion %d: %d pixels\nRGB C: %s\n' % (index, measurement['valid_pixels'], np.round(measurement['contrast_rgb'], 4) if measurement['contrast_rgb'] is not None else 'no usable pixels')
            text += '\n' + '\n'.join(result['warnings'])
            self.measure_text.configure(state='normal')
            self.measure_text.delete('1.0', 'end')
            self.measure_text.insert('end', text)
            self.measure_text.configure(state='disabled')
            self.status.set('%d candidates; threshold %.4f, noise floor %.4f; %s. Manual measurements contain no layer inference.' %
                            (len(result['candidates']), result['threshold'], result['noise_floor'], result['background_method']))
            return True
        return False

    def close(self):
        if self.busy:
            messagebox.showinfo('Working', 'Wait for the current operation to finish before closing.')
            return
        try:
            self.persist_current()
            self.root.destroy()
        except (ValueError, OSError) as exc:
            messagebox.showerror('Save', str(exc))
