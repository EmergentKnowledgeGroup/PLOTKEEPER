"""Select a real local ledger and view a run. Sharing is a separate, explicit action."""
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import tkinter as tk
from contextlib import closing
from pathlib import Path
from tkinter import filedialog, ttk

if __name__ == '__main__':
    if sys.version_info < (3, 11):
        sys.exit('Python 3.11+ required')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from board_link.board import StalePage, snapshot
from board_link.pair import BoardPair


def connect(path):
    if not path.is_absolute() or str(path).startswith('\\\\'):
        raise ValueError('Local file required')
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.25)
    db.row_factory = sqlite3.Row
    limit = time.monotonic() + .8
    db.set_progress_handler(lambda: int(time.monotonic() > limit), 1000)
    db.executescript('PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN;')
    return db


def choices(path):
    with closing(connect(path)) as db:
        return [tuple(row) for row in db.execute('''SELECT run_id,cwd,state,root_session_id,root_key,created_at
            FROM runs WHERE closed_at IS NULL AND state IN ('OPEN','REVIEW_REQUIRED','REVIEW_PENDING','REVIEWED')
            AND trim(root_session_id) != '' AND substr(root_session_id,1,4) != 'msg_' AND cwd IS NOT NULL
            ORDER BY created_at DESC,run_id''') if re.fullmatch('[0-9a-f]{32}', row[0])]


class Desk:
    def __init__(self, root):
        self.root, self.link, self.items = root, None, []
        root.title('Plotkeeper   /   Board Link  0.2.0-rc2')
        root.minsize(610, 560)
        root.geometry('820x720')
        root.protocol('WM_DELETE_WINDOW', self.close)
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('.', font=('Segoe UI', 10))
        style.configure('Treeview', rowheight=26)
        style.configure('TButton', padding=6)
        style.configure('TProgressbar', background='#128675')
        f = ttk.Frame(root, padding=18)
        f.pack(fill='both', expand=True)
        f.columnconfigure(0, weight=1)
        f.rowconfigure(5, weight=1)
        ttk.Label(f, text='Plotkeeper   /   Run board', font=('Segoe UI', 18, 'bold')).grid(row=0, column=0, sticky='w')
        ttk.Button(f, text='Open ledger…', command=self.pick).grid(row=0, column=1, sticky='e')
        def wide(widget, row):
            widget.grid(row=row, column=0, columnspan=2, sticky='nsew', pady=4)
            return widget
        self.path = wide(ttk.Label(f, text='Choose a trusted local Plotkeeper SQLite ledger. Nothing is shared by default.', wraplength=560), 1)
        self.run = wide(ttk.Combobox(f, state='readonly'), 2)
        self.run.bind('<<ComboboxSelected>>', lambda e: self.select())
        self.summary = wide(ttk.Label(f, text='No run selected', wraplength=560), 3)
        self.progress = wide(ttk.Progressbar(f), 4)
        grid = wide(ttk.Frame(f), 5)
        self.table = ttk.Treeview(grid, columns=('pos','name','state'), show='headings', height=5)
        for key, title, width in [('pos','#',55), ('name','Task · local view',340), ('state','Status',125)]:
            self.table.heading(key, text=title)
            self.table.column(key, width=width, stretch=key == 'name')
        scroll = ttk.Scrollbar(grid, command=self.table.yview)
        scroll.pack(side='right', fill='y')
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(fill='both', expand=True)
        bar = wide(ttk.Frame(f), 6)
        for label, delta in [('Previous',-50), ('Next',50), ('Refresh',0)]:
            btn = ttk.Button(bar, text=label, command=lambda n=delta: self.view(n), state='disabled')
            btn.pack(side='left', padx=2)
            if delta < 0: self.prev = btn
            elif delta > 0: self.next = btn
            else: self.refresh = btn
        self.page = ttk.Label(bar)
        self.page.pack(side='right')
        wide(ttk.Separator(f), 7)
        wide(ttk.Label(f, text='Optional · Share this run with Workbench', font=('Segoe UI', 12, 'bold')), 8)
        wide(ttk.Label(f, text='Workbench project ID · only the matching registered folder can read'), 9)
        self.project = tk.StringVar()
        wide(ttk.Entry(f, textvariable=self.project), 10)
        self.project.trace_add('write', lambda *_: self.revoke())
        self.titles = tk.BooleanVar()
        wide(ttk.Checkbutton(f, text='Allow task titles on request · otherwise counts only', variable=self.titles, command=self.revoke), 11)
        bar = wide(ttk.Frame(f), 12)
        self.share = ttk.Button(bar, text='Issue 15-minute link', command=self.issue, state='disabled')
        self.share.pack(side='left')
        ttk.Button(bar, text='Revoke', command=self.revoke).pack(side='left', padx=6)
        ttk.Button(bar, text='Copy private link', command=self.copy_link).pack(side='left')
        self.state = ttk.Label(bar, text='Local only')
        self.state.pack(side='right')
        self.code = tk.StringVar()
        field = wide(ttk.Entry(f, state='readonly', textvariable=self.code, show='•', exportselection=False), 13)
        field.bind('<FocusIn>', lambda e: field.selection_range(0, 'end'))
        wide(ttk.Label(f, text='Use Copy private link only for Workbench. Clipboard history may retain a copy.', wraplength=555), 14)
        self.key = secrets.token_bytes(32)
        self.tick()

    def pick(self):
        self.revoke()
        path = filedialog.askopenfilename(title='Open local Plotkeeper ledger')
        if path:
            self.load(Path(path))

    def load(self, path):
        self.select(clear=True)
        self.run.set('')
        self.run.configure(values=())
        self.items = []
        try:
            self.file = path.resolve(strict=True)
            self.stamp = self.file.stat()
            self.items = choices(self.file)
            self.run.configure(values=[f'{rid}   •   {state}   •   {cwd}' for rid,cwd,state,*_ in self.items])
            self.path.configure(text=str(self.file))
            if self.items:
                self.run.current(0)
                self.select()
            else:
                self.summary.configure(text='No enrolled open runs with folders.')
        except (OSError, ValueError, sqlite3.Error, TypeError):
            self.path.configure(text='Cannot open this ledger. Select a supported local file.')

    def select(self, clear=False):
        self.revoke()
        self.project.set('')
        self.titles.set(False)
        self.offset = 0
        self.table.delete(*self.table.get_children())
        self.summary.configure(text='No run selected')
        self.page.configure(text='')
        self.progress.configure(value=0)
        for button in (self.share, self.prev, self.next, self.refresh):
            button.configure(state='disabled')
        if not clear:
            self.view(0)

    def current(self):
        index = self.run.current()
        if index < 0 or not os.path.samestat(self.stamp, self.file.stat()):
            raise ValueError('Reopen ledger')
        item = self.items[index]
        if item not in choices(self.file):
            raise ValueError('Reopen ledger')
        return item

    def view(self, delta):
        try:
            rid, cwd, *_ = self.current()
            start = self.offset + delta if delta else 0
            with closing(connect(self.file)) as db:
                try:
                    status, data = snapshot(db, rid, 'tasks', self.key, start)
                except StalePage:
                    if not delta:
                        raise
                    start = 0
                    status, data = snapshot(db, rid, 'tasks', self.key, start)
                if status != 200 or self.current()[0] != rid:
                    raise ValueError('Unavailable')
            changed = delta and data['revision'] != self.revision
            if changed and start:
                self.view(0)
                if self.offset == 0 and self.refresh['state'] != 'disabled':
                    self.page.configure(text='Board changed · back to start')
                return
            self.offset, self.revision = start, data['revision']
            total, done = data['total'], data['completed']
            self.summary.configure(text=f'{done} of {total} complete   •   {time.strftime("%H:%M:%S")}   •   {cwd}')
            self.progress.configure(maximum=max(total,1), value=done)
            self.table.delete(*self.table.get_children())
            for task in data['tasks']:
                self.table.insert('', 'end', values=(task['position'], task['title'], task['status']))
            self.page.configure(text=f'{start+1 if total else 0}–{min(start+50,total)} of {total}')
            if changed:
                self.page.configure(text='Board changed · back to start')
            self.prev.configure(state='normal' if start else 'disabled')
            self.next.configure(state='normal' if start+50 < total else 'disabled')
            self.share.configure(state='normal')
            self.refresh.configure(state='normal')
        except (ValueError, OSError, TypeError, sqlite3.Error):
            self.select(clear=True)
            self.summary.configure(text='Board changed or unavailable. Reopen ledger to reload.')

    def issue(self):
        self.revoke()
        try:
            link = BoardPair.from_selection(self.file, self.stamp, self.current(),
                                            self.project.get().strip(), titles=self.titles.get())
            self.link = link
            threading.Thread(target=link.serve, daemon=True).start()
            self.code.set(link.code)
            self.state.configure(text='Active · 15:00')
        except (ValueError, OSError, TypeError, sqlite3.Error):
            self.state.configure(text='Check ID, folder and ledger')

    def copy_link(self):
        if self.link and self.link.active():
            self.root.clipboard_clear()
            self.root.clipboard_append(self.link.code)

    def tick(self):
        if self.link:
            if not self.link.active():
                self.revoke()
            else:
                left = max(0, int(self.link.deadline - time.monotonic()))
                self.state.configure(text=f'Active · {left//60}:{left%60:02d}')
        self.root.after(500, self.tick)

    def revoke(self):
        if self.link:
            self.link.revoked.set()
            self.link = None
        self.code.set('')
        self.state.configure(text='Local only')

    def close(self):
        self.revoke()
        self.root.destroy()


if __name__ == '__main__':
    window = tk.Tk()
    Desk(window)
    window.mainloop()
