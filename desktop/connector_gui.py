"""Native directory pairing and control window. Sync runs in a separate process."""
from pathlib import Path
import os
import queue
import subprocess
import sys
import threading
import time


def _show_animated_progress():
    if os.name != 'nt':
        return False
    import ctypes
    enabled = ctypes.c_int()
    # SPI_GETCLIENTAREAANIMATION reflects the Windows visual effects setting.
    ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(ok and enabled.value)


def show(state_dir):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    if __package__:
        from .workspace_connector import State, pair_directory, run_lock
    else:
        from workspace_connector import State, pair_directory, run_lock
    state = State(state_dir)
    window = tk.Tk()
    window.title('海工工作台 · 本地目录连接器')
    frame = ttk.Frame(window, padding=16)
    frame.grid(sticky='nsew')
    window.columnconfigure(0, weight=1)
    window.rowconfigure(0, weight=1)
    frame.columnconfigure(1, weight=1)
    server = tk.StringVar(value='http://127.0.0.1:18000')
    code, folder = tk.StringVar(), tk.StringVar()
    activity = tk.StringVar()
    paired = queue.Queue()

    def pick():
        value = filedialog.askdirectory(parent=window, title='选择允许海工读写的项目目录', mustexist=True)
        if value:
            folder.set(value)

    def start_worker():
        with run_lock(state.dir) as free:
            if not free:
                return
        exe = Path(sys.executable)
        hidden = exe.with_name('pythonw.exe')
        if os.name == 'nt' and hidden.exists():
            exe = hidden
        script = Path(sys.argv[0]).absolute()
        args = [str(exe), str(script), '--state-dir', str(state.dir), 'run']
        opts = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
        subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, **opts)

    def connect():
        address, pairing_code, local_folder = server.get(), code.get().strip(), folder.get()
        if not pairing_code or not local_folder:
            messagebox.showinfo('配对目录', '请输入工作空间提供的配对码并选择本机目录。', parent=window)
            return
        submit.state(['disabled'])
        submit.configure(text='正在配对…')
        if _show_animated_progress():
            progress.grid()
            progress.start()
        def pair():
            try:
                pair_directory(state, address, pairing_code, local_folder)
                paired.put(None)
            except Exception as exc:
                paired.put(str(exc))
        threading.Thread(target=pair, daemon=True).start()

    ttk.Label(frame, text='工作台服务器').grid(row=0,column=0,sticky='w',pady=4)
    ttk.Entry(frame, textvariable=server, width=42).grid(row=0,column=1,columnspan=2,sticky='ew')
    ttk.Label(frame, text='一次性配对码').grid(row=1,column=0,sticky='w',padx=(0,12),pady=4)
    ttk.Entry(frame, textvariable=code).grid(row=1,column=1,columnspan=2,sticky='ew')
    ttk.Label(frame, text='授权项目目录').grid(row=2,column=0,sticky='w',pady=4)
    ttk.Entry(frame, textvariable=folder, state='readonly').grid(row=2,column=1,sticky='ew')
    ttk.Button(frame, text='选择目录…', command=pick).grid(row=2,column=2,padx=(4,0))
    submit = ttk.Button(frame, text='连接并开始同步', width=16, command=connect)
    submit.grid(row=3,column=1,sticky='w',pady=8)
    progress = ttk.Progressbar(frame, mode='indeterminate', length=68)
    progress.grid(row=3,column=2,sticky='e')
    progress.grid_remove()
    ttk.Separator(frame).grid(row=4,column=0,columnspan=3,sticky='ew',pady=6)
    ttk.Label(frame, textvariable=activity).grid(row=5,column=0,columnspan=3,sticky='w')
    table = ttk.Treeview(frame, columns=('folder','status'), show='headings', height=5)
    table.heading('folder',text='本机目录')
    table.heading('status',text='最近状态')
    table.column('folder',width=225)
    table.column('status',width=240)
    table.grid(row=6,column=0,columnspan=3,sticky='nsew',pady=5)
    frame.rowconfigure(6,weight=1)
    buttons = ttk.Frame(frame)
    buttons.grid(row=7,column=0,columnspan=3,sticky='w')
    ttk.Button(buttons,text='启动后台同步',command=start_worker).pack(side='left')
    ttk.Button(buttons,text='停止后台同步',command=lambda:(state.dir / 'stop.request').touch()).pack(side='left',padx=6)
    ttk.Label(frame,text='关闭此窗口后，已启动的同步会继续。可在网页工作空间中解除目录授权。').grid(
        row=8,column=0,columnspan=3,sticky='w',pady=(10,0))

    def refresh():
        try:
            result = paired.get_nowait()
            progress.stop()
            progress.grid_remove()
            submit.configure(text='连接并开始同步')
            submit.state(['!disabled'])
            if result is None:
                code.set('')
                start_worker()
            else:
                messagebox.showerror('连接未完成', result, parent=window)
        except queue.Empty:
            pass
        with run_lock(state.dir) as free:
            status = '后台同步已停止' if free else '后台同步正在运行'
        if activity.get() != status:
            activity.set(status)
        rows = state.rows('SELECT id,root_path,message,updated FROM bindings ORDER BY rowid DESC')
        current = table.get_children()
        wanted = tuple(row['id'] for row in rows)
        reorder = current != wanted
        removed = set(current).difference(wanted)
        if removed:
            table.delete(*removed)
        for position, row in enumerate(rows):
            item = row['id']
            updated = time.strftime('%H:%M:%S ',time.localtime(row['updated'])) if row['updated'] else ''
            values = (row['root_path'], updated + row['message'])
            if not table.exists(item):
                table.insert('', position, iid=item, values=values)
            else:
                if reorder and table.index(item) != position:
                    table.move(item, '', position)
                if table.item(item, 'values') != values:
                    table.item(item, values=values)
        window.after(900, refresh)
    refresh()
    window.mainloop()
