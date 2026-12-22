"""Run-centred manual acquisition: folder inbox, latest photo, candidates and current flake."""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2

from .acquisition import FolderInbox, capture_context, import_capture, pin_proposal, review_capture
from .config import Settings
from .desktop import Desktop
from . import screening


class Workbench(Desktop):
    def project_dialog(self,action):
        if self.busy:
            return
        if self.camera_window is not None and self.camera_window.saving:
            self.status.set('正在保存原图，请写入完成后切换项目。')
            return
        previous_pause=getattr(self,'paused',False)
        watching=getattr(self,'running',False)
        try:
            if watching:
                self.paused=True
                self.checkpoint_queue()
            action()
        except (ValueError,OSError) as exc:
            messagebox.showerror('Project',str(exc))
        finally:
            if hasattr(self,'paused'):
                self.paused=previous_pause if self.running else False
                self.update_run_state()

    def new_project(self):
        return self.project_dialog(super().new_project)

    def open_project(self):
        return self.project_dialog(super().open_project)

    def preview(self):
        if self.image is None or self.busy:
            return
        if not self.project or not self.current_id:
            return super().preview()
        from .analysis import analyze_record
        from .project import Project
        try:
            self.persist_current()
            snapshot = Project(self.project.path, deepcopy(self.project.data))
            image_id, photo, mask, settings = self.current_id, self.image, self.mask, self.get_settings()
            def calculate():
                result = analyze_record(snapshot, snapshot.image(image_id), photo, settings, mask)
                snapshot.save()
                return snapshot, image_id, result
            self.work(calculate, 'manual_analysis')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Analysis', str(exc))

    def __init__(self, root):
        super().__init__(root)
        root.title('Flake Finder - Manual scan workstation')
        self.inbox = None
        self.acquisition_source = 'live'
        self.camera_window = None
        self.running = False
        self.paused = False
        self.pause_reason = None
        self.active_target = None
        self.capture_entry = None
        self.capture_worker = None
        self.capture_state_dirty = False
        self.capture_ui_dirty = False
        self.internal_attach = False
        self._debug, self._debug_project = None, None
        self.debug_var = tk.BooleanVar(value=False)
        self.debug_var.trace_add('write', self.debug_changed)
        self.latest_detection = None
        from .localmap import Locator
        self.locator = Locator()
        self.proposal_rows = []
        self.proposal_image_id = None
        self.run_tab = ttk.Frame(self.tabs, padding=6)
        self.tabs.insert(0, self.run_tab, text='Run')
        self.tabs.select(self.run_tab)
        self.run_state = tk.StringVar(value='Ready - open a project, choose the camera save folder, then Start')
        ttk.Label(self.run_tab, textvariable=self.run_state, font=('Segoe UI', 11, 'bold'), wraplength=430).pack(fill='x', pady=5)
        row = ttk.Frame(self.run_tab)
        row.pack(fill='x')
        self.start_button = ttk.Button(row, text='Start / resume', command=self.start_run)
        self.start_button.pack(side='left')
        ttk.Button(row, text='Pause', command=self.pause_run).pack(side='left', padx=4)
        ttk.Button(row, text='Stop', command=self.stop_run).pack(side='left')
        self.progress = ttk.Progressbar(self.run_tab, mode='indeterminate')
        self.progress.pack(fill='x', pady=5)
        self.folder = tk.StringVar()
        ttk.Button(self.run_tab, text='Camera save folder...', command=self.choose_folder).pack(fill='x')
        ttk.Entry(self.run_tab, textvariable=self.folder).pack(fill='x')
        self.include_old = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.run_tab, text='Include existing photos when starting a new watch', variable=self.include_old).pack(anchor='w')
        row = ttk.Frame(self.run_tab)
        row.pack(fill='x', pady=4)
        ttk.Label(row, text='Explore:').pack(side='left')
        self.explore_lens = ttk.Combobox(row, values=['5x', '10x'], width=7, state='readonly')
        self.explore_lens.set('10x')
        self.explore_lens.pack(side='left')
        ttk.Label(row, text='  Capturing:').pack(side='left')
        self.capture_lens = ttk.Combobox(row, values=['5x', '10x', '20x', '50x'], width=8, state='readonly')
        self.capture_lens.set('10x')
        self.capture_lens.pack(side='left')
        self.capture_lens.bind('<<ComboboxSelected>>', lambda event: self.update_run_state())
        sample_row = ttk.Frame(self.run_tab)
        sample_row.pack(fill='x', pady=2)
        ttk.Label(sample_row, text='Sample:').pack(side='left')
        self.sample_material = ttk.Combobox(sample_row, values=['graphite', 'hbn', 'tmd'], width=9)
        self.sample_material.set('graphite')
        self.sample_material.pack(side='left')
        ttk.Label(sample_row, text=' oxide nm').pack(side='left')
        self.sample_oxide = ttk.Entry(sample_row, width=6)
        self.sample_oxide.insert(0, '285')
        self.sample_oxide.pack(side='left')
        self.sample_rhombo = tk.BooleanVar(value=True)
        ttk.Checkbutton(sample_row, text='Rhombo ranking', variable=self.sample_rhombo).pack(side='left')
        ttk.Button(sample_row, text='Set', width=5, command=self.apply_sample_info).pack(side='right')
        self.sample_label = tk.StringVar(value='Sample material/oxide not set: candidates are unranked contrast blobs')
        ttk.Label(self.run_tab, textvariable=self.sample_label, wraplength=430).pack(fill='x')
        self.flake_label = tk.StringVar(value='Current flake: none - exploring')
        ttk.Label(self.run_tab, textvariable=self.flake_label, wraplength=430).pack(fill='x', pady=4)
        target_row = ttk.Frame(self.run_tab)
        target_row.pack(fill='x')
        self.flake_choice = ttk.Combobox(target_row, state='readonly', width=30)
        self.flake_choice.pack(side='left', fill='x', expand=True)
        ttk.Button(target_row, text='Use flake', command=self.use_flake).pack(side='right')
        ttk.Button(self.run_tab, text='Continue exploring (return to exploration objective)', command=self.continue_exploring).pack(fill='x', pady=3)
        candidate_bar = ttk.Frame(self.run_tab)
        candidate_bar.pack(fill='x')
        ttk.Label(candidate_bar, text='Candidates (double-click image or row):').pack(side='left')
        ttk.Button(candidate_bar, text='Analyze photo', command=self.preview).pack(side='right')
        self.proposals = ttk.Treeview(self.run_tab, columns=('area', 'contrast', 'layers', 'core'), show='tree headings', height=6, selectmode='browse')
        self.proposals.heading('#0', text='Candidate')
        self.proposals.heading('area', text='Area px')
        self.proposals.heading('contrast', text='RGB |C|')
        self.proposals.column('#0', width=120)
        self.proposals.column('area', width=85)
        self.proposals.column('contrast', width=85)
        self.proposals.heading('layers', text='Layers')
        self.proposals.heading('core', text='Core um2')
        self.proposals.column('layers', width=55)
        self.proposals.column('core', width=75)
        self.proposals.pack(fill='x')
        self.proposals.bind('<<TreeviewSelect>>', self.inspect_proposal)
        ttk.Button(self.run_tab, text='Keep selected candidate and photograph this flake', command=self.keep_proposal).pack(fill='x')
        photo_tabs = ttk.Notebook(self.run_tab)
        photo_tabs.pack(fill='x', pady=4)
        self.pending = tk.Listbox(photo_tabs, height=3, width=40, exportselection=False)
        photo_tabs.add(self.pending, text='Awaiting confirmation')
        self.flake_photos = tk.Listbox(photo_tabs, height=3, width=40, exportselection=False)
        photo_tabs.add(self.flake_photos, text='Current flake photos')
        self.flake_photos.bind('<<ListboxSelect>>', self.show_flake_photo)
        self.pending.bind('<<ListboxSelect>>', self.show_pending)
        row = ttk.Frame(self.run_tab)
        row.pack(fill='x')
        ttk.Button(row, text='Confirm photo belongs to flake', command=lambda: self.review_photo(True)).pack(side='left')
        ttk.Button(row, text='Reject association', command=lambda: self.review_photo(False)).pack(side='left')
        self.run_log = tk.Text(self.run_tab, height=4, width=40, state='disabled', wrap='word', font=('Consolas', 9))
        self.run_log.pack(fill='both', expand=True, pady=5)
        self.canvas.bind('<Double-Button-1>', self.click_candidate)
        self.refresh_run_lists()
        root.after(500, self.tick)

    # --- debug mode: keep many frames and detailed logs next to the project (see debuglog) ----------------------------
    def debug_changed(self, *args):
        if self.project is not None:
            self.project.data['debug_mode'] = bool(self.debug_var.get())
        if not self.debug_var.get() and self._debug is not None:
            self._debug.event('debug_switched_off')
            self._debug.close()
            self._debug, self._debug_project = None, None
        elif self.debug_var.get():
            self.debug_recorder()

    def debug_recorder(self):
        """The recorder of this session, or None when debug mode is off. Call on the Tk thread."""
        if not self.debug_var.get() or self.project is None:
            return None
        if self._debug is not None and self._debug_project != self.project.path:
            self._debug.close()
            self._debug = None
        if self._debug is None:
            from .debuglog import DebugRecorder
            try:
                self._debug = DebugRecorder(self.project.path.parent / (self.project.path.stem + '_debug'), self.project.path)
            except OSError as exc:
                self.debug_var.set(False)
                messagebox.showerror('调试模式', '无法创建调试文件夹：%s' % exc)
                return None
            self._debug_project = self.project.path
            self.log_run('调试模式已开启：调试记录保存在 ' + str(self._debug.folder))
            self._debug.snapshot('project_at_start', self.project.data)
        return self._debug

    def debug_event(self, kind, **data):
        recorder = self.debug_recorder()
        if recorder is not None:
            recorder.event(kind, **data)
        return recorder

    def open_debug_folder(self):
        import os
        import subprocess
        import sys
        if self.project is None:
            return
        folder = self._debug.folder if self._debug is not None else self.project.path.parent / (self.project.path.stem + '_debug')
        if not folder.exists():
            self.log_run('还没有调试记录；勾选“调试模式”后才会生成。')
            return
        try:
            if sys.platform.startswith('win'):
                os.startfile(str(folder))
            else:
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', str(folder)])
        except OSError as exc:
            self.log_run('无法打开文件夹：%s（位置：%s）' % (exc, folder))

    def log_run(self, message):
        self.run_log.configure(state='normal')
        self.run_log.insert('end', message + '\n')
        self.run_log.see('end')
        self.run_log.configure(state='disabled')

    def choose_folder(self):
        if self.running or self.busy:
            messagebox.showinfo('Camera folder', 'Stop the run before changing its folder.')
            return
        folder = filedialog.askdirectory(title='Camera software output folder (original photos)')
        if folder:
            self.acquisition_source = 'folder'
            self.folder.set(folder)
            self.inbox = None

    def context(self):
        context = capture_context(self.project, self.group.get(), self.capture_lens.get(), self.explore_lens.get(), self.active_target)
        profiles = self.project.data.get('capture_profiles', {})
        profile = profiles.get(context['objective'])
        settings = self.get_settings()
        if settings.objective != context['objective']:
            settings = Settings(**profile) if profile else Settings(objective=context['objective'])
        context['settings'] = asdict(settings)
        if self.acquisition_source == 'live':
            context['settings']['min_overlap'] = Settings().min_overlap
        return context

    def start_run(self):
        if self.busy:
            return
        if self.project and self.project.data.get('simulation') and not self.project.data.get('offline_replay'):
            messagebox.showinfo('合成演示','演示项目不连接真实相机文件夹。使用真实显微镜前，请新建或打开真实项目。')
            return
        if self.project is None:
            self.new_project()
            if self.project is None:
                return
        try:
            self.persist_current()
            if self.acquisition_source == 'live':
                from .calibration import install_a5_calibrations
                install_a5_calibrations(self.project)
            context = self.context()
            if not self.folder.get().strip():
                raise ValueError('Choose the camera save folder first')
            folder = Path(self.folder.get()).resolve()
            if self.project.data.get('offline_replay') and (self.acquisition_source != 'live' or
                    folder != self.project.path.parent / (self.project.path.stem + '_captures')):
                raise ValueError('离线验收仅接收本项目的回放抓拍，不能监听真实相机文件夹')
            asset_dir = (self.project.path.parent / (self.project.path.stem + '_assets')).resolve()
            if folder == asset_dir or asset_dir in folder.parents:
                raise ValueError('Choose the camera output folder, not project assets')
            if self.inbox is None or self.inbox.folder != folder:
                self.inbox = FolderInbox(folder, self.include_old.get())
                saved = self.project.data.get('capture_run', {})
                if saved.get('folder') == str(folder):
                    self.inbox.restore(saved.get('queue', []))
            self.running, self.paused = True, False
            self.pause_reason = None
            self.project.data['capture_run'] = dict(folder=str(folder), source=self.acquisition_source,
                                                  exploration_objective=context['exploration_objective'], queue=self.queue_state())
            self.project.data.setdefault('capture_profiles', {})[context['objective']] = context['settings']
            self.project.save()
            self.tabs.select(self.run_tab)
            self.log_run('Started: ' + str(folder) + '; select the actual objective before saving each photo.')
            self.update_run_state()
            return True
        except (ValueError, OSError) as exc:
            messagebox.showerror('Start run', str(exc))

    def pause_run(self):
        self.paused = True
        self.pause_reason = None
        self.log_run('Paused; queued files keep their original flake/objective context.')
        self.update_run_state()

    def stop_run(self):
        self.running = False
        self.paused = False
        self.pause_reason = None
        self.log_run('Stopped. In-flight import may finish; Start resumes the same inbox.')
        self.update_run_state()

    def update_run_state(self):
        state = 'Paused' if self.paused and self.running else ('Watching' if self.running else 'Stopped / ready')
        name = next((c['name'] for c in self.project.data['candidates'] if c['id'] == self.active_target), None) if self.project else None
        self.flake_label.set('Current flake: ' + (name or 'none - exploring'))
        if hasattr(self, 'sample_label'):
            info = screening.sample_info_for(self.project, self.group.get()) if self.project else {}
            self.sample_label.set('Sample info: %s on %g nm oxide, rhombo ranking %s' % (
                info['material'], info['oxide_nm'], 'on' if info.get('screening', 'rhombo') != 'off' else 'off')
                if info else 'Sample material/oxide not set: candidates are unranked contrast blobs')
        queue = len(self.inbox.entries) if self.inbox else 0
        pending = sum(bool(r.get('analysis_pending')) for r in self.project.data['images']) if self.project else 0
        self.run_state.set('%s | %s | %s | %d 待导入/拼接 · %d 待识别' %
                           (state, self.group.get() or 'no sample', self.capture_lens.get(), queue, pending))

    def tick(self):
        try:
            ready = []
            if self.running and not self.paused and self.project:
                context = self.context()
                ready = self.inbox.poll(context)
                if not self.busy:
                    self.checkpoint_queue()
                if ready and not self.busy and not (self.capture_worker and self.capture_worker.busy):
                    if not self.live_view_active():
                        self.persist_current()
                    selected = next((e for e in ready if e['context']['mode'] == 'detail'), ready[0])
                    self.capture_entry = selected
                    entry = deepcopy(selected)
                    from .captureworker import CaptureWorker
                    if self.capture_worker is None:
                        self.capture_worker = CaptureWorker(self.events)
                    self.capture_worker.submit(self.project, entry, self.inbox)
            if (self.project and not self.busy and not ready and
                    not (self.capture_worker and self.capture_worker.busy)):
                pending = [r for r in self.project.data['images'] if r.get('analysis_pending') and r.get('pending_entry')]
                if pending:
                    from .captureworker import CaptureWorker
                    if self.capture_worker is None:
                        self.capture_worker = CaptureWorker(self.events)
                    record = next((r for r in pending if r['settings']['objective'] == '50x'), pending[0])
                    self.capture_worker.submit(self.project, record['pending_entry'], self.inbox, record['id'])
            self.update_run_state()
        except (ValueError, OSError) as exc:
            self.paused = True
            self.pause_reason = str(exc)
            self.log_run('Paused: ' + str(exc))
            self.update_run_state()
        self.root.after(500, self.tick)

    def queue_state(self):
        return [deepcopy(entry) for entry in self.inbox.entries.values()] if self.inbox else []

    def live_view_active(self):
        return self.camera_window is not None and not self.camera_window.closed

    def save_capture_state(self):
        if self.live_view_active():
            self.capture_state_dirty = True
            return  # Raw pixels + frozen intent journals already provide crash recovery.
        self.project.save()
        self.capture_state_dirty = False
        if self.inbox:
            self.inbox.commit_intents()

    def finish_live_capture(self):
        """Flush after the live window has closed, so full-project IO cannot stall it."""
        if self.capture_state_dirty and self.project:
            self.save_capture_state()
        if self.capture_ui_dirty and self.project:
            selected, lens, group = self.current_id, self.capture_lens.get(), self.group.get()
            self.internal_attach = True
            try:
                self.attach_project(self.project)
                if selected:
                    self.select_id(selected)
            finally:
                self.internal_attach = False
                self.capture_lens.set(lens)
                self.group.set(group)
            self.capture_ui_dirty = False

    def checkpoint_queue(self):
        if self.project and self.inbox:
            run = self.project.data.setdefault('capture_run', {})
            current = self.queue_state()
            if run.get('queue') != current or run.get('capture_objective') != self.capture_lens.get():
                run['queue'] = current
                run['capture_objective'] = self.capture_lens.get()
                self.save_capture_state()

    def attach_project(self, project):
        if (hasattr(self, 'camera_window') and not self.internal_attach and self.live_view_active()):
            self.camera_window.close()
            if self.live_view_active():
                raise ValueError('Wait for the original photo to finish saving before switching projects')
        if hasattr(self, 'inbox') and not self.internal_attach:
            if self.inbox is not None and self.project is not None:
                self.checkpoint_queue()
                if self.project.path==project.path:
                    project.data['capture_run']=deepcopy(self.project.data.get('capture_run',{}))
            self.running = False
            self.inbox = None
            saved = project.data.get('active_capture_target')
            self.active_target = saved if any(c['id'] == saved for c in project.data['candidates']) else None
        super().attach_project(project)
        if hasattr(self, 'debug_var'):
            self.debug_var.set(bool(project.data.get('debug_mode')))
        if hasattr(self, 'folder'):
            run = project.data.get('capture_run', {})
            self.folder.set(run.get('folder', self.folder.get()))
            self.explore_lens.set(run.get('exploration_objective', '10x'))
            if not self.internal_attach:
                self.acquisition_source = run.get('source', 'folder' if run.get('folder') else 'live')
                self.capture_lens.set(run.get('capture_objective', self.explore_lens.get()))
            self.refresh_run_lists()

    def select(self, event=None):
        super().select(event)
        if hasattr(self,'sample_material') and self.project and not self.busy:
            info=screening.sample_info_for(self.project,self.group.get())
            if info:
                self.sample_material.set(info['material'])
                self.sample_oxide.delete(0,'end')
                self.sample_oxide.insert(0,'%g' % info['oxide_nm'])
                self.sample_rhombo.set(info.get('screening','rhombo')!='off')
        if hasattr(self, 'proposals') and not self.busy:
            self.latest_detection = None
            self.refresh_run_lists()
            self.populate_proposals()

    def populate_proposals(self, rows=None):
        self.proposals.delete(*self.proposals.get_children())
        if rows is None:
            rows = self.project.image(self.current_id).get('detection_proposals', []) if self.project and self.current_id else []
            if self.project and self.current_id:
                from .shortlist import for_record
                rows = for_record(self.project, self.project.image(self.current_id), self.image)
        if self.project and self.current_id and self.project.image(self.current_id)['settings']['objective'] in ('5x', '10x'):
            from .shortlist import select
            rows = select(rows, count=self.project.data.get('candidate_limit', 50))[0]
        self.proposal_rows = rows
        self.proposal_image_id = self.current_id
        for index, proposal in enumerate(rows):
            ranked = proposal.get('source') == 'rhombo'
            self.proposals.insert('', 'end', iid=str(index),
                                  text=('#%d flake %s' % (proposal['rank'], proposal['flake_id'])) if ranked
                                  else 'Candidate %s' % proposal['candidate_id'],
                                  values=(proposal['area_px'], '%.3f' % proposal['contrast_norm'],
                                          proposal['layers'] if ranked else '', '%.0f' % proposal['core_um2'] if ranked else ''))

    def refresh_run_lists(self):
        if not hasattr(self, 'flake_choice'):
            return
        targets = self.project.data['candidates'] if self.project else []
        self.run_target_ids = [c['id'] for c in targets]
        self.flake_choice['values'] = [c['name'] + ' | ' + self.project.image(c['image_id'])['name'] for c in targets]
        if self.active_target in self.run_target_ids:
            self.flake_choice.current(self.run_target_ids.index(self.active_target))
        elif targets:
            self.flake_choice.current(0)
        else:
            self.flake_choice.set('')
        self.pending.delete(0, 'end')
        self.flake_photos.delete(0, 'end')
        self.flake_photo_ids = []
        self.pending_ids = []
        if self.project:
            for record in self.project.data['images']:
                association = record.get('flake_association')
                if self.active_target and association and association['target_id'] == self.active_target:
                    self.flake_photo_ids.append(record['id'])
                    self.flake_photos.insert('end', record['settings']['objective'] + ' | ' + association['status'] + ' | ' + record['name'])
                if association and association['status'] == 'pending':
                    target = next((c for c in targets if c['id'] == association['target_id']), None)
                    self.pending_ids.append(record['id'])
                    self.pending.insert('end', record['name'] + ' -> ' + (target['name'] if target else 'removed target'))
            target = next((c for c in targets if c['id'] == self.active_target), None)
            if target:
                record = self.project.image(target['image_id'])
                self.flake_photo_ids.insert(0, record['id'])
                self.flake_photos.insert(0, record['settings']['objective'] + ' | target overview | ' + record['name'])

    def use_flake(self):
        if self.busy or not self.project or self.flake_choice.current() < 0:
            return
        self.active_target = self.run_target_ids[self.flake_choice.current()]
        self.project.data['active_capture_target'] = self.active_target
        self.project.data.pop('return_view', None)           # picked outside the guided flow: no saved view to return to
        self.project.data.pop('return_live', None)
        self.project.save()
        target = next(c for c in self.project.data['candidates'] if c['id'] == self.active_target)
        record = self.project.image(target['image_id'])
        self.select_id(record['id'])
        self.refresh_run_lists()
        self.log_run('Current flake: ' + target['name'] + '. Select the capture objective, focus and save a photo.')
        self.update_run_state()

    def continue_exploring(self):
        if self.busy:
            return
        self.active_target = None
        if self.project:
            self.project.data.pop('active_capture_target', None)
            self.project.data.pop('return_view', None)
            self.project.data.pop('return_live', None)
            self.project.save()
        self.capture_lens.set(self.explore_lens.get())
        self.log_run('Explore next field. Pending detail photos retain their earlier target.')
        self.refresh_run_lists()
        self.update_run_state()

    def apply_sample_info(self):
        if self.busy or not self.project:
            return
        try:
            info = screening.set_sample_info(self.project, self.group.get(), self.sample_material.get(),
                                             float(self.sample_oxide.get()), 'rhombo' if self.sample_rhombo.get() else 'off')
            self.project.save()
            self.latest_detection = None
            self.preview_result = None
            self.populate_proposals()
            self.log_run('Sample %s: %s on %g nm oxide, screening %s. Photos need the objective pixel size (um/px) '
                         'for ranking.' % (self.group.get().strip(), info['material'], info['oxide_nm'], info['screening']))
            self.update_run_state()
        except ValueError as exc:
            messagebox.showerror('Sample', str(exc))

    def inspect_proposal(self, event=None):
        if self.busy or not self.proposals.selection() or self.proposal_image_id != self.current_id:
            return
        p = self.proposal_rows[int(self.proposals.selection()[0])]
        overlay = self.image.copy()
        x, y, w, h = [p[k] for k in ('bbox_x', 'bbox_y', 'bbox_w', 'bbox_h')]
        cv2.rectangle(overlay, (x, y), (x + w, y + h), (0, 255, 255), 3)
        if p.get('source') == 'rhombo':
            cv2.drawMarker(overlay, (int(p['target_x_px']), int(p['target_y_px'])), (0, 0, 255), cv2.MARKER_CROSS, 40, 3)
        self.show(overlay)
        if p.get('source') == 'rhombo':
            self.status.set('Rank %d | flake %s | ~%d layers | score %.3f | clean core %.0f um2 | aim at the red cross' %
                            (p['rank'], p['flake_id'], p['layers'], p['score'], p['core_um2']))
            return
        self.status.set('Candidate %s | area %d px | RGB contrast %.4f, %.4f, %.4f' %
                        (p['candidate_id'], p['area_px'], p['contrast_r'], p['contrast_g'], p['contrast_b']))

    def click_candidate(self, event):
        if self.tabs.select() != str(self.run_tab) or self.busy or self.proposal_image_id != self.current_id:
            return
        if self.image is None or self.display_image.shape != self.image.shape:
            return
        fx, fy = self.display_factor
        x, y = self.canvas.canvasx(event.x) * fx, self.canvas.canvasy(event.y) * fy
        choices = [(p['bbox_w'] * p['bbox_h'], i) for i, p in enumerate(self.proposal_rows)
                   if p['bbox_x'] <= x < p['bbox_x'] + p['bbox_w'] and p['bbox_y'] <= y < p['bbox_y'] + p['bbox_h']]
        if choices:
            _, index = min(choices)
            self.proposals.selection_set(str(index))
            self.proposals.see(str(index))
            self.inspect_proposal()

    def start_roi(self, event):
        if hasattr(self, 'run_tab') and self.tabs.select() == str(self.run_tab):
            return
        super().start_roi(event)

    def keep_proposal(self):
        if self.busy or not self.project or not self.proposals.selection():
            return
        try:
            if self.proposal_image_id != self.current_id:
                raise ValueError('Candidate list belongs to a different photo; select it again')
            proposal = self.proposal_rows[int(self.proposals.selection()[0])]
            target = pin_proposal(self.project, self.current_id, proposal)
            self.active_target = target['id']
            self.project.data['active_capture_target'] = self.active_target
            self.project.data.pop('return_view', None)
            self.project.data.pop('return_live', None)
            self.project.save()
            self.refresh_regions()
            self.refresh_choices()
            self.refresh_run_lists()
            self.log_run('Kept ' + target['name'] + '; choose the next objective and photograph this flake.')
            self.update_run_state()
        except (ValueError, OSError) as exc:
            messagebox.showerror('Candidate', str(exc))

    def show_pending(self, event=None):
        if self.busy or not self.pending.curselection():
            return
        image_id = self.pending_ids[self.pending.curselection()[0]]
        self.select_id(image_id)
        self.pending.selection_set(self.pending_ids.index(image_id))
        self.status.set('Inspect this photo, then confirm or reject its recorded flake association. Position is not registered yet.')

    def show_flake_photo(self, event=None):
        if self.busy or not self.flake_photos.curselection():
            return
        image_id = self.flake_photo_ids[self.flake_photos.curselection()[0]]
        self.select_id(image_id)

    def review_photo(self, accept):
        if self.busy or not self.project:
            return
        try:
            image_id = self.pending_ids[self.pending.curselection()[0]] if self.pending.curselection() else self.current_id
            review_capture(self.project, image_id, accept)
            self.project.save()
            self.refresh_run_lists()
            self.log_run('Photo association ' + ('confirmed' if accept else 'rejected') + '. This does not confirm an image transform.')
        except (ValueError, OSError) as exc:
            messagebox.showerror('Photo association', str(exc))

    def handle_result(self, kind, result):
        if kind == 'live_snapshot':
            receiver = result['receiver']
            receiver.snapshot_saved(result)
            return True
        if kind == 'capture_background':
            self.capture_worker.busy = False
            if self.project is None or self.project.path != result['project_path'] or self.inbox is not result['inbox']:
                return True  # Original project's durable queue retains this entry for reopening.
            if self.busy:
                self.root.after(100, lambda: self.events.put(('capture_background', result)))
                self.capture_worker.busy = True
                return True
            if 'result' in result:
                from .captureworker import merge_result
                try:
                    merge_result(self.project, result['result'], result['baseline'])
                except ValueError:
                    return True  # Edited analysis inputs remain pending and get a new snapshot next tick.
            elif result.get('analysis_id'):
                record = self.project.image(result['analysis_id'])
                record.pop('analysis_pending', None)
                record.pop('pending_entry', None)
                record['capture_analysis_error'] = result['error']
                self.save_capture_state()
                return True
            return self.handle_result('capture', result)
        if kind == 'demo_create':
            self.demo_job=False
            self.attach_project(result)
            self.select_id(result.data['demo_start_image_id'])
            if hasattr(self,'setup_open') and self.setup_open.get():
                self.toggle_setup()
            self.tabs.select(self.run_tab)
            self.status.set('合成演示已打开：选用 DEMO Flake 1，再检查待确认的 50× 照片；此比例尺不可用于真实显微镜。')
            return True
        if kind == 'error' and getattr(self,'demo_job',False):
            self.demo_job=False
            self.paused=getattr(self,'demo_previous_pause',False)
        if kind == 'batch_progress':
            receiver,row=result
            receiver.received(row)
            return True
        if kind == 'batch_analysis':
            self.internal_attach=True
            try:
                self.attach_project(result['project'])
                if result['selected_id']:
                    self.select_id(result['selected_id'])
            finally:
                self.internal_attach=False
            self.latest_detection=None
            self.populate_proposals()
            self.refresh_run_lists()
            self.refresh_map_choices()
            result['receiver'].finished(result['run'])
            if result.get('fatal_error'):
                result['receiver'].status.set('已恢复最近检查点。批量分析中断：'+result['fatal_error'])
                self.status.set('批量分析中断，已保留检查点：'+result['fatal_error'])
                return True
            self.status.set('%s：%d 张完成，%d 张失败。' % ('批量分析已取消' if result['run']['status']=='cancelled' else '批量分析完成',
                            result['run']['completed_count'],result['run']['failed_count']))
            return True
        if kind == 'catalogue_export':
            self.status.set('已导出 %d flakes / %d 照片：%s/index.html' % (result['targets'],result['images'],result['directory']))
            return True
        if kind == 'colour_sample':
            project, sample, receiver = result
            self.project = project
            receiver(sample)
            return True
        if kind == 'manual_analysis':
            project, image_id, detection = result
            self.internal_attach = True
            try:
                self.attach_project(project)
                self.select_id(image_id)
            finally:
                self.internal_attach = False
            self.latest_detection = detection
            self.handle_result('preview', detection)
            return True
        if kind == 'capture':
            self.progress.stop()
            entry = result['entry']
            if 'error' in result:
                self.inbox.retry(entry)
                attempts = entry['attempts'] + 1
                if attempts >= 3:
                    self.inbox.finish(entry)
                    if self.camera_window is not None:
                        self.camera_window.capture_failed(entry, result['error'])
                    self.log_run('Skipped after 3 attempts: ' + Path(entry['path']).name + ': ' + result['error'] + '. Re-import manually or rewrite file to retry.')
                else:
                    self.log_run('Waiting / retry: ' + result['error'])
                self.checkpoint_queue()
                return True
            imported = result['result']
            self.inbox.finish(entry)
            if imported['duplicate']:
                self.checkpoint_queue()
                self.log_run('Duplicate ignored: ' + Path(entry['path']).name)
                if self.camera_window is not None:
                    self.camera_window.capture_finished(imported, entry)
                return True
            previous_id = self.current_id
            previous_lens = self.capture_lens.get()
            previous_explore = self.explore_lens.get()
            previous_group = self.group.get()
            pipeline = self.project.data.get('acquisition_style') in ('panorama', 'interleaved')
            live = self.live_view_active() and imported['project'] is self.project
            if live:
                self.capture_ui_dirty = True
            else:
                self.internal_attach = True
                try:
                    self.attach_project(imported['project'])
                    self.select_id(previous_id if pipeline and previous_id else imported['image_id'])
                finally:
                    self.internal_attach = False
            if pipeline:
                self.capture_lens.set(previous_lens)
                self.explore_lens.set(previous_explore)
                self.group.set(previous_group)
            self.latest_detection = imported['detection']
            if not live and self.current_id == imported['image_id']:
                self.show(self.latest_detection['overlay'])
                self.populate_proposals(self.latest_detection['candidates'])
            if not live:
                self.refresh_run_lists()
            self.checkpoint_queue()
            warning = self.project.image(imported['image_id']).get('screening_warning')
            analysis_error = self.project.image(imported['image_id']).get('capture_analysis_error')
            self.debug_event('analysis_result' if imported.get('analysis_only') else 'capture_imported',
                             path=entry['path'], image_id=imported['image_id'],
                             objective=entry['context']['objective'],
                             placement=(imported.get('map_observation') or {}).get('status'),
                             analysis_error=analysis_error,
                             candidate_count=len(imported['detection']['candidates']))
            if analysis_error:
                self.log_run('照片已保留，分析未完成：' + analysis_error + '。请检查照明/对焦后重拍，或手动重新分析。')
            if warning:
                self.log_run('Ranking unavailable, showing contrast blobs: ' + warning)
            self.log_run('Received ' + Path(entry['path']).name + ': %d candidates; %s' %
                         (len(imported['detection']['candidates']), 'confirm flake association below' if entry['context']['target_id'] else 'review any useful subset'))
            self.update_run_state()
            if self.camera_window is not None and self.camera_window.nav is not None:
                self.camera_window.nav.map_changed()
            if self.camera_window is not None and not self.project.image(imported['image_id']).get('analysis_pending'):
                self.camera_window.capture_finished(imported, entry)
            self.save_capture_state()
            return True
        handled = super().handle_result(kind, result)
        if kind == 'preview' and self.project and self.current_id:
            self.project.image(self.current_id)['detection_proposals'] = deepcopy(result['candidates'])
            self.project.save()
            self.populate_proposals(result['candidates'])
        return handled

    def close(self):
        if self.camera_window is not None and self.camera_window.saving:
            self.status.set('原图正在写入，保存完成后退出。')
            self.root.after(100, self.close)
            return
        if not self.busy:
            if self.camera_window is not None:
                self.camera_window.close()
            self.running = False
            self.checkpoint_queue()
            if self.capture_worker:
                self.capture_worker.close()
            if self._debug:
                self._debug.close()
                self._debug = None
        super().close()
