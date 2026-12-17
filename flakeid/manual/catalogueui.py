"""Flake table and visual shortlist, separate from acquisition controls."""
from copy import deepcopy
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import cv2
from PIL import Image, ImageTk

from . import catalogue
from .images import read_image


DECISIONS = {'全部':'all','未决定':'undecided','保留':'keep','待复核':'review','拒绝':'reject'}
QUALITY = {'全部':'all','未复核':'unreviewed','有分析待复核':'review','已接受':'accepted','需重拍':'retake','已拒绝':'rejected'}
ORDERS = {'clean area':'clean','score':'score','层数参考':'layers','名称':'name'}


class CatalogueWindow:
    def __init__(self, app):
        self.app = app
        app.persist_current()
        self.was_paused = app.paused
        app.paused = True
        self.window = tk.Toplevel(app.root)
        self.window.title('Flake Finder · Flake 结果库')
        self.window.geometry('%dx%d' % (max(1050,min(1420,app.root.winfo_screenwidth()-60)), max(700,min(900,app.root.winfo_screenheight()-100))))
        self.window.minsize(1050,700)
        self.window.transient(app.root)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW',self.close)
        bar = ttk.Frame(self.window,padding=8)
        bar.pack(fill='x')
        ttk.Label(bar,text='搜索').pack(side='left')
        self.search = tk.StringVar()
        ttk.Entry(bar,textvariable=self.search,width=12).pack(side='left',padx=5)
        self.decision_filter = self.combo(bar,'决定',list(DECISIONS))
        self.quality_filter = self.combo(bar,'质量',list(QUALITY))
        self.sort = self.combo(bar,'排序',list(ORDERS))
        ttk.Button(bar,text='刷新',command=self.refresh).pack(side='right')
        ttk.Button(bar,text='导出当前列表…',command=self.export).pack(side='right',padx=5)
        ttk.Button(bar,text='导出原版文件夹…',command=self.export_run).pack(side='right',padx=5)
        self.search.trace_add('write',lambda *a:self.refresh())
        panes = ttk.Panedwindow(self.window,orient='horizontal')
        panes.pack(fill='both',expand=True,padx=8)
        left = ttk.Frame(panes)
        right = ttk.Frame(panes,padding=8)
        panes.add(left,weight=3)
        panes.add(right,weight=2)
        self.tree = ttk.Treeview(left,columns=('sample','objectives','layers','clean','quality'),show='tree headings',selectmode='browse')
        for col,label,width in [('#0','Flake',145),('sample','样品',90),('objectives','已确认倍率',95),('layers','N参考',65),('clean','clean µm²',85),('quality','质量',85)]:
            self.tree.heading(col,text=label)
            self.tree.column(col,width=width,minwidth=55)
        scroll = ttk.Scrollbar(left,command=self.tree.yview)
        scroll.pack(side='right',fill='y')
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(fill='both',expand=True)
        self.tree.bind('<<TreeviewSelect>>',self.inspect)
        self.tree.bind('<Double-Button-1>',lambda e:self.review())
        self.window.bind('<Key>',self.key)
        self.image_label = ttk.Label(right,anchor='center')
        self.image_label.pack(fill='x')
        self.summary = tk.StringVar(value='保留 flake 后，可在这里比较、复核并导出结果。')
        ttk.Label(right,textvariable=self.summary,wraplength=430).pack(fill='x',pady=8)
        self.photo_table = ttk.Treeview(right,columns=('objective','ownership','quality'),height=3,show='tree headings',selectmode='browse')
        self.photo_table.heading('#0',text='照片')
        self.photo_table.column('#0',width=160,minwidth=70)
        for col,label in [('objective','倍率'),('ownership','归属'),('quality','质量')]:
            self.photo_table.heading(col,text=label)
            self.photo_table.column(col,width=75,minwidth=50)
        self.photo_table.pack(fill='x',pady=4)
        self.photo_table.bind('<<TreeviewSelect>>',self.show_photo)
        row = ttk.Frame(right)
        row.pack(fill='x')
        ttk.Button(row,text='复核所选 50× 照片',command=self.review).pack(side='left')
        ttk.Button(row,text='继续拍摄此 flake',command=self.use).pack(side='right')
        ttk.Label(right,text='名称 / 备注 / 挑样决定').pack(anchor='w',pady=(12,4))
        self.name,self.note = tk.StringVar(),tk.StringVar()
        fields = ttk.Frame(right)      # (side by side: the window's minimum height is only 700 px)
        fields.pack(fill='x',pady=2)
        ttk.Entry(fields,textvariable=self.name,width=14).pack(side='left',fill='x',expand=True,padx=(0,3))
        ttk.Entry(fields,textvariable=self.note,width=24).pack(side='left',fill='x',expand=True,padx=(3,0))
        saving = ttk.Frame(right)
        saving.pack(fill='x',pady=2)
        self.decision = ttk.Combobox(saving,state='readonly',values=list(DECISIONS)[1:],width=10)
        self.decision.pack(side='left',padx=(0,3))
        ttk.Button(saving,text='保存 flake 信息',command=self.save).pack(side='left',fill='x',expand=True,padx=(3,0))
        self.extra = ttk.Frame(right)
        self.extra.pack(fill='x',pady=3)
        ttk.Button(self.extra,text='地图重复目标检查…',command=self.duplicates).pack(fill='x')
        self.status = tk.StringVar()
        ttk.Label(self.window,textvariable=self.status,wraplength=1200,padding=8).pack(fill='x')
        self.rows,self.thumbnails = [],{}
        self.timer = None
        self.retry = None
        self.refresh()

    def combo(self,parent,label,values):
        ttk.Label(parent,text=label).pack(side='left',padx=(8,2))
        combo=ttk.Combobox(parent,state='readonly',values=values,width=11)
        combo.current(0)
        combo.pack(side='left')
        combo.bind('<<ComboboxSelected>>',lambda e:self.refresh())
        return combo

    def refresh_later(self):
        self.retry=None
        self.refresh()

    def selected(self):
        selection = self.tree.selection()
        return next((r for r in self.rows if selection and r['id']==selection[0]),None)

    def refresh(self):
        if self.app.busy:       # a background job holds the project: try again when it is done (the list would stay empty)
            if self.retry is None:
                self.retry=self.window.after(300,self.refresh_later)
            return
        selected = self.tree.selection()
        self.rows = catalogue.select(catalogue.records(self.app.project),self.search.get(),
                                    DECISIONS[self.decision_filter.get()],QUALITY[self.quality_filter.get()],ORDERS[self.sort.get()])
        self.tree.delete(*self.tree.get_children())
        for row in self.rows:
            self.tree.insert('','end',iid=row['id'],text=row['name'],values=(row['sample_group'],', '.join(row['objectives']),
                '—' if row['layers'] is None else '%g' % row['layers'],
                '—' if row['clean_um2'] is None else '%.1f' % row['clean_um2'],
                {'accepted':'已接受','review':'待复核','retake':'需重拍','unreviewed':'未复核','rejected':'已拒绝'}[row['quality']]))
        if selected and selected[0] in self.tree.get_children():
            self.tree.selection_set(selected[0])
        elif self.rows:
            self.tree.selection_set(self.rows[0]['id'])
        else:
            self.image_label.configure(image='')
            self.summary.set('没有符合条件的 flake。可清除筛选，或先在采集页保留候选。')
            self.photo_table.delete(*self.photo_table.get_children())
            self.name.set('')
            self.note.set('')
        self.status.set('当前 %d flakes。N 为未经独立验证的参考；待确认/拒绝照片不用于最佳质量汇总。' % len(self.rows))
        if self.app.project.data.get('simulation'):
            self.status.set('合成演示，比例尺不可用于真实显微镜。'+self.status.get())
        self.inspect()

    def inspect(self,event=None):
        row = self.selected()
        if row is None:
            return
        self.inspect_image(row)
        self.inspect_text(row)

    def inspect_image(self,row):
        key = (row['source_image_id'],tuple(row['roi']))
        if key not in self.thumbnails:
            source = self.app.project.image(row['source_image_id'])
            image = read_image(self.app.project.asset(source['file']))
            x,y,w,h = row['roi']
            crop = image[y:y+h,x:x+w]
            from .resultexport import thumbnail
            bitmap=Image.fromarray(cv2.cvtColor(crop,cv2.COLOR_BGR2RGB))
            factor=min(380/max(1,bitmap.width),150/max(1,bitmap.height),8)
            bitmap=bitmap.resize((max(1,round(bitmap.width*factor)),max(1,round(bitmap.height*factor))))
            self.thumbnails[key] = ImageTk.PhotoImage(bitmap)
        self.image_label.configure(image=self.thumbnails[key])

    def inspect_text(self,row):
        pos = row['position']
        self.summary.set('%s\n目标 ID：%s\n层数来源：%s · 未经独立验证\n待确认照片：%d\n%s\n%s' %
                         (row['name'],row['id'],row['layer_source'] or '暂无',row['pending_count'],
                          '局部地图 (%.1f, %.1f) px；非电动台坐标' % (pos['x_px'],pos['y_px']) if pos else '尚无可靠地图位置',
                          ' · '.join(r['objective']+' '+{'captured':'已拍','pending':'待确认','retake':'需重拍','missing':'未拍'}[r['state']] for r in row['checklist'])))
        self.photo_table.delete(*self.photo_table.get_children())
        states={'confirmed':'已确认','pending':'待确认','rejected':'已拒绝','overview':'探索图','accepted':'已接受','retake':'需重拍','unreviewed':'未复核'}
        for photo in row['photos']:
            self.photo_table.insert('','end',iid=photo['image_id'],text=photo['name'],values=(photo['objective'],states[photo['ownership']],states.get(photo['quality'],photo['quality'])))
        self.name.set(row['name'])
        self.note.set(row['notes'])
        self.decision.set(next(k for k,v in DECISIONS.items() if v==row['decision']))

    KEYS = {'Right':'ArrowRight','Down':'ArrowDown','Left':'ArrowLeft','Up':'ArrowUp'}

    def key(self,event):
        """The original result viewer's keys: arrows = next / previous flake, L = overview / high-magnification photo,
        1-9 = the flake's nth photo.  Not while typing in a field; the lists' own Up / Down already move by flake / photo."""
        widget=self.window.focus_get()
        if widget is not None and widget.winfo_class() in ('Entry','TEntry','TCombobox','Text','Spinbox'):
            return None
        if event.state & 0x4 or event.state & 0x8 or event.state & 0x20000 or not self.rows:
            return None
        key=self.KEYS.get(event.keysym,event.keysym)
        if key in ('ArrowUp','ArrowDown') and widget is not None and widget.winfo_class()=='Treeview':
            return None
        row=self.selected()
        if row is None:
            return None
        photos=self.photo_table.selection()
        index=next((i for i,r in enumerate(self.rows) if r['id']==row['id']),0)
        photo=next((i for i,p in enumerate(row['photos']) if photos and p['image_id']==photos[0]),-1)
        if photo<0:     # nothing chosen: the picture shown is the overview's crop
            photo=next((i for i,p in enumerate(row['photos']) if p['ownership']=='overview'),catalogue.preferred_photo(row['photos']))
        state=dict(flake=index,photo=photo)
        new=catalogue.browse(self.rows,state,key)
        if new is None:
            return None
        if new['flake']!=index:
            self.tree.selection_set(self.rows[new['flake']]['id'])
            self.tree.see(self.rows[new['flake']]['id'])
            self.inspect()     # (the selection event may not have run yet: the photo list must be this flake's)
        target=self.rows[new['flake']]['photos']
        if target:
            self.photo_table.selection_set(target[new['photo']]['image_id'])
        return 'break'

    def show_photo(self,event=None):
        """The photograph chosen in the list, large (the overview shows the flake's crop of the exploration picture)."""
        row=self.selected()
        chosen=self.photo_table.selection()
        if row is None or not chosen:
            return
        photo=next((p for p in row['photos'] if p['image_id']==chosen[0]),None)
        if photo is None or photo['ownership']=='overview':
            self.inspect_image(row)
            return
        key=('photo',photo['image_id'])
        if key not in self.thumbnails:
            image=read_image(self.app.project.asset(self.app.project.image(photo['image_id'])['file']))
            bitmap=Image.fromarray(cv2.cvtColor(image,cv2.COLOR_BGR2RGB))
            factor=min(380/max(1,bitmap.width),150/max(1,bitmap.height))     # (the overview crop's size: the window must not outgrow its minimum height)
            self.thumbnails[key]=ImageTk.PhotoImage(bitmap.resize((max(1,round(bitmap.width*factor)),max(1,round(bitmap.height*factor)))))
        self.image_label.configure(image=self.thumbnails[key])

    def save(self):
        if self.app.busy or self.selected() is None:
            return
        try:
            catalogue.update_target(self.app.project,self.selected()['id'],self.name.get(),self.note.get(),DECISIONS[self.decision.get()])
            self.app.project.save()
            self.app.refresh_run_lists()
            self.app.refresh_choices()
            self.refresh()
        except (ValueError,OSError) as exc:
            messagebox.showerror('Flake 信息',str(exc),parent=self.window)

    def review(self):
        if self.app.busy or self.selected() is None:
            return
        row=self.selected()
        selected=self.photo_table.selection()
        photo_id=selected[0] if selected else (row['detail_image_id'] or next((p['image_id'] for p in row['photos'] if p['objective']=='50x'),None))
        if not photo_id or self.app.project.image(photo_id)['settings']['objective']!='50x':
            messagebox.showinfo('复核照片','请在照片列表中选择一张 50× 照片。',parent=self.window)
            return
        self.app.select_id(photo_id)
        from .reviewui import DetailReview
        popup=DetailReview(self.app)
        index=next((i for i,t in enumerate(popup.target_ids) if t['id']==row['id']),None)
        if index is not None:
            popup.target.current(index)
            popup.refresh()
        self.window.wait_window(popup.window)
        self.window.grab_set()
        self.refresh()

    def use(self):
        if self.app.busy or self.selected() is None:
            return
        key=self.selected()['id']
        self.app.refresh_run_lists()
        self.app.flake_choice.current(self.app.run_target_ids.index(key))
        self.app.use_flake()
        self.app.tabs.select(self.app.run_tab)
        self.close()

    def export(self):
        if self.app.busy or not self.rows:
            return
        folder=filedialog.askdirectory(parent=self.window,title='选择空的结果导出目录')
        if not folder:
            return
        from .project import Project
        from .resultexport import export
        self.app.persist_current()
        snapshot=Project(self.app.project.path,deepcopy(self.app.project.data))
        ids=[r['id'] for r in self.rows]
        self.app.work(lambda:export(snapshot,folder,ids),'catalogue_export')
        self.status.set('正在导出当前列表，完成后可打开 index.html 离线浏览。')
        self.timer=self.window.after(150,self.wait_export)

    def export_run(self):
        """The report in the original scan program's run-folder layout (<run>/<chip>/index.html, data/, 100x/)."""
        if self.app.busy or not self.rows:
            return
        chip=simpledialog.askstring('芯片名','芯片 / 样品名（运行文件夹里每个芯片一个文件夹）：',
                                    initialvalue=self.rows[0].get('sample_group') or '',parent=self.window)
        if not chip or not chip.strip():
            return
        folder=filedialog.askdirectory(parent=self.window,title='选择空的运行文件夹（如 graphite_20261216_run_1）')
        if not folder:
            return
        from .project import Project
        from .resultexport import export_run
        self.app.persist_current()
        snapshot=Project(self.app.project.path,deepcopy(self.app.project.data))
        ids=[r['id'] for r in self.rows]
        self.app.work(lambda:export_run(snapshot,folder,chip.strip(),ids),'catalogue_export')
        self.status.set('正在按原版运行文件夹格式导出；未写 copy_done.json，设计器不会自动构建。')
        self.timer=self.window.after(150,self.wait_export)

    def wait_export(self):
        if self.app.busy:
            self.timer=self.window.after(150,self.wait_export)
        else:
            self.timer=None
            self.status.set(self.app.status.get())

    def duplicates(self):
        if self.app.busy:
            return
        from .mergeui import DuplicateWindow
        popup=DuplicateWindow(self.app)
        self.window.wait_window(popup.window)
        self.window.grab_set()
        self.refresh()

    def close(self):
        if self.app.busy:
            messagebox.showinfo('正在导出','请等待导出结束。',parent=self.window)
            return
        if self.timer:
            self.window.after_cancel(self.timer)
        if self.retry:
            self.window.after_cancel(self.retry)
        self.app.paused=self.was_paused
        self.window.grab_release()
        self.window.destroy()
        self.app.update_run_state()
