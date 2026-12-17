"""Inspect map-overlap duplicate suggestions; merging always requires a button click."""
import tkinter as tk
from tkinter import messagebox,ttk

from . import merges
from .images import read_image
from .reviewui import PhotoPane


class DuplicateWindow:
    def __init__(self,app):
        self.app=app
        self.window=tk.Toplevel(app.root)
        self.window.title('重复 flake 检查 · 人工确认')
        self.window.geometry('1120x760')
        self.window.minsize(950,650)
        self.window.transient(app.root)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW',self.close)
        ttk.Label(self.window,text='只依据同一局部地图中的目标框重叠提出建议，不自动确认身份。请比较形状与邻近标记。',padding=8,wraplength=1000).pack(fill='x')
        bar=ttk.Frame(self.window,padding=8)
        bar.pack(fill='x')
        self.choice=ttk.Combobox(bar,state='readonly',width=70)
        self.choice.pack(side='left',fill='x',expand=True)
        self.choice.bind('<<ComboboxSelected>>',lambda e:self.inspect())
        ttk.Button(bar,text='刷新建议',command=self.refresh).pack(side='left',padx=5)
        panes=ttk.Panedwindow(self.window,orient='horizontal')
        panes.pack(fill='both',expand=True,padx=8)
        self.left,self.right=PhotoPane(panes),PhotoPane(panes)
        panes.add(self.left,weight=1)
        panes.add(self.right,weight=1)
        self.status=tk.StringVar()
        ttk.Label(self.window,textvariable=self.status,wraplength=1050,padding=8).pack(fill='x')
        row=ttk.Frame(self.window,padding=8)
        row.pack(fill='x')
        self.merge_button=ttk.Button(row,text='确认是同一 flake，保留左侧 ID 并合并',command=self.merge,style='Accent.TButton')
        self.merge_button.pack(side='left')
        ttk.Button(row,text='撤销最近一次合并',command=self.undo).pack(side='left',padx=8)
        ttk.Button(row,text='关闭',command=self.close).pack(side='right')
        self.rows=[]
        self.refresh()
        self.fit_timer=self.window.after_idle(self.fit)

    def fit(self):
        self.left.fit()
        self.right.fit()

    def refresh(self):
        self.rows=merges.suggestions(self.app.project)
        targets={c['id']:c for c in self.app.project.data['candidates']}
        self.choice['values']=['%s ↔ %s | 重叠 %.0f%%' % (targets[r['a']]['name'],targets[r['b']]['name'],r['overlap_fraction']*100) for r in self.rows]
        if self.rows:
            self.choice.current(0)
            self.inspect()
        else:
            self.choice.set('')
            self.status.set('没有同一地图中可靠重叠的目标建议。不同独立区域不比较坐标，也不会强行合并。')
            for pane in (self.left,self.right):
                pane.canvas.delete('all')
                pane.image=None
            self.merge_button.configure(state='disabled')

    def inspect(self):
        index=self.choice.current()
        if not 0<=index<len(self.rows):
            return
        row=self.rows[index]
        for key,pane in [('a',self.left),('b',self.right)]:
            target=next(c for c in self.app.project.data['candidates'] if c['id']==row[key])
            record=self.app.project.image(target['image_id'])
            image=read_image(self.app.project.asset(record['file']))
            pane.load(image,record['id'],target['name']+' | '+record['name'],boxes=[[*target['roi'],'yellow']])
        self.merge_button.configure(state='normal')
        self.status.set('框重叠 %.1f%%，中心距离 %.1f px。合并保留全部照片、归属状态与原目标快照；不改变拼图。' % (row['overlap_fraction']*100,row['distance_px']))

    def merge(self):
        if self.app.busy or not 0<=self.choice.current()<len(self.rows):
            return
        row=self.rows[self.choice.current()]
        try:
            merges.merge(self.app.project,row['a'],row['b'])
            self.changed()
        except (ValueError,OSError) as exc:
            messagebox.showerror('合并目标',str(exc),parent=self.window)

    def undo(self):
        if self.app.busy:
            return
        try:
            merges.undo(self.app.project)
            self.changed()
        except (ValueError,OSError) as exc:
            messagebox.showerror('撤销合并',str(exc),parent=self.window)

    def changed(self):
        self.app.project.save()
        self.app.active_target=self.app.project.data.get('active_capture_target')
        self.app.refresh_run_lists()
        self.app.refresh_choices()
        self.app.refresh_regions()
        self.app.refresh_map_choices()
        self.app.update_run_state()
        self.refresh()

    def close(self):
        self.window.after_cancel(self.fit_timer)
        self.window.grab_release()
        self.window.destroy()
