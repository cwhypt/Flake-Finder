"""Secondary, isolated entry for preparing an offline acquisition exercise."""
import tkinter as tk
from tkinter import filedialog, ttk


class ReplaySetup:
    def __init__(self, app):
        self.app = app
        self.closed = False
        self.window = tk.Toplevel(app.root)
        self.window.title('离线采集验收 · 独立测试项目')
        self.window.transient(app.root)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        self.window.bind('<Escape>', lambda e: self.close())
        body = ttk.Frame(self.window, padding=20)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='先在离线项目中练习采集', font=('Microsoft YaHei UI', 16, 'bold')).pack(anchor='w')
        ttk.Label(body, text='新建独立空目录；不会把回放照片放进当前真实项目。\n'
                  '合成场景只验证流程。录像清单可以包含分倍率的视频或带时间戳的连续帧。',
                  padding=(0, 12), wraplength=580).pack(fill='x')
        self.source = tk.StringVar(value='synthetic')
        ttk.Radiobutton(body, text='合成场景（默认）：移动、停稳、重叠不足、失焦、黑屏与候选',
                        variable=self.source, value='synthetic').pack(anchor='w', pady=8)
        ttk.Radiobutton(body, text='已录制素材：选择 recording.json 清单', variable=self.source,
                        value='recorded').pack(anchor='w', pady=8)
        self.status = tk.StringVar()
        ttk.Label(body, textvariable=self.status, wraplength=580).pack(fill='x', pady=10)
        row = ttk.Frame(body)
        row.pack(fill='x')
        ttk.Button(row, text='取消', command=self.close).pack(side='left')
        ttk.Button(row, text='选择独立空目录，开始验收 →', style='Accent.TButton', command=self.start).pack(side='right')
        self.window.grab_set()

    def start(self):
        from .replaycamera import create_project
        manifest = None
        if self.source.get() == 'recorded':
            manifest = filedialog.askopenfilename(parent=self.window, title='选择连续录像/帧清单',
                                                  filetypes=[('Replay manifest', '*.json')])
            if not manifest:
                return
        folder = filedialog.askdirectory(parent=self.window, title='选择独立空目录保存离线验收项目')
        if not folder:
            return
        self.app.replay_previous_pause = self.app.paused
        try:
            self.app.persist_current()
            if self.app.running:
                self.app.paused = True
                self.app.checkpoint_queue()
            self.app.replay_job = True
            self.app.work(lambda: create_project(folder, manifest), 'replay_create')
            self.close()
        except (ValueError, OSError) as exc:
            self.app.replay_job = False
            self.app.paused = self.app.replay_previous_pause
            self.status.set(str(exc))

    def close(self):
        if not self.closed:
            self.closed = True
            self.window.grab_release()
            self.window.destroy()
