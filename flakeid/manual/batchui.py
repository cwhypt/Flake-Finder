"""Batch analysis control; pause camera discovery while reviewing saved photographs."""
from copy import deepcopy
import threading
import tkinter as tk
from tkinter import messagebox,ttk

from . import batch
from .project import Project


class BatchWindow:
    def __init__(self,app):
        self.app=app
        app.persist_current()
        self.was_paused=app.paused
        app.paused=True
        self.cancel=threading.Event()
        self.timer=None
        self.done=None
        self.window=tk.Toplevel(app.root)
        self.window.title('批量重分析 · 已保存照片')
        self.window.geometry('850x600')
        self.window.minsize(750,550)
        self.window.transient(app.root)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW',self.close)
        ttk.Label(self.window,text='使用与自动收图相同的分析流程。每张照片完成后保存；原图、目标 ID、归属与地图保留。\n重新分析会清除相应旧质量复核；物镜仍由你手动操作。',padding=12,wraplength=780).pack(fill='x')
        row=ttk.Frame(self.window,padding=10)
        row.pack(fill='x')
        ttk.Label(row,text='样品').pack(side='left')
        groups=list(dict.fromkeys(r.get('sample_group',r.get('source_group','')) for r in app.project.data['images']))
        self.groups=[None]+groups
        self.group=ttk.Combobox(row,state='readonly',values=['全部样品']+[g or '(未分组)' for g in groups],width=24)
        self.group.current(0)
        if app.group.get() in groups:
            self.group.current(groups.index(app.group.get())+1)
        self.group.pack(side='left',padx=6)
        ttk.Label(row,text='倍率').pack(side='left',padx=5)
        self.objective=ttk.Combobox(row,state='readonly',values=['全部倍率','5x','10x','20x','50x'],width=14)
        self.objective.current(0)
        self.objective.pack(side='left')
        self.failed=tk.BooleanVar(value=False)
        ttk.Checkbutton(self.window,text='只重试失败或曾回退的照片（缺标定等）',variable=self.failed).pack(anchor='w',padx=14)
        row=ttk.Frame(self.window,padding=10)
        row.pack(fill='x')
        self.start_button=ttk.Button(row,text='开始批量分析',command=self.start,style='Accent.TButton')
        self.start_button.pack(side='left')
        self.resume_button=ttk.Button(row,text='继续上次未完成照片',command=lambda:self.start(resume=True))
        self.resume_button.pack(side='left',padx=8)
        self.cancel_button=ttk.Button(row,text='取消（本张完成后停止）',command=self.cancel_run,state='disabled')
        self.cancel_button.pack(side='right')
        self.progress=ttk.Progressbar(self.window,mode='determinate')
        self.progress.pack(fill='x',padx=12,pady=5)
        self.status=tk.StringVar(value='选择范围后开始；取消或重启后可继续未完成的照片。')
        ttk.Label(self.window,textvariable=self.status,padding=10,wraplength=780).pack(fill='x')
        table_frame=ttk.Frame(self.window)
        table_frame.pack(fill='both',expand=True,padx=12)
        self.table=ttk.Treeview(table_frame,columns=('mode','count','status'),show='tree headings',height=12)
        self.table.heading('#0',text='照片')
        self.table.column('#0',width=350,minwidth=180)
        for key,label in [('mode','模式'),('count','候选数'),('status','状态')]:
            self.table.heading(key,text=label)
            self.table.column(key,width=110,minwidth=75)
        scroll=ttk.Scrollbar(table_frame,command=self.table.yview)
        scroll.pack(side='right',fill='y')
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(fill='both',expand=True)
        self.table.bind('<<TreeviewSelect>>',self.inspect)
        ttk.Button(self.window,text='关闭',command=self.close).pack(anchor='e',padx=12,pady=10)
        self.rows={}
        self.resume_button.configure(state='normal' if batch.pending(app.project) else 'disabled')
        runs=app.project.data.get('analysis_runs',[])
        if runs:
            last=runs[-1]
            self.progress.configure(maximum=max(1,len(last['requested_ids'])))
            for old in last['rows']:
                self.received(old)
            if last['status'] in ('complete','cancelled'):
                self.finished(last)
                self.status.set('上次记录：'+self.status.get())
            else:
                self.status.set('上次运行未结束，已有 %d 张照片保存。可继续剩余照片或选择新范围重分析。' % len(last['rows']))

    def start(self,resume=False):
        if self.app.busy:
            return
        objective=None if self.objective.current()==0 else self.objective.get()
        try:
            ids=batch.resume_selection(self.app.project) if resume else batch.selection(self.app.project,
                  self.groups[self.group.current()],objective,self.failed.get())
        except ValueError as exc:
            messagebox.showerror('继续批量分析','上次运行后的标定或识别参数已变化。请按所需范围开始新一轮批量分析，避免混用旧设置。\n\n'+str(exc),parent=self.window)
            return
        if not ids:
            self.status.set('没有符合条件的照片。')
            return
        self.app.persist_current()
        snapshot=Project(self.app.project.path,deepcopy(self.app.project.data))
        selected=self.app.current_id
        self.cancel.clear()
        self.done=None
        self.rows={}
        self.table.delete(*self.table.get_children())
        self.progress.configure(maximum=len(ids),value=0)
        def calculate():
            try:
                result=batch.analyze(snapshot,ids,self.cancel,
                       progress=lambda row:self.app.events.put(('batch_progress',(self,row))))
            except Exception as exc:
                # Reattach the last saved checkpoint before the GUI can save its
                # old project object over newer per-photo results.
                try:
                    saved=Project.load(snapshot.path)
                except Exception:
                    saved=snapshot
                run=deepcopy(saved.data.get('analysis_runs',[dict(requested_ids=ids,rows=[])])[-1])
                done={row['image_id'] for row in run['rows']}
                run.update(status='interrupted',completed_count=sum(row['status']=='complete' for row in run['rows']),
                           failed_count=sum(row['status']=='failed' for row in run['rows']),
                           unprocessed_ids=[key for key in ids if key not in done])
                result=dict(project=saved,run=run,fatal_error=str(exc))
            return dict(**result,selected_id=selected,receiver=self)
        self.controls(True)
        self.status.set('正在处理 %d 张照片…' % len(ids))
        self.app.work(calculate,'batch_analysis')
        self.timer=self.window.after(150,self.wait)

    def controls(self,running):
        self.start_button.configure(state='disabled' if running else 'normal')
        self.resume_button.configure(state='disabled' if running or not batch.pending(self.app.project) else 'normal')
        self.cancel_button.configure(state='normal' if running else 'disabled')

    def received(self,row):
        self.rows[row['image_id']]=row
        self.table.insert('','end',iid=row['image_id'],text=row['name'],values=(row.get('mode','—'),row.get('candidate_count','—'),
                          '已回退' if row.get('fallback') else '已完成' if row['status']=='complete' else '失败'))
        self.table.see(row['image_id'])
        self.progress.configure(value=row['index'])
        self.status.set('%d / %d · %s' % (row['index'],row['total'],row['name']))

    def finished(self,run):
        self.done=run
        self.status.set('%s：完成 %d（其中回退 %s），失败 %d，未处理 %d。' % ({'cancelled':'已取消','interrupted':'本轮中断'}.get(run['status'],'本轮结束'),
                         run['completed_count'],str(run['fallback_count']) if 'fallback_count' in run else '旧记录未统计',run['failed_count'],len(run['unprocessed_ids'])))
        self.controls(False)

    def wait(self):
        if self.app.busy:
            self.timer=self.window.after(150,self.wait)
        else:
            self.timer=None
            if self.done is None:
                self.status.set('本轮未正常结束：'+self.app.status.get()+'。已保存照片可保留，重开后可继续。')
                self.controls(False)

    def cancel_run(self):
        self.cancel.set()
        self.cancel_button.configure(state='disabled')
        self.status.set('取消请求已记录；当前照片完成并保存后停止。')

    def inspect(self,event=None):
        if self.table.selection():
            row=self.rows[self.table.selection()[0]]
            self.status.set(row.get('error') or row.get('fallback') or '; '.join(row.get('warnings',[])) or '该照片分析完成。')

    def close(self):
        if self.app.busy:
            messagebox.showinfo('正在分析','可先点击取消，等待本张照片保存后关闭。',parent=self.window)
            return
        if self.timer:
            self.window.after_cancel(self.timer)
        self.app.paused=self.was_paused
        self.window.grab_release()
        self.window.destroy()
        self.app.update_run_state()
